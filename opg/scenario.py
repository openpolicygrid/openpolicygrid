"""Versioned kinematic crosswalk initial states, independent of trace playback."""
from __future__ import annotations

from dataclasses import asdict, dataclass
import json
import math
import random

from .engine import ROAD, ToyEngine

SCHEMA = "opg.crosswalk.v1"
ROLES = ("car", "walker")
BACKEND = ToyEngine.name
STEP_SECONDS = 0.05
GEOMETRY = {**ROAD, "center_y": 0}
MAX_TICKS = 12_000


@dataclass(frozen=True)
class Pose:
    x: float
    y: float
    yaw: float
    speed: float


@dataclass(frozen=True)
class Scenario:
    seed: int
    car: Pose
    walker: Pose
    car_goal_x: float = 10.0
    walker_goal_y: float = 5.0
    horizon_ticks: int = 400
    source_tick: int | None = None

    def __post_init__(self):
        if type(self.seed) is not int or not 0 <= self.seed < 2**32:
            raise ValueError("seed must be an unsigned 32-bit integer")
        if type(self.horizon_ticks) is not int or not 1 <= self.horizon_ticks <= MAX_TICKS:
            raise ValueError(f"horizon_ticks must be an integer in 1..{MAX_TICKS}")
        if self.source_tick is not None and (type(self.source_tick) is not int or self.source_tick < 0):
            raise ValueError("live trace tick must be a non-negative integer")
        for role in ROLES:
            pose = getattr(self, role)
            if not isinstance(pose, Pose):
                raise ValueError(f"{role} initial state is not a pose")
            _number(pose.x, -40, 40, f"{role}.x")
            _number(pose.y, -25, 25, f"{role}.y")
            # ToyEngine stores unwrapped yaw.
            _number(pose.yaw, -1e6, 1e6, f"{role}.yaw")
            _number(pose.speed, 0, 12 if role == "car" else 2.5, f"{role}.speed")
        _number(self.car_goal_x, 0, 40, "car_goal_x")
        _number(self.walker_goal_y, 4, 25, "walker_goal_y")
        if self.car_goal_x <= self.car.x or self.walker_goal_y <= self.walker.y:
            raise ValueError("start poses must be before their respective goals")
        if self.car_goal_x <= GEOMETRY["crossing_half_width"]:
            raise ValueError("car goal must be beyond the crosswalk")

    @classmethod
    def seeded(cls, seed=0, horizon_ticks=400):
        # Concrete poses are stored in the manifest; loading never regenerates them.
        rng = random.Random(seed)
        return cls(seed, Pose(-15.0 - 2.0 * rng.random(), -1.8, 0.0, 0.0),
                   Pose(0.0, -5.6 - 0.8 * rng.random(), math.pi / 2, 0.0),
                   horizon_ticks=horizon_ticks)

    def manifest(self):
        return {
            "schema": SCHEMA, "backend": BACKEND, "step_seconds": STEP_SECONDS,
            "seed": self.seed, "horizon_ticks": self.horizon_ticks,
            "road": dict(GEOMETRY),
            "initial": {role: asdict(getattr(self, role)) for role in ROLES},
            "goals": {"car_x": self.car_goal_x, "walker_y": self.walker_goal_y},
            "source": {"kind": "seeded"} if self.source_tick is None else
                      {"kind": "kinematic_trace_state", "tick": self.source_tick},
        }

    @classmethod
    def from_manifest(cls, data):
        try:
            if (data["schema"] != SCHEMA or data["backend"] != BACKEND
                    or data["step_seconds"] != STEP_SECONDS or data["road"] != GEOMETRY):
                raise ValueError("Unsupported scenario schema, backend, timestep, or geometry")
            source = data["source"]
            if source == {"kind": "seeded"}:
                tick = None
            elif (source["kind"] == "kinematic_trace_state"
                  and set(source) == {"kind", "tick"} and source["tick"] is not None):
                tick = source["tick"]
            else:
                raise ValueError("Unsupported scenario source")
            return cls(data["seed"], Pose(**data["initial"]["car"]), Pose(**data["initial"]["walker"]),
                       data["goals"]["car_x"], data["goals"]["walker_y"], data["horizon_ticks"], tick)
        except (KeyError, TypeError) as exc:
            raise ValueError("Missing or invalid scenario fields") from exc

    def reset(self):
        """Fresh engine with stable benchmark actor IDs and no live room state."""
        engine = ToyEngine()
        for role in ROLES:
            engine.spawn(role, role)
            engine.actors[role].update(asdict(getattr(self, role)))
        return engine


def _number(value, lower, upper, field):
    if type(value) not in (int, float) or not lower <= value <= upper:
        raise ValueError(f"{field} outside [{lower}, {upper}]")


def from_trace(lines, tick, seed=0, horizon_ticks=400):
    """Extract one kinematic state; do not import IDs, actions, policies, or timings."""
    if type(tick) is not int or tick < 1:
        raise ValueError("trace tick must be a positive integer")
    stream = iter(lines)
    try:
        header = json.loads(next(stream))
        if (header.get("type") != "manifest" or header["schema"] != 1
                or header["backend"] != BACKEND or header["step_seconds"] != STEP_SECONDS
                or header["road"] not in (ROAD, GEOMETRY)):
            raise ValueError("Only matching schema-1 kinematic room traces can seed a scenario")
        for line in stream:
            frame = json.loads(line)
            if frame.get("tick") != tick:
                continue
            if frame["backend"] != BACKEND or frame["road"] not in (ROAD, GEOMETRY):
                raise ValueError("Trace frame backend or road does not match manifest")
            actors = frame["actors"]
            if len(actors) != 2 or {a["role"] for a in actors} != set(ROLES):
                raise ValueError("Trace frame must contain both roles")
            by_role = {a["role"]: Pose(*(a[k] for k in ("x", "y", "yaw", "speed"))) for a in actors}
            return Scenario(seed, **by_role, horizon_ticks=horizon_ticks, source_tick=tick)
    except (StopIteration, KeyError, AttributeError, TypeError) as exc:
        raise ValueError("Malformed or empty room trace") from exc
    raise ValueError(f"Trace contains no frame at tick {tick}")
