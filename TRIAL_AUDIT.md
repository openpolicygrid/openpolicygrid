# Audit the first tick of a paired trial

After a local `opg server --paired-start` run, close the server normally and
audit its recording:

```sh
opg trial-audit paired.jsonl --receipt paired-receipt.json
```

The receipt is optional. The audit reads the whole trace, including its ordered
ticks and structural checks. It requires a paired-start kinematic manifest and
tick 1 with distinct car and pedestrian actors and an explicit applied command
for each accepted after tick 0. A deliberate neutral command can count; a
fallback or held command cannot. A header-only recording describes a room with
no recorded start, not proof of a synchronized trial.

The JSON reports the status, exact trace hash, frame count, first simulation
tick if established, and optional receipt result. It does not reveal actor
IDs, actions, or local paths. Exit 0 means the paired start is recorded and any
requested receipt matches the audited bytes. Exit 1 means the start is not
established or the requested receipt does not match. Exit 2 means the trace or
requested receipt was unreadable or the receipt was malformed. The status
`paired_start_recorded` describes the trace itself; check the separate
`receipt_status` and exit code when a receipt is requested.

This checks first **simulated application**, not simultaneous key presses,
live browser behavior, authentication, physics, or recording completeness.
The local receipt is unsigned. The audit doesn't change any files or run
either policy.
