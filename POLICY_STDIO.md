# Connect your own local controller over stdin and stdout

Run the room on the same computer, then have your trusted model process
start `opg policy-stdio car` or `opg policy-stdio walker` with **private pipes**
for stdin and stdout. Open the normal browser page to take the other role.
OpenPolicyGrid launches no model code, accepts no executable to run, and adds
no network listener. POSIX private pipes are required for the bounded exchange.

```sh
python -m opg server --trace stdio-trial.jsonl
# In another terminal, run the dependency-free deterministic example:
python -m examples.stdio_controller walker
```

Each UTF-8 JSON line from the bridge requests one decision. A frame is
limited to 4096 bytes including the newline:

```json
{"schema":"opg.policy-stdio.v1","type":"observation","request_id":1,"tick":5,"role":"walker","ego":{"role":"walker","x":0,"y":-6,"yaw":0,"speed":0},"nearby":[],"road":{"half_width":4,"crossing_x":0,"crossing_half_width":1.6}}
```

Write back a single JSON line and flush it. Echo that request's ID, tick,
and role. No other request is outstanding.

```json
{"schema":"opg.policy-stdio.v1","type":"action","request_id":1,"tick":5,"role":"walker","action":{"dx":0,"dy":1,"speed":0.75}}
```

Use `action:null` to explicitly withhold an ordinary command. Withholding
does not override any actions already queued in the room. A malformed,
late, or mismatched response ends the bridge without retrying the old action,
and the client attempts to leave. The room may also reject a timely reply
if its target tick is no longer valid. Adjust `--reply-timeout` and
`--lead-ticks` for your model, but neither is a latency guarantee. The bridge
stdout is protocol-only; it writes sanitized diagnostics and final client-side
acknowledgment statistics to stderr. Actual commands applied by the room are
in the trace, not established by the client report.

The bridge forwards only the actor's scoped poses, road and clock, without
actor IDs, tokens, file paths, camera frames or full world state. Use
`--seat-invites FILE` for your own role's private invite if the room enforces
seat assignment. In a `--paired-start` room, explicitly opt in with the same
flag on the bridge; answer its tick-zero request with a real first action,
not `null`, to stage. The example is a deterministic controller, not a
demonstration of a trained policy or validation of human/browser behavior,
CARLA physics, or driving safety.

## Recognize a verified planned room stop

For a strict paired run, optionally give the bridge the local recording directory
before it joins. For a `capture-policy-room session-private ...` launcher, pass
the following bridge options through your caller-owned pipe setup:

```sh
opg policy-stdio walker --port PORT --paired-start --seconds 75 \
  --verify-room-stop session-private/recording
```

Keep the bridge and controller alive until the strict room stops. **Stop the
room launcher first** (Ctrl+C there, or let its room deadline expire), not the
policy process or its pipes. Allow a longer duration for the bridge than for the
room. Follow the normal paired-start handshake, including a real tick-zero
response. No behavior changes unless the option is supplied.

After observing its own started actor, a lost HTTP connection or the room's
exact `503 {"error":"Simulation stopped"}` reply to an authenticated observation
or action can trigger verification. Other HTTP refusals remain errors. The
bridge waits briefly for `trace.jsonl`, `receipt.json`, and `termination.json`.
It reports `verified_graceful_room_stop` only when these local artifacts agree,
show a started graceful stop, and match the registered seat in the first frame
and its most recently observed pose. The files remain private and unsigned; this
is not controller authentication or proof of action application. A missing
or mismatched recording, interruption, prestart loss, controller EOF or bad
reply, and a bridge deadline before the room closes remain errors. If a
transport loss or stop response cannot be bound to the recording, the bridge
exits nonzero and asks you to verify the recording separately.
