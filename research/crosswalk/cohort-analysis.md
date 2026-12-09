# Cohort analysis: uncertainty across encounters, not frames (T19)

Pre-registered analysis machinery for multi-recording paired contrasts. The
independent unit is the **recording** (clustered by participant when a
participant is declared), never the tick or frame. This document and
`tools/study/crosswalk_cohort.py` implement the analysis layer that consumes
T17 matched comparisons ([matching-matrix.md](matching-matrix.md)) and T18
encounter outcomes (`opg/encounter_outcomes.py`, schema
`opg.encounter_outcomes.v1`), under the frozen design of
[protocol.md](protocol.md) §5.4/§7.3/§10.

## T03 rollout gate: what this document does not do

T19 respects the T03 rollout gate in full. **No outcome, screening, or stage
run on the frozen cohort is performed or licensed by this task.** Upstream
independent authorship of the held-out counterparts remains unresolved
(protocol Appendix A.5); both strata and both stages stay blocked until the
principal accepts attributable independent-authorship evidence or accepts
independently authored replacements and re-freezes. Everything exercised by
the T19 tests is synthetic/offline fixture data (hand-written position series
on invented recordings); no cohort manifest is scored and no separation claim
is made. No human sessions and no CARLA execution are involved.

## Freeze before results

Before any outcome is viewed, two things are frozen and hashed
(`freeze_manifest`, schema `opg.crosswalk_cohort_manifest.v1`):

- **Recording-level partitions.** Each independent recording is assigned to
  exactly one of `train`, `tune`, or `held_out` before results exist. A
  recording is identified by `recording_id` and its `trace_sha256`; a
  duplicate id, or the same trace digest under a new id, is rejected —
  re-sampling or copying a recording creates no new independent unit
  (protocol §7.3). Held-out recordings are never tuning-eligible:
  `check_tuning_allowed` refuses any tuning/selection use of a `held_out`
  recording, so the held-out cases cannot be tuned on.
- **Pairing manifest.** One pair per recording × changed role × counterpart,
  binding `baseline_id`, `candidate_id` (distinct identities), and
  `backend_class` (`kinematic` or `native`). Encounter rows that do not match
  a frozen pair, or whose declared baseline/candidate identities differ from
  the frozen pairing, are refused.

Any outcome-shaped field (`outcome`, `joint_completion`, `result`, `metrics`,
`difference`, …) in a freeze input is refused: the freeze precedes results by
construction, not by promise. The manifest carries `manifest_sha256` over its
canonical form; analysis recomputes the hash and rebuilds the manifest from
its frozen inputs, so a partition or pairing changed after the freeze is
detected and refused.

## One row per recording × changed role × counterpart

Each stratum is one frozen pairing shape (changed role, counterpart,
baseline, candidate, backend class). Within a stratum:

- Encounters are the observations; frames are not. An encounter row carries
  a `frame_count` for provenance, and frame counts never enter any weight.
  Varying a recording's frame count leaves every estimate unchanged (tested).
- **Average within recording first.** Each recording's evaluable encounter
  differences are averaged into one recording mean; the stratum estimate is
  the mean of recording means, so a recording with ten encounters counts the
  same as a recording with one, and long traces do not dominate.
- The primary per-encounter contrast is
  `d = candidate joint_completion − baseline joint_completion ∈ {−1, 0, +1}`
  from the T18 outcome reports, with T18 candidate-minus-baseline progress
  differences and contact-episode differences (same evidence class only)
  reported alongside. Raw per-encounter outcomes and within-pair differences
  are always displayed next to any mean (`raw_pairs`, `recording_means`).
- Reported counts: N recordings (overall and by partition), pairs
  attempted / evaluable / missing, encounters attempted / evaluable /
  missing, and every missing pair with its reason.

## Denominators travel with every rate

A pair is evaluable only when both arms are present and measurable in the T18
sense (status `completed` or `timeout`). A removed arm is marked missing
(`arm_missing:<arm>`), an abstained or interrupted arm is marked
`arm_not_measurable:<arm>:<status>`, and a frozen pair with no encounter rows
is missing with reason `no_encounters`. Missing pairs emit no contrast, are
never scored as zero, and are never replaced. Every report carries the
denominator block: encounters attempted/evaluable/missing, missing-arm counts
per arm, and **abstained, interrupted, and unknown-contact trial counts** —
losses and unknown contact stay visible next to every rate (T18 rule), and a
missing pair never drags an estimate toward zero because it contributes no
difference at all.

