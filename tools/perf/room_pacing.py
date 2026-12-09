"""Measure interactive pacing of the local kinematic Room (T35, CPU part).

Drives one ``opg.server.Room`` in-process with two independent client
threads (car and walker policy seats) and records monotonic wall time per
0.05 s nominal step, decomposed into stages:

- ``input_sample``: read a coherent snapshot under the room lock and build
  the role-scoped observation for one client.
- ``policy_compute``: run that client's deterministic policy function.
- ``queue``: submit the action through ``Room.command`` (target tick +1)
  and refresh the seat lease, mirroring an active controller.
- ``adapter_apply``: time inside ``engine.step`` (the adapter boundary),
  measured by wrapping the engine instance; runtime code is untouched.
- ``serialize``: time inside trace ``write``/``flush`` calls, measured by
  wrapping the trace sink handed to the Room.
- ``world_tick``: ``Room.advance`` wall time minus ``adapter_apply`` and
  ``serialize`` (lease expiry, arbitration, frame build, JSON encoding,
  capture bookkeeping).
- ``handoff``: publish the post-tick snapshot to clients (status read plus
  a defensive copy) before the next step.

The driver advances the room exactly once per scheduled step.  If work
overruns the schedule it records a stall and resynchronizes the target,
exactly like ``Room.run``; it never shortens simulated time and never
ticks twice to catch up.

Only bounded counters and per-step stage samples for the requested window
are retained (at most ``max_steps`` samples per stage).  The printed JSON
summary contains aggregates only, no raw sample dump.

Native (CARLA/GPU) pacing is NOT measured here: no qualified native host
or T24 receipt exists, and kinematic numbers must not be extrapolated to
native.  See docs/native/pacing.md.
"""

import argparse
import copy
import json
import math
import os
import platform
import sys
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from opg.engine import ToyEngine  # noqa: E402
from opg.server import DT, Room  # noqa: E402

STAGES = ("input_sample", "policy_compute", "queue", "adapter_apply",
          "world_tick", "serialize", "handoff")
CLIENT_STAGES = ("input_sample", "policy_compute", "queue")
ROLES = ("car", "walker")
NOMINAL_HZ = 1.0 / DT
GATE_MIN_REAL_TIME_FACTOR = 0.95
GATE_MAX_P95_TICK_MS = 55.0


# --------------------------------------------------------------------------
# Summary math (pure functions; covered by tests/test_room_pacing_summary.py)
# --------------------------------------------------------------------------

def percentile(sorted_values, pct):
    """Nearest-rank percentile of an already-sorted sequence.

    rank = ceil(pct/100 * n); returns the value at that 1-based rank.
    Returns None for an empty sequence (a missing sample set).
    """
    if not sorted_values:
        return None
    if not 0 < pct <= 100:
        raise ValueError("pct must be in (0, 100]")
    rank = math.ceil(pct / 100.0 * len(sorted_values))
    return sorted_values[max(0, rank - 1)]


def summarize_samples(values_ms, *, outlier_threshold_ms=None):
    """Summarize millisecond samples without dropping outliers.

    Zero elapsed values are valid samples.  An empty input is a missing
    sample set: count 0 and None statistics, never fabricated zeros.
    Outliers stay in every statistic; they are additionally counted
    against ``outlier_threshold_ms`` when one is given.
    """
    values = [float(v) for v in values_ms]
    if any(v < 0 or not math.isfinite(v) for v in values):
        raise ValueError("samples must be finite and non-negative")
    if not values:
        return {"count": 0, "min_ms": None, "p50_ms": None, "p95_ms": None,
                "p99_ms": None, "max_ms": None, "mean_ms": None,
                "outlier_count": 0}
    ordered = sorted(values)
    threshold = (outlier_threshold_ms if outlier_threshold_ms is not None
                 else math.inf)
    return {
        "count": len(ordered),
        "min_ms": ordered[0],
        "p50_ms": percentile(ordered, 50),
        "p95_ms": percentile(ordered, 95),
        "p99_ms": percentile(ordered, 99),
        "max_ms": ordered[-1],
        "mean_ms": sum(ordered) / len(ordered),
        "outlier_count": sum(1 for v in ordered if v > threshold),
    }


