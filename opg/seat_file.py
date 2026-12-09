"""Load one role's invite without disclosing the private source file."""
import json
import os
from pathlib import Path
import re
import stat

from .seat_invites import ROLES, SCHEMA

_MAX_BYTES = 2048
_TOKEN = re.compile(r"[a-f0-9]{64}")


class SeatFileError(ValueError):
    """A local invite file is missing, unsafe, or malformed."""

    def __init__(self):
        super().__init__("Expected a private owner-only seat-invite file")


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SeatFileError()
        result[key] = value
    return result


def load_seat_invite(path, role):
    """Read a bounded private file and return only the requested role invite."""
    try:
        path = Path(path)
        if role not in ROLES:
            raise SeatFileError()
        parent = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
            with os.fdopen(fd, "rb") as source:
                info = os.fstat(source.fileno())
                if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                        or info.st_mode & 0o077 or not 0 < info.st_size <= _MAX_BYTES):
                    raise SeatFileError()
                raw = source.read(_MAX_BYTES + 1)
        finally:
            os.close(parent)
        if len(raw) > _MAX_BYTES:
            raise SeatFileError()
        value = json.loads(raw.decode("ascii"), object_pairs_hook=_unique_object)
        if (type(value) is not dict or set(value) != {"schema", "invites"}
                or value["schema"] != SCHEMA or type(value["invites"]) is not dict
                or set(value["invites"]) != set(ROLES)
                or any(type(token) is not str or _TOKEN.fullmatch(token) is None
                       for token in value["invites"].values())
                or value["invites"]["car"] == value["invites"]["walker"]):
            raise SeatFileError()
        return value["invites"][role]
    except (AttributeError, NotImplementedError, OSError, ValueError, RecursionError):
        raise SeatFileError() from None
