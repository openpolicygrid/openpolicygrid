"""Run frozen imitation policies against explicit matched diagnostic controls."""

import argparse
from dataclasses import replace
import json
from pathlib import Path

from .decision_fit import FEATURE_SCHEMA, _digest, load_fit, select_action, validate_fit
from .evaluate import CAR_POLICIES, WALKER_POLICIES
from .policy_input import observation_vector
from .policy_offline import run_policy_offline
from .policy_plan import load_scenario
from .policy_wire import _request

SCHEMA = "opg.decision-probes.v1"
MAX_PROBE_TICKS = 2000


class _ProbeDecision:
    timeout = 1.0

    def __init__(self, fit, arm):
        self.fit, self.arm = fit, arm
        self.serial = 0
        self.rows = []

    def decide(self, observation):
        self.serial += 1
        request = _request(self.fit["role"], self.serial, observation)
        if self.arm == "scripted_teacher":
            braking = bool(request["nearby"])
            return {"steer": 0., "throttle": 0. if braking else .65,
                    "brake": 1. if braking else 0.}
        vector = observation_vector(request)
        action = select_action(self.fit, vector, self.arm)
        if self.arm == "stump":
            value = vector[self.fit["stump"]["feature_index"]]
            peer = request["nearby"]
            self.rows.append({
                "tick": request["tick"],
                "feature_value": value,
                "peer_visible": bool(peer),
                "leaf": "le" if value <= self.fit["stump"]["threshold"] else "gt",
                "action": dict(action),
                "ego_speed": request["ego"]["speed"],
                "peer_speed": peer[0]["speed"] if peer else None,
            })
        return action


def probe_decisions(fit, scenario, *, fixed=None, extended_ticks=None,
                    peer_variant=None, include_scripted_teacher=False):
    """Run named changes independently, never reading training or holdout files."""
    validate_fit(fit)
    role = fit["role"]
    if scenario.horizon_ticks > MAX_PROBE_TICKS:
        raise ValueError("Original horizon exceeds the diagnostic limit")
    if extended_ticks is not None and (
            type(extended_ticks) is not int
            or not scenario.horizon_ticks < extended_ticks <= MAX_PROBE_TICKS):
        raise ValueError("Extended horizon must exceed the original and fit the diagnostic limit")
    default = "gap" if role == "car" else "yield"
    fixed = default if fixed is None else fixed
    allowed = WALKER_POLICIES if role == "car" else CAR_POLICIES
    if fixed not in allowed or (peer_variant is not None and
                                (peer_variant not in allowed or peer_variant == fixed)):
        raise ValueError("Choose valid distinct bundled peers")
    if type(include_scripted_teacher) is not bool or (include_scripted_teacher and role != "car"):
        raise ValueError("The optional reference script is car-only")

    variants = [("original", scenario, fixed)]
    if extended_ticks is not None:
        variants.append(("extended_horizon", replace(scenario, horizon_ticks=extended_ticks), fixed))
    if peer_variant is not None:
        variants.append(("peer_variant", scenario, peer_variant))
    arms = ("constant", "stump", "scripted_teacher") if include_scripted_teacher else ("constant", "stump")
    reports = []
    for name, current, peer in variants:
        metrics, rows = {}, []
        for arm in arms:
            controller = _ProbeDecision(fit, arm)
            result = run_policy_offline(role, current, controller, fixed=peer)
            metrics[arm] = result["outcome"]["metrics"]
            if arm == "stump":
                rows = controller.rows
        reports.append({"name": name, "scenario_sha256": result["scenario_sha256"],
                        "horizon_ticks": current.horizon_ticks, "fixed_opposite_policy": peer,
                        "metrics": metrics, "stump_decisions": rows})
    return {"schema": SCHEMA, "role": role, "fit_sha256": _digest(fit),
            "feature_schema": FEATURE_SCHEMA, "stump_feature_index": fit["stump"]["feature_index"],
            "scope": "diagnostic_fresh_kinematic_rollouts_not_physical_validation",
            "variants": reports}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fit", type=Path)
    parser.add_argument("scenario", type=Path)
    parser.add_argument("--fixed")
    parser.add_argument("--extended-ticks", type=int)
    parser.add_argument("--peer-variant")
    parser.add_argument("--include-scripted-teacher", action="store_true")
    args = parser.parse_args(argv)
    try:
        output = probe_decisions(
            load_fit(args.fit), load_scenario(args.scenario), fixed=args.fixed,
            extended_ticks=args.extended_ticks, peer_variant=args.peer_variant,
            include_scripted_teacher=args.include_scripted_teacher,
        )
        rendered = json.dumps(output, sort_keys=True, indent=2, allow_nan=False)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError, RuntimeError):
        parser.error("Invalid fit, scenario, or diagnostic settings")
    print(rendered)


if __name__ == "__main__":
    main()
