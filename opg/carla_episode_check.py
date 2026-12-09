"""Check a saved CARLA episode's internal consistency without running a simulator."""

import argparse
import json
import math
import os
from pathlib import Path
import re
import stat

from .carla_episode import SCHEMA as EPISODE_SCHEMA, _at_goal
from .carla_plan import (accepted_plan_digests, load_plan_document, plan_digest,
                         validate_plan, _unique, _constant)
from .server import LIMITS

SCHEMA = "opg.carla-episode-check.v1"
SESSION_SCHEMA = "opg.carla-session-result.v1"
_ROLES = ("car", "walker")
_POSE = {"x", "y", "yaw", "speed"}
_MAX_BYTES = 8 * 1024 * 1024


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _keys(value, keys, label):
    _require(type(value) is dict and set(value) == set(keys), "Invalid " + label)


def _number(value):
    # An arbitrary-size integer can otherwise raise OverflowError in isfinite.
    try:
        return type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        return False


def _frame(value):
    return type(value) is int and value >= 0


def _pose(value, role=None):
    _keys(value, _POSE if role is None else _POSE | {"role"}, "pose")
    _require(role is None or value["role"] == role, "Invalid observation actor role")
    _require(all(_number(value[k]) for k in _POSE) and value["speed"] >= 0, "Invalid pose values")
    return {k: value[k] for k in _POSE}


def _action(action, role):
    _keys(action, LIMITS[role], "applied action")
    for key, (lo, hi) in LIMITS[role].items():
        _require(_number(action[key]) and lo <= action[key] <= hi, "Applied action outside bounds")
    if role == "walker":
        length = math.hypot(action["dx"], action["dy"])
        _require(length <= 1 + 1e-12 and (length > 0 or action["speed"] == 0),
                 "Walker action is not normalized")


def _observations(observations, tick, frame, road):
    _keys(observations, _ROLES, "observations")
    poses = {}
    for role in _ROLES:
        obs = observations[role]
        _keys(obs, ("role", "tick", "native_frame", "ego", "nearby", "road"), "observation")
        _require(obs["role"] == role and type(obs["tick"]) is int and obs["tick"] == tick
                 and _frame(obs["native_frame"]) and obs["native_frame"] == frame,
                 "Observation tick, frame or role does not match the episode")
        _keys(obs["road"], road, "observation road")
        _require(all(_number(v) and v == road[k] for k, v in obs["road"].items()),
                 "Observation road does not match the plan")
        poses[role] = _pose(obs["ego"], role)
    car, walker = (poses[r] for r in _ROLES)
    visible = math.hypot(car["x"] - walker["x"], car["y"] - walker["y"]) <= 22
    for role, peer in (("car", "walker"), ("walker", "car")):
        nearby = observations[role]["nearby"]
        _require(type(nearby) is list and len(nearby) == int(visible), "Invalid nearby observation scope")
        if visible:
            _require(_pose(nearby[0], peer) == poses[peer], "Nearby pose disagrees with same-frame peer")
    return poses


def _unwrap(plan, digest, result):
    if type(result) is not dict or result.get("schema") != SESSION_SCHEMA:
        return result
    _keys(result, ("schema", "status", "plan_sha256", "declared_policies", "observed_backend",
                   "elapsed_seconds", "episode"), "session result")
    _require(result["status"] == "complete" and result["plan_sha256"] == digest, "Session plan or status mismatch")
    _keys(result["declared_policies"], _ROLES, "declared policies")
    for name in result["declared_policies"].values():
        _require(type(name) is str and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}", name), "Invalid policy declaration")
    backend = result["observed_backend"]
    _keys(backend, ("map", "client_version", "server_version"), "observed backend")
    version = backend["client_version"]
    _require(backend["map"] == plan["adapter_config"]["map"] and type(version) is str
             and bool(version)
             and version == backend["server_version"], "Session backend does not match the plan")
    elapsed = result["elapsed_seconds"]
    _require(_number(elapsed) and 0 <= elapsed < plan["timeout_seconds"], "Invalid session elapsed time")
    return result["episode"]


