# T26 · Deliver simultaneous native manual and automatic seats

**Accountable:** Native interaction lead · **Wave:** 6 · **Requires:** T11, T24, T25  
**Workstation:** Local native host with trusted human/policy endpoints  
**Exclusive write scope** (repository-relative; proposed if absent): opg/native_live_room.py; tests/test_native_live_room.py; docs/native/live-room.md  
**Read first:** opg/server.py::serve; opg/carla_engine.py; PAIRED_START.md; CARLA_EPISODE.md

## Implementation decision and sequence

Do not remove existing kinematic-only guard or set engine.name to bypass it. Add a separate opt-in native room coordinator around the guarded adapter using the same immutable role action contract. STARTUP/WAITING (no scored simulation)→prime neutral native frame→expose both scoped snapshots→READY barrier→first jointly applied action at decision tick 1→bounded live→clean/aborted. Never let UI, callbacks or SDK tick world. Map trial tick to native frame; track simulation clock and wall-clock separately. In live-exploratory mode hold/fallback recorded and displayed; strict benchmark mode invalidates a missed input. Exit on either seat loss; always attempt teardown.

## Verification

New test_native_live_room.py: two simultaneous commands, staged leave/reset, missing snapshot, click on stale native frame, delayed walker and failed cleanup. Native validation: human+policy for each role; separately two humans after T15 with independent inputs.

**Merge evidence:** Each native case names both role modes; one server tick per step, no preroll scored, both affected actors move in native snapshot. Real-time target in T35 must be met before promising live mode.

**Do not proceed / out of scope:** If native speed or contact provenance fails, keep bounded batch mode only. No second server tick thread or unsafe exposure of existing loopback API.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
