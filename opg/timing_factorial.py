"""Run a matched 2×2 synthetic timing experiment at explicit starts."""
from __future__ import annotations

import argparse
from dataclasses import asdict
from itertools import islice
import json
from statistics import fmean

from . import evaluate
from .encounter import _digest
from .scenario import BACKEND, MAX_TICKS, ROLES, STEP_SECONDS, Scenario
from .study import METRICS, _arm_metrics

SCHEMA = "opg.timing-factorial.v1"
MAX_SEEDS = 32
MAX_RUN_STEPS = 128_000
ARMS = ("neither", "observation_only", "actuation_only", "both")
CONTRASTS = {
    "observation_only_minus_neither": (-1, 1, 0, 0),
    "actuation_only_minus_neither": (-1, 0, 1, 0),
    "both_minus_neither": (-1, 0, 0, 1),
    "interaction": (1, -1, -1, 1),
}


def timing_factorial(seeds, *, role, observation_ticks, actuation_ticks,
                     car="yield", walker="gap", horizon_ticks=400):
    """Measure matched, descriptive contrasts of two simulated delay levels."""
    try:
        seeds = tuple(islice(seeds, MAX_SEEDS + 1))
    except TypeError as exc:
        raise ValueError("Provide an iterable of explicit seeds") from exc
    if not 1 <= len(seeds) <= MAX_SEEDS:
        raise ValueError(f"Provide 1..{MAX_SEEDS} seeds")
    if any(type(seed) is not int or not 0 <= seed < 2**32 for seed in seeds):
        raise ValueError("Seeds must be unsigned 32-bit integers")
    if len(set(seeds)) != len(seeds):
        raise ValueError("Seeds must be distinct")
    if type(horizon_ticks) is not int or not 1 <= horizon_ticks <= MAX_TICKS:
        raise ValueError(f"Horizon must be an integer in 1..{MAX_TICKS} ticks")
    if len(ARMS) * len(seeds) * horizon_ticks > MAX_RUN_STEPS:
        raise ValueError(f"The four arms may use at most {MAX_RUN_STEPS} planned steps")
    if role not in ROLES:
        raise ValueError("Delay role must be car or walker")
    if car not in evaluate.CAR_POLICIES or walker not in evaluate.WALKER_POLICIES:
        raise ValueError("Choose bundled car and walker policies")
    both = evaluate.TimingDelay(role, observation_ticks=observation_ticks,
                                actuation_ticks=actuation_ticks)
    if not both.observation_ticks or not both.actuation_ticks:
        raise ValueError("Both observation and actuation levels must be positive")
    delays = {
        "neither": evaluate.TimingDelay(role),
        "observation_only": evaluate.TimingDelay(role, observation_ticks=observation_ticks),
        "actuation_only": evaluate.TimingDelay(role, actuation_ticks=actuation_ticks),
        "both": both,
    }
    design = {
        "seeds": list(seeds), "horizon_ticks": horizon_ticks,
        "step_seconds": STEP_SECONDS, "policies": {"car": car, "walker": walker},
        "arms": {arm: {"schema": evaluate.TIMING_DELAY_SCHEMA, **asdict(delays[arm])}
                 for arm in ARMS},
        "contrast_weights": {contrast: dict(zip(ARMS, weights, strict=True))
                             for contrast, weights in CONTRASTS.items()},
    }
    pairs = []
    for seed in seeds:
        scenario = Scenario.seeded(seed, horizon_ticks)
        arms = {}
        for arm in ARMS:
            result = evaluate.run(scenario, car, walker, delay=delays[arm])
            arms[arm] = {"metrics": _arm_metrics(result), "result_sha256": _digest(result)}
        pairs.append({
            "seed": seed, "scenario_sha256": _digest(scenario.manifest()), "arms": arms,
            "effects": {
                contrast: {metric: sum(weight * arms[arm]["metrics"][metric]
                                       for arm, weight in zip(ARMS, weights, strict=True) if weight)
                           for metric in METRICS}
                for contrast, weights in CONTRASTS.items()
            },
        })
    return {
        "schema": SCHEMA, "runner": evaluate.RUNNER_VERSION, "backend": BACKEND,
        "scope": "descriptive_seeded_kinematic_simulated_timing_factorial",
        "physics_contact": "unavailable",
        "design": design, "design_sha256": _digest(design), "pairs": pairs,
        "summary": {
            "seed_count": len(pairs),
            "mean_effects": {
                contrast: {metric: fmean(pair["effects"][contrast][metric] for pair in pairs)
                           for metric in METRICS}
                for contrast in CONTRASTS
            },
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seeds", required=True, type=int, nargs="+")
    parser.add_argument("--role", required=True, choices=ROLES)
    parser.add_argument("--observation-ticks", required=True, type=int)
    parser.add_argument("--actuation-ticks", required=True, type=int)
    parser.add_argument("--car", choices=evaluate.CAR_POLICIES, default="yield")
    parser.add_argument("--walker", choices=evaluate.WALKER_POLICIES, default="gap")
    parser.add_argument("--ticks", type=int, default=400)
    args = parser.parse_args(argv)
    try:
        report = timing_factorial(
            args.seeds, role=args.role, observation_ticks=args.observation_ticks,
            actuation_ticks=args.actuation_ticks, car=args.car, walker=args.walker,
            horizon_ticks=args.ticks,
        )
        output = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    print(output)


if __name__ == "__main__":
    main()
