# T22 · Enforce sole tick ownership and quarantine bad hosts

**Accountable:** Native runtime lead · **Wave:** 2 · **Requires:** T02, T05  
**Workstation:** Private dedicated simulator host, loopback RPC only  
**Exclusive write scope** (repository-relative; proposed if absent): opg/native_supervisor.py; tests/test_native_supervisor.py; docs/native/ownership.md  
**Read first:** opg/carla_gate.py; opg/carla_session.py; opg/carla_run.py; CARLA_RUN.md

## Implementation decision and sequence

Place one external worker supervisor around the existing gated run, not a second simulation loop. Acquire host-local exclusive lock before mutation; verify a dedicated world under operator control, no TrafficManager/ScenarioRunner auto-ticker or unowned clients. Lock prevents cooperating rivals but proves nothing about external clients. Snapshot settings, compare inspected handles, step under fixed 0.05 s and compatible substepping; fail on non-unit frame increment/tick snapshot mismatch. Profile states idle→leased→running→cleaned→idle, on crash/cleanup uncertainty→quarantined. A hard process timeout cannot prove world restored: require operator reinspection before lease reuse.

## Verification

Existing `python3 -m unittest discover -s tests -p test_carla_gate.py` and test_carla_bound_adapter.py. New test_native_supervisor.py: simultaneous claim, foreign frame, timeout, uncertain teardown, subsequent claim denied.

**Merge evidence:** Two contenders never both run a cooperating native episode. On timeout no automatic retry or destruction of foreign actors; release only after verified cleanup or operator reset.

**Do not proceed / out of scope:** No public CARLA port, no token-based assumption of sole clock ownership, no stealing a live lock.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
