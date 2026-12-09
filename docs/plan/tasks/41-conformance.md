# T41 · Make a release-specific verification matrix

**Accountable:** QA integrator · **Wave:** 7 · **Requires:** T05, T06, T09, T10, T12, T13, T18, T20  
**Workstation:** Fresh POSIX CPU; capability jobs separately opted in  
**Exclusive write scope** (repository-relative; proposed if absent): docs/release/test-matrix.md; tools/qa/plan_checks.py; tests/test_plan_checks.py  
**Read first:** RELEASE_GATES.md; BROWSER_VALIDATION.md; CARLA_VALIDATION.md; PORTABLE.md

## Implementation decision and sequence

Split CI by claim and dependency: stdlib contracts + fake native; clean zipapp subprocess; real browser script; actual two-person trial; authorized native batch; native live; isolated hosted staging. Link each to its own fixture/version/results, skips counted and labeled. One suite cannot replace another. Execute ordinary public fork tests only on disposable hosted CI without private worker/production credentials. Pixel-perfect snapshots are not input synchronization tests: inspect applied timeline. Record baseline known failures separately from changed behavior. Use stdlib discover -s tests; arena tests have their own discovery directory, not implicitly discovered by every runner.

## Verification

Existing `python3 -m unittest discover -s tests -v` (possibly substantial) plus selected CI jobs by capability; mark browser skip rather than 'pass in Chromium'. New test_plan_checks.py covers missing receipts and native mock mislabeled native-live.

**Merge evidence:** Published or local RC table has pass/fail/skipped/not-run by capability and environment; gate fails any advertised feature missing matching evidence.

**Do not proceed / out of scope:** No compulsory native install for public contributors, split CPU and native release claims.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
