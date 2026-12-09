"""Bounded, reverse-stdio policy exchanges over caller-owned POSIX pipes."""
import json
import os
import selectors
import stat
import threading
import time

from .client import _action_payload


SCHEMA = "opg.policy-stdio.v1"
MAX_LINE_BYTES = 4096
MAX_WIRE_INT = 2**53 - 1
_ROLES = ("car", "walker")
_POSE = ("x", "y", "yaw", "speed")
_ROAD = ("half_width", "crossing_x", "crossing_half_width")
_RESPONSE_KEYS = {"schema", "type", "request_id", "tick", "role", "action"}


class PolicyWireError(Exception):
    """Generic wire failure; messages never include input or credential data."""


class PolicyWireTimeout(PolicyWireError):
    """The shared write/read deadline elapsed; the exchange cannot be retried."""


def _number(value):
    return (type(value) in (int, float)
            and -MAX_WIRE_INT <= value <= MAX_WIRE_INT)


def _pose(actor, role):
    if (not isinstance(actor, dict) or actor.get("role") != role
            or any(not _number(actor.get(key)) for key in _POSE)):
        raise PolicyWireError("Invalid scoped policy observation")
    return {"role": role, **{key: actor[key] for key in _POSE}}


def _request(role, request_id, observation):
    if not isinstance(observation, dict):
        raise PolicyWireError("Invalid scoped policy observation")
    tick, ego, nearby, road = (observation.get(key) for key in ("tick", "ego", "nearby", "road"))
    if (type(tick) is not int or not 0 <= tick <= MAX_WIRE_INT
            or not isinstance(nearby, list) or len(nearby) > 1
            or not isinstance(road, dict)):
        raise PolicyWireError("Invalid scoped policy observation")
    road_fields = _ROAD + (("center_y",) if "center_y" in road else ())
    if any(not _number(road.get(key)) for key in road_fields):
        raise PolicyWireError("Invalid scoped policy observation")
    peer = "walker" if role == "car" else "car"
    return {"schema": SCHEMA, "type": "observation", "request_id": request_id,
            "tick": tick, "role": role, "ego": _pose(ego, role),
            "nearby": [_pose(actor, peer) for actor in nearby],
            "road": {key: road[key] for key in road_fields}}


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key")
        result[key] = value
    return result


def _reject_constant(_value):
    raise ValueError("Invalid JSON number")


def _response(raw, request):
    try:
        response = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                              parse_constant=_reject_constant)
        if (type(response) is not dict or set(response) != _RESPONSE_KEYS
                or response["schema"] != SCHEMA or response["type"] != "action"
                or response["role"] != request["role"]
                or type(response["request_id"]) is not int
                or response["request_id"] != request["request_id"]
                or type(response["tick"]) is not int or response["tick"] != request["tick"]):
            raise ValueError("Response does not match request")
        action = response["action"]
        return None if action is None else _action_payload(request["role"], action)
    except (ValueError, RecursionError, OverflowError):
        raise PolicyWireError("Invalid or unmatched policy response") from None


class PolicyWire:
    """Policy callback. Only abstention returns None; I/O failure aborts the session."""

    def __init__(self, role, read_fd=0, write_fd=1, timeout=0.1):
        if role not in _ROLES:
            raise ValueError("Choose car or walker")
        if type(timeout) not in (int, float) or not 0 < timeout <= 10:
            raise ValueError("Wire timeout must be greater than 0 and at most 10 seconds")
        if os.name != "posix" or not hasattr(os, "set_blocking"):
            raise PolicyWireError("Policy stdio requires POSIX pipes")
        if (type(read_fd) is not int or type(write_fd) is not int or read_fd == write_fd):
            raise PolicyWireError("Policy stdio requires separate input and output pipes")
        self.role, self.read_fd, self.write_fd, self.timeout = role, read_fd, write_fd, timeout
        self._prior = {}
        self._serial = 0
        self._last_tick = -1
        self._broken = False
        self._lock = threading.Lock()
        try:
            for fd in (read_fd, write_fd):
                if not stat.S_ISFIFO(os.fstat(fd).st_mode):
                    raise OSError
                self._prior[fd] = os.get_blocking(fd)
                os.set_blocking(fd, False)
        except (OSError, ValueError):
            self.close()
            raise PolicyWireError("Policy stdio requires separate input and output pipes") from None

    def close(self):
        """Restore caller-owned pipe modes; do not close the descriptors."""
        self._broken = True
        for fd, previous in self._prior.items():
            try:
                os.set_blocking(fd, previous)
            except OSError:
                pass
        self._prior.clear()

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self.close()

    @staticmethod
    def _wait(selector, deadline):
        while (left := deadline - time.monotonic()) > 0:
            if selector.select(left):
                return
        raise PolicyWireTimeout("Policy exchange timed out")

    def _write(self, selector, deadline, payload):
        selector.register(self.write_fd, selectors.EVENT_WRITE)
        try:
            remaining = memoryview(payload)
            while remaining:
                self._wait(selector, deadline)
                try:
                    count = os.write(self.write_fd, remaining)
                except BlockingIOError:
                    continue
                if count <= 0:
                    raise OSError
                remaining = remaining[count:]
        finally:
            selector.unregister(self.write_fd)

    def _read(self, selector, deadline):
        selector.register(self.read_fd, selectors.EVENT_READ)
        try:
            line = bytearray()
            while len(line) < MAX_LINE_BYTES:
                self._wait(selector, deadline)
                try:
                    chunk = os.read(self.read_fd, MAX_LINE_BYTES - len(line))
                except BlockingIOError:
                    continue
                if not chunk:
                    raise PolicyWireError("Policy input closed")
                line.extend(chunk)
                newline = line.find(b"\n")
                if newline != -1:
                    if newline != len(line) - 1:
                        raise PolicyWireError("Unexpected extra policy input")
                    return bytes(line[:-1])
            raise PolicyWireError("Policy response exceeds line limit")
        finally:
            selector.unregister(self.read_fd)

    def decide(self, observation):
        if not self._lock.acquire(blocking=False):
            raise PolicyWireError("A policy request is already outstanding")
        try:
            if self._broken:
                raise PolicyWireError("Policy exchange is closed")
            self._serial += 1
            if self._serial > MAX_WIRE_INT:
                raise PolicyWireError("Policy request counter exhausted")
            request = _request(self.role, self._serial, observation)
            if request["tick"] <= self._last_tick:
                raise PolicyWireError("Policy observation tick did not advance")
            self._last_tick = request["tick"]
            payload = json.dumps(request, separators=(",", ":"), allow_nan=False).encode("ascii") + b"\n"
            if len(payload) > MAX_LINE_BYTES:
                raise PolicyWireError("Policy observation exceeds line limit")
            deadline = time.monotonic() + self.timeout
            # Unsolicited data or EOF before the request invalidates the stream.
            try:
                early = os.read(self.read_fd, 1)
            except BlockingIOError:
                early = None
            if early is not None:
                raise PolicyWireError("Unexpected policy input or closed pipe")
            with selectors.DefaultSelector() as selector:
                self._write(selector, deadline, payload)
                action = _response(self._read(selector, deadline), request)
            if time.monotonic() >= deadline:
                raise PolicyWireTimeout("Policy exchange timed out")
            return action
        except PolicyWireError:
            self._broken = True
            raise
        except (OSError, ValueError, OverflowError):
            self._broken = True
            raise PolicyWireError("Policy pipe exchange failed") from None
        finally:
            self._lock.release()

    __call__ = decide
