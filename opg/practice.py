"""Launch a trusted local practice room for one operator and one policy."""
import argparse
from contextlib import suppress
from http.client import HTTPConnection, HTTPException
import io
import json
import math
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
from threading import Event, Thread
import time

from .capture_resolve import MAX_TICKET_BYTES, load_ticket, resolve_capture
from .live_rule_adapter import compile_live_rule
from .live_start import load_live_start
from .policy_spec import load_spec, normalize_spec, spec_digest
from .portable_runtime import opg_command
from .practice_review import write_practice_review
from .receipt import verify_receipt
from .trial_audit import audit_trial

_READY = re.compile(r"^OpenPolicyGrid kinematic-dev: (http://127\.0\.0\.1:([0-9]{1,5})/)$", re.M)
_INVITE_SIDECAR = ".seat-invites.json"


# Keep the illustrative crossing examples available inside the portable archive.
_EXAMPLE_PEERS = {
    "car": {
        "schema": "opg.rules.v1",
        "role": "car",
        "rules": [{
            "when": [
                {"field": "car.x", "op": "ge", "value": -9},
                {"field": "car.x", "op": "lt", "value": -2.5},
                {"field": "walker.y", "op": "ge", "value": -6},
                {"field": "walker.y", "op": "le", "value": 4},
            ],
            "action": {"steer": 0, "throttle": 0, "brake": 1},
        }],
        "fallback": {"steer": 0, "throttle": 0.65, "brake": 0},
    },
    "walker": {
        "schema": "opg.rules.v1",
        "role": "walker",
        "rules": [
            {
                "when": [{"field": "walker.y", "op": "ge", "value": 5}],
                "action": {"dx": 0, "dy": 0, "speed": 0},
            },
            {
                "when": [{"field": "walker.y", "op": "ge", "value": -4}],
                "action": {"dx": 0, "dy": 1, "speed": 1.4},
            },
            {
                "when": [
                    {"field": "car.x", "op": "ge", "value": -8},
                    {"field": "car.speed", "op": "le", "value": 0.1},
                ],
                "action": {"dx": 0, "dy": 1, "speed": 1.4},
            },
        ],
        "fallback": {"dx": 0, "dy": 0, "speed": 0},
    },
}


