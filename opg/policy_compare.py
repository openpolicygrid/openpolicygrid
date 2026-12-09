"""Compare completed external-policy arms against a frozen local plan."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import stat

from .policy_offline import RESULT_SCHEMA
from .policy_plan import ARM_SCHEMA, load_plan, plan_digest, scenario_digest, validate_plan
from .scenario import BACKEND, ROLES, STEP_SECONDS, Scenario

SCHEMA = "opg.external-policy-comparison.v1"
ARMS = ("baseline", "candidate")
_MAX_RESULT_BYTES = 65536


def _exact(obj, fields):
    if type(obj) is not dict or set(obj) != set(fields.split()):
        raise ValueError("Invalid arm result fields")


def _count(value, maximum):
    return type(value) is int and 0 <= value <= maximum


def _finite(value):
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _metrics(metrics, ticks):
    _exact(metrics, "progress dual_completion approximate_overlap_episodes "
           "minimum_signed_point_to_car_box_clearance_m conflict_zone_center_cooccupancy_ticks physics_contact")
    by_role = metrics["progress"]
    if type(by_role) is not dict or set(by_role) != set(ROLES):
        raise ValueError("Invalid role progress")
    for row in by_role.values():
        _exact(row, "goal_reached completion_time_s timed_out axis_progress_fraction")
        reached, timeout = row["goal_reached"], row["timed_out"]
        completion, ratio = row["completion_time_s"], row["axis_progress_fraction"]
        if (type(reached) is not bool or type(timeout) is not bool or reached == timeout
                or not _finite(ratio) or not 0 <= ratio <= 1
                or (reached and (not _finite(completion) or not STEP_SECONDS <= completion <= round(ticks * STEP_SECONDS, 9)))
                or (not reached and completion is not None)):
            raise ValueError("Invalid role progress")
    if (metrics["dual_completion"] is not all(row["goal_reached"] for row in by_role.values())
            or not _count(metrics["approximate_overlap_episodes"], ticks + 1)
            or not _count(metrics["conflict_zone_center_cooccupancy_ticks"], ticks)
            or not _finite(metrics["minimum_signed_point_to_car_box_clearance_m"])
            or metrics["physics_contact"] != "unavailable"):
        raise ValueError("Invalid outcome metrics")
    return metrics


def _validated_arm(plan, digest, arm):
    _exact(arm, "schema plan_sha256 arm label steps status result")
    name, ticks = arm["arm"], plan["horizon_ticks"]
    if (arm["schema"] != ARM_SCHEMA or arm["plan_sha256"] != digest or name not in ARMS
            or arm["label"] != plan["arms"][name] or arm["status"] != "complete"
            or type(arm["steps"]) is not int or arm["steps"] != ticks):
        raise ValueError("Arm does not match the completed plan contract")
    run = arm["result"]
    _exact(run, "schema backend scope wire_schema external_role external_identity fixed_opposite_policy "
           "abstention decisions abstentions scenario_sha256 outcome")
    if (run["schema"] != RESULT_SCHEMA or run["backend"] != BACKEND
            or run["scope"] != "fresh_scoped_kinematic_simulation" or run["wire_schema"] != plan["wire_schema"]
            or run["external_role"] != plan["role"] or run["external_identity"] != "not_verified"
            or run["fixed_opposite_policy"] != plan["fixed_opposite_policy"]
            or run["abstention"] != "neutral_brake_or_stop" or type(run["decisions"]) is not int
            or run["decisions"] != ticks or not _count(run["abstentions"], ticks)
            or run["scenario_sha256"] != plan["scenario_sha256"]):
        raise ValueError("Run settings do not match the plan")
    outcome = run["outcome"]
    _exact(outcome, "runner scenario policies metrics")
    manifest = outcome["scenario"]
    scenario = Scenario.from_manifest(manifest)
    role = plan["role"]
    other = "walker" if role == "car" else "car"
    seed_key = f"opg.reactive.local.v1:{scenario.seed}:{role}".encode("ascii")
    observed_policy = {"kind": "local", "name": "external-pipe",
                       "seed": int.from_bytes(hashlib.sha256(seed_key).digest()[:8], "big")}
    if (outcome["runner"] != plan["runner"] or scenario.seed != plan["seed"]
            or scenario.horizon_ticks != ticks or manifest != scenario.manifest()
            or scenario_digest(scenario) != plan["scenario_sha256"]
            or scenario_digest(manifest) != plan["scenario_sha256"]
            or outcome["policies"] != {role: observed_policy, other: plan["fixed_opposite_policy"]}):
        raise ValueError("Outcome does not match the plan")
    return name, {"label": arm["label"], "steps": ticks, "abstentions": run["abstentions"],
                  "metrics": _metrics(outcome["metrics"], ticks)}


def _delta(baseline, candidate):
    left, right = baseline["metrics"], candidate["metrics"]
    fields = ("dual_completion", "approximate_overlap_episodes",
              "minimum_signed_point_to_car_box_clearance_m", "conflict_zone_center_cooccupancy_ticks")
    result = {field: right[field] - left[field] for field in fields}
    if not all(_finite(value) for value in result.values()):
        raise ValueError("Invalid paired metric difference")
    result["progress"] = {}
    for role in ROLES:
        a, b = left["progress"][role], right["progress"][role]
        result["progress"][role] = {
            "axis_progress_fraction": b["axis_progress_fraction"] - a["axis_progress_fraction"],
            "goal_reached": b["goal_reached"] - a["goal_reached"],
            "completion_time_s": (None if a["completion_time_s"] is None or b["completion_time_s"] is None
                                  else b["completion_time_s"] - a["completion_time_s"]),
        }
    result["abstentions"] = candidate["abstentions"] - baseline["abstentions"]
    return result


def compare_arms(plan, *arms):
    """Compare one exact fresh scenario; missing evidence receives no score."""
    validate_plan(plan)
    digest = plan_digest(plan)
    if len(arms) > len(ARMS):
        raise ValueError("Too many arm results")
    bound = {}
    for raw in arms:
        name, arm = _validated_arm(plan, digest, raw)
        if name in bound:
            raise ValueError("Duplicate arm result")
        bound[name] = arm
    missing = [name for name in ARMS if name not in bound]
    report = {
        "schema": SCHEMA, "status": "incomplete" if missing else "complete", "plan_sha256": digest,
        "scope": "descriptive_pair_from_one_kinematic_start", "controller_identity": "operator_declaration_only",
        "physics_contact": "unavailable", "missing_arms": missing,
    }
    if not missing:
        report["arms"] = {name: bound[name] for name in ARMS}
        report["candidate_minus_baseline"] = _delta(bound["baseline"], bound["candidate"])
    return report


def _unique(rows):
    obj = {}
    for name, value in rows:
        if name in obj:
            raise ValueError("Duplicate JSON key")
        obj[name] = value
    return obj


def _reject_constant(_):
    raise ValueError("Invalid JSON number")


def load_arm(path):
    """Read bounded UTF-8 JSON from an explicit ordinary file."""
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Arm input must be a regular file")
        data = stream.read(_MAX_RESULT_BYTES + 1)
    if len(data) > _MAX_RESULT_BYTES:
        raise ValueError("Arm result exceeds size limit")
    return json.loads(data.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_reject_constant)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("plan", type=Path)
    cli.add_argument("results", type=Path, nargs="*")
    args = cli.parse_args(argv)
    try:
        if len(args.results) > len(ARMS):
            raise ValueError("Too many arm results")
        report = compare_arms(load_plan(args.plan), *(load_arm(p) for p in args.results))
        code = 0 if report["status"] == "complete" else 1
    except (ValueError, OSError, TypeError, KeyError, RecursionError, OverflowError):
        report = {"schema": SCHEMA, "status": "invalid", "reason": "comparison_inputs_refused"}
        code = 2
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
