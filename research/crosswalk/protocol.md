# Crosswalk candidate-separation protocol (pre-registration)

**Task:** T03 · Pre-register the experiment and failure criterion
**Status:** Frozen design, written before any outcome run under this protocol.
No outcome experiment has been run for this protocol, and no threshold below
was tuned on results.
**Base source:** OpenPolicyGrid preview 0.75.0, commit
`729c849361b89388fab8581ec97c3824b7505e4f`, kinematic backend (`ToyEngine`,
50 ms step) as described in `02-BASELINE.md` of the plan.
**Evidence class:** fresh kinematic rollouts only. This protocol produces no
physics, CARLA, human-subject, or road-safety evidence.

## 1. Research question

Can two candidate controllers that look similar against a familiar counterpart
separate against an independently written, responsive counterpart under matched
starts?

"Separate" is defined operationally in §5. A finding of no separation is a
result of this experiment, not a failed experiment (§9).

## 2. Design summary (frozen)

| Design element | Frozen choice |
| --- | --- |
| Changed role, primary stratum (Stratum 1) | `car` |
| Changed role, secondary stratum (Stratum 2) | `walker` (role reversal; descriptive, §5.3) |
| Candidates per stratum | Exactly two: Candidate A (baseline) and Candidate B (candidate), identities frozen in Appendix A before any outcome run |
| Counterpart per comparison | Exactly one held-out counterpart (§3.2), rerun afresh in each arm so it may react differently; its code and configuration are identical across arms |
| Familiar counterpart | One declared counterpart (§3.1) used only for the similarity precondition (§5.1) |
| Scenario cohort | 12 independent encounter starts per stratum, ordered and frozen in Appendix A before any outcome run (§4) |
| Simulation horizon | 400 ticks (20 s of simulation time at the 50 ms step; the source `Scenario` default) |
| Timing class | Synchronous, no added delay: both policies observe the same pre-step state each tick; no observation or actuation `TimingDelay`. Delayed-timing variants are a different experiment and are never pooled with this one |
| Backend | Kinematic preview only (`opg/evaluate.py` paired comparison). Native/CARLA runs require a separate protocol amendment and are never pooled with kinematic results |
| Primary endpoint | Per-arm joint success (§6.1); primary contrast is the paired mean difference under the held-out counterpart (§5.2) |
| Separation threshold | Absolute paired mean difference ≥ 0.20 (20 percentage points), frozen in §5.2 |
| Independent unit | One encounter (one frozen start, run as a baseline/candidate pair). Ticks are never independent units (§7) |
| Stopping rule | Fixed cohort; all 12 pairs per stratum are attempted; no interim outcome inspection and no optional stopping (§8) |

## 3. Controllers and counterparts

### 3.1 Candidates and the familiar counterpart

Candidate A and Candidate B are two controllers for the changed role. Before
any run under this protocol — including the familiar-counterpart screening
stage — each candidate's identity is frozen in Appendix A with: declared
label, provenance class (scripted fixture, learned policy, or other, stated
plainly), code revision or content digest, configuration, observation
capability class, and reset/reseed behaviour (§7.2). Labels alone are not
identity.

The **familiar counterpart** is the counterpart against which the candidates
were developed, tuned, or previously compared, as declared by the research
lead in Appendix A. It is used only to check the similarity precondition in
§5.1. Candidates must not be tuned, selected, or reconfigured after the
familiar stage; doing so voids the held-out comparison and requires a new
protocol version.

Scripted controllers are fixtures. They are reported as scripted controllers
and are never described as learned baselines or as representations of human
drivers or pedestrians.

### 3.2 The held-out counterpart

The **held-out counterpart** for each stratum is a controller for the
unchanged role that:

- was written independently of both candidates (different author or an
  independently developed implementation, attested in Appendix A);
- was not used to develop, tune, select, or screen either candidate;
- is **responsive**: it decides afresh from current observations each tick in
  each arm, so its actions may differ between arms in response to the
  candidate. A fixed action sequence, a replayed recording, or a
  fixed-action arm is not a responsive counterpart and cannot serve as one;
- is frozen (implementation identity and configuration) in Appendix A before
  any outcome run, and is identical in both arms of every pair.

Responsiveness is checked, not assumed: each pair records whether a reaction
witness occurred (the counterpart's first action difference between arms
occurs after the changed role's actions first diverge, with different
observed counterpart states at that point, as in `opg/evaluate.py`). A missing
witness in one pair does not prove the counterpart never reacts, but if no
pair in a stratum shows a witness, the responsive-counterpart premise is
unmet for that stratum (§9.2).

