# Private Linux terminal preview kit

Start in the extracted folder containing `openpolicygrid.pyz`. Use Linux
with Python 3.10 or newer. Keep all three terminals on the same trusted
machine and under the same OS account so they can read the owner-private
seat invites. Only involve trusted participants and controllers. An invite
gates a seat in the app; it is not authentication of a person or a sandbox
for untrusted controller code. Do not forward the room port.

## Before starting

Use a new local session folder and a new rule-spec filename:

```sh
python3 -I ./openpolicygrid.pyz preview-doctor ./preview-session
python3 -I ./openpolicygrid.pyz preview-seat-spec walker preview-walker.json
```

The doctor checks local prerequisites without starting the room. Continue
if it reports `ready_for_local_preview`. Read `preview-walker.json` in a
text editor before starting the policy. It is a built-in illustration,
not a trained model.

## Three terminals in this same folder

**1. Room**. Copy the numeric port from its printed loopback URL:

```sh
python3 -I ./openpolicygrid.pyz capture-policy-room ./preview-session --role car --fixed walk --baseline-label before --candidate-label after --ticks 80 --seconds 90 --require-invite
```

**2. Manual car**, with `PORT` replaced by that number:

```sh
python3 -I ./openpolicygrid.pyz manual-seat car --port PORT --seconds 105 --status-interval 1 --seat-invites ./preview-session/recording/.seat-invites.json
```

**3. Illustrative walker policy**, with the same port:

```sh
python3 -I ./openpolicygrid.pyz live-rule preview-walker.json --port PORT --paired-start --seconds 105 --seat-invites ./preview-session/recording/.seat-invites.json
```

In Terminal 2, type `ready` and press Enter. Wait for the running message,
then try `forward`, `brake`, or `status`. Stop **Terminal 1 first** with Ctrl+C
while both seats are still connected. The launcher reports whether a clean
recording and eligible capture produced a private `case/`. See
[TERMINAL_PREVIEW.md](TERMINAL_PREVIEW.md) for more detail.

## Help and optional own-controller route

After the room ends, generate a small support summary if needed:

```sh
python3 -I ./openpolicygrid.pyz preview-support ./preview-session
```

Review the JSON before copying it into a support conversation. Do not
upload the session folder, raw recording, case, or invitation file.
See [PREVIEW_DOCTOR.md](PREVIEW_DOCTOR.md) and
[PREVIEW_SUPPORT.md](PREVIEW_SUPPORT.md) for the status meanings.

To use your own controller, follow [POLICY_STDIO.md](POLICY_STDIO.md).
The source checkout's `examples/stdio_controller.py` illustrates caller
wiring; it is not a model and is not needed for this kit's built-in preview.
You supply and start the trusted controller yourself. This kit is for a
local kinematic terminal preview, not a browser, CARLA, or a validation
of human behavior or road safety.
