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

Per-step wall time is decomposed into stages, instrumented around the
existing Room APIs without editing runtime code:

| Stage | What is timed |
| --- | --- |
| `input_sample` | Coherent snapshot read under the room lock plus role-scoped observation build (per client) |
| `policy_compute` | The client's deterministic policy function (per client) |
| `queue` | `Room.command` submission plus seat-lease refresh (per client) |
| `adapter_apply` | Time inside `engine.step`, via a delegating engine wrapper |
| `world_tick` | `Room.advance` wall time minus `adapter_apply` and `serialize` (lease expiry, arbitration, frame build, JSON encoding, capture bookkeeping) |
| `serialize` | Trace `write`/`flush` time, via a timing trace sink |
| `handoff` | Post-tick snapshot publication to clients (status read plus defensive copy) |

`wall_step` is the full per-step work time (all stages, excluding the
pacing sleep). Percentiles use the nearest-rank method
(rank = ceil(p/100 × n)). Outliers are retained in every statistic and
counted against the 55 ms threshold; nothing is averaged away. Only
bounded aggregates are reported: per-stage samples are capped by the
requested step count and the summary JSON contains counters and
percentiles, not raw dumps.

Warmup steps are executed but excluded from every steady-window
statistic, including missed-decision accounting (the joining snapshot
before tick 1 is a warmup transient, not a missed decision).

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

Run: 2026-12-09 07:18:59–07:24:02 UTC, `python3 tools/perf/room_pacing.py
--seconds 300` (40 warmup steps + 6,000 steady steps).

| Quantity | Result |
| --- | --- |
| Steady window | 300 s (6,000 steps) |
| Simulated seconds | 300.0 |
| Wall seconds | 300.088 |
| Real-time factor | 0.9997 |
| Wall step p50 / p95 / p99 (ms) | 1.01 / 7.88 / 28.99 |
| Wall step max (ms) | 63.27 (1 step above 55 ms, retained and counted) |
| Advance p50 / p95 / p99 (ms) | 0.45 / 0.71 / 2.49 |
| Step interval p50 / p95 (ms) | 50.00 / 76.99 (see note) |
| Stalls (overruns resynced) | 8 |
| Max lateness (ms) | 31.36 |
| Applied command / hold / fallback (steady) | 12,000 / 0 / 0 |
| Submissions rejected (window / duplicate / other) | 0 / 0 / 0 |
| Queue drops | 0 |
| Unclassified missed / overflow | 0 / 0 |

Stage p95 (ms): input_sample 0.032, policy_compute 0.007, queue 0.052,
adapter_apply 0.054, world_tick 0.652, serialize 0.002, handoff 0.147.
The dominant computation stage is `world_tick` (arbitration, frame
build, JSON encoding inside `advance`), and even its p99 is 2.32 ms.
The wall-step tail (p99 28.99 ms, max 63.27 ms) is not computation:
individual stage maxima (input_sample 27.77 ms, handoff 29.11 ms,
world_tick 33.77 ms) show occasional thread wake/scheduling delays on
this shared VM, which other concurrent workloads can inflate. The
step-interval p95 of 76.99 ms reflects the same effect in pacing-sleep
wake latency; the schedule compensates on the following step, which is
why the real-time factor stays at 0.9997 with only 8 resynced stalls
and no missed decisions. These tails are reported, not smoothed: on a
quieter host they should shrink, and on a busier host the gate's p95
and real-time-factor checks are the ones that would fail first.

### Gate verdict

Proposed live gate: nominal 20 Hz, real-time factor ≥ 0.95, p95 wall
step ≤ 55 ms, no unclassified missed decisions or queue overflow.

**PASS for the kinematic room on this host.** Real-time factor 0.9997
≥ 0.95; p95 wall step 7.88 ms ≤ 55 ms; zero missed decisions and zero
queue overflow, classified or otherwise; every steady tick applied a
fresh command from both clients (12,000 of 12,000). The single 63.27 ms
wall step and the 8 resynced stalls are recorded above rather than
hidden; they do not breach the p95 or real-time-factor checks. This
verdict covers only the local kinematic profile. It is not a native,
hosted, or browser-latency result.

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
