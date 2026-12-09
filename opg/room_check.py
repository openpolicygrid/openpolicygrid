"""Read-only compatibility and availability check for a trusted local room."""
import argparse
import http.client
import json
import math
import socket
import threading
import time

from .room_status import RoomStatusError, _parse_status
from .server import protocol

SCHEMA = "opg.room-check.v1"
_ROLES = ("car", "walker")
_LIMIT = 4096


class _CheckError(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _unique_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def _cutoff(sock):
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass


def _read(port, path, deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _CheckError("unavailable", "deadline_exceeded")
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=remaining)
    timer = None
    try:
        conn.connect()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _CheckError("unavailable", "deadline_exceeded")
        # A socket timeout alone restarts after each successful read. Shut
        # down the captured socket at the same absolute deadline as the check.
        timer = threading.Timer(remaining, _cutoff, (conn.sock,))
        timer.daemon = True
        timer.start()
        conn.request("GET", path, headers={"Accept": "application/json", "Connection": "close"})
        with conn.getresponse() as response:
            code = response.status
            if code not in (200, 503) or (path == "/protocol" and code != 200):
                raise _CheckError("unsupported", "endpoint_unavailable")
            media = response.headers.get_all("Content-Type")
            sizes = response.headers.get_all("Content-Length")
            if (media != ["application/json"] or sizes is None or len(sizes) != 1
                    or response.getheader("Transfer-Encoding") is not None
                    or response.length is None or not 1 <= response.length <= _LIMIT):
                raise _CheckError("unsupported", "invalid_response_envelope")
            size = response.length
            raw = response.read(size)
            if len(raw) != size:
                raise _CheckError("unavailable", "incomplete_response")
        if time.monotonic() >= deadline:
            raise _CheckError("unavailable", "deadline_exceeded")
        try:
            return code, json.loads(raw, object_pairs_hook=_unique_pairs)
        except (ValueError, RecursionError):
            raise _CheckError("unsupported", "invalid_json") from None
    except (OSError, http.client.HTTPException, ValueError):
        reason = "deadline_exceeded" if time.monotonic() >= deadline else "room_unreachable"
        raise _CheckError("unavailable", reason) from None
    finally:
        if timer:
            timer.cancel()
        conn.close()


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _status(code, obj):
    try:
        snapshot = _parse_status(_canonical(obj), code)
        if snapshot["backend"] not in ("kinematic-dev", "carla"):
            raise ValueError("unsupported backend")
        return snapshot
    except (RoomStatusError, ValueError, RecursionError):
        raise _CheckError("unsupported", "invalid_status_contract") from None


def _trial(code, obj):
    if (not isinstance(obj, dict)
            or set(obj) != {"schema", "mode", "phase", "tick", "ready"}
            or type(obj["schema"]) is not int or obj["schema"] != 1
            or obj["mode"] not in ("free-run", "paired-start")
            or obj["phase"] not in ("staging", "running", "stopped")
            or type(obj["tick"]) is not int or not 0 <= obj["tick"] < 2**63
            or code != (503 if obj["phase"] == "stopped" else 200)
            or (obj["phase"] == "staging" and
                (obj["mode"] != "paired-start" or obj["tick"] != 0))
            or (obj["phase"] == "running" and obj["mode"] == "paired-start" and obj["tick"] == 0)
            or not isinstance(obj["ready"], dict) or set(obj["ready"]) != set(_ROLES)
            or any(type(value) is not bool for value in obj["ready"].values())
            or (obj["phase"] != "staging" and any(obj["ready"].values()))):
        raise _CheckError("unsupported", "invalid_trial_contract")
    return obj


def check_room(*, port=8765, expect_paired=False, expected_role=None, timeout=2.0):
    """Check supported snapshots without joining or renewing an actor."""
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("Port must be between 1 and 65535")
    if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 10:
        raise ValueError("Timeout must be greater than 0 and at most 10 seconds")
    if type(expect_paired) is not bool or expected_role not in (None, *_ROLES):
        raise ValueError("Invalid room expectations")
    result = {
        "schema": SCHEMA,
        "expectations": {"paired": expect_paired, "role": expected_role},
        "admission": "not_checked",
        "snapshot": None,
    }
    deadline = time.monotonic() + timeout
    endpoint = "/protocol"
    try:
        _, wire = _read(port, endpoint, deadline)
        try:
            matches = _canonical(wire) == _canonical(protocol())
        except (ValueError, RecursionError):
            matches = False
        if not matches:
            raise _CheckError("unsupported", "unsupported_protocol")
        endpoint = "/status"
        before = _status(*_read(port, endpoint, deadline))
        endpoint = "/trial-status"
        trial = _trial(*_read(port, endpoint, deadline))
        endpoint = "/status"
        after = _status(*_read(port, endpoint, deadline))
    except _CheckError as err:
        return {**result, "status": err.status, "reason": err.reason, "endpoint": endpoint}

    if (any(before[k] != after[k] for k in ("state", "backend", "slots"))
            or not before["snapshot_tick"] <= trial["tick"] <= after["snapshot_tick"]
            or ((after["state"] == "stopped") != (trial["phase"] == "stopped"))
            or any(trial["ready"][role] and after["slots"][role]["state"] == "unclaimed"
                   for role in _ROLES)):
        return {**result, "status": "inconclusive", "reason": "snapshots_changed_retry"}

    result["snapshot"] = {
        "protocol_version": protocol()["version"],
        "backend": after["backend"],
        "room_state": after["state"],
        "mode": trial["mode"],
        "phase": trial["phase"],
        "trial_tick": trial["tick"],
        "slots": after["slots"],
        "ready": trial["ready"],
    }
    if trial["phase"] == "stopped":
        return {**result, "status": "stopped", "reason": "room_stopped"}
    if expect_paired and trial["mode"] != "paired-start":
        return {**result, "status": "mismatch", "reason": "expected_paired_start"}
    if expected_role is not None and after["slots"][expected_role]["state"] != "unclaimed":
        return {**result, "status": "mismatch", "reason": "expected_role_occupied"}
    return {**result, "status": "compatible", "reason": "observed_expectations_met"}


def main(argv=None):
    parser = argparse.ArgumentParser(description="Check a loopback room before joining")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--expect-paired", action="store_true")
    parser.add_argument("--expected-role", choices=_ROLES)
    parser.add_argument("--timeout", type=float, default=2.0, help="whole check deadline, in seconds")
    args = parser.parse_args(argv)
    try:
        report = check_room(**vars(args))
    except ValueError as err:
        parser.error(str(err))
    print(json.dumps(report, sort_keys=True, indent=2))
    if report["status"] == "compatible":
        return 0
    return 2 if report["status"] in ("unsupported", "unavailable") else 1


if __name__ == "__main__":
    raise SystemExit(main())
