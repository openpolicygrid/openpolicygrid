# T42 · Prepare a local-first source PR and release candidate

**Accountable:** Release integrator · **Wave:** 8 · **Requires:** T01, T04, T06, T20, T41  
**Workstation:** Private staging clone; remote changes only with owner authorization  
**Exclusive write scope** (repository-relative; proposed if absent): docs/release/rc-checklist.md; docs/release/worker-handoff-template.md  
**Read first:** CONTRIBUTING.md if present; RELEASE_GATES.md; PORTABLE.md; T04 licensing

## Implementation decision and sequence

Create a clean feature branch from exact agreed source pin. One PR per work order unless independent change sets genuinely need one atomic contract update. PR description: problem, changed paths/contract, regression test, verified tiers, untested capabilities, artifact digest and reviewer. Two workers never commit to same worktree/branch. Review diff and archive allowlist, SPDX/license ledger and synthetic-only examples; never merge scratch dumps, browser artifacts, credentials or private research traces. Package only after successful clean repro. This release may intentionally be local-kinematic-only. Release/version change and any opg/__main__.py wiring are reserved to integrator after leaf APIs/tests are reviewed.

## Verification

Run deterministic portable build and test suite from a clean approved branch; inspect `git diff --stat <base>...HEAD` and full diff for release scope. New package/CLI commands must pass `python3 -m opg --help` and relevant subcommand --help.

**Merge evidence:** One RC digest tied to source with clear local-only claims, install/rollback instructions and exclusions; submit or merge only when authorized. Branch alone is not a released artifact.

**Do not proceed / out of scope:** No direct push to main, no public publishing based on filenames alone, and no public/native/people claims based only on unit tests.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
