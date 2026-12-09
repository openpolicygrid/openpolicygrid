# T18 · Score progress and conflict without rewarding stalling

**Accountable:** Measurement engineer · **Wave:** 6 · **Requires:** T03, T17  
**Workstation:** Offline, synthetic golden trials only  
**Exclusive write scope** (repository-relative; proposed if absent): opg/encounter_outcomes.py; tests/test_encounter_outcomes.py; docs/research/outcomes-v1.md  
**Read first:** CARLA_COMPARE.md; opg/crossing_policy_run.py; opg/encounter_report.py

## Implementation decision and sequence

Add pure report functions only where existing metrics lack a joint result. Emit horizon, per-role progress toward defined geometric target, first reach tick or null, joint completion, timeout, off-corridor flags, contact evidence class and availability, command/hold/fallback counts. Projected motion is not automatically success. Kinematic approximate overlap is distinct from native contact; if native sensor evidence unknown, report unknown. No composite safety number. Candidate minus baseline only for measurable, matching values; null-minus-null stays null. Preserve denominators for abstention and interruption.

## Verification

New: `python3 -m unittest discover -s tests -p test_encounter_outcomes.py`. Goldens: both wait; one finishes; both complete after reported contact; unknown sensor; opposite-direction drift; truncated run. Existing test_carla_compare.py.

**Merge evidence:** A stationary policy cannot receive joint success by avoiding overlap; conditional reductions cannot silently drop unknown/interrupted cases.

**Do not proceed / out of scope:** Descriptive research signals, not probabilistic collision risk, legal fault, safety certification, or real-road performance.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
