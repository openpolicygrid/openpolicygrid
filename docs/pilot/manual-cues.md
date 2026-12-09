# Crosswalk keyboard and screen-reader checklist

**T15 gate pending.** Human comprehension remains untested. Passing the
scripted harness checks controller behavior only. Record these observations
in a two-person rehearsal with a driver and a pedestrian in the local
paired-start room.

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
  held arrows and check that the remaining input is still shown. Ask the
  participant to explain the current input, “Last live submission target,”
  “Last live queue acknowledgment,” and map tick. A staging acknowledgment
  means the room is holding the first action for tick 1. A live queue
  acknowledgment means the room queued a live command. Use the trace to
  check which action was applied.
- [ ] **Focus loss and disconnect.** While moving, switch focus away and
  return without making a new keypress. Check for neutral input. In a
  separate run, interrupt the connection or expire the seat. Record the
  status and whether the participant understands that control was lost.
  Rejoin where the room permits it and check the role and fresh command
  fields. A staged action can survive focus loss while its seat remains
  valid.

The default paired browser test uses a non-strict room. For the scripted strict
exit check, start a fresh server with `--paired-start --strict-paired-continuity`
and `--termination` pointing to a new file. Pass that same path to
`node tests/browser_controls_harness.cjs http://127.0.0.1:8765 paired-strict /path/to/termination.json`.
