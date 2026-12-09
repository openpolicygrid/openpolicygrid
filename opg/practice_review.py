"""Write an offline bundled-policy review of one local practice capture."""
from __future__ import annotations

from contextlib import contextmanager
import json
import os
from pathlib import Path
import stat
import tempfile

from .capture_resolve import MAX_TICKET_BYTES, load_ticket
from .capture_study import run_capture_study
from .encounter_report import render_report
from .receipt import _MAX_RECEIPT_BYTES, verify_receipt

# Match the total trace ceiling used by the bounded local perturbation tools.
_MAX_TRACE_BYTES = 64 * 1024 * 1024
_TICKS = 400
_ARMS = {"car": ("yield", "assertive", "gap"), "walker": ("gap", "walk", "yield")}
_OUTPUT_NAMES = ("capture-study.json", "capture-report.html")
_REVIEW_NOTE = (
    "<p><strong>Local practice review.</strong> Two fresh bundled-policy simulations start "
    "from the captured kinematic state. The fixed bundled policy is not the live peer. "
    "Neither run rewinds the room, restores its controllers, or replays the operator's input.</p>\n"
)


def _check_file(info, limit):
    if not stat.S_ISREG(info.st_mode) or info.st_size > limit:
        raise ValueError("Review input must be a bounded regular local file.")


@contextmanager
def _open_local(path, limit):
    before = path.lstat()
    _check_file(before, limit)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    flags |= getattr(os, "O_BINARY", 0)
    with os.fdopen(os.open(path, flags), "rb") as stream:
        current = os.fstat(stream.fileno())
        _check_file(current, limit)
        if not os.path.samestat(before, current):
            raise ValueError("Review input changed while being opened.")
        yield stream


def _snapshot(path, target, limit):
    size = 0
    with _open_local(path, limit) as source, target.open("xb") as sink:
        for block in iter(lambda: source.read(min(limit + 1, 64 * 1024)), b""):
            size += len(block)
            if size > limit:
                raise ValueError("Review input exceeds the local size limit.")
            sink.write(block)


def _publish(output, artifacts):
    # Stage and close both files before exposing either final name. Hard links
    # avoid overwriting any destination that appeared since the preflight.
    with tempfile.TemporaryDirectory(dir=output, prefix=".practice-review-") as staged:
        sources = [Path(staged) / name for name in _OUTPUT_NAMES]
        for source, content in zip(sources, artifacts, strict=True):
            source.write_bytes(content)
        linked = []
        try:
            for source in sources:
                destination = output / source.name
                os.link(source, destination)
                linked.append((source, destination))
        except BaseException:
            for source, destination in reversed(linked):
                try:
                    if os.path.samestat(source.stat(), destination.lstat()):
                        destination.unlink()
                except FileNotFoundError:
                    pass
            raise


def write_practice_review(output, *, human_role):
    """Publish two exclusive local review files; return 'saved' or raise ValueError."""
    try:
        output = Path(output)
        if human_role not in _ARMS:
            raise ValueError("Unknown human role.")
        if any(os.path.lexists(output / name) for name in _OUTPUT_NAMES):
            raise ValueError("Review artifacts already exist.")

        with tempfile.TemporaryDirectory(prefix="opg-practice-review-") as work:
            # Receipt verification and study consume the same immutable local
            # copies, without holding a possibly large trace in memory.
            trace = Path(work) / "trace.jsonl"
            receipt = Path(work) / "receipt.json"
            _snapshot(output / trace.name, trace, _MAX_TRACE_BYTES)
            _snapshot(output / receipt.name, receipt, _MAX_RECEIPT_BYTES)
            verified = verify_receipt(trace, receipt)
            if verified["status"] != "matches_local_clean_stop":
                raise ValueError("Receipt does not match the closed trace.")

            with _open_local(output / "capture-ticket.json", MAX_TICKET_BYTES) as ticket_input:
                ticket = load_ticket(ticket_input)
            baseline, candidate, fixed = _ARMS[human_role]
            with trace.open("rb") as snapshot:
                study = run_capture_study(
                    snapshot, ticket, role=human_role, baseline=baseline,
                    candidate=candidate, fixed=fixed, seed=0, ticks=_TICKS,
                )
        if study["trace_sha256"] != verified["trace_sha256"]:
            raise ValueError("Review trace digest does not match.")
        rendered = render_report(study)
        heading = "<main><h1>OpenPolicyGrid encounter study</h1>\n"
        if heading not in rendered:
            raise ValueError("Review note could not be included.")
        rendered = rendered.replace(heading, heading + _REVIEW_NOTE, 1)
        encoded = json.dumps(study, indent=2, sort_keys=True, allow_nan=False) + "\n"
        _publish(output, (encoded.encode("utf-8"), rendered.encode("utf-8")))
    except (OSError, ValueError, TypeError, RecursionError, RuntimeError):
        # Do not surface implementation errors that may contain local paths
        # or input material. The caller reports a separate review failure.
        raise ValueError("Could not write the local practice review.") from None
    return "saved"
