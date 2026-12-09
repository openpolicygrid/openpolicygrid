# Run a fresh scenario with an external local controller

A trusted local controller can start `opg policy-offline ROLE SCENARIO RESULT`
as a child with private POSIX stdin/stdout pipes. It uses the same
[JSONL wire contract](POLICY_STDIO.md) as the live bridge, without running a
room, opening sockets, loading model code, or passing any room credentials.
For an example fixture, generate a manifest with
`opg evaluate example --seed 7 --ticks 40 > scenario.json`.

Choose `car` or `walker`. Use `--fixed` to pick a bundled **opposite-role**
policy: car options are `yield`, `assertive`, and `stopped`; pedestrian
options are `gap`, `walk`, and `stopped`. Without a flag, use `yield` for a
bundled car or `gap` for a bundled pedestrian. Spawn a fresh child **and reset
your own controller state** for each run. The program does not reset or
authenticate the external model.

The child emits one scoped observation per simulated step, starting at tick
0, then waits for one matching action response before advancing. The peer
pose is present only within 22 m in the ground plane. No future state,
recorded actions, goals, or actor IDs are sent over the pipe. Both policies
act on the freshly evolved world, so the bundled role can respond to changes
caused by the external role. `action: null` applies a neutral brake or stop
for that step, not a replay or live-room action hold. Malformed, stale, or
late replies fail the run; they are not treated as abstentions. The optional
`--reply-timeout` (default one second) and `--run-timeout` (default 120
seconds) are operational wall-clock bounds, not measured model latency.

With exit 0 the exclusive, new result file contains a versioned report,
canonical scenario SHA-256, choice of opposite policy, decision and
abstention counts, and kinematic evaluator outcomes. Stdout is for requests
only. A failed exchange writes no completed result. The result does not
identify the controller's model, verify its determinism, or measure physical
contact, wall-clock control quality, or road safety.

## Runnable standalone example

Generate a small seeded starting state and let the reference parent drive a
pedestrian alongside the bundled car:

```sh
opg evaluate example --seed 7 --ticks 40 > scenario.json
python -m examples.offline_stdio_controller walker scenario.json result.json
```

Or start from a real saved capture ticket and its exact recording:

```sh
opg capture-scenario practice/trace.jsonl capture-ticket.json --ticks 40 > captured.json
python -m examples.offline_stdio_controller walker captured.json captured-result.json
```

The seeded manifest describes a designed start; the captured manifest uses
positions, headings and speeds from the verified frame. Neither run replays
recorded controls. The bundled peer reacts afresh in both. The example uses a
fixed, small reference controller, not a trained model. It starts only the
fixed OPG offline bridge, imports no OPG SDK, and does not open a room or
write over an existing result. Use new output filenames.
