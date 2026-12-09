# Captured-start invariants: what a case reconstructs

Contract for the starting state derived from a captured live frame
(T16). It defines exactly which attributes of the recorded encounter
survive into the offline scenario, which do not, and the checks that
must pass before any state is extracted. Enforced by
`tests/test_capture_start_contract.py` on top of
`tests/test_captured_policy_case.py` and `tests/test_capture_scenario.py`.
The evidence chain that makes a frame eligible is
[trace-chain.md](../contracts/trace-chain.md) (links L1–L4); which
endings may enter the chain at all is
[exit-matrix.md](../contracts/exit-matrix.md).

## Plain-language note

A captured case is a **fresh initialization, not a human replay**. The
offline run starts a new kinematic simulation from the two captured
poses. It does not replay the recorded operators' inputs, perception,
or decisions, and the recorded people are not in the loop: both arms
are driven by fresh bundled or external policies, and the counterpart
is a fresh bundled policy (`counterpart_scope` in the case manifest),
never the recorded operator. Nothing in a case result is evidence of
what the recorded humans would have done next.

## Extraction precondition: eligible frame, clean chain

No state is extracted until the source chain verifies, in this order
(`opg.captured_policy_case._derive` over
`opg.capture_resolve._resolve_capture` and
`opg.termination_verify.verify_termination`):

1. The trace is a schema-1 kinematic recording (`backend` and
   `step_seconds` match, road geometry matches) with contiguous,
   newline-terminated frames.
2. The ticket's `recording_id` matches the trace manifest, and its
   `frame_sha256` matches the exact bytes of the frame line at the
   ticket tick, newline included.
3. The current actor pair — the same two actor IDs, uninterrupted —
   had `command`-source actions applied for **both** roles at or
   before the capture tick. A replaced actor resets this evidence.
4. The receipt and termination sidecar verify against the whole trace
   bytes, with `stage=started` and `reason=graceful_stop`, and the
   termination `last_tick` is at or after the capture tick.

Any failure aborts derivation: no scenario is emitted and no case
directory is created. A missing frame is never interpolated,
substituted, or renumbered around; a gap in tick contiguity is a
refusal, not a start to reconstruct.

## What is captured

From the single verified frame, exactly two role-keyed poses are
extracted (`opg.scenario.from_trace`). Actor IDs are dropped at this
boundary; extraction is keyed by the `role` field, so actor order in
the frame does not matter. What role keying does and does not prove
is stated in "Role and frame binding" below.

| Attribute | Meaning | Units / frame |
| --- | --- | --- |
| `x`, `y` | planar position of the role's reference point | metres, 2-D ground plane; origin at the crossing centre (`crossing_x = 0`, `center_y = 0`); +x is the car's direction of travel toward its goal, +y is the walker's direction of travel toward its goal |
| `yaw` | heading | radians from the +x axis, counterclockwise positive; stored unwrapped (values beyond ±π are retained verbatim, not normalized modulo 2π) |
| `speed` | scalar speed along the heading | metres per second; non-negative |

The derived scenario (`opg.crosswalk.v1`) carries these poses plus
model constants, not further recorded data:

- road geometry `half_width = 4`, `crossing_x = 0`,
  `crossing_half_width = 1.6`, `center_y = 0` (metres);
- goals `car_x = 10` m and `walker_y = 5` m — fixed model goals, not
  captured from the recording;
- `step_seconds = 0.05` s per offline tick;
- `seed` and `horizon_ticks`, chosen by the operator at derivation
  time (see "Immutable offline horizon").

### Model bounds (outside-model input is rejected)

Extraction validates the poses against the kinematic model
(`opg.scenario.Scenario`); a frame outside the model yields no
scenario even when its ticket hash matches:

- `x` in [-40, 40] m, `y` in [-25, 25] m, `yaw` in [-10⁶, 10⁶] rad;
- car `speed` in [0, 12] m/s, walker `speed` in [0, 2.5] m/s —
  the role-specific caps are part of role binding;
- starts strictly before goals: car `x` < 10 m, walker `y` < 5 m;
- all values finite numbers; a frame whose backend or road geometry
  differs from the manifest is rejected.

Geometry at the permitted extremes — positions on the model boundary,
maximum role speeds, large unwrapped headings — is accepted and
reproduced numerically exactly.

## What is NOT captured

The scenario contains no trace of the following, and no offline result
may be read as recovering them:

- **human intent** — why an operator acted, or what they meant to do;
- **perception history** — what either operator saw, and when; no
  observations, observation receipts, or display state are carried;
- **controller hidden state** — manual input history, policy internal
  state, or any state a controller accumulated before the capture
  tick;
- **3-D pose** — height, pitch, roll, and body extent are not in the
  model; only planar `x`, `y`, `yaw`, and scalar `speed` exist;
