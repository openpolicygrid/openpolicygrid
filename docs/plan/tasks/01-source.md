# T01 · Reconcile the source baseline before dispatch

**Accountable:** Release integrator · **Wave:** 0 · **Requires:** none  
**Workstation:** Private source checkout; Python ≥3.10, no network necessary  
**Exclusive write scope** (repository-relative; proposed if absent): docs/release/source-receipt.md  
**Read first:** pyproject.toml; PORTABLE.md; tools/build_portable.py

## Implementation decision and sequence

Resolve which tree both workers will use. The pinned source for review for this plan is 729c849361b89388fab8581ec97c3824b7505e4f on preview-v0.75 (PR 1), not main. If Git-backed, record commit and dirty status; otherwise create a sorted digest inventory of allowlisted source files and label it a snapshot, not a commit. Inventory only opg/*.py, opg/index.html, tests, tools, examples and intended docs after manual review; omit caches, private captures, sessions, credentials, binaries and generated outputs. Verify version and both role names. Supply workers with this same reviewed source, privately if remote main is still just a profile/stub. Never publish the whole working directory.

## Verification

Check pyproject.toml for version 0.75.0; source CLI may say uninstalled source checkout. Run `python3 -m opg --version` as diagnostic only, and `python3 -m unittest discover -s tests -p test_portable_build.py` from the source root. Record revision/inventory digest and actual skip count.

**Merge evidence:** Two separate clean checkouts or allowlisted copies yield the same source inventory and expected v0.75 version; post-merge map can reproduce the comparison.

**Do not proceed / out of scope:** If remote and local differ, stop remote jobs, not local work. Do not assume the source PR is merged or that read access grants write access.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
