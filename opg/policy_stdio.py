"""Connect a separately running trusted controller over private JSONL pipes."""

import argparse
from dataclasses import asdict, replace
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import time

from .client import LiveClientError, RoomStopping, RoomTransportError
from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .live_loop import _StartedRoomStopError, run_live_policy
from .policy_wire import PolicyWire, PolicyWireError, PolicyWireTimeout
from .receipt import _record
from .seat_file import load_seat_invite
from .termination_verify import _trace_records, verify_termination


_STOP_WAIT_SECONDS = 2.0
_STOP_FILES = {"trace.jsonl": 64 * 1024 * 1024, "receipt.json": 4096, "termination.json": 4096}
_POSE = ("x", "y", "yaw", "speed")


def _read_stop_artifact(fd, name, limit):
    try:
        return _read_file(fd, name, limit, keep=True)
    except _Problem as exc:
        if name != "trace.jsonl" and exc.code == "unsafe_file":
            # The sidecar publisher links its temporary inode at the final
            # name, then removes the temporary name. Wait out that brief
            # second link; the safe reader still requires exactly one link
            # throughout any successful snapshot.
            try:
                entry = os.stat(name, dir_fd=fd, follow_symlinks=False)
            except FileNotFoundError:
                raise _Problem("bundle_changed") from None
            if stat.S_ISREG(entry.st_mode) and entry.st_nlink in (1, 2):
                raise _Problem("bundle_changed") from None
        raise


def _stop_files(directory, deadline):
    """Snapshot bounded files once all three artifacts are ready."""
    while time.monotonic() < deadline:
        try:
            fd = _open_directory(directory)
            try:
                before = _identity(os.fstat(fd))
                rows = {name: _read_stop_artifact(fd, name, limit) for name, limit in _STOP_FILES.items()}
                if before != _identity(os.fstat(fd)) or any(
                        signature != _identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
                        for name, (_, signature) in rows.items()):
                    raise _Problem("bundle_changed")
                return {name: content for name, (content, _) in rows.items()}
            finally:
                os.close(fd)
        except _Problem as exc:
            if exc.code not in ("missing_file", "bundle_changed"):
                raise ValueError("Could not read safe local room stop artifacts") from None
        time.sleep(min(.05, max(0.0, deadline - time.monotonic())))
    raise ValueError("Room stop artifacts were not ready in the bounded wait")


def _same_started_actor(files, loss, role):
    """Check the tick-one and last-observed actor against the trace we verified."""
    manifest, first, observed = None, None, None
    for index, raw in enumerate(_trace_records(io.BytesIO(files["trace.jsonl"]))):
        if index == 0:
            manifest = _record(raw.decode("utf-8"))
        if index == 1:
            first = _record(raw.decode("utf-8"))
        if index == loss.observed_tick:
            observed = first if index == 1 else _record(raw.decode("utf-8"))
            break
    if (manifest is None or manifest.get("backend") != "kinematic-dev"
            or manifest.get("trial_start") != "paired-start"
            or first is None or observed is None):
        return False

    def actor(frame):
        return next((item for item in frame["actors"]
                     if item["id"] == loss.actor_id and item["role"] == role), None)

    first_action = first["applied"].get(loss.actor_id)
    last_actor = actor(observed)
    return (first["tick"] == 1 and observed["tick"] == loss.observed_tick
            and actor(first) is not None and last_actor is not None
            and first_action is not None and first_action["role"] == role
            and first_action["mode"] == "policy" and first_action["source"] == "command"
            and all(type(value) in (int, float) for value in loss.observed_pose)
            and tuple(last_actor[key] for key in _POSE) == loss.observed_pose)


