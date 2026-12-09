"""Compare two frozen declarative car rule tables in fresh strict local rooms."""
import argparse
import json
import math
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from .client import LiveClient, LiveClientError, TickRejected
from .crossing_case import score_crossing
from .crossing_experiment import (
    _digest_file, _MAX_TRACE_ROW_BYTES, _private_dir, _RUN_SECONDS, _WALKER_ACTION, _WALKER_NAME,
)
from .crossing_policy_plan import load_crossing_policy_plan
from .engine import ToyEngine
from .live_rule_adapter import LIVE_RULE_VERSION, compile_live_rule
from .portable_runtime import opg_command
from .practice import _announce, _stop, _write_json
from .scenario import STEP_SECONDS
from .server import HOLD_TICKS, validate
from .termination_verify import verify_termination

_ARMS = ("baseline", "candidate")
_ROLES = ("car", "walker")
_POSE = ("role", "x", "y", "yaw", "speed")
_MIN_COMMAND_PERCENT = 90


def _snapshot(obs):
    """Retain no actor ID, bearer credential or observation receipt code."""
    return {"tick": obs["tick"],
            "ego": {field: obs["ego"][field] for field in _POSE},
            "nearby": [{field: peer[field] for field in _POSE} for peer in obs["nearby"]],
            "road": obs["road"]}


def _drive(url, horizon, adapter, room, interrupted):
    actors = {role: LiveClient(role, url=url, timeout=.5) for role in _ROLES}
    for actor in actors.values():
        actor.join()
    decisions = {role: {} for role in _ROLES}
    for role, actor in actors.items():
        obs = actor.observe()
        if obs["tick"] != 0 or obs["ego"] is None:
            raise RuntimeError("Expected a complete paired staging observation for each role")
        action = adapter(obs) if role == "car" else _WALKER_ACTION
        actor.ready(action)
        decisions[role][1] = (_snapshot(obs), validate(role, action))
    deadline = time.monotonic() + _RUN_SECONDS
    last = dict.fromkeys(_ROLES, 0)
    while time.monotonic() < deadline:
        if interrupted or room.poll() is not None:
            raise RuntimeError("Strict policy room stopped before the measurement horizon")
        # One decision and at most one next-tick submission per fresh scoped observation.
        for role, actor in actors.items():
            obs = actor.observe()
            tick = obs["tick"]
            if tick >= horizon:
                return {r: a.actor_id for r, a in actors.items()}, decisions
            if tick < last[role] or obs["ego"] is None:
                raise RuntimeError("Paired policy observation was missing or moved backward")
            if tick == last[role]:
                continue
            last[role] = tick
            receipt = obs.get("observation_receipt")
            if receipt is None:
                raise RuntimeError("No issued observation receipt for a live decision")
            action = adapter(obs) if role == "car" else _WALKER_ACTION
            try:
                actor.submit(action, tick=tick + 1, source_observation_tick=tick,
                             observation_receipt=receipt)
            except TickRejected:
                continue
            decisions[role][tick + 1] = (_snapshot(obs), validate(role, action))
        time.sleep(.005)
    raise RuntimeError("Timed out before observing the policy comparison horizon")


