# T40 · Operate failures, upgrades and deletion

**Accountable:** Operations lead · **Wave:** 14 · **Requires:** T36, T37, T38, T39  
**Workstation:** Synthetic isolated staging with active operators  
**Exclusive write scope** (repository-relative; proposed if absent): docs/ops/recovery.md; tests/arena/test_recovery_drills.py  
**Read first:** T22 quarantine; T33 epoch; T36 data lifecycle; T39 deployment

## Implementation decision and sequence

Run four drills: process dies mid-tick, storage outage at finalize, incompatible worker upgrade, consent withdrawn while export queued. Drain new rooms; active ones finish under their pinned contract or abort with reason, never silently resume a new scientific run. Keep previous deploy artifact plus schema compatibility notes; rollback service binary does not undo published data or database migration. Backups encrypted and access scoped; test restore in isolation and verify deletion TTL. On native cleanup uncertainty isolate host, no 'kill all actors' shortcut. Incident report stores scope/timeline without raw trajectories.

## Verification

New test_recovery_drills.py, plus supervised staging drill for each case; record real recovery time, missed summaries, cleanup status and next deploy decision.

**Merge evidence:** No duplicate valid pair after recovery, no previously revoked export delivered, stale owner cannot seal a run. Restore meets proposed operator-signed recovery window or deployment remains private.

**Do not proceed / out of scope:** No availability claim before a trial, no silent partial result promotion, no unrelated participant disclosure.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