def _verify_started_stop(directory, loss, role):
    deadline = time.monotonic() + _STOP_WAIT_SECONDS
    files = _stop_files(directory, deadline)
    with tempfile.TemporaryDirectory(prefix="opg-policy-stop-") as tmp:
        paths = {name: Path(tmp) / name for name in _STOP_FILES}
        for name, path in paths.items():
            path.write_bytes(files[name])
        end = verify_termination(paths["trace.jsonl"], paths["receipt.json"], paths["termination.json"])
    if (end["status"] != "matches_local_termination" or end["stage"] != "started"
            or end["reason"] != "graceful_stop" or end["last_tick"] < loss.observed_tick
            or not _same_started_actor(files, loss, role) or time.monotonic() > deadline):
        raise ValueError("Room stop evidence did not match this started policy session")


def _require_open_reply_pipe(wire):
    # The caller's read descriptor stays nonblocking until wire.close().
    # EOF and unsolicited bytes must not be mistaken for a graceful room stop.
    try:
        os.read(wire.read_fd, 1)
    except BlockingIOError:
        return
    except OSError:
        pass
    raise PolicyWireError("Controller pipe ended or sent unexpected input")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--lead-ticks", type=int, default=2)
    parser.add_argument("--reply-timeout", type=float, default=0.075,
                        help="maximum seconds per complete pipe exchange")
    parser.add_argument("--paired-start", action="store_true")
    parser.add_argument("--seat-invites", type=Path, metavar="FILE")
    parser.add_argument("--verify-room-stop", type=Path, metavar="RECORDING_DIR",
                        help="verify post-start transport loss or exact room stop response against this recording")
    args = parser.parse_args(argv)
    if args.verify_room_stop is not None and not args.paired_start:
        parser.error("--verify-room-stop requires --paired-start")
    wire = None
    try:
        invite = None if args.seat_invites is None else load_seat_invite(args.seat_invites, args.role)
        wire = PolicyWire(args.role, read_fd=sys.stdin.fileno(), write_fd=sys.stdout.fileno(),
                          timeout=args.reply_timeout)
        try:
            opts = {"_bind_room_stop": True} if args.verify_room_stop is not None else {}
            stats = run_live_policy(
                args.role, wire.decide, seconds=args.seconds, lead_ticks=args.lead_ticks,
                url=f"http://127.0.0.1:{args.port}", paired_start=args.paired_start, invite=invite, **opts,
            )
        except _StartedRoomStopError as loss:
            _require_open_reply_pipe(wire)
            try:
                _verify_started_stop(args.verify_room_stop, loss, args.role)
            except (ValueError, TypeError, KeyError, RecursionError, OSError):
                print("policy-stdio: room connection ended; verify recording separately", file=sys.stderr)
                return 2
            _require_open_reply_pipe(wire)
            stats = replace(loss.stats, reason="verified_graceful_room_stop")
        if args.verify_room_stop is not None and stats.reason != "verified_graceful_room_stop":
            print("policy-stdio: client ended before a verifiable room stop", file=sys.stderr)
            return 2
    except KeyboardInterrupt:
        print("policy-stdio: interrupted", file=sys.stderr)
        return 130
    except PolicyWireTimeout:
        print("policy-stdio: controller exchange timed out; no late response submitted", file=sys.stderr)
        return 2
    except PolicyWireError:
        print("policy-stdio: controller pipe or protocol error", file=sys.stderr)
        return 2
    except (RoomTransportError, RoomStopping):
        if args.verify_room_stop is not None:
            print("policy-stdio: room connection ended; verify recording separately", file=sys.stderr)
        else:
            print("policy-stdio: room, arguments, or private invite file did not permit a run", file=sys.stderr)
        return 2
    except (ValueError, RuntimeError, OSError, LiveClientError):
        print("policy-stdio: room, arguments, or private invite file did not permit a run", file=sys.stderr)
        return 2
    finally:
        if wire is not None:
            wire.close()
    data = asdict(stats)
    data["accepted_acknowledgments"] = data.pop("accepted")
    data["rejected_acknowledgments"] = data.pop("rejected")
    print(json.dumps({"schema": "opg.policy-stdio-run.v1", "role": args.role,
                      "application_status": "not_observed_by_client", "loop": data},
                     sort_keys=True, allow_nan=False), file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
