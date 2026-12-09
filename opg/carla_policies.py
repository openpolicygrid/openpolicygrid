"""Adapt trusted local policies to scoped observations in a CARLA episode."""
from .carla_observation import PROJECTION_SCHEMA, project_carla_observation
from .carla_plan import validate_plan
from .live_rule_adapter import compile_live_rule
from .policy_wire import PolicyWire
from .server import FALLBACK


class _EpisodeCallback:
    """Bind one role and a copied plan to a fresh, single-episode callback."""

    projection_schema = PROJECTION_SCHEMA

    def __init__(self, role, plan):
        if role not in ("car", "walker"):
            raise ValueError("Choose car or walker")
        self._role = role
        self._plan = validate_plan(plan)
        self._next_tick = 0
        self._last_native_frame = None
        self._failed = False

    @property
    def role(self):
        return self._role

    def __call__(self, observation):
        if self._failed or self._next_tick >= self._plan["horizon_ticks"]:
            raise ValueError("CARLA policy callback is no longer usable")
        # A failed exchange is terminal; never retry an observation or use a
        # stale action after a controller or protocol error.
        self._failed = True
        projected = project_carla_observation(observation, plan=self._plan)
        if projected["role"] != self.role:
            raise ValueError("CARLA policy received an observation for another role")
        tick, frame = projected["tick"], projected["native_frame"]
        if (tick != self._next_tick or
                (self._last_native_frame is not None and frame != self._last_native_frame + 1)):
            raise ValueError("CARLA policy observation ticks or native frames are not contiguous")
        action = self._decide(projected)
        self._next_tick += 1
        self._last_native_frame = frame
        self._failed = False
        return action


class _RuleCallback(_EpisodeCallback):
    def __init__(self, spec, role, plan):
        super().__init__(role, plan)
        self._rule = compile_live_rule(spec, role)

    @property
    def policy_id(self):
        return self._rule.policy_id

    @property
    def neutral_missing_count(self):
        return self._rule.neutral_missing_count

    def _decide(self, observation):
        return self._rule(observation)


class _WireCallback(_EpisodeCallback):
    def __init__(self, wire, role, plan):
        super().__init__(role, plan)
        if not isinstance(wire, PolicyWire) or wire.role != role:
            raise ValueError("Use a fresh PolicyWire for the assigned role")
        self._wire = wire
        self.abstentions = 0

    def _decide(self, observation):
        # Native frame evidence belongs in the runner result, not on v1 wire.
        request = {key: observation[key] for key in ("tick", "ego", "nearby", "road")}
        action = self._wire.decide(request)
        if action is None:
            self.abstentions += 1
            return dict(FALLBACK[self.role])
        return action


def compile_carla_rule(spec, role, *, plan):
    """Compile a declarative decision table in the plan's translated frame."""
    return _RuleCallback(spec, role, plan)


def make_carla_wire_callback(wire, role, *, plan):
    """Bind a caller-owned PolicyWire to a single, same-role CARLA episode."""
    return _WireCallback(wire, role, plan)
