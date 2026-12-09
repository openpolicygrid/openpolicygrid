"""Check a local paired-reference bundle without rerunning its experiment."""

import argparse
from dataclasses import dataclass
import hashlib
import io
import json
import os
import re

from . import capture_study, encounter_plan, encounter_study, evaluate, receipt
from .capture_resolve import load_ticket, resolve_capture
from .encounter import _digest
from .evidence_verify import (
    _Problem, _bad_constant, _identity, _open_directory, _read_file, _unique_object,
)
from .scenario import BACKEND
from .trial_audit import audit_trial

SCHEMA = "opg.paired-reference.v1"
_REQUIRED = {
    "trace.jsonl": 16 * 1024 * 1024,
    "receipt.json": 4096,
    "capture-ticket.json": 4096,
    "trial-audit.json": 16 * 1024,
    "capture-study.json": 256 * 1024,
}
_DIGEST = re.compile(r"[0-9a-f]{64}")


@dataclass(frozen=True)
class VerifiedPairedInput:
    """Immutable inputs obtained from the same reads that passed verification."""

    trace: bytes
    trace_sha256: str
    plan_json: bytes
    tick: int


def _is_hash(value):
    return isinstance(value, str) and _DIGEST.fullmatch(value) is not None


def _object(raw):
    result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_object, parse_constant=_bad_constant)
    if not isinstance(result, dict):
        raise ValueError("Artifact must be an object")
    return result


def _manifest(raw):
    value = _object(raw)
    if set(value) != {"schema", "files"} or value["schema"] != SCHEMA:
        raise ValueError("Unsupported manifest")
    files = value["files"]
    if (not isinstance(files, dict) or files.keys() != _REQUIRED.keys()
            or not all(_is_hash(digest) for digest in files.values())):
        raise ValueError("Invalid file declarations")
    return files


def _same_json(left, right):
    # Canonical re-encoding also distinguishes an integer from a JSON boolean.
    return _digest(left) == _digest(right)


def _check_study(study, ticket, trace, trace_sha256):
    if (set(study) != {"schema", "ticket", "trace_sha256", "scenario_sha256", "plan_sha256", "study"}
            or study["schema"] != capture_study.SCHEMA
            or not _same_json(study["ticket"], ticket) or study["trace_sha256"] != trace_sha256):
        raise ValueError("Study does not bind the expected capture")
    report = study["study"]
    if (not isinstance(report, dict) or report.get("schema") != encounter_study.SCHEMA
            or report.get("runner") != evaluate.RUNNER_VERSION or report.get("backend") != BACKEND
            or report.get("physics_contact") != "unavailable"
            or report.get("inference_scope") != "descriptive_selected_ticks_from_one_recording_not_independent_trials"):
        raise ValueError("Unexpected study schema or scope")
    plan = report["plan"]
    if not isinstance(plan, dict) or plan.get("schema") != encounter_plan.SCHEMA:
        raise ValueError("Unexpected plan schema")
    encounter_plan.validate_plan(plan)
    resolved = resolve_capture(io.BytesIO(trace), ticket, seed=plan["seed"], ticks=plan["horizon_ticks"])
    case = {"tick": ticket["tick"], "scenario_sha256": resolved["scenario_sha256"]}
    if (plan["trace_sha256"] != trace_sha256 or resolved["trace_sha256"] != trace_sha256
            or plan["cases"] != [case] or study["scenario_sha256"] != case["scenario_sha256"]
            or study["plan_sha256"] != _digest(plan) or report.get("plan_sha256") != study["plan_sha256"]):
        raise ValueError("Study plan does not bind the expected scenario")
    pairs = report["pairs"]
    if not isinstance(pairs, list) or len(pairs) != 1 or not isinstance(pairs[0], dict):
        raise ValueError("Unexpected pair count")
    pair = pairs[0]
    role = plan["role"]
    counterpart = "walker" if role == "car" else "car"
    config = {
        "runner": evaluate.RUNNER_VERSION,
        "scenario_sha256": case["scenario_sha256"],
        "policies": {f"baseline_{role}": plan["baseline"],
                     f"candidate_{role}": plan["candidate"], counterpart: plan["fixed"]},
    }
    if (type(pair.get("tick")) is not int or pair["tick"] != case["tick"]
            or pair.get("scenario_sha256") != case["scenario_sha256"]
            or pair.get("comparison_config_sha256") != _digest(config)
            or not _is_hash(pair.get("comparison_result_sha256"))):
        raise ValueError("Study pair does not bind the expected comparison")
    return plan


