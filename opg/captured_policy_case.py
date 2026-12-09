"""Preserve a private live capture as the initial state for fresh offline policy arms."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import tempfile

from .capture_resolve import MAX_TICKET_BYTES, _resolve_capture, load_ticket
from .evidence_verify import _Problem, _identity, _open_directory, _read_file
from .paired_pack import _publish
from .policy_plan import build_plan, plan_digest, scenario_digest
from .receipt import _record
from .termination_verify import verify_termination


SCHEMA = "opg.captured-policy-case.v1"
STATUS = "verified_local_captured_policy_case"
_MANIFEST = "captured-policy-case.json"
_COUNTERPART_SCOPE = "fresh_bundled_counterpart_not_recorded_operator_replay"
_SOURCE_LIMITS = {
    "source-trace.jsonl": 64 * 1024 * 1024,
    "source-ticket.json": MAX_TICKET_BYTES,
    "source-receipt.json": 4096,
    "source-termination.json": 4096,
}
_CASE_LIMITS = {**_SOURCE_LIMITS, "scenario.json": 16384, "plan.json": 16384, _MANIFEST: 16384}
_SETTINGS = ("seed", "horizon_ticks", "role", "fixed", "baseline_label", "candidate_label")


def _json_file(value):
    return (json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _parse_object(raw):
    try:
        return _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed captured policy case JSON.") from None


def _sha(raw):
    return hashlib.sha256(raw).hexdigest()


def _translate_problem(exc):
    if exc.unavailable:
        return OSError("Could not access local captured policy evidence.")
    return ValueError("Unsafe, missing, oversized, or already-existing captured policy artifact.")


def _read_sources(paths):
    sources = {}
    for (name, limit), supplied_path in zip(_SOURCE_LIMITS.items(), paths, strict=True):
        path = Path(supplied_path)
        if not path.name or path.name in (".", ".."):
            raise ValueError("Invalid local capture input.")
        try:
            parent = _open_directory(path.parent)
            try:
                sources[name], _ = _read_file(parent, path.name, limit, keep=True)
            finally:
                os.close(parent)
        except _Problem as exc:
            raise _translate_problem(exc) from None
    return sources


def _derive(sources, *, role, fixed, baseline_label, candidate_label, seed, ticks):
    ticket = load_ticket(io.BytesIO(sources["source-ticket.json"]))
    resolution, scenario = _resolve_capture(io.BytesIO(sources["source-trace.jsonl"]), ticket,
                                             seed=seed, ticks=ticks)
    with tempfile.TemporaryDirectory(prefix="opg-captured-policy-verify-") as tmp:
        source_paths = {name: Path(tmp) / name for name in _SOURCE_LIMITS if name != "source-ticket.json"}
        for name, path in source_paths.items():
            path.write_bytes(sources[name])
        stop = verify_termination(source_paths["source-trace.jsonl"], source_paths["source-receipt.json"],
                                  source_paths["source-termination.json"])
    if (stop["stage"] != "started" or stop["reason"] != "graceful_stop"
            or stop["trace_sha256"] != resolution["trace_sha256"] or stop["last_tick"] < resolution["tick"]):
        raise ValueError("Captured source must have a started paired room with a graceful termination record.")

    plan = build_plan(role, scenario, fixed=fixed, baseline_label=baseline_label,
                      candidate_label=candidate_label)
    scenario_object = scenario.manifest()
    files = {**sources, "scenario.json": _json_file(scenario_object), "plan.json": _json_file(plan)}
    manifest = {
        "schema": SCHEMA,
        "files": {name: _sha(raw) for name, raw in files.items()},
        "capture_tick": resolution["tick"], "trace_sha256": resolution["trace_sha256"],
        "frame_sha256": resolution["frame_sha256"], "scenario_sha256": scenario_digest(scenario),
        "plan_sha256": plan_digest(plan), "seed": seed, "horizon_ticks": ticks, "role": role,
        "fixed": fixed, "baseline_label": baseline_label, "candidate_label": candidate_label,
        "counterpart_scope": _COUNTERPART_SCOPE,
    }
    if manifest["scenario_sha256"] != resolution["scenario_sha256"]:
        raise ValueError("Captured scenario semantic digest mismatch.")
    result = {**manifest, "status": STATUS, "scenario": scenario_object, "plan": plan}
    return {**files, _MANIFEST: _json_file(manifest)}, result


def make_captured_policy_case(trace_path, ticket_path, receipt_path, termination_path, output, *,
                              role, fixed, baseline_label, candidate_label, seed=0, ticks=400):
    """Validate all source evidence before creating a new owner-private case directory."""
    sources = _read_sources((trace_path, ticket_path, receipt_path, termination_path))
    files, result = _derive(sources, role=role, fixed=fixed, baseline_label=baseline_label,
                            candidate_label=candidate_label, seed=seed, ticks=ticks)
    try:
        _publish(output, files)
    except _Problem as exc:
        raise _translate_problem(exc) from None
    return result


def _read_case(directory):
    try:
        fd = _open_directory(directory)
        try:
            initial = os.fstat(fd)
            if initial.st_uid != os.geteuid() or stat.S_IMODE(initial.st_mode) & 0o077:
                raise ValueError("Captured policy case must remain in an owner-private directory.")
            with os.scandir(fd) as entries:
                found = set()
                for item in entries:
                    if item.name not in _CASE_LIMITS:
                        raise ValueError("Unexpected file in captured policy case directory.")
                    found.add(item.name)
            if found != _CASE_LIMITS.keys():
                raise ValueError("Missing file from captured policy case directory.")
            files = {name: _read_file(fd, name, limit, keep=True) for name, limit in _CASE_LIMITS.items()}
            if (_identity(os.fstat(fd)) != _identity(initial)
                    or any(_identity(os.stat(name, dir_fd=fd, follow_symlinks=False)) != identity
                           for name, (_, identity) in files.items())):
                raise ValueError("Captured policy artifacts changed while being read.")
            return {name: raw for name, (raw, _) in files.items()}
        finally:
            os.close(fd)
    except _Problem as exc:
        raise _translate_problem(exc) from None


def verify_captured_policy_case(case_dir):
    """Reverify private case bytes and return rederived scenario and plan objects."""
    saved = _read_case(case_dir)
    manifest = _parse_object(saved[_MANIFEST])
    if (manifest.get("schema") != SCHEMA or not set(_SETTINGS).issubset(manifest)
            or type(manifest.get("files")) is not dict
            or manifest["files"].keys() != (_CASE_LIMITS.keys() - {_MANIFEST})):
        raise ValueError("Unexpected captured policy case manifest schema.")
    if any(manifest["files"][name] != _sha(saved[name]) for name in manifest["files"]):
        raise ValueError("Captured policy file hashes do not match the manifest.")
    files, result = _derive({name: saved[name] for name in _SOURCE_LIMITS},
                            role=manifest["role"], fixed=manifest["fixed"],
                            baseline_label=manifest["baseline_label"], candidate_label=manifest["candidate_label"],
                            seed=manifest["seed"], ticks=manifest["horizon_ticks"])
    if any(saved[name] != files[name] for name in ("scenario.json", "plan.json", _MANIFEST)):
        raise ValueError("Captured policy provenance does not match its rederived scenario or plan.")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Keep the source trace private. This is unsigned local evidence and a fresh "
        "starting state, not a replay of the recorded operators."))
    subs = parser.add_subparsers(dest="action", required=True)
    make = subs.add_parser("make", help="verify and copy source artifacts into a new private case")
    for item in ("trace", "ticket", "receipt", "termination", "output"):
        make.add_argument(item)
    make.add_argument("--role", choices=("car", "walker"), required=True)
    make.add_argument("--fixed", required=True, help="bundled policy for the other role")
    make.add_argument("--baseline-label", required=True)
    make.add_argument("--candidate-label", required=True)
    make.add_argument("--seed", type=int, default=0)
    make.add_argument("--ticks", type=int, default=400, help="fresh offline horizon, not source duration")
    check = subs.add_parser("verify", help="rederive the plan and scenario from the private case")
    check.add_argument("case_dir")
    args = parser.parse_args(argv)
    try:
        if args.action == "make":
            result = make_captured_policy_case(args.trace, args.ticket, args.receipt, args.termination, args.output,
                                               role=args.role, fixed=args.fixed, baseline_label=args.baseline_label,
                                               candidate_label=args.candidate_label, seed=args.seed, ticks=args.ticks)
        else:
            result = verify_captured_policy_case(args.case_dir)
    except (ValueError, TypeError, RecursionError, OverflowError) as exc:
        print(json.dumps({"schema": SCHEMA, "status": "invalid", "error": str(exc)}))
        return 1
    except OSError:
        print(json.dumps({"schema": SCHEMA, "status": "unavailable", "error": "Could not read or write local evidence."}))
        return 2
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
