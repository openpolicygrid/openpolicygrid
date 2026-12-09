"""Build and verify a private derived-only handoff for a captured policy comparison."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

from .captured_policy_case import verify_captured_policy_case
from .captured_policy_compare import compare_captured_policies
from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .paired_pack import _publish
from .policy_compare import ARMS, _count, _delta, _metrics
from .policy_plan import plan_digest, scenario_digest, validate_plan
from .receipt import _is_digest, _record
from .scenario import Scenario


SCHEMA = "opg.captured-policy-handoff.v1"
SUMMARY_SCHEMA = "opg.captured-policy-handoff-summary.v1"
_MANIFEST = "captured-policy-handoff.json"
_SUMMARY = "comparison-summary.json"
_FILES = {"scenario.json": 16384, "plan.json": 16384, _SUMMARY: 16384, _MANIFEST: 16384}
_LIMITS = {
    "verification": "local_derived_artifact_consistency_only",
    "source": "original_capture_and_arm_files_not_included_or_rechecked_on_verify",
    "controller_identity": "declared_labels_not_authentication",
    "counterpart": "fresh_bundled_policy_not_recorded_participant_replay",
    "inference": "one_kinematic_start_not_human_or_road_safety_evidence",
    "privacy": "derived_starting_pose_can_be_sensitive",
}


def _encode(obj):
    return (json.dumps(obj, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")


def _read_object(raw):
    try:
        return _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed derived handoff JSON.") from None


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _read_bundle(directory):
    try:
        fd = _open_directory(directory)
        try:
            before = os.fstat(fd)
            if before.st_uid != os.geteuid() or stat.S_IMODE(before.st_mode) & 0o077:
                raise ValueError("Derived handoff must stay in an owner-private directory.")
            names = set()
            with os.scandir(fd) as entries:
                for item in entries:
                    if item.name not in _FILES:
                        raise ValueError("Unexpected file in derived handoff.")
                    names.add(item.name)
            if names != _FILES.keys():
                raise ValueError("Missing required file from derived handoff.")
            items = {name: _read_file(fd, name, limit, keep=True) for name, limit in _FILES.items()}
            after = os.fstat(fd)
            if (before.st_uid != after.st_uid or _identity(before) != _identity(after)
                    or any(idx != _identity(os.stat(name, dir_fd=fd, follow_symlinks=False))
                           for name, (_, idx) in items.items())):
                raise ValueError("Derived handoff files changed while being read.")
            if any(stat.S_IMODE(idx[2]) & 0o077 for _, idx in items.values()):
                raise ValueError("Derived handoff files must stay owner-private.")
            return {name: raw for name, (raw, _) in items.items()}
        finally:
            os.close(fd)
    except _Problem as exc:
        if exc.unavailable:
            raise OSError("Could not access local derived handoff.") from None
        raise ValueError("Unsafe, missing, or oversized derived handoff artifact.") from None


def _scenario_plan(scenario_data, plan):
    scenario = Scenario.from_manifest(scenario_data)
    canonical = scenario.manifest()
    validate_plan(plan)
    if (_encode(canonical) != _encode(scenario_data)
            or scenario.source_tick is None or scenario.source_tick < 1
            or plan["scenario_sha256"] != scenario_digest(scenario)
            or plan["seed"] != scenario.seed or plan["horizon_ticks"] != scenario.horizon_ticks):
        raise ValueError("Handoff plan and scenario do not bind the captured start.")
    return canonical, plan


def _summary(scenario, plan, capture, arm_hashes, arms):
    if (type(capture) is not dict
            or capture.keys() != {"source_tick", "trace_sha256", "frame_sha256", "scenario_sha256"}
            or type(capture["source_tick"]) is not int or capture["source_tick"] != scenario["source"]["tick"]
            or not _is_digest(capture["trace_sha256"]) or not _is_digest(capture["frame_sha256"])
            or capture["scenario_sha256"] != plan["scenario_sha256"]):
        raise ValueError("Handoff capture anchors do not bind the derived scenario.")
    if (type(arm_hashes) is not dict or arm_hashes.keys() != set(ARMS)
            or not all(_is_digest(value) for value in arm_hashes.values())
            or len(set(arm_hashes.values())) != len(ARMS)):
        raise ValueError("Invalid declared arm input digests.")
    if type(arms) is not dict or arms.keys() != set(ARMS):
        raise ValueError("Handoff needs two complete arms.")
    ticks, reduced = plan["horizon_ticks"], {}
    for name in ARMS:
        row = arms[name]
        if (type(row) is not dict or row.keys() != {"label", "steps", "abstentions", "metrics"}
                or row["label"] != plan["arms"][name] or type(row["steps"]) is not int or row["steps"] != ticks
                or not _count(row["abstentions"], ticks)):
            raise ValueError("Handoff arm summary does not match the plan.")
        metrics = _metrics(row["metrics"], ticks)
        clearance = metrics["minimum_signed_point_to_car_box_clearance_m"]
        # World coordinates are bounded to ±40 x and ±25 y in this engine.
        if not -100 <= clearance <= 100:
            raise ValueError("Handoff metric is outside the modeled world bounds.")
        reduced[name] = {"label": plan["arms"][name], "steps": ticks, "abstentions": row["abstentions"],
                         "metrics": metrics}
    return {
        "schema": SUMMARY_SCHEMA, "capture": capture, "plan_sha256": plan_digest(plan),
        "role": plan["role"], "seed": plan["seed"], "horizon_ticks": ticks,
        "fixed_opposite_policy": plan["fixed_opposite_policy"], "arm_file_sha256": arm_hashes,
        "arms": reduced, "candidate_minus_baseline": _delta(reduced["baseline"], reduced["candidate"]),
        "limits": dict(_LIMITS),
    }


def _manifest(files, summary):
    return {
        "schema": SCHEMA, "files": {name: _sha(raw) for name, raw in files.items()},
        "capture": summary["capture"], "plan_sha256": summary["plan_sha256"],
        "arm_file_sha256": summary["arm_file_sha256"], "limits": dict(_LIMITS),
    }


def make_captured_policy_handoff(case_dir, baseline_path, candidate_path, output):
    """Verify source case and results locally, then write only derived artifacts."""
    case = verify_captured_policy_case(case_dir)
    comparison = compare_captured_policies(case_dir, baseline_path, candidate_path)
    capture = {"source_tick": case["capture_tick"], "trace_sha256": case["trace_sha256"],
               "frame_sha256": case["frame_sha256"], "scenario_sha256": case["scenario_sha256"]}
    if (comparison["status"] != "verified_local_captured_policy_comparison"
            or comparison["capture"] != {**capture, "case_file_sha256": case["files"]}
            or comparison["plan_sha256"] != case["plan_sha256"]
            or comparison["role"] != case["role"] or comparison["seed"] != case["seed"]
            or comparison["horizon_ticks"] != case["horizon_ticks"]):
        raise ValueError("Original case changed between source and comparison verification.")
    scenario, plan = _scenario_plan(case["scenario"], case["plan"])
    validated_pair = comparison["comparison"]
    summary = _summary(scenario, plan, capture, comparison["arm_file_sha256"], validated_pair["arms"])
    if _encode(summary["candidate_minus_baseline"]) != _encode(validated_pair["candidate_minus_baseline"]):
        raise ValueError("Comparison deltas do not match the validated arms.")
    files = {"scenario.json": _encode(scenario), "plan.json": _encode(plan), _SUMMARY: _encode(summary)}
    manifest = _manifest(files, summary)
    try:
        _publish(output, {**files, _MANIFEST: _encode(manifest)})
    except _Problem as exc:
        if exc.unavailable:
            raise OSError("Could not publish the derived handoff.") from None
        raise ValueError("Choose a new owner-private local handoff directory.") from None
    return {**manifest, "status": "derived_handoff_created",
            "source_status": "original_case_and_arms_checked_locally_during_creation"}


def verify_captured_policy_handoff(directory):
    """Rebind derived bytes and summary arithmetic; original sources are absent."""
    files = _read_bundle(directory)
    manifest_bytes = files.pop(_MANIFEST)
    declared = _read_object(manifest_bytes)
    if (declared.get("schema") != SCHEMA or type(declared.get("files")) is not dict
            or declared["files"] != {name: _sha(raw) for name, raw in files.items()}):
        raise ValueError("Derived handoff file digests do not match its manifest.")
    scenario, plan = _scenario_plan(_read_object(files["scenario.json"]), _read_object(files["plan.json"]))
    existing = _read_object(files[_SUMMARY])
    summary = _summary(scenario, plan, existing.get("capture"), existing.get("arm_file_sha256"), existing.get("arms"))
    manifest = _manifest(files, summary)
    if (files[_SUMMARY] != _encode(summary) or files["scenario.json"] != _encode(scenario)
            or files["plan.json"] != _encode(plan) or manifest_bytes != _encode(manifest)):
        raise ValueError("Derived handoff summary or bindings do not match canonical values.")
    return {**manifest, "status": "verified_derived_consistency",
            "source_status": "not_rechecked_without_original_case_and_arms"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Keep the output private: even derived starting poses can be sensitive. "
        "Offline verification checks consistency only."))
    sub = parser.add_subparsers(dest="action", required=True)
    make = sub.add_parser("make", help="build a new private derived-only directory")
    for name in ("case", "baseline", "candidate", "output"):
        make.add_argument(name, type=Path)
    verify = sub.add_parser("verify", help="check derived artifact consistency after moving the directory")
    verify.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = (make_captured_policy_handoff(args.case, args.baseline, args.candidate, args.output)
                  if args.action == "make" else verify_captured_policy_handoff(args.output))
    except (ValueError, TypeError, KeyError, RecursionError, OverflowError):
        result = {"schema": SCHEMA, "status": "invalid", "reason": "derived_handoff_evidence_or_output_refused"}
        code = 1
    except OSError:
        result = {"schema": SCHEMA, "status": "unavailable", "reason": "local_io_failed"}
        code = 2
    else:
        code = 0
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
