"""Check strict paired termination metadata against a local trace and clean-stop receipt."""
import argparse
import json
import os
from pathlib import Path
import stat

from .receipt import (ReceiptError, _file_signature, _is_digest, _is_tick_count,
                      _MAX_RECORD_BYTES, _record, verify_receipt)
from .trial_audit import audit_trial


_MAX_TERMINATION_BYTES = 4096
_FIELDS = {"termination_schema", "kind", "stage", "reason", "last_tick", "trace_sha256"}
_LIMITS = {
    "authentication": "unverified_unsigned",
    "recording_completeness": "unverified",
    "strict_mode_enabled": "unverified",
    "termination_reason": "unverified_reported_metadata",
    "physical_behavior": "unverified",
}


class TerminationVerificationError(ValueError):
    """The local evidence is malformed or internally inconsistent."""


def _regular_stream(path):
    # Open nonblocking so a replaced input path cannot hang on a named pipe.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError("Input is not a regular file.")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def _read_termination(path):
    with _regular_stream(path) as stream:
        before = _file_signature(os.fstat(stream.fileno()))
        raw = stream.read(_MAX_TERMINATION_BYTES + 1)
        if before != _file_signature(os.fstat(stream.fileno())):
            raise TerminationVerificationError("Termination sidecar changed while being read.")
    try:
        if len(raw) > _MAX_TERMINATION_BYTES:
            raise ValueError
        item = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise TerminationVerificationError("Malformed strict termination sidecar.") from None
    if (item.keys() != _FIELDS
            or type(item["termination_schema"]) is not int or item["termination_schema"] != 1
            or item["kind"] != "opg_paired_trial_termination"
            or not _is_tick_count(item["last_tick"]) or not _is_digest(item["trace_sha256"])
            or item["reason"] not in ("actor_left", "lease_expired", "graceful_stop")
            or item["stage"] != ("started" if item["last_tick"] else "staging")
            or (item["stage"] == "staging" and item["reason"] != "graceful_stop")):
        raise TerminationVerificationError("Invalid strict termination sidecar schema or fields.")
    return item


def _trace_records(stream):
    while raw := stream.readline(_MAX_RECORD_BYTES + 1):
        if len(raw) > _MAX_RECORD_BYTES or not raw.endswith(b"\n"):
            raise TerminationVerificationError("Trace contains an oversized or incomplete record.")
        yield raw


def verify_termination(trace_path, receipt_path, termination_path):
    """Check internal agreement, not authenticity, strict mode, or disconnect cause."""
    item = _read_termination(termination_path)

    # Detect inaccessible/nonregular inputs separately from malformed evidence.
    for path in (trace_path, receipt_path):
        with _regular_stream(path):
            pass
    try:
        receipt = verify_receipt(trace_path, receipt_path)
    except ReceiptError:
        raise TerminationVerificationError("Trace or clean-stop receipt is invalid.") from None
    if receipt["status"] != "matches_local_clean_stop":
        raise TerminationVerificationError("Clean-stop receipt does not match the trace.")
    if (item["trace_sha256"], item["last_tick"]) != (receipt["trace_sha256"], receipt["ticks"]):
        raise TerminationVerificationError("Termination sidecar does not match the trace and receipt.")

    with _regular_stream(trace_path) as stream:
        before = _file_signature(os.fstat(stream.fileno()))
        audit = audit_trial(_trace_records(stream))
        if (before != _file_signature(os.fstat(stream.fileno()))
                or before != _file_signature(Path(trace_path).stat())):
            raise TerminationVerificationError("Trace changed while being audited.")
    if (audit["trace_sha256"], audit["frame_rows"]) != (item["trace_sha256"], item["last_tick"]):
        raise TerminationVerificationError("Paired trial audit did not see the same trace.")
    expected = "paired_start_recorded" if item["last_tick"] else "no_started_trial_recorded"
    if audit["status"] != expected:
        raise TerminationVerificationError("Trace does not establish the declared paired trial stage.")
    return {**item, "status": "matches_local_termination",
            "receipt_status": receipt["status"], "trial_audit_status": audit["status"], **_LIMITS}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Matching unsigned files do not attest that strict mode was enabled or why an interruption occurred."))
    parser.add_argument("trace", help="local Room JSONL trace")
    parser.add_argument("receipt", help="local clean-stop receipt JSON")
    parser.add_argument("termination", help="local strict termination sidecar JSON")
    args = parser.parse_args(argv)
    try:
        result = verify_termination(args.trace, args.receipt, args.termination)
    except TerminationVerificationError as exc:
        print(json.dumps({"status": "invalid", "error": str(exc), **_LIMITS}, indent=2))
        return 1
    except OSError:
        print(json.dumps({"status": "unavailable", "error": "Could not read the local evidence.",
                          **_LIMITS}, indent=2))
        return 2
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
