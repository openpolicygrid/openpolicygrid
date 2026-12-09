"""Execute one bounded two-role plan using an explicitly supplied CARLA adapter."""

from copy import deepcopy
import math
from time import monotonic

from .carla_plan import plan_digest, validate_plan
from .server import FALLBACK, validate

_ROLES = ("car", "walker")
_FIELDS = ("x", "y", "yaw", "speed")
_RADIUS_METRES = 22.0
SCHEMA = "opg.carla-episode-result.v1"
_UNREPORTED = object()


class EpisodeCleanupError(RuntimeError):
    """Cleanup was not confirmed; underlying failures are available privately."""

    def __init__(self, episode_error, cleanup_error):
        super().__init__("CARLA episode cleanup failed or could not be confirmed")
        self.episode_error = episode_error
        self.cleanup_error = cleanup_error


def _close_engine(engine):
    engine.close()
    status = getattr(engine, "cleanup_status", _UNREPORTED)
    if status is _UNREPORTED:
        return "not_reported"
    if type(status) is not str or status != "complete":
        raise RuntimeError("Adapter did not confirm CARLA cleanup")
    return "complete"


def _pose(value):
    result = {}
    for field in _FIELDS:
        number = value.get(field)
        if type(number) not in (float, int) or not math.isfinite(number):
            raise RuntimeError("Missing or nonfinite CARLA pose")
        if field == "speed" and number < 0:
            raise RuntimeError("Invalid CARLA speed")
        result[field] = number
    return result


def _snapshot(engine, previous, owned):
    frame = engine.frame
    if type(frame) is not int or frame < 0 or (previous is not None and frame != previous + 1):
        raise RuntimeError("Noncontiguous CARLA native frames")
    states = engine.snapshot()
    if engine.frame != frame:
        raise RuntimeError("CARLA native frame changed during observation")
    if not isinstance(states, list) or len(states) != 2:
        raise RuntimeError("Expected exactly the two owned CARLA actors")
    poses, identifiers = {}, {}
    for state in states:
        if not isinstance(state, dict):
            raise RuntimeError("Invalid CARLA actor state")
        role = state.get("role")
        if role not in _ROLES or state.get("id") != role or role in poses:
            raise RuntimeError("Missing, duplicate, or foreign CARLA actor state")
        actor_id = state.get("carla_actor_id")
        if type(actor_id) is not int or actor_id < 0:
            raise RuntimeError("Invalid native CARLA actor identity")
        identifiers[role] = actor_id
        poses[role] = _pose(state)
    if len(set(identifiers.values())) != 2 or (owned is not None and owned != identifiers):
        raise RuntimeError("CARLA actor identity changed or is not unique")
    return frame, poses, identifiers


def _observation(role, frame, tick, poses, road):
    peer = "walker" if role == "car" else "car"
    ego, other = poses[role], poses[peer]
    near = math.hypot(ego["x"] - other["x"], ego["y"] - other["y"]) <= _RADIUS_METRES
    return {
        "role": role, "tick": tick, "native_frame": frame,
        "ego": {"role": role, **ego},
        "nearby": [{"role": peer, **other}] if near else [],
        "road": dict(road),
    }


def _at_goal(role, pose, goals, road):
    if role == "car":
        return (pose["x"] >= goals["car_x"]
                and abs(pose["y"] - road["center_y"]) < road["half_width"])
    return (pose["y"] >= goals["walker_y"]
            and abs(pose["x"] - road["crossing_x"]) < road["crossing_half_width"])


def run_carla_episode(plan, *, engine_factory, car_policy, walker_policy,
                      exclusive_world=False, clock=monotonic):
    """Run one episode; callbacks are trusted, in-process, and cooperative."""
    if exclusive_world is not True:
        raise ValueError("Acknowledge exclusive control of a dedicated CARLA world")
    if not all(callable(item) for item in (engine_factory, car_policy, walker_policy, clock)):
        raise TypeError("Engine factory, both policies, and clock must be callable")
    plan = validate_plan(plan)
    digest = plan_digest(plan)
    adapter_config = plan["adapter_config"]
    step_seconds = plan["step_seconds"]
    deadline = clock() + plan["timeout_seconds"]

    def budget():
        if clock() >= deadline:
            raise TimeoutError("CARLA episode deadline elapsed")

    budget()
    engine = engine_factory(deepcopy(adapter_config))
    try:
        budget()
        if (engine.name != "carla" or engine.dt != step_seconds
                or engine.road != adapter_config["road"]):
            raise RuntimeError("Injected engine does not match the CARLA plan")
        for role in _ROLES:
            engine.spawn(role, role)
            budget()
        # The real adapter has no owned actor snapshot until it advances.
        engine.step(deepcopy(FALLBACK), step_seconds)
        budget()
        frame, poses, owned = _snapshot(engine, None, None)
        prime_frame = frame
        road, goals = adapter_config["road"], plan["goals"]
        first_goals = dict.fromkeys(_ROLES)
        ticks = []
        policies = dict(car=car_policy, walker=walker_policy)
        for tick in range(1, plan["horizon_ticks"] + 1):
            observations = {role: _observation(role, frame, tick - 1, poses, road)
                            for role in _ROLES}
            actions = {}
            for role in _ROLES:
                budget()
                action = policies[role](deepcopy(observations[role]))
                budget()
                actions[role] = dict(validate(role, action))
            if engine.frame != frame:
                raise RuntimeError("CARLA native frame changed before applying actions")
            engine.step(deepcopy(actions), step_seconds)
            budget()
            new_frame, poses, _ = _snapshot(engine, frame, owned)
            budget()
            ticks.append({"tick": tick, "observation_native_frame": frame,
                          "applied_native_frame": new_frame,
                          "observations": observations, "actions": actions})
            frame = new_frame
            for role in _ROLES:
                if first_goals[role] is None and _at_goal(role, poses[role], goals, road):
                    first_goals[role] = tick
        report = {
            "schema": SCHEMA, "status": "complete", "plan_sha256": digest,
            "backend": "injected_carla_adapter", "priming_native_frame": prime_frame,
            "horizon_ticks": plan["horizon_ticks"], "ticks": ticks,
            "first_goal_ticks": first_goals, "contact_evidence": "not_assessed",
            "final_poses": poses,
            "live_carla_validation": "not_established",
        }
    except BaseException as episode_error:
        try:
            _close_engine(engine)
        except BaseException as cleanup_error:
            raise EpisodeCleanupError(episode_error, cleanup_error) from None
        raise
    try:
        report["cleanup_status"] = _close_engine(engine)
    except BaseException as cleanup_error:
        raise EpisodeCleanupError(None, cleanup_error) from None
    budget()
    return report
