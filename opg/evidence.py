"""Package sanitized, derived reports from one local Room trace."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys

from .encounter import evaluate_encounter
from .receipt import ReceiptError, verify_receipt
from .timing import summarize
from .trace_audit import audit


class EvidenceError(ValueError):
    """Expected input, consistency, or output error with a safe message."""


class _HashedReader:
    def __init__(self, stream):
        self.stream = stream
        self.digest = hashlib.sha256()

    def readline(self):
        line = self.stream.readline()
        self.digest.update(line)
        return line

    def __iter__(self):
        return self

    def __next__(self):
        line = self.readline()
        if not line:
            raise StopIteration
        return line


def _read_again(stream, expected, inspect):
    stream.seek(0)
    reader = _HashedReader(stream)
    try:
        result = inspect(reader)
    finally:
        # Optional readers can stop early on missing evidence. Hash the rest
        # anyway so every report/omission pertains to the same bytes.
        for _ in reader:
            pass
        if reader.digest.hexdigest() != expected:
            raise EvidenceError("Trace changed while being read; close the recorder and retry.")
    return result


def _timing(records):
    result = summarize(line.decode("utf-8") for line in records)
    # The standalone timing report includes by_actor, keyed by caller-supplied
    # trace IDs. Only publish the role/mode aggregation.
    return {key: result[key] for key in (
        "timing_schema", "backend", "target_step_seconds", "ticks",
        "wall_tick_interval_ms", "by_role_mode",
    )}


def _comparison(records, role, tick):
    result = evaluate_encounter(records, role=role, tick=tick)
    paired = result["comparison"]
    fixed = "walker" if role == "car" else "car"
    response = paired[fixed + "_response"]
    # No raw trace, scenario poses, or individual actions are needed for this
    # report. Built-in labels, aggregate metrics and witness ticks suffice.
    return {
        "source": result["source"],
        "intervention_role": role,
        "runner": result["runner"],
        "policies": result["policies"],
        "scenario_sha256": result["scenario_sha256"],
        "comparison_config_sha256": result["comparison_config_sha256"],
        "comparison_result_sha256": result["comparison_result_sha256"],
        "first_intervention_action_difference_tick":
            paired[f"first_{role}_action_difference_tick"],
        "fixed_policy_response": None if response is None else {
            "role": fixed,
            "action_tick": response["action_tick"],
            "observation_tick": response["observation_tick"],
            "after_intervention_divergence": response[f"after_{role}_divergence"],
            "intervention_observations_differ": response[f"{role}_observations_differ"],
        },
        "baseline_metrics": paired["baseline"]["metrics"],
        "candidate_metrics": paired["candidate"]["metrics"],
        "candidate_minus_baseline": paired["candidate_minus_baseline"],
    }


def _bytes(report):
    return (json.dumps(report, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")


def _signature(info):
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _input_signature(path, name):
    try:
        info = path.stat()
        if stat.S_ISREG(info.st_mode):
            return _signature(info)
    except OSError:
        pass
    raise EvidenceError(f"Could not read a regular {name} file.")


def _require_stable(path, original, name, *, stream=None):
    try:
        if (_input_signature(path, name) == original and
                (stream is None or _signature(os.fstat(stream.fileno())) == original)):
            return
    except (EvidenceError, OSError):
        pass
    raise EvidenceError(f"{name.capitalize()} changed during export; use stable saved inputs.")


def _make_reports(stream, include_timing, encounter_role, tick):
    checked = audit(stream)
    if not checked["structurally_usable"]:
        raise EvidenceError("Invalid Room trace; run trace-audit for diagnostic codes.")
    digest = checked["trace_sha256"]
    files = {"trace-audit.json": _bytes(checked)}
    timing_status = "not_requested"
    encounter_status = "not_requested"
    if include_timing:
        timing_status = "timing_schema_unavailable"
        if checked["timing_schema_1_declared"]:
            try:
                summary = _read_again(stream, digest, _timing)
            except EvidenceError:
                raise
            except (ValueError, OverflowError):
                # Legacy rows may omit command provenance even if the header
                # declares timing. Missing timing does not invalidate structure.
                timing_status = "timing_rows_missing_or_invalid"
            else:
                files["timing-summary.json"] = _bytes(summary)
                timing_status = "included"
    if encounter_role is not None:
        encounter_status = "kinematic_trace_required"
        if checked["backend"] == "kinematic-dev":
            try:
                comparison = _read_again(
                    stream, digest, lambda records: _comparison(records, encounter_role, tick)
                )
            except EvidenceError:
                raise
            except (ValueError, OverflowError):
                encounter_status = "exportable_kinematic_snapshot_unavailable"
            else:
                files["encounter-comparison.json"] = _bytes(comparison)
                encounter_status = "included"
    manifest = {
        "evidence_schema": 1,
        "trace_sha256": digest,
        "backend": checked["backend"],
        "frame_rows": checked["frame_rows"],
        "structurally_usable": checked["structurally_usable"],
        "command_provenance": checked["command_provenance"],
        "contact_evidence": checked["events"]["contact_evidence"],
        "sections": {"timing_summary": timing_status, "kinematic_encounter": encounter_status},
        "evidence_gaps": {
            "recording_complete": checked["recording_complete"],
            "browser_input": "unverified",
            "human_presence": "unverified",
            "independent_policy_processes": "unverified",
            "physical_behavior": checked["physical_behavior"],
        },
        "files": {name: hashlib.sha256(content).hexdigest() for name, content in files.items()},
    }
    files["manifest.json"] = _bytes(manifest)
    return files, manifest


def _include_receipt(trace, receipt, files, manifest):
    try:
        result = verify_receipt(trace, receipt)
    except ReceiptError:
        raise EvidenceError("Could not verify the clean-stop receipt and trace.") from None
    if result["status"] != "matches_local_clean_stop":
        raise EvidenceError("Clean-stop receipt does not match the trace bytes and tick count.")
    if (result["trace_sha256"] != manifest["trace_sha256"]
            or result["ticks"] != manifest["frame_rows"]):
        raise EvidenceError("Trace changed between audit and receipt verification.")
    # Build a fresh report from fixed claims and the checked identity. Do not
    # copy the input receipt, its metadata, or arbitrary verifier fields.
    report = {
        "receipt_schema": result["receipt_schema"],
        "status": "matches_local_clean_stop",
        "trace_sha256": manifest["trace_sha256"],
        "ticks": manifest["frame_rows"],
        "sha256_matches": True,
        "ticks_match": True,
        "receipt_authenticity": "unverified_unsigned",
        "recording_completeness": "unverified",
        "sensor_completeness": "unverified",
        "physical_behavior": "unverified",
    }
    name = "clean-stop-verification.json"
    files[name] = _bytes(report)
    manifest["sections"]["clean_stop_receipt"] = "included"
    manifest["files"][name] = hashlib.sha256(files[name]).hexdigest()
    # Retain the manifest-last publication order.
    del files["manifest.json"]
    files["manifest.json"] = _bytes(manifest)


def _write_bundle(output, files, require_stable):
    require_stable()
    try:
        output.mkdir(mode=0o700)
    except FileExistsError:
        raise EvidenceError("Output already exists; choose a new directory.") from None
    created = []
    try:
        for name, content in files.items():
            path = output / name
            with path.open("xb") as handle:
                created.append(path)
                handle.write(content)
        require_stable()
    except (EvidenceError, OSError):
        # Do not remove anything except files we successfully opened for
        # creation and the new bundle directory if it is still empty.
        for path in reversed(created):
            try:
                path.unlink()
            except OSError:
                pass
        try:
            output.rmdir()
        except OSError:
            pass
        raise


def bundle(trace, output, *, include_timing=False, encounter_role=None, tick=None,
           receipt=None):
    """Write a new directory of allowlisted reports; return the safe manifest."""
    trace, output = Path(trace), Path(output)
    receipt = Path(receipt) if receipt is not None else None
    if encounter_role not in (None, "car", "walker"):
        raise EvidenceError("Encounter role must be car or walker.")
    if tick is not None and (encounter_role is None or type(tick) is not int or tick < 1):
        raise EvidenceError("--tick requires --encounter and a positive Room tick.")
    try:
        if output.exists() or output.is_symlink():
            raise EvidenceError("Output already exists; choose a new directory.")
    except OSError:
        raise EvidenceError("Could not inspect the bundle directory.") from None
    trace_signature = _input_signature(trace, "trace")
    receipt_signature = (_input_signature(receipt, "receipt")
                         if receipt is not None else None)
    try:
        with trace.open("rb") as stream:
            def require_stable():
                _require_stable(trace, trace_signature, "trace", stream=stream)
                if receipt is not None:
                    _require_stable(receipt, receipt_signature, "receipt")

            require_stable()
            files, manifest = _make_reports(stream, include_timing, encounter_role, tick)
            require_stable()
            if receipt is not None:
                _include_receipt(trace, receipt, files, manifest)
            try:
                _write_bundle(output, files, require_stable)
            except OSError:
                raise EvidenceError("Could not create the bundle directory and reports.") from None
    except OSError:
        raise EvidenceError("Could not read the Room trace.") from None
    return manifest


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="local Room JSONL file")
    parser.add_argument("output", type=Path, help="new directory for sanitized JSON reports")
    parser.add_argument("--timing", action="store_true", help="include role/mode timing when available")
    parser.add_argument("--encounter", nargs="?", const="car", choices=("car", "walker"),
                        help="include a fresh built-in comparison for this kinematic role (default car)")
    parser.add_argument("--tick", type=int, help="explicit input tick for --encounter")
    parser.add_argument("--receipt", type=Path, help="verify an unsigned local clean-stop receipt")
    args = parser.parse_args(argv)
    try:
        manifest = bundle(args.trace, args.output, include_timing=args.timing,
                          encounter_role=args.encounter, tick=args.tick, receipt=args.receipt)
    except EvidenceError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(_bytes(manifest).decode("utf-8"), end="")
    return 0


if __name__ == "__main__":
    sys.exit(main())
