"""Compare two fixed car controllers against the same local scripted walker."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import tempfile
import time

from .client import LiveClient, LiveClientError, TickRejected
from .crossing_case import crossing_case, score_crossing
from .portable_runtime import opg_command
from .practice import _announce, _stop, _write_json
from .termination_verify import verify_termination

_CAR_ACTIONS = {
    "brake": {"steer": 0, "throttle": 0, "brake": 1},
    "proceed": {"steer": 0, "throttle": .65, "brake": 0},
}
_WALKER_NAME = "constant-forward-walker-v1"
_WALKER_ACTION = {"dx": 0, "dy": 1, "speed": 1.4}
_RUN_SECONDS = 15
_MAX_TRACE_ROW_BYTES = 64 * 1024


def _actions(variant):
    return {"car": _CAR_ACTIONS[variant], "walker": _WALKER_ACTION}


def _private_dir(path):
    path.mkdir(mode=0o700)
    details = path.lstat()
    if (not stat.S_ISDIR(details.st_mode) or stat.S_IMODE(details.st_mode) != 0o700
            or details.st_uid != os.geteuid()):
        raise RuntimeError("Could not create an owner-only experiment directory")


def _digest_file(path, max_bytes=64 * 1024):
    digest = hashlib.sha256()
    total = 0
    with path.open("rb") as stream:
        while raw := stream.read(min(64 * 1024, max_bytes - total + 1)):
            total += len(raw)
            if total > max_bytes:
                raise ValueError("An experiment artifact exceeded its size limit")
            digest.update(raw)
    return digest.hexdigest()


def _drive(url, variant, horizon, room, interrupted):
    """Use two permanently separate live role sessions with fixed prior actions."""
    actors = {role: LiveClient(role, url=url, timeout=.5) for role in _actions(variant)}
    actions = _actions(variant)
    for actor in actors.values():
        actor.join()
    for role, actor in actors.items():
        actor.ready(actions[role])
    deadline = time.monotonic() + _RUN_SECONDS
    queued = 1
    while time.monotonic() < deadline:
        if interrupted:
            raise RuntimeError("Crossing experiment stopped by signal")
        if room.poll() is not None:
            raise RuntimeError("The strict room exited before the experiment horizon")
        state = actors["car"].trial_status()
        if state["mode"] != "paired-start" or state["phase"] == "stopped":
            raise RuntimeError("The strict room stopped before the experiment horizon")
        current = state["tick"]
        if current >= horizon:
            return {role: actor.actor_id for role, actor in actors.items()}
        if state["phase"] == "running":
            # Maintain several future commands to tolerate ordinary HTTP/tick jitter.
            # If a late command is rejected, the trace still must show the exact
            # expected action through a valid hold, never a fallback.
            ahead = min(horizon, current + 5)
            for target in range(max(queued, current) + 1, ahead + 1):
                for role, actor in actors.items():
                    try:
                        actor.submit(actions[role], tick=target)
                    except TickRejected:
                        pass
                queued = target
        time.sleep(.01)
    raise RuntimeError("Timed out before observing the experiment horizon")


def _record_pair(run_dir, config_path, case, variant, interrupted):
    trace, receipt, termination = (run_dir / name for name in
                                    ("trace.jsonl", "receipt.json", "termination.json"))
    command = opg_command() + [
        "server", "--port", "0", "--paired-start", "--strict-paired-continuity",
        "--live-start", str(config_path), "--trace", str(trace),
        "--receipt", str(receipt), "--termination", str(termination),
    ]
    with tempfile.TemporaryDirectory(prefix="opg-crossing-") as work:
        announcement = Path(work) / "room"
        with announcement.open("wb") as stdout:
            room = subprocess.Popen(command, stdout=stdout, stderr=subprocess.DEVNULL,
                                    start_new_session=True)
            try:
                ready = _announce(announcement, room, interrupted)
                if ready is None:
                    raise RuntimeError("The strict local room did not announce readiness")
                actor_ids = _drive(ready[0], variant, case["horizon_ticks"], room, interrupted)
                if room.poll() is not None:
                    raise RuntimeError("The strict room exited before a planned stop")
            finally:
                # Stop the server before releasing either role, so normal
                # teardown is a graceful stop, not an experimental departure.
                exit_code = _stop(room, signal.SIGTERM)
        if exit_code != 0:
            raise RuntimeError("The strict local room did not shut down cleanly")
    return actor_ids


def _check_actions(trace, case, expected_actions, actor_ids):
    """Bind the measured prefix to the two sessions and fixed action tables."""
    if (set(actor_ids) != set(expected_actions) or None in actor_ids.values()
            or len(set(actor_ids.values())) != 2):
        raise ValueError("The experiment did not establish two distinct role sessions")
    with trace.open("rb") as stream:
        header = stream.readline(_MAX_TRACE_ROW_BYTES + 1)
        if len(header) > _MAX_TRACE_ROW_BYTES or not header.endswith(b"\n"):
            raise ValueError("The trace does not contain a complete experiment manifest")
        manifest = json.loads(header)
        if not isinstance(manifest, dict) or manifest.get("live_start") != {
            "config": case["live_start"], "sha256": case["live_start_sha256"],
        }:
            raise ValueError("The room did not record the declared seeded starting poses")
        for tick in range(1, case["horizon_ticks"] + 1):
            raw = stream.readline(_MAX_TRACE_ROW_BYTES + 1)
            if not raw or len(raw) > _MAX_TRACE_ROW_BYTES or not raw.endswith(b"\n"):
                raise ValueError("The trace does not contain the exact experiment horizon")
            frame = json.loads(raw)
            applied = frame.get("applied") if isinstance(frame, dict) else None
            if (type(applied) is not dict or frame.get("tick") != tick
                    or set(applied) != set(actor_ids.values())):
                raise ValueError("The trace does not establish both experiment sessions at each tick")
            for role, actor in actor_ids.items():
                row = applied[actor]
                if (not isinstance(row, dict) or row.get("role") != role
                        or row.get("mode") != "policy"
                        or row.get("source") not in ({"command"} if tick == 1 else {"hold", "command"})
                        or row.get("action") != expected_actions[role]):
                    raise ValueError("Applied actions do not match the declared controller design")


def _verified_run(run_dir, case, variant, actor_ids):
    trace, receipt, termination = (run_dir / name for name in
                                    ("trace.jsonl", "receipt.json", "termination.json"))
    receipt_sha256, termination_sha256 = _digest_file(receipt), _digest_file(termination)
    end = verify_termination(trace, receipt, termination)
    if (end["status"] != "matches_local_termination" or end["reason"] != "graceful_stop"
            or end["stage"] != "started" or end["last_tick"] < case["horizon_ticks"]):
        raise ValueError("Strict trial was interrupted or did not reach the experiment horizon")
    _check_actions(trace, case, _actions(variant), actor_ids)
    metrics = score_crossing(trace, case)
    if (metrics["ticks"] != case["horizon_ticks"]
            or _digest_file(trace, max_bytes=64 * 1024 * 1024) != end["trace_sha256"]
            or _digest_file(receipt) != receipt_sha256 or _digest_file(termination) != termination_sha256):
        raise ValueError("Experiment evidence changed or did not match the declared horizon")
    return {
        "trace_sha256": end["trace_sha256"],
        "receipt_sha256": receipt_sha256,
        "termination_sha256": termination_sha256,
        "recorded_ticks": end["last_tick"],
        "scored_ticks": case["horizon_ticks"],
        "termination_reason": end["reason"],
        "metrics": metrics,
    }


def crossing_experiment(output, *, seed=0):
    """Produce fixed-design comparison artifacts only after both runs verify."""
    if os.name != "posix":
        raise ValueError("Crossing experiment requires POSIX clean-stop semantics")
    case = crossing_case(seed)
    output = Path(output).absolute()
    _private_dir(output)
    config_path = output / "live-start.json"
    _write_json(config_path, case["live_start"])
    config_file_digest = _digest_file(config_path)
    interrupted = []

    def request_stop(signum, _frame):
        if not interrupted:
            interrupted.append(signum)

    previous = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM)}
    for s in previous:
        signal.signal(s, request_stop)
    try:
        results = {}
        for variant in _CAR_ACTIONS:
            if interrupted:
                raise RuntimeError("Crossing experiment stopped by signal")
            run_dir = output / variant
            _private_dir(run_dir)
            actor_ids = _record_pair(run_dir, config_path, case, variant, interrupted)
            results[variant] = _verified_run(run_dir, case, variant, actor_ids)
        if interrupted:
            raise RuntimeError("Crossing experiment stopped by signal")
        if _digest_file(config_path) != config_file_digest:
            raise ValueError("Declared starting pose file changed during the experiment")
        design = {
            "seed": case["seed"],
            "horizon_ticks": case["horizon_ticks"],
            "live_start_sha256": case["live_start_sha256"],
            "live_start_file_sha256": config_file_digest,
            "walker": {"design": _WALKER_NAME, "constant_action": _WALKER_ACTION},
        }
        manifests = {}
        for variant, counterpart in (("brake", "proceed"), ("proceed", "brake")):
            manifest = output / variant / "run.json"
            _write_json(manifest, {
                "schema": "opg.crossing-experiment-run.v1",
                **design,
                "variant": variant,
                "car_constant_action": _CAR_ACTIONS[variant],
                "counterpart": {"variant": counterpart,
                                "trace_sha256": results[counterpart]["trace_sha256"]},
                **results[variant],
                "controller_identity": "not_authenticated_by_editable_artifacts",
            })
            manifests[variant] = {"path": f"{variant}/run.json", "sha256": _digest_file(manifest)}
        report = {
            "schema": "opg.crossing-experiment.v1",
            "status": "matched_local_scripted_comparison",
            **design,
            "runs": manifests,
            "proceed_minus_brake_car_progress_m": (
                results["proceed"]["metrics"]["car_progress_m"]
                - results["brake"]["metrics"]["car_progress_m"]
            ),
            "scope": "scripted kinematic simulator; not human evidence or a road safety claim",
        }
        _write_json(output / "crossing-experiment.json", report)
        return report
    finally:
        for s, handler in previous.items():
            signal.signal(s, handler)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new private local experiment directory")
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    try:
        report = crossing_experiment(args.output, seed=args.seed)
    except (OSError, ValueError, RuntimeError, LiveClientError, subprocess.SubprocessError) as exc:
        parser.exit(1, f"Crossing experiment: {exc}\n")
    delta = report["proceed_minus_brake_car_progress_m"]
    print(f"Saved a matched local scripted comparison. Car progress difference: {delta:+.3f} m.")


if __name__ == "__main__":
    main()
