# Crosswalk keyboard and screen-reader checklist

**T15 gate pending.** Record keyboard and screen-reader observations in a
two-person rehearsal with a driver and a pedestrian in the local paired-start
room. The scripted harness covers controller behavior, generated playback,
and ended-state logic, including HTTP 503, listener loss after clean evidence,
and listener loss with no evidence. The human observations below are pending.

Record the date, build revision, browser, and screen reader. For each role,
mark each item as observed, missed, or untested and note what the participant
said or did before receiving help.

- [ ] **Before Ready.** Using the keyboard alone, find the role, Waiting
  status, tick 0, crossing goals, and visible arrow-key mapping. With the
  screen reader, find the same text and describe the road and crossing axes.
  Have each participant explain the task in their own words. The car drives
  along the road past the crossing. The pedestrian uses the marked crossing
  to reach the opposite side. Hold a movement key before activating Ready
  and record whether the participant notices that the map stays at tick 0.
- [ ] **Ready and Leave.** For each role, use Tab and Enter or Space to
  activate Ready. With no arrows held, expect brake or stop. With arrows
  held, expect the current input to be staged. Look for “Staged submission:
  tick 1” and “Staging acknowledgment: tick 1” while the map stays at tick 0
  and the room waits for the other role. Have the other seat leave during
  staging and check that both fields return to “none” for the remaining seat.
  Re-admit the other role and submit fresh Ready actions from both seats.
  Check that the status becomes Live once tick 1 has run. Record whether
  each participant finds or hears the readiness and Live status changes.
- [ ] **Leave during a strict trial.** After tick 1, have the participant
  find the warning associated with Leave seat and the role buttons. Ask
  what happens if they leave or switch roles. Either releases the seat and
  interrupts the strict trial, making it ineligible for comparison. Activate
  Leave seat with the keyboard and look for “Role: Spectator” and “Seat
  released. Trial outcome unconfirmed.” Verify the termination evidence for
  the started trial and its `actor_left` reason separately.
- [ ] **Live keys and timing.** Try steering, accelerating, and braking as
  the car and the four map directions as the pedestrian. Release one of two
  held arrows and check that the remaining input is still shown. Record
  whether the participant can find and explain the current input, “Last
  live submission target,” “Last live queue acknowledgment,” and map tick.
  Ask how they would tell that the room applied an action. Record whether
  they distinguish their intended input, the submitted target, the room's
  acknowledgment, and the action applied in the trace. Check one actual
  applied tick for each role.
- [ ] **Focus loss and disconnect.** While moving, switch focus away and
  return without making a new keypress. Check for neutral input. A staged
  action can survive focus loss while its seat remains valid. In separate
  runs, drop the connection and invalidate the controller's seat. Record
  the visible status, the screen reader's announcement and timing, and
  whether the participant understands that control was lost and the
  trial outcome is unconfirmed. Rejoin where the room permits it, and
  record the restored role and fresh command fields.
