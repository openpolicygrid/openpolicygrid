<p align="center">
  <img src="banner.png" alt="OpenPolicyGrid" width="100%">
</p>

# OpenPolicyGrid

A local crosswalk testbed for two independent controllers: a car and a pedestrian.
Either role can be driven from the browser or by a separate Python program.
The default engine is **kinematic**: it tests the controls and experiment
workflow, not driving realism, physical contact, or road safety.

## Run a local room with two independent seats

`opg paired-room pair-output --seconds 60` starts a loopback-only room without
a bundled controller. Each participant or local policy joins a different role
and stages its first action; neither seat advances before both are ready.
See [PAIRED_ROOM.md](PAIRED_ROOM.md) for joining and interpreting the recording.
Add `--strict-paired-continuity` to stop on a post-start departure or lease
expiry. See [STRICT_TRIAL.md](STRICT_TRIAL.md) to verify the local recording.

## Compare two controllers under matched conditions

`opg crossing-experiment crossing-output --seed 13` records two independent
local rooms with identical seeded starting poses and scripted pedestrian input.
Only the car control changes. It compares the first 90 simulated ticks and
rejects interrupted or mismatched recordings. See
[CROSSING_EXPERIMENT.md](CROSSING_EXPERIMENT.md) for the evidence and limitations.

To compare your own declarative car rule tables, freeze them with
`crossing-policy-plan` and run them with `crossing-policy-run`. This keeps the
same scripted pedestrian and records how fresh each arm's commands were.
See [CROSSING_POLICY.md](CROSSING_POLICY.md).

A separately started, trusted process can control either seat through private
pipes in a recorded experiment. See [EXTERNAL_CROSSING.md](EXTERNAL_CROSSING.md)
for the frozen design, recording, and matched comparison commands.
To run the included two-controller example: `python -m examples.external_crossing_demo external-demo --role car --seed 13`.

To test policies from a saved encounter rather than a seeded example, use
[captured policy cases](CAPTURED_POLICY.md). The fresh runs start from the
verified recorded state and use a declared reactive counterpart; they do not
replay the original participants.
[Capture policy room](CAPTURE_POLICY_ROOM.md) records and prepares that case
in one command after a clean, eligible two-seat trial.

For a cohort of captured starts, the [timing study](CAPTURE_TIMING.md) asks
whether a declared simulated counterpart delay changes which policy makes
more progress. It reports ties and reversals, not real-world safety. The
[scripted onset study](CROSSING_ONSET.md) isolates walker start time on
three preset geometries and reports center distance separately.

Start with the [Linux terminal preview](TERMINAL_PREVIEW.md) if you want a
local run with a manual seat and the illustrative policy.

Use [manual-seat](MANUAL_SEAT.md) to control one role from a terminal
instead of a browser. The [derived handoff](CAPTURED_POLICY_HANDOFF.md)
keeps the starting scenario and comparison without copying the source
recording, credentials, or policy files.

## First run: one command

From this checkout, with Python 3.10 or newer:

```sh
python -m opg local-demo demo-output
```

Use a new output directory each time. The demo runs a scripted manual-mode
car and a separate Python pedestrian policy over loopback HTTP. It produces
three files:

| File | What it shows |
| --- | --- |
| `trace.jsonl` | The local room's recorded states and applied commands, without actor login tokens. |
| `encounter.json` | A fresh paired comparison starting from a selected state in that trace. |
| `playback.html` | Recorded states replayed in a browser; no controller runs again. |

This demo does not use a human driver, a browser controller, or CARLA.
Use `--manual-role walker` in a separate output directory to reverse the
live roles. See [DEMO.md](DEMO.md) for the output contract. For a more
complete local example, [REFERENCE.md](REFERENCE.md) walks through independent
policy clients, trace capture, fresh comparison, and evidence verification.
These are scripted local runs, not tests of human input or CARLA physics.

To install the `opg` command locally, follow [INSTALL.md](INSTALL.md). The
distribution is named `openpolicygrid`; the Python package is `opg`.
The commands below use the installed CLI. Replace `opg` with `python -m opg`
to run from the checkout without installing. Existing module commands such as
`python -m opg.server` still work.

## Drive or walk alongside a policy

For a one-command local practice room, run
`opg practice practice-output --human-role car --example-peer`
and open the loopback URL it prints. Add `--require-invite` to assign both seats.
Add `--save-first-capture` to retain the first eligible ticket after a clean stop,
or `--review` to also generate the fresh bundled-policy HTML comparison.
See [PRACTICE.md](PRACTICE.md) and [ROOM_CHECK.md](ROOM_CHECK.md).

