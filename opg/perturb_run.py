"""Measure how a frozen policy responds to declared offsets from a verified capture."""

import argparse
import json
import os
from pathlib import Path
import stat

from .capture_resolve import load_ticket
from .decision_fit import _digest, load_fit, validate_fit
from .decision_score import _InProcessDecision
from .evaluate import CAR_POLICIES, WALKER_POLICIES, LocalPolicy, run
from .perturb_plan import load_plan, plan_digest, resolve_perturbations
from .policy_offline import _project
from .scenario import STEP_SECONDS

SCHEMA = "opg.perturb-run.v1"
MAX_TICKS = 2000
MAX_VARIANTS = 8
MAX_TRACE_BYTES = 64 * 1024 * 1024


def _rollout(scenario, fit, arm, fixed):
    role = fit["role"]

    def factory(_context):
        decision = _InProcessDecision(fit, arm)
        return lambda observation: decision.decide(_project(role, observation))

    local = LocalPolicy("frozen-perturbation-fit", factory)
    policies = (local, fixed) if role == "car" else (fixed, local)
    result, frames = run(scenario, *policies, capture=True)
    if len(frames) != scenario.horizon_ticks:
        raise RuntimeError("The kinematic runner did not complete its declared horizon")
    actions = [dict(frame["actions"][role]) for frame in frames]
    metrics = result["metrics"]
    goals = {}
    for actor_role, progress in metrics["progress"].items():
        completion = progress["completion_time_s"]
        goals[actor_role] = {
            "first_goal_tick": None if completion is None else round(completion / STEP_SECONDS),
            "censored_at_tick": len(frames) if completion is None else None,
            **progress,
        }
    return actions, {
        "first_applied_action": actions[0],
        "steps": len(frames),
        "terminal_reason": "planned_horizon_reached",
        "joint_goal_reached": metrics["dual_completion"],
        "goals": goals,
        "approximate_overlap_episodes": metrics["approximate_overlap_episodes"],
        "physics_contact": "unavailable",
    }


def run_perturbations(trace_stream, ticket, plan, fit, *, fixed, arm="stump"):
    """Verify the full declared design, then run a baseline and each offset fresh."""
    validate_fit(fit)
    role = fit["role"]
    choices = WALKER_POLICIES if role == "car" else CAR_POLICIES
    if fixed not in choices or arm not in ("stump", "constant"):
        raise ValueError("Choose a fitted arm and bundled policy for the other role")
    baseline, variants = resolve_perturbations(trace_stream, ticket, plan)
    horizon = baseline.horizon_ticks
    if (not 1 <= horizon <= MAX_TICKS or not 1 <= len(variants) <= MAX_VARIANTS
            or any(scenario.horizon_ticks != horizon for _, scenario in variants)):
        raise ValueError("The perturbation budget or horizons do not match")
    base_actions, base_summary = _rollout(baseline, fit, arm, fixed)
    output = []
    for declared, scenario in variants:
        actions, summary = _rollout(scenario, fit, arm, fixed)
        earliest = next((tick for tick, (original, shifted) in enumerate(
            zip(base_actions, actions, strict=True), 1) if original != shifted), None)
        output.append({
            **declared,
            **summary,
            "first_different_applied_action_tick": earliest,
            "compared_through_tick": horizon,
            "response": ("none_within_horizon" if earliest is None
                         else "first_action_changed" if earliest == 1
                         else "later_closed_loop_divergence"),
        })
    return {
        "schema": SCHEMA,
        "scope": "fresh_kinematic_offset_diagnostic_not_physical_validation",
        "plan_sha256": plan_digest(plan),
        "fit_sha256": _digest(fit),
        "capture_tick": plan["source_tick"],
        "role": role,
        "arm": arm,
        "fixed_opposite_policy": fixed,
        "step_seconds": STEP_SECONDS,
        "baseline": {
            "kind": "unmodified_verified_capture_start",
            "scenario_sha256": plan["baseline_scenario_sha256"],
            **base_summary,
        },
        "variants": output,
    }


def _open_regular(path, limit):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    stream = os.fdopen(os.open(path, flags), "rb")
    try:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
            raise ValueError("Input is not a bounded regular file")
        return stream
    except BaseException:
        stream.close()
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="closed local room trace JSONL")
    parser.add_argument("ticket", type=Path, help="the original local capture ticket")
    parser.add_argument("plan", type=Path, help="previously declared perturbation plan")
    parser.add_argument("fit", type=Path, help="frozen decision-fit artifact")
    parser.add_argument("--fixed", required=True, help="bundled peer policy on every run")
    parser.add_argument("--arm", choices=("stump", "constant"), default="stump")
    args = parser.parse_args(argv)
    try:
        with _open_regular(args.ticket, 1024) as source:
            ticket = load_ticket(source)
        with _open_regular(args.plan, 64 * 1024) as source:
            plan = load_plan(source)
        fit = load_fit(args.fit)
        with _open_regular(args.trace, MAX_TRACE_BYTES) as source:
            output = run_perturbations(source, ticket, plan, fit, fixed=args.fixed, arm=args.arm)
        rendered = json.dumps(output, sort_keys=True, indent=2, allow_nan=False)
    except (OSError, ValueError, KeyError, TypeError, RecursionError, OverflowError, RuntimeError):
        parser.error("Invalid or mismatched local capture, plan, fit, or evaluation settings")
    print(rendered)


if __name__ == "__main__":
    main()