- [ ] **Ended states.** Record exactly what each participant sees and hears
  for a stopped response, a listener that closes without termination
  evidence, and an end accompanied by clean or interrupted termination
  evidence when available. Ask whether the room ended, whether the trial
  outcome is known, and what evidence supports their answer. Mark any
  unavailable case untested. The shipped server writes termination
  reasons to a local sidecar after HTTP shutdown and does not deliver
  them to the browser today, so clean or interrupted outcomes appear in
  the browser only when a reason-bearing response exists; without one
  the page shows the outcome as unconfirmed. Delivering termination
  evidence to the browser is a T15/runtime wiring item. The harness
  supplies that evidence to the page with scripted responses. After the
  room ends, start a fresh room at the same address and check that the
  page returns to Waiting or Live and the role buttons work again
  without reloading. Recovery is judged on the whole evidence set,
  not on delivery order: snapshots and stop responses received while
  the page is Ended are adjudicated together as a chain of rooms in
  tick order. A snapshot starts a room when it shows tick 0 or a tick
  below the current final tick; a stop reporting a tick at or after
  that snapshot's tick ends that room and sets the final tick to the
  stop's tick; a stop reporting a tick below the previous final tick
  that no snapshot claims implies an intermediate room that recovered
  below the final tick and ran to the stop's tick. Stop multiplicity
  counts in chain order: each stop at or below the current final tick
  consumes one room generation as an implied intermediate room, so
  two stops at tick 4 after a final tick of 10 imply two rooms ending
  at 4 and a snapshot at tick 3 starts a third room and recovers on
  its first snapshot, while a stop requested before that snapshot
  and reporting a tick above the previous final tick belongs to the
  ended room: it raises the final tick to its corrected value and
  never ends the new room, so a room displayed at tick 10 whose
  delayed capture status then reports tick 12 still recovers into a
  room at tick 2 in either delivery order. The outcome — the
  final tick, and whether the page recovers — is identical for every
  delivery order of the same snapshots and stops: with a previous
  final tick of 10, a tick-2 snapshot and a tick-4 stop leave a
  final tick of 4 whichever arrives first, so a later room at tick 5
  stays Ended and one at tick 3 recovers; adding a tick-7 stop
  leaves a final tick of 7, so a later room at tick 5 recovers.
  Recovery without a reload happens only when the stop was
  confirmed and the chain leaves the snapshot's room live, and it
  applies on whichever receipt completes the evidence — including a
  503 body that only supplies the stop's tick after the snapshot was
  already held, so a room displayed at tick 5 whose held 503 body
  reports a final tick of 10 recovers into a room at tick 7 whether
  the body or the snapshot completes first, because the 503 headers
  recorded the confirmation before the snapshot was requested, and
  the recovered room's map and tick readout show tick 7 immediately
  in either order, with no extra poll. A snapshot requested before
  a 503 confirmation was recorded does not recover on that 503; the
  next snapshot does. Confirmation belongs to the room it confirms:
  when a recovered room stops again before settling, only a
  snapshot requested after that room's own 503 confirmation
  recovers — an earlier room's confirmation never carries over, so
  a tick-0 snapshot requested before the recovered room's 503 stays
  Ended until the next snapshot, and while that room's stop poll is
  still outstanding the snapshot does not enable the role buttons
  even briefly — whether the poll was requested before or after
  the snapshot, and whether it was requested before or after the
  Ended status appeared: any poll for the ended room that is
  still in flight could yet deliver that room's stop. When an
  outstanding poll settles without supplying a stop, the held
  snapshot is judged again at once, so a benign poll never leaves
  an eligible snapshot waiting for a fresh one.
  Confirmation is monotonic for a room: a repeat 503
  reporting the same final tick never revokes a confirmation an
  earlier receipt already granted, so a room at tick 2 stays Live
  when a repeat stop at tick 10 arrives after it. A tickless 503
  confirms only the room it was requested for: once the evidence
  chain has advanced past that room's stop the receipt is spent
  and neither ends nor confirms a later room's stop, whether its
  headers arrived before the replacement room recovered and its
  body only completed afterward, or the whole response arrived
  before the recovery. So a tick-0 snapshot after the replacement
  ends on termination evidence alone stays Ended until the
  replacement's own 503. The same spending applies when the
  replacement room is only implied by its stop: if a
  termination-only stop at tick 4 arrives before any snapshot of
  that room, an earlier room's completed tickless 503 does not
  confirm it, so a tick-3 snapshot stays Ended until that room's
  own 503, and the snapshot after that confirmation recovers.
  That room's own tickless 503 confirms it at its implied tick —
  the reference stays at tick 4 rather than dropping to the
  candidate's tick — so the fresh tick-3 snapshot recovers in
  every delivery order. Binding is predecessor-first: a
  tickless 503 requested after an implied room's stop but
  before a later room's stop confirms the implied room, never
  the later room, so the later room stays Ended until its own
  confirmation whichever response is delivered first. When
  two tickless 503s compete, the earliest delivered receipt
  confirms the predecessor and the next receipt confirms the
  room it ends, never the reverse: a snapshot requested
  before that second receipt stays Ended even when the
  earlier-delivered receipt was requested after it. The
  earliest receipt governs even when it was requested after
  the candidate snapshot it precedes in delivery: a receipt
  requested before a room's first snapshot but delivered
  after that room's own receipt confirms the predecessor,
  never the room, so the room stays unconfirmed until its
  own later receipt. Binding spends on the earliest
  unconfirmed room in the whole chain, not only the
  immediate predecessor: with two implied rooms ending at
  ticks 6 and 5 before a tick-3 snapshot, three receipts
  confirm the tick-6 room, then the tick-5 room, then the
  tick-3 room, so a snapshot requested at the third
  receipt's sequence stays Ended and the next recovers —
  and the same holds when the earliest unconfirmed room
  is the base room itself. A receipt requested after an
  implied room that ran past its predecessor's final tick
  confirms that implied room, never the predecessor: a
  room ending at tick 6 followed by an implied stop at
  tick 8 and a tick-9 snapshot recovers on the receipt
  requested after the tick-8 stop. The same close applies
  when the later room ran past the implied room only by
  its corrected final tick, and it is the first later room
  past the final tick that closes it, even when a room in
  between recovered below it: implied rooms ending at
  ticks 6 and 4 before a room ending at tick 3 with a
  corrected final at tick 8 leave both implied rooms
  closed at the tick-3 room's first snapshot, so its
  receipt confirms it and the next snapshot recovers. A
  receipt requested after the next room's first snapshot
  belongs to that next room even when it was requested
  before the room before it ended, and two receipts
  requested after that snapshot end the two rooms in
  delivery order, never request order. The close holds
  however many rooms later the receipt arrives: a room
  that ran past an implied room closes it at its first
  snapshot even after that room is itself confirmed, so
  a later room's own receipt confirms the later room
  and the next snapshot recovers instead of the receipt
  being spent on the already-closed implied room. A
  stop requested before a room's first snapshot can
  still be that room's ending stop when no earlier room
  consumed it, and its tick closes earlier implied
  rooms the same way. Snapshots delivered out of
  request order still count: a room's first snapshot
  delivered after its continuation snapshot still fixes
  its start boundary, so receipts requested between the
  two belong to that room. And a snapshot requested
  after a tickless receipt was delivered never raises
  the final tick that receipt is judged against: the
  receipt binds at the room's last known tick when it
  was delivered, so a room below its predecessor's
  final tick at that moment stays live and recovers on
  the later snapshot. Once
  that implied room is confirmed — including by a loss whose
  record migrated with its boundary when a delayed report
  joined it, or by a loss contradicted by the recovery
  room's continuation snapshot — a tickless 503 requested
  after the later room's stop instead confirms the later
  room, and the next snapshot recovers: when the recovery
  room continues past the failed poll before its receipt
  arrives, the receipt ends the recovery room rather than
  being spent on the loss-confirmed predecessor. Each room keeps its own confirmation
  across successive rooms: a tickless 503 requested after
  the next room's first snapshot belongs to that next room
  and is never spent confirming the room before it, so
  when two rooms in a row each end on termination evidence
  followed by their own tickless 503, each successor
  recovers on its predecessor's receipt. A
  connection loss likewise confirms only the room whose poll
  failed: when later implied rooms' stops intervene, a
  snapshot below their final tick stays Ended until the last
  implied room's stop is confirmed by its own evidence.
  Successive implied rooms each keep their own loss
  confirmation, keyed by that room's stop: a later implied
  room's loss neither re-arms nor erases an earlier implied
  room's confirmation, and recovery past each implied room
  is gated on that room's own evidence. One room keeps one
  loss record however its stop reports arrive: a delayed
  same-tick report joining the room re-arms that room's
  single record rather than splitting it, so recovery past
  the room still requires a snapshot body received after
  the confirming loss. Stop evidence is identified by kind
  as well as by request: when one response carries both a
  snapshot starting a room and a termination ending the
  next, the first room's stop remains unconfirmed until
  its own evidence arrives — the second room's loss never
  confirms the first, and recovery past each room is gated
  on that room's own confirmation.
  A loss confirmation follows its room's identity, not the
  stop reports that happened to be visible when the poll
  failed: when a late snapshot splits what looked like one
  room into two, the loss confirms only the room it belongs
  to and the later room stays Ended until its own
  confirmation arrives; when a corrected final tick replaces
  a room's synthetic stop evidence, the room's loss
  confirmation still applies and the next snapshot recovers.
  Further stop reports of that same room do not displace its
  loss confirmation: a room that recovers at tick 2, loses
  its connection, and then also reports a corrected final
  tick of 5 still recovers into a fresh tick-0 room on the
  loss, and the same holds when the room's tick-2 termination
  was requested before the failed poll but delivered after
  it.
  Likewise, while a recovered room's own
  poll is still outstanding, an older room's delayed 503 does
  not enable the role buttons; the held snapshot is judged
  again when that poll settles.
  When
  two stops at tick 4 were both requested before a candidate
  snapshot, their tick evidence alone implies two rooms ending at
  4, so the candidate at tick 3 recovers and one at tick 4 stays
  Ended in every delivery order — and while either stop's body is
  still in flight, or its poll still outstanding, the candidate
  holds Ended with the role buttons disabled at every step, so a
  tick-4 candidate never goes Live even briefly before a body
  supplies tick 4; the tick-3 candidate recovers once both bodies
  have settled. A fresh staging room at
  tick 0 likewise recovers even after a staging end at tick 0, so a
  fresh staging room at tick 0 recovers even after a staging end at
  tick 0. A snapshot that was already in flight when the Ended
  status appeared is never part of the set and must never revive the
  page. A 503 is recorded as stop evidence when its headers arrive,
  before its body is read, so a snapshot completing while its own
  room's 503 body is still in flight never re-enables the role
  buttons; the body
  only supplies the stop's tick afterward, and a 503 whose body
  cannot be parsed still counts as a stop with the room's last known
  tick as its final tick. The final tick is the termination
  record's last tick or the `snapshot_tick` supplied by `/status`
  when a stop response carries one, and otherwise the last tick the
  page displayed; for example, a room last displayed at tick 5 whose
  stop reports tick 8 recovers into a fresh room at tick 7.
  Final-tick evidence that arrives after the Ended status appeared,
  from a request made before it, still raises that room's final
  tick: a room displayed at tick 5 and ended by a tickless stop
  whose delayed status then reports tick 8 recovers into a fresh
  room at tick 7. The final tick never drops below the last
  displayed tick, so a stale report below it does not lower the
  final tick. Final-tick raises belong to the room the stop was
  requested in: a delayed stop from an older room never raises the
  current room's final tick and never ends a recovered room, so an
  older room's delayed final tick of 10 cannot revive a recovered
  room that is still running at tick 6. Stop confirmation is a 503
  response requested for the room whose stop it confirms — a
  delayed 503 from an older room neither confirms the current stop
  nor authorizes recovery for it, and each room's confirmation
  governs only the recovery that replaces that room — or a
  connection failure (the listener
  refused or closed the connection, so no response was received) on
  a request made after the Ended status appeared; a request timeout
  alone is not confirmation, because a slow server is not a stopped
  room. A connection failure confirms the stop only while no
  snapshot body has completed after it was received, counting body
  completion at completion time rather than when the response
  headers arrived: an intermittent failure between a snapshot's
  headers and its body is contradicted by that body completing and
  does not invalidate the snapshot, so recovery completes on the
  first snapshot body that completes after the failure, while a
  current-generation 503 confirmation is unconditional and distinct
  from the loss gate, and a snapshot requested between a connection
  failure and a later 503 still never revives the page. A response that arrives with a
  body the page cannot parse is a protocol error, not a connection
  failure: the page ignores that response, stays Live with the role
  buttons enabled, and the next good poll proceeds normally.
  Snapshots carry no room identity, so a fresh room already above
  tick 0 and at or beyond the final tick cannot be told apart from
  the ended room; the page stays Ended and needs a reload in that
  case, including the tick-equality boundary where the fresh room
  has reached exactly the previous room's final tick (a room at
  tick 7 after a final tick of 7). Record which case occurred. A
  genuine stop of the recovered room does end it: a stop response
  to a request made after the recovery snapshot was requested,
  reporting a tick at or after the recovered tick — including a
  tick equal to the previous final tick — or stop evidence whose
  tick is at or after the recovered tick and below the previous
  final tick, returns the page to Ended. Stop evidence requested
  before the recovery snapshot belongs to the ended room: a tick
  above the previous final tick raises that final tick and the
  recovery proceeds below it, and tickless evidence does not end
  the recovered room at the moment of recovery; the next poll
  cycle ends the new room if it has stopped. One residual is
  expected behaviour, not a failure: a fresh room reaching exactly
  the previous final tick stays Ended and needs a reload, as
  above. A connection failure after the page has recovered and
  seen the new room live returns the page to Ended with the outcome
  unconfirmed and the role buttons disabled; if the failure was
  merely transient, the same room recovers as a continuation on its
  next snapshot at or after the last live tick, with its final tick
  unchanged, while a fresh room after a genuine stop recovers only
  on a tick restart. Continuation belongs to the room whose poll
  failed: once a fresh room has recovered, the earlier room's
  continuation is retired, so when the fresh room later ends on
  termination evidence alone, a snapshot at or after the earlier
  room's last live tick stays Ended with the role buttons disabled
  until the fresh room's own stop is confirmed — the role buttons
  never enable while the banner reads Ended. Continuation is
  valid only while the room whose poll failed has no stop report
  of its own: once that room's termination record or 503 arrives
  — at any final tick, including a tick below the next snapshot
  or below the failed poll's tick, and whether it was requested
  before or after the failure — the room is genuinely stopped,
  continuation is void, and the next snapshot stays Ended with
  the role buttons disabled at the room's final tick; it is
  judged as a fresh-room candidate and recovers only on a tick
  restart after the stop is confirmed, never by continuing past
  the termination. A connection failure confirms only its own
  room's stop: when later stop reports imply further rooms, the
  failure grants no recovery past those rooms' unconfirmed
  stops, however many snapshots arrive and whatever their
  ticks — the failed poll's report stays bound to its own
  room through every re-judging of the evidence, never
  becoming a later room's stop or corrected final tick, so a
  second or third tick-0 snapshot, or one at a higher tick,
  stays Ended exactly like the first until the last implied
  room's own 503 confirms it. A termination record delivered
  by a poll requested before the room recovered still ends
  that room and voids its continuation the same way. A delayed connection
  failure from an earlier room — requested before the current
  room recovered, delivered after — never ends the room now
  live: the page stays Live with the role buttons enabled. A
  connection failure is bound to the room live when its poll
  was requested, not to the room the evidence chain ends at
  when the failure lands: a held poll from a room that has
  since ended, rejected after later rooms' stops have
  advanced the chain, confirms only its own room, so the
  next snapshot stays Ended until the last implied room's
  own 503. Likewise every continuation record is keyed to
  its own room: an earlier room's termination record voids
  only that room's continuation, so a fresh room whose own
  poll later fails transiently still recovers as a
  continuation on its next snapshot. The continuation snapshot is held to the same
  outstanding-poll rule: while a poll for that room is still in
  flight it does not re-enable the role buttons, and it applies
  when the poll settles unless the poll delivered the room's stop
  — a room displayed at tick 2 whose tick-3 snapshot arrives while
  its tick-3 stop poll is outstanding stays Ended, and the tick-0
  snapshot requested after that 503 fully settles recovers, in
  either delivery order. If the status returns to Live or the role
  buttons re-enable after an Ended status without the recovery
  conditions above, or the page stays Live with the role buttons
  enabled after the recovered room stops and its listener closes,
  record it as a failure.

The default paired browser test uses a non-strict room. For the scripted strict
exit check, start a fresh server with `--paired-start --strict-paired-continuity`
and `--termination` pointing to a new file. Pass that same path to
`node tests/browser_controls_harness.cjs http://127.0.0.1:8765 paired-strict /path/to/termination.json`.
