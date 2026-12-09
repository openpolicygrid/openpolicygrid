"""Verify a capture ticket and run a fresh one-start policy comparison."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .capture_resolve import load_ticket, resolve_capture
from .encounter_plan import RUNNER_VERSION, SCHEMA as PLAN_SCHEMA
from .encounter_study import run_encounter_study
from .scenario import ROLES

SCHEMA = "opg.capture-study.v1"


def run_capture_study(stream, ticket, *, role, baseline, candidate, fixed,
                      seed=0, ticks=400):
    """Verify a ticket on a seekable binary trace and compare two fresh runs."""
    start = stream.tell()
    resolved = resolve_capture(stream, ticket, seed=seed, ticks=ticks)
    tick = resolved["tick"]
    plan = {
        "schema": PLAN_SCHEMA,
        "runner_version": RUNNER_VERSION,
        "trace_sha256": resolved["trace_sha256"],
        "selection": {"method": "explicit_ticks", "ticks": [tick]},
        "seed": seed,
        "horizon_ticks": ticks,
        "role": role,
        "baseline": baseline,
        "candidate": candidate,
        "fixed": fixed,
        "cases": [{"tick": tick, "scenario_sha256": resolved["scenario_sha256"]}],
    }
    stream.seek(start)
    # The normal study runner validates the plan and rechecks the full trace
    # digest plus the re-derived Scenario before it executes either policy.
    study = run_encounter_study(stream, plan)
    return {
        "schema": SCHEMA,
        "ticket": dict(ticket),
        "trace_sha256": resolved["trace_sha256"],
        "scenario_sha256": resolved["scenario_sha256"],
        "plan_sha256": study["plan_sha256"],
        "study": study,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="closed local room trace JSONL")
    parser.add_argument("ticket", type=Path, help="local capture-ticket JSON")
    parser.add_argument("--role", choices=ROLES, required=True)
    parser.add_argument("--baseline", required=True, help="bundled policy for the varied role")
    parser.add_argument("--candidate", required=True, help="bundled policy for the varied role")
    parser.add_argument("--fixed", required=True, help="bundled policy for the other role")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400)
    args = parser.parse_args(argv)
    try:
        with args.ticket.open("rb") as source:
            ticket = load_ticket(source)
        with args.trace.open("rb") as stream:
            report = run_capture_study(
                stream, ticket, role=args.role, baseline=args.baseline,
                candidate=args.candidate, fixed=args.fixed,
                seed=args.seed, ticks=args.ticks,
            )
        rendered = json.dumps(report, indent=2, sort_keys=True, allow_nan=False)
    except OSError:
        parser.error("Could not open or read one of the local inputs")
    except (ValueError, TypeError, RuntimeError, RecursionError) as exc:
        parser.error(str(exc))
    print(rendered)


if __name__ == "__main__":
    main()
