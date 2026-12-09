# Capture a paired room as an offline policy case

Start a bounded, private, loopback room for two independent local participants:

```sh
opg capture-policy-room session-private --role car --fixed gap \
  --baseline-label before --candidate-label after --seed 17 --ticks 400 \
  --seconds 60 --require-invite
```

Each participant joins their own seat and submits **Ready**. Nothing is stepped
until both seats are ready. The command prints the loopback address and does not
open a browser or launch a policy. If using invitations, each participant uses
only their role's invitation from the private `recording/` directory. The launcher
cleans up invitation material at the end.

Once started, either seat leaving or losing its lease interrupts the strict trial.
To close it normally, let the room deadline expire or press Ctrl-C while both
seats are still active. A normal stop plus an eligible capture observed by the
launcher is required for a case. `--seconds` bounds the live room;
`--ticks` is the horizon of a **later offline** run, not this live recording.

- `recording/` holds the local trace, clean-stop receipt, termination data,
  paired-room summary, and the first observed eligible ticket if verified.
- `case/` exists only after a verified case build. Its inputs and frozen plan
  can be checked with `opg captured-policy-case verify session-private/case`.
- `capture-policy-room.json` records whether a case was created. A command
  that created a case exits 0; a room that ended without a case exits 1.
  Refused input or a failure to write the private output exits 2.
  Do not reuse an existing output directory.

Keep both directories private: the case copies the source trace. It initializes
future offline policy arms at the captured state using a new bundled opposite
policy. Nothing here replays a recorded participant, authenticates an operator or
policy, or establishes road safety.
