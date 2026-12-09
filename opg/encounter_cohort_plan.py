"""Predeclare a matched paired-policy study across multiple local recordings."""
from __future__ import annotations

import argparse
from itertools import islice
import json
from pathlib import Path

from .encounter import _digest
from .encounter_plan import _is_digest, _validate_config, validate_plan
from .encounter_study import load_plan

SCHEMA = "opg.encounter-cohort-plan.v1"
MIN_RECORDINGS = 2
MAX_RECORDINGS = 12
MAX_TOTAL_CASES = 64
_DESIGN = ("role", "baseline", "candidate", "fixed", "seed", "horizon_ticks")
_SPEC_PREFIX = "rules-v1:"


def validate_cohort_plan(cohort):
    """Check the manifest shape, design, and canonical ordering without input I/O."""
    if (not isinstance(cohort, dict) or set(cohort) != {"schema", "recordings", "design"}
            or cohort["schema"] != SCHEMA):
        raise ValueError("Unsupported encounter cohort plan schema")
    design = cohort["design"]
    if not isinstance(design, dict) or set(design) != set(_DESIGN):
        raise ValueError("Encounter cohort design must describe one matched comparison")
    candidate = design["candidate"]
    uses_spec = isinstance(candidate, str) and candidate.startswith(_SPEC_PREFIX)
    if uses_spec and not _is_digest(candidate[len(_SPEC_PREFIX):]):
        raise ValueError("Invalid cohort declarative candidate identity")
    _validate_config([1], *(design[key] for key in _DESIGN), uses_spec=uses_spec)
    entries = cohort["recordings"]
    if not isinstance(entries, list) or not MIN_RECORDINGS <= len(entries) <= MAX_RECORDINGS:
        raise ValueError(f"Provide {MIN_RECORDINGS}..{MAX_RECORDINGS} recording plans")
    previous = None
    for entry in entries:
        if (not isinstance(entry, dict) or set(entry) != {"trace_sha256", "plan_sha256"}
                or not all(_is_digest(value) for value in entry.values())):
            raise ValueError("Invalid recording digest entry")
        trace = entry["trace_sha256"]
        if previous is not None and trace <= previous:
            raise ValueError("Recording trace SHA-256 values must be distinct and sorted")
        previous = trace


def build_cohort_plan(plans):
    """Build a path-free manifest from explicit, validated single-recording plans."""
    try:
        plans = list(islice(plans, MAX_RECORDINGS + 1))
    except TypeError as exc:
        raise ValueError("Recording plans must be iterable") from exc
    if not MIN_RECORDINGS <= len(plans) <= MAX_RECORDINGS:
        raise ValueError(f"Provide {MIN_RECORDINGS}..{MAX_RECORDINGS} recording plans")

    design, recordings, total_cases = None, {}, 0
    for plan in plans:
        validate_plan(plan)
        current = {key: plan[key] for key in _DESIGN}
        if design is None:
            design = current
        elif design != current:
            raise ValueError("Recording plans must share the same policies, role, seed and horizon")
        trace = plan["trace_sha256"]
        if trace in recordings:
            raise ValueError("Recording plans must have distinct trace SHA-256 values")
        total_cases += len(plan["cases"])
        if total_cases > MAX_TOTAL_CASES:
            raise ValueError(f"Recording plans may select at most {MAX_TOTAL_CASES} total cases")
        recordings[trace] = _digest(plan)
    return {
        "schema": SCHEMA,
        "design": design,
        "recordings": [{"trace_sha256": trace, "plan_sha256": digest}
                       for trace, digest in sorted(recordings.items())],
    }


def load_cohort_plan(stream):
    """Read one strict, bounded JSON cohort plan from a binary stream."""
    cohort = load_plan(stream)
    validate_cohort_plan(cohort)
    return cohort


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plans", metavar="PLAN", nargs="+", type=Path,
                        help="local JSON plans from opg encounter-plan")
    args = parser.parse_args(argv)
    if not MIN_RECORDINGS <= len(args.plans) <= MAX_RECORDINGS:
        parser.error(f"provide {MIN_RECORDINGS}..{MAX_RECORDINGS} recording plans")
    try:
        plans = []
        for path in args.plans:
            with path.open("rb") as source:
                plans.append(load_plan(source))
        cohort = build_cohort_plan(plans)
        print(json.dumps(cohort, indent=2, sort_keys=True, allow_nan=False))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