def _write_json(path, payload):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(payload, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


class _FirstCapture:
    """Collect one observed ticket without touching actors or the room deadline."""

    def __init__(self, port):
        self.stop = Event()
        self.raw = None
        self.ticket = None
        self.error = None
        self.thread = Thread(target=self._poll, args=(port,), daemon=True)
        self.thread.start()

    def _poll(self, port):
        while not self.stop.is_set():
            conn = HTTPConnection("127.0.0.1", port, timeout=.15)
            try:
                conn.request("GET", "/capture-ticket")
                with conn.getresponse() as response:
                    if response.status == 200:
                        raw = response.read(MAX_TICKET_BYTES + 1)
                        try:
                            ticket = load_ticket(io.BytesIO(raw))
                        except ValueError:
                            self.error = "The room returned an invalid capture ticket"
                        else:
                            self.raw, self.ticket = raw, ticket
                        return
                    if response.status not in (409, 503):
                        self.error = "The room returned an unexpected capture-ticket response"
                        return
            except (HTTPException, OSError):
                # A missed sample is not an integrity failure.
                pass
            finally:
                conn.close()
            self.stop.wait(.2)

    def verify(self, trace, trace_sha256):
        if self.error:
            raise RuntimeError(self.error)
        if self.ticket is None:
            return "no_eligible_frame_observed"
        try:
            with trace.open("rb") as stream:
                resolved = resolve_capture(stream, self.ticket)
        except (TypeError, ValueError, RecursionError) as exc:
            raise RuntimeError("The capture ticket did not match the clean practice recording") from exc
        if resolved["trace_sha256"] != trace_sha256:
            raise RuntimeError("The capture ticket did not match the clean practice recording")
        return "saved"

    def publish(self, output):
        # Give the complete ticket its final name atomically, without overwriting.
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(dir=output, prefix=".capture-", delete=False) as stream:
                temporary = stream.name
                stream.write(self.raw)
            os.link(temporary, output / "capture-ticket.json")
        except OSError:
            raise RuntimeError("Could not publish a new capture ticket") from None
        finally:
            if temporary is not None:
                with suppress(OSError):
                    os.unlink(temporary)


def _stop(process, signum):
    if process.poll() is None:
        try:
            process.send_signal(signum)
        except ProcessLookupError:
            pass
        try:
            return process.wait(timeout=3)
        except subprocess.TimeoutExpired:
            process.kill()
            return process.wait(timeout=3)
    return process.wait()


def _announce(path, room, stop_signal):
    deadline = time.monotonic() + 6
    while time.monotonic() < deadline and room.poll() is None and not stop_signal:
        line = _READY.search(path.read_text(encoding="utf-8"))
        if line:
            return line[1], int(line[2])
        time.sleep(.025)
    return None


def _cleanup_invites(output, identity):
    """Unlink only the private sidecar in the owner-only output directory."""
    if identity is None:
        return False
    try:
        fd = os.open(output, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            directory = os.fstat(fd)
            if directory.st_uid != os.geteuid() or stat.S_IMODE(directory.st_mode) != 0o700:
                return False
            sidecar = os.stat(_INVITE_SIDECAR, dir_fd=fd, follow_symlinks=False)
            if (not stat.S_ISREG(sidecar.st_mode) or sidecar.st_uid != os.geteuid()
                    or stat.S_IMODE(sidecar.st_mode) != 0o600 or sidecar.st_nlink != 1
                    or (sidecar.st_dev, sidecar.st_ino) != identity):
                return False
            os.unlink(_INVITE_SIDECAR, dir_fd=fd)
            return True
        finally:
            os.close(fd)
    except (AttributeError, NotImplementedError, OSError):
        return False


def practice(output, *, human_role, peer_spec=None, example_peer=False, live_start=None,
             seconds=60, require_invite=False, save_first_capture=False, review=False):
    """Start one real policy process; reserve no role or input on the operator's behalf."""
    if os.name != "posix":
        raise ValueError("Practice requires POSIX clean-stop semantics")
    if (type(seconds) not in (int, float) or not math.isfinite(seconds)
            or not .25 <= seconds <= 3600):
        raise ValueError("Session seconds must be between 0.25 and 3600")
    if human_role not in ("car", "walker"):
        raise ValueError("Choose car or walker for the human role")
    if type(require_invite) is not bool:
        raise ValueError("Invite requirement must be a boolean")
    if type(save_first_capture) is not bool:
        raise ValueError("Capture request must be a boolean")
    if type(review) is not bool:
        raise ValueError("Review request must be a boolean")
    save_first_capture = save_first_capture or review
    peer_role = "walker" if human_role == "car" else "car"
    if type(example_peer) is not bool or example_peer == (peer_spec is not None):
        raise ValueError("Choose exactly one of --example-peer or --peer-spec FILE")
    if example_peer:
        spec = normalize_spec(_EXAMPLE_PEERS[peer_role], expected_role=peer_role)
    else:
        with Path(peer_spec).open("rb") as stream:
            spec = load_spec(stream)
    compile_live_rule(spec, peer_role)
    start = None
    if live_start is not None:
        with Path(live_start).open("rb") as stream:
            start = load_live_start(stream)

    output = Path(output)
    output.mkdir(mode=0o700 if require_invite else 0o777)
    _write_json(output / "peer-spec.json", spec)
    if start is not None:
        _write_json(output / "live-start.json", start)
    trace, receipt = output / "trace.jsonl", output / "receipt.json"
    common = opg_command()
    command = common + ["server", "--port", "0", "--paired-start", "--trace", str(trace),
                        "--receipt", str(receipt)]
    invite_file = output / _INVITE_SIDECAR if require_invite else None
    invite_identity = None
    capture = None
    if invite_file is not None:
        command += ["--seat-invites", str(invite_file)]

    interrupted = []

    def request_stop(signum, _frame):
        if not interrupted:
            interrupted.append(signum)

    signals = (signal.SIGINT, signal.SIGTERM)
    previous = {signum: signal.getsignal(signum) for signum in signals}
    for signum in signals:
        signal.signal(signum, request_stop)
    try:
        with tempfile.TemporaryDirectory(prefix="opg-practice-") as work:
            work = Path(work)
            frozen_spec = work / "peer-spec.json"
            _write_json(frozen_spec, spec)
            if start is not None:
                frozen_start = work / "live-start.json"
                _write_json(frozen_start, start)
                command += ["--live-start", str(frozen_start)]
            announcement, peer_error = work / "room", work / "peer"
            with announcement.open("wb") as room_stdout, peer_error.open("wb") as peer_stderr:
                room = subprocess.Popen(command, stdout=room_stdout, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
                peer = None
                expired = False
                try:
                    ready = _announce(announcement, room, interrupted)
                    if ready is None and not interrupted:
                        raise RuntimeError("The local room did not start")
                    if ready is not None and not interrupted:
                        url, port = ready
                        print(f"Open {url} and join as {human_role}.", flush=True)
                        if example_peer:
                            print(f"Built-in {peer_role} example: illustrative, not trained or "
                                  "safety-validated.", flush=True)
                        if invite_file is not None:
                            sidecar = invite_file.lstat()
                            if (not stat.S_ISREG(sidecar.st_mode)
                                    or stat.S_IMODE(sidecar.st_mode) != 0o600
                                    or sidecar.st_uid != os.geteuid() or sidecar.st_nlink != 1):
                                raise RuntimeError("The private seat-invite file could not be verified")
                            invite_identity = (sidecar.st_dev, sidecar.st_ino)
                            print(f"Read only invites.{human_role} from {_INVITE_SIDECAR} in the "
                                  "new output directory and enter it in the local Seat invite field.",
                                  flush=True)
                        print("Submit your first action with Ready with current controls.", flush=True)
                        peer_command = common + ["live-rule", str(frozen_spec), "--port",
                                                 str(port), "--seconds", str(seconds), "--paired-start"]
                        if invite_file is not None:
                            peer_command += ["--seat-invites", str(invite_file)]
                        peer = subprocess.Popen(
                            peer_command,
                            stdout=subprocess.DEVNULL, stderr=peer_stderr, start_new_session=True,
                        )
                        deadline = time.monotonic() + seconds + 2
                        if save_first_capture:
                            capture = _FirstCapture(port)
                        while not interrupted and room.poll() is None and peer.poll() is None:
                            if time.monotonic() >= deadline:
                                expired = True
                                break
                            time.sleep(.025)
                        if room.poll() is not None:
                            raise RuntimeError("The local room stopped unexpectedly")
                finally:
                    if capture is not None:
                        capture.stop.set()
                    try:
                        if peer is not None:
                            peer_exit = _stop(peer, signal.SIGINT)
                    finally:
                        try:
                            room_exit = _stop(room, signal.SIGTERM)
                        finally:
                            if capture is not None:
                                capture.thread.join()
            if room_exit != 0:
                raise RuntimeError("The local room did not shut down cleanly")
            if peer is not None and peer_exit and not interrupted and not expired:
                if b"Timed out waiting for the paired trial to start" not in peer_error.read_bytes():
                    raise RuntimeError("The local peer policy did not finish")
        with trace.open("rb") as stream:
            audit = audit_trial(stream)
        verified = verify_receipt(trace, receipt)
        if (verified["status"] != "matches_local_clean_stop"
                or verified["trace_sha256"] != audit["trace_sha256"]
                or verified["ticks"] != audit["frame_rows"]):
            raise RuntimeError("The practice recording did not match its clean-stop receipt")
        if audit["status"] not in {"paired_start_recorded", "no_started_trial_recorded"}:
            raise RuntimeError("The saved recording did not establish a clean paired trial state")
        report = {
            "schema": "opg.practice.v1",
            "status": audit["status"],
            "requested_human_role": human_role,
            "declared_policy": {"role": peer_role, "sha256": spec_digest(spec)},
            "trace_sha256": audit["trace_sha256"],
            "frame_rows": audit["frame_rows"],
            "receipt_status": verified["status"],
            "human_input": "not_verified",
        }
        if save_first_capture:
            capture_status = (capture.verify(trace, verified["trace_sha256"]) if capture is not None
                              else "no_eligible_frame_observed")
            if capture_status == "saved":
                capture.publish(output)
            report["capture_status"] = capture_status
        if review:
            if capture_status == "saved":
                try:
                    review_status = write_practice_review(output, human_role=human_role)
                except (OSError, RuntimeError, ValueError):
                    review_status = "failed"
            else:
                review_status = "no_eligible_frame_observed"
            report["review_status"] = review_status
        _write_json(output / "practice.json", report)
        if save_first_capture:
            print("Saved the first observed eligible capture ticket." if capture_status == "saved"
                  else "No eligible capture frame was observed.")
        if review:
            if review_status == "saved":
                print("Saved the local review to capture-report.html.")
            elif review_status == "failed":
                print("Could not generate the local review; the verified recording was saved.",
                      file=sys.stderr)
            else:
                print("Skipped the local review because no eligible capture frame was observed.")
        if invite_file is not None:
            _cleanup_invites(output, invite_identity)
        return audit["status"]
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        if invite_file is not None and os.path.lexists(invite_file):
            print(f"Remove {_INVITE_SIDECAR} locally; do not include it when sharing evidence.",
                  file=sys.stderr)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new local recording directory")
    parser.add_argument("--human-role", choices=("car", "walker"), required=True)
    peer = parser.add_mutually_exclusive_group(required=True)
    peer.add_argument("--peer-spec", type=Path, metavar="FILE", help="declarative peer rule table")
    peer.add_argument("--example-peer", action="store_true",
                      help="use the built-in illustrative policy for the opposite role")
    parser.add_argument("--live-start", type=Path)
    parser.add_argument("--seconds", type=float, default=60)
    parser.add_argument("--require-invite", action="store_true",
                        help="assign each role a private single-use invitation")
    parser.add_argument("--save-first-capture", action="store_true",
                        help="save the first observed eligible local capture ticket after clean stop")
    parser.add_argument("--review", action="store_true",
                        help="save a capture and generate a local offline review after clean stop")
    args = parser.parse_args(argv)
    try:
        status = practice(args.output, human_role=args.human_role, peer_spec=args.peer_spec,
                          example_peer=args.example_peer, live_start=args.live_start,
                          seconds=args.seconds,
                          require_invite=args.require_invite,
                          save_first_capture=args.save_first_capture, review=args.review)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Practice: {exc}\n")
    print("Saved a paired recording." if status == "paired_start_recorded"
          else "No paired trial started; saved the clean staging-only recording.")


if __name__ == "__main__":
    main()
