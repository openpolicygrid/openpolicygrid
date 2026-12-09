"""Single-use role admission for trusted loopback rooms."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import re
import secrets

SCHEMA = "opg.seat-invites.v1"
HEADER = "X-OPG-Seat-Invite"
ROLES = ("car", "walker")
_INVITE = re.compile(r"[a-f0-9]{64}")
_MISSING = bytes(32)


class SeatInviteError(ValueError):
    """An invitation file could not be initialized."""


class SeatInviteDenied(ValueError):
    def __init__(self):
        super().__init__("Valid seat invite required")


def _digest(token):
    return hashlib.sha256(token.encode("ascii")).digest()


class SeatInvites:
    """Hold only digests and consume invites under the room lock."""

    def __init__(self, digests):
        self._digests = dict(digests)

    def require(self, role, presented):
        expected = self._digests.get(role) if isinstance(role, str) else None
        well_formed = isinstance(presented, str) and _INVITE.fullmatch(presented) is not None
        candidate = _digest(presented) if well_formed else _MISSING
        matches = hmac.compare_digest(expected if expected is not None else _MISSING, candidate)
        if expected is None or not well_formed or not matches:
            raise SeatInviteDenied()

    def consume(self, role):
        del self._digests[role]


def write_new_invites(path):
    """Create an owner-only file; never follow or overwrite the destination."""
    path = Path(path)
    invites = {role: secrets.token_hex(32) for role in ROLES}
    data = (json.dumps({"schema": SCHEMA, "invites": invites}, indent=2) + "\n").encode("ascii")
    try:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        parent_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(path.name, flags, 0o600, dir_fd=parent_fd)
            with os.fdopen(fd, "wb") as stream:
                os.fchmod(stream.fileno(), 0o600)
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        finally:
            os.close(parent_fd)
    except (AttributeError, NotImplementedError, OSError, ValueError):
        raise SeatInviteError("Could not create a new private seat-invite file") from None
    return SeatInvites({role: _digest(token) for role, token in invites.items()})
