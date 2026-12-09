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
  held, expect the current input to be staged. Record whether the participant
  hears or finds Ready while the room waits for the other role, and Live
  once both have readied and tick 1 has run. Also activate Leave to spectate
  using the keyboard and record the new role and Ended message.
- [ ] **Live keys and timing.** Try steering, accelerating, and braking as
  the car and the four map directions as the pedestrian. Release one of two
  held arrows and check that the remaining input is still shown. Ask the
  participant to explain the current input, last submitted target, last
  acknowledged target, and map tick. Acknowledgment of a live command
  means the room queued its target. Use the room trace to check application.
  During staging, Ready acknowledges a first action held for tick 1.
- [ ] **Focus loss and disconnect.** While moving, switch focus away and
  return without making a new keypress. Check for neutral input. In a
  separate run, interrupt the connection or expire the seat. Record the
  status and whether the participant understands that control was lost.
  Rejoin where the room permits it and check the role and fresh command
  fields. A staged action can survive focus loss while its seat remains
  valid. Ending a strict trial requires the termination evidence for its
  recorded outcome.
