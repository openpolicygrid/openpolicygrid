"""Run a declarative decision table over actor-scoped ready live observations."""

from .policy_spec import _compile_rule_table, _digest, _number, normalize_spec
from .server import FALLBACK

LIVE_RULE_VERSION = "opg.live-rules.v1"
_POSE_FIELDS = ("x", "y", "yaw", "speed")


def _pose(actor, role):
    if not isinstance(actor, dict) or actor.get("role") != role:
        raise ValueError("Unexpected actor role in live rule observation")
    try:
        return {field: _number(actor.get(field)) for field in _POSE_FIELDS}
    except ValueError as exc:
        raise ValueError("Invalid pose in live rule observation") from exc


class _LiveRule:
    def __init__(self, role, decide, needs_counterpart, digest):
        self._role = role
        self._counterpart = "walker" if role == "car" else "car"
        self._decide = decide
        self._needs_counterpart = needs_counterpart
        self.spec_sha256 = digest
        self.policy_id = "rules-v1:" + digest
        self.first_room_tick = None
        self.last_room_tick = None
        self.neutral_missing_count = 0

    def __call__(self, obs):
        if not isinstance(obs, dict):
            raise ValueError("Invalid live rule observation")
        tick, peers = obs.get("tick"), obs.get("nearby")
        if (type(tick) is not int or not 0 <= tick < 2**63
                or (self.last_room_tick is not None and tick < self.last_room_tick)):
            raise ValueError("Invalid tick in live rule observation")
        if not isinstance(peers, list) or len(peers) > 1:
            raise ValueError("Invalid nearby roles in live rule observation")
        ego = _pose(obs.get("ego"), self._role)
        counterpart = _pose(peers[0], self._counterpart) if peers else None
        if self.first_room_tick is None:
            self.first_room_tick = tick
        self.last_room_tick = tick
        if counterpart is None and self._needs_counterpart:
            self.neutral_missing_count += 1
            return dict(FALLBACK[self._role])
        poses = {self._role: ego, self._counterpart: counterpart}

        def read(path):
            if path == ("tick",):
                return tick - self.first_room_tick
            return poses[path[0]][path[1]]

        return self._decide(read)


def compile_live_rule(spec, role):
    """Build a fresh callable and per-run counters; reject unsupported fields."""
    if role not in ("car", "walker"):
        raise ValueError("Expected role must be car or walker")
    normalized = normalize_spec(spec, role)
    decide, fields = _compile_rule_table(normalized)
    if any(len(path) == 1 and path != ("tick",) for path in fields):
        raise ValueError("Goal fields are unavailable in live rule observations")
    needs_counterpart = any(len(path) == 2 and path[0] != role for path in fields)
    return _LiveRule(role, decide, needs_counterpart, _digest(normalized))
