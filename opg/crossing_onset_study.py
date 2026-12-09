"""Measure car-policy rankings across scheduled scripted walker onsets."""
import argparse
import json
import math
from pathlib import Path

from . import evaluate
from .encounter import _digest
from .scenario import BACKEND, ROLES, STEP_SECONDS, Scenario

SCHEMA = "opg.crossing-onset-study.v1"
_EXPECTED_POLICIES = ("assertive", "yield", "stopped")
_TIE_TOLERANCE = 1e-9
_NEUTRAL = {"dx": 0.0, "dy": 0.0, "speed": 0.0}


def _scripted_walker(onset_tick, speed):
    """A fresh trusted nonreactive script, with only a fixed onset and goal."""
    def factory(_context):
        def decide(observation):
            if observation.tick < onset_tick or observation.walker.y >= observation.walker_goal_y:
                return dict(_NEUTRAL)
            return {"dx": 0.0, "dy": 1.0, "speed": speed}
        return decide
    return evaluate.LocalPolicy("scripted-crossing-onset-v1", factory)


def _sample(engine):
    return {row["role"]: row for row in engine.snapshot()}


def _distance(poses):
    car, walker = poses["car"], poses["walker"]
    return math.hypot(car["x"] - walker["x"], car["y"] - walker["y"])


def _check_frames(scenario, frames, onset, speed):
    """Verify applied walker schedule and measure initial plus all post-step states."""
    if len(frames) != scenario.horizon_ticks:
        raise ValueError("Evaluator did not record the exact fixed horizon")
    engine = scenario.reset()
    first_positive = None
    try:
        state = _sample(engine)
        min_distance = _distance(state)
        for step, frame in enumerate(frames, start=1):
            observation = frame["observed"]
            actions = frame["actions"]
            if (frame["tick"] != step or observation.tick != step - 1
                    or set(actions) != set(ROLES)):
                raise ValueError("Onset study expected contiguous pre-step observations")
            if any(getattr(getattr(observation, role), key) != state[role][key]
                   for role in ROLES for key in ("x", "y", "yaw", "speed")):
                raise ValueError("Recorded pre-step state does not match applied actions")
            expected = (
                {"dx": 0.0, "dy": 1.0, "speed": speed}
                if observation.tick >= onset and state["walker"]["y"] < scenario.walker_goal_y
                else _NEUTRAL
            )
            if actions["walker"] != expected:
                raise ValueError("Recorded walker actions do not match the frozen onset and goal")
            if first_positive is None and actions["walker"]["speed"] > 0:
                first_positive = step
            engine.step(actions, STEP_SECONDS)
            state = _sample(engine)
            min_distance = min(min_distance, _distance(state))
    finally:
        engine.close()
    if first_positive != onset + 1:
        raise ValueError("No verified positive walker action at the intended onset")
    return first_positive, min_distance


def _censored_progress(progress, horizon):
    reached = progress["goal_reached"]
    time = progress["completion_time_s"]
    fraction = progress["axis_progress_fraction"]
    if (type(reached) is not bool or progress["timed_out"] is not (not reached)
            or type(fraction) not in (float, int) or not 0 <= fraction <= 1
            or (reached and (type(time) not in (float, int)
                            or not STEP_SECONDS <= time <= round(horizon * STEP_SECONDS, 9)))
            or (not reached and time is not None)):
        raise ValueError("Evaluator returned invalid fixed-horizon outcomes")
    return {
        "axis_progress_fraction": fraction,
        "goal_reached": reached,
        "completion_time_s": time,
        "completion_right_censored": not reached,
    }


def _run_arm(scenario, policy, onset, speed):
    result, frames = evaluate.run(scenario, policy, _scripted_walker(onset, speed), capture=True)
    first_positive, min_distance = _check_frames(scenario, frames, onset, speed)
    metrics = result["metrics"]
    progress = {role: _censored_progress(metrics["progress"][role], scenario.horizon_ticks)
                for role in ROLES}
    if (result["scenario"] != scenario.manifest() or result["runner"] != evaluate.RUNNER_VERSION
            or result["policies"]["car"] != policy
            or metrics["dual_completion"] is not all(row["goal_reached"] for row in progress.values())
            or not math.isfinite(min_distance)):
        raise ValueError("Evaluator output does not match the declared run")
    return {
        "recorded_steps": len(frames),
        "first_positive_walker_action_step": first_positive,
        "first_positive_walker_observation_tick": first_positive - 1,
        "progress": progress,
        "minimum_sampled_center_distance_m": min_distance,
        "dual_completion": metrics["dual_completion"],
        "result_sha256": _digest(result),
    }


