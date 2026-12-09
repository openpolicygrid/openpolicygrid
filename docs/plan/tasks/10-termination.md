# T10 · Separate normal endings from broken trials

**Accountable:** Evidence engineer · **Wave:** 2 · **Requires:** T05  
**Workstation:** Local Linux strict two-seat room  
**Exclusive write scope** (repository-relative; proposed if absent): tests/test_strict_exit_matrix.py; docs/contracts/exit-matrix.md  
**Read first:** STRICT_TRIAL.md; opg/trial_end.py; opg/termination_verify.py; opg/capture_policy_room.py

## Implementation decision and sequence

Model waiting→armed→running→clean-ended or interrupted, with no transition from interrupted to publishable. Build a decision table for missing ready, seat change, both active and deadline, operator stop, process death, lease expiry, missing/mismatched receipt and output already existing. Eligibility requires verified trace binding plus clean strict end plus qualifying capture, not a successful launcher exit alone. Scrub lease tokens from any failure shell.

## Verification

Run `python3 -m unittest discover -s tests -p test_trial_continuity.py` and test_termination_verify.py; new matrix tests must verify actual case-directory absence on interruption.

**Merge evidence:** Each terminal state has an explicit machine reason and one next operator action; interrupted runs never become comparison inputs.

**Do not proceed / out of scope:** Never fill a missing participant with a silent scripted replacement or relabel a truncated trace as complete.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