def _record(run_dir, config_path, case, adapter, interrupted):
    command = opg_command() + [
        "server", "--port", "0", "--paired-start", "--strict-paired-continuity",
        "--decision-receipts", "--live-start", str(config_path),
        "--trace", str(run_dir / "trace.jsonl"), "--receipt", str(run_dir / "receipt.json"),
        "--termination", str(run_dir / "termination.json"),
    ]
    with tempfile.TemporaryDirectory(prefix="opg-crossing-policy-") as work:
        announcement = Path(work) / "room"
        with announcement.open("wb") as stdout:
            room = subprocess.Popen(command, stdout=stdout, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            try:
                ready = _announce(announcement, room, interrupted)
                if ready is None:
                    raise RuntimeError("The strict local policy room did not announce readiness")
                journal = _drive(ready[0], case["horizon_ticks"], adapter, room, interrupted)
                if room.poll() is not None:
                    raise RuntimeError("The strict policy room exited before a planned stop")
            finally:
                room_exit = _stop(room, signal.SIGTERM)
            if room_exit != 0:
                raise RuntimeError("The strict policy room did not shut down cleanly")
    return journal


def _record_row(stream):
    raw = stream.readline(_MAX_TRACE_ROW_BYTES + 1)
    if len(raw) > _MAX_TRACE_ROW_BYTES or not raw.endswith(b"\n"):
        raise ValueError("Incomplete policy trace prefix")
    row = json.loads(raw)
    if not isinstance(row, dict):
        raise ValueError("Invalid policy trace row")
    return row


def _expected_obs(engine, role, previous_tick):
    actors = {a["role"]: a for a in engine.snapshot()}
    ego = actors[role]
    peer = next(a for key, a in actors.items() if key != role)
    nearby = [peer] if math.hypot(ego["x"] - peer["x"], ego["y"] - peer["y"]) <= 22 else []
    return _snapshot({"tick": previous_tick, "ego": ego, "nearby": nearby, "road": engine.road})


def _check_prefix(trace, case, journal, car_spec):
    ids, decisions = journal
    if set(ids) != set(_ROLES) or None in ids.values() or len(set(ids.values())) != 2:
        raise ValueError("Policy comparison did not obtain distinct role identities")
    ticks = case["horizon_ticks"]
    engine = ToyEngine(live_start=case["live_start"])
    replay_rule = compile_live_rule(car_spec, "car")
    for role in _ROLES:
        engine.spawn(ids[role], role)
    commands = dict.fromkeys(_ROLES, 0)
    prior = {}
    car_transitions = 0
    try:
        with trace.open("rb") as stream:
            header = _record_row(stream)
            if header.get("live_start") != {
                "config": case["live_start"], "sha256": case["live_start_sha256"],
            }:
                raise ValueError("Policy trace did not record the declared starting poses")
            for tick in range(1, ticks + 1):
                row = _record_row(stream)
                applied = row.get("applied")
                if (row.get("tick") != tick or not isinstance(applied, dict)
                        or set(applied) != set(ids.values())):
                    raise ValueError("Policy trace lost a role identity in the scored prefix")
                actions = {}
                for role, ident in ids.items():
                    entry = applied[ident]
                    if (not isinstance(entry, dict) or entry.get("mode") != "policy"
                            or entry.get("role") != role):
                        raise ValueError("No matching role provenance in the policy trace")
                    action = entry.get("action")
                    source = entry.get("source")
                    expected = decisions[role].get(tick)
                    if source == "command":
                        if (expected is None or action != expected[1]
                                or entry.get("accepted_after_tick") != tick - 1):
                            raise ValueError("Applied command does not match the acknowledged journal")
                        observed = _expected_obs(engine, role, tick - 1)
                        if (observed != expected[0] or (tick > 1 and (
                                entry.get("issued_observation") != observed
                                or entry.get("source_observation_tick") != tick - 1))):
                            raise ValueError("Applied command observation does not match prior geometry")
                        if role == "car":
                            if validate(role, replay_rule(observed)) != action:
                                raise ValueError("Applied car command is not the replayed policy decision")
                            if role in prior and prior[role][1] != action:
                                car_transitions += 1
                        elif validate(role, _WALKER_ACTION) != action:
                            raise ValueError("Applied walker command is not the declared protocol")
                        commands[role] += 1
                        prior[role] = (tick, action)
                    elif source == "hold":
                        if (expected is not None or role not in prior or action != prior[role][1]
                                or not 1 <= tick - prior[role][0] <= HOLD_TICKS):
                            raise ValueError("Applied hold is not explained by a prior command")
                    else:
                        raise ValueError("Unexplained or fallback action in the scored prefix")
                    actions[ident] = action
                engine.step(actions, STEP_SECONDS)
                seen = row.get("actors")
                if (not isinstance(seen, list)
                        or any(not isinstance(a, dict) for a in seen)
                        or len(seen) != len(_ROLES)
                        or {a.get("id"): a for a in seen} != {
                            a["id"]: a for a in engine.snapshot()
                        }):
                    raise ValueError("Scored positions do not match replayed applied actions")
    finally:
        engine.close()
    if any(count * 100 < ticks * _MIN_COMMAND_PERCENT for count in commands.values()):
        raise ValueError("Fresh command coverage is below the declared minimum")
    return {
        "fresh_command_ticks": commands,
        "hold_ticks": {role: ticks - count for role, count in commands.items()},
        "minimum_fresh_command_percent_per_role": _MIN_COMMAND_PERCENT,
        "car_command_changes": car_transitions,
    }


def _verified_run(run_dir, case, journal, car_spec):
    trace = run_dir / "trace.jsonl"
    receipt = run_dir / "receipt.json"
    termination = run_dir / "termination.json"
    receipt_sha, termin_sha = _digest_file(receipt), _digest_file(termination)
    end = verify_termination(trace, receipt, termination)
    if (end["status"] != "matches_local_termination" or end["stage"] != "started"
            or end["reason"] != "graceful_stop" or end["last_tick"] < case["horizon_ticks"]):
        raise ValueError("Strict policy trial was interrupted or incomplete")
    coverage = _check_prefix(trace, case, journal, car_spec)
    metrics = score_crossing(trace, case)
    if (metrics["ticks"] != case["horizon_ticks"]
            or _digest_file(trace, max_bytes=64 * 1024 * 1024) != end["trace_sha256"]
            or _digest_file(receipt) != receipt_sha or _digest_file(termination) != termin_sha):
        raise ValueError("Policy evidence changed during verification")
    return {
        "trace_sha256": end["trace_sha256"], "receipt_sha256": receipt_sha,
        "termination_sha256": termin_sha, "recorded_ticks": end["last_tick"],
        "scored_ticks": case["horizon_ticks"], "termination_reason": end["reason"],
        "coverage": coverage, "metrics": metrics,
    }


def run_crossing_policy(plan_path, output):
    if os.name != "posix":
        raise ValueError("Crossing policy runs require POSIX clean-stop semantics")
    plan = load_crossing_policy_plan(plan_path)
    if (plan["policy_adapter"] != LIVE_RULE_VERSION
            or plan["walker"] != {"design": _WALKER_NAME, "constant_action": _WALKER_ACTION}):
        raise ValueError("The declared policy adapter or walker protocol is unsupported")
    case = plan["case"]
    output = Path(output).absolute()
    _private_dir(output)
    frozen, config = output / "plan.json", output / "live-start.json"
    _write_json(frozen, plan)
    _write_json(config, case["live_start"])
    plan_file_sha, config_file_sha = _digest_file(frozen), _digest_file(config)
    interrupted = []

    def stop(signum, _frame):
        if not interrupted:
            interrupted.append(signum)

    old = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for s in old:
        signal.signal(s, stop)
    try:
        results = {}
        previous_ids = set()
        for arm in _ARMS:
            if interrupted:
                raise RuntimeError("Crossing policy run stopped by signal")
            variant = plan["variants"][arm]
            adapter = compile_live_rule(variant["spec"], "car")
            if variant["spec_sha256"] != adapter.spec_sha256:
                raise ValueError("Frozen policy digest does not match the compiled rule table")
            run_dir = output / arm
            _private_dir(run_dir)
            journal = _record(run_dir, config, case, adapter, interrupted)
            ids = set(journal[0].values())
            if ids & previous_ids:
                raise ValueError("Policy arms did not use fresh distinct role identities")
            previous_ids.update(ids)
            results[arm] = _verified_run(run_dir, case, journal, variant["spec"])
        if interrupted:
            raise RuntimeError("Crossing policy run stopped by signal")
        if (_digest_file(frozen) != plan_file_sha or _digest_file(config) != config_file_sha):
            raise ValueError("Frozen plan or starting pose file changed during execution")
        shared = {
            "plan_sha256": plan["plan_sha256"], "plan_file_sha256": plan_file_sha,
            "live_start_sha256": case["live_start_sha256"], "live_start_file_sha256": config_file_sha,
            "seed": case["seed"], "horizon_ticks": case["horizon_ticks"],
            "policy_adapter": LIVE_RULE_VERSION, "walker": plan["walker"],
        }
        manifests = {}
        for arm, other in (("baseline", "candidate"), ("candidate", "baseline")):
            manifest = output / arm / "run.json"
            _write_json(manifest, {
                "schema": "opg.crossing-policy-arm.v1", **shared, **results[arm],
                "arm": arm, "spec_sha256": plan["variants"][arm]["spec_sha256"],
                "counterpart": {"arm": other, "trace_sha256": results[other]["trace_sha256"]},
                "policy_check": "local_journal_observation_and_replay_consistency",
                "controller_identity": "not_authenticated_by_editable_artifacts",
            })
            manifests[arm] = {"path": f"{arm}/run.json", "sha256": _digest_file(manifest)}
        report = {
            "schema": "opg.crossing-policy-run.v1", **shared, "runs": manifests,
            "status": "matched_local_rule_comparison",
            "candidate_minus_baseline_car_progress_m": (
                results["candidate"]["metrics"]["car_progress_m"]
                - results["baseline"]["metrics"]["car_progress_m"]
            ),
            "scope": "scripted kinematic simulation; not human or real-world safety evidence",
        }
        _write_json(output / "crossing-policy-run.json", report)
        return report
    finally:
        for s, handler in old.items():
            signal.signal(s, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="frozen crossing policy plan")
    parser.add_argument("output", type=Path, help="new private recording directory")
    args = parser.parse_args(argv)
    try:
        result = run_crossing_policy(args.plan, args.output)
    except (OSError, ValueError, RuntimeError, LiveClientError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Crossing policy run: {exc}\n")
    delta = result["candidate_minus_baseline_car_progress_m"]
    print(f"Saved a matched local rule comparison. Car progress difference: {delta:+.3f} m.")


if __name__ == "__main__":
    main()
