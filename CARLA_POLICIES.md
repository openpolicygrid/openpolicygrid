# Scoped local policies for a CARLA episode

The guarded Python session from [CARLA_SESSION.md](CARLA_SESSION.md)
accepts trusted Python callbacks. These optional wrappers let a callback use
an existing decision table or the v1 [private pipe protocol](POLICY_STDIO.md).
Neither wrapper connects to a simulator, imports external model code, or
starts a subprocess. A real CARLA run and transfer of any trained model
remain unverified.

- `compile_carla_rule(spec, role, plan=plan)` creates a new declarative
  callback. Use the existing live rule format. The axes are still the
  CARLA world directions, but policy `x` and `y` are relative to the plan's
  crosswalk center, not native map origins. Goal fields are unsupported.
  If the table references an absent peer, the live rule adapter supplies
  the role's neutral brake/stop; the callback's `neutral_missing_count`
  distinguishes this from the table's actions. `policy_id` identifies the
  rule, not its plan, projection or author.
- `make_carla_wire_callback(wire, role, plan=plan)` takes a fresh,
  caller-owned same-role `PolicyWire`. Manage the wire and descriptors
  yourself; the wrapper does not open or close them. Only projected ego/peer
  fields, road geometry and the local observation tick are exchanged.
  Native frame and actor identifiers are not sent. Explicit v1
  `action: null` returns neutral brake/stop for that step, and increments
  `abstentions`. Malformed responses and deadlines abort the callback;
  they do not silently become neutral commands.

Construct fresh callbacks for each episode. The neutral priming tick happens
before either callback. The first observation is local tick 0, and the
last is `plan["horizon_ticks"] - 1`. Each role receives one observation per
tick; native frame IDs must also advance by one. A callback rejects the wrong
role, nonconsecutive ticks or frames, any reuse after failure, and calls
beyond the horizon. Track the plan digest, projection schema and declared
controller separately if comparing runs. See [CARLA_OBSERVATION.md](CARLA_OBSERVATION.md)
for the coordinate contract and observation limitations. Sharing an input
format does not establish equivalent dynamics, visibility, camera imagery,
real-time behavior or safety.
