"""Freeze explicit small coordinate interventions around an exact captured start."""
from __future__ import annotations

import argparse
from dataclasses import replace
import json
from pathlib import Path
import re

from .capture_resolve import _resolve_capture, load_ticket
from .encounter import _digest

SCHEMA = "opg.perturb-plan.v1"
KIND = "simulated_coordinate_offset"
MAX_VARIANTS = 8
MAX_TICKS = 2000
MAX_PLAN_BYTES = 16 * 1024
_MAX_TRACE_BYTES = 64 * 1024 * 1024
_MAX_LINE_BYTES = 64 * 1024
_FIELDS = {"car.x", "car.y", "walker.x", "walker.y"}
_PLAN_KEYS = {"schema", "trace_sha256", "frame_sha256", "source_tick", "seed",
              "horizon_ticks", "baseline_scenario_sha256", "variants"}
_VARIANT_KEYS = {"field", "delta_cm", "kind", "scenario_sha256"}


class _BoundedTrace:
    def __init__(self, stream):
        self.stream = stream
        self.total = 0

    def readline(self):
        line = self.stream.readline(_MAX_LINE_BYTES + 1)
        self.total += len(line)
        if len(line) > _MAX_LINE_BYTES or self.total > _MAX_TRACE_BYTES:
            raise ValueError("Capture trace exceeds the perturbation plan size limit")
        return line

    def __iter__(self):
        return iter(self.readline, b"")


def _offsets(offsets):
    if type(offsets) not in (tuple, list) or not 1 <= len(offsets) <= MAX_VARIANTS:
        raise ValueError(f"Declare 1–{MAX_VARIANTS} coordinate offsets")
    distinct = []
    for item in offsets:
        if type(item) not in (tuple, list) or len(item) != 2:
            raise ValueError("An offset requires a coordinate and an integer number of centimetres")
        field, delta = item
        if (type(field) is not str or field not in _FIELDS or type(delta) is not int
                or not 1 <= abs(delta) <= 50):
            raise ValueError("Offsets must name car.x, car.y, walker.x or walker.y and be nonzero integer centimetres within ±50")
        if (field, delta) in distinct:
            raise ValueError("Duplicate coordinate offset")
        distinct.append((field, delta))
    return tuple(distinct)


def _hash_shape(value):
    return type(value) is str and re.fullmatch("[0-9a-f]{64}", value) is not None


def validate_plan(plan):
    """Check the envelope without assuming it matches the source recording."""
    if (type(plan) is not dict or set(plan) != _PLAN_KEYS or plan["schema"] != SCHEMA
            or any(not _hash_shape(plan[k]) for k in
                   ("trace_sha256", "frame_sha256", "baseline_scenario_sha256"))
            or type(plan["source_tick"]) is not int or plan["source_tick"] < 1
            or type(plan["seed"]) is not int or not 0 <= plan["seed"] < 2**32
            or type(plan["horizon_ticks"]) is not int
            or not 1 <= plan["horizon_ticks"] <= MAX_TICKS
            or type(plan["variants"]) is not list):
        raise ValueError("Malformed perturbation plan")
    for variant in plan["variants"]:
        if (type(variant) is not dict or set(variant) != _VARIANT_KEYS or variant["kind"] != KIND
                or not _hash_shape(variant["scenario_sha256"])):
            raise ValueError("Malformed perturbation variant")
    _offsets([(v["field"], v["delta_cm"]) for v in plan["variants"]])
    return plan


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate perturbation plan field")
        result[key] = value
    return result


def load_plan(stream):
    data = stream.read(MAX_PLAN_BYTES + 1)
    if len(data) > MAX_PLAN_BYTES:
        raise ValueError("Perturbation plan exceeds 16 KiB")
    try:
        plan = json.loads(data.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Perturbation plan must be UTF-8 JSON") from exc
    return validate_plan(plan)


def plan_digest(plan):
    return _digest(validate_plan(plan))


def _compile(stream, ticket, offsets, seed, ticks):
    offsets = _offsets(offsets)
    if type(ticks) is not int or not 1 <= ticks <= MAX_TICKS:
        raise ValueError("Perturbation horizon must be 1–2,000 ticks")
    resolution, baseline = _resolve_capture(_BoundedTrace(stream), ticket, seed=seed, ticks=ticks)
    variants = []
    for field, delta_cm in offsets:
        role, axis = field.split(".")
        pose = getattr(baseline, role)
        original = getattr(pose, axis)
        shifted = original + delta_cm / 100
        if shifted == original:
            raise ValueError("Coordinate offset rounded away")
        # Drop captured-state provenance for the simulated variant. Its manifest
        # is used for an internal digest, never exported as a captured scenario.
        scenario = replace(baseline, source_tick=None,
                           **{role: replace(pose, **{axis: shifted})})
        entry = {"field": field, "delta_cm": delta_cm, "kind": KIND,
                 "scenario_sha256": _digest(scenario.manifest())}
        variants.append((entry, scenario))
    plan = {
        "schema": SCHEMA, "trace_sha256": resolution["trace_sha256"],
        "frame_sha256": resolution["frame_sha256"], "source_tick": resolution["tick"],
        "seed": seed, "horizon_ticks": ticks,
        "baseline_scenario_sha256": resolution["scenario_sha256"],
        "variants": [entry for entry, _ in variants],
    }
    return plan, baseline, tuple(variants)


def build_perturb_plan(stream, ticket, *, offsets, seed=0, ticks=400):
    plan, _, _ = _compile(stream, ticket, offsets, seed, ticks)
    return plan


def resolve_perturbations(trace_stream, ticket, plan):
    """Rebuild all cases from the exact recording and refuse a changed plan binding."""
    validate_plan(plan)
    offsets = [(v["field"], v["delta_cm"]) for v in plan["variants"]]
    expected, baseline, variants = _compile(
        trace_stream, ticket, offsets, plan["seed"], plan["horizon_ticks"]
    )
    if expected != plan:
        raise ValueError("Perturbation plan does not match the verified capture and variants")
    return baseline, variants


def _offset_arg(text):
    match = re.fullmatch(r"(car\.[xy]|walker\.[xy])=([+-]?[0-9]{1,2})", text)
    if not match:
        raise argparse.ArgumentTypeError("Provide an offset such as walker.y=25")
    return match[1], int(match[2])


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    parser.add_argument("ticket", type=Path)
    parser.add_argument("--offset", action="append", type=_offset_arg, required=True,
                        help="one coordinate and integer centimetres, e.g. walker.y=25")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400)
    args = parser.parse_args(argv)
    try:
        with args.ticket.open("rb") as file:
            ticket = load_ticket(file)
        with args.trace.open("rb") as file:
            plan = build_perturb_plan(file, ticket, offsets=args.offset, seed=args.seed, ticks=args.ticks)
    except OSError:
        parser.error("Could not open or read one of the local inputs")
    except (ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(plan, sort_keys=True, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()
