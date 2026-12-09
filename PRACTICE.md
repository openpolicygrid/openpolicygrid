# Practice with a local policy peer

Run one bounded local session without a separate policy file:

```sh
opg practice practice-output --human-role car --example-peer
```

The built-in deterministic rule table runs in the opposite role (a walker
here, or a car with `--human-role walker`). It is illustrative, not trained
or safety-validated. This option also works with the portable archive as
`python3 opg.pyz practice practice-output --human-role car --example-peer`.

To supply a declarative policy instead, use `--peer-spec FILE` in place of
`--example-peer`, for example `--peer-spec examples/walker_rule_policy.json`
from a source checkout. Exactly one peer option is required.

Open the printed loopback URL yourself. Select your role and choose **Ready
with current controls** to start. The launcher starts a separate declarative
policy process for the other role; it never opens or controls the browser
on your behalf. Use `--live-start FILE` for configured poses.
Set `--seconds S` to bound the whole policy session, including the wait.
Ctrl-C stops the local processes and closes the recording.

An unused output directory is required. The directory contains the declared
normalized peer rule table, optional normalized pose settings, `trace.jsonl`,
the unsigned `receipt.json`, and `practice.json`. The report labels a clean
recording with no simulated frames as no paired start. Its policy digest
identifies the declared input; it does not attest to who sent recorded actions.
The loopback room is for trusted local participants only; the launcher names
the intended human role but does not enforce a human identity.

### Save the first observed capture ticket

Add `--save-first-capture` to save a local ticket without using the browser's
capture button:

```sh
opg practice practice-output --human-role car --example-peer --save-first-capture
```

The launcher samples the room's read-only capture endpoint. It keeps the
first eligible ticket it observes, not necessarily the earliest eligible
tick, and it does not choose a “best” frame, read actor observations, or send
any controls. After a clean stop it verifies the ticket against the closed
trace and receipt and saves `capture-ticket.json` for use with
`opg capture-study`. With no eligible sample it reports that explicitly and
still saves the clean recording, without a ticket. The option is off by
default and works with the portable archive. A ticket binds a kinematic-dev
simulator frame; it is not proof of human input or physical behavior.

### Generate a local review

```sh
opg practice practice-output --human-role car --example-peer --review
```

`--review` includes `--save-first-capture`. After a verified clean stop,
if an eligible ticket was saved, it starts two fresh offline kinematic
runs from the captured frame. It compares two bundled policies for the
requested human role and holds a bundled policy for the opposite role
fixed. This is not a replay of the human's inputs or the live peer's
policy, even if you supplied `--peer-spec`, and it is not a safety test.

The study is `capture-study.json`; open `capture-report.html` from disk
yourself. It is static and self-contained. Check `review_status` in
`practice.json`: `saved`, `no_eligible_frame_observed`, or `failed`.
A skipped or failed review doesn't discard the verified recording. No
review is attempted without a saved ticket. Omitting `--review` leaves
the original recording behavior unchanged.

### Assign a seat by invitation

Add `--require-invite` to require an assigned, single-use invitation for
each role. Once the launcher prints the loopback URL, open
`.seat-invites.json` inside the new output directory locally and read only
the entry for your role. Enter that code in the page's **Seat invite**
field before joining. The other role uses its own invite automatically.
Do not put either code in a URL, terminal command, or shared recording.
This is local admission, not identity verification, and does not enable
remote access.

The invited session uses an owner-only directory. On clean shutdown the
launcher removes the invitation sidecar when it can do so safely. If a
sidecar remains after an interruption or error, remove it locally before
sharing any evidence. To join after your invitation has been used and you
have disconnected, start a new practice session with a new output directory.

If you saved a capture ticket while practicing, run
`opg capture-study` on it and the closed trace. See [CAPTURE_STUDY.md](CAPTURE_STUDY.md).
The focused launcher test uses an API surrogate for the manual participant;
it is not evidence of human input, real browser behavior, or CARLA physics.
