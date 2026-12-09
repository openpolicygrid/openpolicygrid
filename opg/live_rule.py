"""Run a bounded declarative rule policy in a trusted kinematic loopback room."""
from __future__ import annotations

import argparse
from dataclasses import asdict
import json
from pathlib import Path

from .client import LiveClientError
from .live_loop import run_live_policy
from .live_rule_adapter import LIVE_RULE_VERSION, compile_live_rule
from .policy_spec import SPEC_VERSION, load_spec
from .room_status import RoomStatusError, fetch_room_status
from .scenario import BACKEND
from .seat_file import load_seat_invite


SCHEMA = "opg.live-rule-run.v1"


def run_live_rule(spec, *, port=8765, seconds=30.0, lead_ticks=2, paired_start=False, seat_invites=None):
    """Compile before looking up the room; report acknowledgments, not application."""
    role = spec["role"]
    adapter = compile_live_rule(spec, role)
    opt_in = {"paired_start": True} if paired_start else {}
    if seat_invites is not None:
        opt_in["invite"] = load_seat_invite(seat_invites, role)
    status = fetch_room_status(port=port)
    if status["backend"] != BACKEND or status["state"] == "stopped":
        raise ValueError("Expected a kinematic-dev room that has not stopped")
    result = run_live_policy(
        role, adapter, url=f"http://127.0.0.1:{port}",
        seconds=seconds, lead_ticks=lead_ticks, **opt_in,
    )
    stats = asdict(result)
    stats["accepted_acknowledgments"] = stats.pop("accepted")
    stats["rejected_acknowledgments"] = stats.pop("rejected")
    staging = {
        "observations": stats.pop("staging_observations"),
        "ready_acknowledged": stats.pop("ready_acknowledged"),
        "release_observed": stats.pop("release_observed"),
    } if paired_start else None
    return {
        "schema": SCHEMA,
        "backend": BACKEND,
        "role": role,
        "policy": {"id": adapter.policy_id, "sha256": adapter.spec_sha256,
                   "spec_version": SPEC_VERSION},
        "adapter_version": LIVE_RULE_VERSION,
        "clock": {"origin": "first_ready_observation",
                  "first_room_tick": adapter.first_room_tick,
                  "last_room_tick": adapter.last_room_tick},
        "neutral_missing_count": adapter.neutral_missing_count,
        "application_status": "not_observed_by_client",
        "loop": stats,
        **({"staging": staging} if paired_start else {}),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("spec", type=Path, help="local declarative JSON rule table")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--lead-ticks", type=int, default=2)
    parser.add_argument("--paired-start", action="store_true",
                        help="explicitly stage the policy’s first action in a paired-start room")
    parser.add_argument("--seat-invites", type=Path, metavar="FILE",
                        help="read only this role’s invite from the private room file")
    args = parser.parse_args(argv)
    try:
        with args.spec.open("rb") as stream:
            spec = load_spec(stream)
        result = run_live_rule(spec, port=args.port, seconds=args.seconds,
                               lead_ticks=args.lead_ticks, paired_start=args.paired_start,
                               seat_invites=args.seat_invites)
    except KeyboardInterrupt:
        parser.exit(130, f"{parser.prog}: interrupted\n")
    except OSError:
        parser.exit(2, f"{parser.prog}: could not open or read the local rule file\n")
    except (ValueError, LiveClientError, RoomStatusError) as exc:
        parser.exit(2, f"{parser.prog}: {exc}\n")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
