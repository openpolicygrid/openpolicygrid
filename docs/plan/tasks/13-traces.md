# T13 · Bind evidence without inventing a new trace format

**Accountable:** Evidence engineer · **Wave:** 3 · **Requires:** T09, T10  
**Workstation:** Linux synthetic fixtures; owner-private artifact path  
**Exclusive write scope** (repository-relative; proposed if absent): docs/contracts/trace-chain.md; tests/test_evidence_chain_matrix.py  
**Read first:** opg/trace_audit.py; opg/termination_verify.py; OBSERVATION_RECEIPTS.md; TRIAL_AUDIT.md

## Implementation decision and sequence

Map source trace bytes→digest→clean-stop receipt→ticket/frame→derived scenario→comparison plan→two arms→derived handoff. For each transition name the existing verifier and included/excluded fields. Keep hash of bytes distinct from canonical semantic digest. Prohibit inclusion of invite, session capability or private pipe content. Build fixtures changing one byte, toggling a required source, deleting a terminal frame and copying another session receipt. Verify each fails at its own boundary rather than looking plausible downstream.

## Verification

Run `python3 -m unittest discover -s tests -p test_trace_audit.py` and test_trial_audit.py; new test assert first broken link and no subsequent metrics.

**Merge evidence:** A valid fixture plus four tampered/incomplete fixtures produce expected reasons; distinguish integrity, provenance claim, and authentication.

**Do not proceed / out of scope:** Hash chains are unsigned; never present digest equality as proof of author identity or consent.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
