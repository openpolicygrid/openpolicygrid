"""Declare which recorded starts and local policies a paired study will use."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sys

from . import evaluate
from .encounter import _CommandPair, _TraceFrames, _digest
from .policy_spec import SPEC_VERSION, compile_spec, load_spec, normalize_spec, spec_digest
from .scenario import ROLES, Scenario

SCHEMA = "opg.encounter-plan.v1"
RUNNER_VERSION = "opg.encounter-runner.v1"
SPEC_SCHEMA = "opg.encounter-plan.v2"
SPEC_RUNNER_VERSION = "opg.encounter-runner.v2"
MAX_CASES = 32
_SHA256 = re.compile(r"[a-f0-9]{64}")
_KEYS = {
    "schema", "trace_sha256", "runner_version", "selection", "seed",
    "horizon_ticks", "role", "baseline", "candidate", "fixed", "cases",
}


def _validate_config(at, role, baseline, candidate, fixed, seed, horizon_ticks, *, uses_spec=False):
    if not isinstance(at, (list, tuple)) or not 1 <= len(at) <= MAX_CASES:
        raise ValueError(f"Select 1..{MAX_CASES} explicit ticks")
    if any(type(tick) is not int or tick < 1 for tick in at) or any(
        left >= right for left, right in zip(at, at[1:])
    ):
        raise ValueError("Selected ticks must be positive integers in strictly ascending order")
    if role not in ROLES:
        raise ValueError("Role must be car or walker")
    varied, counterpart = (
        (evaluate.CAR_POLICIES, evaluate.WALKER_POLICIES)
        if role == "car" else (evaluate.WALKER_POLICIES, evaluate.CAR_POLICIES)
    )
    policies = [("baseline", baseline, varied), ("fixed", fixed, counterpart)]
    if not uses_spec:
        policies.insert(1, ("candidate", candidate, varied))
    for label, name, choices in policies:
        if not isinstance(name, str) or name not in choices:
            raise ValueError(f"Invalid {label} policy; choose from {', '.join(choices)}")
    Scenario.seeded(seed, horizon_ticks)


def _is_digest(value):
    return isinstance(value, str) and _SHA256.fullmatch(value) is not None


def validate_plan(plan):
    """Check an already-decoded manifest against the exact supported plan contract."""
    if not isinstance(plan, dict):
        raise ValueError("Unrecognized encounter plan schema")
    uses_spec = plan.get("schema") == SPEC_SCHEMA
    keys = _KEYS | {"candidate_spec"} if uses_spec else _KEYS
    if set(plan) != keys or plan.get("schema") not in (SCHEMA, SPEC_SCHEMA):
        raise ValueError("Unrecognized encounter plan schema")
    if plan["runner_version"] != (SPEC_RUNNER_VERSION if uses_spec else RUNNER_VERSION):
        raise ValueError("Unsupported encounter plan runner_version")
    if not _is_digest(plan["trace_sha256"]):
        raise ValueError("Invalid encounter plan trace_sha256")
    selection = plan["selection"]
    if (
        not isinstance(selection, dict) or set(selection) != {"method", "ticks"}
        or selection["method"] != "explicit_ticks" or not isinstance(selection["ticks"], list)
    ):
        raise ValueError("Encounter plan selection must specify explicit_ticks")
    selected = selection["ticks"]
    _validate_config(selected, plan["role"], plan["baseline"], plan["candidate"],
                     plan["fixed"], plan["seed"], plan["horizon_ticks"], uses_spec=uses_spec)
    if uses_spec:
        _candidate_from_manifest(plan)
    cases = plan["cases"]
    if not isinstance(cases, list) or len(cases) != len(selected):
        raise ValueError("Encounter plan cases must match the selected ticks")
    for tick, case in zip(selected, cases):
        if (
            not isinstance(case, dict) or set(case) != {"tick", "scenario_sha256"}
            or type(case["tick"]) is not int or case["tick"] != tick
            or not _is_digest(case["scenario_sha256"])
        ):
            raise ValueError(f"Invalid encounter plan case for tick {tick}")


def _candidate_from_manifest(plan):
    entry = plan["candidate_spec"]
    if (
        not isinstance(entry, dict) or set(entry) != {"version", "sha256", "spec"}
        or entry["version"] != SPEC_VERSION or not _is_digest(entry["sha256"])
    ):
        raise ValueError("Invalid encounter plan candidate spec metadata")
    policy = compile_spec(entry["spec"], plan["role"])
    if entry["sha256"] != spec_digest(entry["spec"]) or plan["candidate"] != policy.name:
        raise ValueError("Candidate spec SHA-256 or policy identity does not match")
    return policy


def _collect(stream, selected, seed, horizon_ticks):
    reader = _TraceFrames(stream)
    pair = _CommandPair()
    found = {}
    wanted = set(selected)
    for tick, line, frame in reader:
        pair.advance(frame, tick)
        if tick not in wanted:
            continue
        if not pair.ready:
            raise ValueError(f"Tick {tick} lacks applied commands from both current actors")
        try:
            found[tick] = reader.scenario(line, tick, seed, horizon_ticks)
        except ValueError as exc:
            raise ValueError(f"Tick {tick} cannot seed a paired run: {exc}") from exc
    missing = [tick for tick in selected if tick not in found]
    if missing:
        raise ValueError("Trace contains no selected frame at tick(s): " + ", ".join(map(str, missing)))
    return reader.trace_hash.hexdigest(), tuple(found[tick] for tick in selected)


def build_encounter_plan(stream, *, at, role, baseline, fixed, candidate=None, candidate_spec=None,
                         seed=0, horizon_ticks=400):
    """Read a binary trace once and declare selected states without executing any policy."""
    uses_spec = candidate_spec is not None
    if uses_spec and candidate is not None:
        raise ValueError("Choose either a bundled candidate or a declarative candidate spec")
    _validate_config(at, role, baseline, candidate, fixed, seed, horizon_ticks, uses_spec=uses_spec)
    if uses_spec:
        normalized = normalize_spec(candidate_spec, role)
        policy = compile_spec(normalized, role)
        entry = {"version": SPEC_VERSION, "sha256": spec_digest(normalized), "spec": normalized}
        candidate = policy.name
    selected = list(at)
    trace_hash, scenarios = _collect(stream, selected, seed, horizon_ticks)
    plan = {
        "schema": SPEC_SCHEMA if uses_spec else SCHEMA,
        "trace_sha256": trace_hash,
        "runner_version": SPEC_RUNNER_VERSION if uses_spec else RUNNER_VERSION,
        "selection": {"method": "explicit_ticks", "ticks": selected},
        "seed": seed,
        "horizon_ticks": horizon_ticks,
        "role": role,
        "baseline": baseline,
        "candidate": candidate,
        "fixed": fixed,
        "cases": [
            {"tick": scenario.source_tick, "scenario_sha256": _digest(scenario.manifest())}
            for scenario in scenarios
        ],
    }
    if uses_spec:
        plan["candidate_spec"] = entry
    return plan


def resolve_plan_cases(stream, plan):
    """Resolve all cases in plan order, verifying the source and scenario hashes."""
    validate_plan(plan)
    trace_hash, scenarios = _collect(
        stream, plan["selection"]["ticks"], plan["seed"], plan["horizon_ticks"]
    )
    if trace_hash != plan["trace_sha256"]:
        raise ValueError("Trace SHA-256 does not match the encounter plan")
    for case, scenario in zip(plan["cases"], scenarios):
        if _digest(scenario.manifest()) != case["scenario_sha256"]:
            raise ValueError(f"Scenario SHA-256 does not match encounter plan tick {case['tick']}")
    return scenarios


def _parse_ticks(text):
    parts = text.split(",", MAX_CASES)
    if len(parts) > MAX_CASES or any(re.fullmatch(r"[0-9]+", part) is None for part in parts):
        raise argparse.ArgumentTypeError(f"provide up to {MAX_CASES} comma-separated positive ticks")
    try:
        return [int(part) for part in parts]
    except ValueError as exc:
        raise argparse.ArgumentTypeError("tick values are too large") from exc


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="recorded local kinematic Room JSONL")
    parser.add_argument("--at", type=_parse_ticks, required=True, help="ascending ticks, e.g. 24,72")
    parser.add_argument("--role", choices=ROLES, required=True, help="role whose policy changes")
    parser.add_argument("--baseline", required=True)
    candidate = parser.add_mutually_exclusive_group(required=True)
    candidate.add_argument("--candidate", help="bundled policy for the changed role")
    candidate.add_argument("--candidate-spec", type=Path, help="local declarative decision table (JSON)")
    parser.add_argument("--fixed", required=True, help="policy for the other role")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400, help="evaluation horizon in ticks")
    args = parser.parse_args(argv)
    try:
        spec = None
        if args.candidate_spec is not None:
            with args.candidate_spec.open("rb") as source:
                spec = load_spec(source)
            if spec is None:
                raise ValueError("Candidate spec must be a JSON object")
        with args.trace.open("rb") as stream:
            plan = build_encounter_plan(
                stream, at=args.at, role=args.role, baseline=args.baseline,
                candidate=args.candidate, candidate_spec=spec, fixed=args.fixed,
                seed=args.seed, horizon_ticks=args.ticks,
            )
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    json.dump(plan, sys.stdout, indent=2, sort_keys=True, allow_nan=False)
    print()


if __name__ == "__main__":
    main()
