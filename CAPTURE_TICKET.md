# Bind a capture to a recording

While the local room says capture is ready, save the JSON from the loopback
`GET /capture-ticket` endpoint. This returns the current eligible tick,
which need not be the displayed or bookmarked tick. A conflict response
means no ticket is available at that instant.

```sh
curl --fail http://127.0.0.1:8765/capture-ticket -o capture-ticket.json
# After finishing the run and cleanly stopping the room:
opg capture-resolve session.jsonl capture-ticket.json --seed 7 --ticks 400
```

The resolver checks that the local recording ID matches, the exact captured
frame including its newline matches the ticket, and both current participants
had applied commands during their pairing before or on that frame. It also
checks that the state is eligible as a fresh kinematic start. No policy runs
during resolution. Copy the returned `encounter_args` into an `opg` command,
replacing `TRACE` with your local filename; it carries the exact tick, seed
and horizon. You can also use that tick in an encounter plan.

The ticket contains no account, token, operator ID, path, or actor data. It
is not a signature, timestamp, or clean-stop receipt: it does not bind all
the other trace bytes or prove the tail is complete. Keep the recorded
whole-trace digest or a clean-stop receipt for those distinct checks. Legacy
traces without recording IDs can still be used by the ordinary encounter tools.
This is a local kinematic workflow, not evidence of physical contact or safety.
