"""Open one bounded paired room and turn its first verified capture into a private policy case."""
import argparse
import json
import math
import os
from pathlib import Path
import stat
import subprocess

from .captured_policy_case import make_captured_policy_case
from .evidence_verify import _Problem, _open_directory, _read_file
from .paired_room import paired_room
from .policy_plan import build_plan
from .receipt import _is_digest, _record
from .scenario import Scenario


SCHEMA = "opg.capture-policy-room.v1"
_ROOM_SUMMARY = "paired-room.json"
_CAPTURE_STATES = {"saved", "no_eligible_frame_observed", "skipped_interrupted", "skipped_no_start", "failed"}
_MESSAGES = {
    "case_created": "Saved the verified paired recording and a fresh offline policy case.",
    "no_started_trial_recorded": "The pair never started. Saved the clean staging recording; no policy case.",
    "paired_trial_interrupted": "The started trial was interrupted. Saved the verified recording and termination; no policy case.",
    "no_eligible_capture": "The trial started and stopped cleanly, but no eligible capture was observed. Kept the recording; no policy case.",
    "capture_failed": "Could not verify a capture ticket. Kept available recording artifacts; no policy case.",
    "case_failed": "Could not build the policy case from the recorded capture. Kept the recording and ticket for review.",
    "recording_failed": "Could not finish or verify the paired recording. Kept any local diagnostic artifacts; no policy case.",
}


def _room_summary(path, result):
    try:
        fd = _open_directory(path)
        try:
            raw, _ = _read_file(fd, _ROOM_SUMMARY, 8192, keep=True)
        finally:
            os.close(fd)
        summary = _record(raw.decode("utf-8"))
    except (_Problem, ValueError, RecursionError):
        raise ValueError("Could not verify the paired-room summary.") from None
    if (summary.get("schema") != "opg.paired-room.v1" or summary.get("status") != result
            or summary.get("strict_paired_continuity") is not True
            or summary.get("receipt_status") != "matches_local_clean_stop"
            or not _is_digest(summary.get("trace_sha256"))
            or type(summary.get("frame_rows")) is not int or summary["frame_rows"] < 0
            or summary.get("capture_status") not in _CAPTURE_STATES):
        raise ValueError("Unexpected paired-room or capture outcome.")
    capture = summary["capture_status"]
    reason = summary.get("termination_reason")
    if result == "no_started_trial_recorded":
        if reason != "graceful_stop" or summary["frame_rows"] or capture != "skipped_no_start":
            raise ValueError("Inconsistent staging-only paired-room report.")
    elif result == "paired_trial_interrupted":
        if reason not in ("actor_left", "lease_expired") or not summary["frame_rows"] or capture != "skipped_interrupted":
            raise ValueError("Inconsistent strict interruption report.")
    elif (result != "paired_start_recorded" or reason != "graceful_stop" or not summary["frame_rows"]
          or capture not in ("saved", "no_eligible_frame_observed", "failed")):
        raise ValueError("Inconsistent started paired-room report.")
    return summary


def _write_summary(path, report):
    fd = os.open(path / "capture-policy-room.json", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
        json.dump(report, stream, sort_keys=True, indent=2, allow_nan=False)
        stream.write("\n")


def capture_policy_room(output, *, role, fixed, baseline_label, candidate_label,
                        seed=0, ticks=400, seconds=60, require_invite=False):
    """Launch two local seats and record a case only after a verified graceful stop."""
    if os.name != "posix":
        raise ValueError("Capture policy room requires POSIX clean-stop semantics.")
    if (type(seconds) not in (int, float) or not .25 <= seconds <= 3600 or not math.isfinite(seconds)
            or type(require_invite) is not bool):
        raise ValueError("Room seconds must be between 0.25 and 3600; invite requirement must be boolean.")
    # Validate the offline settings before creating any output or starting a server.
    build_plan(role, Scenario.seeded(seed, ticks), fixed=fixed,
               baseline_label=baseline_label, candidate_label=candidate_label)
    output = Path(output).absolute()
    if not output.name or output.name in (".", ".."):
        raise ValueError("Choose a new local output directory.")
    try:
        parent = _open_directory(output.parent)
    except _Problem:
        raise ValueError("Choose an existing local output parent without symlinks.") from None
    try:
        os.mkdir(output.name, mode=0o700, dir_fd=parent)
        detail = os.stat(output.name, dir_fd=parent, follow_symlinks=False)
    finally:
        os.close(parent)
    if not stat.S_ISDIR(detail.st_mode) or stat.S_IMODE(detail.st_mode) != 0o700 or detail.st_uid != os.geteuid():
        raise RuntimeError("Could not create the owner-private capture policy room directory.")

    recording, case = output / "recording", output / "case"
    report = {"schema": SCHEMA, "status": "recording_failed", "recording": None, "case": None}
    try:
        result = paired_room(recording, seconds=seconds, require_invite=require_invite,
                             strict_paired_continuity=True, save_first_capture=True)
        summary = _room_summary(recording, result)
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError):
        if recording.is_dir() and not recording.is_symlink():
            report["recording"] = "recording"
        _write_summary(output, report)
        return report

    capture = summary["capture_status"]
    report.update(recording="recording", recording_status=result, capture_status=capture,
                  trace_sha256=summary["trace_sha256"], termination_reason=summary["termination_reason"])
    if result in ("no_started_trial_recorded", "paired_trial_interrupted"):
        report["status"] = result
    elif capture == "no_eligible_frame_observed":
        report["status"] = "no_eligible_capture"
    elif capture == "failed":
        report["status"] = "capture_failed"
    else:
        try:
            record = make_captured_policy_case(
                recording / "trace.jsonl", recording / "capture-ticket.json", recording / "receipt.json",
                recording / "termination.json", case, role=role, fixed=fixed, baseline_label=baseline_label,
                candidate_label=candidate_label, seed=seed, ticks=ticks,
            )
        except (OSError, RuntimeError, ValueError, TypeError):
            report["status"] = "case_failed"
        else:
            report.update(status="case_created", case="case", capture_tick=record["capture_tick"],
                          plan_sha256=record["plan_sha256"])
    _write_summary(output, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Keep output private. This command preserves starting state for a fresh counterpart; it "
        "does not replay either participant or launch an external policy."))
    parser.add_argument("output", help="new owner-private local output directory")
    parser.add_argument("--role", choices=("car", "walker"), required=True, help="role under later comparison")
    parser.add_argument("--fixed", required=True, help="bundled policy for the opposite role")
    parser.add_argument("--baseline-label", required=True)
    parser.add_argument("--candidate-label", required=True)
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400, help="later offline horizon, not room duration")
    parser.add_argument("--seconds", type=float, default=60, help="maximum room duration after launch")
    parser.add_argument("--require-invite", action="store_true")
    args = parser.parse_args(argv)
    try:
        report = capture_policy_room(args.output, role=args.role, fixed=args.fixed,
                                     baseline_label=args.baseline_label, candidate_label=args.candidate_label,
                                     seed=args.seed, ticks=args.ticks, seconds=args.seconds,
                                     require_invite=args.require_invite)
    except (ValueError, TypeError, RuntimeError) as exc:
        parser.exit(2, f"Capture policy room: {exc}\n")
    except OSError:
        parser.exit(2, "Capture policy room: could not create or write the new private output.\n")
    status = report["status"]
    print(_MESSAGES[status])
    return 0 if status == "case_created" else 1


if __name__ == "__main__":
    raise SystemExit(main())
