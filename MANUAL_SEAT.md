# Drive one paired-room seat from a terminal

The terminal client joins a local kinematic room in **manual** mode, without
opening a browser. Use a POSIX terminal or a separate input pipe. Start a
strict capture room in its own terminal:

```sh
opg capture-policy-room ./session --role walker --fixed yield \
  --baseline-label before --candidate-label after --seconds 60 --require-invite
```

The role above is the target of a later offline comparison; it does not
decide which live participant is manual. With `PORT` replaced by the
printed loopback port, claim the car in a second terminal:

```sh
opg manual-seat car --port PORT --seat-invites ./session/recording/.seat-invites.json
```

Or substitute `walker` and let a policy occupy the car seat. Omit
`--seat-invites` if the room does not require invitations. The command
reads only its role's code and does not print it. Use the printed port
only on the same trusted computer.

Launch a **separate trusted policy process** and the existing reverse-stdio
bridge for the other role. For the example above, these are the bridge
arguments in your own policy launcher, not a command to leave connected
to your manual terminal:

```sh
opg policy-stdio walker --port PORT --paired-start --seconds 75 \
  --seat-invites ./session/recording/.seat-invites.json
```

Connect bridge stdout to the controller's request input, and controller
reply output to bridge stdin, over private POSIX pipes. See the
[existing wire contract](POLICY_STDIO.md). Keep diagnostics on stderr.
The controller must handle the tick-zero staging observation. Do not send
policy replies to the manual terminal.

## Manual keys as line commands

Type a command and press Enter. `ready` explicitly stages neutral brake
(car) or stop (walker). Movement commands typed during staging are ignored;
nothing moves on the manual seat just because both roles have joined.

- **Car** after start: `forward`, `steer-left`, `steer-right`, `brake`.
- **Walker** after start: `forward`, `back`, `left`, `right`, `stop`.
- `neutral` selects brake or stop. `status` requests a feedback line.
  `quit` leaves the seat.

The current local selection persists until changed. Values are fixed and
bounded. The client only submits for the next tick from a fresh observation;
a late submission is not moved to a different tick. If the client misses a
tick, the room's normal hold/fallback behavior still applies. A missing
peer does not start the room. The client ends after its bounded
`--seconds` window (default 75 seconds); keep that window longer than the
room window when collecting evidence.

### Checking what is happening

Type `status` while staging, waiting, or running. The line shows your
latest sampled tick, position and speed in simulation units, and the
other role's pose when it is in scope. “No peer in scoped sample” does
not mean the other seat is empty. While staging, readiness is shown
separately for each seat. A neutral readiness acknowledgment is not a
running-tick schedule.

A command being **selected locally** is different from the room
**acknowledging its scheduled tick**. The line reports the last
acknowledged running-tick schedule and, if relevant, the latest
rejection. Neither one proves what the room applied or implies an
unobserved hold or fallback. The finished trace is the source for
applied actions.

There is no periodic feedback by default. Add `--status-interval 1` for
one sample approximately each second, or choose 0.5–60 seconds. Feedback
does not expose actor identifiers, invite codes, or observation receipts.

**To finish a strict recording cleanly, stop the room launcher first**
(Ctrl+C in the room terminal, or let its timeout expire) while both seats
remain connected. Quitting, closing the manual input, or stopping a policy
first can interrupt the trial instead. Read the launcher summary for whether
the recording and any capture case were saved. Terminal “manual” mode is a
role label in the recording, not proof of human presence, input, or a
browser session. This local simulation is not road-safety evidence.
