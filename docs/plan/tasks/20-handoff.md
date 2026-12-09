# T20 · Share the minimum reproducible artifact

**Accountable:** Evidence engineer · **Wave:** 6 · **Requires:** T14, T17  
**Workstation:** Local/private derived-only handoff  
**Exclusive write scope** (repository-relative; proposed if absent): docs/research/handoff-examples.md; tests/test_handoff_privacy_contract.py  
**Read first:** opg/captured_policy_handoff.py; CAPTURED_POLICY_HANDOFF.md; PREVIEW_SUPPORT.md

## Implementation decision and sequence

Use existing four-file handoff; don't invent a second packager. Demonstrate private verification without original trace, annotate which checks are no longer possible. Give a separate opt-in reproducibility manifest for code/config digest and rerun command when permitted, with synthetic fixtures only in repo. Never include original participant trace, invite, process stdout or filesystem paths in a shareable example. Distinguish exact comparison of archived numbers from running a new controller.

## Verification

Run `python3 -m unittest discover -s tests -p test_captured_policy_handoff.py`. New test extracts a synthetic handoff in empty cwd, verifies explicit filenames and absence of planted private data.

**Merge evidence:** Independent reader can verify derived numbers from four files and explain why original human actions cannot be reconstructed or authenticated from them.

**Do not proceed / out of scope:** If consent or redistribution rights unclear, deliver locally; successful verify is not publish permission.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
