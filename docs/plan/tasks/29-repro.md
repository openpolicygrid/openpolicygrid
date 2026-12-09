# T29 · Obtain an independent reproduction before hosting

**Accountable:** Developer experience lead · **Wave:** 8 · **Requires:** T06, T12, T19, T20  
**Workstation:** Clean second Linux machine; privately shared synthetic example  
**Exclusive write scope** (repository-relative; proposed if absent): docs/pilot/outsider-walkthrough.md; docs/pilot/reproduction-receipt.md  
**Read first:** LINUX_PREVIEW_KIT.md; POLICY_STDIO.md; CAPTURED_POLICY_HANDOFF.md

## Implementation decision and sequence

Give a new operator just the clean source/kit and public-ready instructions; supply an all-synthetic start and two external example policies. Ask for one paired comparison, opposite-role run and a validated derived handoff without author intervention. Time to first working command and first completed comparison are measured from kit receipt; distinguish packaging problems from experiment failures. Avoid making native GPU a condition for the kinematic reproduction. Collect corrections rather than adding menu commands; no automatic uploads.

## Verification

Operator runs preview-doctor, follows kit steps, verifies the four-file handoff from another cwd, and supplies redacted outcome+version. Record any needed undocumented workaround as a failed first pass.

**Merge evidence:** One unaffiliated operator completes in ≤60 minutes as a proposed pilot target or records exactly where blocked; repeat after fixing instructions. No self-test counted as independent adoption.

**Do not proceed / out of scope:** If nobody can use or wants the result, prioritize usability/discovery, not accounts or multi-tenant infrastructure.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
