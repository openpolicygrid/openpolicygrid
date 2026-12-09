"""Predeclare a suite of matched external policy plans, then score complete cases."""

import argparse
import hashlib
import json
from pathlib import Path

from .policy_compare import ARMS, compare_arms, load_arm
from .policy_plan import PLAN_SCHEMA, _load_json, load_plan, plan_digest, validate_plan

PLAN_SCHEMA_SUITE = "opg.external-policy-suite.v1"
REPORT_SCHEMA = "opg.external-policy-suite-report.v1"
MIN_CASES, MAX_CASES = 2, 24
_DESIGN_KEYS = ("role", "fixed_opposite_policy", "wire_schema", "runner", "horizon_ticks", "arms")
_CASE_KEYS = {"plan_sha256", "scenario_sha256", "seed"}
_HEX = frozenset("0123456789abcdef")


def _digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _sha(value):
    return type(value) is str and len(value) == 64 and all(c in _HEX for c in value)


def _design(plan):
    return {key: plan[key] for key in _DESIGN_KEYS}


def validate_suite(suite):
    if (type(suite) is not dict or set(suite) != {"schema", "design", "cases"}
            or suite["schema"] != PLAN_SCHEMA_SUITE):
        raise ValueError("Invalid suite schema")
    design, cases = suite["design"], suite["cases"]
    if (type(design) is not dict or set(design) != set(_DESIGN_KEYS)
            or type(cases) is not list or not MIN_CASES <= len(cases) <= MAX_CASES):
        raise ValueError("Invalid suite design or case count")
    plan_hashes, scenario_hashes = [], set()
    for case in cases:
        if (type(case) is not dict or set(case) != _CASE_KEYS
                or not _sha(case["plan_sha256"]) or not _sha(case["scenario_sha256"])):
            raise ValueError("Invalid suite case")
        inferred = {"schema": PLAN_SCHEMA, **design,
                    "scenario_sha256": case["scenario_sha256"], "seed": case["seed"]}
        if plan_digest(inferred) != case["plan_sha256"]:
            raise ValueError("Suite case does not match its declared design")
        if case["scenario_sha256"] in scenario_hashes:
            raise ValueError("Duplicate suite scenario")
        scenario_hashes.add(case["scenario_sha256"])
        plan_hashes.append(case["plan_sha256"])
    if plan_hashes != sorted(set(plan_hashes)):
        raise ValueError("Suite cases must be unique and ordered by plan digest")
    return suite


def build_suite(plans):
    if not MIN_CASES <= len(plans) <= MAX_CASES:
        raise ValueError("Supply 2 through 24 individual plans")
    design = _design(validate_plan(plans[0]))
    cases = []
    for plan in plans:
        validate_plan(plan)
        if _design(plan) != design:
            raise ValueError("Suite plans must have matching designs")
        cases.append({"plan_sha256": plan_digest(plan), "scenario_sha256": plan["scenario_sha256"],
                      "seed": plan["seed"]})
    suite = {"schema": PLAN_SCHEMA_SUITE, "design": design,
             "cases": sorted(cases, key=lambda case: case["plan_sha256"])}
    # Detach the nested labels from caller-owned plans.
    suite["design"]["arms"] = dict(design["arms"])
    return validate_suite(suite)


def summarize_suite(suite, bindings):
    """Reject invalid cases and withhold scores unless the entire suite completes."""
    validate_suite(suite)
    if len(bindings) > len(suite["cases"]):
        raise ValueError("Too many case bindings")
    expected = {case["plan_sha256"]: case for case in suite["cases"]}
    bound = {}
    for plan, arms in bindings:
        digest = plan_digest(plan)
        if digest not in expected or digest in bound or len(arms) > len(ARMS):
            raise ValueError("Unexpected or duplicate case")
        names = set()
        # Validate one receipt at a time; a single arm cannot yield a score.
        for arm in arms:
            report = compare_arms(plan, arm)
            name = next(name for name in ARMS if name not in report["missing_arms"])
            if name in names:
                raise ValueError("Duplicate arm")
            names.add(name)
        bound[digest] = (plan, arms, names)

    rows = []
    for case in suite["cases"]:
        entry = bound.get(case["plan_sha256"])
        missing = [name for name in ARMS if entry is None or name not in entry[2]]
        rows.append({**case, "status": "incomplete" if missing else "complete", "missing_arms": missing})
    count = sum(row["status"] == "complete" for row in rows)
    complete = count == len(rows)
    if complete:
        for row in rows:
            plan, arms, _ = bound[row["plan_sha256"]]
            row["comparison"] = compare_arms(plan, *arms)
    return {"schema": REPORT_SCHEMA, "suite_sha256": _digest(suite), "design": suite["design"],
            "status": "complete" if complete else "incomplete", "complete_cases": count,
            "scope": "descriptive_declared_kinematic_cases_not_independent_trials",
            "controller_identity": "operator_declaration_only", "physics_contact": "unavailable",
            "cases": rows}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="freeze 2–24 matched case plans")
    build.add_argument("plans", nargs="+", type=Path)
    summary = commands.add_parser("summarize", help="validate and compare completed suite cases")
    summary.add_argument("suite", type=Path)
    summary.add_argument("--case", nargs="+", action="append", default=[], type=Path,
                         help="PLAN [ARM_RECEIPT [ARM_RECEIPT]]; repeat for each case")
    try:
        args = parser.parse_args(argv)
        if args.command == "build":
            if not MIN_CASES <= len(args.plans) <= MAX_CASES:
                raise ValueError("Invalid suite size")
            report = build_suite([load_plan(path) for path in args.plans])
            code = 0
        else:
            suite = validate_suite(_load_json(args.suite))
            if (len(args.case) > len(suite["cases"])
                    or any(not 1 <= len(paths) <= 3 for paths in args.case)):
                raise ValueError("Invalid case bindings")
            report = summarize_suite(suite, [(load_plan(paths[0]), [load_arm(path) for path in paths[1:]])
                                              for paths in args.case])
            code = 0 if report["status"] == "complete" else 1
    except (ValueError, OSError, TypeError, KeyError, RecursionError, OverflowError):
        report = {"schema": REPORT_SCHEMA, "status": "invalid", "reason": "suite_inputs_refused"}
        code = 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
