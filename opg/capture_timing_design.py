"""Freeze a bounded cohort timing-sensitivity design from verified local captures."""
import argparse
from itertools import islice
import json
import os
from pathlib import Path

from .captured_policy_case import STATUS as VERIFIED_CASE, verify_captured_policy_case
from .encounter import _digest
from .evaluate import (CAR_POLICIES, MAX_TIMING_DELAY_TICKS, RUNNER_VERSION, TimingDelay,
                       WALKER_POLICIES)
from .evidence_verify import _Problem, _open_directory, _read_file
from .receipt import ReceiptError, _create_exclusive, _is_digest, _record
from .scenario import MAX_TICKS, ROLES


SCHEMA = "opg.capture-timing-design.v1"
MIN_CASES, MAX_CASES = 2, 12
MAX_RUN_STEPS = 128_000
MAX_DESIGN_BYTES = 16 * 1024
_CASE_FIELDS = {"case_sha256", "trace_sha256", "scenario_sha256", "seed", "capture_tick"}
_FIELDS = {"schema", "runner", "role", "baseline", "candidate", "fixed", "delay_role",
           "actuation_delays_ticks", "horizon_ticks", "case_count", "planned_steps", "cases", "design_sha256"}


def _bounded(values, minimum, maximum, message):
    if isinstance(values, (str, bytes, os.PathLike)):
        raise ValueError(message)
    try:
        values = list(islice(values, maximum + 1))
    except TypeError:
        raise ValueError(message) from None
    if not minimum <= len(values) <= maximum:
        raise ValueError(message)
    return values


def _policies(role, baseline, candidate, fixed):
    if type(role) is not str or role not in ROLES:
        raise ValueError("Choose car or walker as the target role.")
    target, opposite, delay_role = ((CAR_POLICIES, WALKER_POLICIES, "walker") if role == "car"
                                    else (WALKER_POLICIES, CAR_POLICIES, "car"))
    if (type(baseline) is not str or baseline not in target
            or type(candidate) is not str or candidate not in target or baseline == candidate):
        raise ValueError("Choose two distinct bundled policies for the target role.")
    if type(fixed) is not str or fixed not in opposite:
        raise ValueError("Choose one bundled policy for the opposite role.")
    return delay_role


def _delays(delay_role, values):
    values = _bounded(values, 2, MAX_TIMING_DELAY_TICKS + 1,
                      f"Provide zero and at least one distinct delay up to {MAX_TIMING_DELAY_TICKS} ticks.")
    values = [TimingDelay(delay_role, actuation_ticks=value).actuation_ticks for value in values]
    if 0 not in values or len(set(values)) != len(values):
        raise ValueError("Actuation delays must be distinct and explicitly include zero.")
    return sorted(values)


def _digest_entry(case):
    if case.get("status") != VERIFIED_CASE:
        raise ValueError("Capture case did not verify.")
    # Remove return-only verifier fields. The remaining manifest binds the
    # exact source and derived artifact bytes, not the directory location.
    manifest = {key: value for key, value in case.items() if key not in ("status", "scenario", "plan")}
    return {
        "case_sha256": _digest(manifest),
        "trace_sha256": case["trace_sha256"], "scenario_sha256": case["scenario_sha256"],
        "seed": case["seed"], "capture_tick": case["capture_tick"],
    }


def _validate_entries(entries):
    past = None
    case_hashes = set()
    for entry in entries:
        if (type(entry) is not dict or entry.keys() != _CASE_FIELDS
                or not all(_is_digest(entry[key]) for key in ("case_sha256", "trace_sha256", "scenario_sha256"))
                or type(entry["seed"]) is not int or not 0 <= entry["seed"] < 2**32
                or type(entry["capture_tick"]) is not int or entry["capture_tick"] < 1):
            raise ValueError("Invalid timing design case fields.")
        trace = entry["trace_sha256"]
        if (past is not None and trace <= past) or entry["case_sha256"] in case_hashes:
            raise ValueError("Cases must have distinct case and source trace digests, sorted by trace hash.")
        case_hashes.add(entry["case_sha256"])
        past = trace


def _design(entries, horizon, *, role, baseline, candidate, fixed, delays):
    delay_role = _policies(role, baseline, candidate, fixed)
    delays = _delays(delay_role, delays)
    if not MIN_CASES <= len(entries) <= MAX_CASES:
        raise ValueError(f"Provide {MIN_CASES}..{MAX_CASES} distinct verified cases.")
    _validate_entries(entries)
    if type(horizon) is not int or not 1 <= horizon <= MAX_TICKS:
        raise ValueError("Invalid capture timing design horizon.")
    steps = 2 * len(entries) * len(delays) * horizon
    if steps > MAX_RUN_STEPS:
        raise ValueError(f"The full design exceeds the {MAX_RUN_STEPS} planned step budget.")
    plan = {
        "schema": SCHEMA, "runner": RUNNER_VERSION, "role": role, "baseline": baseline,
        "candidate": candidate, "fixed": fixed, "delay_role": delay_role,
        "actuation_delays_ticks": delays, "horizon_ticks": horizon, "case_count": len(entries),
        "planned_steps": steps, "cases": entries,
    }
    return {**plan, "design_sha256": _digest(plan)}


