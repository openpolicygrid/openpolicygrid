"""Seeded local crossing starts and fixed-horizon kinematic measurements.

Positions refer to actor centers, tick samples are discrete, and neither
center distance nor crossing a coordinate establishes physical safety.
"""
from dataclasses import asdict, replace
import math
from pathlib import Path
import stat

from .engine import ROAD, ToyEngine
from .live_start import SCHEMA, live_start_digest, normalize_live_start
from .receipt import _MAX_RECORD_BYTES, _record
from .scenario import BACKEND, ROLES, STEP_SECONDS, Scenario
from .server import LIMITS

HORIZON_TICKS = 90
CAR_GOAL_X_M = 10.0
WALKER_GOAL_Y_M = float(ROAD["half_width"])
_POSE_FIELDS = ("x", "y", "yaw", "speed")


def crossing_case(seed=0):
    """A case shared by all policies in this experiment (90 ticks = 4.5 seconds)."""
    template = Scenario.seeded(seed, horizon_ticks=HORIZON_TICKS)
    scenario = replace(template, car=replace(template.car, x=template.car.x + 5.5),
                       walker=replace(template.walker, y=template.walker.y + 1.3),
                       car_goal_x=CAR_GOAL_X_M, walker_goal_y=WALKER_GOAL_Y_M)
    # Move the standard start closer to the crossing so a full-throttle car
    # and fast walker can reach their respective coordinates in 90 ticks.
    start = normalize_live_start({"schema": SCHEMA, **{
        role: asdict(getattr(scenario, role)) for role in ROLES
    }})
    return {"seed": seed, "live_start": start, "horizon_ticks": scenario.horizon_ticks,
            "live_start_sha256": live_start_digest(start)}


def _read_record(stream):
    raw = stream.readline(_MAX_RECORD_BYTES + 1)
    if not raw:
        raise ValueError("Incomplete crossing trace: missing manifest or prefix tick.")
    if len(raw) > _MAX_RECORD_BYTES or not raw.endswith(b"\n"):
        raise ValueError("Oversized or incomplete crossing trace record.")
    try:
        return _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed crossing trace record.") from None


def _finite(value):
    return type(value) in (int, float) and (
        # Bound integers before float conversion to reject giant JSON values.
        -1e6 <= value <= 1e6
    )


def _checked_actors(row):
    actors = row.get("actors")
    if not isinstance(actors, list) or len(actors) != len(ROLES):
        raise ValueError("Crossing trace prefix must contain both original roles.")
    result = {}
    for actor in actors:
        if not isinstance(actor, dict):
            raise ValueError("Malformed crossing actor.")
        role, ident = actor.get("role"), actor.get("id")
        if (role not in ROLES or role in result or not isinstance(ident, str) or not ident
                or not all(_finite(actor.get(field)) for field in _POSE_FIELDS)
                or not -40 <= actor["x"] <= 40 or not -25 <= actor["y"] <= 25
                or not 0 <= actor["speed"] <= (12 if role == "car" else 2.5)):
            raise ValueError("Malformed crossing actor.")
        result[role] = actor
    if result["car"]["id"] == result["walker"]["id"]:
        raise ValueError("Crossing trace roles must have distinct actor identifiers.")
    return result


def _check_initial_geometry(row, actors, config):
    """Replay exactly one recorded step from the declared spawn poses."""
    applied = row.get("applied")
    if not isinstance(applied, dict) or applied.keys() != {a["id"] for a in actors.values()}:
        raise ValueError("Initial crossing step must record both role commands.")
    actions = {}
    engine = ToyEngine(live_start=config)
    for role, actor in actors.items():
        ident = actor["id"]
        entry = applied[ident]
        if (not isinstance(entry, dict) or entry.get("role") != role
                or entry.get("source") != "command"
                or type(entry.get("accepted_after_tick")) is not int
                or entry["accepted_after_tick"] != 0):
            raise ValueError("Initial crossing step must record both role commands.")
        action = entry.get("action")
        bounds = LIMITS[role]
        if (not isinstance(action, dict) or action.keys() != bounds.keys()
                or any(not _finite(action[key]) or not low <= action[key] <= high
                       for key, (low, high) in bounds.items())
                or (role == "walker" and (math.hypot(action["dx"], action["dy"]) > 1.0 + 1e-12
                    or (action["dx"] == action["dy"] == 0 and action["speed"] != 0)))):
            raise ValueError("Initial crossing step has a malformed applied action.")
        engine.spawn(ident, role)
        actions[ident] = action
    try:
        engine.step(actions, STEP_SECONDS)
        for expected in engine.snapshot():
            actual = actors[expected["role"]]
            # Permit only floating-point rounding noise in the first-step replay.
            if any(not math.isclose(expected[field], actual[field], rel_tol=0.0, abs_tol=1e-10)
                   for field in _POSE_FIELDS):
                raise ValueError("First recorded crossing state does not match the configured start.")
    finally:
        engine.close()