def check_episode(plan, result):
    """Validate exact plan and episode bindings; do not attest to their origin."""
    # Fix round 8 (Sol r8 defect 8): a stored v1 pair bound
    # before yaw canonicalization carries the legacy digest;
    # accept either binding so those receipts keep verifying.
    accepted = accepted_plan_digests(plan)
    plan = validate_plan(plan)
    digest = plan_digest(plan)
    recorded = result.get("plan_sha256") if type(result) is dict else None
    if recorded is None and type(result) is dict and type(result.get("episode")) is dict:
        recorded = result["episode"].get("plan_sha256")
    if recorded in accepted:
        digest = recorded
    wrapped = type(result) is dict and result.get("schema") == SESSION_SCHEMA
    episode = _unwrap(plan, digest, result)
    _keys(episode, ("schema", "status", "plan_sha256", "backend", "priming_native_frame",
                    "horizon_ticks", "ticks", "first_goal_ticks", "contact_evidence",
                    "final_poses", "live_carla_validation", "cleanup_status"), "episode result")
    _require((episode["schema"], episode["status"], episode["plan_sha256"], episode["backend"],
              episode["contact_evidence"], episode["live_carla_validation"])
             == (EPISODE_SCHEMA, "complete", digest, "injected_carla_adapter", "not_assessed",
                 "not_established"), "Unsupported episode claims or plan mismatch")
    cleanup = episode["cleanup_status"]
    _require(cleanup in ("complete", "not_reported") and (not wrapped or cleanup == "complete"),
             "Invalid recorded cleanup status")
    horizon = plan["horizon_ticks"]
    ticks = episode["ticks"]
    previous = episode["priming_native_frame"]
    _require(_frame(previous) and type(episode["horizon_ticks"]) is int
             and episode["horizon_ticks"] == horizon and type(ticks) is list and len(ticks) == horizon,
             "Invalid episode horizon, tick count, or neutral prime")
    road, goals = plan["adapter_config"]["road"], plan["goals"]
    observed_goals = dict.fromkeys(_ROLES)

    def note_goals(poses, tick):
        if tick:  # Prime snapshot is deliberately excluded.
            for role, pose in poses.items():
                if observed_goals[role] is None and _at_goal(role, pose, goals, road):
                    observed_goals[role] = tick

    for index, entry in enumerate(ticks, 1):
        _keys(entry, ("tick", "observation_native_frame", "applied_native_frame",
                      "observations", "actions"), "tick entry")
        _require(type(entry["tick"]) is int and entry["tick"] == index
                 and _frame(entry["observation_native_frame"])
                 and entry["observation_native_frame"] == previous
                 and _frame(entry["applied_native_frame"])
                 and entry["applied_native_frame"] == previous + 1, "Noncontiguous native frame chain")
        note_goals(_observations(entry["observations"], index - 1, previous, road), index - 1)
        _keys(entry["actions"], _ROLES, "actions")
        for role in _ROLES:
            _action(entry["actions"][role], role)
        previous += 1
    _keys(episode["final_poses"], _ROLES, "final poses")
    note_goals({role: _pose(episode["final_poses"][role]) for role in _ROLES}, horizon)
    _keys(episode["first_goal_ticks"], _ROLES, "goal ticks")
    for role, value in episode["first_goal_ticks"].items():
        _require((value is None or type(value) is int) and value == observed_goals[role],
                 "Goal tick disagrees with recorded pose thresholds")
    return {"schema": SCHEMA, "status": "internally_consistent", "plan_sha256": digest,
            "horizon_ticks": horizon, "recorded_cleanup_status": cleanup,
            "authenticity": "not_established", "live_carla_validation": "not_established",
            "physical_contact": "not_assessed"}


def _read_local(path, reader):
    # Nonblocking open keeps special-file paths from stalling the checker.
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    with os.fdopen(fd, "rb") as stream:
        _require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "Expected a regular local file")
        return reader(stream)


def load_result(stream):
    raw = stream.read(_MAX_BYTES + 1)
    _require(len(raw) <= _MAX_BYTES, "Episode result exceeds 8 MiB")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=_unique, parse_constant=_constant)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("result", type=Path)
    args = parser.parse_args(argv)
    try:
        # Fix round 9 (Sol r9 defect 1): load the stored plan
        # document verbatim so check_episode can compute the
        # legacy v1 digest from the stored yaw; load_plan()
        # would normalize -10.0 to 350.0 first and orphan
        # legacy-bound receipts on the CLI path.
        report = check_episode(_read_local(args.plan, load_plan_document),
                               _read_local(args.result, load_result))
    except (OSError, ValueError, TypeError, RecursionError, OverflowError):
        parser.exit(2, "CARLA episode check refused the supplied files or evidence.\n")
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
