# First private terminal preview on Linux

Use three terminals on the same trusted Linux computer. With the single-file
preview, replace each `opg` below with
`python3 /path/to/OpenPolicyGrid-v0.75.pyz`. Use Python 3.10 or newer. This preview needs no
browser, trained model, or controller authoring. It uses the kinematic
simulator and a tiny built-in rule table, not a real road or a safety test.

Check prerequisites without starting a room:

```sh
opg preview-doctor ./preview-session
```

## Prepare the illustrative policy seat

For a manual **car** seat, generate the example **walker** policy into a
new JSON file:

```sh
opg preview-seat-spec walker preview-walker.json
```

The argument names the **policy** role. To drive the walker manually,
generate a car spec instead and swap the roles below. Read the JSON in a
text editor before running it. This command only writes the example. It
does not start a room or launch a controller and will not overwrite a file.

## Start the room and join each seat

**Terminal 1, room launcher**:

```sh
opg capture-policy-room ./preview-session --role car --fixed walk \
  --baseline-label before --candidate-label after --ticks 80 --seconds 90 --require-invite
```

Use a new private output directory. The launcher prints a loopback URL.
Replace `PORT` below with the numeric port in that URL. The launcher
`--role car` and `--fixed walk` declare the later offline comparison;
they do not start or assign either live seat.

**Terminal 2, manual seat**:

```sh
opg manual-seat car --port PORT --seconds 105 --status-interval 1 \
  --seat-invites ./preview-session/recording/.seat-invites.json
```

**Terminal 3, illustrative local policy seat**:

```sh
opg live-rule preview-walker.json --port PORT --paired-start --seconds 105 \
  --seat-invites ./preview-session/recording/.seat-invites.json
```

These are independently joined sessions. The policy is the built-in
illustration you just exported, not a trained model or an external policy
submitted by another person. Keep invite files private. Each client reads
only the code for its role.

In Terminal 2, type `ready` and press Enter. It stages neutral brake
(for the walker, stop). The room advances only after both seats are
ready. Once the manual terminal says the trial is running, type
`forward`, then `brake` to return the car to neutral. Type `status` to
see a scoped position sample and the latest schedule acknowledgment.
An acknowledgment is not proof of what was applied in the trace.

## Close the room first

Leave both seats connected. Press Ctrl+C in **Terminal 1**, or let the
room timeout expire before either client deadline. Quitting either seat
first can interrupt a strict trial. Check Terminal 1's summary and
`preview-session/capture-policy-room.json`. A verified case appears in
`preview-session/case/` only after a started, graceful room recording and
a matching eligible capture. A no-start or interrupted room does not
produce a case. Keep the raw recording and the case private.

For a small local troubleshooting summary, run
`opg preview-support ./preview-session`. It does not send anything or include
raw records. See [PREVIEW_SUPPORT.md](PREVIEW_SUPPORT.md).

## Separate route: your own trusted external policy

Instead of Terminal 3's illustrative `live-rule` process, a caller can
start their own trusted controller, connect two private pipes, and run
the [`policy-stdio` bridge](POLICY_STDIO.md) in the opposite role.
Use the same port, `--paired-start`, suitable session deadline and role
invite. The external controller must handle the staged tick-zero
observation and keep its pipe open until the bridge stops. Neither the
room nor the bridge starts your controller.

Only the `policy-stdio` bridge offers optional
`--verify-room-stop ./preview-session/recording`. It can report a
verified graceful post-start room stop when the matching strict
recording and session evidence validate. It does not excuse protocol,
pipe, or timeout failures and is not a `live-rule` option. The launcher
summary remains the source for whether a capture case was created.
