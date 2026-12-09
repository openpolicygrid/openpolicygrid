"""Export a verified local capture as a fresh offline scenario."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .capture_resolve import _resolve_capture, load_ticket


def capture_scenario(stream, ticket, *, seed=0, ticks=400):
    """Return the canonical Scenario for a verified paired capture."""
    _, scenario = _resolve_capture(stream, ticket, seed=seed, ticks=ticks)
    return scenario


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path, help="local room trace JSONL")
    parser.add_argument("ticket", type=Path, help="local capture-ticket JSON")
    parser.add_argument("--seed", type=int, default=0)
    parser.add_argument("--ticks", type=int, default=400)
    args = parser.parse_args(argv)
    try:
        with args.ticket.open("rb") as source:
            ticket = load_ticket(source)
        with args.trace.open("rb") as source:
            scenario = capture_scenario(source, ticket, seed=args.seed, ticks=args.ticks)
        result = json.dumps(scenario.manifest(), indent=2, sort_keys=True, allow_nan=False)
    except OSError:
        parser.error("Could not open or read one of the local inputs")
    except (ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    print(result)


if __name__ == "__main__":
    main()
