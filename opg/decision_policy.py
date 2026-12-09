"""Drive one trusted kinematic loopback role using a frozen decision fit."""
import argparse
from copy import deepcopy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path

from .client import LiveClientError
from .decision_fit import load_fit, select_action, validate_fit
from .live_loop import run_live_policy
from .policy_input import VECTOR_ORDER, observation_vector
from .policy_wire import _request, PolicyWireError
from .room_status import RoomStatusError, fetch_room_status
from .scenario import BACKEND
from .seat_file import load_seat_invite

SCHEMA = "opg.decision-policy-run.v1"
ARMS = ("stump", "constant")


def run_decision_policy(fit, *, arm, port=8765, seconds=30.0, lead_ticks=2,
                        paired_start=False, seat_invites=None):
    """Validate the artifact before querying or joining a room."""
    fit = deepcopy(validate_fit(fit))
    if arm not in ARMS:
        raise ValueError("Choose stump or constant")
    role = fit["role"]
    fit_sha = hashlib.sha256(json.dumps(fit, sort_keys=True, separators=(",", ":"),
                                       allow_nan=False).encode("utf-8")).hexdigest()

    def policy(obs):
        # The wire projector strips actor/receipt IDs and credentials before
        # feature extraction. Request ID and tick are not vector features.
        request = _request(role, 1, obs)
        return select_action(fit, observation_vector(request), arm)

    options = {"paired_start": True} if paired_start else {}
    if seat_invites is not None:
        options["invite"] = load_seat_invite(seat_invites, role)
    status = fetch_room_status(port=port)
    if status["backend"] != BACKEND or status["state"] == "stopped":
        raise ValueError("Expected a running or staged kinematic-dev room")
    stats = asdict(run_live_policy(role, policy, url=f"http://127.0.0.1:{port}",
                                  seconds=seconds, lead_ticks=lead_ticks, **options))
    stats["accepted_acknowledgments"] = stats.pop("accepted")
    stats["rejected_acknowledgments"] = stats.pop("rejected")
    staging = {key: stats.pop(key) for key in
               ("staging_observations", "ready_acknowledged", "release_observed")} if paired_start else None
    stump = fit["stump"]
    return {
        "schema": SCHEMA,
        "backend": BACKEND,
        "role": role,
        "fit_sha256": fit_sha,
        "feature_schema": fit["feature_schema"],
        "arm": arm,
        "decision_rule": {"feature": VECTOR_ORDER[stump["feature_index"]],
                          "threshold": stump["threshold"]} if arm == "stump" else None,
        "application_status": "not_observed_by_client",
        "loop": stats,
        **({"staging": staging} if paired_start else {}),
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("fit", type=Path, help="local JSON produced by opg decision-fit")
    parser.add_argument("--arm", choices=ARMS, required=True)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--lead-ticks", type=int, default=2)
    parser.add_argument("--paired-start", action="store_true")
    parser.add_argument("--seat-invites", type=Path, metavar="FILE")
    args = parser.parse_args(argv)
    try:
        fit = load_fit(args.fit)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, OverflowError):
        parser.exit(2, "decision-policy: invalid or unreadable fit artifact\n")
    try:
        result = run_decision_policy(fit, arm=args.arm, port=args.port, seconds=args.seconds,
                                     lead_ticks=args.lead_ticks, paired_start=args.paired_start,
                                     seat_invites=args.seat_invites)
    except KeyboardInterrupt:
        parser.exit(130, "decision-policy: interrupted\n")
    except (OSError, ValueError, LiveClientError, RoomStatusError, PolicyWireError):
        parser.exit(2, "decision-policy: room, input or seat admission failed\n")
    print(json.dumps(result, sort_keys=True, indent=2, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
