# Portable loopback simulator

The portable `.pyz` is a single Python application for local practice, room
inspection, recording checks, and offline capture comparisons. It requires
Python 3.10 or newer, but no `pip`, virtual environment, or installed
OpenPolicyGrid package. The browser page is embedded in the archive; leave
the archive intact. The portable workflow is smoke-tested on Linux. Room
launchers and the caller-owned policy pipes require POSIX support; Windows
is unsupported for those workflows, and other platforms are not verified.

## Build

From a source checkout:

```sh
python3 tools/build_portable.py openpolicygrid.pyz
python3 openpolicygrid.pyz --version
python3 openpolicygrid.pyz --help
```

The build copies an explicit set of runtime sources and uses fixed ZIP
metadata. Rebuilding unchanged sources produces the same bytes. The output
path must be new; the builder never overwrites an existing file.

## Run

Start the bundled kinematic server, then open the printed loopback URL
yourself:

```sh
python3 openpolicygrid.pyz server --port 8765 --trace session.jsonl
```

From another terminal, inspect the room without taking a seat:

```sh
python3 openpolicygrid.pyz room-status --port 8765
python3 openpolicygrid.pyz room-check --port 8765
```

Start with the built-in illustrative peer for the opposite role. No rule
file is required:

```sh
python3 openpolicygrid.pyz practice practice-output --human-role car --example-peer --seconds 60 --save-first-capture
```

To use your own peer instead, replace `--example-peer` with
`--peer-spec walker.json`. For example, this is a stationary walker:

```json
{
  "schema": "opg.rules.v1",
  "role": "walker",
  "rules": [],
  "fallback": {"dx": 0, "dy": 0, "speed": 0}
}
```

The launcher starts the server and a `live-rule` child from this same
archive. Join as **car** at the printed URL and choose **Ready with current controls**. If you
don't join and start a trial, a clean timeout saves a staging-only
recording, not a completed trial. With `--save-first-capture`, practice
samples for an eligible frame while the room runs. After a clean stop it
saves `capture-ticket.json` only if it observed a ticket and verified it
against the closed trace. Check `capture_status` in `practice.json`:
`saved` or `no_eligible_frame_observed`. The output directory must be new.
See [PRACTICE.md](PRACTICE.md) for role and invitation details.

## Run two independent seats

```sh
python3 openpolicygrid.pyz paired-room pair-output --strict-paired-continuity
python3 openpolicygrid.pyz termination-verify pair-output/trace.jsonl pair-output/receipt.json pair-output/termination.json
```

Each local participant joins a different seat. There is no built-in controller
in this mode. The verifier checks whether the local files agree; it does not
authenticate the reported reason for interruption. See [PAIRED_ROOM.md](PAIRED_ROOM.md).

## Check a recording

After stopping, audit a local recording for both explicit first actions
on tick one. To resolve a ticket saved from an eligible live frame, use
the original, unmodified recording:

```sh
python3 openpolicygrid.pyz trial-audit practice-output/trace.jsonl --receipt practice-output/receipt.json
python3 openpolicygrid.pyz capture-resolve practice-output/trace.jsonl practice-output/capture-ticket.json
```

The audit checks recording structure, not browser input or physical
behavior. Ticket resolution checks an exact frame match, not authenticity;
it does not run an encounter. See [TRIAL_AUDIT.md](TRIAL_AUDIT.md) and
[CAPTURE_TICKET.md](CAPTURE_TICKET.md).

## Generate a local review

Replace `--save-first-capture` with `--review` in the portable practice
command to automatically write `capture-study.json` and
`capture-report.html` after a verified clean stop with an eligible capture.
Open the static HTML yourself. The review runs bundled policies from the
captured frame, not a replay of the prior human or live peer. If there is
no eligible capture, or generation fails, `practice.json` reports the
reason and the verified recording remains available. See
[PRACTICE.md](PRACTICE.md).

## Rerun one capture offline

With `capture_status` set to `saved`, compare two bundled car policies
from the exact same recorded state, with the walker policy fixed. These
are fresh kinematic simulations, not replays of human inputs:

```sh
python3 openpolicygrid.pyz capture-study practice-output/trace.jsonl practice-output/capture-ticket.json \
  --role car --baseline yield --candidate assertive --fixed walk --seed 0 --ticks 120 \
  > practice-output/capture-study.json
python3 openpolicygrid.pyz encounter-report practice-output/capture-study.json practice-output/report.html
```

Open `report.html` yourself from disk. It is self-contained static HTML
with no network assets or scripts. The renderer refuses to overwrite a
report and checks the study's internal links, not the source trace again.
Results are descriptive; they don't establish safety. See
[CAPTURE_STUDY.md](CAPTURE_STUDY.md).

## Capture a manual-plus-policy trial and compare two offline arms

