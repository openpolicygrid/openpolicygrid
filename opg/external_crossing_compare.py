"""Compare two externally controlled local crossing arms without running policies."""
import argparse
import hashlib
import io
import json
import math
import os
from pathlib import Path
import tempfile

from .crossing_case import score_crossing
from .crossing_policy_run import _expected_obs
from .engine import ROAD, ToyEngine
from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .external_crossing_arm import _verified_commands
from .external_crossing_plan import (
    MAX_PLAN_BYTES, _canonical, load_external_crossing_plan, validate_external_crossing_plan,
)
from .live_start import MAX_BYTES as MAX_START_BYTES, load_live_start
from .receipt import _record
from .scenario import ROLES
from .server import validate
from .termination_verify import verify_termination


SCHEMA = "opg.external-crossing-comparison.v1"
STATUS = "verified_local_external_crossing_comparison"
_EVIDENCE_SCOPE = "rechecked_recorded_trace_internal_consistency_not_independent_runtime_journal"
_IDENTITY = "declared_label_not_authenticated"
_ARM_SCOPE = "scripted kinematic simulation; not human or real-world safety evidence"
_FILES = {
    "plan.json": MAX_PLAN_BYTES,
    "live-start.json": MAX_START_BYTES,
    "trace.jsonl": 64 * 1024 * 1024,
    "receipt.json": 4096,
    "termination.json": 4096,
    "external-crossing-arm.json": 16 * 1024,
}
_MAX_PREFIX_ROW_BYTES = 64 * 1024
_POSE_KEYS = {"role", "x", "y", "yaw", "speed"}


def _json_object(raw):
    try:
        return _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed external crossing evidence JSON.") from None


def _snapshot(directory):
    """Read known artifacts through a stable directory, without resolving manifest paths."""
    fd = _open_directory(directory)
    try:
        before = _identity(os.fstat(fd))
        rows = {name: _read_file(fd, name, limit, keep=True) for name, limit in _FILES.items()}
        if (before != _identity(os.fstat(fd)) or any(
                signature != _identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
                for name, (_, signature) in rows.items())):
            raise ValueError("External arm directory changed while being read.")
        return before[:2], {name: content for name, (content, _) in rows.items()}
    finally:
        os.close(fd)


def _typed_pose(pose):
    return (type(pose) is dict and pose.keys() == _POSE_KEYS and pose["role"] in ROLES
            and all(type(pose[k]) in (int, float) and -1e6 <= pose[k] <= 1e6
                    for k in _POSE_KEYS - {"role"}))


def _typed_road(road):
    return (type(road) is dict and road == ROAD
            and all(type(value) in (int, float) for value in road.values()))


def _typed_observation(observation, tick):
    return (type(observation) is dict and observation.keys() == {"tick", "ego", "nearby", "road"}
            and type(observation["tick"]) is int and observation["tick"] == tick
            and _typed_pose(observation["ego"]) and type(observation["nearby"]) is list
            and len(observation["nearby"]) <= 1 and all(map(_typed_pose, observation["nearby"]))
            and _typed_road(observation["road"]))


def _read_prefix_row(stream):
    raw = stream.readline(_MAX_PREFIX_ROW_BYTES + 1)
    if len(raw) > _MAX_PREFIX_ROW_BYTES or not raw.endswith(b"\n"):
        raise ValueError("Incomplete or oversized external crossing trace prefix.")
    return _json_object(raw)


def _recorded_commands(raw, case):
    """Construct replay inputs from the artifact, not a separate runtime journal."""
    stream = io.BytesIO(raw)
    if not _typed_road(_read_prefix_row(stream).get("road")):
        raise ValueError("External crossing trace has mismatched road geometry.")
    ids = None
    submitted = {role: {} for role in ROLES}
    for tick in range(1, case["horizon_ticks"] + 1):
        row = _read_prefix_row(stream)
        if not _typed_road(row.get("road")):
            raise ValueError("External crossing trace has mismatched road geometry.")
        applied = row.get("applied")
        if type(row.get("tick")) is not int or row["tick"] != tick or type(applied) is not dict:
            raise ValueError("External crossing trace lacks contiguous command records.")
        if tick == 1:
            ids = {}
            for ident, entry in applied.items():
                if (not ident or type(entry) is not dict or entry.get("role") not in ROLES
                        or entry["role"] in ids):
                    raise ValueError("External crossing requires two distinct paired actors.")
                ids[entry["role"]] = ident
            if ids.keys() != set(ROLES):
                raise ValueError("External crossing requires two distinct paired actors.")
            initial = ToyEngine(live_start=case["live_start"])
            try:
                for role in ROLES:
                    initial.spawn(ids[role], role)
                staging = {role: _expected_obs(initial, role, 0) for role in ROLES}
            finally:
                initial.close()
        if applied.keys() != set(ids.values()):
            raise ValueError("External crossing trace changed paired actors in the measured prefix.")
        for role, ident in ids.items():
            entry = applied[ident]
            if (type(entry) is not dict or entry.get("source") != "command"
                    or entry.get("role") != role or entry.get("mode") != "policy"
                    or type(entry.get("accepted_after_tick")) is not int
                    or entry["accepted_after_tick"] != tick - 1):
                raise ValueError("Both seats must have fresh commands at every scored tick.")
            action = entry.get("action")
            normalized = validate(role, action)
            if any(not math.isclose(action[key], value, rel_tol=0., abs_tol=1e-12)
                   for key, value in normalized.items()):
                raise ValueError("Malformed applied command in external crossing trace.")
            if tick == 1:
                if "issued_observation" in entry or "source_observation_tick" in entry:
                    raise ValueError("First-tick actions must be recorded as paired staging commands.")
                observation = staging[role]
            else:
                observation = entry.get("issued_observation")
                source = entry.get("source_observation_tick")
                if type(source) is not int or source != tick - 1 or not _typed_observation(observation, source):
                    raise ValueError("Expected a scoped prior-tick observation for each recorded command.")
            submitted[role][tick] = observation, action
    return ids, submitted