### 3.3 Observation capability

Both candidates and the counterpart receive the observation capability class
declared in Appendix A (for example the full numeric pre-step state used by
`opg/evaluate.py`, or a scoped observation class), identical across arms and
across the familiar and held-out stages. Changing the observation class
mid-study is a protocol amendment, not a tuning step. No claim is made that
any observation class corresponds to cameras, LiDAR, occlusion, or human
perception.

## 4. Scenario cohort

- The cohort is 12 encounter starts per stratum. Each start is a frozen
  scenario manifest (`opg.crosswalk.v1`: backend, 50 ms step, geometry,
  initial poses for both roles, goals, seed, horizon 400 ticks), identified
  by its manifest digest.
- Starts come from one declared source class per cohort: either seeded
  scenarios or states exported from genuinely separate recordings. The two
  source classes are not mixed inside one cohort. Different trace hashes
  alone do not establish independent encounters; recording-derived starts
  must come from separate recordings, not re-samplings of one interaction.
- The cohort is **ordered** before any outcome run: Appendix A lists the 12
  starts in run order (for recording-derived cohorts, sorted by trace digest,
  following `ENCOUNTER_COHORT_PLAN.md`). The order is part of the freeze;
  starts are not added, dropped, or reordered after outcomes are seen.
- Eligibility, checked before any policy runs: both actors present and
  before their goals; the start is not already completed; initial signed
  point-to-car-box clearance is strictly positive (a start already in
  geometric overlap is ineligible). A start failing eligibility is replaced
  only before the freeze, never after outcomes.
- The same 12 starts, in the same order, are used for the familiar stage and
  the held-out stage within a stratum, so the similarity precondition and
  the primary contrast are evaluated on identical starts.

## 5. Contrasts and decision thresholds (frozen)

### 5.1 Similarity precondition (familiar counterpart)

The premise "the candidates look similar against a familiar counterpart" is
operationalised as: under the familiar counterpart, the absolute paired mean
difference in joint success (§6.1) between Candidate B and Candidate A is
**< 0.20**. The familiar-stage result is reported in full. If the
precondition is not met, the primary question as posed does not apply to this
candidate pair; the held-out runs may still be reported descriptively, but
no "separation despite familiar similarity" claim may be made.

### 5.2 Primary contrast (held-out counterpart, Stratum 1)

For each evaluable encounter pair *i* in Stratum 1, let
`d_i = joint_success_B(i) − joint_success_A(i)` ∈ {−1, 0, +1}, where both
arms use the same frozen start and the same held-out walker counterpart,
rerun afresh per arm. The primary estimand is the mean of `d_i` over
evaluable pairs, each encounter weighted equally.

**Separation is declared if and only if |mean(d_i)| ≥ 0.20.** The sign gives
the direction (positive: B higher joint-success rate than A under these
exact conditions; negative: A higher). This 0.20 value is a frozen
minimum-meaningful-difference decision threshold for this pilot. It is not a
significance level, not a power claim, and not an equivalence margin.

**No separation** (|mean(d_i)| < 0.20) is reported as: "no separation
detected under this protocol." It must not be reported as equivalence of the
candidates, and it does not license re-running with a different threshold,
cohort, or counterpart under this protocol version.

### 5.3 Secondary stratum and secondary endpoints

Stratum 2 reverses the roles (changed role `walker`, held-out car
counterpart) with the same cohort size, horizon, timing class, endpoint
definition, and 0.20 threshold. It is a pre-registered secondary stratum:
its result is reported with the same prominence as Stratum 1, but the
confirmatory claim of this protocol rests on Stratum 1 only, and the two
strata are never pooled into one number.

Secondary endpoints (§6.2) are descriptive. They may explain a primary
result (for example, whether a joint-success difference came from completion
or from overlap), but they cannot overturn the primary decision, and no
secondary endpoint may be promoted to primary after outcomes are seen.

## 6. Outcomes

All outcome definitions use the existing kinematic metrics of
`opg/evaluate.py`. No new metric is invented by this protocol; T18 owns any
later joint-outcome reporting functions.

### 6.1 Primary endpoint: joint success

An arm achieves **joint success** if and only if both hold within the
400-tick horizon:

- `dual_completion` is true: each role reaches its goal gate (car:
  `x ≥ car_goal_x` within its lane band; walker: `y ≥ walker_goal_y` within
  the crosswalk corridor) at some tick ≤ 400; and
- `approximate_overlap_episodes` is 0: the walker's centre never enters the
  car's oriented proxy box at a sampled tick (signed clearance ≤ 0),
  counting an initial overlap as an episode.

