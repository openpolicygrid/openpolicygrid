"""Identify one eligible line of one local recording, without authenticating it."""

import hashlib


SCHEMA = "opg.capture-ticket.v1"


def digest_frame_line(line):
    """Hash the exact format written by the UTF-8 Room trace, including LF."""
    return hashlib.sha256(line.encode("utf-8")).hexdigest()


def ticket_payload(recording_id, tick, frame_sha256):
    return {
        "schema": SCHEMA,
        "recording_id": recording_id,
        "tick": tick,
        "frame_sha256": frame_sha256,
    }
