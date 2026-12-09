"""Compose an explicitly approved episode on existing caller-owned CARLA handles."""
from time import monotonic
import math
import re

from .carla_episode import run_carla_episode
from .carla_gate import make_inspected_factory
from .carla_plan import plan_digest, validate_plan

SCHEMA = "opg.carla-session-result.v1"
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")


def run_carla_session(plan, *, carla_module, client, world, car_policy,
                      walker_policy, car_label, walker_label, exclusive_world=False,
                      placement_reviewed=False, clock=monotonic):
    """Run one guarded session without opening a connection or resolving a world.

    Both acknowledgments are operator declarations, not measured evidence.
    The supplied callbacks and simulator handles must be trusted and bounded.
    """
    if exclusive_world is not True or placement_reviewed is not True:
        raise ValueError("Acknowledge a dedicated CARLA world and review placement and clearance")
    if not all(callable(value) for value in (car_policy, walker_policy, clock)):
        raise TypeError("Both policies and the clock must be callable")
    if not all(type(label) is str and _LABEL.fullmatch(label)
               for label in (car_label, walker_label)):
        raise ValueError("Policy labels must be simple identifiers of 1 to 64 characters")
    planned = validate_plan(plan)
    digest = plan_digest(planned)
    started = clock()
    if type(started) not in (int, float) or not math.isfinite(started):
        raise ValueError("Expected a finite monotonic clock")
    factory = make_inspected_factory(planned, carla_module=carla_module, client=client,
                                     world=world, exclusive_world=True)
    engine = None

    def record_engine(config):
        nonlocal engine
        engine = factory(config)
        return engine

    episode = run_carla_episode(planned, engine_factory=record_engine,
                                car_policy=car_policy, walker_policy=walker_policy,
                                exclusive_world=True, clock=clock)
    if episode.get("cleanup_status") != "complete":
        raise RuntimeError("CARLA session cleanup was not confirmed")
    elapsed = clock() - started
    if not math.isfinite(elapsed) or elapsed < 0:
        raise RuntimeError("CARLA session clock did not remain monotonic")
    if elapsed >= planned["timeout_seconds"]:
        raise TimeoutError("CARLA session deadline elapsed")
    # The adapter compared this map and both versions using the exact handles
    # before changing settings. Read its saved values, not new RPCs after close.
    return {
        "schema": SCHEMA,
        "status": "complete",
        "plan_sha256": digest,
        "declared_policies": {"car": car_label, "walker": walker_label},
        "observed_backend": {"map": engine.config["map"],
                             "client_version": engine.client_version,
                             "server_version": engine.version},
        "elapsed_seconds": elapsed,
        "episode": episode,
    }
