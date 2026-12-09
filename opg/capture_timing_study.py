"""Measure rank changes under synthetic counterpart actuation lag at captured starts."""
import argparse
import json
import math
from pathlib import Path
from statistics import fmean

from . import evaluate
from .encounter import _digest
from .policy_plan import scenario_digest
from .scenario import BACKEND, STEP_SECONDS, Scenario

SCHEMA = "opg.capture-timing-study.v1"
TIE_TOLERANCE = 1e-9
_TRANSITIONS = ("strict_reversal", "stable_rank", "tie_at_both", "tie_at_zero_only",
                "tie_at_delayed_only")


def _rank(delta):
    if abs(delta) <= TIE_TOLERANCE:
        return "tie"
    return "candidate_ahead" if delta > 0 else "baseline_ahead"


def _transition(zero, shifted):
    if zero == "tie":
        return "tie_at_both" if shifted == "tie" else "tie_at_zero_only"
    if shifted == "tie":
        return "tie_at_delayed_only"
    return "stable_rank" if zero == shifted else "strict_reversal"


def _run_variant(design, scenario, variant, tick_delay):
    target = design["role"]
    policy = design[variant]
    fixed = design["fixed"]
    args = (scenario, policy, fixed) if target == "car" else (scenario, fixed, policy)
    if tick_delay == 0:
        # The reference is the ordinary evaluator, not a simulated zero-delay branch.
        result = evaluate.run(*args)
    else:
        result = evaluate.run(*args, delay=evaluate.TimingDelay(
            design["delay_role"], actuation_ticks=tick_delay,
        ))
    progress = result["metrics"]["progress"][target]["axis_progress_fraction"]
    if type(progress) not in (int, float) or not 0 <= progress <= 1 or not math.isfinite(progress):
        raise ValueError("Evaluator returned invalid target-axis progress")
    return {"target_axis_progress_fraction": progress, "result_sha256": _digest(result)}


def capture_timing_study(design_path, case_dirs):
    from .capture_timing_design import load_capture_timing_design, resolve_capture_timing_cases

    design = load_capture_timing_design(design_path)
    cohort = resolve_capture_timing_cases(design, case_dirs)
    levels = design["actuation_delays_ticks"]
    if (len(cohort) != design["case_count"] or len(cohort) != len(design["cases"])
            or not levels or levels[0] != 0):
        raise ValueError("All declared cases and the zero-delay reference are required")

    # Finish every provenance and scenario check before any simulator work.
    verified = []
    for declared, resolved in zip(design["cases"], cohort, strict=True):
        scenario = Scenario.from_manifest(resolved["scenario"])
        if (resolved["status"] != "verified_local_captured_policy_case"
                or resolved["role"] != design["role"]
                or scenario.horizon_ticks != design["horizon_ticks"]
                or resolved["trace_sha256"] != declared["trace_sha256"]
                or resolved["scenario_sha256"] != declared["scenario_sha256"]
                or resolved["capture_tick"] != declared["capture_tick"]
                or scenario.seed != declared["seed"]
                or scenario_digest(scenario) != declared["scenario_sha256"]):
            raise ValueError("Verified scenario does not match the declared case cohort")
        verified.append((declared, scenario))

    pairs = []
    for declared, scenario in verified:
        rows = []
        reference = None
        for delay_ticks in levels:
            baseline = _run_variant(design, scenario, "baseline", delay_ticks)
            candidate = _run_variant(design, scenario, "candidate", delay_ticks)
            delta = (candidate["target_axis_progress_fraction"]
                     - baseline["target_axis_progress_fraction"])
            rank = _rank(delta)
            if delay_ticks == 0:
                reference = rank
            rows.append({
                "actuation_delay_ticks": delay_ticks,
                "baseline": baseline, "candidate": candidate,
                "candidate_minus_baseline": delta,
                "rank": rank,
                "transition_from_zero": _transition(reference, rank),
            })
        pairs.append({**declared, "levels": rows})

    summary = []
    for index, ticks in enumerate(levels):
        rows = [case["levels"][index] for case in pairs]
        denominator = len(rows)
        delta_values = [row["candidate_minus_baseline"] for row in rows]
        transitions = dict.fromkeys(_TRANSITIONS, 0)
        for row in rows:
            transitions[row["transition_from_zero"]] += 1
        summary.append({
            "actuation_delay_ticks": ticks,
            "complete_pairs": denominator,
            "transition_counts": transitions,
            "ties_at_this_delay": sum(row["rank"] == "tie" for row in rows),
            "strict_reversal_fraction": transitions["strict_reversal"] / denominator,
            "mean_candidate_minus_baseline": fmean(delta_values),
            "min_candidate_minus_baseline": min(delta_values),
            "max_candidate_minus_baseline": max(delta_values),
        })
    return {
        "schema": SCHEMA,
        "status": "complete",
        "backend": BACKEND,
        "step_seconds": STEP_SECONDS,
        "design": design,
        "ranking": {
            "metric": "target_axis_progress_fraction",
            "difference": "candidate_minus_baseline",
            "absolute_tie_tolerance": TIE_TOLERANCE,
            "reversal": "opposite_non_tied_ranks_from_same_case_zero_delay",
            "denominator": "all_complete_case_pairs_at_each_delay_including_ties",
        },
        "pairs": pairs,
        "summary_by_delay": summary,
        "limits": {
            "source": "captured starts only; no recorded commands, live participants, or observed delay",
            "intervention": "synthetic actuation lag on the fixed-policy counterpart only; observation lag is zero",
            "scope": "descriptive kinematic rank sensitivity; not policy quality, generalization, or safety",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path)
    parser.add_argument("cases", metavar="CASE_DIR", nargs="+", type=Path)
    args = parser.parse_args(argv)
    try:
        report = capture_timing_study(args.design, args.cases)
        output = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (OSError, ValueError, RuntimeError, KeyError, TypeError, RecursionError, OverflowError):
        output = json.dumps({"schema": SCHEMA, "status": "invalid", "reason": "study_inputs_refused"})
        code = 2
    else:
        code = 0
    print(output)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
