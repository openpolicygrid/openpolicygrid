"""Record one strict local crossing arm using caller-owned reverse-stdio pipes."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

from .client import LiveClient, LiveClientError, TickRejected
from .crossing_case import score_crossing
from .crossing_experiment import _digest_file, _private_dir, _RUN_SECONDS
from .crossing_policy_run import _expected_obs, _record_row, _snapshot
from .engine import ToyEngine
from .external_crossing_plan import load_external_crossing_plan
from .policy_wire import PolicyWire, PolicyWireError, PolicyWireTimeout, SCHEMA as WIRE_SCHEMA
from .portable_runtime import opg_command
from .practice import _announce, _stop, _write_json
from .scenario import STEP_SECONDS
from .server import validate
from .termination_verify import verify_termination

_ARMS = ("baseline", "candidate")
_DEFAULT_REPLY_TIMEOUT = .03


def _decide(plan, role, wire, observation):
    if role == plan["role"]:
        action = wire.decide(observation)
        if action is None:
            raise ValueError("The controller abstained during the required fresh-command window")
        return action
    return plan["counterpart"]["action"]


def _drive(url, plan, wire, room, interrupted):
    roles = (plan["role"], plan["counterpart"]["role"])
    actors = {role: LiveClient(role, url=url, timeout=.5) for role in roles}
    for actor in actors.values():
        actor.join()
    submitted = {role: {} for role in roles}
    for role, actor in actors.items():
        obs = actor.observe()
        if obs["tick"] != 0 or obs["ego"] is None:
            raise ValueError("The arm did not obtain a valid staging observation")
        action = _decide(plan, role, wire, obs)
        actor.ready(action)
        submitted[role][1] = (_snapshot(obs), validate(role, action))
    horizon = plan["case"]["horizon_ticks"]
    deadline = time.monotonic() + _RUN_SECONDS
    last = dict.fromkeys(roles, 0)
    while time.monotonic() < deadline:
        if interrupted or room.poll() is not None:
            raise RuntimeError("The strict arm stopped before observing its measurement horizon")
        for role, actor in actors.items():
            obs = actor.observe()
            tick = obs["tick"]
            if obs["ego"] is None or tick < last[role]:
                raise ValueError("Arm observations were missing or not monotonic")
            if tick >= horizon:
                if any(len(commands) != horizon for commands in submitted.values()):
                    raise ValueError("Arm missed a required action before the horizon")
                return {r: a.actor_id for r, a in actors.items()}, submitted
            if tick == last[role]:
                continue
            if tick != last[role] + 1:
                raise ValueError("Arm missed a required observation tick")
            last[role] = tick
            code = obs.get("observation_receipt")
            if code is None:
                raise ValueError("Arm observation lacked the room-issued receipt")
            action = _decide(plan, role, wire, obs)
            if interrupted:
                raise RuntimeError("The strict arm was interrupted during a controller exchange")
            try:
                actor.submit(action, tick=tick + 1, source_observation_tick=tick,
                             observation_receipt=code)
            except TickRejected:
                raise ValueError("The next-tick submission missed its window; no late action rescheduled") from None
            submitted[role][tick + 1] = (_snapshot(obs), validate(role, action))
        time.sleep(.003)
    raise RuntimeError("Timed out before observing the arm measurement horizon")


def _record(output, config, plan, wire, interrupted):
    command = opg_command() + [
        "server", "--port", "0", "--paired-start", "--strict-paired-continuity",
        "--decision-receipts", "--live-start", str(config),
        "--trace", str(output / "trace.jsonl"), "--receipt", str(output / "receipt.json"),
        "--termination", str(output / "termination.json"),
    ]
    with tempfile.TemporaryDirectory(prefix="opg-external-crossing-") as work:
        announcement = Path(work) / "room"
        with announcement.open("wb") as log:
            room = subprocess.Popen(command, stdin=subprocess.DEVNULL, stdout=log,
                                    stderr=subprocess.DEVNULL, start_new_session=True)
            try:
                ready = _announce(announcement, room, interrupted)
                if ready is None:
                    raise RuntimeError("The strict arm did not announce readiness")
                journal = _drive(ready[0], plan, wire, room, interrupted)
                if room.poll() is not None:
                    raise RuntimeError("The strict arm exited before a planned stop")
            finally:
                room_exit = _stop(room, signal.SIGTERM)
            if room_exit != 0:
                raise RuntimeError("The strict arm did not shut down cleanly")
    return journal


def _verified_commands(trace, plan, journal):
    case = plan["case"]
    ids, submitted = journal
    roles = {"car", "walker"}
    expected_ticks = set(range(1, case["horizon_ticks"] + 1))
    if (set(ids) != roles or None in ids.values() or len(set(ids.values())) != 2
            or set(submitted) != roles or any(set(rows) != expected_ticks for rows in submitted.values())):
        raise ValueError("Arm did not journal two fresh submitted actions for every required tick")
    engine = ToyEngine(live_start=case["live_start"])
    for role, ident in ids.items():
        engine.spawn(ident, role)
    prior_external = None
    transitions = 0
    try:
        with trace.open("rb") as stream:
            header = _record_row(stream)
            if header.get("live_start") != {
                "config": case["live_start"], "sha256": case["live_start_sha256"],
            }:
                raise ValueError("The recorded arm starting poses do not match the frozen plan")
            for tick in range(1, case["horizon_ticks"] + 1):
                row = _record_row(stream)
                applied = row.get("applied")
                if (row.get("tick") != tick or not isinstance(applied, dict)
                        or set(applied) != set(ids.values())):
                    raise ValueError("The trace does not retain both arm identities at each required tick")
                actions = {}
                for role, ident in ids.items():
                    entry = applied[ident]
                    observation, action = submitted[role][tick]
                    if (not isinstance(entry, dict) or entry.get("source") != "command"
                            or entry.get("role") != role or entry.get("mode") != "policy"
                            or entry.get("action") != action
                            or entry.get("accepted_after_tick") != tick - 1):
                        raise ValueError("Arm required two fresh, acknowledged commands, not hold or fallback")
                    expected_obs = _expected_obs(engine, role, tick - 1)
                    if (expected_obs != observation or (tick > 1 and (
                            entry.get("issued_observation") != expected_obs
                            or entry.get("source_observation_tick") != tick - 1))):
                        raise ValueError("An applied command did not bind to its fresh scoped observation")
                    if role == plan["role"]:
                        transitions += prior_external is not None and prior_external != action
                        prior_external = action
                    elif action != validate(role, plan["counterpart"]["action"]):
                        raise ValueError("Counterpart action did not match the frozen plan")
                    actions[ident] = action
                engine.step(actions, STEP_SECONDS)
                observed = row.get("actors")
                if (not isinstance(observed, list) or len(observed) != 2
                        or any(not isinstance(a, dict) for a in observed)
                        or {a.get("id"): a for a in observed} != {
                            a["id"]: a for a in engine.snapshot()
                        }):
                    raise ValueError("Recorded arm geometry does not match its applied actions")
    finally:
        engine.close()
    return transitions


def _verified_arm(output, plan, journal):
    trace, receipt, termination = (output / name for name in (
        "trace.jsonl", "receipt.json", "termination.json"
    ))
    receipt_sha, termination_sha = _digest_file(receipt), _digest_file(termination)
    end = verify_termination(trace, receipt, termination)
    horizon = plan["case"]["horizon_ticks"]
    if (end["status"] != "matches_local_termination" or end["stage"] != "started"
            or end["reason"] != "graceful_stop" or end["last_tick"] < horizon):
        raise ValueError("The external crossing arm was interrupted or incomplete")
    transitions = _verified_commands(trace, plan, journal)
    metrics = score_crossing(trace, plan["case"])
    if (metrics["ticks"] != horizon
            or _digest_file(trace, max_bytes=64 * 1024 * 1024) != end["trace_sha256"]
            or _digest_file(receipt) != receipt_sha or _digest_file(termination) != termination_sha):
        raise ValueError("External crossing arm evidence changed during verification")
    return {
        "trace_sha256": end["trace_sha256"], "receipt_sha256": receipt_sha,
        "termination_sha256": termination_sha, "termination_reason": end["reason"],
        "recorded_ticks": end["last_tick"], "scored_ticks": horizon,
        "fresh_command_ticks": {"car": horizon, "walker": horizon},
        "external_action_changes": transitions, "metrics": metrics,
    }


def run_external_crossing_arm(plan_path, arm, output, *, read_fd, write_fd,
                              reply_timeout=_DEFAULT_REPLY_TIMEOUT):
    """Use a trusted caller-owned stream for one plan arm; launch only the room."""
    if os.name != "posix":
        raise ValueError("External crossing arms require POSIX pipes")
    if arm not in _ARMS:
        raise ValueError("Choose baseline or candidate as the declared plan arm")
    plan = load_external_crossing_plan(plan_path)
    if plan["wire_schema"] != WIRE_SCHEMA or plan["action_evidence"] != "fresh_commands_both_seats":
        raise ValueError("The plan does not require the supported strict fresh-command protocol")
    output = Path(output).absolute()
    interrupted = []

    def stop(signum, _frame):
        if not interrupted:
            interrupted.append(signum)

    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    with PolicyWire(plan["role"], read_fd=read_fd, write_fd=write_fd, timeout=reply_timeout) as wire:
        _private_dir(output)
        frozen, config = output / "plan.json", output / "live-start.json"
        _write_json(frozen, plan)
        _write_json(config, plan["case"]["live_start"])
        plan_file_sha, config_sha = _digest_file(frozen), _digest_file(config)
        for signum in previous:
            signal.signal(signum, stop)
        try:
            journal = _record(output, config, plan, wire, interrupted)
            verified = _verified_arm(output, plan, journal)
            if interrupted:
                raise RuntimeError("The external crossing arm was interrupted")
            if _digest_file(frozen) != plan_file_sha or _digest_file(config) != config_sha:
                raise ValueError("The frozen arm setup changed during recording")
            report = {
                "schema": "opg.external-crossing-arm.v1",
                "status": "verified_local_external_crossing_arm",
                "arm": arm, "declared_label": plan["variants"][arm], "role": plan["role"],
                "seed": plan["case"]["seed"], "horizon_ticks": plan["case"]["horizon_ticks"],
                "plan_sha256": plan["plan_sha256"], "plan_file_sha256": plan_file_sha,
                "live_start_sha256": plan["case"]["live_start_sha256"],
                "live_start_file_sha256": config_sha, "counterpart": plan["counterpart"],
                "wire_schema": WIRE_SCHEMA, "action_evidence": plan["action_evidence"],
                "controller_identity": "declared_label_not_authenticated",
                "scope": "scripted kinematic simulation; not human or real-world safety evidence",
                **verified,
            }
            _write_json(output / "external-crossing-arm.json", report)
            return report
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("arm", choices=_ARMS)
    parser.add_argument("output", type=Path)
    parser.add_argument("--reply-timeout", type=float, default=_DEFAULT_REPLY_TIMEOUT)
    args = parser.parse_args(argv)
    try:
        result = run_external_crossing_arm(
            args.plan, args.arm, args.output, read_fd=sys.stdin.fileno(),
            write_fd=sys.stdout.fileno(), reply_timeout=args.reply_timeout,
        )
    except PolicyWireTimeout:
        parser.exit(2, "External crossing arm: controller timed out; no late action submitted\n")
    except PolicyWireError:
        parser.exit(2, "External crossing arm: controller pipe or protocol error\n")
    except (OSError, RuntimeError, ValueError, LiveClientError, subprocess.SubprocessError) as exc:
        parser.exit(2, f"External crossing arm: {exc}\n")
    print(f"Verified external crossing arm, {result['scored_ticks']} fresh ticks per role.",
          file=sys.stderr)


if __name__ == "__main__":
    main()
