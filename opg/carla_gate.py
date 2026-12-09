"""Read-only same-world CARLA metadata gate for the bounded episode runner."""
from threading import Lock

from .carla_engine import CarlaEngine
from .carla_plan import plan_digest, validate_plan
from .carla_preflight import inspect_bound_world


def make_inspected_factory(plan, *, carla_module, client, world, exclusive_world=False):
    """Return a single-use factory bound to one plan and caller-owned handles.

    The supplied client and world must refer to the same simulator. The gate
    neither resolves a world nor proves exclusive ownership or clean geometry.
    """
    if exclusive_world is not True:
        raise ValueError("Acknowledge exclusive control of a dedicated CARLA world")
    planned = validate_plan(plan)
    expected = plan_digest(planned)
    lock = Lock()
    attempted_mutation = False

    def engine_factory(adapter_config):
        nonlocal attempted_mutation
        candidate = validate_plan({**planned, "adapter_config": adapter_config})
        if plan_digest(candidate) != expected:
            raise ValueError("Adapter configuration does not match the inspected factory plan")
        config = candidate["adapter_config"]
        with lock:
            if attempted_mutation:
                raise RuntimeError("The inspected CARLA factory has already been used")
            inspection = inspect_bound_world(config, carla_module=carla_module,
                                             client=client, world=world)
            if inspection["status"] != "live_checks_passed":
                raise RuntimeError(f"CARLA metadata gate refused execution: {inspection['status']}")
            attempted_mutation = True
            return CarlaEngine.from_inspected_world(
                config, carla_module=carla_module, client=client, world=world,
                exclusive_world=True, tick_timeout=min(3.0, planned["timeout_seconds"]),
            )

    return engine_factory
