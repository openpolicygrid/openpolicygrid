"""Select one local kinematic encounter state and run a fresh paired comparison."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import sys

from . import evaluate
from .scenario import BACKEND, GEOMETRY, ROAD, ROLES, STEP_SECONDS, Scenario, from_trace


SCHEMA = "opg.encounter.v1"


def _digest(data):
    canonical = json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _record(line, number):
    try:
        item = json.loads(line.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"Trace line {number} is not UTF-8 JSON") from exc
    if not isinstance(item, dict):
        raise ValueError(f"Trace line {number} must be a JSON object")
    return item


def _pair(frame):
    actors = frame.get("actors")
    if not isinstance(actors, list) or len(actors) != len(ROLES):
        return None
    roles = {}
    for actor in actors:
        if not isinstance(actor, dict):
            return None
        role, ident = actor.get("role"), actor.get("id")
        if role not in ROLES or not isinstance(ident, str) or not ident:
            return None
        roles[role] = ident
    if set(roles) != set(ROLES) or len(set(roles.values())) != len(ROLES):
        return None
    return tuple(roles[role] for role in ROLES)


class _TraceFrames:
    """Stream the shared encounter envelope, hashing all bytes as consumed."""

    def __init__(self, stream):
        self.stream = stream
        self.raw_header = stream.readline()
        if not self.raw_header:
            raise ValueError("Room trace is empty")
        header = _record(self.raw_header, 1)
        if (header.get("type") != "manifest" or type(header.get("schema")) is not int
                or header["schema"] != 1 or header.get("backend") != BACKEND
                or header.get("step_seconds") != STEP_SECONDS
                or header.get("road") not in (ROAD, GEOMETRY)):
            raise ValueError("Only matching schema-1 kinematic room traces are supported")
        self.trace_hash = hashlib.sha256(self.raw_header)

    def __iter__(self):
        last_tick = 0
        for line_number, line in enumerate(self.stream, 2):
            self.trace_hash.update(line)
            frame = _record(line, line_number)
            tick = frame.get("tick")
            if type(tick) is not int or tick <= last_tick:
                raise ValueError(f"Trace line {line_number} must have a strictly increasing positive tick")
            last_tick = tick
            yield tick, line, frame

    def scenario(self, line, tick, seed, ticks):
        return from_trace((self.raw_header, line), tick, seed, ticks)


class _CommandPair:
    """Keep command evidence for the current uninterrupted actor pair only."""

    def __init__(self):
        self.pair = None
        self.first_applied = {}

    def advance(self, frame, tick):
        pair = _pair(frame)
        if pair != self.pair:
            self.first_applied.clear()
            self.pair = pair
        applied = frame.get("applied")
        roles_this_tick = []
        if pair is not None and isinstance(applied, dict):
            for role, ident in zip(ROLES, pair):
                action = applied.get(ident)
                if (isinstance(action, dict) and action.get("role") == role
                        and action.get("source") == "command"):
                    self.first_applied.setdefault(role, tick)
                    roles_this_tick.append(role)
        return roles_this_tick

    @property
    def ready(self):
        return len(self.first_applied) == len(ROLES)


def _select(stream, tick, seed, ticks):
    if tick is not None and (type(tick) is not int or tick < 1):
        raise ValueError("--tick must be a positive integer")
    # Validate argument ranges even when no suitable trace frame exists.
    Scenario.seeded(seed, ticks)
    reader = _TraceFrames(stream)
    chosen = None
    pair = _CommandPair()
    for frame_tick, line, frame in reader:
        if chosen is not None or (tick is not None and frame_tick != tick):
            continue
        if tick is None:
            pair.advance(frame, frame_tick)
            if not pair.ready:
                continue
        try:
            chosen = reader.scenario(line, frame_tick, seed, ticks)
        except ValueError as exc:
            if tick is not None:
                raise ValueError(f"Tick {tick} cannot seed a paired run: {exc}") from exc
    if chosen is None:
        if tick is not None:
            raise ValueError(f"Trace contains no frame at tick {tick}")
        raise ValueError("No exportable pre-goal frame after both actors applied a command "
                         "while paired. Use --tick for a deliberate two-role snapshot.")
    return chosen, reader.trace_hash.hexdigest(), pair.first_applied


def evaluate_encounter(stream, *, tick=None, seed=0, ticks=400,
                       baseline=None, candidate=None, walker=None, role="car", car=None):
    """Compare two named policies for one role from a binary Room trace.

    Only the recorded state initializes either run; no recorded controls are reused.
    """
    if role == "car":
        if car is not None:
            raise ValueError("--car fixes the car only with --role walker")
        baseline = "yield" if baseline is None else baseline
        candidate = "assertive" if candidate is None else candidate
        walker = "gap" if walker is None else walker
        arm_labels = {"baseline_car": baseline, "candidate_car": candidate, "walker": walker}
        choices = (evaluate.CAR_POLICIES, evaluate.CAR_POLICIES, evaluate.WALKER_POLICIES)
        compare = evaluate.compare
        fixed = walker
    elif role == "walker":
        if walker is not None:
            raise ValueError("--walker fixes the walker only with --role car")
        baseline = "gap" if baseline is None else baseline
        candidate = "walk" if candidate is None else candidate
        car = "yield" if car is None else car
        arm_labels = {"baseline_walker": baseline, "candidate_walker": candidate, "car": car}
        choices = (evaluate.WALKER_POLICIES, evaluate.WALKER_POLICIES, evaluate.CAR_POLICIES)
        compare = evaluate.compare_walkers
        fixed = car
    else:
        raise ValueError("--role must be car or walker")
    for (label, name), allowed in zip(arm_labels.items(), choices):
        if not isinstance(name, str) or name not in allowed:
            raise ValueError(f"Invalid {label} policy {name!r}; choose from {', '.join(allowed)}")
    scenario, trace_hash, first_applied = _select(stream, tick, seed, ticks)
    manifest = scenario.manifest()
    scenario_hash = _digest(manifest)
    comparison = compare(scenario, baseline, candidate, fixed)
    source = {
        "trace_sha256": trace_hash,
        "tick": scenario.source_tick,
        "selection": "explicit_tick" if tick is not None else "first_paired_command_tick",
    }
    if tick is None:
        source["first_applied_command_ticks"] = first_applied
    return {
        "schema": SCHEMA,
        "source": source,
        "scenario_sha256": scenario_hash,
        "comparison_config_sha256": _digest({
            "runner": evaluate.RUNNER_VERSION, "scenario_sha256": scenario_hash, "policies": arm_labels,
        }),
        "comparison_result_sha256": _digest(comparison),
        "runner": evaluate.RUNNER_VERSION,
        "policies": arm_labels,
        "scenario": manifest,
        "comparison": comparison,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="recorded local kinematic Room JSONL")
    parser.add_argument("--tick", type=int, help="choose a specific pre-goal tick instead of waiting for commands from both roles")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400, help="new evaluation horizon, in ticks")
    parser.add_argument("--role", choices=ROLES, default="car", help="role whose policy changes")
    parser.add_argument("--baseline", help="baseline policy for the selected role")
    parser.add_argument("--candidate", help="candidate policy for the selected role")
    parser.add_argument("--walker", choices=evaluate.WALKER_POLICIES, help="fixed walker for car comparisons")
    parser.add_argument("--car", choices=evaluate.CAR_POLICIES, help="fixed car for walker comparisons")
    args = parser.parse_args(argv)
    try:
        with args.trace.open("rb") as stream:
            report = evaluate_encounter(stream, tick=args.tick, seed=args.seed, ticks=args.ticks,
                                        baseline=args.baseline, candidate=args.candidate, walker=args.walker,
                                        role=args.role, car=args.car)
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    json.dump(report, sys.stdout, indent=2, sort_keys=True, allow_nan=False)
    print()


if __name__ == "__main__":
    main()
