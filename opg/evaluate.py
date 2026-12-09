"""Deterministic closed-loop evaluation, not live scheduling or recorded playback."""
from __future__ import annotations

import argparse
from collections import deque
from collections.abc import Callable
import hashlib
import json
import math
import re
from dataclasses import asdict, dataclass, replace

from .scenario import GEOMETRY, Pose, ROLES, STEP_SECONDS, Scenario, from_trace
from .server import FALLBACK, validate

RUNNER_VERSION = "opg.reactive.v1"
CAR_POLICIES = ("yield", "assertive", "stopped")
WALKER_POLICIES = ("gap", "walk", "stopped")
CAR_HALF_LENGTH = 2.35
CAR_HALF_WIDTH = 1.12
MAX_TIMING_DELAY_TICKS = 20
TIMING_DELAY_SCHEMA = "opg.simulated-timing-delay.v1"


@dataclass(frozen=True)
class TimingDelay:
    """Delay observation and/or actuation for one role in simulated ticks."""

    role: str
    observation_ticks: int = 0
    actuation_ticks: int = 0

    def __post_init__(self):
        if type(self.role) is not str or self.role not in ROLES:
            raise ValueError("Timing delay role must be car or walker")
        for name in ("observation_ticks", "actuation_ticks"):
            lag = getattr(self, name)
            if type(lag) is not int or not 0 <= lag <= MAX_TIMING_DELAY_TICKS:
                raise ValueError(f"{name} must be an integer from 0 to {MAX_TIMING_DELAY_TICKS}")


@dataclass(frozen=True)
class Observation:
    tick: int
    car: Pose
    walker: Pose
    car_goal_x: float
    walker_goal_y: float


@dataclass(frozen=True)
class PolicyContext:
    """Independent seed and fixed role for one fresh local policy instance."""
    role: str
    seed: int


Action = dict[str, float]
Policy = Callable[[Observation], Action]


@dataclass(frozen=True)
class LocalPolicy:
    """Trusted Python policy factory; not a sandbox or a CLI import target."""
    name: str
    factory: Callable[[PolicyContext], Policy]

    def __post_init__(self):
        if not isinstance(self.name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/@+\-]{0,127}", self.name):
            raise ValueError("Policy name must be a 1–128 character identifier (e.g. car.v1)")
        if not callable(self.factory):
            raise TypeError("Policy factory must be callable")


class PolicyError(ValueError):
    """A local policy failed to initialize, act, or provide a valid action."""


def _prepare_policy(role, scenario_seed, spec):
    if not isinstance(spec, LocalPolicy):
        names, builtin = (CAR_POLICIES, _car) if role == "car" else (WALKER_POLICIES, _walker)
        if not isinstance(spec, str) or spec not in names:
            raise ValueError(f"Unknown policy for {role}")
        return spec, lambda obs: validate(role, dict(builtin(obs, spec)))

    # Use common random numbers across paired arms for a given role, separating
    # roles without depending on process-randomized hash() or draw order.
    seed_key = f"opg.reactive.local.v1:{scenario_seed}:{role}".encode("ascii")
    seed = int.from_bytes(hashlib.sha256(seed_key).digest()[:8], "big")
    try:
        controller = spec.factory(PolicyContext(role, seed))
        if not callable(controller):
            raise TypeError("factory did not return a callable")
    except Exception as exc:
        raise PolicyError(f"{role} policy {spec.name!r} failed during initialization") from exc

    def act(obs):
        prefix = f"{role} policy {spec.name!r} at observation tick {obs.tick}"
        # In addition to frozen dataclasses, keep each local callback away from
        # the evaluator's archival observation and the other role's own copy.
        isolated = replace(obs, car=replace(obs.car), walker=replace(obs.walker))
        try:
            action = controller(isolated)
        except Exception as exc:
            raise PolicyError(f"{prefix} raised an exception") from exc
        try:
            if type(action) is not dict:
                raise ValueError("action must be a dict")
            return validate(role, action.copy())
        except ValueError as exc:
            raise PolicyError(f"{prefix} returned an invalid action: {exc}") from exc

    return {"kind": "local", "name": spec.name, "seed": seed}, act


