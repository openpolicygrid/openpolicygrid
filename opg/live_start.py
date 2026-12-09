"""Validated starting poses for a trusted local kinematic room."""
from __future__ import annotations

import argparse
import hashlib
import json
import math

from .scenario import Pose, ROLES, Scenario

SCHEMA = "opg.live-start.v1"
MAX_BYTES = 4096
_FIELDS = ("x", "y", "yaw", "speed")


def normalize_live_start(config):
    """Validate the exact schema and return a defensive, canonical pose mapping."""
    if type(config) is not dict or set(config) != {"schema", *ROLES} or config["schema"] != SCHEMA:
        raise ValueError("Expected an opg.live-start.v1 object with exactly car and walker poses")
    normalized = {"schema": SCHEMA}
    poses = {}
    for role in ROLES:
        pose = config[role]
        if type(pose) is not dict or set(pose) != set(_FIELDS):
            raise ValueError(f"{role} pose must contain exactly x, y, yaw, and speed")
        fields = {}
        for key in _FIELDS:
            value = pose[key]
            if type(value) not in (float, int):
                raise ValueError(f"{role}.{key} must be finite and numeric")
            try:
                number = float(value)
            except OverflowError:
                raise ValueError(f"{role}.{key} must be finite and numeric") from None
            if not math.isfinite(number):
                raise ValueError(f"{role}.{key} must be finite and numeric")
            fields[key] = number or 0.0
        normalized[role] = fields
        poses[role] = Pose(**fields)
    Scenario(0, **poses)
    return normalized


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate key in live-start JSON")
        result[key] = value
    return result


def _invalid_constant(_token):
    raise ValueError("Nonstandard JSON number in live-start file")


def load_live_start(stream):
    """Read one bounded UTF-8 JSON document from a binary stream."""
    data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError("Live-start configuration exceeds 4 KiB")
    try:
        config = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_object,
                            parse_constant=_invalid_constant)
    except (UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Live-start configuration must be a UTF-8 JSON object") from exc
    return normalize_live_start(config)


def live_start_digest(config):
    """SHA-256 of canonical normalized settings, independent of input formatting."""
    canonical = json.dumps(normalize_live_start(config), sort_keys=True,
                           separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def main(argv=None):
    parser = argparse.ArgumentParser(description="Print example kinematic live-room spawn poses")
    parser.parse_args(argv)
    example = normalize_live_start({
        "schema": SCHEMA,
        "car": {"x": -10, "y": -1.8, "yaw": 0, "speed": 0},
        "walker": {"x": 0, "y": -4.5, "yaw": math.pi / 2, "speed": 0},
    })
    print(json.dumps(example, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
