# Run a declarative policy in the local room

On the same computer, start a kinematic room and run a controller in another
terminal. Use a fresh trace filename each time:

```sh
opg server --trace live-rule.jsonl
opg live-rule examples/walker_rule_policy.json --seconds 20
```

A second controller can occupy the other slot (e.g. drive the car in the
browser). The JSON rule table chooses the role. The command checks the local
file and the room backend before joining; it accepts only the literal IPv4
loopback endpoint, and does not support CARLA or remote rooms. A status
snapshot is not a reservation. After a confirmed join it attempts release on
normal exit, interruption, or failure; only the room may confirm release.

The interpreter and policy digest match the offline rule table, but
observations and clocks do not. Live observations include only the controller
and nearby actors. If any referenced counterpart field is unavailable, the
adapter sends brake/stop instead of evaluating the table with fake or stale
state. Goal predicates are rejected before joining because the live protocol
does not supply benchmark goal coordinates. The first ready observation maps
to relative tick 0; later ticks retain room-tick gaps. Offline starts reset
from a scenario and see both roles; matching the policy ID does not prove
matching behavior.

On a completed run, stdout is a single JSON report with rule and adapter
versions, content digest, first/last ready room ticks (or null), the number of
neutral decisions caused by a missing actor, and client loop counts. Counts
of accepted and rejected acknowledgments describe the HTTP loop, not which
actions were applied. Compare with a separately recorded room trace to
inspect application. The report does not carry actor IDs, tokens, file paths,
or raw observations.

## Opt in to the paired trial start

In a local room launched with `opg server --paired-start`, run:

```sh
opg live-rule examples/car_rule_policy.json --paired-start --seconds 30
```

Join the other role in the browser or a separate policy process and
explicitly submit its first action. This flag consents to the rule table's
computed action when both slots are staged. Only the actor-scoped
observation supplies pose data; if a peer is outside the observation
range, the existing neutral-on-missing-input rule still applies. The
controller does not restage an action if the pair changes. Restart it
explicitly to stage for the new pairing. The duration includes waiting
for the other role, and an expired staging deadline releases the slot.

The JSON `staging` section separates ready acknowledgment and observed
release from regular submissions. Neither acknowledgment proves the
recorded command was applied; check the saved trace to establish that.
The simulation can apply both first actions at tick one without
synchronizing when the participants read observations or pressed controls.
Without the flag, the normal live policy loop never implicitly readies.

### Assigned seats

When starting a room with `opg server --seat-invites NEW_PRIVATE_FILE`, give
the rule's role an assigned seat with `opg live-rule SPEC --seat-invites
NEW_PRIVATE_FILE`. The file must be regular, owned by the process user, and
not accessible to group or other users. The policy selects its own role from
the file, sends that invite only on admission, and does not include the
invite in its report. Use a trusted local directory and do not share the
file, which contains both invites. The room consumes an invite after one
successful join; restart with a fresh file to issue new invites. This option
can be combined with the explicit `--paired-start` policy handshake.
