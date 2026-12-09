"""Describe and transform the scoped stdin/stdout policy observation."""
import argparse
import json

from .client import CAR_ACTION, WALKER_ACTION
from .policy_wire import MAX_LINE_BYTES, MAX_WIRE_INT, SCHEMA, PolicyWireError, _POSE, _ROAD, _request


VECTOR_ORDER = tuple(f"{who}.{field}" for who in ("ego", "peer") for field in _POSE) + ("peer.visible",)
_POSE_UNITS = {"x": "m", "y": "m", "yaw": "rad", "speed": "m/s"}
_ACTION_UNITS = {"steer": "normalized", "throttle": "normalized", "brake": "normalized",
                 "dx": "direction_component", "dy": "direction_component", "speed": "m/s"}


def _peer(role):
    if role not in ("car", "walker"):
        raise ValueError("Choose car or walker")
    return "walker" if role == "car" else "car"


def policy_input_contract(role):
    """Describe actual v1 wire constraints; numeric ranges are not normalizers."""
    peer = _peer(role)
    def integer(minimum):
        return {"type": "integer", "minimum": minimum, "maximum": MAX_WIRE_INT}

    def number(unit):
        return {"type": "number", "unit": unit, "finite": True,
                "minimum": -MAX_WIRE_INT, "maximum": MAX_WIRE_INT}

    def actor(actor_role):
        return {"exact_fields": {"role": {"const": actor_role},
                                 **{key: number(_POSE_UNITS[key]) for key in _POSE}}}

    actions = CAR_ACTION if role == "car" else WALKER_ACTION
    return {
        "schema": "opg.policy-input.v1", "role": role, "wire_schema": SCHEMA,
        "frame": {"encoding": "UTF-8 JSONL", "maximum_bytes_including_newline": MAX_LINE_BYTES},
        "observation": {"exact_fields": {
            "schema": {"const": SCHEMA}, "type": {"const": "observation"}, "role": {"const": role},
            "request_id": integer(1), "tick": integer(0), "ego": actor(role),
            "nearby": {"type": "array", "minimum_items": 0, "maximum_items": 1,
                       "items": actor(peer), "empty_means": "peer_not_visible_or_not_present"},
            "road": {"required_fields": {key: number("m") for key in _ROAD},
                     "optional_fields": {"center_y": number("m")}, "extra_fields": False},
        }},
        "action_reply": {"exact_fields": {
            "schema": {"const": SCHEMA}, "type": {"const": "action"}, "role": {"const": role},
            "request_id": {**integer(1), "echo_observation": True},
            "tick": {**integer(0), "echo_observation": True},
            "action": {"nullable": True, "null_means": "abstain",
                       "exact_fields": {key: {**number(_ACTION_UNITS[key]), "minimum": lo, "maximum": hi}
                                        for key, (lo, hi) in actions.items()}},
        }},
        "vector": {"order": list(VECTOR_ORDER), "missing_peer_fill": 0,
                   "visibility_mask": {"visible": 1, "missing": 0},
                   "normalization": "none"},
    }


def observation_vector(observation):
    """Convert a decoded wire request to ordered ego/peer poses and a mask."""
    if not isinstance(observation, dict):
        raise ValueError("Expected a policy wire observation")
    role = observation.get("role")
    _peer(role)
    request_id = observation.get("request_id")
    if type(request_id) is not int or not 1 <= request_id <= MAX_WIRE_INT:
        raise ValueError("Invalid policy wire request ID")
    try:
        projected = _request(role, request_id, observation)
    except PolicyWireError as exc:
        raise ValueError("Invalid policy wire observation") from exc
    if projected != observation:
        raise ValueError("Expected exactly the projected wire fields")
    ego = tuple(projected["ego"][key] for key in _POSE)
    peer = projected["nearby"]
    return ego + (tuple(peer[0][key] for key in _POSE) + (1,) if peer else (0,) * (len(_POSE) + 1))


def example_observation(role):
    """Return one synthetic bridge observation from the wire projector."""
    _peer(role)
    x, y = (-15, -1.8) if role == "car" else (0, -6)
    return _request(role, 1, {
        "tick": 0, "ego": {"role": role, "x": x, "y": y, "yaw": 0, "speed": 0},
        "nearby": [], "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6},
    })


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("role", choices=("car", "walker"))
    parser.add_argument("--example", action="store_true", help="show a synthetic input and its ordered vector")
    args = parser.parse_args(argv)
    if args.example:
        observation = example_observation(args.role)
        result = {"observation": observation, "vector_order": VECTOR_ORDER,
                  "vector": observation_vector(observation)}
    else:
        result = policy_input_contract(args.role)
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