def _snapshot(engine, scenario, tick):
    poses = {a["role"]: Pose(a["x"], a["y"], a["yaw"], a["speed"]) for a in engine.snapshot()}
    return Observation(tick, **poses, car_goal_x=scenario.car_goal_x, walker_goal_y=scenario.walker_goal_y)


def _car(obs, policy):
    car, walker = obs.car, obs.walker
    if policy == "stopped" or car.x >= obs.car_goal_x:
        return FALLBACK["car"]
    # Start braking at a fixed pre-crosswalk gate; hold while yielding before
    # the stop line. The controller observes the walker, not its return action.
    if policy == "yield" and -10.5 <= car.x < -2.5 and abs(walker.x) <= 1.6 and -6.6 <= walker.y <= 4.3:
        return FALLBACK["car"]
    return dict(steer=0.0, throttle=0.85, brake=0.0)


def _walker(obs, policy):
    car, walker = obs.car, obs.walker
    if policy == "stopped" or walker.y >= obs.walker_goal_y:
        return FALLBACK["walker"]
    if policy == "gap" and walker.y < -4.0:
        # React to an observed stop or a clear road; once stepping off the
        # curb, maintain crossing to avoid stopping mid-lane.
        past = car.x - CAR_HALF_LENGTH > 1.6
        stopped_at_line = -12.0 <= car.x <= -2.5 and car.speed <= 0.15
        if not (past or stopped_at_line):
            return FALLBACK["walker"]
    return dict(dx=0.0, dy=1.0, speed=1.5)


def _signed_clearance(car, walker):
    """Signed distance from walker centre to the engine's oriented proxy box."""
    dx, dy = walker.x-car.x, walker.y-car.y
    c, s = math.cos(car.yaw), math.sin(car.yaw)
    qx = abs(dx*c+dy*s) - CAR_HALF_LENGTH
    qy = abs(-dx*s+dy*c) - CAR_HALF_WIDTH
    return math.hypot(max(qx, 0.0), max(qy, 0.0)) + min(max(qx, qy), 0.0)


def _cooccupied(car, walker):
    # Deliberately center-based; not a footprint intersection or TTC metric.
    return all(abs(a.x) <= GEOMETRY["crossing_half_width"] and abs(a.y) <= GEOMETRY["half_width"]
               for a in (car, walker))


def _at_goal(role, obs):
    if role == "car":
        return obs.car.x >= obs.car_goal_x and -GEOMETRY["half_width"] <= obs.car.y <= 0.0
    return obs.walker.y >= obs.walker_goal_y and abs(obs.walker.x) <= GEOMETRY["crossing_half_width"]


