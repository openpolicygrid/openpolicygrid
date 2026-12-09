"""Write one built-in illustrative policy seat spec without starting a room."""
import argparse
import json
from pathlib import Path

from .live_rule_adapter import compile_live_rule
from .policy_spec import normalize_spec
from .practice import _EXAMPLE_PEERS
from .receipt import ReceiptError, _create_exclusive


def write_preview_seat_spec(role, output):
    """Publish a validated example for the named policy role to a new file."""
    if type(role) is not str or role not in _EXAMPLE_PEERS:
        raise ValueError("Choose car or walker as the generated policy role.")
    spec = normalize_spec(_EXAMPLE_PEERS[role], expected_role=role)
    # Validate against the live adapter as well as the general declarative schema.
    compiled = compile_live_rule(spec, role)
    payload = (json.dumps(spec, indent=2, sort_keys=True, allow_nan=False) + "\n").encode("utf-8")
    try:
        _create_exclusive(Path(output), payload)
    except ReceiptError:
        raise ValueError("Could not write a new preview seat spec; use a new local filename.") from None
    return compiled.spec_sha256


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, epilog=(
        "The named role is the policy seat, not the manual seat. The example "
        "is illustrative, not trained or safety-validated. No controller is started."))
    parser.add_argument("role", choices=("car", "walker"), help="role of the generated policy spec")
    parser.add_argument("output", type=Path, help="new local rule-spec JSON file")
    args = parser.parse_args(argv)
    try:
        write_preview_seat_spec(args.role, args.output)
    except (OSError, ValueError) as exc:
        parser.exit(2, f"Preview seat spec: {exc}\n")
    print(f"Saved the illustrative {args.role} rule spec. Review it before using live-rule.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
