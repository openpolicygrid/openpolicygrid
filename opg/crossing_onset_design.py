"""Freeze a 3×3 kinematic crossing-onset benchmark without simulating any outcomes."""
import argparse
import json
import math
import os
from pathlib import Path

from .encounter import _digest
from .evidence_verify import _Problem, _open_directory, _read_file
from .receipt import ReceiptError, _create_exclusive, _record
from .scenario import BACKEND, GEOMETRY, STEP_SECONDS, Pose, Scenario


SCHEMA = "opg.crossing-onset-design.v1"
MAX_DESIGN_BYTES = 32768
HORIZON_TICKS = 200
BASE_ONSET_TICK = 30
OFFSETS_TICKS = (-12, 0, 12)
WALKER_SPEED_MPS = 1.5
CAR_NOMINAL_SPEED_MPS = 6.0
NEAR_LANE_Y_M = -1.8
NEAR_OVERLAP_THRESHOLD_S = 0.35
CAR_POLICIES = ("assertive", "yield", "stopped")
# Fixed before any engine step. Ordered by nominal base-onset arrival gap.
_GEOMETRY_CASES = (("walker_first", 7001, -30.0),
                   ("near_overlap", 7002, -21.0),
                   ("car_first", 7003, -12.0))


def _predict(scenario):
    # The car reaches the crossing center x at a nominal constant speed.
    # The walker reaches the near lane center y after the baseline warmup
    # and nominal straight motion. This is not a predicted collision, TTC,
    # or a claim about arrival times under the actual reactive policies.
    car_s = (GEOMETRY["crossing_x"] - scenario.car.x) / CAR_NOMINAL_SPEED_MPS
    walker_s = BASE_ONSET_TICK * STEP_SECONDS + (NEAR_LANE_Y_M - scenario.walker.y) / WALKER_SPEED_MPS
    difference = car_s - walker_s
    geometry = ("near_overlap" if abs(difference) <= NEAR_OVERLAP_THRESHOLD_S else
                "walker_first" if difference > 0 else "car_first")
    return {
        "geometry": geometry, "nominal_car_arrival_s": round(car_s, 12),
        "nominal_walker_arrival_s": round(walker_s, 12),
        "nominal_car_minus_walker_s": round(difference, 12),
    }


def make_crossing_onset_design():
    """Construct the fixed design with identical starting state within each geometry.

    onset_tick counts completed stationary steps: a walker first moves on
    step onset_tick + 1. The stopped-car arm is a diagnostic control.
    """
    cells, geometries = [], []
    for geometry, seed, x in _GEOMETRY_CASES:
        scenario = Scenario(seed, Pose(x, NEAR_LANE_Y_M, 0.0, CAR_NOMINAL_SPEED_MPS),
                            Pose(float(GEOMETRY["crossing_x"]), -4.8, math.pi / 2, 0.0),
                            horizon_ticks=HORIZON_TICKS)
        timing = _predict(scenario)
        if timing["geometry"] != geometry:
            raise RuntimeError("Frozen geometry does not match its nominal arrival class.")
        geometries.append(timing)
        walking_seconds = (scenario.walker_goal_y - scenario.walker.y) / WALKER_SPEED_MPS
        for offset in OFFSETS_TICKS:
            onset = BASE_ONSET_TICK + offset
            if not 0 <= onset < HORIZON_TICKS or walking_seconds > (HORIZON_TICKS - onset) * STEP_SECONDS:
                raise RuntimeError("Frozen onset does not provide a complete nonnegative measurement window.")
            cells.append({"geometry": geometry, "offset_ticks": offset, "onset_tick": onset,
                          "scenario": scenario.manifest()})
    design = {
        "schema": SCHEMA, "backend": BACKEND, "step_seconds": STEP_SECONDS, "horizon_ticks": HORIZON_TICKS,
        "base_onset_tick": BASE_ONSET_TICK, "offsets_ticks": list(OFFSETS_TICKS),
        "walker_speed_mps": WALKER_SPEED_MPS, "car_policies": list(CAR_POLICIES),
        "geometries": geometries, "cells": cells,
        "nominal_arrival": {
            "car_speed_mps": CAR_NOMINAL_SPEED_MPS,
            "car_crossing_x_m": GEOMETRY["crossing_x"],
            "walker_near_lane_y_m": NEAR_LANE_Y_M,
            "near_overlap_threshold_s": NEAR_OVERLAP_THRESHOLD_S,
        },
    }
    return {**design, "design_sha256": _digest(design)}


def validate_crossing_onset_design(design):
    """Require exact agreement with the predeclared benchmark."""
    expected = make_crossing_onset_design()
    if (type(design) is not dict or design.keys() != expected.keys()
            or design["design_sha256"] != expected["design_sha256"]):
        raise ValueError("Crossing onset design does not match the frozen benchmark.")
    try:
        digest = _digest({key: value for key, value in design.items() if key != "design_sha256"})
    except (ValueError, TypeError, RecursionError):
        raise ValueError("Crossing onset design contains invalid JSON values.") from None
    if digest != expected["design_sha256"]:
        raise ValueError("Crossing onset design does not match the frozen benchmark.")
    return expected


def load_crossing_onset_design(path):
    """Read one bounded regular JSON file; do not discover extra scenarios."""
    path = Path(path)
    try:
        parent = _open_directory(path.parent)
        try:
            raw, _ = _read_file(parent, path.name, MAX_DESIGN_BYTES, keep=True)
        finally:
            os.close(parent)
    except _Problem as exc:
        if exc.unavailable:
            raise OSError("Could not access the local crossing onset design.") from None
        raise ValueError("Crossing onset design is missing, unsafe, or oversized.") from None
    try:
        design = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed crossing onset design JSON.") from None
    return validate_crossing_onset_design(design)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Uses nominal constant-speed arrival geometry, not simulated outcomes. "
        "The stopped car is a diagnostic control."))
    parser.add_argument("output", type=Path, help="new local design JSON filename")
    args = parser.parse_args(argv)
    try:
        design = make_crossing_onset_design()
        content = (json.dumps(design, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        _create_exclusive(args.output, content)
    except ReceiptError:
        parser.exit(2, "Crossing onset design: could not publish at a new output path.\n")
    print("Saved the frozen local crossing onset design.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
