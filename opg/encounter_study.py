"""Run a frozen paired-policy study from selected ticks in one recording."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from . import evaluate
from .encounter import _digest
from .encounter_plan import SPEC_SCHEMA, _candidate_from_manifest, resolve_plan_cases
from .scenario import BACKEND
from .study import METRICS, _aggregate, _arm_metrics


SCHEMA = "opg.encounter-study.v1"
SPEC_STUDY_SCHEMA = "opg.encounter-study.v2"
_MAX_PLAN_BYTES = 64 * 1024


def _unique_keys(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("Study plan contains a duplicate JSON key")
        obj[key] = value
    return obj


def _invalid_constant(_value):
    raise ValueError("Study plan contains a nonstandard JSON number")


def load_plan(stream):
    """Parse a bounded UTF-8 JSON manifest without duplicate keys."""
    content = stream.read(_MAX_PLAN_BYTES + 1)
    if len(content) > _MAX_PLAN_BYTES:
        raise ValueError("Study plan exceeds 64 KiB")
    try:
        return json.loads(
            content.decode("utf-8"), object_pairs_hook=_unique_keys,
            parse_constant=_invalid_constant,
        )
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Study plan must be a UTF-8 JSON manifest") from exc


def run_encounter_study(stream, plan):
    """Resolve all recorded starts, then run fresh bundled or declarative policies."""
    return run_resolved_encounter_study(resolve_plan_cases(stream, plan), plan)


def run_resolved_encounter_study(scenarios, plan):
    """Evaluate scenarios from resolve_plan_cases without reopening their source."""
    if len(scenarios) != len(plan["cases"]):
        raise ValueError("Resolved scenario count does not match encounter plan")
    for case, scenario in zip(plan["cases"], scenarios, strict=True):
        if (scenario.source_tick != case["tick"]
                or _digest(scenario.manifest()) != case["scenario_sha256"]):
            raise ValueError("Resolved scenario does not match its planned start")
    uses_spec = plan["schema"] == SPEC_SCHEMA
    candidate = _candidate_from_manifest(plan) if uses_spec else plan["candidate"]
    role = plan["role"]
    fixed_role = "walker" if role == "car" else "car"
    comparator = evaluate.compare if role == "car" else evaluate.compare_walkers
    policies = {f"baseline_{role}": plan["baseline"],
                f"candidate_{role}": plan["candidate"],
                fixed_role: plan["fixed"]}
    pairs = []
    for case, scenario in zip(plan["cases"], scenarios, strict=True):
        comparison = comparator(scenario, plan["baseline"], candidate, plan["fixed"])
        left, right = (_arm_metrics(comparison[arm]) for arm in ("baseline", "candidate"))
        changed = comparison[f"first_{role}_action_difference_tick"]
        response = comparison[f"{fixed_role}_response"]
        witness = None
        if (response is not None and changed is not None
                and response[f"after_{role}_divergence"]
                and response[f"{role}_observations_differ"]
                and response["action_tick"] > changed):
            witness = response
        scenario_hash = case["scenario_sha256"]
        config = {
            "runner": evaluate.RUNNER_VERSION,
            "scenario_sha256": scenario_hash,
            "policies": policies,
        }
        if uses_spec:
            config["candidate_spec"] = {
                key: plan["candidate_spec"][key] for key in ("version", "sha256")
            }
        pairs.append({
            "tick": case["tick"],
            "scenario_sha256": scenario_hash,
            "comparison_config_sha256": _digest(config),
            "comparison_result_sha256": _digest(comparison),
            "baseline": left,
            "candidate": right,
            "candidate_minus_baseline": {name: right[name] - left[name] for name in METRICS},
            "first_intervention_action_difference_tick": changed,
            "reaction_witness": witness,
        })
    return {
        "schema": SPEC_STUDY_SCHEMA if uses_spec else SCHEMA,
        "runner": evaluate.RUNNER_VERSION,
        "backend": BACKEND,
        "physics_contact": "unavailable",
        "inference_scope": "descriptive_selected_ticks_from_one_recording_not_independent_trials",
        "plan_sha256": _digest(plan),
        "plan": plan,
        "pairs": pairs,
        "summary": _aggregate(pairs),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="original recorded local kinematic Room trace")
    parser.add_argument("plan", type=Path, help="JSON manifest from opg encounter-plan")
    args = parser.parse_args(argv)
    try:
        with args.plan.open("rb") as manifest:
            plan = load_plan(manifest)
        with args.trace.open("rb") as trace:
            report = run_encounter_study(trace, plan)
        rendered = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (OSError, ValueError, RuntimeError, RecursionError) as exc:
        parser.error(str(exc))
    print(rendered)


if __name__ == "__main__":
    main()
