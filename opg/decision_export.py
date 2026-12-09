"""Extract narrowly scoped, reconstructed decision pairs from a local trace."""
from __future__ import annotations

import argparse
from collections import Counter, deque
import json
import math
import os
from pathlib import Path
import stat
import sys

from .client import _action_payload
from .scenario import BACKEND, GEOMETRY, ROAD, ROLES, STEP_SECONDS

SCHEMA = "opg.decision-export.v1"
MAX_SOURCE_AGE = 128
MAX_ACTION_LEAD = 6
MAX_LINE_BYTES = 64 * 1024
MAX_TRACE_BYTES = 64 * 1024 * 1024
MAX_ROWS = 5000
_MAX_TICK = (1 << 63) - 1
_EXCLUSIONS = (
    "hold", "fallback", "unreported_source", "invalid_source_or_timing",
    "no_recorded_source", "actor_changed", "invalid_pose", "invalid_action", "row_limit",
)
_POSE_FIELDS = ("x", "y", "yaw", "speed")


def _unique_keys(items):
    result = {}
    for key, value in items:
        if key in result:
            raise ValueError("Duplicate key")
        result[key] = value
    return result


def _bad_constant(_value):
    raise ValueError("Nonstandard JSON number")


def _records(stream):
    size = 0
    number = 0
    while True:
        line = stream.readline(MAX_LINE_BYTES + 1)
        if not line:
            return
        number += 1
        size += len(line)
        if size > MAX_TRACE_BYTES or len(line) > MAX_LINE_BYTES:
            raise ValueError("Trace exceeds the decision export input limits")
        if not line.endswith(b"\n"):
            raise ValueError(f"Trace line {number} is incomplete")
        try:
            record = json.loads(line.decode("utf-8"), object_pairs_hook=_unique_keys,
                                parse_constant=_bad_constant)
        except (UnicodeError, RecursionError, ValueError):
            raise ValueError(f"Invalid trace JSON on line {number}") from None
        if type(record) is not dict:
            raise ValueError(f"Expected a trace object on line {number}")
        yield number, record


def _integer(value):
    return type(value) is int and 0 <= value <= _MAX_TICK


def _pose(actor):
    out = {}
    for key in _POSE_FIELDS:
        value = actor.get(key)
        limit = {"x": 40, "y": 25, "yaw": 1e6, "speed": 12 if actor["role"] == "car" else 2.5}[key]
        lower = 0 if key == "speed" else -limit
        if type(value) not in (int, float) or not lower <= value <= limit:
            return None
        out[key] = value
    return {"role": actor["role"], **out}


def _actors(frame):
    rows = frame.get("actors")
    if type(rows) is not list or len(rows) > len(ROLES):
        raise ValueError("Malformed kinematic actor list")
    out = {}
    ids = set()
    for row in rows:
        if (type(row) is not dict or row.get("role") not in ROLES
                or row["role"] in out or type(row.get("id")) is not str
                or not 0 < len(row["id"]) <= 128 or row["id"] in ids):
            raise ValueError("Malformed or duplicate kinematic actor")
        out[row["role"]] = (row["id"], _pose(row))
        ids.add(row["id"])
    return out


