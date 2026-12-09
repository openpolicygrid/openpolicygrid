"""Predeclare a train/holdout split of local exports by recording digest."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .decision_export import MAX_ROWS, _bad_constant, _unique_keys
from .issued_decision_export import EXCLUSIONS, PROVENANCE as _PROVENANCE, SCHEMA as EXPORT_SCHEMA, validate_issued_row
from .scenario import BACKEND, GEOMETRY, ROAD, ROLES, STEP_SECONDS


SCHEMA = "opg.decision-split.v1"
MAX_EXPORT_BYTES = 8 * 1024 * 1024
MAX_EXPORTS = 24
_KEYS = {"schema", "backend", "step_seconds", "trace_sha256", "observation_provenance",
         "role_filter", "rows", "exclusions"}
_SHA = re.compile(r"[0-9a-f]{64}")


def _load_export(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        state = os.fstat(stream.fileno())
        if not stat.S_ISREG(state.st_mode) or state.st_size > MAX_EXPORT_BYTES:
            raise ValueError("Expected a bounded regular export")
        data = stream.read(MAX_EXPORT_BYTES + 1)
    if len(data) > MAX_EXPORT_BYTES:
        raise ValueError("Export exceeds the input limit")
    return json.loads(data, object_pairs_hook=_unique_keys, parse_constant=_bad_constant)


def _checked_export(export):
    if (type(export) is not dict or set(export) != _KEYS or export["schema"] != EXPORT_SCHEMA
            or export["backend"] != BACKEND or export["step_seconds"] != STEP_SECONDS
            or export["observation_provenance"] != _PROVENANCE
            or export["role_filter"] not in ROLES or type(export["trace_sha256"]) is not str
            or _SHA.fullmatch(export["trace_sha256"]) is None):
        raise ValueError("Expected a versioned issued export with an explicit role filter")
    rows, exclusions = export["rows"], export["exclusions"]
    if type(rows) is not list or not 1 <= len(rows) <= MAX_ROWS:
        raise ValueError("Each export must contain at least one usable issued row")
    if (type(exclusions) is not dict or set(exclusions) != set(EXCLUSIONS)
            or any(type(value) is not int or not 0 <= value < 2**63
                   for value in exclusions.values())):
        raise ValueError("Invalid export counts")
    if exclusions.get("row_limit", 0):
        raise ValueError("Split requires uncapped exports; raise the export limit or use a shorter recording")
    role = export["role_filter"]
    previous = 0
    for row in rows:
        validate_issued_row(row, role=role)
        applied = row["applied_tick"]
        if row["role"] != role or applied <= previous:
            raise ValueError("Expected unique, ascending action ticks for the selected role")
        if row["observation"]["road"] not in (ROAD, GEOMETRY):
            raise ValueError("Unexpected observation geometry")
        previous = applied
    encoded = json.dumps(export, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    entry = {"trace_sha256": export["trace_sha256"],
             "export_sha256": hashlib.sha256(encoded).hexdigest(), "row_count": len(rows)}
    return role, entry


def build_split(train, holdout):
    """Read explicit local paths and bind whole exports to two disjoint groups."""
    if not train or not holdout or len(train) + len(holdout) > MAX_EXPORTS:
        raise ValueError(f"Provide at least one export per partition and at most {MAX_EXPORTS} total")
    seen, groups = set(), {}
    expected_role = None
    for group, paths in (("train", train), ("holdout", holdout)):
        entries = []
        for path in paths:
            role, entry = _checked_export(_load_export(path))
            if expected_role is None:
                expected_role = role
            if role != expected_role:
                raise ValueError("Every export must use the same role filter")
            trace = entry["trace_sha256"]
            if trace in seen:
                raise ValueError("A recording digest appeared more than once")
            seen.add(trace)
            entries.append(entry)
        groups[group] = sorted(entries, key=lambda item: item["trace_sha256"])
    return {"schema": SCHEMA, "profile": {"backend": BACKEND, "step_seconds": STEP_SECONDS,
                                         "role": expected_role, "observation_provenance": _PROVENANCE},
            "partitions": groups,
            "scope": "disjoint_declared_exact_trace_digests_not_independence_or_authenticity"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--train", action="append", type=Path, required=True)
    parser.add_argument("--holdout", action="append", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        plan = build_split(args.train, args.holdout)
    except OSError:
        parser.error("Could not read a local export")
    except (UnicodeError, RecursionError, TypeError, KeyError, OverflowError):
        parser.error("Malformed local issued export")
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(plan, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
