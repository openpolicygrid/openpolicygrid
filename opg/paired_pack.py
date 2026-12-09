"""Package existing exact capture evidence without running a simulator."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .paired_verify import SCHEMA, _REQUIRED, verify_paired_reference
from .trial_audit import audit_trial


_OUTPUTS = ("trace.jsonl", "receipt.json", "capture-ticket.json", "capture-study.json")


def _read(path, limit):
    path = Path(path)
    if not path.name or path.name in (".", ".."):
        raise _Problem("unsafe_file")
    fd = _open_directory(path.parent)
    try:
        data, _ = _read_file(fd, path.name, limit, keep=True)
        return bytes(data)
    finally:
        os.close(fd)


def _encode(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _publish(output, files):
    """Only create a new directory in a verified local parent; never replace."""
    path = Path(output)
    if not path.name or path.name in (".", ".."):
        raise _Problem("unsafe_output")
    parent = _open_directory(path.parent)
    try:
        try:
            os.mkdir(path.name, mode=0o700, dir_fd=parent)
        except FileExistsError:
            raise _Problem("output_exists") from None
        fd = os.open(path.name, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                     dir_fd=parent)
        written = []
        try:
            for name, raw in files.items():
                item = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                               0o600, dir_fd=fd)
                written.append(name)
                with os.fdopen(item, "wb") as stream:
                    stream.write(raw)
        except OSError:
            # Only names created exclusively by this call are cleanup targets.
            for name in reversed(written):
                try:
                    os.unlink(name, dir_fd=fd)
                except OSError:
                    pass
            try:
                if _identity(os.fstat(fd))[:2] == _identity(os.stat(
                        path.name, dir_fd=parent, follow_symlinks=False))[:2]:
                    os.rmdir(path.name, dir_fd=parent)
            except OSError:
                pass
            raise
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def pack_paired_reference(trace, receipt, ticket, capture_study, output):
    """Snapshot four local files, derive the audit, verify, then create a bundle."""
    files = {name: _read(path, _REQUIRED[name])
             for name, path in zip(_OUTPUTS, (trace, receipt, ticket, capture_study), strict=True)}
    audit = audit_trial(io.BytesIO(files["trace.jsonl"]))
    if audit["status"] != "paired_start_recorded":
        raise _Problem("trial_start_not_established")
    # The verifier only permits this status if the supplied receipt binds the
    # very same trace bytes and tick count. Nothing is published before it passes.
    audit["receipt_status"] = "matches_local_clean_stop"
    files["trial-audit.json"] = _encode(audit)
    files["manifest.json"] = _encode({"schema": SCHEMA, "files": {
        name: hashlib.sha256(raw).hexdigest() for name, raw in files.items()
    }})
    with TemporaryDirectory(prefix="opg-paired-pack-") as stage:
        # macOS may alias its system temp root; resolve our own temporary
        # directory only, never supplied paths.
        stage = Path(stage).resolve()
        for name, raw in files.items():
            (stage / name).write_bytes(raw)
        verified = verify_paired_reference(stage)
    if verified["status"] != "verified_local_integrity":
        raise _Problem(verified.get("reason", "invalid_artifact_or_binding"),
                       unavailable=verified["status"] == "unavailable")
    _publish(output, files)
    return {"schema": "opg.paired-pack.v1", "status": "packed", "tick": verified["tick"],
            "trace_sha256": verified["trace_sha256"],
            "policy_outcomes": "not_recomputed", "authenticity": "not_verified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("trace", "receipt", "ticket", "capture_study", "output"):
        parser.add_argument(name)
    args = parser.parse_args(argv)
    try:
        report = pack_paired_reference(args.trace, args.receipt, args.ticket,
                                       args.capture_study, args.output)
    except _Problem as exc:
        report = {"schema": "opg.paired-pack.v1", "status": "unavailable" if exc.unavailable else "refused",
                  "reason": exc.code}
    except OSError:
        report = {"schema": "opg.paired-pack.v1", "status": "unavailable", "reason": "local_io_failed"}
    except (ValueError, TypeError, KeyError, RecursionError):
        report = {"schema": "opg.paired-pack.v1", "status": "refused", "reason": "invalid_artifact_or_binding"}
    print(json.dumps(report, sort_keys=True, indent=2))
    return {"packed": 0, "refused": 1, "unavailable": 2}[report["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
