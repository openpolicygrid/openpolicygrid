# Local controller protocol discovery

An independent controller can make an unauthenticated **GET /protocol** against
the same loopback room it plans to join. The response is a JSON object with
`name: "openpolicygrid-room"`, `version: {"major": 1, "minor": 0}` and
`scope: "loopback-development"`. It contains static capability metadata:

- `roles` and `modes`: `car` or `walker`, each usable in `manual` or `policy` mode.
- `step_seconds` is the nominal simulation timestep, not a wall-clock guarantee.
  `lease_seconds` is the inactivity threshold while the room continues stepping.
- `action.roles[role].fields` lists the exact fields and their inclusive numeric
  bounds. Send all of them and no extras; booleans and non-finite values are not
  numbers for this protocol. The room clamps a walker's direction-vector length
  to one and sets speed to zero for a zero direction.
- `action.tick_window` specifies inclusive future offsets from the server's
  room tick **when the action is accepted**. Send an integer target tick.
  A previously observed tick can be stale, so an in-window calculation is not
  a guarantee of acceptance. Only one action per actor per tick can be queued.
- For up to `action.hold_ticks` ticks after a command, the room reuses it if no
  new command is queued. Afterward the room uses the advertised role's
  `fallback` command; these are simulator inputs, not safety guarantees.

Treat discovery as a compatibility check before `POST /join`. An integration
that relies on this protocol should stop before joining or sending commands if
discovery is missing, malformed, has a different name, scope or unsupported
major version, or does not advertise the role, mode, fields, or tick window it
needs. Minor releases can add optional metadata; ignore unknown metadata if
all required capabilities still match. A successful response does not show that
the room is ticking, that a role is free, or that a previously joined lease is
valid. Existing controllers may still use their original API calls.

Discovery does not join, inspect actors, refresh leases, or expose any room
state or credentials. Actor-specific operations still use the session bearer
returned by `POST /join`. The protocol is experimental, for local development on
`127.0.0.1` only; it is not a public API or validation of physical controls,
collision detection, timing, or real-world safety.
