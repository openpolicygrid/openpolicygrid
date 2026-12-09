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
  without reloading. Recovery without a reload happens only when all
  of these hold: a snapshot requested after the Ended status appeared
  shows tick 0 or a tick below the ended room's last tick (so a fresh
  staging room at tick 0 recovers even after a staging end at tick 0),
  and the stop was confirmed by a 503 response or by a connection loss
  on a request made after the Ended status appeared. Snapshots carry
  no room identity, so a fresh room already above tick 0 and at or
  beyond the ended tick cannot be told apart from the ended room; the
  page stays Ended and needs a reload in that case. Record which case
  occurred. A snapshot that was already in flight when the Ended
  status appeared must never revive the page, and a delayed stop
  response from before a recovery must never end the recovered room:
  if the status returns to Live or the role buttons re-enable after
  an Ended status without the recovery conditions above, or the page
  returns to Ended after recovering without the new room stopping,
  record it as a failure.

The default paired browser test uses a non-strict room. For the scripted strict
exit check, start a fresh server with `--paired-start --strict-paired-continuity`
and `--termination` pointing to a new file. Pass that same path to
`node tests/browser_controls_harness.cjs http://127.0.0.1:8765 paired-strict /path/to/termination.json`.
