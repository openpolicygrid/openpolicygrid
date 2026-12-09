"""Open a private paired-start room for two independent local participants."""
import argparse
import math
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import tempfile
import time

from .portable_runtime import opg_command
from .practice import _announce, _cleanup_invites, _FirstCapture, _INVITE_SIDECAR, _stop, _write_json
from .receipt import verify_receipt
from .trial_audit import audit_trial


_STRICT_INTERRUPTION_REASONS = {"actor_left", "lease_expired"}
_INTERRUPTED = "paired_trial_interrupted"


def paired_room(output, *, seconds=60, require_invite=False,
                strict_paired_continuity=False, save_first_capture=False):
    if os.name != "posix":
        raise ValueError("Paired room requires POSIX clean-stop semantics")
    if (type(seconds) not in (int, float) or not .25 <= seconds <= 3600
            or not math.isfinite(seconds)):
        raise ValueError("Session seconds must be between 0.25 and 3600")
    if type(require_invite) is not bool:
        raise ValueError("Invite requirement must be a boolean")

    if type(strict_paired_continuity) is not bool:
        raise ValueError("Strict paired continuity must be a boolean")
    if type(save_first_capture) is not bool:
        raise ValueError("Capture request must be a boolean")
    if strict_paired_continuity:
        from .termination_verify import verify_termination

    output = Path(output)
    output.mkdir(mode=0o700)
    directory = output.lstat()
    if (not stat.S_ISDIR(directory.st_mode) or stat.S_IMODE(directory.st_mode) != 0o700
            or directory.st_uid != os.geteuid()):
        raise RuntimeError("Could not create an owner-only output directory")

    trace, receipt = output / "trace.jsonl", output / "receipt.json"
    command = opg_command() + ["server", "--port", "0", "--paired-start",
                               "--trace", str(trace), "--receipt", str(receipt)]
    termination = output / "termination.json" if strict_paired_continuity else None
    if termination is not None:
        command += ["--strict-paired-continuity", "--termination", str(termination)]
    invite_file = output / _INVITE_SIDECAR if require_invite else None
    invite_identity = None
    if invite_file is not None:
        command += ["--seat-invites", str(invite_file)]

    interrupted = []
    planned_stop_reason = None
    capture = None

    def request_stop(signum, _frame):
        if not interrupted:
            interrupted.append(signum)

    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for s in previous:
        signal.signal(s, request_stop)
    try:
        with tempfile.TemporaryDirectory(prefix="opg-paired-room-") as work:
            announcement = Path(work) / "room"
            with announcement.open("wb") as stdout:
                room = subprocess.Popen(command, stdout=stdout, stderr=subprocess.DEVNULL,
                                        start_new_session=True)
                try:
                    ready = _announce(announcement, room, interrupted)
                    if ready is None:
                        raise RuntimeError("The local room did not announce readiness")
                    if invite_file is not None:
                        sidecar = invite_file.lstat()
                        if (not stat.S_ISREG(sidecar.st_mode) or sidecar.st_nlink != 1
                                or stat.S_IMODE(sidecar.st_mode) != 0o600
                                or sidecar.st_uid != os.geteuid()):
                            raise RuntimeError("Could not verify the private seat-invite file")
                        invite_identity = (sidecar.st_dev, sidecar.st_ino)
                    url, port = ready
                    if save_first_capture:
                        capture = _FirstCapture(port)
                    for role in ("car", "walker"):
                        print(f"{role}: open {url} in a separate local browser session, join as "
                              f"{role}, and select Ready with current controls; or connect your "
                              f"own trusted {role} policy on port {port} and explicitly send Ready.",
                              flush=True)
                        if invite_file is not None:
                            print(f"{role}: use only invites.{role} from {_INVITE_SIDECAR} "
                                  "in the private output directory.", flush=True)
                    deadline = time.monotonic() + seconds
                    while not interrupted and room.poll() is None and time.monotonic() < deadline:
                        time.sleep(.025)
                    if room.poll() is None:
                        planned_stop_reason = "signal" if interrupted else "timeout"
                    elif termination is None:
                        raise RuntimeError("The local room stopped unexpectedly")
                finally:
                    if capture is not None:
                        capture.stop.set()
                    try:
                        room_exit = _stop(room, signal.SIGTERM)
                    finally:
                        if capture is not None:
                            capture.thread.join()
            if room_exit != 0:
                raise RuntimeError("The local room did not shut down cleanly")
        with trace.open("rb") as stream:
            audit = audit_trial(stream)
        verified = verify_receipt(trace, receipt)
        if (verified["status"] != "matches_local_clean_stop"
                or verified["trace_sha256"] != audit["trace_sha256"]
                or verified["ticks"] != audit["frame_rows"]):
            raise RuntimeError("The recording did not match its clean-stop receipt")
        if audit["status"] not in {"paired_start_recorded", "no_started_trial_recorded"}:
            raise RuntimeError("The recording did not establish a clean paired trial state")
        status = audit["status"]
        stop_reason = planned_stop_reason
        strict_summary = {}
        if termination is not None:
            end = verify_termination(trace, receipt, termination)
            reason = end["reason"]
            expected_stage = "started" if status == "paired_start_recorded" else "staging"
            if (end["status"] != "matches_local_termination"
                    or end["trace_sha256"] != audit["trace_sha256"]
                    or end["last_tick"] != audit["frame_rows"]
                    or end["stage"] != expected_stage
                    or reason not in _STRICT_INTERRUPTION_REASONS | {"graceful_stop"}):
                raise RuntimeError("Strict termination did not match the audited recording")
            if reason in _STRICT_INTERRUPTION_REASONS:
                if status != "paired_start_recorded":
                    raise RuntimeError("Strict interruption did not follow a verified paired start")
                status = _INTERRUPTED
                stop_reason = reason
            elif planned_stop_reason is None:
                raise RuntimeError("The local room stopped unexpectedly")
            strict_summary = {
                "strict_paired_continuity": True,
                "termination_reason": reason,
            }
        capture_summary = {}
        if capture is not None:
            if status == _INTERRUPTED:
                capture_status = "skipped_interrupted"
            elif status == "no_started_trial_recorded":
                capture_status = "skipped_no_start"
            else:
                if planned_stop_reason is None:
                    raise RuntimeError("The local room stopped unexpectedly")
                try:
                    capture_status = capture.verify(trace, verified["trace_sha256"])
                    if capture_status == "saved":
                        capture.publish(output)
                except (OSError, RuntimeError):
                    capture_status = "failed"
            capture_summary = {"capture_status": capture_status}
        _write_json(output / "paired-room.json", {
            "schema": "opg.paired-room.v1",
            "status": status,
            "trace_sha256": audit["trace_sha256"],
            "frame_rows": audit["frame_rows"],
            "receipt_status": verified["status"],
            "stop_reason": stop_reason,
            **strict_summary,
            **capture_summary,
        })
        if capture is not None:
            message = {
                "saved": "Saved the first observed eligible capture ticket.",
                "skipped_interrupted": "Skipped capture because the paired trial was interrupted.",
                "skipped_no_start": "Skipped capture because the paired trial never started.",
                "no_eligible_frame_observed": "No eligible capture frame was observed before the stop.",
                "failed": "Could not save a verified capture ticket; the recording was preserved.",
            }[capture_status]
            print(message, file=sys.stderr if capture_status == "failed" else sys.stdout)
        return status
    finally:
        if invite_file is not None:
            _cleanup_invites(output, invite_identity)
            if os.path.lexists(invite_file):
                print(f"Remove {_INVITE_SIDECAR} locally; do not share it.", file=sys.stderr)
        for s, handler in previous.items():
            signal.signal(s, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new private local recording directory")
    parser.add_argument("--seconds", type=float, default=60,
                        help="time to keep the room open after launch (default: 60)")
    parser.add_argument("--require-invite", action="store_true",
                        help="require a private single-use invitation for each seat")
    parser.add_argument("--strict-paired-continuity", action="store_true",
                        help="stop if either seat departs after the paired start")
    parser.add_argument("--save-first-capture", action="store_true",
                        help="save the first observed eligible capture ticket after clean stop")
    args = parser.parse_args(argv)
    try:
        status = paired_room(args.output, seconds=args.seconds, require_invite=args.require_invite,
                             strict_paired_continuity=args.strict_paired_continuity,
                             save_first_capture=args.save_first_capture)
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Paired room: {exc}\n")
    if status == _INTERRUPTED:
        print("The paired trial was interrupted; saved its verified recording and termination.")
    elif status == "paired_start_recorded":
        print("Saved a recording with a verified paired start.")
    else:
        print("No paired trial started; saved the clean staging-only recording.")


if __name__ == "__main__":
    main()
