"""Compare policies on declared, named kinematic crosswalk fixtures."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
from pathlib import Path
import re

from .evaluate import CAR_POLICIES, RUNNER_VERSION, WALKER_POLICIES, compare, compare_walkers
from .scenario import BACKEND, GEOMETRY, ROLES, Pose, Scenario

MANIFEST_SCHEMA = "opg.scenario-suite.v1"
REPORT_SCHEMA = "opg.scenario-suite-report.v1"
ORIGIN = "designed_kinematic_fixtures"
MAX_CASES = 32
MAX_MANIFEST_BYTES = 256 * 1024
POLICIES = {"car": CAR_POLICIES, "walker": WALKER_POLICIES}
DEFAULTS = {"car": ("yield", "assertive", "gap"), "walker": ("gap", "walk", "yield")}
_CASE_ID = re.compile(r"[a-z][a-z0-9]*(?:-[a-z0-9]+)*")


def _object(value, keys, field):
    if type(value) is not dict or set(value) != set(keys):
        raise ValueError(f"{field} must contain exactly: {', '.join(keys)}")


def _design(role, baseline=None, candidate=None, fixed_policy=None):
    if role not in ROLES:
        raise ValueError("intervention_role must be car or walker")
    fixed_role = "walker" if role == "car" else "car"
    left, right, fixed = DEFAULTS[role]
    design = {
        "intervention_role": role,
        "baseline_policy": left if baseline is None else baseline,
        "candidate_policy": right if candidate is None else candidate,
        "fixed_role": fixed_role,
        "fixed_policy": fixed if fixed_policy is None else fixed_policy,
    }
    for name, expected_role in (("baseline_policy", role), ("candidate_policy", role),
                                ("fixed_policy", fixed_role)):
        policy = design[name]
        if type(policy) is not str or policy not in POLICIES[expected_role]:
            raise ValueError(f"{name} must be a {expected_role} policy: "
                             + ", ".join(POLICIES[expected_role]))
    return design


def example_suite(*, role="car", baseline=None, candidate=None, fixed_policy=None):
    """Build a concrete manifest without sampling or searching for outcomes."""
    examples = (
        ("early-pedestrian", "The pedestrian has entered the crossing while the car is distant.",
         Pose(-24.0, -1.8, 0.0, 0.0), Pose(0.0, -2.4, math.pi / 2, 0.0)),
        ("late-pedestrian", "A moving car is on approach while the pedestrian is well back from the curb.",
         Pose(-12.5, -1.8, 0.0, 5.0), Pose(0.0, -8.0, math.pi / 2, 0.0)),
        ("close-ambiguous", "The car is close and moving slowly; the pedestrian is just short of the curb.",
         Pose(-5.7, -1.8, 0.0, 1.8), Pose(0.0, -4.15, math.pi / 2, 0.0)),
        ("occupied-approach", "A moving car is close to a pedestrian already in the crossing.",
         Pose(-6.5, -1.8, 0.0, 4.5), Pose(0.0, -2.5, math.pi / 2, 0.0)),
    )
    return {
        "schema": MANIFEST_SCHEMA,
        "origin": ORIGIN,
        "design": _design(role, baseline, candidate, fixed_policy),
        "cases": [
            {"case_id": case_id, "description": description,
             "scenario": Scenario(0, car, walker).manifest()}
            for case_id, description, car, walker in examples
        ],
    }


def _validate_scenario(data):
    _object(data, ("schema", "backend", "step_seconds", "seed", "horizon_ticks",
                   "road", "initial", "goals", "source"), "scenario")
    _object(data["road"], tuple(GEOMETRY), "scenario road")
    _object(data["initial"], ROLES, "scenario initial poses")
    for role in ROLES:
        _object(data["initial"][role], ("x", "y", "yaw", "speed"), f"{role} pose")
    _object(data["goals"], ("car_x", "walker_y"), "scenario goals")
    if data["source"] != {"kind": "seeded"}:
        raise ValueError("suite cases must supply initial conditions, not an imported trace")
    scenario = Scenario.from_manifest(data)
    if any(type(data["road"][key]) not in (int, float) for key in GEOMETRY):
        raise ValueError("scenario road geometry must be numeric")
    if not (-GEOMETRY["half_width"] <= scenario.car.y <= 0.0
            and scenario.car.x < -GEOMETRY["crossing_half_width"]
            and math.cos(scenario.car.yaw) >= math.cos(math.pi / 8)
            and abs(scenario.walker.x) <= GEOMETRY["crossing_half_width"]
            and scenario.walker.y <= GEOMETRY["half_width"]):
        raise ValueError("suite starts require a west-approach car in the eastbound lane "
                         "and a pedestrian in the crosswalk corridor at/before the far curb")
    return scenario


def _validate_manifest(data):
    _object(data, ("schema", "origin", "design", "cases"), "suite manifest")
    if data["schema"] != MANIFEST_SCHEMA or data["origin"] != ORIGIN:
        raise ValueError("unsupported scenario-suite schema or origin")
    options = data["design"]
    _object(options, ("intervention_role", "baseline_policy", "candidate_policy",
                      "fixed_role", "fixed_policy"), "design")
    design = _design(options["intervention_role"], options["baseline_policy"],
                     options["candidate_policy"], options["fixed_policy"])
    if options != design:
        raise ValueError("design must predeclare both policy arms and the opposite fixed role/policy")
    entries = data["cases"]
    if type(entries) is not list or not 1 <= len(entries) <= MAX_CASES:
        raise ValueError(f"suite must contain 1..{MAX_CASES} cases")

    ids, starts, scenarios = set(), set(), []
    for index, entry in enumerate(entries, start=1):
        _object(entry, ("case_id", "description", "scenario"), f"case {index}")
        case_id, description = entry["case_id"], entry["description"]
        if type(case_id) is not str or len(case_id) > 64 or not _CASE_ID.fullmatch(case_id):
            raise ValueError(f"case {index} needs a lowercase kebab-case case_id (max 64 characters)")
        if case_id in ids:
            raise ValueError(f"duplicate case_id: {case_id}")
        if (type(description) is not str or not 1 <= len(description) <= 240
                or not description.strip() or not description.isprintable()):
            raise ValueError(f"{case_id} needs a short printable description")
        try:
            scenario = _validate_scenario(entry["scenario"])
        except ValueError as exc:
            raise ValueError(f"{case_id}: {exc}") from exc
        start = (scenario.car, scenario.walker)
        if start in starts:
            raise ValueError(f"{case_id} repeats a start pose; new seed or horizon is not a distinct case")
        ids.add(case_id)
        starts.add(start)
        scenarios.append((case_id, scenario))
    return design, scenarios


def run_suite(manifest):
    """Run both arms for every validated case with no post-declaration overrides."""
    design, scenarios = _validate_manifest(manifest)
    role, fixed = design["intervention_role"], design["fixed_role"]
    comparator = compare if role == "car" else compare_walkers
    pairs = []
    for case_id, scenario in scenarios:
        result = comparator(scenario, design["baseline_policy"], design["candidate_policy"],
                            design["fixed_policy"])
        changed = result[f"first_{role}_action_difference_tick"]
        response = result[f"{fixed}_response"]
        if (response is not None and changed is not None and response["action_tick"] > changed
                and response[f"after_{role}_divergence"] and response[f"{role}_observations_differ"]):
            witness = response
        else:
            witness = None
        pairs.append({
            "case_id": case_id,
            "baseline_metrics": result["baseline"]["metrics"],
            "candidate_metrics": result["candidate"]["metrics"],
            "candidate_minus_baseline": result["candidate_minus_baseline"],
            "first_intervention_action_difference_tick": changed,
            "reaction_witness": witness,
        })
    canonical = json.dumps(manifest, ensure_ascii=True, sort_keys=True,
                           separators=(",", ":"), allow_nan=False)
    return {
        "schema": REPORT_SCHEMA,
        "backend": BACKEND,
        "runner": RUNNER_VERSION,
        "physics_contact": "unavailable",
        "manifest_sha256": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
        "manifest": json.loads(canonical),
        "pairs": pairs,
        "summary": {
            "case_count": len(pairs),
            "cases_with_changed_command": sum(
                pair["first_intervention_action_difference_tick"] is not None for pair in pairs
            ),
            "cases_with_reaction_witness": sum(pair["reaction_witness"] is not None for pair in pairs),
            **{
                f"{arm}_dual_completion_cases": sum(pair[f"{arm}_metrics"]["dual_completion"]
                                                     for pair in pairs)
                for arm in ("baseline", "candidate")
            },
            **{
                f"{arm}_cases_with_approximate_overlap": sum(
                    pair[f"{arm}_metrics"]["approximate_overlap_episodes"] > 0 for pair in pairs
                )
                for arm in ("baseline", "candidate")
            },
        },
    }


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("manifest contains duplicate JSON keys")
        result[key] = value
    return result


def _load_manifest(path):
    with path.open("rb") as stream:
        raw = stream.read(MAX_MANIFEST_BYTES + 1)
    if len(raw) > MAX_MANIFEST_BYTES:
        raise ValueError("manifest is too large")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    example = sub.add_parser("example", help="write a predeclared example suite to stdout")
    example.add_argument("--role", choices=ROLES, default="car")
    example.add_argument("--baseline", help="baseline policy for the changed role")
    example.add_argument("--candidate", help="candidate policy for the changed role")
    example.add_argument("--walker", choices=WALKER_POLICIES, help="fixed policy for --role car")
    example.add_argument("--car", choices=CAR_POLICIES, help="fixed policy for --role walker")
    run = sub.add_parser("run", help="run all cases using only the saved manifest design")
    run.add_argument("manifest", type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "example":
            if args.role == "car" and args.car is not None:
                raise ValueError("--car fixes the car for --role walker only")
            if args.role == "walker" and args.walker is not None:
                raise ValueError("--walker fixes the walker for --role car only")
            report = example_suite(role=args.role, baseline=args.baseline, candidate=args.candidate,
                                   fixed_policy=args.walker if args.role == "car" else args.car)
        else:
            report = run_suite(_load_manifest(args.manifest))
    except (OSError, ValueError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
