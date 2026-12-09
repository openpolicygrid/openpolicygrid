"""Validate a guarded CARLA session offline, or explicitly execute it locally."""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import stat
import tempfile
from time import monotonic

from .carla_episode_check import check_episode
from .carla_plan import load_plan, plan_digest
from .carla_policies import compile_carla_rule
from .carla_session import run_carla_session
from .policy_spec import load_spec, spec_digest


SCHEMA = "opg.carla-run.v1"
_LOCAL_HOST = "127.0.0.1"


def _read(path, load):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Expected a regular local input")
        return load(stream)


def _load_carla():
    return importlib.import_module("carla")


def _json(value):
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"


def main(argv=None, *, carla_loader=_load_carla, clock=monotonic):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("--car-spec", required=True, type=Path)
    parser.add_argument("--walker-spec", required=True, type=Path)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--exclusive-world", action="store_true")
    parser.add_argument("--placement-reviewed", action="store_true")
    parser.add_argument("--port", type=int)
    parser.add_argument("--result", type=Path)
    args = parser.parse_args(argv)

    if args.execute:
        if not args.exclusive_world or not args.placement_reviewed or args.result is None:
            parser.error("Execution requires both acknowledgments and a new --result file.")
        if args.port is not None and not 1 <= args.port <= 65535:
            parser.error("Port must be in 1..65535.")
    elif args.exclusive_world or args.placement_reviewed or args.port is not None or args.result is not None:
        parser.error("Execution options require explicit --execute.")

    try:
        plan = _read(args.plan, load_plan)
        specs = {role: _read(path, load_spec) for role, path in
                 (("car", args.car_spec), ("walker", args.walker_spec))}
        policies = {role: compile_carla_rule(spec, role, plan=plan) for role, spec in specs.items()}
        labels = {role: spec_digest(spec) for role, spec in specs.items()}
        digest = plan_digest(plan)
    except (OSError, ValueError, TypeError, OverflowError, RecursionError):
        parser.exit(2, "CARLA run refused the plan or policy specifications.\n")

    base = {"schema": SCHEMA, "plan_sha256": digest, "policy_spec_sha256": labels,
            "live_carla_validation": "not_established"}
    if not args.execute:
        print(_json({**base, "mode": "offline", "status": "inputs_valid",
                     "simulator_contacted": False}), end="")
        return 0

    # Reserve an owner-only, same-filesystem staging file before connecting.
    # Only an exclusive hard link publishes a completed result.
    try:
        if os.path.lexists(args.result):
            raise FileExistsError
        stage = tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", newline="\n",
                                            prefix=".opg-carla-", dir=args.result.parent, delete=False)
    except (OSError, ValueError):
        parser.exit(2, "CARLA run requires a writable, new result path.\n")

    try:
        with stage:
            started = clock()
            deadline = started + plan["timeout_seconds"]

            def remaining():
                value = deadline - clock()
                if value <= 0:
                    raise TimeoutError("CARLA command deadline elapsed")
                return value

            carla = carla_loader()
            remaining()
            client = carla.Client(_LOCAL_HOST, 2000 if args.port is None else args.port)
            client.set_timeout(min(3.0, remaining()))
            world = client.get_world()
            client.set_timeout(min(3.0, remaining()))
            result = run_carla_session(
                plan, carla_module=carla, client=client, world=world,
                car_policy=policies["car"], walker_policy=policies["walker"],
                car_label=labels["car"], walker_label=labels["walker"],
                exclusive_world=True, placement_reviewed=True, clock=clock,
            )
            remaining()
            check_episode(plan, result)
            stage.write(_json(result))
        remaining()
        os.link(stage.name, args.result)
    except KeyboardInterrupt:
        print(_json({**base, "mode": "local_execution", "status": "interrupted"}), end="")
        return 130
    except Exception:
        # Native error text may contain private paths or implementation data.
        # Failed episodes and unsaved results are never described as complete.
        print(_json({**base, "mode": "local_execution", "status": "inconclusive"}), end="")
        return 1
    finally:
        try:
            os.unlink(stage.name)
        except OSError:
            pass

    print(_json({**base, "mode": "local_execution", "status": "session_recorded"}), end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
