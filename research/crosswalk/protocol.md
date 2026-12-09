# Crosswalk candidate-separation protocol (pre-registration)

**Task:** T03 · Pre-register the experiment and failure criterion
**Status:** Freeze record completed in Appendix A (cohort, identities,
adapters, scoring procedure, gates), written before any outcome run under
this protocol and pending research-lead (Codex) acceptance of the freeze.
No outcome experiment has been run for this protocol, and no threshold below
was tuned on results. One item is unresolved and blocks any rollout until
ruled on: upstream independent authorship of the held-out counterparts
(§3.2, Appendix A.5).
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
| Candidates per stratum | Exactly two: Candidate A (baseline) and Candidate B (candidate), identities frozen in Appendix A.2 (scripted fixtures at the pin) |
| Counterpart per comparison | Exactly one held-out counterpart (§3.2), rerun afresh in each arm so it may react differently; its code and configuration are identical across arms |
| Familiar counterpart | One declared counterpart (§3.1) used only for the similarity precondition (§5.1) |
| Scenario cohort | The same 12 seeded starts (seeds 0–11, ascending) in both strata and both stages, frozen as manifests in Appendix A.1 (§4) |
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

- uses decision logic distinct from both candidates and was not used to
  develop, tune, select, or screen either candidate for this protocol
  (attested in Appendix A.5). Upstream independent authorship is **not**
  established: the pin is a single source commit with one recorded author,
  so independent upstream development is recorded as UNRESOLVED in
  Appendix A.5 and requires a research-lead ruling before any rollout;
- is **responsive**: it decides afresh from current observations each tick in
  each arm, so its actions may differ between arms in response to the
  candidate. A fixed action sequence, a replayed recording, or a
  fixed-action arm is not a responsive counterpart and cannot serve as one;
- is frozen (implementation identity and configuration) in Appendix A before
  any outcome run, and is identical in both arms of every pair.

Responsiveness is checked, not assumed: each pair records whether a
qualifying reaction witness occurred (§5.4) — the counterpart's first
different action occurs strictly after the changed role's first different
action, and at that response the counterpart observes a different
changed-role pose/speed than in the other arm. Note the source asymmetry:
`evaluate.compare` emits a witness record whose `after_car_divergence` and
`car_observations_differ` flags must both be true to qualify, while
`compare_walkers` emits a witness only when both conditions already hold.
A missing witness in one pair does not prove the counterpart never reacts,
but if no common-start pair in a stratum shows a qualifying witness, the
responsive-counterpart premise is unmet for that stratum (§9.2).

### 3.3 Observation capability

Both candidates and the counterpart receive the observation capability class
declared in Appendix A (for example the full numeric pre-step state used by
`opg/evaluate.py`, or a scoped observation class), identical across arms and
across the familiar and held-out stages. Changing the observation class
mid-study is a protocol amendment, not a tuning step. No claim is made that
any observation class corresponds to cameras, LiDAR, occlusion, or human
perception.

## 4. Scenario cohort

- The cohort is 12 seeded encounter starts, `Scenario.seeded(seed,
  horizon_ticks=400)` for seeds 0 through 11 in ascending order, frozen as
  complete `opg.crosswalk.v1` manifests in Appendix A.1 with their
  `opg.encounter._digest` SHA-256 digests. The same 12 starts, in the same
  order, are used in both stages (familiar and held-out) and both strata;
  Stratum 2 role reversal reuses this cohort descriptively.
- Evaluation loads the frozen manifests (`Scenario.from_manifest`) and
  verifies each digest before scoring; it does not regenerate starts from
  seeds. Seeded regeneration was used only to materialize and audit the
  freeze (Appendix A.7).
- Eligibility, verified at materialization for all 12 starts: manifest
  round-trip through `Scenario.from_manifest` reproduces the manifest;
  both poses are before their goals (`car.x < car_goal_x`,
  `walker.y < walker_goal_y`; also enforced by `Scenario` validation);
  initial signed point-to-car-box clearance (`_signed_clearance` in
  `opg/evaluate.py`) is strictly positive. Actual clearance values are
  recorded in Appendix A.1. A start failing eligibility would have blocked
  the freeze; none did.
- The order is part of the freeze; starts are not added, dropped, or
  reordered after outcomes are seen. Non-evaluable pairs are handled by
  the gates in §5.4, never by replacement.

## 5. Contrasts and decision thresholds (frozen)

### 5.1 Similarity precondition (familiar counterpart)

