# Create a sanitized local preview support summary

Run this after a private `capture-policy-room` session ends:

```sh
opg preview-support session-private
```

The command reads a fixed set of local artifacts and prints a short JSON
summary. It does not change the session, use the network, or send anything.
You can review and copy the JSON yourself if you want help. Never copy the
entire session: the recording and case can contain private source information.

The summary can distinguish:

- `case_ready`: the recording, captured ticket, and offline case agree.
- `no_start`: the verified recording ended before the paired first tick.
- `interrupted`: after the first paired tick, the verified termination
  artifact reported departure or lease expiry.
- `no_eligible_capture`: the room stopped normally and both launcher reports
  say the sampler did not observe a ticket. This does not mean no eligible
  frame ever existed.
- `capture_failed` or `case_failed`: the recording verifies, but the launcher
  reported a capture error or a failed case build. For a case-build failure,
  the saved ticket also verifies.
- `unavailable` or `inconsistent`: required evidence could not be read, or it
  did not agree. No recording state or tick count is asserted.

Only fixed state values and a verified recorded tick count are emitted.
The output excludes paths, labels, digests, raw trace/ticket data, actor IDs,
invitations, credentials, and error text from disk. Checks establish local
agreement, not authenticity or the physical cause of an interruption. Exit
status is 0 for a classified local outcome, 1 for inconsistent evidence, and
2 for unavailable evidence.
