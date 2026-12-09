# T35 · Measure interactive pacing before saying real time

**Accountable:** Performance lead · **Wave:** 3 · **Requires:** T09  
**Workstation:** Private local CPU reference and qualified native GPU; hosted test later  
**Exclusive write scope** (repository-relative; proposed if absent): tools/perf/room_pacing.py; tests/test_room_pacing_summary.py; docs/native/pacing.md  
**Read first:** PROTOCOL.md; CARLA_ACCEPTANCE.md; CPU measurements can start without native; require T24 receipt for native measurements

## Implementation decision and sequence

Measure monotonic wall time per 0.05-second nominal step: input sample, queue, policy compute, adapter apply, world tick, serialize and handoff. Report p50/p95/p99 wall step, real-time factor=sim_seconds/wall_seconds, late/missed decisions, queue drops and sample size per backend/profile. Record load setup, CPU/GPU and warmup exclusions. Proposed live gate: one room with two independent clients, 5-minute steady window; nominal 20 Hz, ≥0.95 achieved real-time factor, p95 tick duration ≤55 ms and no unclassified missed/overflow. Record stalls rather than shortening sim time or ticking twice. Batch capability can pass even when live fails.

## Verification

New test_room_pacing_summary.py: monotonic sample calculations, zero elapsed, missing sample and outlier; on host run controlled repeat and include raw bounded counters privately. Distinguish simulated deadlines from physical latency measurements.

**Merge evidence:** Actual host measurements or explicit NOT RUN; no extrapolation from fake engine. If native fails, label as offline/batch and investigate dominant stage.

**Do not proceed / out of scope:** Do not manufacture real time by dropping ticks, ignoring queued controls, or averaging away tail-latency regressions.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