def _verify_arm(artifacts, plan, arm, directory):
    found_plan = validate_external_crossing_plan(_json_object(artifacts["plan.json"]))
    if _canonical(found_plan) != _canonical(plan):
        raise ValueError("External crossing arm does not match the supplied frozen plan.")
    case = plan["case"]
    config = load_live_start(io.BytesIO(artifacts["live-start.json"]))
    if _canonical(config) != _canonical(case["live_start"]):
        raise ValueError("External crossing arm setup does not match the frozen start.")
    declared = _json_object(artifacts["external-crossing-arm.json"])
    digests = {name: hashlib.sha256(content).hexdigest() for name, content in artifacts.items()}
    names = ("trace.jsonl", "receipt.json", "termination.json")
    trace, receipt, termination = (directory / name for name in names)
    # The existing verifiers accept paths. Give them private snapshots only;
    # never reopen original inputs or anything named inside a report.
    for name, path in zip(names, (trace, receipt, termination), strict=True):
        path.write_bytes(artifacts[name])
    end = verify_termination(trace, receipt, termination)
    horizon = case["horizon_ticks"]
    if (end["stage"] != "started" or end["reason"] != "graceful_stop" or end["last_tick"] < horizon
            or end["trace_sha256"] != digests["trace.jsonl"]):
        raise ValueError("External crossing arm was interrupted or is incomplete.")
    journal = _recorded_commands(artifacts["trace.jsonl"], case)
    transitions = _verified_commands(trace, plan, journal)
    metrics = score_crossing(trace, case)
    label = plan["variants"][arm]
    expected = {
        "schema": "opg.external-crossing-arm.v1",
        "status": "verified_local_external_crossing_arm",
        "arm": arm, "declared_label": label, "role": plan["role"],
        "seed": case["seed"], "horizon_ticks": horizon,
        "plan_sha256": plan["plan_sha256"], "plan_file_sha256": digests["plan.json"],
        "live_start_sha256": case["live_start_sha256"],
        "live_start_file_sha256": digests["live-start.json"], "counterpart": plan["counterpart"],
        "wire_schema": plan["wire_schema"], "action_evidence": plan["action_evidence"],
        "controller_identity": _IDENTITY, "scope": _ARM_SCOPE,
        "trace_sha256": digests["trace.jsonl"], "receipt_sha256": digests["receipt.json"],
        "termination_sha256": digests["termination.json"], "termination_reason": end["reason"],
        "recorded_ticks": end["last_tick"], "scored_ticks": horizon,
        "fresh_command_ticks": {role: horizon for role in ROLES},
        "external_action_changes": transitions, "metrics": metrics,
    }
    if _canonical(declared) != _canonical(expected):
        raise ValueError("External crossing arm report does not match its arm, design or replayed evidence.")
    return {"declared_label": label, "trace_sha256": digests["trace.jsonl"],
            "arm_report_sha256": digests["external-crossing-arm.json"], "recorded_ticks": end["last_tick"],
            "external_action_changes": transitions, "metrics": metrics}


def compare_external_crossing(plan_path, baseline_dir, candidate_dir):
    """Return verified prefix metrics, not identification of either controller."""
    plan = load_external_crossing_plan(plan_path)
    arms = {}
    identities = set()
    for arm, directory in (("baseline", baseline_dir), ("candidate", candidate_dir)):
        try:
            identity, artifacts = _snapshot(directory)
        except _Problem as exc:
            if exc.unavailable:
                raise OSError("Could not read local external crossing evidence.") from None
            raise ValueError("Unsafe, missing, or oversized external crossing artifact.") from None
        if identity in identities:
            raise ValueError("Baseline and candidate must be distinct arm directories.")
        identities.add(identity)
        if arms and hashlib.sha256(artifacts["trace.jsonl"]).hexdigest() == arms["baseline"]["trace_sha256"]:
            raise ValueError("Baseline and candidate must have distinct trace bytes.")
        with tempfile.TemporaryDirectory(prefix="opg-crossing-compare-") as work:
            arms[arm] = _verify_arm(artifacts, plan, arm, Path(work))
        del artifacts
    baseline, candidate = arms["baseline"], arms["candidate"]
    deltas = {
        key: candidate["metrics"][key] - baseline["metrics"][key]
        for key in ("min_center_distance_m", "car_progress_m", "walker_progress_m")
    }
    deltas["external_action_changes"] = candidate["external_action_changes"] - baseline["external_action_changes"]
    return {
        "schema": SCHEMA, "status": STATUS, "plan_sha256": plan["plan_sha256"], "role": plan["role"],
        "seed": plan["case"]["seed"], "horizon_ticks": plan["case"]["horizon_ticks"],
        "arms": arms, "candidate_minus_baseline": deltas,
        "evidence_scope": _EVIDENCE_SCOPE, "controller_identity": _IDENTITY,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Checks unsigned local artifacts, not controller identity, independent journals, or road safety."))
    parser.add_argument("plan")
    parser.add_argument("baseline_dir")
    parser.add_argument("candidate_dir")
    args = parser.parse_args(argv)
    try:
        report = compare_external_crossing(args.plan, args.baseline_dir, args.candidate_dir)
    except ValueError as exc:
        print(json.dumps({"schema": SCHEMA, "status": "invalid", "error": str(exc)}))
        return 1
    except OSError:
        print(json.dumps({"schema": SCHEMA, "status": "unavailable", "error": "Could not read local evidence."}))
        return 2
    print(json.dumps(report, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
