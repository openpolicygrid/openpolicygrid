"""Classify a private local preview without printing its evidence or identifiers."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import stat
from tempfile import TemporaryDirectory

from .capture_resolve import MAX_TICKET_BYTES, load_ticket, resolve_capture
from .captured_policy_case import verify_captured_policy_case
from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .receipt import _is_digest, _record
from .termination_verify import verify_termination


SCHEMA = "opg.preview-support.v1"
_PARENT = "capture-policy-room.json"
_ROOM = "paired-room.json"
_TICKET = "capture-ticket.json"
_SOURCES = {"trace.jsonl": 64 * 1024 * 1024, "receipt.json": 4096, "termination.json": 4096}
_PARENT_KEYS = {"schema", "status", "recording", "case", "recording_status", "capture_status",
                "trace_sha256", "termination_reason"}
_ROOM_KEYS = {"schema", "status", "trace_sha256", "frame_rows", "receipt_status", "stop_reason",
              "strict_paired_continuity", "termination_reason", "capture_status"}
_STARTED = "paired_start_recorded"
_STAGING = "no_started_trial_recorded"
_INTERRUPTED = "paired_trial_interrupted"
_STOPS = {"actor_left", "lease_expired"}

# Status, paired-room state, capture sampler state, public capture summary.
_TRANSITIONS = {
    "no_started_trial_recorded": ("no_start", _STAGING, "skipped_no_start", "skipped"),
    "paired_trial_interrupted": ("interrupted", _INTERRUPTED, "skipped_interrupted", "skipped"),
    "no_eligible_capture": ("no_eligible_capture", _STARTED, "no_eligible_frame_observed", "not_observed"),
    "capture_failed": ("capture_failed", _STARTED, "failed", "failed"),
    "case_failed": ("case_failed", _STARTED, "saved", "verified"),
    "case_created": ("case_ready", _STARTED, "saved", "verified"),
}


def _report(status, *, recording="unverified", termination="unverified", recorded_ticks=None,
            capture="unverified", case="unverified"):
    return {"schema": SCHEMA, "status": status, "recording": recording, "termination": termination,
            "recorded_ticks": recorded_ticks, "capture": capture, "case": case}


def _private(fd):
    before = os.fstat(fd)
    if before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) & 0o077:
        raise ValueError("Evidence directory must be owner-private")
    return _identity(before)


def _get_entry(fd, name):
    try:
        return os.stat(name, dir_fd=fd, follow_symlinks=False)
    except FileNotFoundError:
        return None


def _read(fd, name, limit, signatures):
    raw, signatures[name] = _read_file(fd, name, limit, keep=True)
    return raw


def _read_object(fd, name, signatures):
    return _record(_read(fd, name, 8192, signatures).decode("utf-8"))


def _stable(fd, before, signatures):
    if before != _identity(os.fstat(fd)):
        raise ValueError("Evidence directory changed")
    for key, signature in signatures.items():
        info = _get_entry(fd, key)
        if info is None or _identity(info) != signature:
            raise ValueError("Evidence artifact changed")


def _recording_end(sources):
    # The existing verifier requires paths. Give it owner-private ephemeral
    # copies of the already bounded snapshots, never mutable original paths.
    with TemporaryDirectory(prefix="opg-preview-support-") as store:
        paths = {name: Path(store) / name for name in _SOURCES}
        for name, path in paths.items():
            path.write_bytes(sources[name])
        return verify_termination(paths["trace.jsonl"], paths["receipt.json"], paths["termination.json"])


def _match_reports(parent, room, transition, end):
    _, recording_status, capture_status, _ = transition
    reason, rows = end["reason"], end["last_tick"]
    if (room.keys() != _ROOM_KEYS or room["schema"] != "opg.paired-room.v1"
            or room["strict_paired_continuity"] is not True
            or room["receipt_status"] != "matches_local_clean_stop"
            or type(room["frame_rows"]) is not int or room["frame_rows"] != rows
            or end["status"] != "matches_local_termination"
            or room["trace_sha256"] != end["trace_sha256"] or parent["trace_sha256"] != end["trace_sha256"]
            or room["status"] != recording_status or parent["recording_status"] != recording_status
            or room["capture_status"] != capture_status or parent["capture_status"] != capture_status
            or room["termination_reason"] != reason or parent["termination_reason"] != reason):
        raise ValueError("Launcher reports do not match the verified recording")
    if recording_status == _INTERRUPTED:
        if reason not in _STOPS or end["stage"] != "started" or room["stop_reason"] != reason:
            raise ValueError("Interruption report is inconsistent")
    else:
        stage = "staging" if recording_status == _STAGING else "started"
        if reason != "graceful_stop" or end["stage"] != stage or room["stop_reason"] not in ("signal", "timeout"):
            raise ValueError("Graceful report is inconsistent")


def _match_case(root_path, parent, sources, ticket_bytes, ticket):
    case = verify_captured_policy_case(root_path / "case")
    known = {
        "source-trace.jsonl": sources["trace.jsonl"], "source-ticket.json": ticket_bytes,
        "source-receipt.json": sources["receipt.json"], "source-termination.json": sources["termination.json"],
    }
    if (case["status"] != "verified_local_captured_policy_case"
            or case["trace_sha256"] != parent["trace_sha256"]
            or case["plan_sha256"] != parent["plan_sha256"]
            or case["capture_tick"] != parent["capture_tick"] or case["capture_tick"] != ticket["tick"]
            or any(case["files"].get(name) != hashlib.sha256(raw).hexdigest() for name, raw in known.items())):
        raise ValueError("Policy case does not bind the selected recording")


def _inspect(path):
    root = _open_directory(path)
    try:
        before = _private(root)
        root_signatures = {}
        parent = _read_object(root, _PARENT, root_signatures)
        if parent.get("schema") != "opg.capture-policy-room.v1":
            raise ValueError("Invalid launcher summary schema")
        status = parent.get("status")
        if status == "recording_failed":
            if (parent.keys() != {"schema", "status", "recording", "case"}
                    or parent["recording"] not in (None, "recording")
                    or parent["case"] is not None or _get_entry(root, "case") is not None):
                raise ValueError("Invalid failed launcher state")
            return _report("unavailable")

        transition = _TRANSITIONS.get(status)
        expected_keys = _PARENT_KEYS | ({"capture_tick", "plan_sha256"} if status == "case_created" else set())
        if transition is None or parent.keys() != expected_keys or parent["recording"] != "recording":
            raise ValueError("Unrecognized launcher state")
        has_case = status == "case_created"
        observed_case = _get_entry(root, "case")
        if (parent["case"] != ("case" if has_case else None)
                or (observed_case is not None) != has_case
                or (has_case and (not stat.S_ISDIR(observed_case.st_mode)
                                  or not _is_digest(parent["plan_sha256"])
                                  or type(parent["capture_tick"]) is not int or parent["capture_tick"] < 1))):
            raise ValueError("Unexpected or invalid case state")
        if has_case:
            root_signatures["case"] = _identity(observed_case)

        recording_entry = _get_entry(root, "recording")
        if recording_entry is None:
            raise _Problem("missing_file", unavailable=True)
        if not stat.S_ISDIR(recording_entry.st_mode):
            raise ValueError("Unexpected recording directory")
        recording = os.open("recording", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=root)
        try:
            recording_before = _private(recording)
            if recording_before != _identity(recording_entry):
                raise ValueError("Recording directory changed")
            root_signatures["recording"] = recording_before
            signatures = {}
            room = _read_object(recording, _ROOM, signatures)
            sources = {name: _read(recording, name, limit, signatures) for name, limit in _SOURCES.items()}
            end = _recording_end(sources)
            _match_reports(parent, room, transition, end)

            if transition[2] == "saved":
                ticket_bytes = _read(recording, _TICKET, MAX_TICKET_BYTES, signatures)
                ticket = load_ticket(io.BytesIO(ticket_bytes))
                capture = resolve_capture(io.BytesIO(sources["trace.jsonl"]), ticket)
                if capture["trace_sha256"] != end["trace_sha256"] or capture["tick"] > end["last_tick"]:
                    raise ValueError("Capture ticket does not match the verified recording")
                if has_case:
                    _match_case(path, parent, sources, ticket_bytes, ticket)
            elif _get_entry(recording, _TICKET) is not None:
                raise ValueError("Launcher capture state contradicts the ticket artifact")
            _stable(recording, recording_before, signatures)
            _stable(root, before, root_signatures)
        finally:
            os.close(recording)
        return _report(transition[0], recording="verified_" + end["stage"], termination=end["reason"],
                       recorded_ticks=end["last_tick"], capture=transition[3],
                       case="verified" if has_case else "not_created")
    finally:
        os.close(root)


def preview_support(session_dir):
    """Return only constant state labels and a verified tick count when available."""
    try:
        return _inspect(Path(session_dir))
    except _Problem as exc:
        return _report("unavailable" if exc.unavailable or exc.code == "missing_file" else "inconsistent")
    except OSError:
        return _report("unavailable")
    except (ValueError, TypeError, KeyError, AttributeError, RecursionError, OverflowError):
        return _report("inconsistent")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Nothing is sent. Review the sanitized JSON yourself before choosing whether to copy it."))
    parser.add_argument("session_dir", type=Path, help="private output from capture-policy-room")
    args = parser.parse_args(argv)
    report = preview_support(args.session_dir)
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return {"inconsistent": 1, "unavailable": 2}.get(report["status"], 0)


if __name__ == "__main__":
    raise SystemExit(main())