- **tire dynamics** — there is no vehicle dynamics model to capture
  state from: no tire forces, steering angle, acceleration, or
  angular velocity is stored; the kinematic engine recomputes motion
  from fresh actions each tick.

Also not carried: actor IDs, applied actions or controls at any tick,
contact history, timing or latency measurements, and any frame other
than the captured one. The counterpart in each arm is a fresh policy,
not the recorded operator.

## Retained provenance

The derived artifacts retain the anchors needed to re-verify the
derivation, and only those anchors:

- source tick: `source.tick` in the scenario manifest and
  `capture_tick` in the case manifest;
- `frame_sha256`: SHA-256 of the exact captured frame line bytes,
  newline included (byte binding);
- `trace_sha256`: SHA-256 of the whole trace bytes (byte binding);
- `scenario_sha256`: canonical semantic digest of the validated
  scenario manifest; `plan_sha256` likewise for the plan;
- schemas: ticket `opg.capture-ticket.v1`, scenario
  `opg.crosswalk.v1`, plan `opg.external-policy-plan.v1`, case
  `opg.captured-policy-case.v1`.

Byte binding and semantic digest are verified separately and are
never interchangeable (trace-chain.md, "Two kinds of digest"): a
whitespace-only change to the captured frame line breaks
`frame_sha256` even though the parsed frame is identical, while
reformatting `scenario.json` leaves `scenario_sha256` unchanged and
any pose change alters it. A byte change in a *different* frame
leaves the frame binding and the derived scenario intact but changes
`trace_sha256`, which the receipt/termination check then refuses.

## Immutable offline horizon

`horizon_ticks` (1–12000 ticks at 0.05 s) and `seed` are derivation
parameters, frozen into the scenario manifest, the plan, and the case
manifest at derivation time. They are not properties of the
recording: the same captured frame derived with a different horizon
or seed yields the same initial poses but a different
`scenario_sha256` and `plan_sha256`. Once a case is built, its
horizon cannot be edited in place — `verify_captured_policy_case`
re-derives the scenario and plan from the copied sources and refuses
any byte that does not reproduce, so a changed horizon is a new case,
not a modified one. For trace-derived scenarios the seed does not
regenerate poses; the manifest stores the captured poses explicitly.

## Role and frame binding

- Extraction is keyed by `role`, never by actor order or ID: reordering
  the frame's actor list derives the identical scenario.
- The checks bind roles to the issued frame and ticket. Relabelling a
  pose against the issued ticket breaks `frame_sha256`. With a
  re-issued ticket, an inconsistent relabel still fails pair readiness
  (each applied action's role must match its actor's role), and a pose
  faster than 2.5 m/s relabelled as the walker is rejected by the
  walker speed cap.
- Boundary: the chain is unsigned (trace-chain.md, "Integrity,
  provenance, authentication"), so these bindings prove integrity
  against the issued artifacts, not authorship. They cannot establish
  that a claimed role matches the original actor's real-world
  identity: a re-issued unsigned ticket can assert a different role
  assignment, and a consistently relabelled slow pose — a car pose at
  or under the 2.5 m/s walker cap, with applied-action roles
  relabelled to match — passes derivation under such a ticket. Role
  binding therefore means "this pose was labelled walker in the chain
  the ticket binds", not "the recorded walker was at this pose". The
  contract test
  `test_slow_pose_relabel_passes_under_reissued_ticket_boundary`
  demonstrates this limitation as boundary evidence, not as a success
  claim.
- A ticket binds one tick: against the issued ticket, presenting
  another frame's hash, or the right hash at the wrong tick, fails the
  frame-digest check. Frames cannot be swapped, duplicated, or
  reordered past the contiguity and digest checks.

## One scenario for both arms

Both comparison arms derive from the single scenario above. The plan
carries one `scenario_sha256` shared by the `baseline` and
`candidate` arms; building a case for the other tested role from the
same sources yields the identical `scenario_sha256` (and a different
plan). There is no per-arm start: any difference in arm outcomes is
attributable to the arm policies and the fresh counterpart, not to
different initial states.

## Numeric verification

The derived start is verified numerically, not just by digest
equality: the scenario manifest round-trips through
`Scenario.from_manifest` to the identical poses, `load_scenario`
accepts the written `scenario.json`, and the poses pass the existing
scenario normalizer (`opg.live_start.normalize_live_start`, which
re-validates through `Scenario`) with float values equal to the
captured frame's. The normalizer canonicalizes representation only
(integers to floats, -0.0 to 0.0); it does not move poses, wrap
headings, or repair out-of-model values.

## Out of scope

This contract covers the kinematic preview only. It does not
translate a live capture into CARLA coordinates or physics state, and
a captured start makes no claim about physical contact, safety, or
real-world behaviour.
