"""Score a frozen imitation baseline without fitting on held-out recordings."""
import argparse
import hashlib
import json
from pathlib import Path
from statistics import fmean

from .decision_fit import (feature_for_issued_row, load_fit, load_partition, load_split,
                           select_action, split_digest, validate_fit)
from .policy_input import observation_vector
from .policy_offline import run_policy_offline
from .policy_plan import load_scenario
from .policy_wire import _request

SCHEMA = "opg.decision-stump-score.v1"
_ARMS = ("constant", "stump")


class _InProcessDecision:
    """Use the same offline role projection as the external pipe controller."""

    timeout = 1.0  # Runner contract; this adapter performs no pipe I/O.

    def __init__(self, fit, arm):
        self.fit, self.arm = fit, arm
        self.serial = 0

    def decide(self, observation):
        self.serial += 1
        request = _request(self.fit["role"], self.serial, observation)
        return select_action(self.fit, observation_vector(request), self.arm)


def score_decisions(split, fit, holdout_paths, *, scenario=None, fixed=None):
    """Score only the declared holdout; optional simulation is a separate result."""
    validate_fit(fit)
    role = split["profile"]["role"]
    train = split["partitions"]["train"]
    expected_counts = {"recordings": len(train), "rows": sum(item["row_count"] for item in train)}
    if (fit["role"] != role or fit["split_sha256"] != split_digest(split)
            or fit["training_counts"] != expected_counts):
        raise ValueError("Fit does not match the declared training partition")
    if fixed is not None and scenario is None:
        raise ValueError("A fixed peer requires a scenario")
    exports = load_partition(split, holdout_paths, "holdout")
    recordings = []
    for export in exports:
        errors = {arm: [] for arm in _ARMS}
        for row in export["rows"]:
            vector = feature_for_issued_row(row)
            for arm in _ARMS:
                predicted = select_action(fit, vector, arm)
                errors[arm].append(fmean((predicted[key] - value) ** 2
                                         for key, value in row["action"].items()))
        recordings.append({"trace_sha256": export["trace_sha256"],
                           "row_count": len(export["rows"]),
                           "action_mse": {arm: fmean(errors[arm]) for arm in _ARMS}})
    fit_bytes = json.dumps(fit, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    report = {"schema": SCHEMA, "role": role, "split_sha256": split_digest(split),
              "fit_sha256": hashlib.sha256(fit_bytes).hexdigest(),
              "heldout_action_fit": {"weighting": "equal_per_recording",
                                    "recordings": recordings,
                                    "mean_action_mse": {arm: fmean(rec["action_mse"][arm]
                                                                   for rec in recordings)
                                                        for arm in _ARMS}},
              "closed_loop": None,
              "scope": "recorded_action_fit_and_kinematic_outcomes_are_distinct_not_safety"}
    if scenario is not None:
        runs = {arm: run_policy_offline(role, scenario, _InProcessDecision(fit, arm), fixed=fixed)
                for arm in _ARMS}
        base = runs["constant"]
        report["closed_loop"] = {
            "scope": "fresh_matched_kinematic_simulation_not_physical_validation",
            "scenario_sha256": base["scenario_sha256"],
            "fixed_opposite_policy": base["fixed_opposite_policy"],
            "metrics": {arm: runs[arm]["outcome"]["metrics"] for arm in _ARMS},
        }
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("split", type=Path)
    parser.add_argument("fit", type=Path)
    parser.add_argument("--holdout", action="append", required=True, type=Path)
    parser.add_argument("--scenario", type=Path)
    parser.add_argument("--fixed")
    args = parser.parse_args(argv)
    try:
        score = score_decisions(load_split(args.split), load_fit(args.fit), args.holdout,
                                scenario=load_scenario(args.scenario) if args.scenario else None,
                                fixed=args.fixed)
        rendered = json.dumps(score, sort_keys=True, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.error("Invalid or unmatched split, fit, holdout exports, or scenario")
    print(rendered)


if __name__ == "__main__":
    main()
