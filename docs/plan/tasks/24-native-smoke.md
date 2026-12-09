# T24 · Qualify the existing bounded CARLA runner

**Accountable:** Native runtime lead · **Wave:** 4 · **Requires:** T21, T22, T23  
**Workstation:** Authorized pinned native host; mock verification separately  
**Exclusive write scope** (repository-relative; proposed if absent): docs/native/qualification-receipt.md; tools/native/receipt_check.py; tests/test_native_receipt_check.py  
**Read first:** CARLA_ACCEPTANCE.md; CARLA_RUN.md; opg/carla_episode_check.py; CARLA_SESSION.md

## Implementation decision and sequence

Run existing offline prepare+policy validation first. On the pinned host record initial settings, successful read-only metadata and reviewed placement before enabling execution with documented flags. Prime one neutral native frame separately, apply both role actions for each scored tick; persist contiguous frame/snapshot evidence, actor presence, bounded horizon, callback evidence class and settings restoration. Perform fresh repeat plus deliberate interrupted run; quarantined failures do not pass. Record observed real-time factor and p95 step time; local preview at 20 Hz is not evidence native host meets real-time pacing. Save private raw evidence and a redacted public-ready checklist only if approved.

## Verification

Local `python3 -m unittest discover -s tests -p 'test_carla*.py'` remains a fake/structural tier. Host: follow CARLA_RUN.md documented guarded invocation with actual plan/spec files, then offline episode checker and contact sidecar verifier.

**Merge evidence:** All clean scored frames contiguous, both actors controlled and sample sensor positive visible, teardown verified twice; interrupted run cannot silently reuse host. Publish counts with host/version, not just 'pass'.

**Do not proceed / out of scope:** Without host evidence mark native unavailable. Never infer physics or road safety from tests/mocks, or run on a shared world.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
