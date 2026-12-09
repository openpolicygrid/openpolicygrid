"""Unsigned shutdown metadata for a strict paired Room, separate from its trace."""
import json
import os
from pathlib import Path

from .receipt import ReceiptError, _create_exclusive, _trace_identity


class TrialEndError(ValueError):
    """Strict trial termination could not safely be published."""


def check_termination_destination(path, *other_paths):
    path = Path(path)
    try:
        if os.path.lexists(path):
            raise TrialEndError("Termination destination already exists.")
        if path.resolve() in {Path(other).resolve() for other in other_paths if other is not None}:
            raise TrialEndError("Termination destination must differ from other outputs.")
        if not path.parent.is_dir():
            raise TrialEndError("Termination destination directory does not exist.")
    except (OSError, RuntimeError):
        raise TrialEndError("Could not inspect termination destination.") from None


def write_termination(trace_path, path, *, trace_sha256, last_tick, reason):
    """Publish only after a clean trace close and successful engine cleanup."""
    check_termination_destination(path, trace_path)
    if (type(last_tick) is not int or last_tick < 0
            or reason not in ("actor_left", "lease_expired", "graceful_stop")
            or (not last_tick and reason != "graceful_stop")):
        raise TrialEndError("Invalid strict trial termination metadata.")
    try:
        actual = _trace_identity(trace_path)
    except ReceiptError:
        raise TrialEndError("Could not check the saved strict trial trace.") from None
    if actual != (trace_sha256, last_tick):
        raise TrialEndError("Saved trace does not match the completed strict trial writes.")
    document = {
        "termination_schema": 1,
        "kind": "opg_paired_trial_termination",
        "stage": "started" if last_tick else "staging",
        "reason": reason,
        "last_tick": last_tick,
        "trace_sha256": trace_sha256,
    }
    try:
        _create_exclusive(Path(path), (json.dumps(document, sort_keys=True, indent=2) + "\n").encode("utf-8"))
    except ReceiptError:
        raise TrialEndError("Could not publish a new termination file.") from None
    return document
