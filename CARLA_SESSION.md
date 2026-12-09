# Run an episode on a caller-owned CARLA world

`opg.carla_session.run_carla_session` composes the native plan, read-only
metadata gate, same-world adapter and bounded episode runner. It has no
network launcher or command-line interface. The caller supplies an already
connected module, client and the **same** world. Use only a dedicated world
under exclusive control. Check both spawn positions in CARLA separately:
metadata alone does not establish walker ground support or spawn clearance.
Set a bounded RPC timeout on the client before passing it in.

```python
from opg.carla_session import run_carla_session

result = run_carla_session(
    plan, carla_module=carla_api, client=client, world=world,
    car_policy=decide_car, walker_policy=decide_walker,
    car_label="reference-car", walker_label="reference-walker",
    exclusive_world=True, placement_reviewed=True,
)
```

Both flags are explicit declarations. They are required before inspection
or mutation, but do not prove the world is dedicated or placements are clear.
The metadata gate still runs on the supplied handles before taking control;
no reconnect, automatic map load or fresh world resolution is attempted.

A completed session includes the canonical plan digest, declared policy
labels, adapter-checked map and versions, elapsed time through teardown and
the original episode report. A failed or unconfirmed cleanup does not return
a completed report. The deadline is cooperative, not a forceful interruption
of trusted Python callbacks or outstanding simulator calls.

The episode reports 2D goal thresholds, not successful crossing, physical
contact, or a safety result; controller labels do not attest authorship.
The automated checks run a fake CARLA world, not a live CARLA server.
