# Strict paired trial continuity

Use the local kinematic room when you want the recorded trial to stop if
either of the original controllers drops out after tick 1:

```sh
opg server --paired-start --strict-paired-continuity \
  --trace session.jsonl --termination termination.json
```

Before tick 1, a controller leaving or its lease expiring clears **both**
ready actions. That does not count as a trial interruption. Both seats must
submit fresh ready actions before the room starts. A replacement still has
to satisfy the room's existing admission rules (including any seat invites).

After tick 1, an authenticated leave or either controller's five-second
monotonic-clock lease expiring stops the whole room before another step. A
late observation or action cannot revive an expired lease. Missing actions
alone are not disconnects: while both leases remain live, normal command hold
and fallback behavior still applies. This mode never starts another pair in
the same room.

The optional termination JSON is written to a **new, distinct** file only
after the trace closes and the engine cleans up successfully. It includes
`termination_schema: 1`, `kind: "opg_paired_trial_termination"`, `last_tick`,
the SHA-256 of the exact JSONL trace bytes, and:

| Field | Values |
| --- | --- |
| `stage` | `staging` if no step was recorded; `started` otherwise |
| `reason` | `actor_left`, `lease_expired`, or `graceful_stop` for an ordinary shutdown |

There is no terminal row in the trace and the optional `--receipt` retains
its existing local clean-stop meaning. A clean interruption means the file
was closed normally, not that the trial completed its goals. Neither file is
signed or establishes that the trial was valid or safe.

To check a termination sidecar, also record a clean-stop receipt with
`--receipt receipt.json`. Verify the three files together:

```sh
python -m opg.termination_verify session.jsonl receipt.json termination.json
```

A match means the receipt and sidecar agree on the trace bytes and last tick,
and the trace supports the declared paired trial stage. The reason is reported
metadata, not independently established: the same recording cannot prove that
strict mode was enabled or why a controller stopped responding.
