# Record one caller-owned external crossing arm

Freeze the external role, shared starting poses, counterpart action, and labels:

```sh
opg external-crossing-plan plan.json --seed 13 --role car --baseline first --candidate second
```

The command for one arm is
`opg external-crossing-arm PLAN {baseline,candidate} OUTPUT [--reply-timeout SECONDS]`.
Use a new local output directory. The controller must already be started by
the caller, which connects two private POSIX pipes:

| Writes | Reads |
|---|---|
| OPG standard output (observations) | Controller's request input |
| Controller's reply output (actions) | OPG standard input |

OPG sends only protocol JSONL on standard output while running and sends
diagnostics to standard error. Use the existing `opg.policy-stdio.v1` protocol:
for each observation return one action response with the same request ID, tick,
and role. The controller receives role-scoped simulated poses, not actor tokens
or HTTP endpoints. No controller path, command, credentials, or address belongs
in the plan. OPG starts only its own loopback kinematic server. The other role
is a separately joined scripted session using the frozen counterpart action.

The first request is a tick-zero staging observation. Each later reply is
eligible only for its immediate next tick. A response that is too late, an
abstention, malformed reply, closed pipe, interruption, missing observation,
held command or fallback invalidates the arm. Reply exchanges have a bounded
deadline (30 ms by default), but even a reply before that deadline can miss the
room's next tick. Run latency-sensitive arms on a trusted local machine;
increasing the pipe timeout cannot make a stale action eligible.

A clean result requires all 90 scored ticks to have freshly applied commands
for **both** roles. OPG checks the applied commands against acknowledged
actions, the scoped observations against the preceding geometry, and the
measured positions against kinematic replay. A few unscored frames after the
fixed measurement window can be present in the trace.

The private output archives `plan.json`, `live-start.json`, `trace.jsonl`,
`receipt.json` and `termination.json`. Only verified arms get
`external-crossing-arm.json`, binding the plan and artifact digests, declared
label, fixed counterpart, command counts, and outcome metrics. A failed arm
can leave diagnostic artifacts but has no arm manifest. Running one arm does
not produce a baseline-versus-candidate comparison.

The label is not authenticated controller identity. The files are editable
unsigned local evidence. Measurements are for kinematic simulation, not human
causal inference, collision clearance, or real-world driving safety.

## Run both arms with fixed example controllers

From the repository checkout on a POSIX host:

```sh
python -m examples.external_crossing_demo ./external-crossing-demo --role car --seed 13
```

This example freezes a plan, starts one checked-in controller process for each
arm, records both arms, and verifies the matched comparison before writing
`comparison.json`. The baseline car applies constant brake. The candidate
switches to throttle when its scoped observation shows the walker above
the example threshold. To test the other direction, use `--role walker`:
the baseline stays still and the candidate changes walking speed based on
the scripted car's position. These inputs demonstrate the protocol, not
safe driving or walking strategies.

To adapt the setup for your own **trusted local controller**, use the
example's `_run_arm` wiring as a reference in your own launcher. Create two
pipes for each arm; connect the controller's request reader to the OPG
observation writer, and its reply writer to the OPG response reader. Close
the supervising process's copies of all four ends after starting both
processes, or EOF may never reach a peer. Keep controller and OPG
diagnostics on standard error, set deadlines, and reap both processes if
either fails. Keep the controller command in your own launcher, not the
OPG arguments or frozen plan. Run each arm with the same frozen plan and
let the checker validate both completed arm folders before interpreting
the metrics. The demo's controller labels describe its example logic;
they do not validate your controller's executable or identity.
