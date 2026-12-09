# Declarative local policies

Rule tables are JSON data for the kinematic evaluator, not Python programs,
plugins, or remote policy packages. Start from [the car example](examples/car_rule_policy.json)
or [the pedestrian example](examples/walker_rule_policy.json). Neither is a
road-safety policy.

The exact top-level fields are `schema: "opg.rules.v1"`, `role` (`car` or
`walker`), `rules`, and `fallback`. Each rule has `when` and `action`.
The interpreter uses the action for the first matching rule or the fallback
if none matches. Provide at most 16 ordered rules; each rule has one to four
predicates, all of which must hold. Zero rules gives a constant fallback.

A predicate has `field`, `op`, and a finite numeric `value`. Operators are
`lt`, `le`, `eq`, `ge`, and `gt`. Fields are `tick`, `car_goal_x`,
`walker_goal_y`, and each role's `x`, `y`, `yaw`, and `speed` (for example,
`walker.y`). Positions are in metres, yaw is in radians, and speed is in
metres per second. `tick` is the fresh evaluator observation tick, not the
recording tick. Rule tables do not keep memory or use randomness.

Both rule actions and fallback require the exact [role fields and bounds](PROTOCOL.md)
already used by the evaluator. JSON keys must be unique; unknown keys, invalid role
actions and non-finite numbers are rejected. Spec files are limited to 32 KiB.
Numbers are normalized as finite IEEE-754 binary64 values; use ordinary-sized
thresholds. The local identifier is `rules-v1:<SHA-256>`, computed from sorted,
compact canonical JSON. Formatting and numeric spelling are not identity;
rule ordering is. The hash identifies the table, not its author or its safety.

From Python, read a file in binary mode with `load_spec(stream)` and pass
`compile_spec(spec, "car")` as `car_policy` to `opg.evaluate.run` (or the
walker equivalent). No code, expressions, paths, modules, or network resources
can be supplied by the table.
