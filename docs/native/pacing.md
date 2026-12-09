# Interactive pacing measurement (T35)

This document records what the local kinematic room actually achieves
against the proposed live gate, measured on a real host with monotonic
clocks. It is a CPU measurement of the development room only. Native
(CARLA/GPU) pacing is **NOT RUN**; see the native section below.

## Method

`tools/perf/room_pacing.py` drives one `opg.server.Room` (kinematic-dev
engine, 0.05 s nominal step) in-process with two independent client
threads holding the car and walker policy seats. Each client samples a
role-scoped observation, runs a deterministic policy, and queues its
action for tick +1 through `Room.command`. The driver then advances the
room exactly once per scheduled step, mirroring `Room.run` pacing: if
work overruns the schedule it records a stall and resynchronizes the
target. Simulated time is never shortened and the room never ticks
twice to catch up.

Per-step wall time is recorded as component stage timings,
instrumented around the existing Room APIs without editing runtime
code. These are component timings, not an additive decomposition of
the step (see the accounting note after the table):

| Stage | What is timed |
| --- | --- |
| `input_sample` | Coherent snapshot read under the room lock plus role-scoped observation build (per client) |
| `policy_compute` | The client's deterministic policy function (per client) |
| `queue` | `Room.command` submission plus seat-lease refresh (per client) |
| `adapter_apply` | Time inside `engine.step`, via a delegating engine wrapper |
| `world_tick` | `Room.advance` wall time minus `adapter_apply` and `serialize` (lease expiry, arbitration, frame build, JSON encoding, capture bookkeeping) |
| `serialize` | Trace `write`/`flush` time, via a timing trace sink |
| `handoff` | Post-tick snapshot publication to clients (status read plus defensive copy) |

The stages do not sum to `wall_step`, and their percentiles must not
be added or read as shares of it. The two clients run concurrently
between barriers, so their stage samples overlap in wall time.
`adapter_apply` and `serialize` are sub-timings inside `advance`;
`world_tick` is defined as the advance residual (advance minus those
two), so those three sum to the advance duration by construction and
to nothing else. `wall_step` is the per-step wall duration from step
start through handoff, excluding the pacing sleep; it also contains
barrier coordination, thread wake/scheduling delays, lock waits, and
loop overhead that no stage times. That unattributed part is reported
explicitly as `residual_ms` = wall_step − advance − handoff − slowest
client's (input_sample + policy_compute + queue) sum, per step.

Percentiles use the nearest-rank method (rank = ceil(p/100 × n)).
Outliers are retained in every statistic and counted against the
55 ms threshold; nothing is averaged away. Only bounded aggregates
are reported: per-stage samples are capped by the requested step
count and the summary JSON contains counters and percentiles, not raw
dumps.

Warmup steps are executed but excluded from every steady-window
statistic, including missed-decision accounting (the joining snapshot
before tick 1 is a warmup transient, not a missed decision). Step
intervals are steady-to-steady only: S steady steps yield S−1
intervals, and the interval crossing from the last warmup step into
the steady window is discarded. Stall and lateness counters are reset
at the steady boundary and cover the steady window only.

Missed decisions are classified, never lumped: applied `hold` after a
command, applied `fallback` with no command, submissions rejected for
the tick window, and other rejections. Queue overflow is the duplicate
-target rejection class. Queue drops count accepted commands that were
neither applied nor still queued at the end.

### Simulated deadlines versus physical latency

The room's tick window, hold, and fallback rules are *simulated*
deadlines: they decide which action the engine receives at a simulated
tick, and `enqueue_to_apply_ms` in the trace measures room-clock time
from enqueue to dispatch, not network arrival. The numbers in this
document are *physical* wall-clock measurements of the host process:
how long the computation for one 0.05 s simulated step actually takes
and whether the process sustains 20 steps per wall second. Passing the
live gate here shows the kinematic room can be paced in real time on
this host; it says nothing about browser input latency, network
latency, vehicle dynamics, or road safety.

## Host run (CPU, kinematic room)

Load setup: one room, two independent in-process policy clients
(car + walker), lead 1 tick, 40 warmup steps excluded, 300 s steady
window (6,000 steps) at nominal 20 Hz. Host: Intel(R) Xeon(R) Platinum
8321HC CPU @ 1.40GHz, 4 vCPUs, Python 3.12.3, Linux x86_64 (shared VM;
other tenants are outside this measurement's control and are a reason
to read tail percentiles, not just the median).

Run: 2026-12-09 07:28:21–07:33:25 UTC, `python3 tools/perf/room_pacing.py
--seconds 300` (40 warmup steps + 6,000 steady steps). This run uses
the current accounting definitions above (component stage timings,
explicit residual, steady-to-steady intervals, steady-only stall
counters); it supersedes the earlier same-day run.

