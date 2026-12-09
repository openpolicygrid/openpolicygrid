# Export a capture for an offline policy

After stopping the local room, use its trace and the matching downloaded capture
ticket to select an exact starting state:

```sh
opg capture-scenario trace.jsonl capture-ticket.json --seed 3 --ticks 120 > scenario.json
```

The command checks the recording ID, hashes the original captured frame bytes,
and requires a contiguous trace and evidence that both current participants had
applied commands. If validation fails, the command exits with an error and
emits no scenario JSON; shell redirection can still create an empty file.

The output is a standard scenario manifest accepted by
[`opg policy-offline`](POLICY_OFFLINE.md). It contains the two starting poses,
road geometry, evaluation settings, and source tick. It contains no actor IDs,
controls, or recorded trajectories. Exporting does not run a policy. Running
the exported scenario starts a new kinematic simulation; it neither replays the
recording nor establishes real-world behavior. The scenario alone does not
carry the original ticket or trace digest. Keep those separately, and use
[`opg capture-resolve`](CAPTURE_TICKET.md) with the same seed and horizon to
verify the link and recover the scenario digest.
