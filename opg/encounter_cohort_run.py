"""Run a predeclared set of trace-bound studies with equal recording weights."""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from itertools import islice
import json
from pathlib import Path
from statistics import fmean

from .encounter import _digest
from .encounter_cohort_plan import build_cohort_plan, load_cohort_plan, validate_cohort_plan
from .encounter_plan import resolve_plan_cases
from .encounter_study import load_plan, run_resolved_encounter_study
from .evaluate import RUNNER_VERSION
from .scenario import BACKEND
from .study import METRICS

SCHEMA = "opg.encounter-cohort-report.v1"


def run_cohort(cohort, bindings):
    """Verify each binary trace stream and encounter plan before any simulation."""
    validate_cohort_plan(cohort)
    expected = cohort["recordings"]
    bound = list(islice(bindings, len(expected) + 1))
    if len(bound) != len(expected):
        raise ValueError("Supply exactly one trace and plan for each declared recording")
    rebuilt = build_cohort_plan([plan for _, plan in bound])
    if rebuilt != cohort:
        raise ValueError("Recording bindings do not match the declared cohort")
    by_hash = {plan["trace_sha256"]: (stream, plan) for stream, plan in bound}
    resolved = []
    for entry in expected:
        stream, plan = by_hash[entry["trace_sha256"]]
        resolved.append((entry, plan, resolve_plan_cases(stream, plan)))

    recordings = []
    for entry, plan, scenarios in resolved:
        study = run_resolved_encounter_study(scenarios, plan)
        recordings.append({
            **entry,
            "study_sha256": _digest(study),
            "summary": study["summary"],
            "pairs": study["pairs"],
        })
    mean_keys = ("baseline_mean", "candidate_mean", "mean_candidate_minus_baseline")
    return {
        "schema": SCHEMA,
        "cohort_sha256": _digest(cohort),
        "design": cohort["design"],
        "runner": RUNNER_VERSION,
        "backend": BACKEND,
        "physics_contact": "unavailable",
        "scope": "descriptive_selected_recordings_not_independent_trials",
        "weighting": "equal_per_recording_not_per_tick",
        "recordings": recordings,
        "summary": {
            "recording_count": len(recordings),
            "selected_tick_count": sum(r["summary"]["pair_count"] for r in recordings),
            "mean_of_recording_metrics": {
                metric: {
                    key: fmean(r["summary"]["metrics"][metric][key] for r in recordings)
                    for key in mean_keys
                }
                for metric in METRICS
            },
            "mean_of_recording_reaction_rates": fmean(
                r["summary"]["reaction"]["witness_rate_over_all_pairs"] for r in recordings
            ),
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cohort", type=Path, help="JSON from opg encounter-cohort-plan")
    parser.add_argument("--recording", nargs=2, action="append", metavar=("TRACE", "PLAN"),
                        required=True, type=Path, help="one explicitly bound trace and plan")
    args = parser.parse_args(argv)
    try:
        with args.cohort.open("rb") as file:
            cohort = load_cohort_plan(file)
        validate_cohort_plan(cohort)
        if len(args.recording) != len(cohort["recordings"]):
            raise ValueError("Supply exactly one trace and plan for each declared recording")
        with ExitStack() as stack:
            bindings = []
            for trace_path, plan_path in args.recording:
                with plan_path.open("rb") as file:
                    plan = load_plan(file)
                trace_stream = stack.enter_context(trace_path.open("rb"))
                bindings.append((trace_stream, plan))
            report = run_cohort(cohort, bindings)
        rendered = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except OSError:
        parser.error("Could not open or read one of the local inputs")
    except (ValueError, RuntimeError, RecursionError) as exc:
        parser.error(str(exc))
    print(rendered)


if __name__ == "__main__":
    main()
