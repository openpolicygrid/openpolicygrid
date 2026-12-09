"""Bounded, room-local receipts for issued kinematic policy observations."""

from collections import OrderedDict
import re
import secrets


FIELD = "observation_receipt"
MAX_PENDING = 32
MAX_AGE_TICKS = 128
ERROR = "Invalid observation receipt"
_TOKEN = re.compile(r"[0-9a-f]{32}")
_POSE_KEYS = ("role", "x", "y", "yaw", "speed")
_ROAD_KEYS = ("crossing_x", "half_width", "crossing_half_width", "center_y")


class ObservationReceipts:
    """Session-owned single-use entries; identifiers never enter a trace."""

    def __init__(self):
        self._pending = OrderedDict()

    def issue(self, observation):
        snapshot = {
            "tick": observation["tick"],
            "ego": {key: observation["ego"][key] for key in _POSE_KEYS},
            "nearby": [{key: pose[key] for key in _POSE_KEYS} for pose in observation["nearby"]],
            "road": {key: observation["road"][key] for key in _ROAD_KEYS if key in observation["road"]},
        }
        while self._pending and (
            len(self._pending) >= MAX_PENDING
            or snapshot["tick"] - next(iter(self._pending.values()))["tick"] > MAX_AGE_TICKS
        ):
            self._pending.popitem(last=False)
        identifier = secrets.token_hex(16)
        while identifier in self._pending:
            identifier = secrets.token_hex(16)
        self._pending[identifier] = snapshot
        return identifier

    def lookup(self, identifier, current_tick, source_tick=None):
        if not isinstance(identifier, str) or _TOKEN.fullmatch(identifier) is None:
            raise ValueError(ERROR)
        snapshot = self._pending.get(identifier)
        if (snapshot is None or not 0 <= current_tick - snapshot["tick"] <= MAX_AGE_TICKS
                or (source_tick is not None and source_tick != snapshot["tick"])):
            raise ValueError(ERROR)
        return snapshot

    def consume(self, identifier):
        del self._pending[identifier]