The premise "the candidates look similar against a familiar counterpart" is
operationalised as: under the familiar counterpart, the absolute paired mean
difference in joint success (§6.1) between Candidate B and Candidate A,
computed on common starts (§5.4), is **< 0.20**. The familiar-stage result is reported in full. If the
precondition is not met, the primary question as posed does not apply to this
candidate pair; the held-out runs may still be reported descriptively, but
no "separation despite familiar similarity" claim may be made.

### 5.2 Primary contrast (held-out counterpart, Stratum 1)

For each evaluable encounter pair *i* in Stratum 1, let
`d_i = joint_success_B(i) − joint_success_A(i)` ∈ {−1, 0, +1}, where both
arms use the same frozen start and the same held-out walker counterpart,
rerun afresh per arm. The primary estimand is the mean of `d_i` over
common starts (pairs evaluable in both stages, §5.4), each encounter
weighted equally.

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
counterpart) with the same 12-start cohort, horizon, timing class, and
endpoint definition. It is descriptive and unpooled: its common-start mean
and raw pairs are reported with the same prominence as Stratum 1, with the
0.20 value as a descriptive reference only; no separation declaration is
made for Stratum 2, the confirmatory claim of this protocol rests on
Stratum 1 only, and the two strata are never pooled into one number.

### 5.4 Evaluability gates and the gated decision (frozen)

Per stratum, all 12 pairs are attempted in each stage, Candidate A then
Candidate B, each arm from a fresh reset. Report, per stratum: pairs
attempted (12), evaluable in the familiar stage, evaluable in the held-out
stage, evaluable in both stages (**common starts**), and every exclusion
with its reason. The gated decision is computed on common starts only and
requires **≥10 evaluable pairs in each stage AND ≥10 common starts**.

- **Familiar gate:** on common starts under the familiar counterpart,
  |mean(d_i)| < 0.20 (§5.1).
- **Held-out responsiveness gate:** ≥1 qualifying witness on common
  starts: the counterpart's first different action is strictly after the
  changed role's first different action, and the counterpart observes a
  different changed-role pose/speed at that response. Record both
  divergence ticks, the observed states in both arms, and both counterpart
  actions (exact fields in Appendix A.4).
- **Failed gate** (either gate, or either denominator below 10): the
  stratum is inconclusive; report raw pairs, denominators, and descriptive
  results only (§9.2).
- **Both gates met:** Stratum 1 separates iff |mean(d_i)| ≥ 0.20 on common
  starts under the held-out counterpart; below 0.20 the result is "no
  separation detected under this protocol" (§5.2). Stratum 2 remains
  descriptive (§5.3).

The 0.20 threshold, raw-pair and denominator reporting, and the ban on
power/equivalence claims (§10) are unchanged by these gates.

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

1. **Freeze.** Appendix A is completed and committed with this version;
   the freeze takes effect on research-lead acceptance, and the unresolved
   upstream-independence item (Appendix A.5) must be ruled on before
   step 2. No outcome run under this protocol may precede that acceptance.
2. **Familiar stage.** Run both candidates against the familiar counterpart
   on the 12 frozen starts (Stratum 1, then Stratum 2). Evaluate §5.1.
   Report the result regardless of outcome. No tuning or reconfiguration
   after this stage.
3. **Held-out stage.** Run both candidates against the held-out counterpart
   on the same 12 starts per stratum. Arm order within a pair is Candidate A
   then Candidate B, as in the source comparison runner; controllers are
   instantiated afresh and the engine reset between arms (§7.2).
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

- fewer than 10 pairs are evaluable in either stage, or fewer than 10
  starts are evaluable in both stages (common starts), in that stratum
  (§5.4);