def _center_distance(actors):
    car, walker = (actors[role] for role in ROLES)
    return math.hypot(car["x"] - walker["x"], car["y"] - walker["y"])


def score_crossing(trace_path, case):
    """Measure the first 90 recorded ticks of a separately verified trace.

    Center distance samples the spawn state and the 90 post-step states.
    Signed progress is final minus spawn x (car) or y (walker). Goal flags
    indicate the center reached its threshold at a recorded tick in the prefix.
    The optional suffix is outside the measurement and is not inspected here.
    """
    if not isinstance(case, dict) or case.keys() != {"seed", "live_start", "horizon_ticks", "live_start_sha256"}:
        raise ValueError("Malformed crossing case.")
    expected = crossing_case(case["seed"])
    config = normalize_live_start(case["live_start"])
    if (type(case["horizon_ticks"]) is not int or case["horizon_ticks"] != HORIZON_TICKS
            or config != expected["live_start"] or case["live_start_sha256"] != expected["live_start_sha256"]):
        raise ValueError("Crossing case does not match its seeded configuration.")
    path = Path(trace_path)
    if not stat.S_ISREG(path.stat().st_mode):
        raise ValueError("Crossing trace must be a regular file.")
    minimum = _center_distance(config)
    car_goal = walker_goal = False
    original_ids = None
    with path.open("rb") as stream:
        header = _read_record(stream)
        if (type(header.get("schema")) is not int or header["schema"] != 1
                or header.get("type") != "manifest"
                or header.get("backend") != BACKEND or header.get("road") != ROAD
                or header.get("step_seconds") != STEP_SECONDS
                or header.get("trial_start") != "paired-start"):
            raise ValueError("Scoring requires a matching kinematic paired-room trace.")
        start = header.get("live_start")
        if (not isinstance(start, dict) or start.keys() != {"config", "sha256"}
                or start["sha256"] != expected["live_start_sha256"]
                or normalize_live_start(start["config"]) != config):
            raise ValueError("Trace live start does not match the crossing case.")
        for tick in range(1, HORIZON_TICKS + 1):
            row = _read_record(stream)
            if (type(row.get("tick")) is not int or row["tick"] != tick
                    or row.get("backend") != BACKEND or row.get("road") != ROAD):
                raise ValueError("Crossing trace prefix ticks, backend, or road do not match.")
            actors = _checked_actors(row)
            ids = tuple(actors[role]["id"] for role in ROLES)
            if tick == 1:
                _check_initial_geometry(row, actors, config)
                original_ids = ids
            elif ids != original_ids:
                raise ValueError("Crossing trace prefix does not retain the original paired actors.")
            minimum = min(minimum, _center_distance(actors))
            car_goal |= actors["car"]["x"] >= CAR_GOAL_X_M
            walker_goal |= actors["walker"]["y"] >= WALKER_GOAL_Y_M
    return {
        "ticks": HORIZON_TICKS,
        "min_center_distance_m": minimum,
        "car_progress_m": actors["car"]["x"] - config["car"]["x"],
        "walker_progress_m": actors["walker"]["y"] - config["walker"]["y"],
        "car_goal_reached": car_goal,
        "walker_goal_reached": walker_goal,
        "car_goal_x_m": CAR_GOAL_X_M,
        "walker_goal_y_m": WALKER_GOAL_Y_M,
    }
