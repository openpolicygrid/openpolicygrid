"""Check a local evidence bundle against its own unsigned manifest."""

import argparse
import errno
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import stat

_MANIFEST = "manifest.json"
_REQUIRED = "trace-audit.json"
_SECTIONS = {
    "timing_summary": ("timing-summary.json", frozenset({
        "included", "not_requested", "timing_schema_unavailable",
        "timing_rows_missing_or_invalid",
    })),
    "kinematic_encounter": ("encounter-comparison.json", frozenset({
        "included", "not_requested", "kinematic_trace_required",
        "exportable_kinematic_snapshot_unavailable",
    })),
    "clean_stop_receipt": ("clean-stop-verification.json", frozenset({"included"})),
}
_REPORTS = frozenset({_REQUIRED, *(name for name, _ in _SECTIONS.values())})
_ALLOWED = _REPORTS | {_MANIFEST}
_MANIFEST_LIMIT = 64 * 1024
_REPORT_LIMIT = 16 * 1024 * 1024
_BLOCK = 64 * 1024
_DIGEST = re.compile(r"[0-9a-f]{64}")


class _Problem(Exception):
    def __init__(self, code, *, unavailable=False):
        self.code = code
        self.unavailable = unavailable
        super().__init__(code)


def _safe_open_supported():
    return (
        all(hasattr(os, flag) for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK"))
        and os.open in os.supports_dir_fd and os.stat in os.supports_dir_fd
        and os.stat in os.supports_follow_symlinks and os.scandir in os.supports_fd
    )


def _open_directory(path):
    """Walk a user-chosen path without following any symlink component."""
    if not _safe_open_supported():
        raise _Problem("safe_open_unsupported", unavailable=True)
    path = Path(path)
    if ".." in path.parts or (path.is_absolute() and path.anchor not in ("/", "//")):
        raise _Problem("unsafe_directory")
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = None
    try:
        fd = os.open(path.anchor or ".", flags)
        for part in path.parts[1 if path.is_absolute() else 0:]:
            next_fd = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = next_fd
        result, fd = fd, None
        return result
    except OSError as exc:
        if exc.errno in (errno.ENOTDIR, errno.ELOOP):
            raise _Problem("unsafe_directory") from None
        raise _Problem("directory_unavailable", unavailable=True) from None
    finally:
        if fd is not None:
            os.close(fd)


def _entries(fd):
    # Only five names can be valid. Scanning stops on the first unexpected
    # entry, without allocating a list proportional to arbitrary directory size.
    listed = set()
    with os.scandir(fd) as records:
        for item in records:
            if item.name not in _ALLOWED:
                raise _Problem("unexpected_entries")
            listed.add(item.name)
    return listed


def _identity(info):
    return (
        info.st_dev, info.st_ino, info.st_mode, info.st_nlink,
        info.st_size, info.st_mtime_ns, info.st_ctime_ns,
    )


def _read_file(dir_fd, name, limit, *, keep=False):
    try:
        entry = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
        if not stat.S_ISREG(entry.st_mode) or entry.st_nlink != 1:
            raise _Problem("unsafe_file")
        if entry.st_size > limit:
            raise _Problem("file_too_large")
        # O_NONBLOCK prevents a raced FIFO replacement from hanging the open.
        file_fd = os.open(
            name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=dir_fd,
        )
        try:
            expected = _identity(entry)
            if _identity(os.fstat(file_fd)) != expected:
                raise _Problem("bundle_changed")
            digest, total = hashlib.sha256(), 0
            content = bytearray() if keep else None
            while True:
                chunk = os.read(file_fd, min(_BLOCK, limit + 1 - total))
                if not chunk:
                    break
                total += len(chunk)
                if total > limit:
                    raise _Problem("file_too_large")
                digest.update(chunk)
                if keep:
                    content.extend(chunk)
            if (
                total != entry.st_size or _identity(os.fstat(file_fd)) != expected
                or _identity(os.stat(name, dir_fd=dir_fd, follow_symlinks=False)) != expected
            ):
                raise _Problem("bundle_changed")
            return content if keep else digest.hexdigest(), expected
        finally:
            os.close(file_fd)
    except FileNotFoundError:
        raise _Problem("missing_file") from None
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise _Problem("unsafe_file") from None
        raise _Problem("file_unavailable", unavailable=True) from None


def _unique_object(items):
    obj = {}
    for key, value in items:
        if key in obj:
            raise ValueError("duplicate key")
        obj[key] = value
    return obj


def _bad_constant(_value):
    raise ValueError("nonfinite number")


def _is_digest(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _parse_manifest(raw):
    try:
        obj = json.loads(
            raw.decode("utf-8"), object_pairs_hook=_unique_object,
            parse_constant=_bad_constant,
        )
    except (ValueError, RecursionError):
        raise _Problem("manifest_invalid_json") from None
    if not isinstance(obj, dict) or type(obj.get("evidence_schema")) is not int or obj["evidence_schema"] != 1:
        raise _Problem("manifest_schema_unsupported")
    if not _is_digest(obj.get("trace_sha256")):
        raise _Problem("manifest_source_digest_invalid")
    files = obj.get("files")
    if (
        not isinstance(files, dict) or _REQUIRED not in files
        or not files.keys() <= _REPORTS or not all(map(_is_digest, files.values()))
    ):
        raise _Problem("manifest_reports_invalid")
    sections = obj.get("sections")
    if (
        not isinstance(sections, dict) or not sections.keys() <= _SECTIONS.keys()
        or not {"timing_summary", "kinematic_encounter"} <= sections.keys()
    ):
        raise _Problem("manifest_sections_invalid")
    for section, (file, statuses) in _SECTIONS.items():
        value = sections.get(section)
        if (section in sections and (not isinstance(value, str) or value not in statuses)
                or (value == "included") != (file in files)):
            raise _Problem("manifest_sections_invalid")
    return files


def _result():
    return {
        "verification_schema": 1,
        "status": "matches_manifest",
        "manifest": "not_checked",
        "reports": {},
        "findings": [],
        "scope": "local_manifest_and_listed_report_bytes_only",
        "trace_source_verified": False,
        "manifest_authenticity_verified": False,
        "report_claims_verified": False,
        "recording_completeness_verified": False,
        "sensor_completeness_verified": False,
        "physical_behavior_verified": False,
    }


def _record(result, code, *, unavailable=False):
    if code not in result["findings"]:
        result["findings"].append(code)
    if not unavailable:
        result["status"] = "invalid_bundle"
    elif result["status"] != "invalid_bundle":
        result["status"] = "unreadable_bundle"


def _check(fd, path, result):
    directory = _identity(os.fstat(fd))
    listed = _entries(fd)
    try:
        raw, initial_manifest = _read_file(fd, _MANIFEST, _MANIFEST_LIMIT, keep=True)
        files = _parse_manifest(raw)
    except _Problem as exc:
        result["manifest"] = exc.code
        raise
    result["manifest"] = "integrity_fields_valid"
    if listed - (files.keys() | {_MANIFEST}):
        raise _Problem("unexpected_entries")
    signatures = {_MANIFEST: initial_manifest}
    for name in sorted(files):
        try:
            digest, signatures[name] = _read_file(fd, name, _REPORT_LIMIT)
        except _Problem as exc:
            result["reports"][name] = exc.code
            _record(result, "report_" + exc.code, unavailable=exc.unavailable)
        else:
            if hmac.compare_digest(digest, files[name]):
                result["reports"][name] = "matches_manifest"
            else:
                result["reports"][name] = "hash_mismatch"
                _record(result, "report_hash_mismatch")
    # Check that names still point to the same final objects and that the
    # selected directory was not swapped out during verification.
    try:
        if listed != _entries(fd) or _identity(os.fstat(fd)) != directory:
            raise _Problem("bundle_changed")
        for name, signature in signatures.items():
            if _identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != signature:
                raise _Problem("bundle_changed")
        current_fd = _open_directory(path)
        try:
            if _identity(os.fstat(current_fd)) != directory:
                raise _Problem("bundle_changed")
        finally:
            os.close(current_fd)
    except (_Problem, OSError):
        raise _Problem("bundle_changed") from None


def verify(directory):
    """Return fixed-schema local integrity results without changing the bundle."""
    result = _result()
    fd = None
    try:
        fd = _open_directory(directory)
        _check(fd, directory, result)
    except _Problem as exc:
        _record(result, exc.code, unavailable=exc.unavailable)
    except (OSError, ValueError):
        _record(result, "directory_unavailable", unavailable=True)
    finally:
        if fd is not None:
            os.close(fd)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path, help="saved local Room evidence bundle directory")
    result = verify(parser.parse_args(argv).directory)
    print(json.dumps(result, indent=2, sort_keys=True))
    return {"matches_manifest": 0, "invalid_bundle": 1, "unreadable_bundle": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