Start a room with an unused trace filename:

```sh
opg server --trace session.jsonl
```

Open `http://127.0.0.1:8765` and click **Drive a car**. Use the arrow keys
or on-screen buttons. Check current slot availability with `opg room-status`;
it is a snapshot, not a reservation. See [ROOM_STATUS.md](ROOM_STATUS.md). The browser also shows role slots and
can bookmark observed ticks for review or capture the exact tick the room
confirms is ready for an encounter plan. See [BROWSER_OPERATOR.md](BROWSER_OPERATOR.md).
In another terminal, start the separate pedestrian
policy:

```sh
opg policy walker --seconds 60
```

To swap roles, release the browser role using **Leave to spectate**, stop the
policy process if it is still running, click **Walk**, and run
`opg policy car --seconds 60`. The room has one slot per role. To substitute
your own Python policy, use [the live client](LIVE_CLIENT.md). For another
trusted local runtime, use [the private pipe bridge](POLICY_STDIO.md), the [input contract](POLICY_INPUT.md),
and the [offline scenario bridge](POLICY_OFFLINE.md). To compare two separate
external runs, see [POLICY_PLAN.md](POLICY_PLAN.md) and
[POLICY_COMPARE.md](POLICY_COMPARE.md). The [matched reference](POLICY_COMPARISON_REFERENCE.md)
runs two separate stand-ins; [POLICY_SUITE.md](POLICY_SUITE.md) covers multiple
predeclared cases. It gets nearby
actor states, not camera input. Before joining, check the room's loopback-only
`GET /protocol` for the supported version, roles, actions, and tick window; see
[PROTOCOL.md](PROTOCOL.md). Discovery is read-only and does not report room
health or role availability.

To run a bounded declarative pedestrian policy next to a human driver,
use `opg live-rule examples/walker_rule_policy.json --seconds 60`.
It reads only the role's local observations; benchmark comparisons can see
state that the live controller cannot. See [LIVE_RULE.md](LIVE_RULE.md).

To configure repeatable starting poses for either local role, see
[LIVE_START.md](LIVE_START.md). Configured spawns do not synchronize joins. To start only when both
controllers explicitly submit a first action, see [PAIRED_START.md](PAIRED_START.md). Use `opg live-rule --paired-start`
for a declarative controller, and [`opg trial-audit`](TRIAL_AUDIT.md) to verify
the recorded first actions afterward. The [paired reference](PAIRED_REFERENCE.md)
runs two independent local policies, captures one frame, and produces a bundle
that [`opg paired-verify`](PAIRED_VERIFY.md) can check offline. [`opg paired-series`](PAIRED_SERIES.md) compares exact
saved captures across completed reference bundles.

The server listens only on loopback. It owns the simulation clock and targets
20 wall-clock ticks per second, which is not a guarantee. Commands are
scheduled for a future tick; after at most two held ticks without a new
command, the room uses braking or a pedestrian stop. Inactive actors time
out after five seconds. See [TIMING.md](TIMING.md) for the difference between
server dispatch timing and browser input latency. The local room and its
spectator endpoint are for trusted development only.

## Replay a trace, or run a fresh comparison

Press Ctrl-C in the server terminal to flush the trace. Use
`opg trace-audit session.jsonl` for a read-only structural and provenance
check before interpreting the recording. The audit cannot prove recording
completeness or physical behavior; see [TRACE_AUDIT.md](TRACE_AUDIT.md).
For an optional clean-stop receipt, start the server with `--receipt stop.json`
in addition to `--trace session.jsonl`, then check it after shutdown with
`opg receipt session.jsonl stop.json`. A match checks the trace bytes and tick
count against the local, unsigned receipt, not authenticity or sensor completeness.
Use `opg evidence-verify EVIDENCE_DIR` to check a saved evidence bundle against
its local manifest. Matching hashes do not authenticate the manifest or prove
the report's claims; see [EVIDENCE_VERIFY.md](EVIDENCE_VERIFY.md).
Then choose one of these two workflows:

```sh
opg replay session.jsonl replay.html
opg encounter-catalog session.jsonl
opg encounter session.jsonl --role walker --baseline gap --candidate walk --car yield > walker-comparison.json
```