## Intervals: resample clusters, or stay descriptive

If an interval is estimated, it is a percentile cluster bootstrap that
resamples independent recording/participant clusters with replacement —
never individual ticks — under a disclosed fixed seed recorded in the report
(`bootstrap_seed`, default 20261208; `bootstrap_resamples`, default 2000).
Clusters are participants when `participant_id` is declared (recordings of
one participant are averaged within the cluster first), otherwise recordings.
A small pilot yields descriptive values instead of confident intervals:
below 10 evaluable recordings (the protocol's ≥10 gate), the interval is
`null` with status `descriptive_only_small_pilot`, and only raw pairs and
recording means are reported. No power, significance, or equivalence claim
is made in either regime.

## Strata, controls, and what is never computed

- **Changed-role strata are separate.** Reversing the changed role
  (`car` ↔ `walker`) creates a separate stratum, reported with the same
  prominence and never pooled (protocol §5.3). The pooled estimate is
  `null` by design, with the reason recorded.
- **Native and kinematic effects are never combined.** Backend classes form
  separate strata; contact-episode differences require the same T18 evidence
  class in both arms, and unknown contact stays unknown.
- **Descriptive control baselines.** `stopped`, `simple_yielding`, and
  `scripted_non_yield` may be declared as control baselines in the frozen
  manifest. Their baseline-arm joint-completion rates are reported
  descriptively, in manifest-declared order, with their own denominators.
  Controls are context, not a ranking.
- **No unpaired leaderboard.** No ranking across controllers, counterparts,
  or studies is computed; the report states this explicitly.
- **No post-hoc subgroups as pre-registered.** Subgroup summaries are
  produced only for fields predeclared in the frozen manifest
  (`changed_role`, `counterpart_id`, `backend_class`, `partition`) and are
  labelled `pre_registered_in_frozen_manifest`. Requesting any other
  subgroup is refused; a pattern noticed outside the frozen design is
  exploratory and needs a new pre-registration.

## Second-operator recomputation

Every report embeds `manifest_sha256` and `encounters_sha256` over its exact
inputs. `verify_report(manifest, encounters, report)` re-derives every
denominator and contrast from those hashed inputs and requires an exact
match with the displayed report, so a second operator can recompute every
number from the hashed inputs alone. A tampered report, a changed partition,
or altered encounter rows all fail verification.

## Verification

`python3 -m unittest discover -s tests -p test_crosswalk_cohort.py` covers:
duplicate recording rejection (same id; same trace digest under a new id);
outcome fields refused at freeze; tampered manifest refusal; held-out tuning
refusal; within-recording averaging preventing domination by a
many-encounter recording; frame-count variation leaving estimates unchanged;
removed arm marked missing (never zero, estimate unaffected); pair with no
encounters marked missing; abstained/interrupted/unknown-contact denominators
preserved; unfrozen pairing and duplicate encounter refusal; reversed changed
role producing separate unpooled strata; native/kinematic separation and
same-class contact differences; descriptive controls in declared order with
no ranking; post-hoc subgroup refusal vs predeclared subgroup reporting;
small-pilot descriptive-only intervals; deterministic cluster-bootstrap
intervals under a fixed seed, resampling participant clusters rather than
recordings when participants are declared; second-operator recomputation
including tamper detection; and the freeze/analyze CLI round-trip.

## Known gaps and out of scope

- This layer analyzes encounter outcomes it is given; it does not run
  policies, verify trace bytes, or check T17 pair-key bindings (counterpart
  digests, reset receipts, latency classes). Those remain upstream
  obligations; the frozen pairing records identities as declared.
- Recording independence is asserted by distinct trace digests and declared
  participants; different hashes do not prove genuinely separate encounters
  (ENCOUNTER_COHORT_PLAN.md), and no representativeness claim is made.
- The bootstrap interval is a descriptive pilot interval over the observed
  clusters; with few clusters it is wide or degenerate and must be read with
  the raw pairs, never as a significance test.
- No T03 stage execution, no human-session pooling, no delayed-timing
  pooling, no CARLA/native run: native strata here only keep native-labelled
  inputs from being combined with kinematic ones.
