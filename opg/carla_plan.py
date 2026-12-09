"""Compile bounded CARLA episode plans without connecting to a simulator."""
import argparse
import hashlib
import json
from pathlib import Path

from .carla_preflight import validate_config

SCHEMA = "opg.carla-episode.v1"
STEP_SECONDS = 0.05
MAX_TICKS = 2000
MAX_TIMEOUT = 120
MAX_JSON_BYTES = 32768


def _exact(obj, keys, label):
    if type(obj) is not dict or set(obj) != set(keys):
        raise ValueError(f"Unexpected fields in {label}")


def _number(value, label):
    if type(value) not in (int, float) or not -1_000_000 <= value <= 1_000_000:
        raise ValueError(f"{label} must be finite and within ±1,000,000")
    return float(value) or 0.0


def _config(config):
    _exact(config, ("map", "road", "car", "walker"), "adapter config")
    _exact(config["road"], ("crossing_x", "center_y", "crossing_half_width", "half_width"), "road")
    for role in ("car", "walker"):
        pose = config[role]
        if type(pose) is not dict or set(pose) not in (
            {"blueprint", "location"}, {"blueprint", "location", "yaw"}
        ):
            raise ValueError(f"Unexpected fields in {role} placement")
        _exact(pose["location"], ("x", "y", "z"), role + " location")
    result = validate_config(config)
    for role in ("car", "walker"):
        if len(result[role]["blueprint"]) > 160:
            raise ValueError("Blueprint identifier is too long")
        pose = result[role]
        pose["yaw"] = pose["yaw"] or 0.0
        pose["location"] = {key: val or 0.0 for key, val in pose["location"].items()}
    if len(result["map"]) > 120 or result["map"] in (".", ".."):
        raise ValueError("Invalid short map name")
    result["road"] = {key: val or 0.0 for key, val in result["road"].items()}
    return result


def compile_plan(config, *, car_goal_x, walker_goal_y, ticks, timeout=30.0):
    """Normalize explicit world placements and coordinate goal thresholds."""
    config = _config(config)
    x = _number(car_goal_x, "Car goal x")
    y = _number(walker_goal_y, "Walker goal y")
    road = config["road"]
    if x <= road["crossing_x"] + road["crossing_half_width"]:
        raise ValueError("Car goal x must be beyond the crossing on the positive-x side")
    if y <= road["center_y"] + road["half_width"]:
        raise ValueError("Walker goal y must be beyond the road on the positive-y side")
    if type(ticks) is not int or not 1 <= ticks <= MAX_TICKS:
        raise ValueError(f"Horizon must be 1..{MAX_TICKS} ticks")
    timeout = _number(timeout, "Timeout")
    if not 0 < timeout <= MAX_TIMEOUT:
        raise ValueError(f"Timeout must be positive and at most {MAX_TIMEOUT} seconds")
    return {"schema": SCHEMA, "adapter_config": config, "goals": {"car_x": x, "walker_y": y},
            "step_seconds": STEP_SECONDS, "horizon_ticks": ticks, "timeout_seconds": timeout}


def validate_plan(plan):
    """Return a validated normalized plan; do not modify caller-owned values."""
    _exact(plan, ("schema", "adapter_config", "goals", "step_seconds", "horizon_ticks",
                  "timeout_seconds"), "episode plan")
    if plan["schema"] != SCHEMA or plan["step_seconds"] != STEP_SECONDS:
        raise ValueError("Unsupported CARLA plan schema or timestep")
    _exact(plan["goals"], ("car_x", "walker_y"), "goals")
    return compile_plan(plan["adapter_config"], car_goal_x=plan["goals"]["car_x"],
                        walker_goal_y=plan["goals"]["walker_y"], ticks=plan["horizon_ticks"],
                        timeout=plan["timeout_seconds"])


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON field")
        result[key] = value
    return result


def _constant(_):
    raise ValueError("Nonstandard JSON number")


def _load(stream):
    raw = stream.read(MAX_JSON_BYTES + 1)
    if len(raw) > MAX_JSON_BYTES:
        raise ValueError("CARLA plan/configuration exceeds 32 KiB")
    try:
        return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Expected bounded UTF-8 JSON") from exc


def load_plan(stream):
    """Read a bounded binary JSON stream and return a normalized plan."""
    return validate_plan(_load(stream))


def plan_digest(plan):
    canonical = json.dumps(validate_plan(plan), sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("config", type=Path, help="explicit native map/road/placement JSON")
    parser.add_argument("--car-goal-x", required=True, type=float)
    parser.add_argument("--walker-goal-y", required=True, type=float)
    parser.add_argument("--ticks", required=True, type=int)
    parser.add_argument("--timeout", type=float, default=30.0)
    args = parser.parse_args(argv)
    try:
        with args.config.open("rb") as stream:
            plan = compile_plan(_load(stream), car_goal_x=args.car_goal_x, walker_goal_y=args.walker_goal_y,
                                ticks=args.ticks, timeout=args.timeout)
    except OSError:
        parser.error("Could not read the local CARLA configuration")
    except (ValueError, TypeError) as exc:
        parser.error(str(exc))
    print(json.dumps(plan, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
