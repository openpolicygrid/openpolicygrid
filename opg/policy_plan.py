"""Freeze a matched external-policy experiment before either arm runs."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import sys

from .evaluate import CAR_POLICIES, RUNNER_VERSION, WALKER_POLICIES
from .policy_wire import SCHEMA as WIRE_SCHEMA
from .scenario import GEOMETRY, MAX_TICKS, Scenario

PLAN_SCHEMA = "opg.external-policy-plan.v1"
ARM_SCHEMA = "opg.external-policy-arm.v1"
MAX_SCENARIO_BYTES = 16 * 1024
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", re.ASCII)
_SHA256 = re.compile(r"[0-9a-f]{64}", re.ASCII)


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate scenario key")
        result[key] = value
    return result


def _invalid_constant(_value):
    raise ValueError("Invalid scenario number")


def _keys(value, expected):
    if type(value) is not dict or set(value) != expected:
        raise ValueError("Invalid scenario shape")


def _load_json(path):
    flags = os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Scenario must be a bounded regular file")
        raw = stream.read(MAX_SCENARIO_BYTES + 1)
    if len(raw) > MAX_SCENARIO_BYTES:
        raise ValueError("Scenario file is too large")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys,
                      parse_constant=_invalid_constant)


def load_scenario(path):
    data = _load_json(path)
    _keys(data, {"schema", "backend", "step_seconds", "seed", "horizon_ticks",
                 "road", "initial", "goals", "source"})
    _keys(data["initial"], {"car", "walker"})
    _keys(data["goals"], {"car_x", "walker_y"})
    _keys(data["road"], set(GEOMETRY))
    if any(type(value) not in (int, float) for value in data["road"].values()):
        raise ValueError("Invalid road geometry")
    return Scenario.from_manifest(data)


def _digest(value):
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def scenario_digest(scenario):
    """Hash the canonical JSON of a validated scenario or its manifest."""
    return _digest(scenario.manifest() if isinstance(scenario, Scenario) else scenario)


def validate_plan(plan):
    _keys(plan, {"schema", "scenario_sha256", "seed", "horizon_ticks", "role",
                 "fixed_opposite_policy", "wire_schema", "runner", "arms"})
    _keys(plan["arms"], {"baseline", "candidate"})
    role = plan["role"]
    policies = WALKER_POLICIES if role == "car" else CAR_POLICIES
    baseline, candidate = plan["arms"]["baseline"], plan["arms"]["candidate"]
    if (plan["schema"] != PLAN_SCHEMA or plan["wire_schema"] != WIRE_SCHEMA
            or plan["runner"] != RUNNER_VERSION or role not in ("car", "walker")
            or type(plan["fixed_opposite_policy"]) is not str
            or plan["fixed_opposite_policy"] not in policies
            or type(plan["scenario_sha256"]) is not str
            or not _SHA256.fullmatch(plan["scenario_sha256"])
            or type(plan["seed"]) is not int or not 0 <= plan["seed"] < 2**32
            or type(plan["horizon_ticks"]) is not int
            or not 1 <= plan["horizon_ticks"] <= MAX_TICKS
            or any(type(label) is not str or not _LABEL.fullmatch(label)
                   for label in (baseline, candidate))
            or baseline == candidate):
        raise ValueError("Invalid external comparison plan")
    return plan


def load_plan(path):
    return validate_plan(_load_json(path))


def plan_digest(plan):
    return _digest(validate_plan(plan))


def build_plan(role, scenario, *, fixed, baseline_label, candidate_label):
    return validate_plan({"schema": PLAN_SCHEMA, "scenario_sha256": scenario_digest(scenario),
                          "seed": scenario.seed, "horizon_ticks": scenario.horizon_ticks,
                          "role": role, "fixed_opposite_policy": fixed, "wire_schema": WIRE_SCHEMA,
                          "runner": RUNNER_VERSION,
                          "arms": {"baseline": baseline_label, "candidate": candidate_label}})


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--fixed", required=True)
    parser.add_argument("--baseline-label", required=True)
    parser.add_argument("--candidate-label", required=True)
    args = parser.parse_args(argv)
    try:
        plan = build_plan(args.role, load_scenario(args.scenario), fixed=args.fixed,
                          baseline_label=args.baseline_label, candidate_label=args.candidate_label)
    except (ValueError, RecursionError, TypeError, OverflowError, OSError):
        print("policy-plan: scenario or plan settings refused", file=sys.stderr)
        return 2
    print(json.dumps(plan, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
