"""Export scoped observations recorded when issuing matched fresh decisions."""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import stat
import sys
from pathlib import Path

from .client import _action_payload
from .decision_export import (
    MAX_ACTION_LEAD,
    MAX_ROWS,
    MAX_SOURCE_AGE,
    MAX_TRACE_BYTES,
    _actors,
    _integer,
    _pose,
    _records,
)
from .scenario import BACKEND, GEOMETRY, ROAD, ROLES, STEP_SECONDS

SCHEMA = "opg.issued-decision-export.v1"
PROVENANCE = "server_issued_scoped"
EXCLUSIONS = (
    "hold", "fallback", "unissued", "invalid_source_or_timing",
    "invalid_issued_observation", "invalid_action", "row_limit",
)
_OBS_KEYS = {"tick", "ego", "nearby", "road"}
_POSE_KEYS = {"role", "x", "y", "yaw", "speed"}
_ROW_KEYS = {"role", "source_observation_tick", "applied_tick", "observation", "action"}


class _HashedReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def readline(self, size):
        line = self.stream.readline(size)
        self.digest.update(line)
        return line


def _road(value):
    return (type(value) is dict and value in (ROAD, GEOMETRY)
            and all(type(number) in (int, float) for number in value.values()))


def _scoped_pose(value, role):
    if type(value) is not dict or set(value) != _POSE_KEYS or value["role"] != role:
        raise ValueError("Invalid issued pose")
    normalized = _pose(value)
    if normalized is None:
        raise ValueError("Invalid issued pose")
    return normalized


def _observation(value, role, source):
    if (type(value) is not dict or set(value) != _OBS_KEYS
            or not _integer(value["tick"]) or value["tick"] != source
            or not _road(value["road"]) or type(value["nearby"]) is not list
            or len(value["nearby"]) > 1):
        raise ValueError("Invalid issued observation")
    ego = _scoped_pose(value["ego"], role)
    peer_role = "walker" if role == "car" else "car"
    nearby = [_scoped_pose(pose, peer_role) for pose in value["nearby"]]
    if nearby and math.hypot(ego["x"] - nearby[0]["x"], ego["y"] - nearby[0]["y"]) > 22:
        raise ValueError("Issued peer is outside observation scope")
    return {"tick": source, "ego": ego, "nearby": nearby, "road": dict(value["road"])}


def validate_issued_row(row, *, role=None):
    """Validate one exact export row and return a fresh allowlisted copy."""
    if type(row) is not dict or set(row) != _ROW_KEYS:
        raise ValueError("Invalid issued decision row")
    actor_role = row["role"]
    source, applied = row["source_observation_tick"], row["applied_tick"]
    if (actor_role not in ROLES or (role is not None and role != actor_role)
            or not _integer(source) or not _integer(applied)
            or not 1 <= applied - source <= MAX_SOURCE_AGE + MAX_ACTION_LEAD):
        raise ValueError("Invalid issued decision role or timing")
    return {
        "role": actor_role, "source_observation_tick": source, "applied_tick": applied,
        "observation": _observation(row["observation"], actor_role, source),
        "action": _action_payload(actor_role, row["action"]),
    }


def export_issued_decisions(stream, *, role=None, limit=1000):
    """Read local trace bytes once; never reconstruct from historical frames."""
    if role is not None and role not in ROLES:
        raise ValueError("Choose car or walker")
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"Row limit must be in 1..{MAX_ROWS}")
    source = _HashedReader(stream)
    records = _records(source)
    _, manifest = next(records, (0, {}))
    road = manifest.get("road")
    if (manifest.get("type") != "manifest" or type(manifest.get("schema")) is not int
            or manifest["schema"] != 1 or manifest.get("backend") != BACKEND
            or manifest.get("step_seconds") != STEP_SECONDS or not _road(road)):
        raise ValueError("Expected a schema-1 OPG kinematic trace")

    excluded, rows = dict.fromkeys(EXCLUSIONS, 0), []
    previous = 0
    for _, frame in records:
        tick = frame.get("tick")
        if (not _integer(tick) or tick != previous + 1 or frame.get("backend") != BACKEND
                or not _road(frame.get("road")) or frame["road"] != road
                or type(frame.get("applied")) is not dict):
            raise ValueError("Invalid kinematic frame sequence or envelope")
        previous = tick
        actors = _actors(frame)
        if set(frame["applied"]) != {ident for ident, _ in actors.values()}:
            raise ValueError("Applied commands do not match the current actors")
        for actor_role in ROLES:
            if actor_role not in actors:
                continue
            ident, _ = actors[actor_role]
            command = frame["applied"][ident]
            if type(command) is not dict or command.get("role") != actor_role:
                raise ValueError("Invalid applied command role")
            kind = command.get("source")
            if kind not in ("hold", "fallback", "command"):
                raise ValueError("Unknown applied command source")
            if role is not None and actor_role != role:
                continue
            if kind in ("hold", "fallback"):
                excluded[kind] += 1
                continue
            if "issued_observation" not in command:
                excluded["unissued"] += 1
                continue
            observed, accepted = command.get("source_observation_tick"), command.get("accepted_after_tick")
            if (not _integer(observed) or not _integer(accepted)
                    or not 1 <= tick - accepted <= MAX_ACTION_LEAD
                    or not 0 <= accepted - observed <= MAX_SOURCE_AGE):
                excluded["invalid_source_or_timing"] += 1
                continue
            try:
                observation = _observation(command["issued_observation"], actor_role, observed)
                if observation["road"] != road:
                    raise ValueError("Issued road does not match trace")
            except ValueError:
                excluded["invalid_issued_observation"] += 1
                continue
            try:
                action = _action_payload(actor_role, command.get("action"))
            except (TypeError, ValueError):
                excluded["invalid_action"] += 1
                continue
            if len(rows) == limit:
                excluded["row_limit"] += 1
                continue
            rows.append({"role": actor_role, "source_observation_tick": observed,
                         "applied_tick": tick, "observation": observation, "action": action})
    return {
        "schema": SCHEMA, "backend": BACKEND, "step_seconds": STEP_SECONDS,
        "trace_sha256": source.digest.hexdigest(), "observation_provenance": PROVENANCE,
        "role_filter": role, "rows": rows, "exclusions": excluded,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("--role", choices=ROLES)
    parser.add_argument("--limit", type=int, default=1000)
    args = parser.parse_args(argv)
    try:
        fd = os.open(args.trace, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0)
                     | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd, "rb") as source:
            info = os.fstat(source.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > MAX_TRACE_BYTES:
                raise ValueError("Expected a bounded regular file")
            report = export_issued_decisions(source, role=args.role, limit=args.limit)
        result = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (ValueError, OSError):
        print("issued-export: invalid or unavailable kinematic trace or arguments", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
