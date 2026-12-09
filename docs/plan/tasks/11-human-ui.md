# T11 · Make a human-ready schematic without extra policy data

**Accountable:** Human interface engineer · **Wave:** 3 · **Requires:** T08, T09, T10  
**Workstation:** Local trusted loopback browser, keyboard first  
**Exclusive write scope** (repository-relative; proposed if absent): opg/index.html; tests/browser_controls_harness.cjs; docs/pilot/manual-cues.md  
**Read first:** BROWSER_OPERATOR.md; BROWSER_VALIDATION.md; tests/test_browser_controls.py

## Implementation decision and sequence

Show the participant a persistent role label, axis/heading legend, tick and status, current input, and separately the last acknowledged target. Distinguish waiting, ready, live, interrupted and ended without relying on color. Explain crossing goals before ready. Reuse existing keyboard events and release on blur; do not invent client-side collision or smooth a fabricated decision. Offer symmetric keyboard-only Ready/Leave and accessible text state. Spectator drawing is not policy input. Keep original loopback enforcement.

## Verification

Run `python3 -m unittest discover -s tests -p test_browser_controls.py`. Add harness cases for focus loss while moving, no motion pre-ready, role text after reconnect and single-key release.

**Merge evidence:** Screen reader/keyboard checklist records Ready, visible key mapping, applied-versus-submitted distinction and disconnect. Scripted machinery passing is not evidence of comprehension.

**Do not proceed / out of scope:** Do not add touch/VR/streaming or claim mobile support without a separate recorded device trial.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