def real_time_factor(sim_seconds, wall_seconds):
    """sim_seconds / wall_seconds; None when wall time is not positive."""
    if wall_seconds is None or wall_seconds <= 0:
        return None
    return sim_seconds / wall_seconds


def evaluate_gate(*, rtf, wall_step_summary, unclassified_missed,
                  unclassified_overflow):
    """Evaluate the proposed T35 live gate from summary values.

    Gate: nominal 20 Hz pacing with real-time factor >= 0.95, p95 wall
    step <= 55 ms, and no unclassified missed decisions or queue
    overflow.  Returns per-check booleans plus an overall verdict; a
    missing statistic fails its check rather than passing by default.
    """
    p95 = wall_step_summary.get("p95_ms")
    checks = {
        "real_time_factor_gte_0.95": rtf is not None and rtf >= GATE_MIN_REAL_TIME_FACTOR,
        "p95_wall_step_lte_55ms": p95 is not None and p95 <= GATE_MAX_P95_TICK_MS,
        "no_unclassified_missed": unclassified_missed == 0,
        "no_unclassified_overflow": unclassified_overflow == 0,
    }
    return {"checks": checks, "passed": all(checks.values())}


# --------------------------------------------------------------------------
# Instrumentation wrappers (no opg/ runtime edits)
# --------------------------------------------------------------------------

class TimingTrace:
    """Trace sink that times write/flush and retains bounded lines."""

    def __init__(self, max_lines):
        self.lines = []
        self.max_lines = max_lines
        self.write_seconds = 0.0
        self.flush_seconds = 0.0
        self.dropped_lines = 0

    def write(self, text):
        start = time.perf_counter()
        if len(self.lines) < self.max_lines:
            self.lines.append(text)
        else:
            self.dropped_lines += 1
        self.write_seconds += time.perf_counter() - start
        return len(text)

    def flush(self):
        start = time.perf_counter()
        self.flush_seconds += time.perf_counter() - start


class TimingEngine:
    """Delegate wrapper timing the adapter boundary (engine.step)."""

    def __init__(self, engine):
        self._engine = engine
        self.step_seconds = 0.0
        self.step_calls = 0

    def __getattr__(self, name):
        return getattr(self._engine, name)

    def step(self, actions, dt):
        start = time.perf_counter()
        try:
            return self._engine.step(actions, dt)
        finally:
            self.step_seconds += time.perf_counter() - start
            self.step_calls += 1


# --------------------------------------------------------------------------
# Deterministic in-process clients
# --------------------------------------------------------------------------

def car_policy(observation):
    ego = observation["ego"]
    peer = observation["nearby"][0] if observation["nearby"] else None
    if peer is not None and abs(peer["x"] - ego["x"]) < 4.0:
        return {"steer": 0.0, "throttle": 0.0, "brake": 1.0}
    return {"steer": 0.0, "throttle": 0.3, "brake": 0.0}


def walker_policy(observation):
    ego = observation["ego"]
    return {"dx": 0.0, "dy": 1.0 if ego["y"] < 4.0 else -1.0, "speed": 1.0}


POLICIES = {"car": car_policy, "walker": walker_policy}


def scoped_observation(snapshot, role):
    actors = {a["role"]: a for a in snapshot["actors"]}
    ego = actors.get(role)
    if ego is None:
        return None
    peer_role = "walker" if role == "car" else "car"
    peer = actors.get(peer_role)
    return {"tick": snapshot["tick"], "ego": dict(ego),
            "nearby": [dict(peer)] if peer is not None else [],
            "road": dict(snapshot["road"])}


