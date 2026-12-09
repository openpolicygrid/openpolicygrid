"""Small illustrative JSONL loop for caller-owned policy functions."""

import json
import math
import sys

SCHEMA = "opg.policy-stdio.v1"
MAX_LINE_BYTES = 4096
MAX_WIRE_INT = 2**53 - 1
POSE_FIELDS = ("x", "y", "yaw", "speed")
ROAD_FIELDS = ("half_width", "crossing_x", "crossing_half_width")
ACTION_LIMITS = {
    "car": {"steer": (-1, 1), "throttle": (0, 1), "brake": (0, 1)},
    "walker": {"dx": (-1, 1), "dy": (-1, 1), "speed": (0, 2.5)},
}


def _number(value):
    return (type(value) in (int, float) and math.isfinite(value)
            and -MAX_WIRE_INT <= value <= MAX_WIRE_INT)


def _valid_pose(pose, role):
    return (type(pose) is dict and pose.get("role") == role
            and all(_number(pose.get(field)) for field in POSE_FIELDS))


def _bounded_action(role, action):
    if action is None:
        return None
    limits = ACTION_LIMITS[role]
    if type(action) is not dict or set(action) != set(limits):
        raise ValueError
    for field, (low, high) in limits.items():
        value = action[field]
        if type(value) not in (int, float) or not math.isfinite(value) \
                or not low <= value <= high:
            raise ValueError
    return {field: action[field] for field in limits}


def decide(role, frame, inference=None):
    """Parse one bounded observation, decide, and flush one complete reply."""
    try:
        if len(frame) > MAX_LINE_BYTES or not frame.endswith(b"\n"):
            raise ValueError
        def unique_keys(pairs):
            result = {}
            for key, value in pairs:
                if key in result:
                    raise ValueError
                result[key] = value
            return result

        def reject_constant(_value):
            raise ValueError

        request = json.loads(frame.decode("utf-8"), object_pairs_hook=unique_keys,
                             parse_constant=reject_constant)
        peer_role = "walker" if role == "car" else "car"
        road = request.get("road") if type(request) is dict else None
        road_fields = ROAD_FIELDS + (("center_y",) if type(road) is dict and "center_y" in road else ())
        if (type(request) is not dict or request.get("schema") != SCHEMA
                or request.get("type") != "observation" or request.get("role") != role
                or type(request.get("request_id")) is not int
                or not 1 <= request["request_id"] <= MAX_WIRE_INT
                or type(request.get("tick")) is not int
                or not 0 <= request["tick"] <= MAX_WIRE_INT
                or not _valid_pose(request.get("ego"), role)
                or type(request.get("nearby")) is not list
                or len(request["nearby"]) > 1
                or any(not _valid_pose(peer, peer_role) for peer in request["nearby"])
                or type(road) is not dict
                or any(not _number(road.get(field)) for field in road_fields)):
            raise ValueError
        action = _bounded_action(role, (inference or illustrative_action)(role, request))
        reply = {key: request[key] for key in ("schema", "request_id", "role", "tick")}
        reply.update(type="action", action=action)
        encoded = (json.dumps(reply, separators=(",", ":"), allow_nan=False) + "\n").encode("ascii")
        if len(encoded) > MAX_LINE_BYTES:
            raise ValueError
        sys.stdout.buffer.write(encoded)
        sys.stdout.buffer.flush()
        return True
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError, OverflowError):
        print("policy-sdk: invalid or oversized observation; stopping", file=sys.stderr)
        return False


def illustrative_action(role, request):
    """Toy rule only: illustrative, not trained or safe."""
    ego = request["ego"]
    peer = request["nearby"][0] if request["nearby"] else None
    if role == "car":
        crossing = request["road"]["crossing_x"]
        half = request["road"]["crossing_half_width"]
        visible_crossing_walker = (peer is not None and abs(peer["x"] - crossing) <= half + 1
                                   and abs(peer["y"] - ego["y"]) <= request["road"]["half_width"] + 1)
        return {"steer": 0, "throttle": 0 if visible_crossing_walker else 0.2,
                "brake": 1 if visible_crossing_walker else 0}
    # Cross only when the peer car is absent or sufficiently far away.
    peer_close = peer is not None and abs(peer["x"] - ego["x"]) < 8
    return {"dx": 0, "dy": 0 if peer_close else 1, "speed": 0 if peer_close else 0.75}


def run(role, inference=None):
    while True:
        frame = sys.stdin.buffer.readline(MAX_LINE_BYTES + 1)
        if not frame:
            return 0
        if len(frame) > MAX_LINE_BYTES or not frame.endswith(b"\n"):
            print("policy-sdk: invalid or oversized observation; stopping", file=sys.stderr)
            return 2
        if not decide(role, frame, inference=inference):
            return 2
