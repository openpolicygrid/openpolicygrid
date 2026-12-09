"""Rank recorded local crosswalk starts for fresh two-policy comparisons."""
from __future__ import annotations

import argparse
import heapq
import json
import math
from pathlib import Path
import sys

from .encounter import _CommandPair, _TraceFrames, _digest
from .scenario import GEOMETRY, ROLES, Scenario


SCHEMA = "opg.encounter-catalog.v1"
MAX_LIMIT = 100


def catalog_encounters(stream, *, limit=10, seed=0, ticks=400):
    """Read a binary trace once, returning a deterministic, bounded catalog."""
    if type(limit) is not int or not 1 <= limit <= MAX_LIMIT:
        raise ValueError(f"--limit must be an integer in 1..{MAX_LIMIT}")
    Scenario.seeded(seed, ticks)
    reader = _TraceFrames(stream)
    pair = _CommandPair()
    ranked = []
    eligible = 0
    inspected = 0
    half_width = GEOMETRY["crossing_half_width"]
    half_road = GEOMETRY["half_width"]
    center_y = GEOMETRY["center_y"]
    for tick, line, frame in reader:
        inspected += 1
        commanded = pair.advance(frame, tick)
        if not pair.ready:
            continue
        try:
            scenario = reader.scenario(line, tick, seed, ticks)
        except ValueError:
            # Share the auto encounter's pre-goal and supported-pose checks.
            continue
        eligible += 1
        distance = math.hypot(scenario.car.x - scenario.walker.x, scenario.car.y - scenario.walker.y)
        key = (-distance, -tick)
        if len(ranked) == limit and key <= ranked[0][:2]:
            continue
        entry = {
            "tick": tick,
            "scenario_sha256": _digest(scenario.manifest()),
            "center_distance_m": distance,
            "in_crosswalk_rectangle": {
                role: (abs(getattr(scenario, role).x - GEOMETRY["crossing_x"]) <= half_width
                       and abs(getattr(scenario, role).y - center_y) <= half_road)
                for role in ROLES
            },
            "first_applied_command_ticks": dict(pair.first_applied),
            "command_roles_this_tick": commanded,
        }
        item = (*key, entry)
        if len(ranked) < limit:
            heapq.heappush(ranked, item)
        else:
            heapq.heapreplace(ranked, item)
    return {
        "schema": SCHEMA,
        "trace_sha256": reader.trace_hash.hexdigest(),
        "seed": seed,
        "horizon_ticks": ticks,
        "limit": limit,
        "ranking": ["ascending_center_distance_m", "ascending_tick"],
        "inspected_frames": inspected,
        "eligible_frames": eligible,
        "candidates": [entry for _, _, entry in sorted(ranked, reverse=True)],
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="recorded local kinematic Room JSONL")
    parser.add_argument("--limit", type=int, default=10, help=f"return at most 1..{MAX_LIMIT} ticks")
    parser.add_argument("--seed", type=int, default=0, help="seed for subsequent paired comparisons")
    parser.add_argument("--ticks", type=int, default=400, help="horizon for subsequent paired comparisons")
    args = parser.parse_args(argv)
    try:
        with args.trace.open("rb") as stream:
            report = catalog_encounters(stream, limit=args.limit, seed=args.seed, ticks=args.ticks)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    json.dump(report, sys.stdout, indent=2, sort_keys=True, allow_nan=False)
    print()


if __name__ == "__main__":
    main()
