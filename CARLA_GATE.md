# Same-world CARLA metadata gate

Use `opg.carla_preflight.inspect_bound_world(config, carla_module=..., client=...,
world=...)` for read-only checks against existing handles. It checks matching
client/server versions, the configured loaded map, blueprints, lane alignment,
and crosswalk metadata. It does not create a client, resolve a replacement
world, change settings, or spawn actors.

`opg.carla_gate.make_inspected_factory(plan, carla_module=..., client=...,
world=..., exclusive_world=True)` returns a factory suitable for
`run_carla_episode`. The caller must supply a client and world from the same
simulator and ensure dedicated tick ownership. When invoked, the factory checks
the configuration against its captured plan fingerprint and re-inspects the
supplied handles. A failed or needs-review report blocks before mutation. A
pass permits the bound adapter to change settings on that same world. The
factory does not permit a second mutation attempt, even if the first failed.

A metadata pass does not verify walker ground support, spawn clearance,
external tick ownership, route connectivity, physical outcomes, or safety.
Per-tick timeout is not a guarantee about all simulator RPCs or cleanup.
This API has no command-line native execution mode and has only been
exercised with fake handles here.
