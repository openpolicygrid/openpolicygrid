"""Freeze a paired crossing design for caller-owned external policy comparisons."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import stat

from .crossing_case import crossing_case
from .policy_wire import SCHEMA as WIRE_SCHEMA
from .receipt import ReceiptError, _create_exclusive, _record


SCHEMA = "opg.external-crossing-plan.v1"
ACTION_EVIDENCE = "fresh_commands_both_seats"
MAX_PLAN_BYTES = 8192
_FIELDS = {"schema", "case", "role", "counterpart", "variants", "wire_schema",
           "action_evidence", "plan_sha256"}
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}", re.ASCII)


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                          separators=(",", ":")).encode("ascii")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("External crossing plan contains invalid JSON values.") from None


def make_external_crossing_plan(seed, role, baseline_label, candidate_label):
    """Return a hashed design; labels are descriptive, not policy identifiers."""
    if type(role) is not str or role not in ("car", "walker"):
        raise ValueError("Choose car or walker as the external role.")
    if not all(type(label) is str and _LABEL.fullmatch(label)
               for label in (baseline_label, candidate_label)):
        raise ValueError("Use 1–48 ASCII letters, digits, periods, underscores or hyphens per label; "
                         "start with a letter or digit.")
    if baseline_label == candidate_label:
        raise ValueError("Baseline and candidate labels must be distinct.")
    if role == "car":
        counterpart = {"role": "walker", "action": {"dx": 0, "dy": 1, "speed": 1.4}}
    else:
        counterpart = {"role": "car", "action": {"steer": 0, "throttle": 0.65, "brake": 0}}
    design = {
        "schema": SCHEMA,
        "case": crossing_case(seed),
        "role": role,
        "counterpart": counterpart,
        "variants": {"baseline": baseline_label, "candidate": candidate_label},
        "wire_schema": WIRE_SCHEMA,
        "action_evidence": ACTION_EVIDENCE,
    }
    return {**design, "plan_sha256": hashlib.sha256(_canonical(design)).hexdigest()}


def validate_external_crossing_plan(plan):
    """Rebuild the canonical design from its seed, role and human labels."""
    if (type(plan) is not dict or plan.keys() != _FIELDS
            or type(plan["case"]) is not dict
            or plan["case"].keys() != {"seed", "live_start", "horizon_ticks", "live_start_sha256"}
            or type(plan["variants"]) is not dict or plan["variants"].keys() != {"baseline", "candidate"}):
        raise ValueError("Invalid external crossing plan fields.")
    rebuilt = make_external_crossing_plan(plan["case"]["seed"], plan["role"],
                                         plan["variants"]["baseline"], plan["variants"]["candidate"])
    if _canonical(plan) != _canonical(rebuilt):
        raise ValueError("External crossing design or hash does not match canonical values.")
    return rebuilt


def load_external_crossing_plan(path):
    """Read and verify one bounded regular JSON file without following symlinks."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError("External crossing plan must be a regular file.")
        raw = stream.read(MAX_PLAN_BYTES + 1)
    if len(raw) > MAX_PLAN_BYTES:
        raise ValueError("External crossing plan exceeds its size limit.")
    try:
        plan = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed external crossing plan JSON.") from None
    return validate_external_crossing_plan(plan)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "Both seats must provide fresh commands every scored tick. Labels do not identify "
        "executables or authenticate policy implementations."))
    parser.add_argument("output", type=Path, help="new local JSON plan filename")
    parser.add_argument("--seed", type=int, required=True, help="unsigned 32-bit crossing seed")
    parser.add_argument("--role", choices=("car", "walker"), required=True, help="external policy role")
    parser.add_argument("--baseline", required=True, help="baseline label (not a command or path)")
    parser.add_argument("--candidate", required=True, help="candidate label (not a command or path)")
    args = parser.parse_args(argv)
    try:
        plan = make_external_crossing_plan(args.seed, args.role, args.baseline, args.candidate)
        payload = (json.dumps(plan, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        try:
            _create_exclusive(args.output, payload)
        except ReceiptError:
            raise ValueError("Could not publish the plan at a new output path.") from None
    except ValueError as exc:
        parser.exit(2, f"External crossing plan: {exc}\n")
    print("Saved a frozen local external crossing plan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