**Replay** opens recorded states in `replay.html`; it cannot answer
counterfactual questions. **Encounter** takes a snapshot of positions,
headings and speeds, then runs both policies afresh from that state.
The example changes only the pedestrian policy. The report includes the
unchanged car's response if its actions diverge after the pedestrian's.
It does not infer or reuse anyone's recorded control inputs.

By default, `opg encounter` picks the first exportable pre-goal tick after
both current actors have had a command applied while paired. Neutral
commands count: tick selection does not identify meaningful interactions.
Use [`opg encounter-catalog`](ENCOUNTER_CATALOG.md) to find reusable paired
snapshots, then pass a suggested tick to `opg encounter --tick`. The catalog is
for exploration, not a collision detector or a representative benchmark sample. Separate hashes identify
the trace, scenario, settings, and result; they are not code fingerprints or
signatures. Encounter conversion supports the default kinematic room only.

To compare several recorded moments, first save a plan before looking at any
policy outcomes. Replace the example ticks with eligible ticks from your own
catalog:

```sh
opg encounter-plan session.jsonl --at 24,72 --role walker --baseline gap --candidate walk --fixed yield > encounter-plan.json
opg encounter-study session.jsonl encounter-plan.json > encounter-study.json
opg encounter-report encounter-study.json encounter-report.html
```

The study re-runs both participants from each selected state. Ticks from one
trace are correlated; this is exploratory comparison, not an estimate of
real-world performance. See [ENCOUNTER_PLAN.md](ENCOUNTER_PLAN.md),
[ENCOUNTER_STUDY.md](ENCOUNTER_STUDY.md), and
[ENCOUNTER_REPORT.md](ENCOUNTER_REPORT.md).

To try your own candidate without loading executable code, pass
`--candidate-spec examples/walker_rule_policy.json` instead of
`--candidate walk` in the plan command. The plan embeds and fingerprints
the rule table, so study execution does not need that file again. See
[POLICY_SPEC.md](POLICY_SPEC.md).

To organize the same comparison across multiple recordings, prepare one
plan per recording with matching seed, horizon, and policy settings:

```sh
opg encounter-cohort-plan first-plan.json second-plan.json > cohort.json
opg encounter-cohort-run cohort.json --recording first.jsonl first-plan.json --recording second.jsonl second-plan.json > cohort-report.json
```

Each recording gets equal weight even if it contributes a different number of
ticks. Different trace hashes do not prove statistical independence. See
[ENCOUNTER_COHORT_PLAN.md](ENCOUNTER_COHORT_PLAN.md) and
[ENCOUNTER_COHORT_RUN.md](ENCOUNTER_COHORT_RUN.md).

Use [CAPTURE_TICKET.md](CAPTURE_TICKET.md) to save a recording-bound capture
ticket and verify its exact frame before comparing. The browser can download
the ticket on demand; [CAPTURE_SCENARIO.md](CAPTURE_SCENARIO.md) exports its
verified starting state for an external controller. [CAPTURE_STUDY.md](CAPTURE_STUDY.md) shows how to run
a fresh paired comparison directly from it. Open the result with
`opg encounter-report`, or use [`opg paired-pack`](PAIRED_PACK.md) to prepare
the completed local trial for offline verification and inclusion in a series.

You can also compare from a known seed without recording a room:

```sh
opg evaluate example --seed 7 > scenario.json
opg evaluate compare scenario.json --baseline yield --candidate assertive --walker gap
opg study --seeds 0 1 2 3 4 5 6 7 --role walker --baseline gap --candidate walk --car yield > walker-study.json
```

The first comparison varies the car. The study varies the pedestrian across
multiple declared starts. See [BENCHMARK.md](BENCHMARK.md) for metrics and
trusted custom benchmark policies, and [STUDY.md](STUDY.md) for how to read
the study report. Geometric conflict measures are not physical contact.

## What's verified, and what isn't

- **Local tests:** Run `python -m unittest discover -s tests -v` from the
  checkout. The loopback tests and scripted demo exercise both role
  assignments; neither establishes real browser input or physical behavior.
- **Browser gate:** Run the strict test in [BROWSER_VALIDATION.md](BROWSER_VALIDATION.md)
  on a host with compatible Chromium. For each role assignment, require
  keydown motion, keyup neutral/stop, and a manual and policy command applied
  on the same tick. This was not verified in the managed workspace.
