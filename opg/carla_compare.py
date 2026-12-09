"""Compare two internally consistent CARLA sessions from matched observed starts."""

import argparse
import json
import math
from pathlib import Path

from .carla_episode_check import SESSION_SCHEMA, _read_local, check_episode, load_result
from .carla_plan import load_plan_document, plan_digest

SCHEMA = "opg.carla-compare.v1"
ROLES = ("car", "walker")
_MAX_TOLERANCE = {"position_m": 1.0, "yaw_rad": 0.25, "speed_mps": 1.0}


def compare_sessions(plan, baseline, candidate, *, role, position_tolerance,
                     yaw_tolerance, speed_tolerance):
    """Gate saved session comparisons without replaying or authenticating them."""
    if role not in ROLES:
        raise ValueError("Invalid intervention role")
    tolerances = {"position_m": position_tolerance, "yaw_rad": yaw_tolerance,
                  "speed_mps": speed_tolerance}
    if any(type(v) not in (int, float) or not 0 <= v <= _MAX_TOLERANCE[k]
           for k, v in tolerances.items()):
        raise ValueError("Invalid start tolerance")
    reports = (baseline, candidate)
    for report in reports:
        if type(report) is not dict or report.get("schema") != SESSION_SCHEMA:
            raise ValueError("A complete session wrapper is required for each arm")
        check_episode(plan, report)
    peer = "walker" if role == "car" else "car"
    left, right = (report["episode"] for report in reports)
    left_labels, right_labels = (report["declared_policies"] for report in reports)
    reasons = []
    if baseline["observed_backend"] != candidate["observed_backend"]:
        reasons.append("backend_build_or_map_mismatch")
    if left_labels[peer] != right_labels[peer]:
        reasons.append("counterpart_label_mismatch")
    if left_labels[role] == right_labels[role]:
        reasons.append("intervention_labels_not_distinct")

    differences = {}
    for actor in ROLES:
        a, b = (episode["ticks"][0]["observations"][actor]["ego"]
                for episode in (left, right))
        distance = {
            "position_m": math.hypot(b["x"] - a["x"], b["y"] - a["y"]),
            "yaw_rad": abs(math.remainder(math.remainder(b["yaw"], math.tau)
                                          - math.remainder(a["yaw"], math.tau), math.tau)),
            "speed_mps": abs(b["speed"] - a["speed"]),
        }
        differences[actor] = distance
        if any(distance[key] > limit for key, limit in tolerances.items()):
            reasons.append(f"{actor}_post_prime_start_mismatch")

    result = {
        "schema": SCHEMA, "status": "not_comparable" if reasons else "comparable",
        "plan_sha256": plan_digest(plan), "intervention_role": role,
        "start_tolerances": tolerances, "reasons": reasons,
        "authenticity": "not_established", "live_carla_validation": "not_established",
        "physical_contact": "not_assessed",
    }
    if not reasons:
        baseline_ticks, candidate_ticks = (episode["first_goal_ticks"] for episode in (left, right))
        result["post_prime_start_differences"] = differences
        result["first_2d_threshold_ticks"] = {
            "baseline": baseline_ticks, "candidate": candidate_ticks,
            "candidate_minus_baseline": {
                actor: candidate_ticks[actor] - baseline_ticks[actor]
                if None not in (candidate_ticks[actor], baseline_ticks[actor]) else None
                for actor in ROLES
            },
        }
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("baseline_session", type=Path)
    parser.add_argument("candidate_session", type=Path)
    parser.add_argument("--role", choices=ROLES, required=True)
    parser.add_argument("--start-position-tolerance", type=float, required=True)
    parser.add_argument("--start-yaw-tolerance", type=float, required=True)
    parser.add_argument("--start-speed-tolerance", type=float, required=True)
    args = parser.parse_args(argv)
    try:
        # Fix round 10 (Sol r10 residual b): load the stored plan
        # document verbatim, like the episode-check CLI, so
        # legacy v1 sessions bound before yaw canonicalization
        # verify here too; load_plan() normalized stored yaw
        # -10.0 to 350.0 first and orphaned those receipts.
        report = compare_sessions(
            _read_local(args.plan, load_plan_document), _read_local(args.baseline_session, load_result),
            _read_local(args.candidate_session, load_result), role=args.role,
            position_tolerance=args.start_position_tolerance,
            yaw_tolerance=args.start_yaw_tolerance, speed_tolerance=args.start_speed_tolerance,
        )
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        parser.exit(2, "CARLA comparison refused the supplied files or evidence.\n")
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return 0 if report["status"] == "comparable" else 1


if __name__ == "__main__":
    raise SystemExit(main())
