# Cohort analysis: uncertainty across encounters, not frames (T19)

Frozen-manifest analysis machinery for multi-recording paired contrasts.
The freeze procedure is designed to run before results are viewed, but
this code cannot establish that timing: pre-results timing is established
by the operator's independent recording of the manifest digest, not by
anything the code emits. The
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

## Frozen manifest: declared design, operator-established timing

By operator procedure, before any outcome is viewed, two things are frozen
and hashed (`freeze_manifest`, schema `opg.crosswalk_cohort_manifest.v1`).
Here "frozen" means digest-bound: the manifest contents are fixed once
hashed. The code itself cannot establish the ordering relative to
results — calling `freeze_manifest` after outcomes exist, or after an
initial report was viewed, still succeeds — so the manifest claims only
`frozen_manifest_declared: true` with `timing_verified_by_tool: false`
and a `freeze_timing` note stating that declaration timing is
operator-asserted only: pre-results timing is established, if at all, by
the operator's independent digest recording, not by this code, and the
tool does not verify when the freeze occurred:

- **Recording-level partitions.** Each independent recording is assigned to
  exactly one of `train`, `tune`, or `held_out` in the declared frozen
  design (the operator procedure makes that assignment before outcomes are
  viewed; the code cannot establish that ordering). A
  recording is identified by `recording_id` and its `trace_sha256`; a
  duplicate id, or the same trace digest under a new id, is rejected —
  re-sampling or copying a recording creates no new independent unit
  (protocol §7.3). Held-out recordings are never tuning-eligible:
  `check_tuning_allowed` refuses any tuning/selection use of a `held_out`
  recording, so the held-out cases cannot be tuned on.
- **Pairing manifest.** One pair per recording × changed role × counterpart,
  binding `baseline_id`, `candidate_id` (distinct identities), and
  `backend_class` (`kinematic` or `native`). Encounter rows that do not match
  a frozen pair are refused, and a present arm outcome must carry its frozen
  arm identity (`baseline_id` / `candidate_id`); a declared identity that
  disagrees with the pairing is refused even when the arm itself is missing.
- **Analysis settings.** The bootstrap seed and resample count and the
  declared subgroup list are frozen in the manifest alongside the
  partitions and pairing, so analysis derives all three from the manifest
  and offers no analysis-time override. Whether the freeze preceded
  results is established by the operator's independent digest recording,
  not by the code.

Freeze inputs are **allowlisted**: any unrecognized field — including a
nested outcome payload under an innocent key — refuses the freeze, so no
outcome payload can ride inside the freeze inputs themselves. (That is a
statement about the inputs' contents, not about timing: when the freeze
ran relative to results is established only by the operator's independent
digest recording.) The allowlist
recurses into nested structures on both sides of the freeze: declared
controls and subgroups must be lists of allowlisted names (a mapping such
as `{"stopped": {"joint_completion": true}}` is refused, never silently
reduced to its keys), and each T18 outcome's role fields, `action_counts`
keys, and contact fields must match the T18 schema exactly with typed
values. The manifest carries `manifest_sha256` over its canonical form,
and that digest should be **recorded independently before results exist**
(outside the manifest itself). Analysis requires the operator to supply an
expected digest (`expected_manifest_sha256`; CLI `--manifest-sha256`) and
refuses unless it matches the manifest, then recomputes the hash and
rebuilds the manifest from its frozen inputs. A partition, pairing, seed,
or subgroup list changed after the freeze and re-hashed therefore still
fails against the originally recorded digest. What the code establishes is
digest equality only: independent pre-results recording of the supplied
digest is an operator obligation the code cannot establish, and reports
state exactly that rather than claiming the provenance.

