"""Translate a scoped CARLA observation to the plan's crossing origin."""

import math

from .carla_plan import validate_plan

PROJECTION_SCHEMA = "opg.carla-observation-projection.v1"
_MAX_INT = 2**53 - 1
_SCOPE_RADIUS_METRES = 22.0
_ROAD_FIELDS = ("crossing_x", "center_y", "crossing_half_width", "half_width")


def _number(number):
    return type(number) in (int, float) and -_MAX_INT <= number <= _MAX_INT


def _pose(raw, role):
    if not isinstance(raw, dict) or raw.get("role") != role:
        raise ValueError("Expected one scoped pose for the specified role")
    result = {"role": role}
    for name in ("x", "y", "yaw", "speed"):
        value = raw.get(name)
        if not _number(value) or (name == "speed" and value < 0):
            raise ValueError("Invalid CARLA policy pose")
        result[name] = float(value)
    return result


def _translate(pose, origin_x, origin_y):
    x, y = pose["x"] - origin_x, pose["y"] - origin_y
    if not _number(x) or not _number(y):
        raise ValueError("Translated CARLA policy pose is outside numeric bounds")
    return {**pose, "x": x or 0.0, "y": y or 0.0}


def project_carla_observation(observation, *, plan):
    """Project a single scoped episode observation; never search for a peer."""
    plan = validate_plan(plan)
    if not isinstance(observation, dict):
        raise ValueError("Expected a scoped CARLA policy observation")
    role = observation.get("role")
    tick, frame = observation.get("tick"), observation.get("native_frame")
    if (role not in ("car", "walker")
            or type(tick) is not int or not 0 <= tick < plan["horizon_ticks"]
            or type(frame) is not int or not 0 <= frame <= _MAX_INT):
        raise ValueError("Invalid CARLA policy role, tick, or native frame")
    road = observation.get("road")
    planned_road = plan["adapter_config"]["road"]
    if (not isinstance(road, dict) or any(
            not _number(road.get(k)) or road[k] != planned_road[k] for k in _ROAD_FIELDS
    )):
        raise ValueError("CARLA policy road geometry does not match the episode plan")
    origin_x, origin_y = planned_road["crossing_x"], planned_road["center_y"]
    ego = _pose(observation.get("ego"), role)
    nearby = observation.get("nearby")
    if not isinstance(nearby, list) or len(nearby) > 1:
        raise ValueError("Expected zero or one scoped CARLA peer")
    peers = []
    if nearby:
        peer = _pose(nearby[0], "walker" if role == "car" else "car")
        if math.hypot(peer["x"] - ego["x"], peer["y"] - ego["y"]) > _SCOPE_RADIUS_METRES:
            raise ValueError("CARLA peer is outside the scoped observation radius")
        peers.append(_translate(peer, origin_x, origin_y))
    return {
        "role": role, "tick": tick, "native_frame": frame,
        "ego": _translate(ego, origin_x, origin_y), "nearby": peers,
        "road": {**planned_road, "crossing_x": 0.0, "center_y": 0.0},
    }
