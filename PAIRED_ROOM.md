# Two independent seats in one local room

`opg paired-room OUTPUT [--seconds SECONDS] [--require-invite] [--strict-paired-continuity] [--save-first-capture]`
starts a kinematic paired-start server on an ephemeral loopback port. Use a new output
directory. The launcher does not open a browser, run a policy, join a seat, or
submit actions.

```sh
opg paired-room ./pair-recording --seconds 60 --require-invite
```

Use the printed URL and have each participant choose one seat:

- **Car:** join as car and select **Ready with current controls**.
- **Walker:** in a separate tab or browser session, join as walker and select
  **Ready with current controls**.

Either seat can instead be filled by a trusted local policy client that joins
the corresponding role and explicitly sends its own first action with
`POST /ready`. For example, start a compatible local declarative policy in
another terminal:

```sh
opg live-rule walker-spec.json --paired-start --port PORT --seat-invites ./pair-recording/.seat-invites.json
```

Use the printed port and omit `--seat-invites` if the room does not require
invitations. When invited, use only the corresponding `invites.car` or
`invites.walker` value from the private sidecar. Each invite is single-use, not
proof of identity or a seat-reconnection mechanism. Do not share the sidecar,
the code for the other seat, or actor tokens. Without invites, either seat can
be claimed by a local client. Do not expose or forward the room outside the
trusted local machine.

The room advances only after both seats stage a valid first action. Until then
there are no ticks. In this default paired-start mode, readiness gates tick
one, not subsequent ticks; leaving after start does not pause the room. Stop
with Ctrl+C or let the timeout expire. After a verified clean stop, the
owner-only output directory contains `trace.jsonl`, its `receipt.json`, and
`paired-room.json`, a summary of the trace hash, frame count, stop reason, and
whether a paired start was recorded. If a seat never readies, expect an explicit
no-start and a clean zero-tick trace. The launcher removes a verified
invitation sidecar after stopping. If it warns that one remains, remove it
locally before sharing anything.

These files establish local paired-start and clean-stop recording state, not
participant identity, human input, policy provenance, successful completion
of a scenario, or safety.

## Strict continuity (opt-in)

Add `--strict-paired-continuity` to end the room if either seat explicitly
leaves or its lease expires **after tick one**. A departure before tick one
clears the staged readiness; without a new valid pair, the room remains
staging-only until stopped. In strict mode, a lease expires when a client
stops sending activity to the server; merely closing a window may not notify
the server immediately. Clients must continue to send observation requests
or actions as appropriate for their role.

Strict clean stops also save `termination.json`. The launcher verifies it
against the trace and receipt before producing the summary. If the room
ended because a seat left or expired, the summary reports
`paired_trial_interrupted` with stop reason `actor_left` or
`lease_expired`, rather than reporting an ordinary stop. A launcher timeout
or signal reports the normal paired-start or no-start status, with
termination reason `graceful_stop`. An unexpected child exit or invalid
termination yields an error and no launcher summary. The termination record
is unsigned local evidence, not proof of who participated or why a client
stopped responding.


## Save the first observed eligible capture (opt-in)

Add `--save-first-capture` to have the launcher poll the local capture
endpoint without joining a seat or renewing any participant's lease:

```sh
opg paired-room ./pair-recording --strict-paired-continuity --save-first-capture
```

The launcher saves `capture-ticket.json` only after an expected clean stop of
a started, non-interrupted room, and only if the ticket resolves against the
exact saved trace and its clean receipt. The saved ticket points to the first
eligible frame the poller actually saw, not necessarily the first eligible
tick in the trace. A very short run may have no observed frame.

When capture is requested, `paired-room.json` reports one capture status:
`saved`, `no_eligible_frame_observed`, `skipped_no_start`,
`skipped_interrupted`, or `failed`. No ticket is written for any non-saved
status. An optional capture failure does not invalidate the clean recording.
Without the flag the launcher neither polls nor saves a ticket, and the
summary has no capture status. This option does not create an offline policy
case or start a comparison.
