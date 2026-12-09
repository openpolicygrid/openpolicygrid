"""Freeze two declarative car policies for one seeded local crossing comparison."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import stat

from .crossing_case import crossing_case
from .live_rule_adapter import LIVE_RULE_VERSION, compile_live_rule
from .policy_spec import MAX_SPEC_BYTES, load_spec, normalize_spec
from .receipt import ReceiptError, _create_exclusive, _record


SCHEMA = "opg.crossing-policy-plan.v1"
MAX_PLAN_BYTES = 2 * MAX_SPEC_BYTES + 4096
_FIELDS = {"schema", "case", "policy_adapter", "walker", "variants", "plan_sha256"}
_VARIANTS = ("baseline", "candidate")
_WALKER_DESIGN = "constant-forward-walker-v1"


def _canonical(value):
    try:
        return json.dumps(value, sort_keys=True, ensure_ascii=True, allow_nan=False,
                          separators=(",", ":")).encode("ascii")
    except (TypeError, ValueError, RecursionError, OverflowError):
        raise ValueError("Crossing policy plan contains invalid JSON values.") from None


def _exact(value, fields, message):
    if type(value) is not dict or value.keys() != fields:
        raise ValueError(message)


def _variant(spec):
    normalized = normalize_spec(spec, expected_role="car")
    # Offline-only fields can be valid rule specs, but not valid live plans.
    adapter = compile_live_rule(normalized, "car")
    return {"spec": normalized, "spec_sha256": adapter.spec_sha256}


def make_crossing_policy_plan(seed, baseline_spec, candidate_spec):
    """Copy and bind a seeded start, fixed walker, and two live-compatible rules."""
    case = crossing_case(seed)
    variants = {"baseline": _variant(baseline_spec), "candidate": _variant(candidate_spec)}
    if variants["baseline"]["spec_sha256"] == variants["candidate"]["spec_sha256"]:
        raise ValueError("Baseline and candidate must be distinct normalized car specs.")
    design = {
        "schema": SCHEMA,
        "case": case,
        "policy_adapter": LIVE_RULE_VERSION,
        "walker": {"design": _WALKER_DESIGN, "constant_action": {"dx": 0, "dy": 1, "speed": 1.4}},
        "variants": variants,
    }
    return {**design, "plan_sha256": hashlib.sha256(_canonical(design)).hexdigest()}


def validate_crossing_policy_plan(plan):
    """Rebuild trusted canonical data; no paths or arbitrary programs are used."""
    _exact(plan, _FIELDS, "Invalid crossing policy plan fields.")
    _exact(plan["case"], {"seed", "live_start", "horizon_ticks", "live_start_sha256"},
           "Invalid crossing case fields.")
    variants = plan["variants"]
    _exact(variants, set(_VARIANTS), "Expected baseline and candidate variants.")
    for key in _VARIANTS:
        _exact(variants[key], {"spec", "spec_sha256"}, "Invalid crossing policy variant fields.")
    rebuilt = make_crossing_policy_plan(plan["case"]["seed"], *(variants[key]["spec"] for key in _VARIANTS))
    # Compare the rebuilt design, not just its editable hash. Using canonical
    # JSON preserves type distinctions such as false vs 0 in the fixed design.
    supplied = {**plan, "variants": {
        key: {"spec": rebuilt["variants"][key]["spec"], "spec_sha256": variants[key]["spec_sha256"]}
        for key in _VARIANTS
    }}
    if _canonical(supplied) != _canonical(rebuilt):
        raise ValueError("Crossing policy design or hash does not match its canonical values.")
    return rebuilt


def _open_regular(path):
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
    flags |= getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("Crossing policy inputs must be regular files.")
        return os.fdopen(fd, "rb")
    except BaseException:
        os.close(fd)
        raise


def load_crossing_policy_plan(path):
    """Read one bounded, duplicate-key-free and fully verified JSON document."""
    with _open_regular(path) as stream:
        raw = stream.read(MAX_PLAN_BYTES + 1)
    if len(raw) > MAX_PLAN_BYTES:
        raise ValueError("Crossing policy plan exceeds its size limit.")
    try:
        plan = _record(raw.decode("utf-8"))
    except (ValueError, RecursionError):
        raise ValueError("Malformed crossing policy plan JSON.") from None
    return validate_crossing_policy_plan(plan)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="new local JSON plan filename")
    parser.add_argument("--seed", type=int, required=True, help="unsigned 32-bit crossing seed")
    parser.add_argument("--baseline", type=Path, required=True, help="local baseline car rule JSON")
    parser.add_argument("--candidate", type=Path, required=True, help="local candidate car rule JSON")
    args = parser.parse_args(argv)
    try:
        with _open_regular(args.baseline) as stream:
            baseline = load_spec(stream)
        with _open_regular(args.candidate) as stream:
            candidate = load_spec(stream)
        plan = make_crossing_policy_plan(args.seed, baseline, candidate)
        payload = (json.dumps(plan, sort_keys=True, indent=2, allow_nan=False) + "\n").encode("utf-8")
        if len(payload) > MAX_PLAN_BYTES:
            raise ValueError("Crossing policy plan exceeds its size limit.")
        try:
            _create_exclusive(args.output, payload)
        except ReceiptError:
            raise ValueError("Could not publish the plan at a new output path.") from None
    except OSError:
        parser.exit(2, "Crossing policy plan: could not read a local policy input.\n")
    except ValueError as exc:
        parser.exit(2, f"Crossing policy plan: {exc}\n")
    print("Saved a frozen local crossing policy plan.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