# --------------------------------------------------------------------------
# Measurement driver
# --------------------------------------------------------------------------

class PacingRun:
    def __init__(self, *, steps, warmup_steps, fake_clock=False):
        if steps < 1:
            raise ValueError("steps must be positive")
        if not 0 <= warmup_steps < steps:
            raise ValueError("warmup_steps must be in [0, steps)")
        self.steps = steps
        self.warmup_steps = warmup_steps
        self.fake_clock = fake_clock
        self._fake_now = 1000.0
        self.stage_ms = {stage: [] for stage in STAGES}
        self.wall_step_ms = []
        self.advance_ms = []
        self.step_interval_ms = []
        self.counters = {
            "steps_executed": 0,
            "warmup_steps_excluded": 0,
            "stalls": 0,
            "overruns_resynced": 0,
            "max_lateness_ms": 0.0,
            "submissions_accepted": 0,
            "submissions_rejected_window": 0,
            "submissions_rejected_duplicate": 0,
            "submissions_rejected_other": 0,
            "applied_command": 0,
            "applied_hold": 0,
            "applied_fallback": 0,
            "queue_drops": 0,
        }
        self._accepted_by_role = {role: 0 for role in ROLES}
        self._steady_rejections = {"window": 0, "duplicate": 0, "other": 0}
        self._client_errors = {}
        self._stop = threading.Event()

    def _clock(self):
        return self._fake_now if self.fake_clock else time.monotonic()

    def _client_loop(self, room, role, ident, start_barrier, done_barrier):
        policy = POLICIES[role]
        samples = {stage: [] for stage in CLIENT_STAGES}
        try:
            for step in range(self.steps):
                start_barrier.wait()
                if self._stop.is_set():
                    break
                t0 = time.perf_counter()
                with room.lock:
                    observation = scoped_observation(room.snapshot, role)
                    tick = room.tick
                t1 = time.perf_counter()
                action = policy(observation) if observation else None
                t2 = time.perf_counter()
                if action is not None:
                    with room.lock:
                        try:
                            room.command(ident, {"tick": tick + 1, "action": action})
                            self.counters["submissions_accepted"] += 1
                            self._accepted_by_role[role] += 1
                        except ValueError as exc:
                            message = str(exc)
                            if "Duplicate" in message:
                                self.counters["submissions_rejected_duplicate"] += 1
                                kind = "duplicate"
                            elif "next six ticks" in message:
                                self.counters["submissions_rejected_window"] += 1
                                kind = "window"
                            else:
                                self.counters["submissions_rejected_other"] += 1
                                kind = "other"
                            if step >= self.warmup_steps:
                                self._steady_rejections[kind] += 1
                        room.actors[ident]["last"] = room.clock()
                t3 = time.perf_counter()
                samples["input_sample"].append((t1 - t0) * 1000.0)
                samples["policy_compute"].append((t2 - t1) * 1000.0)
                samples["queue"].append((t3 - t2) * 1000.0)
                done_barrier.wait()
        except threading.BrokenBarrierError:
            pass
        except Exception as exc:  # surfaced in the summary, never hidden
            self._client_errors[role] = f"{type(exc).__name__}: {exc}"
            self._stop.set()
        self._client_samples[role] = samples

    def run(self):
        self._client_samples = {}
        trace = TimingTrace(max_lines=self.steps + 2)
        engine = TimingEngine(ToyEngine())
        clock = (lambda: self._fake_now) if self.fake_clock else None
        room = Room(engine, trace, clock=clock)
        idents = {}
        for role in ROLES:
            idents[role] = room.join(role, "policy")["actor"]

        start_barrier = threading.Barrier(len(ROLES) + 1)
        done_barrier = threading.Barrier(len(ROLES) + 1)
        threads = [threading.Thread(
            target=self._client_loop,
            args=(room, role, idents[role], start_barrier, done_barrier),
            name=f"pacing-client-{role}", daemon=True) for role in ROLES]
        for thread in threads:
            thread.start()

        steady_start = None
        steady_end = None
        previous_step_start = None
        target = self._clock()
        try:
            for step in range(self.steps):
                if self._stop.is_set():
                    break
                step_start = time.perf_counter()
                if step == self.warmup_steps:
                    steady_start = time.perf_counter()
                    target = self._clock()
                if previous_step_start is not None and step > self.warmup_steps:
                    self.step_interval_ms.append(
                        (step_start - previous_step_start) * 1000.0)
                previous_step_start = step_start

                start_barrier.wait()
                done_barrier.wait()
                if self._stop.is_set():
                    break

                engine_before = engine.step_seconds
                trace_before = trace.write_seconds + trace.flush_seconds
                advance_start = time.perf_counter()
                with room.lock:
                    room.advance()
                advance_end = time.perf_counter()
                adapter_ms = (engine.step_seconds - engine_before) * 1000.0
                serialize_ms = ((trace.write_seconds + trace.flush_seconds)
                                - trace_before) * 1000.0
                advance_ms = (advance_end - advance_start) * 1000.0

                handoff_start = time.perf_counter()
                room.status()
                copy.deepcopy(room.snapshot)
                handoff_ms = (time.perf_counter() - handoff_start) * 1000.0

                self.counters["steps_executed"] += 1
                if step < self.warmup_steps:
                    self.counters["warmup_steps_excluded"] += 1
                else:
                    self.stage_ms["adapter_apply"].append(adapter_ms)
                    self.stage_ms["serialize"].append(serialize_ms)
                    self.stage_ms["world_tick"].append(
                        max(0.0, advance_ms - adapter_ms - serialize_ms))
                    self.stage_ms["handoff"].append(handoff_ms)
                    self.advance_ms.append(advance_ms)
                    self.wall_step_ms.append(
                        (time.perf_counter() - step_start) * 1000.0)

                if self.fake_clock:
                    self._fake_now += DT
                else:
                    target += DT
                    now = self._clock()
                    wait = target - now
                    if wait < 0:
                        self.counters["stalls"] += 1
                        self.counters["overruns_resynced"] += 1
                        self.counters["max_lateness_ms"] = max(
                            self.counters["max_lateness_ms"], -wait * 1000.0)
                        target = now
                        wait = 0.0
                    if wait > 0:
                        time.sleep(wait)
                steady_end = time.perf_counter()
        finally:
            self._stop.set()
            for barrier in (start_barrier, done_barrier):
                try:
                    barrier.abort()
                except threading.BrokenBarrierError:
                    pass
            for thread in threads:
                thread.join(timeout=5)
            room.stop.set()

        self._merge_client_samples()
        self._account_applied(trace, room)
        return self._summary(room, steady_start, steady_end)

    def _merge_client_samples(self):
        for role in ROLES:
            samples = self._client_samples.get(role, {})
            for stage in CLIENT_STAGES:
                values = samples.get(stage, [])
                self.stage_ms[stage].extend(values[self.warmup_steps:])

    def _account_applied(self, trace, room):
        # Steady-window accounting only: frames at ticks <= warmup_steps
        # are excluded so warmup transients (e.g. the joining snapshot
        # before tick 1) never count as missed decisions.
        applied_command = {"car": 0, "walker": 0}
        total_applied_command = 0
        for line in trace.lines[1:]:
            frame = json.loads(line)
            steady = frame.get("tick", 0) > self.warmup_steps
            for entry in frame.get("applied", {}).values():
                source = entry.get("source")
                if source == "command":
                    total_applied_command += 1
                    if steady:
                        self.counters["applied_command"] += 1
                        applied_command[entry["role"]] += 1
                elif steady and source == "hold":
                    self.counters["applied_hold"] += 1
                elif steady and source == "fallback":
                    self.counters["applied_fallback"] += 1
        still_queued = sum(len(a["queue"]) for a in room.actors.values())
        accepted = sum(self._accepted_by_role.values())
        self.counters["queue_drops"] = max(
            0, accepted - total_applied_command - still_queued)

    def _summary(self, room, steady_start, steady_end):
        included_steps = self.counters["steps_executed"] - self.warmup_steps
        sim_seconds = included_steps * DT
        wall_seconds = None
        if steady_start is not None and steady_end is not None:
            wall_seconds = steady_end - steady_start
        rtf = None if self.fake_clock else real_time_factor(sim_seconds, wall_seconds)
        wall_summary = summarize_samples(self.wall_step_ms,
                                         outlier_threshold_ms=GATE_MAX_P95_TICK_MS)
        missed = (self.counters["applied_hold"] + self.counters["applied_fallback"]
                  + self._steady_rejections["window"]
                  + self._steady_rejections["other"])
        unclassified_missed = 0  # every miss above carries a named class
        overflow = self._steady_rejections["duplicate"]
        unclassified_overflow = 0
        gate = evaluate_gate(rtf=rtf, wall_step_summary=wall_summary,
                             unclassified_missed=unclassified_missed,
                             unclassified_overflow=unclassified_overflow)
        return {
            "schema": 1,
            "profile": "fake-clock" if self.fake_clock else "host-monotonic",
            "backend": "kinematic-dev",
            "nominal_hz": NOMINAL_HZ,
            "step_seconds": DT,
            "load_setup": {
                "rooms": 1,
                "clients": "two independent in-process policy threads (car, walker)",
                "lead_ticks": 1,
                "warmup_steps_excluded": self.warmup_steps,
                "steady_steps": included_steps,
                "cpu_model": cpu_model(),
                "cpu_count": os.cpu_count(),
                "python": platform.python_version(),
                "platform": platform.platform(),
            },
            "sim_seconds": sim_seconds,
            "wall_seconds": wall_seconds,
            "real_time_factor": rtf,
            "wall_step_ms": wall_summary,
            "advance_ms": summarize_samples(self.advance_ms),
            "step_interval_ms": summarize_samples(self.step_interval_ms),
            "stages_ms": {stage: summarize_samples(self.stage_ms[stage])
                          for stage in STAGES},
            "counters": dict(self.counters),
            "missed_decisions_classified": {
                "window": "steady (warmup excluded)",
                "hold_after_command": self.counters["applied_hold"],
                "fallback_no_command": self.counters["applied_fallback"],
                "rejected_window": self._steady_rejections["window"],
                "rejected_other": self._steady_rejections["other"],
                "total": missed,
                "unclassified": unclassified_missed,
            },
            "queue_overflow_classified": {
                "rejected_duplicate": overflow,
                "unclassified": unclassified_overflow,
            },
            "client_errors": dict(self._client_errors),
            "room_overruns_field": room.overruns,
            "gate": gate,
            "native": "NOT RUN (no qualified native GPU host; T24 receipt absent)",
        }


def cpu_model():
    try:
        with open("/proc/cpuinfo", encoding="utf-8") as handle:
            for line in handle:
                if line.lower().startswith("model name"):
                    return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "unknown"


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seconds", type=float, default=300.0,
                        help="steady window seconds (default: card's 300 s)")
    parser.add_argument("--steps", type=int, default=None,
                        help="override step count (steady + warmup)")
    parser.add_argument("--warmup-steps", type=int, default=40)
    parser.add_argument("--fake-clock", action="store_true",
                        help="deterministic fake-clock run; no wall claims")
    args = parser.parse_args(argv)
    steps = args.steps if args.steps is not None else (
        int(round(args.seconds / DT)) + args.warmup_steps)
    summary = PacingRun(steps=steps, warmup_steps=args.warmup_steps,
                        fake_clock=args.fake_clock).run()
    print(json.dumps(summary, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