Joint success therefore cannot be achieved by standing still: a stationary
car, a stationary walker, or both leave `dual_completion` false. Avoiding
overlap without completing is failure, not success. "Contact" in this
protocol means only this sampled geometric overlap in the kinematic model;
`physics_contact` is `unavailable` in this backend, and no physical-contact
claim may be drawn from overlap or its absence.

### 6.2 Secondary endpoints (per arm, then paired candidate-minus-baseline)

- Per-role `goal_reached`, `timed_out`, `axis_progress_fraction` (maximum
  attained fraction of the distance to the role's goal gate), and
  `completion_time_s` (first goal tick × 0.05 s; null if never reached).
- `dual_completion` alone.
- `approximate_overlap_episodes`, `minimum_signed_point_to_car_box_clearance_m`,
  and `conflict_zone_center_cooccupancy_ticks` (ticks with both actor centres
  inside the crosswalk rectangle; a centre-based sample, not a footprint or
  time-to-collision metric).
- Reaction witness presence and first-divergence ticks (§3.2).
- Completion-time differences are computed only when both arms reached the
  goal; if either arm did not reach it, the difference is null (reported as
  null, never as zero), with per-arm reached counts reported alongside.
  Null-minus-null stays null.

### 6.3 Outcome status labels

Each arm is labelled with exactly one status, derived from the columns above:

- `joint_success` — dual completion, zero overlap episodes.
- `dual_completion_with_geometric_overlap` — dual completion, ≥ 1 overlap episode.
- `partial_car_only` / `partial_walker_only` — exactly one role reached its goal.
- `stalled_no_progress` — neither role reached its goal and both roles'
  `axis_progress_fraction` < 0.05.
- `incomplete_progress` — neither role reached its goal, but at least one
  role's `axis_progress_fraction` ≥ 0.05.
- `non_evaluable` — the pair failed a matching or validity requirement (§7.3);
  the reason is recorded and the arm contributes no outcome values.

## 7. Matching, independence, and validity

### 7.1 Pair key (matching fields)

A baseline/candidate pair is a valid contrast only if both arms share the
identical pair key:

- backend and build (kinematic `ToyEngine`, source commit, runner version);
- scenario manifest digest (start poses, geometry, goals, seed, horizon);
- changed role;
- counterpart implementation identity and configuration (code revision or
  digest, not label alone);
- evaluation seed (the same scenario seed gives the same per-role seed in
  both arms);
- horizon (400 ticks) and timing class (synchronous, no delay);
- observation capability class;
- full run settings (any delay, warm-up, or controller-specific settings,
  declared identically for both arms except the changed role's controller).

If any pair-key field differs between arms, the pair is `non_evaluable`:
it is counted and its reason reported, but it contributes no contrast. A
changed counterpart version or timing class refuses the contrast outright.

### 7.2 Controller reset and stochasticity

Both candidates and the counterpart are instantiated afresh for every arm
run, with fresh internal state, following the source contract (factory
receives role and seed; no global state, wall-clock, or external inputs).
Externally stateful controllers must supply a reset/reseed receipt per arm;
without one, their pairs are `non_evaluable`. Any external stochasticity
beyond the declared seed must be disclosed in Appendix A; undisclosed
stochasticity discovered later invalidates affected pairs.

### 7.3 Independent unit and denominators

The independent unit is the **encounter**: one frozen start run as a
baseline/candidate pair. Ticks within an encounter are correlated samples of
one interaction and are never counted as independent observations. Two
encounters are independent only if they use distinct frozen starts from
distinct seeds or genuinely separate recordings (and, in any future human
variant, distinct participants); re-running the same start, re-sampling the
same recording, or varying whitespace in a trace creates no new unit.

Every stratum reports its full denominator: pairs attempted, evaluable, and
non-evaluable with reasons (matching mismatch, controller error or invalid
action, interruption, missing reset receipt). Non-evaluable pairs are never
silently dropped, never scored as zero, and never replaced after the freeze.
Abstentions and interrupted runs stay visible in the denominator.

## 8. Procedure and stopping rules

1. **Freeze.** Complete Appendix A (candidate and counterpart identities,
   ordered cohort with digests, observation class, stochasticity
   disclosures). Commit it. No outcome run under this protocol may precede
   the freeze commit.
2. **Familiar stage.** Run both candidates against the familiar counterpart
   on the 12 frozen starts (Stratum 1, then Stratum 2). Evaluate §5.1.
   Report the result regardless of outcome. No tuning or reconfiguration
   after this stage.
3. **Held-out stage.** Run both candidates against the held-out counterpart
   on the same 12 starts per stratum. Arm order within a pair is baseline
   then candidate, as in the source comparison runner; controllers are
   reset between arms (§7.2).
4. **Analysis.** Compute per-encounter outcomes, statuses, and paired
   differences; then the stratum means and the §5 decisions. Analysis code
   and settings are those declared in Appendix A.
5. **Reporting.** Publish the per-encounter table (raw arm outcomes and
   within-pair differences), denominators, witness counts, and the decision
   for each stratum, including null and non-evaluable results.

There is no interim analysis, no early stopping for apparent separation or
futility, and no cohort extension. If a run crashes or a controller errors,
that pair is recorded as non-evaluable with the error; the study continues
with the remaining frozen pairs. Any change to candidates, counterparts,
cohort, horizon, timing, thresholds, or endpoints after the freeze is a new
protocol version, and results gathered under this version are reported as
gathered.

## 9. Failure criteria

### 9.1 Candidate-level failure

An arm fails joint success if either role times out (including by standing
still or stalling) or if any geometric overlap episode occurs. A candidate
that avoids overlap only by not progressing is a failing candidate under this
protocol, in both strata.

### 9.2 Experiment-level failure / inconclusive outcomes

The experiment **fails to support a separation claim** for a stratum, and
must be reported as inconclusive for that stratum, if any of the following
holds:

- fewer than 10 of the 12 pairs are evaluable;
- no evaluable pair shows a reaction witness (the counterpart was not
  demonstrably responsive, so the research question was not tested);
- the similarity precondition (§5.1) was not met and a "separation despite
  familiar similarity" claim would be required;
- any pair-key violation is discovered after analysis (affected pairs become
  non-evaluable and the decision is recomputed and re-reported; if this
  drops the stratum below 10 evaluable pairs, it is inconclusive);
- contact evidence is mislabelled (kinematic overlap reported as physical
  contact, or unknown contact reported as no contact).

An inconclusive stratum is reported with its raw data and the reason; it is
not repaired by adding starts, swapping counterparts, or relaxing matching
under this protocol version.

### 9.3 Null interpretation

No separation (|mean(d_i)| < 0.20 with ≥ 10 evaluable pairs and the
responsive premise met) is a **result**: under this counterpart, these
starts, this horizon, and this backend, the candidates did not separate by
the frozen margin. It is reported with the same prominence as a separation
finding. It does not establish that the candidates are equivalent, that they
would not separate under other counterparts or starts, or that either
candidate is good in any absolute sense.

## 10. Analysis plan

- One row per encounter × stratum: pair key digest, both arms' raw outcomes
  (§6.2), both statuses, within-pair differences, witness fields, and
  evaluability with reason.
- Stratum summaries average within-encounter paired differences with equal
  weight per encounter; longer or shorter traces never dominate because the
  unit is the encounter, not the tick. Raw per-encounter values are always
  reported alongside any mean.
- This pilot is **descriptive**: it reports the frozen-threshold decision,
  raw pairs, and counts. It makes no power claim, no significance claim, and
  no confidence-interval claim. If a later task (T19) adds interval
  estimation, it must resample independent encounters (not ticks) with a
  disclosed fixed seed, under its own pre-registered amendment.
- No subgroup, per-start, or per-seed claim is confirmatory. Any pattern
  noticed outside §5 is labelled exploratory and requires a new
  pre-registration to test.
- Human sessions are out of scope for this protocol. They require the
  consent and retention rules of T14 and the pilot design of T15, and human
  data are never pooled with these synthetic trials.

## 11. Claims this protocol suppresses

Reports under this protocol must not claim:

- **Safety:** joint success is a geometric progress/no-overlap outcome in a
  kinematic toy model. It is not road safety, not collision avoidance in the
  physical world, and not a safety ranking of the candidates.
- **Causation beyond the paired contrast:** the only licensed statement is
  conditional and descriptive, of the form "under held-out counterpart W,
  on starts S, at horizon 400 ticks on the kinematic backend, candidate B's
  joint-success rate differed from candidate A's by X." No claim that a
  candidate causes safer behaviour in general, in other simulators, or on
  roads.
- **General population:** results describe these controllers, this
  counterpart, and these starts. They do not generalise to drivers,
  pedestrians, learned policies in general, or other crossings.
- **Novelty:** this protocol tests separation under a held-out counterpart;
  it claims no novelty for the method, the benchmark, or any candidate.
- **Physics contact:** kinematic approximate overlap is not physical
  contact, and its absence is not evidence of no contact. Native contact
  evidence belongs to the CARLA track (T21–T27) under separate protocols.
- **Leaderboard ranking:** exactly two candidates are compared. No ranking
  across other controllers, counterparts, or studies may be constructed
  from these results.

## 12. Verification walkthrough (handwritten outcomes)

The following three handwritten arm outcomes are checked against §6 by hand.
They are definitional checks of the outcome columns, not experimental data.
Each yields a distinct combination of progress, contact, and status columns,
and none of the three is a joint success.

| Column | (a) Both stand still | (b) Car stalled, walker finishes | (c) Both finish, with overlap |
| --- | --- | --- | --- |
| Car `axis_progress_fraction` | 0.00 | 0.02 | 1.00 |
| Car `goal_reached` / `timed_out` | false / true | false / true | true / false |
| Car `completion_time_s` | null | null | recorded (≤ 20.0) |
| Walker `axis_progress_fraction` | 0.00 | 1.00 | 1.00 |
| Walker `goal_reached` / `timed_out` | false / true | true / false | true / false |
| Walker `completion_time_s` | null | recorded (≤ 20.0) | recorded (≤ 20.0) |
| `dual_completion` | false | false | true |
| `approximate_overlap_episodes` | 0 | 0 | ≥ 1 |
| `minimum_signed_..._clearance_m` | > 0 | > 0 | ≤ 0 |
| `conflict_zone_center_cooccupancy_ticks` | 0 | 0 | ≥ 0 (may be 0 if overlap sampled outside centre zone) |
| `physics_contact` | unavailable | unavailable | unavailable |
| Joint success (§6.1) | **false** | **false** | **false** |
| Status (§6.3) | `stalled_no_progress` | `partial_walker_only` | `dual_completion_with_geometric_overlap` |

Reading the walkthrough: (a) shows that zero overlap with zero progress is
failure, not success — the progress columns separate it from any completing
arm. (b) shows a "safe-looking" arm (no overlap, walker completes) that
still fails because the car stalled — the per-role progress and
`dual_completion` columns separate it from (a), and the status label names
the stalling role. (c) shows that completion by both roles still fails joint
success when geometric overlap occurred — the contact columns
(`approximate_overlap_episodes`, minimum clearance) separate it from a clean
dual completion, which is the only arm shape that can be `joint_success`.
The three rows are pairwise distinct in progress, contact, and status, as
required.

## 13. Open decisions (for the research lead; resolved only in Appendix A)

The following are deliberately not guessed in this document. Each must be
resolved in Appendix A **before the freeze commit** (§8 step 1); until then
this protocol authorises no outcome run.

1. **Candidate identities:** the concrete Candidate A and Candidate B for
   each stratum, with provenance class, code revision/digest, and
   configuration. (This protocol freezes the contrast structure and
   thresholds; it does not name the controllers.)
2. **Familiar counterpart identity** per stratum, with the declaration of
   how the candidates were developed/tuned against it.
3. **Held-out counterpart identity** per stratum, with the independence
   attestation (author/implementation distinct from both candidates; not
   used in candidate development or selection).
4. **Cohort source class and exact starts:** seeded scenarios vs
   recording-derived starts (one class per cohort), the 12 concrete
   manifests/seeds or recording digests, and their frozen order.
5. **Observation capability class** (§3.3) actually used by all controllers.
6. **External stochasticity disclosures** and reset/reseed receipt format
   for any stateful controller (§7.2).
7. **Analysis implementation:** the exact script/settings that compute §6
   outcomes and §10 summaries from run outputs, to be frozen by digest.

Explicitly out of scope for this protocol, requiring separate
pre-registrations: native/CARLA comparisons, human-subject pilots, delayed
timing classes, interval estimation, and any cohort larger than the frozen
12 per stratum.

## Appendix A. Freeze record (complete before any outcome run)

To be filled in and committed before §8 step 2. Empty fields mean the study
has not started.

| Field | Stratum 1 (car changed) | Stratum 2 (walker changed) |
| --- | --- | --- |
| Candidate A identity / digest / provenance | — | — |
| Candidate B identity / digest / provenance | — | — |
| Familiar counterpart identity / digest | — | — |
| Held-out counterpart identity / digest / independence attestation | — | — |
| Cohort source class | — | — |
| 12 ordered start manifest digests (run order) | — | — |
| Observation capability class | — | — |
| Stochasticity disclosures / reset receipts | — | — |
| Analysis script digest | — | — |
| Freeze commit SHA and date | — | — |