def export_decisions(stream, *, role=None, limit=1000):
    """Read binary JSONL once; retain only a bounded set of export rows and source frames."""
    if role is not None and role not in ROLES:
        raise ValueError("Choose car or walker")
    if type(limit) is not int or not 1 <= limit <= MAX_ROWS:
        raise ValueError(f"Row limit must be in 1..{MAX_ROWS}")
    records = _records(stream)
    _, manifest = next(records, (0, {}))
    if (manifest.get("type") != "manifest" or type(manifest.get("schema")) is not int
            or manifest["schema"] != 1 or manifest.get("backend") != BACKEND
            or manifest.get("step_seconds") != STEP_SECONDS
            or manifest.get("road") not in (ROAD, GEOMETRY)):
        raise ValueError("Expected a schema-1 OPG kinematic trace")
    road = dict(GEOMETRY if "center_y" in manifest["road"] else ROAD)
    history = {}
    times = deque()
    identity = {}
    generations = dict.fromkeys(ROLES, 0)
    previous = 0
    excluded = Counter(dict.fromkeys(_EXCLUSIONS, 0))
    rows = []
    for _, frame in records:
        tick = frame.get("tick")
        if (not _integer(tick) or tick <= previous or frame.get("backend") != BACKEND
                or frame.get("road") != road or type(frame.get("applied")) is not dict):
            raise ValueError("Invalid kinematic frame sequence or envelope")
        if tick != previous + 1:
            history.clear()
            times.clear()
            identity.clear()
        previous = tick
        while times and times[0] < tick - MAX_SOURCE_AGE - MAX_ACTION_LEAD:
            del history[times.popleft()]
        actors = _actors(frame)
        this = {}
        for actor_role in ROLES:
            ident, pose = actors.get(actor_role, (None, None))
            if identity.get(actor_role) != ident:
                generations[actor_role] += 1
            identity[actor_role] = ident
            if ident is not None:
                this[actor_role] = (generations[actor_role], pose)

        if set(frame["applied"]) != {ident for ident, _ in actors.values()}:
            raise ValueError("Applied commands do not match the current actors")
        for actor_role in ROLES:
            if actor_role not in actors or (role is not None and actor_role != role):
                continue
            ident = actors[actor_role][0]
            command = frame["applied"][ident]
            if type(command) is not dict or command.get("role") != actor_role:
                raise ValueError("Invalid applied command role")
            kind = command.get("source")
            if kind in ("hold", "fallback"):
                excluded[kind] += 1
                continue
            if kind != "command":
                raise ValueError("Unknown applied command source")
            if "source_observation_tick" not in command:
                excluded["unreported_source"] += 1
                continue
            source = command["source_observation_tick"]
            accepted = command.get("accepted_after_tick")
            if (not _integer(source) or not _integer(accepted)
                    or not 1 <= tick - accepted <= MAX_ACTION_LEAD
                    or not 0 <= accepted - source <= MAX_SOURCE_AGE):
                excluded["invalid_source_or_timing"] += 1
                continue
            source_frame = history.get(source)
            if source_frame is None:
                excluded["no_recorded_source"] += 1
                continue
            if (actor_role not in source_frame
                    or source_frame[actor_role][0] != this[actor_role][0]):
                excluded["actor_changed"] += 1
                continue
            peer_role = "walker" if actor_role == "car" else "car"
            ego = source_frame[actor_role][1]
            peer = source_frame.get(peer_role, (None, None))[1]
            if ego is None or (peer_role in source_frame and peer is None):
                excluded["invalid_pose"] += 1
                continue
            try:
                action = _action_payload(actor_role, command.get("action"))
            except (TypeError, ValueError):
                excluded["invalid_action"] += 1
                continue
            if len(rows) == limit:
                excluded["row_limit"] += 1
                continue
            nearby = [] if peer is None or math.hypot(
                ego["x"] - peer["x"], ego["y"] - peer["y"]) > 22 else [peer]
            rows.append({"role": actor_role, "source_observation_tick": source,
                         "applied_tick": tick, "observation": {"ego": ego, "nearby": nearby},
                         "action": action})
        history[tick] = this
        times.append(tick)
    return {
        "schema": SCHEMA, "backend": BACKEND, "step_seconds": STEP_SECONDS,
        "source_tick_provenance": "client_reported",
        "observation_provenance": "reconstructed_from_trace",
        "road": road, "role_filter": role, "rows": rows, "exclusions": dict(excluded),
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
            report = export_decisions(source, role=args.role, limit=args.limit)
        result = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except (ValueError, OSError):
        print("decision-export: invalid or unavailable kinematic trace or arguments", file=sys.stderr)
        return 2
    print(result)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
