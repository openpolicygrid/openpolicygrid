# T17 · Make fair responsive comparisons the default claim

**Accountable:** Research lead · **Wave:** 5 · **Requires:** T03, T12, T16  
**Workstation:** Offline kinematic Linux; caller-owned trusted controllers  
**Exclusive write scope** (repository-relative; proposed if absent): research/crosswalk/matching-matrix.md; tests/test_matched_responsive_comparison.py  
**Read first:** CAPTURED_POLICY.md; CROSSING_POLICY.md; EXTERNAL_CROSSING.md; opg/captured_policy_compare.py

## Implementation decision and sequence

Construct a pair key from backend/build, scenario/start digest, compared role, counterpart implementation+configuration, seed, horizon, observation capabilities, latency mode and full run settings. Baseline/candidate have distinct declared identities; labels alone are not executable identity. Reset both controllers for each arm; specify warm-up and seed behavior, disclose external stochasticity. Replay actions only for a negative control; primary test reruns a fixed responsive counterpart afresh so it may react differently. The external-crossing fixed-action arm is not a responsive counterpart. Reject inconsistent denominators; keep paired arms complete or record missing pair.

## Verification

Run `python3 -m unittest discover -s tests -p test_captured_policy_compare.py` and test_external_crossing_compare.py. New fixture: perturb car action, show counterpart can react in a later tick under same code; choose deterministic fixture where reaction is expected.

**Merge evidence:** Valid planned pair produces fresh responsive trajectories; changed counterpart version or timing class refuses a contrast. Explicit reset/reseed receipt for externally stateful models.

**Do not proceed / out of scope:** No comparison between a fixed recording and a responding policy labeled as the same experiment.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
