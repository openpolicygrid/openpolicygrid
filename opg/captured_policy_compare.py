"""Compare completed offline policy arms against a verified captured start."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

from .policy_compare import _MAX_RESULT_BYTES, _reject_constant, _unique, compare_arms
from .policy_plan import plan_digest, scenario_digest
from .receipt import _file_signature

SCHEMA = "opg.captured-policy-comparison.v1"


def _read_arm(path, expected):
    """Parse and hash one bounded file snapshot; labels stay ordinal."""
    path = Path(path)
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        initial = os.fstat(stream.fileno())
        if not stat.S_ISREG(initial.st_mode):
            raise ValueError("Captured policy arm must be a regular file")
        raw = stream.read(_MAX_RESULT_BYTES + 1)
        signature = _file_signature(initial)
        if (signature != _file_signature(os.fstat(stream.fileno()))
                or signature != _file_signature(path.lstat())):
            raise ValueError("Captured policy arm changed while reading")
    if len(raw) > _MAX_RESULT_BYTES or len(raw) != initial.st_size:
        raise ValueError("Captured policy arm exceeded its size limit or was incomplete")
    try:
        arm = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique,
                         parse_constant=_reject_constant)
    except (ValueError, RecursionError):
        raise ValueError("Malformed captured policy arm JSON") from None
    if not isinstance(arm, dict) or arm.get("arm") != expected:
        raise ValueError(f"The {expected} argument does not contain the declared {expected} arm")
    return arm, hashlib.sha256(raw).hexdigest()


def compare_captured_policies(case_dir, baseline_path, candidate_path):
    from .captured_policy_case import verify_captured_policy_case

    # The case verifier returns parsed, stable, rederived artifacts; do not
    # reopen a mutable plan path and accidentally compare a different plan.
    case = verify_captured_policy_case(case_dir)
    plan = case["plan"]
    if (case["status"] != "verified_local_captured_policy_case"
            or plan_digest(plan) != case["plan_sha256"]
            or scenario_digest(case["scenario"]) != case["scenario_sha256"]
            or plan["scenario_sha256"] != case["scenario_sha256"]):
        raise ValueError("Verified case does not bind the captured scenario and comparison plan")
    baseline, baseline_sha = _read_arm(baseline_path, "baseline")
    candidate, candidate_sha = _read_arm(candidate_path, "candidate")
    comparison = compare_arms(plan, baseline, candidate)
    if (comparison["status"] != "complete" or comparison["missing_arms"]
            or comparison["plan_sha256"] != case["plan_sha256"]):
        raise ValueError("Both completed arms must bind the exact verified plan")
    return {
        "schema": SCHEMA,
        "status": "verified_local_captured_policy_comparison",
        "capture": {
            "source_tick": case["capture_tick"],
            "trace_sha256": case["trace_sha256"],
            "frame_sha256": case["frame_sha256"],
            "scenario_sha256": case["scenario_sha256"],
            "case_file_sha256": case["files"],
        },
        "plan_sha256": case["plan_sha256"],
        "role": case["role"],
        "seed": case["seed"],
        "horizon_ticks": case["horizon_ticks"],
        "fixed_opposite_policy": plan["fixed_opposite_policy"],
        "arm_file_sha256": {"baseline": baseline_sha, "candidate": candidate_sha},
        "comparison": comparison,
        "limits": {
            "capture": "recorded start only; no preservation of later live actions",
            "counterpart": "fixed bundled policy, not a live participant or replayed human",
            "controller_identity": "operator declarations in editable unsigned files",
            "scope": "one captured start, fresh kinematic outcomes, not human or road safety evidence",
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("case_dir", type=Path)
    parser.add_argument("baseline_result", type=Path)
    parser.add_argument("candidate_result", type=Path)
    args = parser.parse_args(argv)
    try:
        report = compare_captured_policies(args.case_dir, args.baseline_result, args.candidate_result)
    except (ValueError, OSError, TypeError, KeyError, RecursionError, OverflowError):
        report = {"schema": SCHEMA, "status": "invalid", "reason": "comparison_inputs_refused"}
        code = 2
    else:
        code = 0
    print(json.dumps(report, indent=2, sort_keys=True, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
