# T19 · Quantify uncertainty across encounters, not frames

**Accountable:** Statistician · **Wave:** 7 · **Requires:** T17, T18  
**Workstation:** Local offline pre-registered pilot  
**Exclusive write scope** (repository-relative; proposed if absent): research/crosswalk/cohort-analysis.md; tools/study/crosswalk_cohort.py; tests/test_crosswalk_cohort.py  
**Read first:** ENCOUNTER_COHORT_PLAN.md; ENCOUNTER_COHORT_RUN.md; TIMING_STUDY.md

## Implementation decision and sequence

Freeze recording-level train/tune/held-out partitions and a pairing manifest before viewing results. Use one row per independent recording×changed role×counterpart for paired contrasts; average within recording first so long traces do not dominate. Report N recordings, pairs attempted/evaluable/missing, both raw outcomes and within-pair differences. If estimating intervals, resample independent recording/participant clusters with a disclosed fixed seed, not individual ticks; small pilot yields descriptive values and raw pairs instead of confident intervals. Do not tune on held-out cases. Baselines: stopped, simple yielding and scripted non-yield as descriptive controls.

## Verification

New: `python3 -m unittest discover -s tests -p test_crosswalk_cohort.py`. Duplicate a recording, vary number of frames, remove an arm, reverse changed role; verify rejection, unchanged recording weighting, marked missing and separate strata.

**Merge evidence:** A second operator recomputes every displayed denominator and contrast from hashed inputs; losses and unknown contact counts stay visible.

**Do not proceed / out of scope:** No unpaired leaderboard, post-hoc subgroup discovery presented as pre-registered, or combining native and kinematic effects.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