def _rank(delta):
    if abs(delta) <= _TIE_TOLERANCE:
        return "tie"
    return "assertive_ahead" if delta > 0 else "yield_ahead"


def crossing_onset_study(design_path):
    from .crossing_onset_design import load_crossing_onset_design

    design = load_crossing_onset_design(design_path)
    cells, horizon = design["cells"], design["horizon_ticks"]
    policies = design["car_policies"]
    offsets = design["offsets_ticks"]
    if len(cells) != 9 or tuple(policies) != _EXPECTED_POLICIES or 0 not in offsets:
        raise ValueError("Onset study requires the exact nine-cell, three-arm design")
    parsed = []
    for cell in cells:
        scenario = Scenario.from_manifest(cell["scenario"])
        if (scenario.manifest() != cell["scenario"] or scenario.horizon_ticks != horizon
                or not 0 <= cell["onset_tick"] < horizon):
            raise ValueError("Cell scenario or onset does not match the frozen design")
        parsed.append((cell, scenario))

    measured = []
    expected_runs = 27
    for cell, scenario in parsed:
        arms = {
            policy: _run_arm(scenario, policy, cell["onset_tick"], design["walker_speed_mps"])
            for policy in policies
        }
        delta = (arms["assertive"]["progress"]["car"]["axis_progress_fraction"]
                 - arms["yield"]["progress"]["car"]["axis_progress_fraction"])
        measured.append({
            "geometry": cell["geometry"],
            "offset_ticks": cell["offset_ticks"],
            "onset_observation_tick": cell["onset_tick"],
            "scenario_sha256": _digest(cell["scenario"]),
            "arms": arms,
            "assertive_minus_yield_car_axis_progress_fraction": delta,
            "rank": _rank(delta),
        })
    completed = sum(len(row["arms"]) for row in measured)
    if completed != expected_runs:
        raise ValueError("The frozen study did not complete every declared arm")
    zero = {row["geometry"]: row["rank"] for row in measured if row["offset_ticks"] == 0}
    levels = []
    for offset in offsets:
        rows = [row for row in measured if row["offset_ticks"] == offset]
        if len(rows) != 3 or len(zero) != 3:
            raise ValueError("Every onset level requires the complete matched geometry set")
        counts = dict.fromkeys(("assertive_ahead", "yield_ahead", "tie"), 0)
        strict_reversals = 0
        for row in rows:
            rank = row["rank"]
            counts[rank] += 1
            reference = zero[row["geometry"]]
            flip = rank != "tie" and reference != "tie" and rank != reference
            row["strict_reversal_from_geometry_offset_zero"] = flip
            strict_reversals += flip
        levels.append({
            "offset_ticks": offset,
            "complete_geometry_pairs": len(rows),
            "rank_counts": counts,
            "strict_reversals_from_geometry_offset_zero": strict_reversals,
        })
    return {
        "schema": SCHEMA, "status": "complete",
        "design_sha256": design["design_sha256"],
        "runner": evaluate.RUNNER_VERSION, "backend": BACKEND,
        "step_seconds": STEP_SECONDS, "horizon_ticks": horizon,
        "required_runs": expected_runs, "completed_runs": completed,
        "ranking": {
            "metric": "car_axis_progress_fraction",
            "contrast": "assertive_minus_yield",
            "absolute_tie_tolerance": _TIE_TOLERANCE,
            "stopped": "diagnostic_only_not_ranked",
        },
        "onset_indexing": "observation_tick_is_completed_steps; movement_can_begin_at_next_action_step",
        "cells": measured, "summary_by_offset": levels,
        "limits": {
            "walkers": "scheduled scripted inputs, not people or human responses",
            "arrival": "geometry labels use nominal arrival assumptions, not measured policy arrivals",
            "center_distance": "discrete center-point distance, not physical clearance or safety",
            "completion": "unreached goals remain right-censored at the fixed horizon",
            "scope": "descriptive kinematic simulator rankings, not policy safety or quality",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("design", type=Path)
    args = parser.parse_args(argv)
    try:
        result = crossing_onset_study(args.design)
        encoded = json.dumps(result, indent=2, sort_keys=True, allow_nan=False)
    except (ValueError, OSError, RuntimeError, KeyError, TypeError, OverflowError, RecursionError):
        encoded = json.dumps({"schema": SCHEMA, "status": "invalid", "reason": "onset_study_inputs_refused"})
        code = 2
    else:
        code = 0
    print(encoded)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
