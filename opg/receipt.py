"""Verify an unsigned clean-stop receipt against exact bytes of a local Room trace.

A match is a local shutdown record, not a proof of authenticity, recording
completeness, physical accuracy, or completeness of asynchronous sensors.
"""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


SCHEMA = 1
KIND = "opg_room_clean_stop"
_FIELDS = {"receipt_schema", "kind", "trace_sha256", "ticks"}
_MAX_RECEIPT_BYTES = 4096
_MAX_RECORD_BYTES = 8 * 1024 * 1024


class ReceiptError(ValueError):
    """A receipt could not safely be created or verified."""


def _pairs(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("duplicate JSON key")
        obj[key] = value
    return obj


def _non_json_number(_):
    raise ValueError("non-JSON number")


def _record(raw):
    value = json.loads(raw, object_pairs_hook=_pairs, parse_constant=_non_json_number)
    if not isinstance(value, dict):
        raise ValueError("expected JSON object")
    return value


def _is_digest(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{64}", value) is not None


def _is_tick_count(value):
    return type(value) is int and value >= 0


def _file_signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _trace_identity(path):
    """Return exact-byte digest and contiguous Room tick count, not a trace audit."""
    path = Path(path)
    digest = hashlib.sha256()
    try:
        if not path.is_file():
            raise ReceiptError("Could not read a regular trace file.")
        with path.open("rb") as stream:
            before = os.fstat(stream.fileno())
            if not stat.S_ISREG(before.st_mode):
                raise ReceiptError("Could not read a regular trace file.")
            lines = 0
            while raw := stream.readline(_MAX_RECORD_BYTES + 1):
                if len(raw) > _MAX_RECORD_BYTES or not raw.endswith(b"\n"):
                    raise ReceiptError("Trace contains an oversized or incomplete record.")
                digest.update(raw)
                try:
                    item = _record(raw.decode("utf-8"))
                except (ValueError, RecursionError):
                    raise ReceiptError("Trace contains an invalid JSON record.") from None
                if not lines:
                    if item.get("type") != "manifest" or type(item.get("schema")) is not int or item["schema"] != 1:
                        raise ReceiptError("Trace does not start with a Room v1 manifest.")
                elif not _is_tick_count(item.get("tick")) or item["tick"] != lines:
                    raise ReceiptError("Trace tick sequence is not contiguous.")
                lines += 1
            if not lines:
                raise ReceiptError("Trace has no Room v1 manifest.")
            if (_file_signature(os.fstat(stream.fileno())) != _file_signature(before)
                    or _file_signature(path.stat()) != _file_signature(before)):
                raise ReceiptError("Trace changed while it was being read.")
    except OSError:
        raise ReceiptError("Could not read the trace.") from None
    return digest.hexdigest(), lines - 1


class ReceiptTrace:
    """Track text accepted by a UTF-8 text file opened with newline='\n'."""

    def __init__(self, stream):
        self._stream = stream
        self._digest = hashlib.sha256()

    def write(self, text):
        count = self._stream.write(text)
        if count != len(text):
            raise OSError("Short trace write")
        self._digest.update(text.encode("utf-8"))
        return count

    def flush(self):
        self._stream.flush()

    def hexdigest(self):
        return self._digest.hexdigest()


def check_destination(trace_path, receipt_path):
    """Fail early when the caller did not choose a new, distinct name."""
    trace_path, receipt_path = Path(trace_path), Path(receipt_path)
    try:
        if os.path.lexists(receipt_path):
            raise ReceiptError("Receipt destination already exists.")
        if receipt_path.resolve() == trace_path.resolve():
            raise ReceiptError("Trace and receipt must use different files.")
        if not receipt_path.parent.is_dir():
            raise ReceiptError("Receipt destination directory does not exist.")
    except (OSError, RuntimeError):
        raise ReceiptError("Could not inspect the receipt destination.") from None


def _create_exclusive(path, content):
    # Create and close the whole file before giving it the final name.
    # Linking in the same directory is atomic and fails if the target exists.
    stage = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".opg-receipt-",
                                         mode="wb", delete=False) as target:
            stage = target.name
            target.write(content)
            target.flush()
            os.fsync(target.fileno())
        os.link(stage, path)
    except FileExistsError:
        raise ReceiptError("Receipt destination already exists.") from None
    except OSError:
        raise ReceiptError("Could not publish a new receipt.") from None
    finally:
        if stage is not None:
            try:
                os.unlink(stage)
            except OSError:
                pass


def write_receipt(trace_path, receipt_path, *, trace_sha256, ticks):
    """Call only after the trace and simulator have closed successfully."""
    check_destination(trace_path, receipt_path)
    written = _trace_identity(trace_path)
    if (not _is_digest(trace_sha256) or not _is_tick_count(ticks)
            or written != (trace_sha256, ticks)):
        raise ReceiptError("Saved trace does not match the completed Room writes.")
    receipt = {"receipt_schema": SCHEMA, "kind": KIND, "trace_sha256": trace_sha256, "ticks": ticks}
    payload = (json.dumps(receipt, indent=2, sort_keys=True) + "\n").encode("utf-8")
    _create_exclusive(Path(receipt_path), payload)
    return receipt


def _read_receipt(path):
    path = Path(path)
    try:
        if not path.is_file():
            raise ReceiptError("Could not read a regular receipt file.")
        with path.open("rb") as handle:
            raw = handle.read(_MAX_RECEIPT_BYTES + 1)
    except OSError:
        raise ReceiptError("Could not read the receipt.") from None
    try:
        if len(raw) > _MAX_RECEIPT_BYTES:
            raise ValueError
        receipt = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ReceiptError("Receipt is not a valid clean-stop document.") from None
    if (receipt.keys() != _FIELDS or type(receipt["receipt_schema"]) is not int
            or receipt["receipt_schema"] != SCHEMA or receipt["kind"] != KIND
            or not _is_digest(receipt["trace_sha256"]) or not _is_tick_count(receipt["ticks"])):
        raise ReceiptError("Receipt is not a valid clean-stop document.")
    return receipt


def _limits():
    return {
        "receipt_authenticity": "unverified_unsigned",
        "recording_completeness": "unverified",
        "sensor_completeness": "unverified",
        "physical_behavior": "unverified",
    }


def verify_receipt(trace_path, receipt_path):
    """Check same bytes and count; do not infer authenticity or completeness."""
    receipt = _read_receipt(receipt_path)
    trace_sha256, ticks = _trace_identity(trace_path)
    sha_matches = trace_sha256 == receipt["trace_sha256"]
    ticks_match = ticks == receipt["ticks"]
    return {
        "receipt_schema": SCHEMA,
        "status": "matches_local_clean_stop" if sha_matches and ticks_match else "does_not_match",
        "trace_sha256": trace_sha256,
        "ticks": ticks,
        "sha256_matches": sha_matches,
        "ticks_match": ticks_match,
        **_limits(),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Exit 0 for a matching receipt, 1 for a mismatch, or 2 for unreadable or malformed inputs."))
    parser.add_argument("trace", help="local Room JSONL file")
    parser.add_argument("receipt", help="local clean-stop receipt JSON file")
    args = parser.parse_args(argv)
    try:
        report = verify_receipt(args.trace, args.receipt)
    except ReceiptError as exc:
        print(json.dumps({"receipt_schema": SCHEMA, "status": "unavailable",
                          "error": str(exc), **_limits()}, indent=2))
        return 2
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "matches_local_clean_stop" else 1


if __name__ == "__main__":
    raise SystemExit(main())