Every API entry (`freeze_manifest`, `analyze_cohort`, `verify_report`,
`check_tuning_allowed`) first **snapshots its inputs through a canonical
plain-JSON round-trip** — serialize, then parse into plain
dicts/lists/scalars — and hashes and analyzes only that snapshot.
Structural validation runs on the snapshot, never on the raw input, so
freeze cannot emit a manifest its own analysis would reject (a list
subclass whose iteration yields nothing snapshots to an empty list and
is refused as empty). Non-JSON types and non-finite numbers are
rejected. A mapping subclass
whose indexed reads diverge from its JSON serialization (for example
returning a known contact class while serializing as `unknown`) therefore
cannot smuggle a different analyzed value under the same digest: the
snapshot is exactly what the digest binds, and a subclass input produces
the identical report and hash as its plain JSON decoding. JSON text is
parsed just as strictly: **duplicate object keys are refused at parse
time** — in the CLI loader used by every CLI entry point and in the
snapshot round-trip — because default JSON decoding would silently keep
one of the duplicated values (for example a candidate `evidence_class`
given as both `unknown` and a known class, or an outcome payload hidden
in a duplicated `frame_count`), letting the same file analyze two ways
under one digest. A file with a duplicate key is refused and emits no
report or digest.

## One row per recording × changed role × counterpart

Each stratum is one full frozen pairing shape — **partition × changed role ×
counterpart × baseline × candidate × backend class** — so train, tune, and
held-out recordings never jointly produce an estimate or an interval.
Within a stratum:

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
never scored as zero, and are never replaced. Every rate-bearing summary —
primary strata, subgroup groups, control strata, and each per-recording
rate — carries the denominator block for its own frozen population: pairs
attempted/evaluable/missing including `pairs_no_encounters` (a frozen pair
with no encounter rows stays visible instead of vanishing from subgroup and
control summaries), encounters attempted/evaluable/missing, missing-arm
counts per arm, and **abstained, interrupted, and unknown-contact trial
counts**. Per-recording rows — paired and control alike — each carry that
full pair-aware block for the recording's own frozen pairs, so a recording
whose pair has no encounters reports `pairs_attempted: 1`,
`pairs_missing: 1`, `pairs_no_encounters: 1` on its own row, with null
rates. All rates, descriptive control rates included, use
**paired-evaluable encounters** (both arms present and measurable) and are
null when their population has zero evaluable encounters: a measurable
baseline beside a missing candidate yields no control rate, and
baseline-measurable counts are diagnostics, never a rate denominator.
Losses and unknown contact stay visible next to every rate (T18 rule), and
a missing pair never drags an estimate toward zero because it contributes
no difference at all. Loss-count naming makes scope unambiguous everywhere:
the denominator block's `abstained_trials` / `interrupted_trials` /
`unknown_contact_trials` are paired counts over both arms, and paired
per-recording rows mirror those paired counts; control rows and control
strata expose their baseline-arm-only loss counts under
`baseline_abstained_trials` / `baseline_interrupted_trials` /
`baseline_unknown_contact_trials` (with a `loss_count_scope` note), never
under the unprefixed paired names — a measurable baseline beside an
interrupted unknown-contact candidate shows baseline counts of 0 beside
paired denominator counts of 1, with no field that can be misread. Contact evidence follows T18 semantics: an
`unknown` evidence class forces unavailable with null episodes even if the
input claims `available: true` with an episode count, counts as an
unknown-contact trial, and yields a null contact-episode difference; a
numeric contact difference requires available evidence of the same known
class in both arms.

## Intervals: resample clusters, or stay descriptive

If an interval is estimated, it is a percentile cluster bootstrap that
resamples whole independent recording/participant clusters with replacement —
never individual ticks — under the seed and resample count frozen in the
manifest (`bootstrap_seed`, default 20261208; `bootstrap_resamples`,
default 2000). Each draw divides the sum of its sampled recording means by
its sampled recording count (repeats included), so the bootstrap targets
the same recording-weighted mean the report displays even when participant
clusters differ in size: with nine `+1` recordings from one participant and
one `0` from another, a draw containing both participants computes 0.9, not
the 0.5 an unweighted mean of cluster means would give. Clusters are
participants when `participant_id` is declared, otherwise recordings, under
distinct namespaces (`participant:<id>` vs `recording:<id>`) so a
participant named like a recording can never merge with its fallback
cluster. A small pilot yields descriptive values instead of confident
intervals: below 10 evaluable recordings in the stratum (the protocol's
≥10 gate; exactly 10 enters the bootstrap when at least two clusters
exist), the interval is `null` with status
`descriptive_only_small_pilot`, and only raw pairs and recording means are
reported. No power, significance, or equivalence claim is made in either
regime.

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
  descriptively, in manifest-declared order, **per full frozen stratum** —
  controls never combine roles, backends, or partitions into one rate — and
  averaged within each recording first, then across recordings, so
  encounters never weight a control rate directly. Control rates use the
  same paired-evaluable denominator contract as every other rate: computed
  over paired-evaluable encounters only, and null when the control
  population has zero evaluable encounters (a measurable baseline with a
  missing candidate contributes diagnostics, not a rate). Each control
  stratum and each control per-recording row carries its own pair-aware
  denominators, built from frozen pairs so a control pair with no
  encounters stays counted. Controls are context, not a ranking.
