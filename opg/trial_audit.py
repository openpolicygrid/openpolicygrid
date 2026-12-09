"""Check structural evidence for a synchronized first simulation tick."""
import argparse
import json
import sys

from .receipt import ReceiptError, verify_receipt
from .trace_audit import _non_json_number, _pairs, audit

_ROLES = {"car", "walker"}
_PROVED = "paired_start_recorded"


def _first_tick_has_pair(row):
    if not isinstance(row, dict) or type(row.get("tick")) is not int or row["tick"] != 1:
        return False
    actors, applied = row.get("actors"), row.get("applied")
    if not isinstance(actors, list) or len(actors) != 2 or not isinstance(applied, dict):
        return False
    ids, roles = set(), set()
    for actor in actors:
        if not isinstance(actor, dict):
            return False
        ident, role = actor.get("id"), actor.get("role")
        if not isinstance(ident, str) or not ident or not isinstance(role, str) or role not in _ROLES:
            return False
        ids.add(ident)
        roles.add(role)
        action = applied.get(ident)
        if (not isinstance(action, dict) or action.get("role") != role
                or action.get("source") != "command"
                or type(action.get("accepted_after_tick")) is not int
                or action["accepted_after_tick"] != 0):
            return False
    return roles == _ROLES and len(ids) == 2 and applied.keys() == ids


def audit_trial(records):
    """Audit one pass over the exact input bytes without exposing trace content."""
    first = []
    incomplete_line = False

    def observe():
        nonlocal incomplete_line
        for raw in records:
            incomplete_line |= not raw.endswith(b"\n")
            if len(first) < 2:
                try:
                    parsed = json.loads(raw.decode("utf-8"), object_pairs_hook=_pairs,
                                        parse_constant=_non_json_number)
                except (ValueError, RecursionError):
                    parsed = None
                first.append(parsed)
            yield raw

    report = audit(observe())
    errors = report["findings"]["errors"]
    if incomplete_line or (errors and errors != {"no_frame_rows": 1}):
        status = "invalid_trace"
    elif (first[0].get("trial_start") != "paired-start"
          or report["backend"] != "kinematic-dev"):
        status = "not_paired_trial"
    elif not report["frame_rows"]:
        status = "no_started_trial_recorded"
    elif not _first_tick_has_pair(first[1]):
        status = "paired_start_not_established"
    elif report["command_provenance"] != "internally_consistent":
        status = "incomplete_command_evidence"
    else:
        status = _PROVED
    return {
        "trial_audit_schema": 1,
        "status": status,
        "trace_sha256": report["trace_sha256"],
        "frame_rows": report["frame_rows"],
        "first_simulation_tick": 1 if status == _PROVED else None,
        "receipt_status": "not_requested",
        "recording_completeness": "unverified",
        "authentication": "unverified",
        "physical_behavior": "unverified",
        "browser_input": "unverified",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", help="local Room JSONL recording")
    parser.add_argument("--receipt", help="optional local clean-stop receipt")
    args = parser.parse_args(argv)
    try:
        with open(args.trace, "rb") as source:
            report = audit_trial(source)
    except OSError:
        print(json.dumps({"trial_audit_schema": 1, "status": "unavailable",
                          "reason": "trace_unreadable"}))
        return 2
    unavailable = False
    if args.receipt:
        try:
            receipt = verify_receipt(args.trace, args.receipt)
        except ReceiptError:
            report["receipt_status"] = "unavailable"
            unavailable = True
        else:
            # Ensure the verifier saw the exact bytes used by this separate read.
            if (receipt["trace_sha256"] != report["trace_sha256"]
                    or receipt["ticks"] != report["frame_rows"]):
                report["receipt_status"] = "does_not_match_audited_trace"
            else:
                report["receipt_status"] = receipt["status"]
    print(json.dumps(report, indent=2))
    if unavailable:
        return 2
    return 0 if (report["status"] == _PROVED and report["receipt_status"] in
                 {"not_requested", "matches_local_clean_stop"}) else 1


if __name__ == "__main__":
    raise SystemExit(main())
