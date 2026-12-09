# Browser room tools

Run a local room with trace recording, for example `opg server --trace session.jsonl`.
Open the local room and spectate, drive, or walk as usual.

- **Role slots** shows whether each slot is unclaimed, joining, or active (manual
  or policy) with a separate read-only status check once per second. It does not
  reserve a role or affect control. A slot can change before you try to join.
- **Bookmark displayed tick** remembers the tick shown on the crosswalk map.
- **Bookmark confirmed candidate** remembers the exact tick from a separate
  read-only readiness check about once per second. The room confirms a written
  kinematic snapshot with two supported pre-goal actors that have each applied
  a command during their current pairing. This tick can differ from the map.
  Confirmations expire quickly and clear on local role transitions or failures.
- Up to 32 distinct positive ticks are kept in this page's memory, sorted
  numerically for copying with **Copy ticks**. If clipboard access is not
  available, the page selects the text for manual copying.
- Keep the tick list with the trace from that exact room run. Reloading the page
  loses the bookmarks; bookmarks do not go to the server or enter the trace.
  They do not change controls, and are available while spectating too.

Stop the room cleanly to finish the trace, and pass the tick list to
`opg encounter-plan --at` along with that trace and your comparison settings.
A displayed bookmark is not evaluated by the room. A confirmed bookmark is
preliminary until the saved trace is available and passes offline validation.
The plan rejects ticks that are missing, unsupported, or lack paired applied
commands. The browser tools report neither physical contact nor safety.

### Save an exact capture ticket

Click **Save capture ticket** to download a small local JSON file from the
live room. This checks the room again, so the ticket may use a newer tick
than the readiness panel. The feedback reports the exact tick returned.
If the room has no eligible frame yet, wait until both roles have acted
and click again. No trace or controls are sent with the ticket request.

Keep the ticket with the room's saved trace. After a clean stop, verify
that the exact frame still matches with
`opg capture-resolve TRACE capture-ticket-TICK.json`. This identifies a
local recording and eligible frame, not physical contact or safety.
See [CAPTURE_TICKET.md](CAPTURE_TICKET.md).