def run(scenario, car_policy="yield", walker_policy="gap", *, capture=False, delay=None):
    """Run named examples or trusted LocalPolicy factories from a fresh reset.

    Without a delay, policies see the same immutable pre-step observation.
    TimingDelay changes only the selected role. Until sufficient history exists
    it sees the initial state, and pending commands are replaced by neutral at
    warmup. No room, wall clock, human actions, or recorded trajectory is used.
    """
    if delay is not None and not isinstance(delay, TimingDelay):
        raise ValueError("delay must be a TimingDelay or None")
    delayed = delay is not None and bool(delay.observation_ticks or delay.actuation_ticks)
    car_label, car_act = _prepare_policy("car", scenario.seed, car_policy)
    walker_label, walker_act = _prepare_policy("walker", scenario.seed, walker_policy)
    engine = scenario.reset()
    obs = _snapshot(engine, scenario, 0)
    first = {role: None for role in ROLES}
    clearance = _signed_clearance(obs.car, obs.walker)
    in_overlap = clearance <= 0.0
    overlaps = int(in_overlap)  # Include initial geometric overlap, not only entrances.
    occupied_ticks = 0
    frames = []
    furthest = {"car": obs.car.x, "walker": obs.walker.y}
    goals = {"car": scenario.car_goal_x, "walker": scenario.walker_goal_y}
    starts = {"car": obs.car.x, "walker": obs.walker.y}
    if delayed:
        history = deque([obs], maxlen=1 + delay.observation_ticks)
        queue = deque()
    try:
        for tick in range(1, scenario.horizon_ticks + 1):
            if delayed:
                seen = history[0]
                generated = {"car": car_act(seen if delay.role == "car" else obs),
                             "walker": walker_act(seen if delay.role == "walker" else obs)}
                queue.append((tick, dict(generated[delay.role])))
                applied_tick, applied = (queue.popleft() if len(queue) > delay.actuation_ticks
                                         else (None, dict(FALLBACK[delay.role])))
                actions = {**generated, delay.role: applied}
            else:
                actions = {"car": car_act(obs), "walker": walker_act(obs)}
            if capture:
                frames.append({"tick": tick, "observed": obs, "actions": actions})
                if delayed:
                    frames[-1]["timing"] = {
                        "observation_tick": seen.tick,
                        "generated_action": dict(generated[delay.role]),
                        "applied_generated_tick": applied_tick,
                    }
            engine.step(actions, STEP_SECONDS)
            obs = _snapshot(engine, scenario, tick)
            if delayed:
                history.append(obs)
            signed = _signed_clearance(obs.car, obs.walker)
            clearance = min(clearance, signed)
            overlap_now = signed <= 0.0
            overlaps += overlap_now and not in_overlap
            in_overlap = overlap_now
            occupied_ticks += _cooccupied(obs.car, obs.walker)
            for role, value in (("car", obs.car.x), ("walker", obs.walker.y)):
                furthest[role] = max(furthest[role], value)
                if first[role] is None and _at_goal(role, obs):
                    first[role] = tick
    finally:
        engine.close()
    metrics = {
        "progress": {r: {
            "goal_reached": first[r] is not None,
            "completion_time_s": None if first[r] is None else round(first[r]*STEP_SECONDS, 9),
            "timed_out": first[r] is None,
            "axis_progress_fraction": min(1.0, (furthest[r]-starts[r])/(goals[r]-starts[r])),
        } for r in ROLES},
        "dual_completion": all(first[r] is not None for r in ROLES),
        "approximate_overlap_episodes": overlaps,
        "minimum_signed_point_to_car_box_clearance_m": clearance,
        "conflict_zone_center_cooccupancy_ticks": occupied_ticks,
        "physics_contact": "unavailable",
    }
    result = {"runner": RUNNER_VERSION, "scenario": scenario.manifest(),
              "policies": {"car": car_label, "walker": walker_label}, "metrics": metrics}
    if delayed:
        result["timing_delay"] = {"schema": TIMING_DELAY_SCHEMA, **asdict(delay)}
    return (result, frames) if capture else result


def compare(scenario, baseline_car="yield", candidate_car="assertive", walker="gap"):
    """Run a paired car intervention and show whether the identical walker reacts."""
    baseline, left = run(scenario, baseline_car, walker, capture=True)
    candidate, right = run(scenario, candidate_car, walker, capture=True)
    changed = next((a["tick"] for a,b in zip(left, right)
                    if a["actions"]["car"] != b["actions"]["car"]), None)
    first_response = next(((a,b) for a,b in zip(left,right)
                           if a["actions"]["walker"] != b["actions"]["walker"]), None)
    witness = None
    if first_response is not None:
        a, b = first_response
        earlier_car_change = changed is not None and changed < a["tick"]
        witness = {"action_tick": a["tick"], "observation_tick": a["observed"].tick,
                   "after_car_divergence": earlier_car_change,
                   "car_observations_differ": a["observed"].car != b["observed"].car,
                   "baseline_car_observation": asdict(a["observed"].car),
                   "candidate_car_observation": asdict(b["observed"].car),
                   "baseline_walker_action": a["actions"]["walker"],
                   "candidate_walker_action": b["actions"]["walker"]}
    return {"first_car_action_difference_tick": changed, "walker_response": witness,
            "baseline": baseline, "candidate": candidate,
            "candidate_minus_baseline": _metric_deltas(baseline, candidate)}


def _metric_deltas(baseline, candidate):
    lm, rm = baseline["metrics"], candidate["metrics"]
    return {
        "overlap_episodes": rm["approximate_overlap_episodes"]-lm["approximate_overlap_episodes"],
        "cooccupancy_ticks": rm["conflict_zone_center_cooccupancy_ticks"]-lm["conflict_zone_center_cooccupancy_ticks"],
        "axis_progress_fraction": {r: rm["progress"][r]["axis_progress_fraction"]-lm["progress"][r]["axis_progress_fraction"] for r in ROLES},
    }


