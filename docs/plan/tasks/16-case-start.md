# T16 · Define exactly what a captured start reconstructs

**Accountable:** Experiment engineer · **Wave:** 4 · **Requires:** T13  
**Workstation:** Linux offline, synthetic trusted recordings  
**Exclusive write scope** (repository-relative; proposed if absent): docs/research/case-invariants.md; tests/test_capture_start_contract.py  
**Read first:** CAPTURE_SCENARIO.md; CAPTURE_TICKET.md; opg/captured_policy_case.py; opg/live_start.py

## Implementation decision and sequence

Verify eligible frame and clean source chain before extracting allowed car/walker states. Specify coordinate system, units, initial speeds/headings, role labels and immutable offline horizon; retain source tick, hash and schema. Show which attributes are NOT captured: human intent, perception history, controller hidden state, 3-D pose, tire dynamics. Do not interpolate starts when frames are missing. Verify derived start numerically with existing scenario normalizer and verify exact-byte source binding separately.

## Verification

Run `python3 -m unittest discover -s tests -p test_captured_policy_case.py` and test_capture_scenario.py. New tests include permitted extreme geometry, outside-model input and wrong frame digest.

**Merge evidence:** Both arms start from one consistent derived scenario and no input can silently swap frame or role. Plain-language note distinguishes fresh initialization from human replay.

**Do not proceed / out of scope:** Do not translate arbitrary live capture into CARLA coordinates or physics state.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
