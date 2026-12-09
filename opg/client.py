"""Trusted loopback client for a live OpenPolicyGrid controller."""
import http.client
import json
import math
import re


CAR_ACTION = {"steer": (-1, 1), "throttle": (0, 1), "brake": (0, 1)}
WALKER_ACTION = {"dx": (-1, 1), "dy": (-1, 1), "speed": (0, 2.5)}
_LIMITS = {"car": CAR_ACTION, "walker": WALKER_ACTION}
_ROOM_URL = re.compile(r"http://127[.]0[.]0[.]1(?::([0-9]{1,5}))?/?\Z")
_OBSERVATION_RECEIPT = re.compile(r"[0-9a-f]{32}\Z")
_IDENTIFIER = re.compile(r"[A-Za-z0-9_-]{1,128}\Z")
_SEAT_INVITE = re.compile(r"[0-9a-f]{64}\Z")
_MAX_RESPONSE = 64 * 1024
_TICK_ERRORS = {
    "Action tick must be within the next six ticks": "Action tick is outside the room window",
    "Duplicate action for that tick": "The actor already has an action for that tick",
}


class LiveClientError(Exception):
    """Base class for operational failures. Credentials are never in its message."""


class ClientStateError(LiveClientError):
    """An actor is already joined, or an operation needs a joined actor."""


class RoomTransportError(LiveClientError):
    """The HTTP request failed; the room may already have received it."""


class RoomProtocolError(LiveClientError):
    """The room returned an unexpected or malformed response."""


class RoomHTTPError(LiveClientError):
    """The room refused an operation."""

    def __init__(self, status, message="Room refused the operation"):
        self.status = status
        super().__init__(f"{message} (HTTP {status})")


class RoomStopping(RoomHTTPError):
    """A control request received the room's exact stop response, not proof of a clean stop."""


class LeaseExpired(RoomHTTPError):
    """The actor token was rejected; explicitly join again to control a new actor."""


class TickRejected(RoomHTTPError):
    """The room rejected a stale, too-far-ahead, or already-used action tick."""


