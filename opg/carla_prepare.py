"""Validate a CARLA episode plan offline or explicitly inspect local metadata."""
import argparse
import json
import os
from pathlib import Path
import stat

from .carla_plan import load_plan, plan_digest, validate_plan
from .carla_preflight import preflight

SCHEMA = "opg.carla-prepare.v1"
_CHECK_NAMES = frozenset({
    "config", "endpoint", "carla_client", "carla_inspection", "version_match",
    "loaded_map", "car_blueprint", "walker_blueprint", "collision_sensor_blueprint",
    "car_spawn_lane", "car_spawn_elevation", "walker_spawn_lane",
    "walker_ground_support", "crossing_lane", "crosswalk_metadata",
})
_CHECK_STATUSES = frozenset({"pass", "failed", "needs_review", "unverified"})
LIMITATIONS = (
    "Preparation does not spawn actors, tick a world, or change simulator settings.",
    "Plan geometry and metadata checks do not prove spawn clearance, walker ground support, or connectivity.",
    "Exclusive world ownership, episode execution, and physics are not verified.",
)


def prepare(plan, *, inspect_local=False, port=None, timeout=None, carla_module=None):
    """Prepare a plan, optionally using only the legacy read-only loopback preflight."""
    if type(inspect_local) is not bool:
        raise ValueError("inspect_local must be a boolean")
    if not inspect_local and (port is not None or timeout is not None):
        raise ValueError("--port and --timeout require --inspect-local")
    port = 2000 if port is None else port
    timeout = 3.0 if timeout is None else timeout
    if type(port) is not int or not 1 <= port <= 65535:
        raise ValueError("port must be between 1 and 65535")
    if type(timeout) not in (int, float) or not 0 < timeout <= 30:
        raise ValueError("timeout must be above 0 and at most 30 seconds")
    normalized = validate_plan(plan)
    result = {
        "schema": SCHEMA,
        "mode": "read_only_local" if inspect_local else "offline",
        "status": "offline_valid",
        "plan_sha256": plan_digest(normalized),
        "checks": [],
        "limitations": list(LIMITATIONS),
    }
    if not inspect_local:
        return result
    inspected = preflight(normalized["adapter_config"], host="127.0.0.1",
                          port=port, timeout=timeout, carla_module=carla_module)
    result["status"] = {
        "live_checks_passed": "metadata_checks_passed",
        "needs_review": "needs_review",
        "failed": "failed",
    }.get(inspected["status"], "failed")
    # Legacy preflight may include RPC exception text, versions, or remote metadata
    # in its details. Only fixed, documented check/status symbols leave this CLI.
    for item in inspected["checks"]:
        name, level = item["check"], item["status"]
        if name in _CHECK_NAMES and level in _CHECK_STATUSES:
            result["checks"].append({"check": name, "status": level})
    return result


def _read(path):
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("Plan must be a regular local file")
        return load_plan(stream)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("plan", type=Path, help="local JSON from opg carla-plan")
    parser.add_argument("--inspect-local", action="store_true",
                        help="explicit read-only metadata inspection on 127.0.0.1")
    parser.add_argument("--port", type=int, help="local CARLA port (default: 2000)")
    parser.add_argument("--timeout", type=float, help="CARLA RPC timeout, not a whole-run deadline")
    args = parser.parse_args(argv)
    if not args.inspect_local and (args.port is not None or args.timeout is not None):
        parser.error("--port and --timeout require --inspect-local")
    try:
        plan = _read(args.plan)
    except (OSError, ValueError):
        parser.error("Could not read a valid bounded local CARLA episode plan")
    try:
        result = prepare(plan, inspect_local=args.inspect_local, port=args.port, timeout=args.timeout)
    except ValueError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))
    return {"offline_valid": 0, "metadata_checks_passed": 0,
            "needs_review": 1, "failed": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