- **No unpaired leaderboard.** No ranking across controllers, counterparts,
  or studies is computed; the report states this explicitly.
- **Subgroups are labelled by declaration, not by timing.** Subgroup
  summaries are derived from the fields declared in the manifest
  (`changed_role`, `counterpart_id`, `backend_class`, `partition`) and
  are labelled with the timing-neutral `declared_in_manifest`, with
  `timing_verified_by_tool: false` and a `declaration_timing` note
  stating that whether the declaration preceded viewing results is an
  operator obligation the tool does not verify — declaration timing is
  operator-asserted only. The label asserts only that the field is
  declared in the manifest; it asserts nothing about when. A subgroup
  declared in a manifest frozen after an initial report was viewed
  therefore carries the same label, and nothing here claims post-hoc
  subgroups are excluded by construction: the tool cannot establish
  declaration timing, so whether a subgroup was genuinely declared
  before results rests on the operator's independent digest recording,
  not on the label. Analysis offers no subgroup selection of its own
  (it derives subgroups only from the manifest's declared list), but
  that constrains analysis-time choice, not freeze-time timing. Each
  subgroup group is confined to one full manifest stratum (partition
  included), so the same field value in two strata yields two groups
  and a `partition` subgroup can never average a car/kinematic contrast
  with a walker/native one into a pooled number while
  `pooled_estimate` stays `null`. A pattern noticed outside the
  manifest design is exploratory and needs a newly frozen manifest
  whose digest the operator records independently before viewing its
  results (an operator obligation the code does not verify).

## Second-operator recomputation

Every report embeds `manifest_sha256`, `encounters_sha256`, and
per-encounter `encounter_digests` over the canonical plain-JSON snapshot
of its inputs (the same snapshot that was analyzed), plus
`report_sha256`, a digest over the report body itself.
`verify_report(manifest, encounters, report,
expected_manifest_sha256=..., expected_report_sha256=...)` verifies
against the **original report**: `expected_report_sha256` is the
original report's `report_sha256` as recorded when that report was
issued, and it is required. The verifier re-derives every denominator
and contrast from those hashed inputs under the supplied expected
manifest digest — bootstrap settings and subgroups come from the
manifest, never from the report under check — and requires the
recomputation to reproduce the original report's bound digests
(`encounters_sha256`, `encounter_digests`, `report_sha256`) and a
canonical-JSON, type-sensitive match with the displayed report (a
report `true` replaced by `1` fails), so a second operator can
recompute every number from the hashed inputs and the supplied
expected digests alone.

Encounter-change detection is tied to the original report, not to the
manifest digest: the manifest digest binds the design only, and the
manifest digest alone does not bind encounters. A report recomputed
over changed encounters is a different report — different
`encounters_sha256`, different `encounter_digests`, different
`report_sha256` — and fails verification against the original report
or its recorded `report_sha256`, even though it is internally
consistent under the original manifest digest. Likewise, verifying
the original report against changed encounter rows refuses at the
bound-digest checks, while unchanged encounters reproduce the original
report exactly. A tampered report body (including one whose
`report_sha256` was recomputed over the tampered body), a changed or
re-hashed partition or pairing, altered encounter rows, or a
substituted seed all fail verification against the original report's
bound digests and the originally recorded manifest digest.

Verification depends on **independently retained digests**, recorded
at different times: the `expected_manifest_sha256` supplied to
`verify_report` must be the manifest digest recorded independently
before results (at freeze, under the operator's pre-results recording
obligation), and the `expected_report_sha256` must be the report
digest recorded independently at the original report's issuance. Both
digests must be retained outside the artifact under review. The
analysis output attests only consistency with the anchors
supplied at analysis time — `manifest_digest_anchor` states that the
supplied expected manifest digest matched, and `encounter_binding`
states which encounter snapshot was bound — it does not attest the
provenance of either anchor, and it cannot attest an expected report
digest at all, since `report_sha256` is an output of the analysis,
not an input checked by it. If the expected digest is instead copied
from the report under review, a consistently recomputed replacement —
changed encounters re-analyzed under the same manifest — passes
verification, because the verifier can only check consistency with
the anchor it is supplied. That anchor substitution is an
operator-procedure failure, not something the tool can detect:
digest equality is checked, recording provenance is procedural, and
independent retention of both digests — the manifest digest from
before results and the report digest from the original report's
issuance — is an operator obligation the code cannot establish.

## Verification

`python3 -m unittest discover -s tests -p test_crosswalk_cohort.py` covers:
duplicate recording rejection (same id; same trace digest under a new id);
freeze allowlist refusal (outcome fields and nested outcome payloads under
unrecognized keys, undeclared fields inside role/action-count/contact
structures, and mapping-shaped controls/subgroups whose nested values
would otherwise be silently discarded); tampered and re-hashed manifest
refusal against the originally recorded digest; analysis refusing to run
without a supplied expected digest, with the report stating that digest
equality is checked while independent pre-results recording remains an
operator obligation; held-out tuning refusal; frozen bootstrap
seed/resamples and
subgroup list (no analysis-time override); present outcomes requiring their
frozen arm identities; within-recording averaging preventing domination by
a many-encounter recording; frame-count variation leaving estimates
unchanged; removed arm marked missing (never zero, estimate unaffected);
pair with no encounters marked missing and still counted in subgroup and
control denominators; per-recording paired and control rows each carrying
their own pair-aware denominator block (pairs attempted/evaluable/missing
and `pairs_no_encounters` on the row itself) plus missing-arm, abstention,
interruption, and unknown-contact counts; control rates null when their
population has zero paired-evaluable encounters (measurable baseline,
missing candidate) and computed only from evaluable recordings otherwise;
`unknown` contact class claiming availability forced to unavailable with a
null contact difference and two unknown-contact trials, while same-known-
class contact differences stay numeric; a dict subclass whose indexed
reads diverge from its JSON serialization producing the identical report
and hash as its plain decoding (cross-verification agreeing both ways),
with non-JSON and non-finite inputs rejected at entry; provenance fields
claiming only `frozen_manifest_declared` (digest-bound contents) /
timing-neutral `declared_in_manifest` with
`timing_verified_by_tool: false` and operator-asserted timing language,
even when freeze runs after outcomes exist or after an initial report
was viewed (the post-hoc freeze carries the same timing-neutral label,
and no emitted field or document text presents declaration timing as
tool-verified); encounter-change detection tied to the original report
(changing one encounter and recomputing refuses verification against
the original report and against its independently retained
`report_sha256`, while unchanged encounters verify, verification
without the original report anchor is refused, and the
anchor-substitution boundary is pinned: the same recomputed
replacement passes when anchored to a digest copied from the report
under review, documenting that independent anchor retention is an
operator-procedure obligation the tool cannot enforce); control loss counts scoped as `baseline_*` beside paired
denominator counts (measurable baseline, interrupted unknown-contact
candidate: baseline 0, paired 1); unfrozen pairing and
duplicate encounter refusal; reversed changed role and mixed partitions
producing separate unpooled strata (five train plus five held-out
recordings never jointly produce an interval); native/kinematic separation
and same-class contact differences; descriptive controls in declared order,
per stratum and recording-weighted, with no ranking; partition subgroups
never pooling across strata; small-pilot descriptive-only intervals at 9
recordings vs a bootstrap interval at exactly 10; deterministic
cluster-bootstrap intervals under the frozen seed targeting the
recording-weighted mean under unequal participant clusters, with
namespaced cluster ids preventing accidental merges; type-sensitive
second-operator recomputation including `true`→`1` tamper detection; and
the freeze/analyze CLI round-trip with `--manifest-sha256`.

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
