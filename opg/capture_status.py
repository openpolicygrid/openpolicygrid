"""Observe whether a completed trace frame can seed a paired encounter."""
from .scenario import BACKEND, GEOMETRY, ROAD, ROLES, STEP_SECONDS, from_trace


class CaptureReadiness:
    """Private, constant-memory tracking of the current pair's command evidence."""

    def __init__(self, manifest, header):
        self._supported = (manifest["backend"] == BACKEND
                           and manifest["road"] in (ROAD, GEOMETRY)
                           and manifest["step_seconds"] == STEP_SECONDS)
        self._header = header
        self._tick = 0
        self.invalidate_pair()

    def invalidate_pair(self):
        self._pair = None
        self._commanded = set()
        self._reason = "awaiting_pair" if self._supported else "unsupported_backend"

    def recorded(self, frame, line):
        """Advance only after the complete frame line has been accepted."""
        self._tick = frame["tick"]
        if not self._supported:
            return
        actors = frame["actors"]
        roles = {actor["role"]: actor["id"] for actor in actors}
        if len(actors) != len(ROLES) or set(roles) != set(ROLES):
            self.invalidate_pair()
            return
        pair = tuple(roles[role] for role in ROLES)
        if any(not isinstance(ident, str) or not ident for ident in pair) or len(set(pair)) != len(pair):
            self.invalidate_pair()
            return
        if self._pair != pair:
            self.invalidate_pair()
            self._pair = pair
        for role, ident in zip(ROLES, pair, strict=True):
            command = frame["applied"].get(ident)
            if command and command["role"] == role and command["source"] == "command":
                self._commanded.add(role)
        if len(self._commanded) != len(ROLES):
            self._reason = "awaiting_commands"
            return
        try:
            # Reuse the same extraction and pose limits as the offline plan.
            from_trace((self._header, line), self._tick)
        except ValueError:
            self._reason = "unsupported_pose"
        else:
            self._reason = "eligible"

    def snapshot(self, stopped):
        reason = "stopped" if stopped else self._reason
        return {
            "schema": 1,
            "snapshot_tick": self._tick,
            "eligible_tick": self._tick if reason == "eligible" else None,
            "reason": reason,
        }