- **CARLA gate:** Start with [CARLA_PREFLIGHT.md](CARLA_PREFLIGHT.md), then
  follow [CARLA_ACCEPTANCE.md](CARLA_ACCEPTANCE.md) for a real run and
  [CARLA_VALIDATION.md](CARLA_VALIDATION.md) for the adapter details. Pin client/server
  versions and a dedicated map/spawn setup. Verify both control assignments,
  positive sensor contact and a clean crossing, frame alignment, actual
  timing, and cleanup on a running CARLA instance. Preflight does not test
  physics or spawn actors; missing sensor events do not establish no contact.
  Live CARLA was not verified here.
- **Research and release gates:** Preserve a declared set of held-out starts,
  matched policies/seeds, paired outcomes and uncertainty, trace artifacts,
  and infrastructure failure counts. See [RELEASE_GATES.md](RELEASE_GATES.md).
  These gates do not substitute for a safety review or production isolation.

This is a local development prototype. Do not expose the room to the
internet or run untrusted policies. Decide licensing and review upstream
asset terms before public distribution. See [ARCHITECTURE.md](ARCHITECTURE.md)
for the system outline.

Upstream references: [CARLA](https://carla.org/),
[ScenarioRunner](https://github.com/carla-simulator/scenario_runner),
[CARLAverse](https://arxiv.org/abs/2609.11478), and
[MetaDrive Arena](https://github.com/VAIL-UCLA/MetaDrive-Arena). This prototype
does not vendor upstream code or assets.

For controlled timing experiments, see [TIMING_STUDY.md](TIMING_STUDY.md).
Use `opg timing-factorial` to separate both kinds of simulated delay. For a
reproducible cohort and timing example, see [RESEARCH_REFERENCE.md](RESEARCH_REFERENCE.md).

[Single-use seat invites](SEAT_INVITES.md) optionally assign the car and
pedestrian seats in a trusted loopback room. They do not enable remote access.
See [LOOPBACK.md](LOOPBACK.md) for the local request boundary.

For an optional synthetic occupancy input derived from the same scoped
policy observation, see [POLICY_RASTER.md](POLICY_RASTER.md) and
[RASTER_CONTROLLER.md](RASTER_CONTROLLER.md).

For offline CARLA episode preparation and the injected runner, see
[CARLA_PLAN.md](CARLA_PLAN.md) and [CARLA_EPISODE.md](CARLA_EPISODE.md).
Use [`opg carla-prepare`](CARLA_PREPARE.md) for offline validation or explicitly
requested read-only local metadata inspection.

The injected execution path uses the [same-world metadata gate](CARLA_GATE.md)
and withholds a completed result if cleanup cannot be confirmed.
See [CARLA_SESSION.md](CARLA_SESSION.md) for the injected session API and
[CARLA_EPISODE_CHECK.md](CARLA_EPISODE_CHECK.md) for offline result checks.

[CARLA_OBSERVATION.md](CARLA_OBSERVATION.md) and [CARLA_POLICIES.md](CARLA_POLICIES.md)
describe the explicit map-relative policy projection and trusted adapters.

[CARLA_RUN.md](CARLA_RUN.md) documents offline run preparation and explicitly
gated local execution. [CARLA_COMPARE.md](CARLA_COMPARE.md) explains how saved
runs must match before reporting differences. Neither is a live validation claim.

Use [`opg decision-export`](DECISION_EXPORT.md) for scoped, reconstructed
observation/action pairs from client-reported source ticks.
For opt-in capture of the exact scoped observation issued by the room, see
[OBSERVATION_RECEIPTS.md](OBSERVATION_RECEIPTS.md).

[ISSUED_EXPORT.md](ISSUED_EXPORT.md) exports exact issued samples;
[DECISION_SPLIT.md](DECISION_SPLIT.md) separates recordings for holdout.
Fit a small baseline with [`opg decision-fit`](DECISION_FIT.md) and keep
[held-out action fit and closed-loop outcomes](DECISION_SCORE.md) separate.
The [runnable learning reference](DECISION_REFERENCE.md) fits from scripted
local recordings; [DECISION_POLICY.md](DECISION_POLICY.md) explains use in a live room.
Diagnose rollouts against [matched controls](DECISION_PROBES.md) and
[training support](DECISION_SUPPORT.md) without refitting.
The [controlled shortcut reference](SHORTCUT_PROBE.md) demonstrates how a
held-out action match can still fail after a single placement change.

Use [PERTURB_PLAN.md](PERTURB_PLAN.md) and [PERTURB_RUN.md](PERTURB_RUN.md)
to measure how a frozen policy responds to small offsets from a capture.

See [PORTABLE.md](PORTABLE.md) for the Python-only launcher and its tested
local command subset.
