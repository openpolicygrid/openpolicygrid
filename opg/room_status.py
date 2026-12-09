"""Read a sanitized status snapshot from a trusted loopback OpenPolicyGrid room."""
import argparse
import http.client
import json
import math
import re

_MAX_RESPONSE = 4096
_BACKEND = re.compile(r"[a-z0-9][a-z0-9-]{0,39}\Z")
_ROOM_STATES = ("starting", "running", "stopped")
_ROLES = ("car", "walker")


class RoomStatusError(Exception):
    """Status could not be retrieved or did not match the room's schema."""


def _parse_status(body, code):
    try:
        payload = json.loads(body)
    except (ValueError, RecursionError):
        raise RoomStatusError("Invalid room status response") from None
    if not isinstance(payload, dict) or set(payload) != {
        "schema", "state", "backend", "snapshot_tick", "slots"
    }:
        raise RoomStatusError("Unrecognized room status schema")
    schema, state = payload["schema"], payload["state"]
    backend, tick, slots = payload["backend"], payload["snapshot_tick"], payload["slots"]
    if (type(schema) is not int or schema != 1 or state not in _ROOM_STATES
            or code != (503 if state == "stopped" else 200)
            or not isinstance(backend, str) or not _BACKEND.fullmatch(backend)
            or type(tick) is not int or not 0 <= tick < 2**63
            or (state == "starting" and tick != 0) or (state == "running" and tick == 0)
            or not isinstance(slots, dict) or set(slots) != set(_ROLES)):
        raise RoomStatusError("Unrecognized room status schema")
    for entry in slots.values():
        if not isinstance(entry, dict) or set(entry) != {"state", "mode"}:
            raise RoomStatusError("Unrecognized room slot schema")
        slot_state, mode = entry["state"], entry["mode"]
        if slot_state == "unclaimed" and mode is None:
            continue
        if slot_state in ("joining", "active") and mode in ("manual", "policy"):
            continue
        raise RoomStatusError("Unrecognized room slot schema")
    return payload


def fetch_room_status(*, port=8765, timeout=2.0):
    """Fetch /status from literal 127.0.0.1 with no proxy, redirects, or credentials."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise RoomStatusError("Port must be between 1 and 65535")
    if type(timeout) not in (int, float) or not 0 < timeout <= 10 or not math.isfinite(timeout):
        raise RoomStatusError("Timeout must be greater than 0 and at most 10 seconds")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        conn.request("GET", "/status", headers={"Accept": "application/json"})
        response = conn.getresponse()
        code = response.status
        if code not in (200, 503):
            raise RoomStatusError(f"Status endpoint unavailable (HTTP {code})")
        if response.getheader("Content-Type") != "application/json":
            raise RoomStatusError("Invalid room status content type")
        length = response.length
        if response.chunked or length is None or not 1 <= length <= _MAX_RESPONSE:
            raise RoomStatusError("Room status response size is invalid")
        data = response.read(length)
        if len(data) != length:
            raise RoomStatusError("Incomplete room status response")
    except (OSError, http.client.HTTPException):
        raise RoomStatusError("Could not read the loopback room status") from None
    finally:
        conn.close()
    return _parse_status(data, code)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Read local room status without claiming a role")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--timeout", type=float, default=2.0, help="socket I/O timeout in seconds")
    args = parser.parse_args(argv)
    try:
        value = fetch_room_status(port=args.port, timeout=args.timeout)
    except RoomStatusError as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(value, indent=2, sort_keys=True))
    return 1 if value["state"] == "stopped" else 0


if __name__ == "__main__":
    raise SystemExit(main())
