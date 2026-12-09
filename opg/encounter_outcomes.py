"""Joint encounter outcome reports that never reward stalling (T18).

Pure functions over recorded per-role position series. Descriptive research
signals only: not probabilistic collision risk, legal fault, safety
certification, or real-road performance. No composite safety number is
emitted. Kinematic approximate overlap is distinct from native contact;
unknown native sensor evidence stays unknown.
"""
from __future__ import annotations

import math

SCHEMA = "opg.encounter_outcomes.v1"
CONTACT_CLASSES = ("native_sensor", "kinematic_overlap", "unknown")
TRIAL_STATUSES = ("completed", "timeout", "interrupted", "abstained")
_DEFAULT_REACH_RADIUS = 0.5


def _point(value, name):
    if (not isinstance(value, (list, tuple)) or len(value) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v)
                   for v in value)):
        raise ValueError(f"{name} must be a finite [x, y] pair")
    return (float(value[0]), float(value[1]))


def _role_outcome(role, spec, horizon):
    start = _point(spec.get("start"), f"{role} start")
    target = _point(spec.get("target"), f"{role} target")
    axis = (target[0] - start[0], target[1] - start[1])
    length = math.hypot(*axis)
    if length == 0:
        raise ValueError(f"{role} start and target coincide")
    unit = (axis[0] / length, axis[1] / length)
    half_width = spec.get("corridor_half_width")
    if type(half_width) not in (int, float) or not half_width > 0:
        raise ValueError(f"{role} corridor_half_width must be positive")
    reach_radius = spec.get("reach_radius", _DEFAULT_REACH_RADIUS)
    if type(reach_radius) not in (int, float) or not reach_radius > 0:
        raise ValueError(f"{role} reach_radius must be positive")
    positions = spec.get("positions")
    if not isinstance(positions, list) or not positions:
        raise ValueError(f"{role} positions must be a nonempty list")
    if len(positions) > horizon + 1:
        raise ValueError(f"{role} positions exceed horizon")
    counts = spec.get("action_counts") or {}
    for key in ("commands", "holds", "fallbacks"):
        value = counts.get(key, 0)
        if type(value) is not int or value < 0:
            raise ValueError(f"{role} action_counts.{key} must be a count")

    first_reach = None
    off_corridor = False
    drift = False
    max_progress = 0.0
    for tick, raw in enumerate(positions):
        pos = _point(raw, f"{role} positions[{tick}]")
        rel = (pos[0] - start[0], pos[1] - start[1])
        along = rel[0] * unit[0] + rel[1] * unit[1]
        lateral = abs(rel[0] * unit[1] - rel[1] * unit[0])
        if lateral > half_width:
            off_corridor = True
        if along < 0:
            drift = True
        max_progress = max(max_progress, along / length)
        # Reach is proximity to the target, with an anti-stall floor only in
        # degenerate geometry. When the start is outside the reach radius,
        # proximity alone implies real forward progress (triangle
        # inequality), so ordinary reach applies. When the start is inside
        # the radius, stationarity or tiny jitter must not earn reach: the
        # role must first traverse at least half the start-to-target axis.
        floor = length / 2 if length <= reach_radius else 0.0
        if first_reach is None and along >= floor \
                and math.dist(pos, target) <= reach_radius:
            first_reach = tick
    truncated = len(positions) < horizon + 1
    return {
        "progress_fraction": min(max_progress, 1.0),
        "first_reach_tick": first_reach,
        "reached": first_reach is not None,
        "off_corridor": off_corridor,
        "opposite_direction_drift": drift,
        "truncated": truncated,
        "action_counts": {key: counts.get(key, 0)
                          for key in ("commands", "holds", "fallbacks")},
    }


def _contact(spec):
    spec = spec or {}
    evidence_class = spec.get("evidence_class", "unknown")
    if evidence_class not in CONTACT_CLASSES:
        raise ValueError("unknown contact evidence class")
    available = spec.get("available", evidence_class != "unknown")
    if type(available) is not bool:
        raise ValueError("contact availability must be boolean")
    if evidence_class == "unknown":
        available = False
    episodes = spec.get("episodes")
    if available:
        if type(episodes) is not int or episodes < 0:
            raise ValueError("available contact evidence needs episode count")
    else:
        episodes = None
    return {"evidence_class": evidence_class, "available": available,
            "episodes": episodes}