This Linux-tested POSIX workflow uses the same `openpolicygrid.pyz` in three
terminals on one computer. No browser or installed package is required.
Use trusted controller scripts you run yourself. OpenPolicyGrid starts
only its own loopback room, never an external controller.

**Terminal 1: start the room.** Choose a new private output directory:

```sh
python3 openpolicygrid.pyz capture-policy-room session-private --role car --fixed gap \
  --baseline-label before --candidate-label after --seconds 60 --ticks 120 --require-invite
```

Here `--role car` is the later offline comparison role. Both live seats
start in staging. Use the printed loopback port in the following commands
in place of `PORT`, and run them from the same working directory.

**Terminal 2: take the manual car seat.**

```sh
python3 openpolicygrid.pyz manual-seat car --port PORT --seconds 75 \
  --seat-invites session-private/recording/.seat-invites.json
```

Type `ready` and press Enter to stage neutral brake. After the pair starts,
type `forward` or `brake` and press Enter to change the selected command.
See [MANUAL_SEAT.md](MANUAL_SEAT.md) for the other inputs.

**Terminal 3: connect the caller-owned live walker.** Save the following as
`bridge.py`. The caller starts both the archive tool and the chosen trusted
controller as separate processes, and connects them over private POSIX pipes.

```python
import subprocess
import sys

archive, controller, *tool_args = sys.argv[1:]
with subprocess.Popen([sys.executable, archive, *tool_args],
                      stdin=subprocess.PIPE, stdout=subprocess.PIPE) as tool:
    try:
        with subprocess.Popen([sys.executable, controller],
                              stdin=tool.stdout, stdout=tool.stdin) as peer:
            tool.stdout.close()
            tool.stdin.close()
            try:
                if tool.wait(timeout=130) or peer.wait(timeout=3):
                    raise SystemExit("The archive tool or controller did not finish normally.")
            finally:
                if peer.poll() is None:
                    peer.kill()
    finally:
        if tool.poll() is None:
            tool.kill()
```

```sh
python3 bridge.py openpolicygrid.pyz trusted_live_walker.py policy-stdio walker \
  --port PORT --paired-start --seconds 75 \
  --seat-invites session-private/recording/.seat-invites.json \
  --verify-room-stop session-private/recording
```

The controller reads one scoped JSONL observation at a time on stdin and
writes a matching action to stdout. For the live peer, reply to the tick-zero
observation with a valid first action, not `null`; that is its explicit Ready.
Keep controller diagnostics on stderr. The archive reads only its seat's
invitation; don't print the invitation file or put codes into controller commands.
See [POLICY_STDIO.md](POLICY_STDIO.md) for the wire contract.

**Stop the room launcher first.** Press Ctrl+C in terminal 1, or let its
deadline expire while both seats are still connected. Quitting the manual
client or stopping the live controller first can interrupt the strict trial.
A verified graceful stop plus an eligible observed ticket creates `case/`.
No start, interruption, or no eligible capture means no case, with available
recording artifacts retained. Check `capture-policy-room.json`. Keep the
private recording and case private: both contain the source trace.

**Then run and compare the offline arms.** Use separately started trusted
car controllers and fresh result paths:

```sh
python3 openpolicygrid.pyz captured-policy-case verify session-private/case
python3 bridge.py openpolicygrid.pyz trusted_baseline.py policy-offline car \
  session-private/case/scenario.json baseline.json \
  --plan session-private/case/plan.json --arm baseline
python3 bridge.py openpolicygrid.pyz trusted_candidate.py policy-offline car \
  session-private/case/scenario.json candidate.json \
  --plan session-private/case/plan.json --arm candidate
python3 openpolicygrid.pyz captured-policy-compare session-private/case baseline.json candidate.json
```

Each arm starts from the same captured state with a fresh bundled opposite
policy. The runs do not replay the recorded participants, establish identity,
or establish road safety.

**Optional: create a private, derived-only handoff.**

```sh
python3 openpolicygrid.pyz captured-policy-handoff make \
  session-private/case baseline.json candidate.json derived-private
python3 openpolicygrid.pyz captured-policy-handoff verify derived-private
```

The handoff contains the derived scenario, plan, comparison summary, and
manifest, not the raw trace, invite codes, credentials, controller scripts,
or arm outputs. The verifier needs only those four files and checks derived
consistency, not the original capture or policy identity. Preserve owner-only
permissions if moving the directory. Even a starting pose and declared labels
can be sensitive; nothing is sent or shared. See
[CAPTURED_POLICY_HANDOFF.md](CAPTURED_POLICY_HANDOFF.md).

Only the commands printed by `python3 openpolicygrid.pyz --help` are available
in the archive. Use the full installation for other offline tools, native
CARLA, or an installed `opg` shell command. The server binds to `127.0.0.1` only;
remote hosting is not part of this build. Stop a standalone server with
Ctrl+C; output goes to the local paths you specify.