def load_verified_paired_input(directory):
    """Read and verify a bundle; return frozen bytes for follow-on studies."""
    fd = _open_directory(directory)
    try:
        names = set(_REQUIRED) | {"manifest.json"}
        identity = _identity(os.fstat(fd))
        # Do not enumerate an unbounded input directory.
        def entries_match():
            with os.scandir(fd) as entries:
                return _matches(entries, names)

        if not entries_match():
            raise _Problem("unexpected_entries")
        content, signatures = {}, {}
        raw, signatures["manifest.json"] = _read_file(fd, "manifest.json", 4096, keep=True)
        declared = _manifest(raw)
        for name, limit in _REQUIRED.items():
            data, signatures[name] = _read_file(fd, name, limit, keep=True)
            if hashlib.sha256(data).hexdigest() != declared[name]:
                raise _Problem("artifact_hash_mismatch")
            content[name] = data
        trace = content["trace.jsonl"]
        audited = audit_trial(io.BytesIO(trace))
        if (audited["status"] != "paired_start_recorded"
                or audited["trace_sha256"] != declared["trace.jsonl"]):
            raise _Problem("trial_start_not_established")
        expected_receipt = {"receipt_schema": receipt.SCHEMA, "kind": receipt.KIND,
                            "trace_sha256": declared["trace.jsonl"], "ticks": audited["frame_rows"]}
        if not _same_json(_object(content["receipt.json"]), expected_receipt):
            raise _Problem("receipt_mismatch")
        saved_audit = _object(content["trial-audit.json"])
        audited["receipt_status"] = "matches_local_clean_stop"
        if not _same_json(saved_audit, audited):
            raise _Problem("trial_audit_mismatch")
        ticket = load_ticket(io.BytesIO(content["capture-ticket.json"]))
        plan = _check_study(_object(content["capture-study.json"]), ticket, trace, declared["trace.jsonl"])
        if (not entries_match() or identity != _identity(os.fstat(fd))
                or any(_identity(os.stat(n, dir_fd=fd, follow_symlinks=False)) != s
                       for n, s in signatures.items())):
            raise _Problem("bundle_changed")
        current = _open_directory(directory)
        try:
            if _identity(os.fstat(current)) != identity:
                raise _Problem("bundle_changed")
        finally:
            os.close(current)
        plan_json = json.dumps(plan, sort_keys=True, allow_nan=False).encode("utf-8")
        return VerifiedPairedInput(trace, declared["trace.jsonl"], plan_json, ticket["tick"])
    finally:
        os.close(fd)


def _matches(entries, names):
    seen = set()
    for entry in entries:
        if entry.name not in names:
            return False
        seen.add(entry.name)
    return seen == names


def verify_paired_reference(directory):
    """Return sanitized integrity findings for an exact local bundle."""
    result = {"schema": "opg.paired-verify.v1", "status": "invalid",
              "authenticity": "not_verified", "policy_outcomes": "not_recomputed",
              "physical_behavior": "not_verified", "browser_input": "not_verified"}
    try:
        evidence = load_verified_paired_input(directory)
    except _Problem as exc:
        result.update(reason=exc.code, status="unavailable" if exc.unavailable else "invalid")
    except OSError:
        result.update(reason="input_unavailable", status="unavailable")
    except (ValueError, TypeError, KeyError, RecursionError):
        result.update(reason="invalid_artifact_or_binding")
    else:
        result.update(trace_sha256=evidence.trace_sha256, tick=evidence.tick, status="verified_local_integrity")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory")
    args = parser.parse_args(argv)
    result = verify_paired_reference(args.directory)
    print(json.dumps(result, indent=2, sort_keys=True))
    return {"verified_local_integrity": 0, "invalid": 1, "unavailable": 2}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