def _decode(data):
    try:
        value = json.loads(data)
    except (ValueError, UnicodeError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _simulation_stopped(data):
    # Preserve object pairs so duplicate keys cannot be collapsed into the
    # expected reply. A JSON array cannot compare equal to this object tuple.
    try:
        return json.loads(data.decode("utf-8"), object_pairs_hook=tuple) == (("error", "Simulation stopped"),)
    except (ValueError, RecursionError):
        return False


def _action_payload(role, action):
    limits = _LIMITS[role]
    if not isinstance(action, dict) or set(action) != set(limits):
        raise ValueError(f"Expected exactly these {role} action fields: {', '.join(limits)}")
    payload = {key: action[key] for key in limits}
    for key, (lo, hi) in limits.items():
        value = payload[key]
        if type(value) not in (int, float) or not lo <= value <= hi:
            raise ValueError(f"Action value outside bounds: {key}")
    return payload


class LiveClient:
    """One actor session with a fixed role and mode, for one driving loop/thread.

    Only the literal http://127.0.0.1 endpoint is accepted. HTTP socket I/O
    has a timeout. This client never follows redirects or uses a proxy.
    """

    __slots__ = ("_role", "_mode", "_port", "_timeout", "_actor_id", "_token")

    def __init__(self, role, *, mode="policy", url="http://127.0.0.1:8765", timeout=2.0):
        if not isinstance(role, str) or role not in _LIMITS:
            raise ValueError("Choose car or walker")
        if not isinstance(mode, str) or mode not in ("manual", "policy"):
            raise ValueError("Choose manual or policy")
        match = _ROOM_URL.fullmatch(url) if isinstance(url, str) else None
        if not match:
            raise ValueError("Use an HTTP origin on 127.0.0.1, with an optional port")
        port = int(match[1]) if match[1] else 80
        if not 1 <= port <= 65535:
            raise ValueError("Room port must be between 1 and 65535")
        if type(timeout) not in (int, float) or not 0 < timeout <= 60 or not math.isfinite(timeout):
            raise ValueError("Timeout must be a finite number of seconds between 0 and 60")
        self._role, self._mode = role, mode
        self._port, self._timeout = port, timeout
        self._actor_id = self._token = None

    @property
    def role(self):
        return self._role

    @property
    def mode(self):
        return self._mode

    @property
    def actor_id(self):
        """Public trace identifier, or None when not joined."""
        return self._actor_id

    def _clear(self):
        self._token = self._actor_id = None

    def _request(self, method, path, expected, payload=None, *, authenticated=True, seat_invite=None):
        headers = {"Accept": "application/json"}
        if authenticated:
            if self._token is None:
                raise ClientStateError("Join the room before controlling an actor")
            headers["Authorization"] = "Bearer " + self._token
        if seat_invite is not None:
            if authenticated or method != "POST" or path != "/join":
                raise ClientStateError("Seat invites are only for joining")
            headers["X-OPG-Seat-Invite"] = seat_invite
        body = None
        if payload is not None:
            headers["Content-Type"] = "application/json"
            body = json.dumps(payload, allow_nan=False).encode("utf-8")
        connection = http.client.HTTPConnection("127.0.0.1", self._port, timeout=self._timeout)
        try:
            connection.request(method, path, body, headers)
            response = connection.getresponse()
            status, data = response.status, response.read(_MAX_RESPONSE + 1)
        except (OSError, http.client.HTTPException):
            status, data = None, b""
        finally:
            connection.close()
        if status is None:
            raise RoomTransportError("Could not complete the loopback HTTP request")
        if authenticated and status == 401:
            self._clear()
            raise LeaseExpired(status, "Actor lease or token is no longer valid")
        parsed = _decode(data) if len(data) <= _MAX_RESPONSE else None
        if status not in (expected if isinstance(expected, tuple) else (expected,)):
            if (authenticated and status == 503 and (method, path) in (("GET", "/observation"), ("POST", "/action"))
                    and len(data) <= _MAX_RESPONSE and _simulation_stopped(data)):
                raise RoomStopping(status)
            if path == "/action" and status == 409:
                raise RoomHTTPError(status, "Paired trial is staging; explicitly ready an initial action and wait for release")
            if path == "/action" and status == 400 and parsed:
                detail = parsed.get("error")
                if isinstance(detail, str) and detail in _TICK_ERRORS:
                    raise TickRejected(status, _TICK_ERRORS[detail])
            raise RoomHTTPError(status)
        if parsed is None:
            raise RoomProtocolError("Room returned an invalid JSON response")
        return parsed

    def join(self, *, invite=None):
        """Claim the role, optionally using a one-time seat invite."""
        if invite is not None and (type(invite) is not str or not _SEAT_INVITE.fullmatch(invite)):
            raise ValueError("Invalid seat invite format")
        if self._token is not None:
            raise ClientStateError("Release the current actor before joining again")
        result = self._request("POST", "/join", 201,
                               {"role": self._role, "mode": self._mode}, authenticated=False,
                               seat_invite=invite)
        actor_id, token = result.get("actor"), result.get("token")
        if not all(isinstance(v, str) and _IDENTIFIER.fullmatch(v) for v in (actor_id, token)):
            raise RoomProtocolError("Room returned an invalid actor registration")
        self._actor_id, self._token = actor_id, token
        return actor_id

    def observe(self):
        """Fetch scoped state and an optional transient receipt for submit()."""
        result = self._request("GET", "/observation", 200)
        tick, ego, nearby = result.get("tick"), result.get("ego"), result.get("nearby")
        if (type(tick) is not int or tick < 0 or "ego" not in result
                or not isinstance(nearby, list) or not all(isinstance(a, dict) for a in nearby)
                or (ego is not None and (not isinstance(ego, dict) or ego.get("id") != self._actor_id
                    or ego.get("role") != self._role or not isinstance(result.get("road"), dict)))):
            raise RoomProtocolError("Room returned an invalid actor observation")
        if "observation_receipt" in result:
            receipt = result["observation_receipt"]
            if ego is None or not isinstance(receipt, str) or not _OBSERVATION_RECEIPT.fullmatch(receipt):
                raise RoomProtocolError("Room returned an invalid observation receipt")
        return result

    def trial_status(self):
        """Read room phase and readiness without renewing a role lease."""
        result = self._request("GET", "/trial-status", (200, 503), authenticated=False)
        mode, phase, tick, roles = (result.get(k) for k in ("mode", "phase", "tick", "ready"))
        if (set(result) != {"schema", "mode", "phase", "tick", "ready"}
                or type(result["schema"]) is not int or result["schema"] != 1
                or mode not in ("free-run", "paired-start")
                or phase not in ("staging", "running", "stopped")
                or type(tick) is not int or tick < 0
                or (phase == "staging" and (mode != "paired-start" or tick != 0))
                or not isinstance(roles, dict) or set(roles) != set(_LIMITS)
                or any(type(v) is not bool for v in roles.values())):
            raise RoomProtocolError("Room returned invalid trial status")
        return result

    def ready(self, action):
        """Explicitly latch this role's first action; not proof it was applied."""
        result = self._request("POST", "/ready", 200, {"action": _action_payload(self._role, action)})
        if result.get("ready") is not True:
            raise RoomProtocolError("Room returned an invalid readiness acknowledgment")
        return True

    def submit(self, action, *, tick, source_observation_tick=None, observation_receipt=None):
        """Schedule an action with an optional source tick or issued receipt.

        Acknowledgment does not prove application or which observation was used.
        """
        if type(tick) is not int or tick < 1:
            raise ValueError("Action tick must be a positive integer")
        payload = {"tick": tick, "action": _action_payload(self._role, action)}
        if source_observation_tick is not None:
            if type(source_observation_tick) is not int or not 0 <= source_observation_tick < tick:
                raise ValueError("Source observation tick must be a nonnegative integer before the action tick")
            payload["source_observation_tick"] = source_observation_tick
        if observation_receipt is not None:
            if not isinstance(observation_receipt, str) or not _OBSERVATION_RECEIPT.fullmatch(observation_receipt):
                raise ValueError("Invalid observation receipt")
            payload["observation_receipt"] = observation_receipt
        result = self._request("POST", "/action", 202, payload)
        accepted = result.get("accepted_tick")
        if type(accepted) is not int or accepted != tick:
            raise RoomProtocolError("Room returned an invalid action acknowledgment")
        return accepted

    def release(self):
        """Return True if this call released the actor, False if already gone."""
        if self._token is None:
            return False
        try:
            result = self._request("POST", "/leave", 200, {})
        except LeaseExpired:
            return False
        if result.get("left") is not True:
            raise RoomProtocolError("Room did not acknowledge actor release")
        self._clear()
        return True

    def __enter__(self):
        self.join()
        return self

    def __exit__(self, kind, exc, traceback):
        try:
            self.release()
        except LiveClientError:
            if kind is None:
                raise
        return False