- no common-start pair shows a qualifying reaction witness (§5.4) (the
  counterpart was not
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

Freeze recheck: at freeze time the three handwritten rows were rechecked
against the §6.1/§6.3 definitions — (a) joint success false,
`stalled_no_progress`; (b) false, `partial_walker_only`; (c) false,
`dual_completion_with_geometric_overlap` — and all three still pass. The
recheck applied the outcome definitions to the handwritten columns only;
no controller was run.

## 13. Decisions resolved in Appendix A (and one unresolved item)

The items below were open in the pre-freeze version. Each is now resolved
in Appendix A, except item 3's upstream-authorship half, which is recorded
as UNRESOLVED and blocks any rollout until the research lead rules on it.

1. **Candidate identities:** resolved, Appendix A.2 (scripted fixtures at
   the pin, with file digests and entry points).
2. **Familiar counterpart identity** per stratum: resolved, Appendix A.2,
   with the pinned familiar-comparison provenance for each pairing.
3. **Held-out counterpart identity** per stratum: identities resolved,
   Appendix A.2. Protocol-level non-use (not used to develop, tune, screen,
   or select either candidate for this protocol) is attested in
   Appendix A.5. Upstream independent authorship is UNRESOLVED: the pin is
   a single source commit (`729c8493`) with one recorded author and no
   per-file development history, so independence of upstream development
   cannot be substantiated from the pin. This must return to the research
   lead for a ruling before any rollout.
4. **Cohort source class and exact starts:** resolved, Appendix A.1
   (seeded class, seeds 0–11, complete frozen manifests with digests).
5. **Observation capability class:** resolved, Appendix A.2/A.4
   (synchronous full numeric evaluator pre-step observation, identical
   across arms and stages; the Python-car adapter translation is frozen in
   Appendix A.3).
6. **External stochasticity disclosures:** resolved, Appendix A.2 — all
   frozen controllers are deterministic functions of the observation with
   no external randomness; fresh instances per arm supply the reset
   behaviour of §7.2.
7. **Analysis implementation:** resolved, Appendix A.4 (frozen scoring and
   reporting procedure, digested; `opg/evaluate.py` at the pin).

Explicitly out of scope for this protocol, requiring separate
pre-registrations: native/CARLA comparisons, human-subject pilots, delayed
timing classes, interval estimation, and any cohort larger than the frozen
12 per stratum.

## Appendix A. Freeze record (completed; pending research-lead acceptance)

This appendix is the freeze. No outcome run under this protocol may precede
research-lead acceptance of this record, and the unresolved item in A.5
must be ruled on before any rollout. Base source pin:
`729c849361b89388fab8581ec97c3824b7505e4f` (preview 0.75.0). Base protocol
commit: `5f11c43`. The freeze commit is the commit introducing this version
of Appendix A on branch `work/T03-protocol`; its SHA is recorded in the
integrator ledger (a commit cannot embed its own SHA).

### A.1 Cohort: 12 frozen seeded starts (seeds 0–11, ascending)

Materialized controller-free with `Scenario.seeded(seed, horizon_ticks=400)`.
Digests are `opg.encounter._digest(manifest)` (canonical JSON, SHA-256).
Clearance is the initial `_signed_clearance(car, walker)` from
`opg/evaluate.py` (signed distance from walker centre to the car's oriented
proxy box; strictly positive means no initial geometric overlap).
Evaluation loads these frozen manifests via `Scenario.from_manifest` and
verifies each digest before scoring; starts are never regenerated from
seeds for scoring. The same 12 starts are used in both stages and both
strata (role reversal reuses the cohort descriptively).

| Seed | Manifest digest (SHA-256) | Initial clearance (m) | Round-trip | Both before goals | Clearance > 0 |
| --- | --- | --- | --- | --- | --- |
| 0 | `ad034724894153046640e520ef461ac0b1b28e1300aa74610361639b742d2a19` | 14.710630 | pass | pass | pass |
| 1 | `9d1964bdd9cbb581634a0ecbc42e9c7bd4763c514323a3df9b05026245563cf7` | 13.348009 | pass | pass | pass |
| 2 | `bcf98e204d9ae1d6ef40595a27a3b9ebf4615a870a479b451d9db68f9e8e405d` | 14.962469 | pass | pass | pass |
| 3 | `216a876a1a3290bca23c3ec886926672ea898d73639e57903a0c690829eaa2be` | 13.490576 | pass | pass | pass |
| 4 | `4c50ef4d864a7bc87709bb337964d8ae48bb950815d0f2c55e221186dbe8849c` | 13.409735 | pass | pass | pass |
| 5 | `6da4d47855e6c3c615122fb55e3a7dd4f71020767f9935d4286aa42ba3fd74f4` | 14.276158 | pass | pass | pass |
| 6 | `f3a00d0fcfe91ea378e07176650415b1ab88e984ac8b37a42f963fe8f57fad35` | 14.622667 | pass | pass | pass |
| 7 | `a9ec7ccf52edf820d3022fa1608daf2aaf1b967ccaa97b4ae886ed34600fc709` | 13.589397 | pass | pass | pass |
| 8 | `d8f1b59a7651ae353426d451484a491b1d3e5b1537f974399ad484c8a9a50519` | 13.549936 | pass | pass | pass |
| 9 | `f7a8dab766c4f43b6d1b4771c32cc5b6c2b02f394ebc742102de209964d1abba` | 13.898940 | pass | pass | pass |
| 10 | `8dc5793a9148edd6b090c09ca1c481cb986fcfc10a15c437dc419ad6fd3fc496` | 14.120222 | pass | pass | pass |
| 11 | `eaf6e266a29283ef178e737848704f0f0a92f0617b1dcb9caefe909f72ae245f` | 13.910958 | pass | pass | pass |

Complete frozen manifests (canonical JSON, keys sorted):

Seed 0 (digest `ad034724894153046640e520ef461ac0b1b28e1300aa74610361639b742d2a19`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -16.688843703050097, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.206363522352242, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 0, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 1 (digest `9d1964bdd9cbb581634a0ecbc42e9c7bd4763c514323a3df9b05026245563cf7`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.268728488224802, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.277946989549786, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 1, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 2 (digest `bcf98e204d9ae1d6ef40595a27a3b9ebf4615a870a479b451d9db68f9e8e405d`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -16.9120685437785, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.358261989647479, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 2, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 3 (digest `216a876a1a3290bca23c3ec886926672ea898d73639e57903a0c690829eaa2be`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.475929254183782, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.035383380236761, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 3, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 4 (digest `4c50ef4d864a7bc87709bb337964d8ae48bb950815d0f2c55e221186dbe8849c`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.47209617947487, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -5.6825328273845725, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 4, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 5 (digest `6da4d47855e6c3c615122fb55e3a7dd4f71020767f9935d4286aa42ba3fd74f4`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -16.245803389779404, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.1934295914085835, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 5, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 6 (digest `f3a00d0fcfe91ea378e07176650415b1ab88e984ac8b37a42f963fe8f57fad35`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -16.586680167523326, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.257563233855781, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 6, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 7 (digest `a9ec7ccf52edf820d3022fa1608daf2aaf1b967ccaa97b4ae886ed34600fc709`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.647665529666325, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -5.720679339139601, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 7, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 8 (digest `d8f1b59a7651ae353426d451484a491b1d3e5b1537f974399ad484c8a9a50519`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.453411718762098, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.369836028667506, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 8, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 9 (digest `f7a8dab766c4f43b6d1b4771c32cc5b6c2b02f394ebc742102de209964d1abba`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.926014715630043, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -5.898649545116033, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 9, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 10 (digest `8dc5793a9148edd6b090c09ca1c481cb986fcfc10a15c437dc419ad6fd3fc496`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -16.14280518937983, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -5.943111243740091, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 10, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

Seed 11 (digest `eaf6e266a29283ef178e737848704f0f0a92f0617b1dcb9caefe909f72ae245f`):

```json
{"backend": "kinematic-dev", "goals": {"car_x": 10.0, "walker_y": 5.0}, "horizon_ticks": 400, "initial": {"car": {"speed": 0.0, "x": -15.904759107019638, "y": -1.8, "yaw": 0.0}, "walker": {"speed": 0.0, "x": 0.0, "y": -6.047817908864396, "yaw": 1.5707963267948966}}, "road": {"center_y": 0, "crossing_half_width": 1.6, "crossing_x": 0, "half_width": 4}, "schema": "opg.crosswalk.v1", "seed": 11, "source": {"kind": "seeded"}, "step_seconds": 0.05}
```

### A.2 Controller identities (all scripted fixtures at the pin)

Provenance class for every identity below: scripted fixture. None is a
learned policy or a representation of a human driver or pedestrian.
Observation capability class for all controllers: the synchronous full
numeric evaluator pre-step observation (`opg.evaluate.Observation`: tick,
both poses, both goals), identical across arms and stages, no delay. The
Python-car held-out counterpart receives that observation translated by
the frozen adapter in A.3. Stochasticity: every frozen controller is a
deterministic function of the observation; no external randomness, no
wall-clock, no global state. Fresh instances per arm: JSON tables are
compiled per run via `opg.policy_spec.compile_spec` (factory invoked by
the evaluator per arm) and the evaluator resets the engine per arm, which
supplies the §7.2 reset behaviour; no separate reset receipt is required
for these stateless fixtures.

**Stratum 1 (car changed):**

| Role in design | Identity / entry point | Raw file SHA-256 | Spec digest |
| --- | --- | --- | --- |
| Candidate A | `examples/car_rule_policy.json`, compiled by `opg.policy_spec.compile_spec(spec, "car")`, LocalPolicy name `rules-v1:f64f1b5f4ba00923f28f117966452d9d34c2cfea4286a4355917820b054d9a40` | `994249f6dfaf4f20ad093e227d31ce71e6aa75d82df685e3ab157efaa75b7f04` | `f64f1b5f4ba00923f28f117966452d9d34c2cfea4286a4355917820b054d9a40` |
| Candidate B | `examples/crossing_reactive_car.json`, compiled by `opg.policy_spec.compile_spec(spec, "car")`, LocalPolicy name `rules-v1:4ccfd67391a2f80740f5e2a64f7d8f10d7a1ecc51db127b431a2294afe57a315` | `0f48dbdd28cff4550616e58daa0ea42ccc8a71381acb2aa18a4aaf7480c0f768` | `4ccfd67391a2f80740f5e2a64f7d8f10d7a1ecc51db127b431a2294afe57a315` |
| Familiar counterpart | `constant-forward-walker-v1` (`_WALKER_DESIGN` in `opg/crossing_policy_plan.py`), constant action `{"dx": 0, "dy": 1, "speed": 1.4}`, as paired in `CROSSING_POLICY.md`; evaluator adapter frozen in A.3 | `opg/crossing_policy_plan.py`: `22a637d98b883f4029f371b0903bde7ad6b6ca12f5342566ab79336fd5204d83`; `CROSSING_POLICY.md`: `fc5af70c569b9736665d09192dbdc9a6de8dfdf15becabf8f608c338577de652` | n/a (not a JSON spec) |
| Held-out counterpart | `examples/walker_rule_policy.json`, compiled by `opg.policy_spec.compile_spec(spec, "walker")`, LocalPolicy name `rules-v1:3931e88760153486978cc60379f65529b8d288555ef4fd16f514c84e8d786b24` | `33a5a03363cfa18495bdba93e31a36ab4222bb47e8c69ea8c2a8bccefd3593cc` | `3931e88760153486978cc60379f65529b8d288555ef4fd16f514c84e8d786b24` |

JSON spec digests are `opg.policy_spec.spec_digest` (canonical normalized
spec). The shared rule compiler is `opg/policy_spec.py`, SHA-256
`ef28b5d5cacde6c9f70e7b9395d509379e478523b23643cc58482230d141d863`. Familiar-pairing provenance: `CROSSING_POLICY.md`
pairs `examples/car_rule_policy.json` (baseline) against
`examples/crossing_reactive_car.json` (candidate) with the constant-forward
walker; Candidates A/B and the familiar counterpart are taken from that
pinned familiar comparison unchanged.

**Stratum 2 (walker changed):**

| Role in design | Identity / entry point | Raw file SHA-256 | Spec digest |
| --- | --- | --- | --- |
| Candidate A | `gap` in `opg/evaluate.py::_walker` (evaluator policy name `"gap"`) | `opg/evaluate.py`: `4e3727624c4372fcb9ee5b7c3de3e5c8020471cb7abe5beee8e89fa1b4145a15` | n/a (builtin evaluator policy) |
| Candidate B | `walk` in `opg/evaluate.py::_walker` (evaluator policy name `"walk"`) | `opg/evaluate.py`: `4e3727624c4372fcb9ee5b7c3de3e5c8020471cb7abe5beee8e89fa1b4145a15` | n/a (builtin evaluator policy) |
| Familiar counterpart | `yield` in `opg/evaluate.py::_car` (evaluator policy name `"yield"`), as paired in `examples/generate_research_reference.py` (`build_encounter_plan(..., role="walker", baseline="gap", candidate="walk", fixed="yield")`) | `opg/evaluate.py`: `4e3727624c4372fcb9ee5b7c3de3e5c8020471cb7abe5beee8e89fa1b4145a15`; `examples/generate_research_reference.py`: `335a9ec6ec7d6f6ac98bd999306d6a6c2c0e01adb5a1ad16291d4fd98a668edc` | n/a (builtin evaluator policy) |
| Held-out counterpart | `opg/policy.py::act("car", observation)`, bundled Python crossing controller, via the frozen adapter in A.3 (LocalPolicy name `bundled-python-car:opg.policy.act`) | `opg/policy.py`: `6aea13cefa06ec5dd10f3c89ab50d6ad81a4f5969e9ab1c10cfd6c4d065f6a7b` | n/a (Python function, not a JSON spec) |

Supporting source digests: `opg/scenario.py` `ef9964802bdd7590a246fc9a3d1ae43bbf9266a957b709c9c54f8c519dfc109c`;
`opg/encounter.py` `46c7425de18eb32f73739cd099edc414b230e9269fac3936c39d81db9fd5cc0f` (defines `_digest`).

### A.3 Frozen evaluator adapters (exact text)

The two counterparts that are not native evaluator policies enter the
evaluator as `opg.evaluate.LocalPolicy` instances built by exactly this
text. The Python-car adapter translates each evaluator pre-step observation
to: ego = the car pose; road = the pinned Scenario road geometry
(`opg.scenario.GEOMETRY`); nearby = the walker pose with `role="walker"`
when the Euclidean car–walker distance is ≤ 22.0 m, otherwise empty. It
calls `opg.policy.act("car", observation)` directly. Instances are fresh
and stateless per arm (the evaluator invokes the factory per run; the
returned closures hold no state), input is the synchronous full numeric
evaluator observation, with no delay and no external randomness. This text
was syntax-checked at freeze time; no controller was instantiated or run.

SHA-256 of the exact adapter text below (UTF-8, LF line endings, including
the final newline): `3931ebe54e579d0ce0d1ffe8b70d168d0d848d603616d68270d8face4c5335fb`

```python
import math

from opg.evaluate import LocalPolicy
from opg.policy import act as _policy_act
from opg.scenario import GEOMETRY


def _constant_walker_factory(ctx):
    if ctx.role != "walker":
        raise ValueError("constant-forward-walker-v1 used for the wrong role")

    def act(obs):
        return {"dx": 0, "dy": 1, "speed": 1.4}

    return act


CONSTANT_WALKER = LocalPolicy("constant-forward-walker-v1", _constant_walker_factory)


def _python_car_factory(ctx):
    if ctx.role != "car":
        raise ValueError("bundled Python car used for the wrong role")

    def act(obs):
        nearby = []
        if math.hypot(obs.walker.x - obs.car.x, obs.walker.y - obs.car.y) <= 22.0:
            nearby.append({"role": "walker", "x": obs.walker.x, "y": obs.walker.y,
                           "yaw": obs.walker.yaw, "speed": obs.walker.speed})
        observation = {
            "ego": {"x": obs.car.x, "y": obs.car.y, "yaw": obs.car.yaw, "speed": obs.car.speed},
            "road": dict(GEOMETRY),
            "nearby": nearby,
        }
        return _policy_act("car", observation)

    return act


PYTHON_CAR = LocalPolicy("bundled-python-car:opg.policy.act", _python_car_factory)
```

### A.4 Frozen scoring and reporting procedure

Runner: `opg.evaluate` (`RUNNER_VERSION = "opg.reactive.v1"`) at the pin,
`opg/evaluate.py` SHA-256 `4e3727624c4372fcb9ee5b7c3de3e5c8020471cb7abe5beee8e89fa1b4145a15`, using
`evaluate.compare` (Stratum 1) and `evaluate.compare_walkers` (Stratum 2).
The capture/encounter CLI (`opg/encounter.py::evaluate_encounter` and the
capture commands) is trace-based — it selects states from recorded traces —
and does not implement this seeded two-stage design; scoring calls the
evaluator functions programmatically on the frozen manifests, per the
procedure text below.

SHA-256 of the exact procedure text below (UTF-8, LF line endings,
including the final newline): `6c6e9bbb8aac38b23efb4008f0579b5a993ebe1f8d29b93314477461c2e4f828`. The scoring freeze is the
pair (evaluate.py digest above, procedure-text digest here); recomputing
both from the pin and this appendix must reproduce them.

```text
Scoring and reporting procedure (frozen; runner opg.reactive.v1, opg/evaluate.py at pin 729c8493)

Inputs: the 12 frozen manifests in Appendix A.1, in listed order. For each
manifest: scenario = Scenario.from_manifest(manifest); verify
opg.encounter._digest(manifest) equals the frozen digest for that seed.
A digest mismatch makes the pair non_evaluable (reason:
manifest_digest_mismatch) and is reported; the manifest is never regenerated
from the seed for scoring.

Policy construction (fresh instances per arm; the evaluator calls each
LocalPolicy factory once per run, and run() resets the engine per arm):
- Stratum 1 Candidate A = compile_spec(load examples/car_rule_policy.json, "car");
  Candidate B = compile_spec(load examples/crossing_reactive_car.json, "car");
  familiar walker = CONSTANT_WALKER (Appendix A.3);
  held-out walker = compile_spec(load examples/walker_rule_policy.json, "walker").
  JSON loads use opg.policy_spec.load_spec on the file bytes.
- Stratum 2 Candidate A = "gap", Candidate B = "walk" (opg/evaluate.py::_walker);
  familiar car = "yield" (opg/evaluate.py::_car);
  held-out car = PYTHON_CAR (Appendix A.3).

Pair execution (A then B, fresh reset per arm, synchronous, no TimingDelay):
- Stratum 1, each stage: evaluate.compare(scenario, baseline_car=A,
  candidate_car=B, walker=<stage walker>).
- Stratum 2, each stage: evaluate.compare_walkers(scenario,
  baseline_walker="gap", candidate_walker="walk", car=<stage car>).

Per-arm joint success: metrics["dual_completion"] is true AND
metrics["approximate_overlap_episodes"] == 0. d_i = joint_success_B(i) -
joint_success_A(i) in {-1, 0, +1}. Secondary endpoints and statuses are read
from the same metrics dict per protocol sections 6.2-6.3.

Evaluable pair: the compare call returns both arms without PolicyError or
other exception, the manifest digest matched, and the pair key (protocol
section 7.1) is identical across arms (same scenario, counterpart identity,
horizon 400, no delay, same observation class). Otherwise the pair is
non_evaluable with its reason recorded; it is never scored as zero and never
replaced.

Gates, per stratum: report pairs attempted (12), evaluable in the familiar
stage, evaluable in the held-out stage, evaluable in both stages (common
starts), and every exclusion with reason. The gated decision uses common
starts only and requires >=10 evaluable pairs in each stage AND >=10 common
starts. Familiar gate (common starts): abs(mean(d_i)) < 0.20 under the
familiar counterpart. Held-out responsiveness gate: >=1 qualifying witness
on common starts. Stratum 1 qualifying witness: walker_response is not None
AND after_car_divergence is true AND car_observations_differ is true (this
encodes: counterpart first different action strictly after the changed
role's first different action, with different observed changed-role
pose/speed at that response). Stratum 2 qualifying witness: car_response is
not None (compare_walkers emits it only when the first different car action
is strictly after the first different walker action and the observed walker
poses differ). For every qualifying witness record: changed-role first
divergence tick (first_car_action_difference_tick or
first_walker_action_difference_tick), witness action_tick and
observation_tick, both arms' observed changed-role poses, and both arms'
counterpart actions.

Decision: if any gate fails, the stratum is inconclusive; report raw pairs,
denominators, and descriptive summaries only. If all gates pass, Stratum 1
separates iff abs(mean(d_i)) >= 0.20 on common starts under the held-out
counterpart; below 0.20 report "no separation detected under this
protocol." Stratum 2 is descriptive and unpooled: report its common-start
mean and raw pairs with the 0.20 value as a descriptive reference only, and
make no separation declaration. No power, significance, or equivalence
claim is made in either stratum.

Reporting: one row per encounter x stratum x stage with pair-key digest,
both arms' section 6.2 outcomes and section 6.3 statuses, d_i, witness
fields, and evaluability with reason; stratum summaries average d_i with
equal weight per encounter over the stated denominator (common starts for
gated decisions; stage denominators also reported). Raw per-encounter values
are always published alongside any mean.
```

### A.5 Attestation and its provenance

Attestation (research lead, committed with this freeze):

> We fixed the candidate identities from the pinned familiar comparisons.
> The held-out policies use distinct decision logic that reads the other
> role's current state and computes a fresh action in each arm. The
> candidate and held-out JSON tables share a rule compiler. We did not use
> either held-out policy or its outcomes to develop, tune, screen, or
> select either candidate for this protocol. No study rollout preceded
> the freeze.

Substantiation, sentence by sentence (static source inspection at the pin;
no controller was run):

1. *Candidate identities from the pinned familiar comparisons* —
   substantiated. Stratum 1 A/B and the constant-forward walker are the
   bundled `CROSSING_POLICY.md` pairing (`car_rule_policy.json` baseline,
   `crossing_reactive_car.json` candidate, walker design
   `constant-forward-walker-v1` with constant action dx=0, dy=1,
   speed=1.4 in `opg/crossing_policy_plan.py`). Stratum 2 `gap`/`walk`
   against fixed `yield` is the pairing in
   `examples/generate_research_reference.py`. Digests in A.2.
2. *Distinct decision logic reading the other role's current state, fresh
   action each arm* — substantiated statically. The held-out walker table
   (`walker_rule_policy.json`) reads fields `car.x`, `car.speed`, and
   `walker.y` (compiled field set verified via
   `opg.policy_spec._compile_rule_table`); its car-state rule (step off
   when `car.x >= -8` and `car.speed <= 0.1`) is reachable while
   `walker.y < -4`, before the unconditional crossing rule applies, so
   its action depends on current car position/speed in that region. The
   held-out Python car (`opg/policy.py::act`) recomputes its danger test
   on every call from ego pose, road geometry, and nearby walker x/y,
   with logic and constants distinct from `_car` "yield" (e.g. throttle
   0.45 vs 0.85, different danger window). Freshness per arm follows from
   the evaluator contract: factories are invoked per run and each action
   is computed from that arm's current pre-step observation.
3. *Candidate and held-out JSON tables share a rule compiler* —
   substantiated. All three JSON tables are `opg.rules.v1` specs compiled
   by `opg/policy_spec.py::compile_spec` / `_compile_rule_table`
   (compiler digest in A.2). Shared compilation is a shared mechanism,
   not shared decision logic: the tables' rules and read fields differ
   (A.2, sentence 2).
4. *Held-out policies/outcomes not used to develop, tune, screen, or
   select either candidate for this protocol* — attested by the research
   lead. Builder verification is limited to: candidate identities trace
   to the pinned familiar comparisons (sentence 1), and no screening or
   outcome run was performed in preparing this freeze (A.7). **Upstream
   development history is UNRESOLVED:** the pin is a single source commit
   (`729c8493`, one recorded author) containing all candidate and
   held-out files with no per-file authorship or development history, so
   independence of upstream development (whether the held-out policies
   were developed independently of the candidates before the pin) cannot
   be substantiated from the pin and is not claimed. T03 must return to
   the research lead (Codex) for a ruling on this item before any
   rollout.
5. *No study rollout preceded the freeze* — substantiated within the
   repository record: the protocol at `5f11c43` records no outcome run,
   and freeze preparation ran only controller-free materialization and
   static checks (A.7); no `evaluate.run`, `compare`, or
   `compare_walkers` call was made. Activity outside the repository
   record cannot be audited by the builder and is covered by the research
   lead's attestation.

### A.6 Gates (summary of §5.4, frozen)

Attempt all 12 pairs per stage and stratum, A then B with fresh reset.
Require ≥10 evaluable pairs in each stage AND ≥10 common starts; report
both stage denominators, the common-start denominator, and all exclusions
with reasons; the gated decision uses common starts. Familiar gate:
abs(mean(B−A)) < 0.20 joint success on common starts. Held-out
responsiveness gate: ≥1 qualifying witness on common starts (counterpart's
first different action strictly after the changed role's first different
action, with different observed changed-role pose/speed at that response;
record both divergence ticks, observed states, and both actions). Failed
gate ⇒ inconclusive with descriptive results. Both gates met: Stratum 1
separates at abs(mean(B−A)) ≥ 0.20; below ⇒ "no separation detected under
this protocol." Stratum 2 is descriptive and unpooled. The 0.20 threshold,
raw-pair/denominator reporting, and the no-power/no-equivalence-claims
rules stand. The §12 handwritten outcome checks were repeated at freeze
time and still pass (§12).

### A.7 Materialization audit (controller-free)

Reproducible materialization used for A.1 (run from the source root at the
pin; imports only scenario/digest/clearance code, runs no controller):

```python
import json
from opg.scenario import Scenario
from opg.encounter import _digest
from opg.evaluate import _signed_clearance

for seed in range(12):
    s = Scenario.seeded(seed, horizon_ticks=400)
    m = s.manifest()
    assert Scenario.from_manifest(json.loads(json.dumps(m))).manifest() == m
    assert s.car.x < s.car_goal_x and s.walker.y < s.walker_goal_y
    clearance = _signed_clearance(s.car, s.walker)
    assert clearance > 0
    print(seed, _digest(m), clearance)
```

Result: 12/12 round-trip pass, 12/12 both-poses-before-goals pass, 12/12
clearance > 0 (values in A.1, range 13.348–14.962 m),
matching the research lead's controller-free materialization. File and
spec digests in A.2 were recomputed from the pinned files at freeze time.
The §12 recheck (§12) and the static attestation checks (A.5) were also
run controller-free. No outcome rollout, controller execution, or
`evaluate.compare`/`compare_walkers` call preceded this freeze.

Known gaps at freeze: (1) upstream independent authorship UNRESOLVED
(A.5, sentence 4) — blocks rollout pending research-lead ruling;
(2) held-out walker responsiveness is structurally limited to the
pre-crossing region (`walker.y < -4`) where its car-state rule is
reachable — the §5.4 witness gate, not this appendix, decides whether
responsiveness is demonstrated; (3) this freeze has not yet been accepted
by the research lead.