def compare_walkers(scenario, baseline_walker="gap", candidate_walker="walk", car="yield"):
    """Vary only the walker; look for a later response from the unchanged car.

    A witness is reported only when the first different car action came after
    the first different walker action and the car observed different walker
    states. This is evidence for the paired run, not proof that a supplied
    Python policy obeys its determinism contract.
    """
    baseline, left = run(scenario, car, baseline_walker, capture=True)
    candidate, right = run(scenario, car, candidate_walker, capture=True)
    changed = next((a["tick"] for a, b in zip(left, right)
                    if a["actions"]["walker"] != b["actions"]["walker"]), None)
    first_response = next(((a, b) for a, b in zip(left, right)
                           if a["actions"]["car"] != b["actions"]["car"]), None)
    witness = None
    if first_response is not None:
        a, b = first_response
        after = changed is not None and changed < a["tick"]
        different = a["observed"].walker != b["observed"].walker
        if after and different:
            witness = {"action_tick": a["tick"], "observation_tick": a["observed"].tick,
                       "after_walker_divergence": after, "walker_observations_differ": different,
                       "baseline_walker_observation": asdict(a["observed"].walker),
                       "candidate_walker_observation": asdict(b["observed"].walker),
                       "baseline_car_action": a["actions"]["car"],
                       "candidate_car_action": b["actions"]["car"]}
    return {"first_walker_action_difference_tick": changed, "car_response": witness,
            "baseline": baseline, "candidate": candidate,
            "candidate_minus_baseline": _metric_deltas(baseline, candidate)}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("example", "export", "run", "compare"):
        p = sub.add_parser(name)
        if name in ("example", "export"):
            p.add_argument("--seed", type=int, default=0)
            p.add_argument("--ticks", type=int, default=400)
        if name == "export":
            p.add_argument("trace")
            p.add_argument("--tick", type=int, required=True)
        if name in ("run", "compare"):
            p.add_argument("manifest")
        if name == "run":
            p.add_argument("--walker", choices=WALKER_POLICIES, default="gap")
            p.add_argument("--car", choices=CAR_POLICIES, default="yield")
        if name == "compare":
            p.add_argument("--role", choices=ROLES, default="car", help="role whose policy changes")
            p.add_argument("--baseline", help="baseline policy for the selected role")
            p.add_argument("--candidate", help="candidate policy for the selected role")
            p.add_argument("--walker", choices=WALKER_POLICIES, help="fixed walker for --role car")
            p.add_argument("--car", choices=CAR_POLICIES, help="fixed car for --role walker")
    args = parser.parse_args(argv)
    try:
        if args.command == "example":
            output = Scenario.seeded(args.seed, args.ticks).manifest()
        elif args.command == "export":
            with open(args.trace, encoding="utf-8") as stream:
                output = from_trace(stream, args.tick, args.seed, args.ticks).manifest()
        else:
            with open(args.manifest, encoding="utf-8") as stream:
                scenario = Scenario.from_manifest(json.load(stream))
            if args.command == "run":
                output = run(scenario, args.car, args.walker)
            elif args.role == "walker":
                if args.walker is not None:
                    raise ValueError("--walker sets the fixed policy for --role car only")
                output = compare_walkers(scenario, _cli_policy(args.baseline, "gap", WALKER_POLICIES, "--baseline"),
                                         _cli_policy(args.candidate, "walk", WALKER_POLICIES, "--candidate"),
                                         args.car or "yield")
            else:
                if args.car is not None:
                    raise ValueError("--car sets the fixed policy for --role walker only")
                output = compare(scenario, _cli_policy(args.baseline, "yield", CAR_POLICIES, "--baseline"),
                                 _cli_policy(args.candidate, "assertive", CAR_POLICIES, "--candidate"),
                                 args.walker or "gap")
    except (OSError, ValueError) as exc:
        parser.error(str(exc))
    print(json.dumps(output, indent=2, sort_keys=True, allow_nan=False))


def _cli_policy(value, default, choices, flag):
    if value is None:
        return default
    if value not in choices:
        raise ValueError(f"{flag} must be one of: {', '.join(choices)}")
    return value


if __name__ == "__main__":
    main()