| Quantity | Result |
| --- | --- |
| Steady window | 300 s (6,000 steps) |
| Simulated seconds | 300.0 |
| Wall seconds | 300.412 |
| Real-time factor | 0.9986 |
| Wall step p50 / p95 / p99 (ms) | 0.98 / 3.93 / 20.16 |
| Wall step max (ms) | 134.49 (1 step above 55 ms, retained and counted) |
| Advance p50 / p95 / p99 (ms) | 0.43 / 0.68 / 1.76 |
| Residual p50 / p95 / p99 (ms) | 0.36 / 3.04 / 19.51 (max 133.64) |
| Step interval p50 / p95 / p99 (ms) | 50.00 / 54.60 / 70.65 (5,999 steady-to-steady intervals; see note) |
| Stalls (overruns resynced, steady only) | 10 |
| Max lateness (ms) | 186.92 |
| Applied command / hold / fallback (steady) | 12,000 / 0 / 0 |
| Submissions rejected (window / duplicate / other) | 0 / 0 / 0 |
| Queue drops | 0 |
| Unclassified missed / overflow | 0 / 0 |

Stage p95 (ms): input_sample 0.035, policy_compute 0.007, queue 0.059,
adapter_apply 0.059, world_tick 0.623, serialize 0.002, handoff 0.146.
These are component timings (see the accounting note): they do not
sum to the wall step. The dominant computation stage is `world_tick`
(arbitration, frame build, JSON encoding inside `advance`), and even
its p99 is 1.60 ms. The wall-step tail (p99 20.16 ms, max 134.49 ms)
is mostly the residual, not computation: residual p99 is 19.51 ms and
its max is 133.64 ms, i.e. barrier coordination and thread
wake/scheduling delays on this shared VM, which other concurrent
workloads can inflate; individual stage maxima (world_tick 19.45 ms,
adapter_apply 18.32 ms, handoff 18.41 ms, queue 11.51 ms) show the
same scheduling noise inside stages. The step-interval tail (p95
54.60 ms, p99 70.65 ms, max 284.94 ms) reflects the same effect in
pacing-sleep wake latency; the schedule resynchronizes after each
overrun, which is why the real-time factor stays at 0.9986 with 10
resynced stalls and no missed decisions. These tails are reported,
not smoothed: on a quieter host they should shrink, and on a busier
host the gate's p95 and real-time-factor checks are the ones that
would fail first.

### Gate verdict

Proposed live gate: nominal 20 Hz, real-time factor ≥ 0.95, p95 tick
duration ≤ 55 ms, no unclassified missed decisions or queue overflow.
The p95 gate applies to `wall_step` — the per-step wall duration from
step start through handoff, excluding the pacing sleep — and that is
the tick-duration metric: client sampling, policy compute, queueing,
advance, and handoff must all complete inside the nominal 50 ms
period to sustain 20 Hz, so gating on the advance-only duration
would exclude client and coordination work and understate the tick.
The advance p95 is reported above for reference only and is not
gated.

**PASS for the kinematic room on this host.** Real-time factor 0.9986
≥ 0.95; p95 wall step 3.93 ms ≤ 55 ms (advance-only p95 0.68 ms is
reference only); zero missed decisions and zero queue overflow,
classified or otherwise; every steady tick applied a fresh command
from both clients (12,000 of 12,000). The single 134.49 ms wall step
and the 10 resynced stalls are recorded above rather than hidden;
they do not breach the p95 or real-time-factor checks. This verdict
covers only the local kinematic profile. It is not a native, hosted,
or browser-latency result.

Batch capability is a separate question: the room can always run
faster than real time offline by not sleeping, so a live-gate failure
would label this profile offline/batch and point at the dominant stage
rather than blocking batch use.

## Native (CARLA/GPU) pacing: NOT RUN

No native measurement was run. There is no qualified native GPU host
in this environment and no T24 receipt, so native pacing cannot be
measured or claimed. Kinematic-room numbers must not be extrapolated
to CARLA: the native step includes physics, sensor rendering, and RPC
handoff that the kinematic engine does not perform. Native pacing
remains blocked on a dedicated NVIDIA GPU host running the pinned
CARLA 0.9.16 (see `CARLA_ACCEPTANCE.md` and
`docs/native/host-candidate.md`); when that host exists, this tool's
stage decomposition should be re-run against the native adapter and
the dominant stage investigated if the gate fails.

## Reproduce

```sh
python3 tools/perf/room_pacing.py --seconds 300   # host measurement (JSON summary)
python3 tools/perf/room_pacing.py --fake-clock --steps 30 --warmup-steps 5
python3 -m unittest discover -s tests -p test_room_pacing_summary.py
```
