# T36 · Maintain a private artifact lifecycle

**Accountable:** Storage engineer · **Wave:** 10 · **Requires:** T14, T20, T30  
**Workstation:** Private dev storage, synthetic fixtures only  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_artifacts/; tests/arena/test_artifacts.py  
**Read first:** CAPTURED_POLICY_HANDOFF.md; T13 chain of custody; T14 consent

## Implementation decision and sequence

Store run metadata and privacy decisions in a small transactional DB; use private blob storage for traces. Content address by digest scoped to tenant/access domain rather than a publicly queryable global key. Two-phase finalize: put immutable temp object, verify checksum+size, atomically bind run to digest, mark eligible export only after clean validation and consent. Reject partial runs for metrics. TTL policies differ for raw, derived, logs and backups; worker deletes by reference and records nonidentifying tombstone. Download grants scoped to item, purpose and expiry. Egress remains off until explicitly configured and approved.

## Verification

New test_artifacts.py inside tests/arena: crash before bind, concurrent finalize, wrong checksum, expired download, revoked consent and backup expiry. Test only synthetic bytes.

**Merge evidence:** No partially uploaded artifact can become complete or publicly enumerable; operator can document deletion propagation and rerun a private checksum verification.

**Do not proceed / out of scope:** Never use hash guessing as authorization or store invites in artifacts. No unbounded 'for research' retention.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