def encounter_outcome(trial):
    """Report one trial's joint outcome; stalling cannot earn success."""
    if not isinstance(trial, dict):
        raise ValueError("trial must be an object")
    horizon = trial.get("horizon")
    if type(horizon) is not int or horizon < 1:
        raise ValueError("horizon must be a positive tick count")
    status = trial.get("status", "completed")
    if status not in TRIAL_STATUSES:
        raise ValueError("unknown trial status")
    roles = trial.get("roles")
    if not isinstance(roles, dict) or len(roles) != 2:
        raise ValueError("trial needs exactly two roles")
    outcomes = {role: _role_outcome(role, spec, horizon)
                for role, spec in sorted(roles.items())}
    joint = status == "completed" and all(
        outcome["reached"] for outcome in outcomes.values())
    return {
        "schema": SCHEMA,
        "horizon": horizon,
        "status": status,
        "roles": outcomes,
        "joint_completion": joint,
        "timeout": status == "timeout" or (
            status == "completed" and not joint
            and not any(o["truncated"] for o in outcomes.values())),
        "truncated": any(o["truncated"] for o in outcomes.values()),
        "contact": _contact(trial.get("contact")),
        "scope": "descriptive_synthetic_encounter_outcome_not_safety_evidence",
    }


def _measurable(outcome):
    return outcome["status"] in ("completed", "timeout")


def compare_outcomes(baseline, candidate):
    """Candidate-minus-baseline only for measurable, matching values.

    Null-minus-null stays null; any null operand yields null. Interrupted or
    abstained trials are not measurable and yield null differences while
    remaining visible in the denominator summary.
    """
    if baseline["horizon"] != candidate["horizon"] or (
            set(baseline["roles"]) != set(candidate["roles"])):
        raise ValueError("outcomes do not match on horizon and roles")
    measurable = _measurable(baseline) and _measurable(candidate)
    differences = {}
    for role in sorted(baseline["roles"]):
        left, right = baseline["roles"][role], candidate["roles"][role]
        reach = None
        if measurable and left["first_reach_tick"] is not None \
                and right["first_reach_tick"] is not None:
            reach = right["first_reach_tick"] - left["first_reach_tick"]
        differences[role] = {
            "progress_fraction": (
                right["progress_fraction"] - left["progress_fraction"]
                if measurable else None),
            "first_reach_tick": reach,
        }
    contact_episodes = None
    if measurable and baseline["contact"]["available"] \
            and candidate["contact"]["available"] \
            and baseline["contact"]["evidence_class"] \
            == candidate["contact"]["evidence_class"]:
        contact_episodes = (candidate["contact"]["episodes"]
                            - baseline["contact"]["episodes"])
    return {
        "schema": SCHEMA,
        "measurable": measurable,
        "candidate_minus_baseline": differences,
        "contact_episodes_difference": contact_episodes,
        "joint_completion": {
            "baseline": baseline["joint_completion"],
            "candidate": candidate["joint_completion"],
        },
    }


def summarize_outcomes(outcomes):
    """Aggregate with denominators preserved for abstention/interruption.

    Conditional reductions must be read against these counts: unknown-contact
    and non-measurable cases are reported, never silently dropped.
    """
    total = len(outcomes)
    measurable = [o for o in outcomes if _measurable(o)]
    return {
        "schema": SCHEMA,
        "total_trials": total,
        "measurable_trials": len(measurable),
        "abstained_trials": sum(o["status"] == "abstained" for o in outcomes),
        "interrupted_trials": sum(
            o["status"] == "interrupted" for o in outcomes),
        "unknown_contact_trials": sum(
            not o["contact"]["available"] for o in outcomes),
        "joint_completions": sum(o["joint_completion"] for o in measurable),
        "joint_completion_rate": (
            sum(o["joint_completion"] for o in measurable) / len(measurable)
            if measurable else None),
        "denominator": "measurable_trials (completed or timeout); "
                       "abstained/interrupted/unknown-contact counts above",
    }
