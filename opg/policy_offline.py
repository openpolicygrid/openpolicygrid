"""Run a fresh local kinematic scenario against a trusted pipe controller."""

import argparse
from dataclasses import asdict
import json
import math
import os
from pathlib import Path
import sys
import tempfile
from time import monotonic

from .evaluate import CAR_POLICIES, WALKER_POLICIES, LocalPolicy, PolicyError, run
from .policy_wire import SCHEMA as WIRE_SCHEMA, PolicyWire, PolicyWireError, PolicyWireTimeout
from .scenario import BACKEND, ROAD
from .policy_plan import (ARM_SCHEMA, MAX_SCENARIO_BYTES, load_plan, load_scenario as _load_scenario,
                          plan_digest, scenario_digest)
from .server import FALLBACK

RESULT_SCHEMA = "opg.policy-offline-result.v1"
NEARBY_RADIUS_M = 22
DEFAULT_RUN_TIMEOUT = 120.0


def _project(role, observation):
    peer = "walker" if role == "car" else "car"
    own, other = getattr(observation, role), getattr(observation, peer)
    nearby = []
    if math.hypot(other.x - own.x, other.y - own.y) <= NEARBY_RADIUS_M:
        nearby.append({"role": peer, **asdict(other)})
    return {"tick": observation.tick, "ego": {"role": role, **asdict(own)},
            "nearby": nearby, "road": dict(ROAD)}


def run_policy_offline(role, scenario, wire, *, fixed=None, run_timeout=DEFAULT_RUN_TIMEOUT):
    """Run freshly simulated controls, publishing no result on pipe failure."""
    if role not in ("car", "walker"):
        raise ValueError("Choose car or walker")
    if type(run_timeout) not in (int, float) or not 0 < run_timeout <= 600:
        raise ValueError("Run timeout must be greater than 0 and at most 600 seconds")
    choices, default = (WALKER_POLICIES, "gap") if role == "car" else (CAR_POLICIES, "yield")
    fixed = default if fixed is None else fixed
    if fixed not in choices:
        raise ValueError("Choose a bundled policy for the opposite role")
    deadline = monotonic() + run_timeout
    reply_timeout = wire.timeout
    decisions = abstentions = 0

    def act(observation):
        nonlocal decisions, abstentions
        remaining = deadline - monotonic()
        if remaining <= 0:
            raise PolicyWireTimeout("Offline run deadline elapsed")
        wire.timeout = min(reply_timeout, remaining)
        try:
            action = wire.decide(_project(role, observation))
        finally:
            wire.timeout = reply_timeout
        if monotonic() >= deadline:
            raise PolicyWireTimeout("Offline run deadline elapsed")
        decisions += 1
        if action is None:
            abstentions += 1
            return dict(FALLBACK[role])
        return action

    external = LocalPolicy("external-pipe", lambda _ctx: act)
    try:
        output = run(scenario, external, fixed) if role == "car" else run(scenario, fixed, external)
    except PolicyError as exc:
        if isinstance(exc.__cause__, PolicyWireError):
            raise exc.__cause__ from None
        raise
    if monotonic() >= deadline:
        raise PolicyWireTimeout("Offline run deadline elapsed")
    return {"schema": RESULT_SCHEMA, "backend": BACKEND,
            "scope": "fresh_scoped_kinematic_simulation", "wire_schema": WIRE_SCHEMA,
            "external_role": role, "external_identity": "not_verified",
            "fixed_opposite_policy": fixed, "abstention": "neutral_brake_or_stop",
            "decisions": decisions, "abstentions": abstentions,
            "scenario_sha256": scenario_digest(output["scenario"]), "outcome": output}


def _publish(path, data):
    encoded = (json.dumps(data, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    with tempfile.NamedTemporaryFile(dir=path.parent) as file:
        file.write(encoded)
        file.flush()
        # Link the completed file exclusively, never replacing an existing name.
        os.link(file.name, path)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("scenario", type=Path)
    parser.add_argument("result", type=Path)
    parser.add_argument("--fixed", help="bundled policy for the opposite role")
    parser.add_argument("--reply-timeout", type=float, default=1)
    parser.add_argument("--run-timeout", type=float, default=DEFAULT_RUN_TIMEOUT)
    parser.add_argument("--plan", type=Path, help="predeclared policy comparison plan")
    parser.add_argument("--arm", choices=("baseline", "candidate"))
    args = parser.parse_args(argv)
    wire = None
    try:
        if os.path.lexists(args.result):
            raise ValueError("Result already exists")
        scenario = _load_scenario(args.scenario)
        if (args.plan is None) != (args.arm is None):
            raise ValueError("Use --plan and --arm together")
        plan = load_plan(args.plan) if args.plan is not None else None
        fixed = args.fixed
        if plan is not None:
            if (args.role != plan["role"] or scenario_digest(scenario) != plan["scenario_sha256"]
                    or scenario.seed != plan["seed"] or scenario.horizon_ticks != plan["horizon_ticks"]
                    or (fixed is not None and fixed != plan["fixed_opposite_policy"])):
                raise ValueError("Arguments do not match the comparison plan")
            fixed = plan["fixed_opposite_policy"]
        wire = PolicyWire(args.role, read_fd=sys.stdin.fileno(), write_fd=sys.stdout.fileno(),
                          timeout=args.reply_timeout)
        result = run_policy_offline(args.role, scenario, wire, fixed=fixed,
                                    run_timeout=args.run_timeout)
        if plan is not None:
            if result["decisions"] != plan["horizon_ticks"]:
                raise ValueError("Arm did not complete its declared horizon")
            result = {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan),
                      "arm": args.arm, "label": plan["arms"][args.arm],
                      "steps": result["decisions"], "status": "complete", "result": result}
        _publish(args.result, result)
    except KeyboardInterrupt:
        return 130
    except PolicyWireTimeout:
        print("policy-offline: controller deadline elapsed; no result written", file=sys.stderr)
        return 2
    except PolicyWireError:
        print("policy-offline: invalid controller exchange; no result written", file=sys.stderr)
        return 2
    except (ValueError, RecursionError, TypeError, OverflowError, OSError):
        print("policy-offline: scenario, arguments or result path refused", file=sys.stderr)
        return 2
    finally:
        if wire is not None:
            wire.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
