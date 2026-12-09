"""Verify a local capture ticket before starting an offline encounter."""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import re

from .encounter import _CommandPair, _TraceFrames, _digest, _record
from .scenario import Scenario

TICKET_SCHEMA = "opg.capture-ticket.v1"
SCHEMA = "opg.capture-resolution.v1"
MAX_TICKET_BYTES = 1024
_FIELDS = {"schema", "recording_id", "tick", "frame_sha256"}


def _hex(value, length):
    return type(value) is str and len(value) == length and re.fullmatch("[0-9a-f]+", value)


def _unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate field in capture ticket")
        result[key] = value
    return result


def _validate(ticket):
    if (type(ticket) is not dict or set(ticket) != _FIELDS
            or ticket["schema"] != TICKET_SCHEMA
            or not _hex(ticket["recording_id"], 32)
            or not _hex(ticket["frame_sha256"], 64)
            or type(ticket["tick"]) is not int or ticket["tick"] < 1):
        raise ValueError("Unsupported or malformed capture ticket")
    return ticket


def load_ticket(stream):
    """Load one bounded UTF-8 ticket with exact recognized fields."""
    raw = stream.read(MAX_TICKET_BYTES + 1)
    if len(raw) > MAX_TICKET_BYTES:
        raise ValueError("Capture ticket exceeds 1 KiB")
    try:
        ticket = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique_keys)
    except (UnicodeDecodeError, json.JSONDecodeError, RecursionError) as exc:
        raise ValueError("Capture ticket must be a UTF-8 JSON object") from exc
    return _validate(ticket)


def _resolve_capture(stream, ticket, *, seed=0, ticks=400):
    """Verify the recording once, returning its resolution and exact scenario."""
    _validate(ticket)
    Scenario.seeded(seed, ticks)
    reader = _TraceFrames(stream)
    if not reader.raw_header.endswith(b"\n"):
        raise ValueError("Trace manifest has no line terminator")
    header = _record(reader.raw_header, 1)
    if header.get("recording_id") != ticket["recording_id"]:
        raise ValueError("Capture ticket does not match the trace recording")
    target = ticket["tick"]
    found = None
    pair = _CommandPair()
    for expected, (tick, line, frame) in enumerate(reader, 1):
        if tick != expected or not line.endswith(b"\n"):
            raise ValueError("Trace frames must be contiguous and newline-terminated")
        if tick > target:
            continue
        pair.advance(frame, tick)
        if tick != target:
            continue
        if hashlib.sha256(line).hexdigest() != ticket["frame_sha256"]:
            raise ValueError("Capture frame digest does not match the ticket")
        if not pair.ready:
            raise ValueError("Current pair had not applied commands for both roles")
        found = reader.scenario(line, tick, seed, ticks)
    if found is None:
        raise ValueError("Captured tick is missing from the trace")
    resolution = {
        "schema": SCHEMA,
        "recording_id": ticket["recording_id"],
        "tick": target,
        "frame_sha256": ticket["frame_sha256"],
        "trace_sha256": reader.trace_hash.hexdigest(),
        "scenario_sha256": _digest(found.manifest()),
        "seed": seed,
        "horizon_ticks": ticks,
        "encounter_args": ["encounter", "TRACE", "--tick", str(target),
                           "--seed", str(seed), "--ticks", str(ticks)],
    }

    return resolution, found


def resolve_capture(stream, ticket, *, seed=0, ticks=400):
    """Bind a ticket to exact recorded bytes and a usable paired start."""
    resolution, _ = _resolve_capture(stream, ticket, seed=seed, ticks=ticks)
    return resolution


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
        with args.trace.open("rb") as stream:
            result = resolve_capture(stream, ticket, seed=args.seed, ticks=args.ticks)
    except OSError:
        parser.error("Could not open or read one of the local inputs")
    except (ValueError, TypeError, RecursionError) as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, sort_keys=True, allow_nan=False))


if __name__ == "__main__":
    main()
