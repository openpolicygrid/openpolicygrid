# T38 · Report useful metrics without leaking players

**Accountable:** Reliability engineer · **Wave:** 12 · **Requires:** T34, T35, T36  
**Workstation:** Synthetic staging telemetry first, then operator-approved pilot  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_telemetry/; tests/arena/test_telemetry.py; docs/ops/pilot-slo.md  
**Read first:** T18 definitions; T35 pacing; PREVIEW_SUPPORT.md

## Implementation decision and sequence

Publish aggregate counts by backend profile/room mode/outcome category: queue wait, scheduled and applied commands, hold/fallback counts, abort reasons, accepted captures, native host quarantines and p95 step. No participant names, raw poses, session/seat IDs, exact private paths or action payload in labels. Separate readiness (can admit) from liveness (process responds) and evidence validity (case usable). Alerts for accumulating wait backlog, native cleanup unknown, export failures; operator may disable new sessions without interrupting mandatory cleanup. Store diagnostics privately with TTL.

## Verification

New test_telemetry.py: known counters from synthetic trace, unknown contact not counted zero, high-cardinality IDs rejected and failed cleanup flips readiness. Recompute report denominator against T18.

**Merge evidence:** Dashboards show number attempted vs valid, not just successes; a sanitized fixture contains no private strings and an operator can trace non-identifying failure class.

**Do not proceed / out of scope:** No external analytics SDK on the preview, no public session replay/video, no metric promising real-world safety.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
