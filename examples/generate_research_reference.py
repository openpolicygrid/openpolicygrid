"""Generate two repeatable offline OpenPolicyGrid research examples."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path

from opg.encounter_cohort_plan import build_cohort_plan
from opg.encounter_cohort_run import run_cohort
from opg.encounter_plan import build_encounter_plan
from opg.engine import ToyEngine
from opg.scenario import STEP_SECONDS
from opg.timing_factorial import timing_factorial


_FIXTURES = (
    ("early-walk", 0.65, 1.4, (2, 8)),
    ("slow-walk", 0.4, 0.7, (3, 6, 10)),
)


def _json(data):
    return (json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _trace(throttle, speed):
    """Serialize actual kinematic steps under constant scripted commands."""
    engine = ToyEngine()
    actions = {"car": {"steer": 0, "throttle": throttle, "brake": 0},
               "walker": {"dx": 0, "dy": 1, "speed": speed}}
    records = [{"type": "manifest", "schema": 1, "backend": engine.name,
                "road": engine.road, "step_seconds": STEP_SECONDS,
                "purpose": "deterministic offline fixture; not live traffic"}]
    try:
        for role in actions:
            engine.spawn(role, role)
        for tick in range(1, 13):
            engine.step(actions, STEP_SECONDS)
            records.append({"tick": tick, "backend": engine.name, "road": engine.road,
                            "actors": engine.snapshot(), "events": list(engine.events),
                            "applied": {role: {"role": role, "source": "command",
                                               "mode": "policy", "action": action}
                                        for role, action in actions.items()}})
    finally:
        engine.close()
    return "".join(json.dumps(row, sort_keys=True, allow_nan=False) + "\n"
                   for row in records).encode("utf-8")


def generate(output):
    """Write a fresh directory of examples with a file-level checksum manifest."""
    output = Path(output)
    if output.exists() or output.is_symlink():
        raise FileExistsError("Choose a new output directory")
    artifacts, bindings, plans = {}, [], []
    for name, throttle, speed, ticks in _FIXTURES:
        trace = _trace(throttle, speed)
        plan = build_encounter_plan(io.BytesIO(trace), at=ticks, role="walker",
                                    baseline="gap", candidate="walk", fixed="yield",
                                    seed=7, horizon_ticks=240)
        artifacts[f"{name}.jsonl"] = trace
        artifacts[f"{name}.plan.json"] = _json(plan)
        bindings.append((io.BytesIO(trace), plan))
        plans.append(plan)
    cohort = build_cohort_plan(plans)
    artifacts["cohort.plan.json"] = _json(cohort)
    artifacts["cohort.report.json"] = _json(run_cohort(cohort, bindings))
    artifacts["timing-factorial.json"] = _json(timing_factorial(
        (1, 4, 7), role="walker", observation_ticks=2, actuation_ticks=1,
        car="yield", walker="gap", horizon_ticks=240,
    ))
    manifest = {
        "schema": "opg.research-reference.v1",
        "scope": "offline_kinematic_examples_not_human_or_physics_validation",
        "files": {name: hashlib.sha256(data).hexdigest()
                  for name, data in sorted(artifacts.items())},
    }
    output.mkdir(exist_ok=False)
    for name, data in (*artifacts.items(), ("manifest.json", _json(manifest))):
        with (output / name).open("xb") as destination:
            destination.write(data)
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new output directory")
    args = parser.parse_args(argv)
    try:
        generate(args.output)
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print("Saved the scripted trace cohort, seeded timing factorial, and SHA-256 manifest.")


if __name__ == "__main__":
    main()
