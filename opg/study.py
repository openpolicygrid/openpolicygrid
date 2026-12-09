"""Run a descriptive paired study over explicit kinematic crosswalk seeds."""
from __future__ import annotations

import argparse
from itertools import islice
import json
from statistics import fmean

from .evaluate import (
    CAR_POLICIES,
    RUNNER_VERSION,
    WALKER_POLICIES,
    compare,
    compare_walkers,
)
from .scenario import BACKEND, MAX_TICKS, ROLES, Scenario

SCHEMA = "opg.study.v1"
MAX_SEEDS = 256
POLICIES = {"car": CAR_POLICIES, "walker": WALKER_POLICIES}
DEFAULTS = {"car": ("yield", "assertive", "gap"), "walker": ("gap", "walk", "yield")}
METRICS = ("dual_completion", "approximate_overlap_episodes",
           "conflict_zone_center_cooccupancy_ticks", "car_axis_progress_fraction",
           "walker_axis_progress_fraction")


def _arm_metrics(result):
    metrics = result["metrics"]
    return {
        "dual_completion": int(metrics["dual_completion"]),
        "approximate_overlap_episodes": metrics["approximate_overlap_episodes"],
        "conflict_zone_center_cooccupancy_ticks": metrics["conflict_zone_center_cooccupancy_ticks"],
        **{f"{r}_axis_progress_fraction": metrics["progress"][r]["axis_progress_fraction"]
           for r in ROLES},
    }


def _aggregate(pairs):
    summary = {}
    for metric in METRICS:
        values = [pair["candidate_minus_baseline"][metric] for pair in pairs]
        summary[metric] = {
            "baseline_mean": fmean(pair["baseline"][metric] for pair in pairs),
            "candidate_mean": fmean(pair["candidate"][metric] for pair in pairs),
            "mean_candidate_minus_baseline": fmean(values),
            "pairs_with_positive_delta": sum(d > 0 for d in values),
            "pairs_with_negative_delta": sum(d < 0 for d in values),
            "pairs_with_zero_delta": sum(d == 0 for d in values),
        }
    reacted = sum(pair["reaction_witness"] is not None for pair in pairs)
    return {
        "pair_count": len(pairs), "metrics": summary,
        "reaction": {
            "pairs_with_changed_command": sum(
                pair["first_intervention_action_difference_tick"] is not None for pair in pairs
            ),
            "pairs_with_witness": reacted,
            "witness_rate_over_all_pairs": reacted / len(pairs),
        },
    }


def paired_study(seeds, *, role="car", baseline=None, candidate=None, fixed_policy=None,
                 horizon_ticks=400):
    """Run one matched baseline/candidate pair per explicitly supplied seed."""
    try:
        seeds = tuple(islice(seeds, MAX_SEEDS + 1))
    except TypeError as exc:
        raise ValueError("seeds must be an iterable of unsigned 32-bit integers") from exc
    if not 1 <= len(seeds) <= MAX_SEEDS:
        raise ValueError(f"provide 1..{MAX_SEEDS} explicit seeds")
    if any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds):
        raise ValueError("seeds must be unsigned 32-bit integers")
    if len(set(seeds)) != len(seeds):
        raise ValueError("seeds must be distinct; duplicates would weight the same scenario twice")
    if type(horizon_ticks) is not int or not 1 <= horizon_ticks <= MAX_TICKS:
        raise ValueError(f"horizon_ticks must be an integer in 1..{MAX_TICKS}")
    if role not in ROLES:
        raise ValueError("role must be car or walker")
    fixed_role = "walker" if role == "car" else "car"
    default_baseline, default_candidate, default_fixed = DEFAULTS[role]
    baseline = default_baseline if baseline is None else baseline
    candidate = default_candidate if candidate is None else candidate
    fixed_policy = default_fixed if fixed_policy is None else fixed_policy
    for name, policy, expected_role in (
        ("baseline", baseline, role), ("candidate", candidate, role),
        ("fixed policy", fixed_policy, fixed_role),
    ):
        if type(policy) is not str or policy not in POLICIES[expected_role]:
            raise ValueError(f"{name} must be a {expected_role} policy: "
                             + ", ".join(POLICIES[expected_role]))

    comparator = compare if role == "car" else compare_walkers
    pairs = []
    for seed in seeds:
        scenario = Scenario.seeded(seed, horizon_ticks)
        result = comparator(scenario, baseline, candidate, fixed_policy)
        left = _arm_metrics(result["baseline"])
        right = _arm_metrics(result["candidate"])
        changed = result[f"first_{role}_action_difference_tick"]
        response = result[f"{fixed_role}_response"]
        # The legacy car comparer also reports noncausal mismatches. Count
        # both directions only if the unchanged role observed a different
        # counterpart state and its first changed action follows intervention.
        witness = None
        if (response is not None and changed is not None
            and response[f"after_{role}_divergence"]
            and response[f"{role}_observations_differ"]
            and response["action_tick"] > changed):
            witness = response
        pairs.append({
            "seed": seed, "scenario": scenario.manifest(),
            "baseline": left, "candidate": right,
            "candidate_minus_baseline": {metric: right[metric]-left[metric] for metric in METRICS},
            "first_intervention_action_difference_tick": changed,
            "reaction_witness": witness,
        })
    return {
        "schema": SCHEMA, "runner": RUNNER_VERSION, "backend": BACKEND,
        "physics_contact": "unavailable",
        "design": {
            "seeds": list(seeds), "horizon_ticks": horizon_ticks, "intervention_role": role,
            "baseline_policy": baseline, "candidate_policy": candidate,
            "fixed_role": fixed_role, "fixed_policy": fixed_policy,
        },
        "pairs": pairs, "summary": _aggregate(pairs),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", type=int, nargs="+", required=True, metavar="SEED",
                        help=f"1 to {MAX_SEEDS} distinct unsigned 32-bit seeds, in declared order")
    parser.add_argument("--role", choices=ROLES, default="car", help="policy role that changes")
    parser.add_argument("--baseline", help="reference policy for the chosen role")
    parser.add_argument("--candidate", help="candidate policy for the chosen role")
    parser.add_argument("--walker", choices=WALKER_POLICIES, help="fixed walker for --role car")
    parser.add_argument("--car", choices=CAR_POLICIES, help="fixed car for --role walker")
    parser.add_argument("--ticks", type=int, default=400, help="simulated ticks per arm")
    args = parser.parse_args(argv)
    if args.role == "car" and args.car is not None:
        parser.error("--car fixes the car for --role walker; use --baseline and --candidate here")
    if args.role == "walker" and args.walker is not None:
        parser.error("--walker fixes the walker for --role car; use --baseline and --candidate here")
    try:
        report = paired_study(
            args.seeds, role=args.role, baseline=args.baseline, candidate=args.candidate,
            fixed_policy=args.walker if args.role == "car" else args.car, horizon_ticks=args.ticks,
        )
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