def _case_paths(case_dirs):
    return _bounded(case_dirs, MIN_CASES, MAX_CASES,
                    f"Provide {MIN_CASES}..{MAX_CASES} explicit capture case directories.")


def make_capture_timing_design(case_dirs, *, role, baseline, candidate, fixed, delays):
    """Verify the private cases and freeze an ordinal, path-free experiment."""
    delay_role = _policies(role, baseline, candidate, fixed)
    delays = _delays(delay_role, delays)
    paths = _case_paths(case_dirs)
    entries, horizon = [], None
    for path in paths:
        case = verify_captured_policy_case(path)
        ticks = case["horizon_ticks"]
        if case["role"] != role or (horizon is not None and ticks != horizon):
            raise ValueError("All cases must match the declared role and share one horizon.")
        horizon = ticks
        entries.append(_digest_entry(case))
    entries.sort(key=lambda entry: entry["trace_sha256"])
    return _design(entries, horizon, role=role, baseline=baseline, candidate=candidate, fixed=fixed, delays=delays)


def validate_capture_timing_design(design):
    """Rebuild a saved design before any case directories are opened."""
    if (type(design) is not dict or design.keys() != _FIELDS or design["schema"] != SCHEMA
            or type(design["cases"]) is not list or type(design["actuation_delays_ticks"]) is not list
            or type(design["case_count"]) is not int or type(design["planned_steps"]) is not int):
        raise ValueError("Invalid capture timing design schema.")
    rebuilt = _design([dict(entry) if type(entry) is dict else entry for entry in design["cases"]],
                      design["horizon_ticks"], role=design["role"], baseline=design["baseline"],
                      candidate=design["candidate"], fixed=design["fixed"], delays=design["actuation_delays_ticks"])
    if rebuilt != design:
        raise ValueError("Capture timing design fields or digest do not match canonical values.")
    return rebuilt


def load_capture_timing_design(path):
    """Read only the supplied stable, bounded regular JSON design."""
    path = Path(path)
    try:
        parent = _open_directory(path.parent)
        try:
            raw, _ = _read_file(parent, path.name, MAX_DESIGN_BYTES, keep=True)
        finally:
            os.close(parent)
    except _Problem as exc:
        if exc.unavailable:
            raise OSError("Could not access the local capture timing design.") from None
        raise ValueError("Capture timing design is missing, unsafe, or oversized.") from None
    try:
        design = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed capture timing design JSON.") from None
    return validate_capture_timing_design(design)


def resolve_capture_timing_cases(design, case_dirs):
    """Reverify exact cases and return their scenario data in frozen design order."""
    design = validate_capture_timing_design(design)
    paths = _case_paths(case_dirs)
    if len(paths) != design["case_count"]:
        raise ValueError("The supplied case count does not match the frozen design.")
    expected = {entry["trace_sha256"]: entry for entry in design["cases"]}
    received = {}
    for path in paths:
        case = verify_captured_policy_case(path)
        entry = _digest_entry(case)
        trace = entry["trace_sha256"]
        if (trace in received or expected.get(trace) != entry or case["role"] != design["role"]
                or case["horizon_ticks"] != design["horizon_ticks"]):
            raise ValueError("The supplied capture cases do not match the exact frozen design.")
        received[trace] = case
    return [received[entry["trace_sha256"]] for entry in design["cases"]]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Keeps no paths or source data in the design. Delays are simulated; no human response is inferred."))
    parser.add_argument("output", type=Path, help="new local design JSON filename")
    parser.add_argument("case_dirs", nargs="+", type=Path, help="explicit verified private capture case directories")
    parser.add_argument("--role", choices=ROLES, required=True)
    parser.add_argument("--baseline", required=True, help="bundled target-role policy")
    parser.add_argument("--candidate", required=True, help="distinct bundled target-role policy")
    parser.add_argument("--fixed", required=True, help="bundled opposite-role policy")
    parser.add_argument("--delays", nargs="+", required=True, type=int, help="opposite-role actuation delay ticks, including 0")
    args = parser.parse_args(argv)
    try:
        design = make_capture_timing_design(args.case_dirs, role=args.role, baseline=args.baseline,
                                            candidate=args.candidate, fixed=args.fixed, delays=args.delays)
        encoded = (json.dumps(design, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        try:
            _create_exclusive(args.output, encoded)
        except ReceiptError:
            raise ValueError("Could not publish the design at a new output path.") from None
    except ValueError as exc:
        parser.exit(2, f"Capture timing design: {exc}\n")
    except OSError:
        parser.exit(2, "Capture timing design: could not access local evidence.\n")
    print("Saved a frozen local capture timing design.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
