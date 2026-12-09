# T15 · Run the genuine two-person feasibility trial

**Accountable:** Pilot steward · **Wave:** 4 · **Requires:** T06, T11, T14  
**Workstation:** Authorized local machine and two consenting people; no remote transport implied  
**Exclusive write scope** (repository-relative; proposed if absent): docs/pilot/two-person-receipt-template.md; docs/pilot/usability-script.md  
**Read first:** CAPTURE_POLICY_ROOM.md; BROWSER_OPERATOR.md; BROWSER_VALIDATION.md

## Implementation decision and sequence

Open distinct browser sessions on the trusted workstation, with an input arrangement that genuinely lets two people operate simultaneously (two clients via an approved later gateway are a different study). Two headless tabs or two people fighting one focused keyboard do not qualify. Use two independent input endpoints under the supported local arrangement, e.g. two operator-authorized independent local graphical seats, each with its own focus. One driver and one walker join, ready, move, release, swap roles, and demonstrate leave. Record aggregate checklist, confusion, success without coaching, interruptions and exact setup, not named transcripts. If suitable seats unavailable, mark blocked rather than exposing loopback.

## Verification

Rehearse with `python3 -m unittest discover -s tests -p test_browser_e2e.py -v` (skips count as unrun). Then two real people each initiate/release movement; compare applied frames and clean ending. Repeat abrupt exit separately.

**Merge evidence:** Two independent human inputs observed in overlapping ticks, both can identify roles and complete or deliberately end without operator coaching, clean case created and interrupted case suppressed. If not, log usability failure and revise.

**Do not proceed / out of scope:** No participant data in repo; no inference about population usability or native physics from this run.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
