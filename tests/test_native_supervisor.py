"""Exercise the native lease supervisor against fakes; no CARLA required.

Every world contact is an injected fake. These tests verify lease,
quarantine, and reset logic only; they are not host evidence.
"""

import json
import os
from fractions import Fraction
import tempfile
import threading
import unittest
from unittest import mock

from opg.carla_episode import EpisodeCleanupError
from opg.carla_plan import plan_digest, validate_plan
from opg.carla_preflight import validate_config
from opg.native_supervisor import (
    FrameGuard,
    ForeignFrameError,
    LeaseRefused,
    LeaseUnavailable,
    NativeSupervisor,
    QuarantinedError,
    ReleaseIncompleteError,
    SupervisorError,
    VerificationError,
)

CONFIG = validate_config({
    "map": "TestTown",
    "road": dict(crossing_x=2, center_y=1, crossing_half_width=1.5, half_width=4),
    "car": dict(blueprint="vehicle.example.car", location=dict(x=-15, y=-0.5, z=0.3)),
    "walker": dict(blueprint="walker.pedestrian.0001", location=dict(x=2.2, y=-6, z=0.2)),
})


def make_plan(horizon_ticks=4, timeout_seconds=30.0):
    return dict(schema="opg.carla-episode.v1", adapter_config=CONFIG,
                goals=dict(car_x=10.0, walker_y=9.0), step_seconds=.05,
                horizon_ticks=horizon_ticks, timeout_seconds=timeout_seconds)


class FakeClock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeWorld:
    """A dedicated-world fake with mutable inspection surfaces."""

    def __init__(self):
        self.frame = 100
        self.snapshot_frame = 100
        self.settings = {
            "synchronous_mode": False,
            "fixed_delta_seconds": None,
            "substepping": True,
            "max_substep_delta_time": 0.01,
            "max_substeps": 10,
        }
        self.tick_owners = [{"kind": "client", "owned": True}]
        self.handles = {"client": "client-1", "world": "world-1", "map": "Town10HD"}
        self.destroy_calls = []
        self.runner_calls = 0
        self.concurrent = 0
        self.max_concurrent = 0
        self._lock = threading.Lock()

    # Inspection callables (read-only) -------------------------------------

    def inspect_handles(self):
        return dict(self.handles)

    def inspect_tick_owners(self):
        return [dict(entry) for entry in self.tick_owners]

    def inspect_settings(self):
        return dict(self.settings)

    def inspect_frame(self):
        return self.frame, self.snapshot_frame

    def destroy(self, actor):  # the supervisor must never call this
        self.destroy_calls.append(actor)

    # Gated-run fakes ---------------------------------------------------------

    def make_runner(self, *, ticks=4, foreign_tick=False, restore=True,
                    failure=None, use_guard=True, guard_limit=None, clock=None,
                    clock_advance=0.0, hold_event=None):
        original = dict(self.settings)
        observed = [0]

        def observe(guard):
            if use_guard and (guard_limit is None or observed[0] < guard_limit):
                guard.observe(self.frame, self.snapshot_frame)
                observed[0] += 1

        def run_episode(guard):
            with self._lock:
                self.runner_calls += 1
                self.concurrent += 1
                self.max_concurrent = max(self.max_concurrent, self.concurrent)
            try:
                if hold_event is not None:
                    hold_event.wait(10)
                # The gated engine applies the synchronous clock, ticks,
                # and restores settings on close.
                self.settings = {**original, "synchronous_mode": True,
                                 "fixed_delta_seconds": 0.05}
                self._tick(observe, guard)
                priming = self.frame
                executed = []
                for index in range(ticks):
                    if foreign_tick and index == 1:
                        self.frame += 1  # a foreign ticker advances the world
                        self.snapshot_frame = self.frame
                    self._tick(observe, guard)
                    executed.append(index)
                if failure is not None:
                    raise failure
                return {"priming_native_frame": priming, "ticks": executed,
                        "cleanup_status": "complete"}
            finally:
                if restore:
                    self.settings = dict(original)
                if clock is not None:
                    clock.advance(clock_advance)
                with self._lock:
                    self.concurrent -= 1

        return run_episode

    def _tick(self, observe, guard):
        self.frame += 1
        self.snapshot_frame = self.frame
        observe(guard)


class NativeSupervisorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lock_path = os.path.join(self.tmp.name, "native.lock")
        self.state_path = self.lock_path + ".state.json"
        self.init_marker_path = self.state_path + ".init.json"
        self.quarantine_marker_path = self.state_path + ".quarantine.json"
        self.commit_record_path = self.state_path + ".commit.json"
        self.world = FakeWorld()
        self.clock = FakeClock()

    def supervisor(self, world=None, clock=None):
        world = self.world if world is None else world
        return NativeSupervisor(
            self.lock_path,
            inspect_handles=world.inspect_handles,
            inspect_tick_owners=world.inspect_tick_owners,
            inspect_settings=world.inspect_settings,
            inspect_frame=world.inspect_frame,
            clock=self.clock if clock is None else clock,
        )

    def clean_run(self, supervisor=None, **runner_kwargs):
        supervisor = self.supervisor() if supervisor is None else supervisor
        ticks = runner_kwargs.get("ticks", 4)
        with supervisor.acquire_lease(horizon_ticks=ticks) as lease:
            # No run-time tick declaration: the grant-bound count applies.
            return lease.run(
                self.world.make_runner(**runner_kwargs), timeout_seconds=30)

    # -- happy path -----------------------------------------------------------

    def test_clean_run_returns_to_idle_and_lease_is_reusable(self):
        supervisor = self.supervisor()
        result = self.clean_run(supervisor)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 1)
        # Verified cleanup releases the world for the next lease.
        self.clean_run(supervisor)
        self.assertEqual(self.world.runner_calls, 2)
        self.assertEqual(self.world.frame, 100 + 2 * 5)

    def test_lease_release_without_run_returns_to_idle(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        self.assertEqual(supervisor.status()["state"], "leased")
        lease.release()
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_lease_runs_exactly_once(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            lease.run(self.world.make_runner(), timeout_seconds=30, expected_ticks=5)
            with self.assertRaises(SupervisorError):
                lease.run(self.world.make_runner(), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(self.world.runner_calls, 1)

    # -- contention -------------------------------------------------------------

    def test_simultaneous_claim_exactly_one_wins(self):
        barrier = threading.Barrier(2)
        loser_attempted = threading.Event()
        outcomes = {}

        def contender(name):
            supervisor = self.supervisor()
            barrier.wait(10)  # both contenders claim at the same moment
            try:
                with supervisor.acquire_lease(horizon_ticks=4) as lease:
                    # Hold the run open until the rival has attempted its
                    # claim, so the denial happens under contention.
                    outcomes[name] = lease.run(
                        self.world.make_runner(hold_event=loser_attempted),
                        timeout_seconds=30, expected_ticks=5)
            except (LeaseUnavailable, QuarantinedError) as exc:
                outcomes[name] = exc
                loser_attempted.set()

        threads = [threading.Thread(target=contender, args=(name,))
                   for name in ("a", "b")]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(15)
        successes = [v for v in outcomes.values() if isinstance(v, dict)]
        refusals = [v for v in outcomes.values() if isinstance(v, LeaseUnavailable)]
        self.assertEqual(len(successes), 1, outcomes)
        self.assertEqual(len(refusals), 1, outcomes)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(self.world.max_concurrent, 1)

    def test_live_lock_is_never_stolen(self):
        first = self.supervisor()
        lease = first.acquire_lease(horizon_ticks=4)
        second = self.supervisor()
        with self.assertRaises(LeaseUnavailable):
            second.acquire_lease(horizon_ticks=4)
        # The first holder still completes its run undisturbed.
        result = lease.run(self.world.make_runner(), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(first.status()["state"], "idle")
        # Only after verified release may the rival proceed.
        self.clean_run(second)

    # -- pre-mutation refusals ---------------------------------------------------

    def test_foreign_tick_owners_refuse_lease_before_mutation(self):
        for owners in (
            [{"kind": "traffic_manager", "owned": True}],
            [{"kind": "scenario_runner", "owned": True}],
            [{"kind": "client", "owned": False}],
        ):
            with self.subTest(owners=owners):
                self.world.tick_owners = owners
                supervisor = self.supervisor()
                with self.assertRaises(LeaseRefused):
                    supervisor.acquire_lease(horizon_ticks=4)
                self.assertEqual(supervisor.status()["state"], "idle")
                self.assertEqual(self.world.runner_calls, 0)
                self.assertEqual(self.world.destroy_calls, [])
        self.world.tick_owners = [{"kind": "client", "owned": True}]
        self.clean_run()

    def test_incompatible_substepping_refuses_lease(self):
        self.world.settings = {**self.world.settings,
                               "max_substep_delta_time": 0.02, "max_substeps": 2}
        supervisor = self.supervisor()
        with self.assertRaises(LeaseRefused):
            supervisor.acquire_lease(horizon_ticks=4)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.world.settings = {**self.world.settings, "substepping": False}
        self.clean_run(supervisor)

    def test_handle_drift_between_lease_and_run_refuses(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        self.world.handles = {**self.world.handles, "world": "world-2"}
        with self.assertRaises(LeaseRefused):
            lease.run(self.world.make_runner(), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertEqual(self.world.runner_calls, 0)

    # -- frame integrity -----------------------------------------------------------

    def test_foreign_frame_increment_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(ForeignFrameError):
                lease.run(self.world.make_runner(foreign_tick=True),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        self.assertEqual(self.world.runner_calls, 1)

    def test_frame_advance_mismatch_without_guard_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(foreign_tick=True, use_guard=False),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_frame_guard_rejects_mismatch_and_non_unit_steps(self):
        guard = FrameGuard(10)
        self.assertEqual(guard.observe(11, 11), 11)
        self.assertEqual(guard.observations, 1)
        self.assertIsNone(guard.failure)
        with self.assertRaises(ForeignFrameError):
            guard.observe(12, 13)
        # The failure latches: later observations keep raising, even a
        # now-unit step, and the latch cannot be cleared.
        self.assertIsNotNone(guard.failure)
        with self.assertRaises(ForeignFrameError):
            guard.observe(12, 12)
        with self.assertRaises(ForeignFrameError):
            guard.observe(13, 13)
        self.assertEqual(guard.observations, 1)  # failures do not count

    def test_frame_guard_duplicate_observation_latches(self):
        guard = FrameGuard(10)
        guard.observe(11, 11)
        with self.assertRaises(ForeignFrameError):
            guard.observe(11, 11)  # duplicate frame is not a unit step
        self.assertIsNotNone(guard.failure)

    def test_caught_guard_mismatch_still_quarantines(self):
        # The runner observes a duplicate frame, catches the guard's
        # exception, finishes the bound ticks, and returns a clean
        # result. The latched failure quarantines anyway.
        world = self.world

        def sneaky_runner(guard):
            world.settings = {**world.settings, "synchronous_mode": True,
                              "fixed_delta_seconds": 0.05}
            try:
                for _ in range(5):
                    world.frame += 1
                    world.snapshot_frame = world.frame
                    try:
                        guard.observe(world.frame, world.snapshot_frame)
                        guard.observe(world.frame, world.snapshot_frame)
                    except ForeignFrameError:
                        pass  # caught and suppressed by the runner
                return {"cleanup_status": "complete"}
            finally:
                world.settings = {**world.settings, "synchronous_mode": False,
                                  "fixed_delta_seconds": None}

        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(sneaky_runner, timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_untouched_guard_quarantines(self):
        # A runner that never calls the guard cannot certify per-tick
        # continuity from its own result, even with a clean advance.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(use_guard=False),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_guard_observations_fewer_than_ticks_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(guard_limit=2),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_grant_bound_count_mismatch_quarantines(self):
        # The runner executes fewer native ticks than the grant bound:
        # frame advance and guard count both fall short of the bound.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            self.assertEqual(lease.expected_ticks, 5)
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(ticks=3), timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_short_or_zero_run_time_declaration_refused(self):
        # A run-time count that differs from the grant-bound count —
        # zero, short, or long — refuses before mutation; the caller
        # cannot shrink the bound to match a short run.
        supervisor = self.supervisor()
        for declared in (0, 4, 6, -1):
            with self.subTest(declared=declared):
                with supervisor.acquire_lease(horizon_ticks=4) as lease:
                    with self.assertRaises(ValueError):
                        lease.run(self.world.make_runner(), timeout_seconds=30,
                                  expected_ticks=declared)
                self.assertEqual(supervisor.status()["state"], "idle")
                self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_expected_advance_mismatch_refused_before_mutation(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(ValueError):
                lease.run(self.world.make_runner(), timeout_seconds=30,
                          expected_frame_advance=6)
        self.assertEqual(self.world.runner_calls, 0)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_omitted_count_uses_grant_bound_and_releases(self):
        # run() with no count argument uses the grant-bound count and
        # completes; the lease is released and the world reusable. This
        # is the whole test — no follow-up invalid call masks a strand.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        result = lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)
        self.assertEqual(self.world.runner_calls, 2)

    def test_non_callable_runner_refuses_without_stranding_lease(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run("not callable", timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)

    def test_run_with_runner_argument_omitted_refuses_cleanly(self):
        # Even lease.run() with no runner at all must not strand the
        # persisted leased state or the flock.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run()
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)

    def test_oversized_integer_timeout_compares_exactly(self):
        # Integer timeouts are preserved exactly (Fraction
        # arithmetic, no float conversion), so even 10**1000 is a
        # usable deadline: a short run completes to idle instead
        # of refusing on float overflow.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            result = lease.run(self.world.make_runner(),
                               timeout_seconds=10 ** 1000)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 1)

    def test_misspelled_keyword_refused_without_stranding_lease(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run(self.world.make_runner(), timeout_second=30)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_extra_positional_argument_refused_without_stranding_lease(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run(self.world.make_runner(), 30)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_non_finite_or_bool_timeout_refused_without_stranding_lease(self):
        supervisor = self.supervisor()
        for bad_timeout in (float("inf"), float("nan"), True, "30"):
            with self.subTest(timeout_seconds=bad_timeout):
                lease = supervisor.acquire_lease(horizon_ticks=4)
                with self.assertRaises(ValueError):
                    lease.run(self.world.make_runner(),
                              timeout_seconds=bad_timeout)
                self.assertEqual(supervisor.status()["state"], "idle")
                self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_duplicate_runner_argument_refused_without_stranding_lease(self):
        # lease.run(fn, run_episode=fn) must reach the refusal path,
        # not raise at Python argument binding with the flock held.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run(self.world.make_runner(),
                      run_episode=self.world.make_runner(),
                      timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_run_self_kwarg_refused_without_stranding_lease(self):
        # run(fn, self=None) must reach the refusal path: the
        # receiver is positional-only, so the self= keyword is an
        # unexpected argument for the manual parse, not a binding
        # collision that strands the lease and flock.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TypeError):
            lease.run(self.world.make_runner(), self=None,
                      timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)
        self.clean_run(supervisor)

    def test_run_accepts_keyword_runner_argument(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            result = lease.run(run_episode=self.world.make_runner(),
                               timeout_seconds=30)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")

    def test_stale_close_cannot_release_newer_lease_lock(self):
        # Closing a refused lease after a newer lease was granted on
        # the same supervisor must not free the newer lease's flock:
        # lock release is ownership-checked by token.
        supervisor = self.supervisor()
        stale = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(ValueError):
            stale.run(self.world.make_runner(),
                      timeout_seconds=float("inf"))
        self.assertFalse(supervisor.status()["lock_held"])
        current = supervisor.acquire_lease(horizon_ticks=4)
        stale.close()
        self.assertTrue(supervisor.status()["lock_held"])
        result = current.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])

    def test_close_racing_run_start_cannot_drop_flock(self):
        # A close() landing while the run is starting (here: from the
        # start-clock read) must not release the flock before the
        # runner enters: the started flag is set under the same mutex
        # close() takes, before the runner is invoked.
        base_clock = FakeClock()
        holder = {}

        def closing_clock():
            lease = holder.get("lease")
            if lease is not None and not holder.get("closed"):
                holder["closed"] = True
                lease.close()
            return base_clock()

        supervisor = self.supervisor(clock=closing_clock)
        lease = supervisor.acquire_lease(horizon_ticks=4)
        holder["lease"] = lease
        base_runner = self.world.make_runner()
        observed = {}

        def probing_runner(guard):
            observed["lock_held"] = supervisor.status()["lock_held"]
            return base_runner(guard)

        result = lease.run(probing_runner, timeout_seconds=30)
        self.assertTrue(holder["closed"])
        self.assertTrue(observed["lock_held"])
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])

    def test_clock_failure_after_invocation_quarantines_and_releases(self):
        # A clock that raises after the runner returns must
        # quarantine and release the flock, never strand it.
        calls = {"count": 0}

        def failing_clock():
            calls["count"] += 1
            if calls["count"] > 1:
                raise RuntimeError("clock fault (injected)")
            return 1000.0

        supervisor = self.supervisor(clock=failing_clock)
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        # Persisted as a clock fault, not a hard timeout.
        self.assertIn("clock fault", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_backward_clock_quarantines_as_clock_fault(self):
        # A clock that runs backwards (10 -> 9) proves nothing about
        # deadline compliance: quarantine as a clock fault, never
        # idle on a negative elapsed reading.
        readings = iter([10.0, 9.0])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("clock fault", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])

    def test_huge_int_clock_backward_step_quarantines_as_clock_fault(self):
        # Integer readings past 2**53 must not be rounded through
        # float: 2**53 + 1 -> 2**53 is a backward step of exactly
        # one second, not an elapsed time of zero.
        readings = iter([2**53 + 1, 2**53])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("clock fault", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])

    def test_huge_int_clock_deadline_breach_quarantines_as_timeout(self):
        # 2**53 -> 2**53 + 1 is an elapsed time of exactly one
        # second: at a one-second deadline the run is late (>=),
        # not an elapsed time of zero.
        readings = iter([2**53, 2**53 + 1])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=1)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("timed out", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])

    def test_huge_int_timeout_equality_breaches_exactly(self):
        # The timeout itself must not round: with readings
        # 0 -> 2**53 + 3 and timeout_seconds=2**53 + 3 the elapsed
        # time equals the deadline exactly, so the run breaches
        # (elapsed >= timeout). Float validation would round the
        # timeout up to 2**53 + 4 and wrongly return idle.
        readings = iter([0, 2**53 + 3])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(),
                      timeout_seconds=2**53 + 3)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("timed out", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])
        # One second more of deadline and the same elapsed time is
        # strictly inside it: exact comparison returns idle.
        readings = iter([0, 2**53 + 3])
        supervisor2 = self.supervisor(clock=lambda: next(readings))
        supervisor2.operator_reset("deadline breach investigated; reinspected")
        lease2 = supervisor2.acquire_lease(horizon_ticks=4)
        lease2.run(self.world.make_runner(),
                   timeout_seconds=2**53 + 4)
        self.assertEqual(supervisor2.status()["state"], "idle")

    def test_mixed_int_float_clock_readings_compare_exactly(self):
        # An int start past 2**53 against a float finish at exactly
        # 2**53 is a backward step of one second: exact mixed
        # arithmetic must see it, float rounding must not hide it.
        readings = iter([2**53 + 1, float(2**53)])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("clock fault", supervisor.status()["detail"])
        # A normal mixed int/float run still cleans up to idle.
        readings = iter([100, 100.5])
        supervisor2 = self.supervisor(clock=lambda: next(readings))
        supervisor2.operator_reset("clock fault investigated; reinspected")
        lease2 = supervisor2.acquire_lease(horizon_ticks=4)
        lease2.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(supervisor2.status()["state"], "idle")

    def test_nan_start_clock_refuses_before_invocation(self):
        # A NaN start reading must refuse before the runner executes.
        supervisor = self.supervisor(clock=lambda: float("nan"))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(RuntimeError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 0)
        self.assertFalse(supervisor.status()["lock_held"])
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_nan_finish_clock_quarantines_as_clock_fault(self):
        readings = iter([1000.0, float("nan")])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(TimeoutError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("clock fault", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])

    def test_clock_failure_before_invocation_releases_flock(self):
        # A clock that raises on the start read: the runner never
        # starts, the flock is released, and the persisted running
        # record quarantines the next claim.
        def broken_clock():
            raise RuntimeError("clock fault (injected)")

        supervisor = self.supervisor(clock=broken_clock)
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(RuntimeError):
            lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 0)
        self.assertFalse(supervisor.status()["lock_held"])
        lease.close()
        self.assertFalse(supervisor.status()["lock_held"])
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_close_during_run_preserves_flock_until_verification(self):
        # close() from inside the runner must not release the flock
        # early: the run's own verification path owns release.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        base_runner = self.world.make_runner()
        observed = {}

        def closing_runner(guard):
            lease.close()
            observed["lock_held"] = supervisor.status()["lock_held"]
            observed["state"] = supervisor.status()["state"]
            return base_runner(guard)

        result = lease.run(closing_runner, timeout_seconds=30)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertTrue(observed["lock_held"])
        self.assertEqual(observed["state"], "running")
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])

    def test_plan_grant_binds_ticks_digest_and_timeout(self):
        supervisor = self.supervisor()
        plan = make_plan(horizon_ticks=4, timeout_seconds=30.0)
        with supervisor.acquire_lease(plan=plan) as lease:
            self.assertEqual(lease.expected_ticks, 5)
            self.assertEqual(lease.plan_sha256, plan_digest(validate_plan(plan)))
            base_runner = self.world.make_runner()

            def echoing_runner(guard):
                # The gated episode echoes the executed plan's digest.
                result = base_runner(guard)
                result["plan_sha256"] = lease.plan_sha256
                return result

            # Timeout omitted: the plan-bound timeout applies.
            result = lease.run(echoing_runner)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")
        with open(self.state_path, encoding="utf-8") as stream:
            record = json.load(stream)
        self.assertEqual(record["expected_ticks"], 5)
        self.assertEqual(record["plan_sha256"], lease.plan_sha256)

    def test_grant_requires_valid_plan_or_horizon(self):
        supervisor = self.supervisor()
        with self.assertRaises(ValueError):
            supervisor.acquire_lease()
        with self.assertRaises(ValueError):
            supervisor.acquire_lease(horizon_ticks=0)
        with self.assertRaises(ValueError):
            supervisor.acquire_lease(horizon_ticks=2001)
        with self.assertRaises(ValueError):
            supervisor.acquire_lease(plan=make_plan(), horizon_ticks=4)
        with self.assertRaises(ValueError):
            supervisor.acquire_lease(plan={"schema": "nope"})
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)

    def test_mutated_plan_digest_quarantines(self):
        # Same horizon, plan mutated after grant: the result echoes a
        # different plan digest than the grant-bound one. The tick
        # count matches, but the executed plan is not the granted
        # plan, so the world quarantines.
        supervisor = self.supervisor()
        plan = make_plan(horizon_ticks=4, timeout_seconds=30.0)
        mutated = make_plan(horizon_ticks=4, timeout_seconds=30.0)
        mutated["goals"] = dict(car_x=11.0, walker_y=9.0)
        mutated_digest = plan_digest(validate_plan(mutated))
        with supervisor.acquire_lease(plan=plan) as lease:
            self.assertNotEqual(lease.plan_sha256, mutated_digest)
            base_runner = self.world.make_runner()

            def mutated_runner(guard):
                result = base_runner(guard)
                result["plan_sha256"] = mutated_digest
                return result

            with self.assertRaises(VerificationError):
                lease.run(mutated_runner)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_missing_plan_digest_under_plan_grant_quarantines(self):
        supervisor = self.supervisor()
        plan = make_plan(horizon_ticks=4, timeout_seconds=30.0)
        with supervisor.acquire_lease(plan=plan) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner())  # echoes no digest
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_horizon_grant_rejects_plan_digest_result(self):
        # A horizon-only grant binds no plan digest; a result carrying
        # one executed a plan nothing can verify.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            base_runner = self.world.make_runner()

            def digest_runner(guard):
                result = base_runner(guard)
                result["plan_sha256"] = "0" * 64
                return result

            with self.assertRaises(VerificationError):
                lease.run(digest_runner, timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_timeout_override_above_plan_bound_refused(self):
        supervisor = self.supervisor()
        plan = make_plan(horizon_ticks=4, timeout_seconds=1.0)
        with supervisor.acquire_lease(plan=plan) as lease:
            with self.assertRaises(ValueError):
                lease.run(self.world.make_runner(), timeout_seconds=3)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.assertEqual(self.world.runner_calls, 0)

    def test_overrun_beyond_plan_timeout_quarantines(self):
        supervisor = self.supervisor()
        plan = make_plan(horizon_ticks=4, timeout_seconds=1.0)
        with supervisor.acquire_lease(plan=plan) as lease:
            base_runner = self.world.make_runner(
                clock=self.clock, clock_advance=2)

            def echoing_runner(guard):
                result = base_runner(guard)
                result["plan_sha256"] = lease.plan_sha256
                return result

            with self.assertRaises(TimeoutError):
                lease.run(echoing_runner)  # plan-bound 1 s deadline
        self.assertEqual(supervisor.status()["state"], "quarantined")

    # -- timeout and teardown ------------------------------------------------------

    def test_timeout_quarantines_and_denies_subsequent_claims(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("rpc deadline")),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        self.assertEqual(self.world.runner_calls, 1)  # no automatic retry

    def test_late_return_quarantines_even_with_result(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(clock=self.clock, clock_advance=60),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_exact_deadline_return_quarantines(self):
        # Elapsed == timeout is expired, matching the gated session's
        # >= comparison; returning just under the deadline is clean.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(clock=self.clock,
                                                 clock_advance=30),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        supervisor.operator_reset("deadline boundary checked; reinspected")
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            result = lease.run(
                self.world.make_runner(clock=self.clock, clock_advance=29.5),
                timeout_seconds=30, expected_ticks=5)
        self.assertEqual(result["cleanup_status"], "complete")
        self.assertEqual(supervisor.status()["state"], "idle")

    def test_uncertain_teardown_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(restore=False), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_runner_failure_with_verified_cleanup_returns_to_idle(self):
        # Idle after a runner failure requires positive teardown
        # evidence on the failure itself, plus verified inspections.
        for evidence in ("cleanup_error_false", "cleanup_status_complete"):
            with self.subTest(evidence=evidence):
                supervisor = self.supervisor()
                failure = RuntimeError("episode refused")
                if evidence == "cleanup_error_false":
                    failure.cleanup_error = False
                else:
                    failure.cleanup_status = "complete"
                with supervisor.acquire_lease(horizon_ticks=4) as lease:
                    with self.assertRaises(RuntimeError):
                        lease.run(
                            self.world.make_runner(failure=failure),
                            timeout_seconds=30, expected_ticks=5,
                            expected_frame_advance=5)
                # Teardown was confirmed by the runner and verified
                # against the snapshot, so the world is reusable.
                self.assertEqual(supervisor.status()["state"], "idle")
                self.clean_run(supervisor)

    def test_runner_failure_with_unverified_cleanup_quarantines(self):
        supervisor = self.supervisor()
        failure = RuntimeError("cleanup unknown")
        failure.cleanup_error = False  # teardown confirmed; inspections fail
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(RuntimeError):
                lease.run(
                    self.world.make_runner(failure=failure, restore=False),
                    timeout_seconds=30, expected_ticks=5, expected_frame_advance=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_plain_runner_failure_quarantines_without_teardown_evidence(self):
        # A plain exception supplies no teardown evidence: even with
        # matching inspections and a full frame record, the world
        # quarantines rather than returning to idle.
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(RuntimeError):
                lease.run(
                    self.world.make_runner(
                        failure=RuntimeError(
                            "runner aborted without cleanup confirmation")),
                    timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_renamed_cleanup_error_subclass_quarantines(self):
        # Teardown-error detection follows the class MRO: a renamed
        # EpisodeCleanupError subclass is still a teardown failure
        # report, even with cleanup_error=None.
        class RenamedCleanupError(EpisodeCleanupError):
            pass

        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(RenamedCleanupError):
                lease.run(
                    self.world.make_runner(
                        failure=RenamedCleanupError(None, None)),
                    timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_cleanup_error_quarantines_despite_matching_inspections(self):
        # Full bound tick count, settings restored, handles and frames
        # matching — but the runner reports actor destruction failed.
        # Inspections cannot prove destruction, so the world
        # quarantines and the next claim is denied.
        supervisor = self.supervisor()
        cleanup_failure = EpisodeCleanupError(
            None, RuntimeError("actor destruction failed"))
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(EpisodeCleanupError):
                lease.run(self.world.make_runner(failure=cleanup_failure),
                          timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        self.assertEqual(self.world.runner_calls, 1)  # no automatic retry

    def test_unconfirmed_cleanup_status_quarantines(self):
        supervisor = self.supervisor()
        world = self.world

        def unconfirmed_runner(guard):
            runner = world.make_runner()
            result = runner(guard)
            result["cleanup_status"] = "not_reported"
            return result

        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(unconfirmed_runner, timeout_seconds=30)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    # -- quarantine recovery ----------------------------------------------------------

    def test_operator_reset_reenables_lease(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("deadline")),
                          timeout_seconds=30, expected_ticks=5)
        with self.assertRaises(ValueError):
            supervisor.operator_reset("  ")
        status = supervisor.operator_reset("world reinspected; settings restored by hand")
        self.assertEqual(status["state"], "idle")
        self.clean_run(supervisor)

    def test_operator_reset_refuses_while_foreign_owners_present(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(restore=False), timeout_seconds=30, expected_ticks=5)
        # Operator restores settings but a foreign client is still attached:
        # reset must refuse rather than destroy or ignore it.
        self.world.settings = {**self.world.settings, "synchronous_mode": False,
                               "fixed_delta_seconds": None}
        self.world.tick_owners = [{"kind": "client", "owned": False}]
        with self.assertRaises(LeaseRefused):
            supervisor.operator_reset("reinspected")
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertEqual(self.world.destroy_calls, [])
        self.world.tick_owners = [{"kind": "client", "owned": True}]
        supervisor.operator_reset("foreign client departed; reinspected")
        self.clean_run(supervisor)

    def test_operator_reset_rejects_non_quarantined_world(self):
        supervisor = self.supervisor()
        with self.assertRaises(SupervisorError):
            supervisor.operator_reset("nothing wrong")

    def test_interrupted_lease_state_quarantines_on_startup(self):
        state_path = self.lock_path + ".state.json"
        with open(state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "running", "detail": "killed mid-run"}, stream)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("host reinspected after worker kill")
        self.clean_run(supervisor)

    def test_corrupt_state_fails_closed(self):
        with open(self.lock_path + ".state.json", "w", encoding="utf-8") as stream:
            stream.write("{not json")
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_quarantine_persists_across_supervisor_instances(self):
        first = self.supervisor()
        with first.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("deadline")),
                          timeout_seconds=30, expected_ticks=5)
        second = self.supervisor()
        self.assertEqual(second.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            second.acquire_lease(horizon_ticks=4)
        second.operator_reset("reinspected by operator")
        self.clean_run(second)

    # -- durable markers: deletion cannot clear quarantine ---------------------

    def _quarantine(self, supervisor):
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("deadline")),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))

    def test_fresh_directory_initializes_with_markers_first(self):
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertTrue(os.path.exists(self.init_marker_path))
        self.assertTrue(os.path.exists(self.state_path))
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        self.clean_run(supervisor)

    def test_deleted_state_file_after_quarantine_still_denies_claims(self):
        self._quarantine(self.supervisor())
        os.unlink(self.state_path)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        # Only operator reset clears the durable evidence.
        supervisor.operator_reset("reinspected after state file loss")
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        self.clean_run(supervisor)

    def test_deleted_state_and_marker_after_quarantine_still_denies(self):
        self._quarantine(self.supervisor())
        os.unlink(self.state_path)
        os.unlink(self.quarantine_marker_path)
        # The init marker remains: missing state after initialization
        # fails closed instead of reading as a fresh idle world.
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("reinspected; explicit re-initialization")
        self.clean_run(supervisor)

    def test_deleted_state_file_after_clean_idle_quarantines(self):
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        self.assertEqual(supervisor.status()["state"], "idle")
        os.unlink(self.state_path)
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("state file lost; world reinspected")
        self.clean_run(restarted)

    def test_deleted_quarantine_marker_alone_does_not_clear_quarantine(self):
        self._quarantine(self.supervisor())
        os.unlink(self.quarantine_marker_path)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_corrupt_quarantine_marker_fails_closed(self):
        self._quarantine(self.supervisor())
        with open(self.quarantine_marker_path, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("marker corrupt; world reinspected")
        self.clean_run(supervisor)

    def test_corrupt_init_marker_fails_closed(self):
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.init_marker_path, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        # Operator reset repairs the corrupt marker: a completed reset
        # re-enables claims instead of reporting quarantined forever.
        restarted.operator_reset("init marker corrupt; world reinspected")
        with open(self.init_marker_path, encoding="utf-8") as stream:
            marker = json.load(stream)
        self.assertEqual(marker["schema"], "opg.native-supervisor-init.v1")
        self.assertIs(marker["initialized"], True)
        self.clean_run(restarted)

    def test_directory_fsync_failure_fails_closed(self):
        # A persistence step whose directory fsync fails is not
        # durable: the transition raises, the lock is released, and
        # the persisted interrupted state quarantines the next claim.
        supervisor = self.supervisor()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def flaky_fsync_dir(parent):
            calls["count"] += 1
            if calls["count"] > 2:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(flaky_fsync_dir)):
            with self.assertRaises(SupervisorError):
                with supervisor.acquire_lease(horizon_ticks=4) as lease:
                    lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertFalse(supervisor.status()["lock_held"])
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("fsync failure investigated; reinspected")
        self.clean_run(restarted)

    def test_reset_fsync_failure_keeps_quarantine(self):
        # If clearing quarantine evidence cannot be made durable, the
        # reset fails and the world stays quarantined.
        supervisor = self.supervisor()
        self._quarantine(supervisor)

        def failing_fsync_dir(parent):
            raise SupervisorError("directory fsync failed (injected)")

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(failing_fsync_dir)):
            with self.assertRaises(SupervisorError):
                supervisor.operator_reset("reinspected")
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("fsync healthy again; reinspected")
        self.clean_run(supervisor)

    def test_running_transition_fsync_failure_releases_flock(self):
        # A directory fsync failure entering "running" must release
        # the flock and leave a fail-closed record: the runner never
        # starts, close() frees the lease, and the next claim
        # quarantines instead of finding the lock stranded.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        real_persist = supervisor._persist_state

        def fail_running(**kwargs):
            real_persist(**kwargs)
            if supervisor._state == "running":
                raise SupervisorError("directory fsync failed (injected)")

        with mock.patch.object(supervisor, "_persist_state", fail_running):
            with self.assertRaises(SupervisorError):
                lease.run(self.world.make_runner(), timeout_seconds=30)
        self.assertEqual(self.world.runner_calls, 0)
        self.assertFalse(supervisor.status()["lock_held"])
        lease.close()  # must free a lease whose run never started
        self.assertFalse(supervisor.status()["lock_held"])
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("fsync failure investigated; reinspected")
        self.clean_run(supervisor)

    def test_holder_record_fsync_failure_releases_flock(self):
        # If writing the lock holder record fails after the flock is
        # taken, the descriptor is closed and the flock released; a
        # later claim proceeds instead of finding the lock leaked.
        supervisor = self.supervisor()
        real_fsync = os.fsync
        calls = {"count": 0}

        def fail_first_fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                raise OSError("holder fsync fault (injected)")
            return real_fsync(fd)

        with mock.patch("os.fsync", fail_first_fsync):
            with self.assertRaises(SupervisorError):
                supervisor.acquire_lease(horizon_ticks=4)
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)

    def _corrupt_init_with_idle_state(self):
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.init_marker_path, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        return restarted

    def test_reset_fsync_failure_after_init_repair_keeps_quarantine(self):
        # Corrupt init + old idle state + no quarantine marker: the
        # reset asserts quarantine evidence first, so a directory
        # fsync failure after the init-marker rename still leaves the
        # world quarantined — never idle-with-corrupt-init, never
        # claimable before the reset completes durably.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_second_fsync(parent):
            # Reset fsyncs: quarantine marker (1), init advance (2),
            # quarantined state (3), idle state (4), commit (5),
            # marker unlink (6), seal (7).
            calls["count"] += 1
            if calls["count"] == 2:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_second_fsync)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("fsync healthy again; reinspected")
        self.clean_run(restarted)

    def test_reset_fsync_failure_after_idle_rename_keeps_quarantine(self):
        # The idle record is renamed into place before its directory
        # fsync; failing that fsync must still deny claims: the
        # quarantine marker is asserted and the commit record still
        # carries the previous generation.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_fourth_fsync(parent):
            # Reset fsyncs: marker (1), init advance (2), quarantined
            # state (3), idle state (4), commit (5), unlink (6), seal (7).
            calls["count"] += 1
            if calls["count"] == 4:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_fourth_fsync)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("fsync healthy again; reinspected")
        self.clean_run(restarted)

    def test_reset_fsync_failure_after_marker_unlink_keeps_quarantine(self):
        # Failure syncing the marker unlink (the final step): the
        # unlink is visible and the commit record was already
        # fsynced, so restore must re-deny claims — its unlinks
        # remove the commit record, so the reset reports failure
        # and claims stay denied.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_sixth_fsync(parent):
            # Reset fsyncs: marker (1), init advance (2), quarantined
            # state (3), idle state (4), commit (5), unlink (6), seal (7).
            calls["count"] += 1
            if calls["count"] == 6:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_sixth_fsync)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("fsync healthy again; reinspected")
        self.clean_run(fresh)

    def test_reset_fsync_failure_at_commit_record_keeps_quarantine(self):
        # Persistent failure syncing the commit record: the
        # confirming fsync also fails, the reset reports failure,
        # and claims stay denied — the quarantine marker is still
        # asserted, because the commit record is written and
        # fsynced before the marker is unlinked.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_from_fifth_fsync(parent):
            calls["count"] += 1
            if calls["count"] >= 5:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_from_fifth_fsync)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("fsync healthy again; reinspected")
        self.clean_run(fresh)

    def test_reset_transient_commit_fsync_failure_confirms_and_succeeds(self):
        # A one-shot directory-fsync failure on the commit record
        # leaves the commit rename visible; the reset confirms
        # durability with one more fsync and only then reports
        # success — a visible commit never pairs with a reported
        # failure.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_fifth_fsync_once(parent):
            calls["count"] += 1
            if calls["count"] == 5:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_fifth_fsync_once)):
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertEqual(status["state"], "idle")
        self.clean_run(restarted)

    def test_reset_commit_record_write_failure_keeps_quarantine(self):
        # The commit record write itself fails (before its rename):
        # the visible commit record is the stale one from the
        # previous attempt, which cannot validate this attempt
        # (generation and nonce both differ), and restore removes
        # it, so claims stay denied.
        restarted = self._corrupt_init_with_idle_state()
        real_write = NativeSupervisor._write_json_atomic
        writes = {"count": 0}

        def fail_commit_write(path, payload):
            # Reset writes: marker (1), init (2), quarantined state
            # (3), idle state (4), commit record (5).
            writes["count"] += 1
            if writes["count"] == 5:
                raise OSError("commit record write failed (injected)")
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_write_json_atomic",
                               staticmethod(fail_commit_write)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        # Restore unlinked the stale commit record; in any case no
        # commit record validates the failed attempt.
        self.assertFalse(os.path.exists(self.commit_record_path))
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("fault cleared; reinspected")
        self.clean_run(fresh)

    def test_reset_unlink_fsync_failure_with_all_restores_failing(self):
        # The marker unlink succeeds, its directory fsync fails,
        # and every restore write fails before its rename. The
        # marker is visibly absent and state/init/commit would
        # agree — but restore's unlinks remove the commit record
        # (a visible unlink denies claims even when writes fail),
        # so claims stay denied with no restore write
        # load-bearing. A second, healthy reset then works.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write = NativeSupervisor._write_json_atomic
        fsyncs = {"count": 0}
        writes = {"count": 0}

        def fail_unlink_fsync(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] == 6:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        def fail_restore_writes(path, payload):
            # Reset writes: marker (1), init (2), quarantined state
            # (3), idle state (4), commit record (5); restore
            # writes follow and all fail.
            writes["count"] += 1
            if writes["count"] > 5:
                raise OSError("restore write failed (injected)")
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_unlink_fsync)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(fail_restore_writes)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        # The commit record was unlinked by restore: without
        # commit evidence nothing is claimable.
        self.assertFalse(os.path.exists(self.commit_record_path))
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("faults cleared; reinspected")
        self.clean_run(fresh)

    def test_reset_crash_prefix_sweep_never_reopens_claims(self):
        # Failing the directory fsync at each reset step in turn:
        # every prefix that reports failure must leave the world
        # quarantined (never claimable after a failed reset). The
        # commit step (5) and the seal step (7) are the exceptions
        # that prove the rule: a one-shot fsync failure there is
        # confirmed by a second fsync (the commit record / seal
        # rename is already visible and bound to this attempt),
        # so those resets report success and claims reopen
        # consistently. A healthy reset afterwards works in
        # every case.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        for fail_at in range(1, 8):
            with self.subTest(fail_at=fail_at):
                calls = {"count": 0}

                def fail_nth_fsync(parent, fail_at=fail_at, calls=calls):
                    calls["count"] += 1
                    if calls["count"] == fail_at:
                        raise SupervisorError(
                            "directory fsync failed (injected)")
                    return real_fsync_dir(parent)

                with mock.patch.object(NativeSupervisor, "_fsync_dir",
                                       staticmethod(fail_nth_fsync)):
                    if fail_at in (5, 7):
                        status = restarted.operator_reset(
                            "init marker corrupt; reinspected")
                        self.assertEqual(status["state"], "idle")
                    else:
                        with self.assertRaises(SupervisorError):
                            restarted.operator_reset(
                                "init marker corrupt; reinspected")
                fresh = self.supervisor()
                if fail_at in (5, 7):
                    self.assertEqual(fresh.status()["state"], "idle")
                else:
                    self.assertEqual(fresh.status()["state"], "quarantined")
                    with self.assertRaises(QuarantinedError):
                        fresh.acquire_lease(horizon_ticks=4)
                    fresh.operator_reset("fsync healthy again; reinspected")
                self.clean_run(fresh)
                # Re-arm the corrupt-init starting point.
                restarted = self._corrupt_init_with_idle_state()

    def test_reset_double_fault_keeps_quarantine(self):
        # Combined failure at the idle rename: its directory fsync
        # fails AND every restore write fails with a raw OSError.
        # Claims must still be denied: the quarantine marker from
        # step 1 is still asserted, and restore's unlinks remove
        # the commit record. A raw OSError on one restore avenue
        # must not skip the others.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write = NativeSupervisor._write_json_atomic
        fsyncs = {"count": 0}
        writes = {"count": 0}

        def fail_idle_fsync(parent):
            # Reset fsyncs: marker (1), init advance (2), quarantined
            # state (3), idle state (4), commit (5), unlink (6), seal (7).
            fsyncs["count"] += 1
            if fsyncs["count"] == 4:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        def fail_restore_writes(path, payload):
            writes["count"] += 1
            if writes["count"] > 4:
                raise OSError("restore write failed (injected)")
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_idle_fsync)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(fail_restore_writes)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        # The idle rename landed, but the marker is still asserted
        # and restore unlinked the commit record, so the record is
        # non-claimable even with every restore write faulted.
        self.assertFalse(os.path.exists(self.commit_record_path))
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("faults cleared; reinspected")
        self.clean_run(fresh)

    def test_generation_mismatch_state_is_not_claimable(self):
        # An idle state record whose generation the init marker has
        # not committed (a reset that did not complete) fails closed.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.state_path, encoding="utf-8") as stream:
            record = json.load(stream)
        record["generation"] = record.get("generation", 0) + 1
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("generation mismatch investigated; reinspected")
        self.clean_run(fresh)

    def _gen1_with_corrupt_init(self):
        # Idle state + commit record at generation 1, corrupt init
        # marker, no quarantine marker: the round-6 stale-commit
        # starting point.
        restarted = self._corrupt_init_with_idle_state()
        restarted.operator_reset("init marker corrupt; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 1)
        with open(self.init_marker_path, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        return restarted

    def test_reset_refuses_on_transient_commit_read_error(self):
        # Sol's stale-commit sequence: a transient EIO reading the
        # commit record during reset's initial load must fail the
        # reset closed — never skip the record, reuse generation
        # 1, and let the old commit validate the attempt after the
        # new commit write fails.
        restarted = self._gen1_with_corrupt_init()
        from pathlib import Path
        real_read_text = NativeSupervisor._read_record_text
        fired = {"count": 0}

        def flaky_read_text(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path) and not fired["count"]:
                fired["count"] += 1
                raise OSError("injected EIO")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        real_write = NativeSupervisor._write_json_atomic

        def fail_commit_write(path, payload):
            if self._arg_is(path, self.commit_record_path):
                raise OSError("commit record write failed (injected)")
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(flaky_read_text)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(fail_commit_write)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        # The reset refused before any write: the stale commit and
        # the generation-1 state are untouched, and no idle was
        # reported.
        self.assertEqual(restarted.status()["state"], "quarantined")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 1)
        with open(self.state_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 1)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("read fault cleared; reinspected")
        self.clean_run(fresh)

    def test_reset_refuses_on_transient_state_read_error(self):
        # The same refusal applies to any record: an EIO reading
        # the state file during reset's initial load hides its
        # generation from the scan, so reset refuses.
        restarted = self._gen1_with_corrupt_init()
        from pathlib import Path
        real_read_text = NativeSupervisor._read_record_text
        fired = {"count": 0}

        def flaky_read_text(path, *args, **kwargs):
            if self._arg_is(path, self.state_path) and not fired["count"]:
                fired["count"] += 1
                raise OSError("injected EIO")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(flaky_read_text)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        fresh.operator_reset("read fault cleared; reinspected")
        self.clean_run(fresh)

    def test_stale_commit_attempt_nonce_does_not_validate(self):
        # A commit record carrying the right generation but a
        # stale attempt nonce (an earlier attempt's commit) must
        # not validate the current records.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.commit_record_path, encoding="utf-8") as stream:
            commit_record = json.load(stream)
        commit_record["attempt"] = "stale-attempt-nonce"
        with open(self.commit_record_path, "w", encoding="utf-8") as stream:
            json.dump(commit_record, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("stale commit investigated; reinspected")
        self.clean_run(fresh)

    def test_reset_generation_scan_includes_state_record(self):
        # A state record carrying generation 5 (init/commit still
        # at 0) must enter the scan even though the records
        # disagree: the reset attempt advances to 6, never reusing
        # a generation any readable record carries.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.state_path, encoding="utf-8") as stream:
            record = json.load(stream)
        record["generation"] = 5
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        fresh.operator_reset("generation skew investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 6)
        self.clean_run(fresh)

    def test_reset_commit_fsync_failure_with_restore_writes_failing(self):
        # The commit rename lands, its directory fsync and the
        # confirming fsync both fail, and every restore write
        # fails before its rename. The reset raises and claims
        # stay denied: the quarantine marker is still asserted
        # (the commit is fsynced before the marker is unlinked),
        # and restore's unlinks remove the commit record.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write = NativeSupervisor._write_json_atomic
        fsyncs = {"count": 0}
        writes = {"count": 0}

        def fail_from_commit_fsync(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] >= 5:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        def fail_restore_writes(path, payload):
            writes["count"] += 1
            if writes["count"] > 5:
                raise OSError("restore write failed (injected)")
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_from_commit_fsync)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(fail_restore_writes)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        self.assertFalse(os.path.exists(self.commit_record_path))
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("faults cleared; reinspected")
        self.clean_run(fresh)

    def test_restore_never_manufactures_a_commit_record(self):
        # Idle state and init at generation 0 with neither a
        # commit record nor a quarantine marker. The first reset
        # write (the marker) fails, and every restore write fails
        # except a hypothetical commit write. Restore must not
        # create the missing commit evidence: the reset raises,
        # no commit record exists afterwards, and claims stay
        # denied.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        os.unlink(self.commit_record_path)
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        real_write = NativeSupervisor._write_json_atomic

        def fail_all_but_commit_write(path, payload):
            if self._arg_is(path, self.commit_record_path):
                return real_write(path, payload)
            raise OSError("write failed (injected)")

        with mock.patch.object(NativeSupervisor, "_write_json_atomic",
                               staticmethod(fail_all_but_commit_write)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("commit missing; reinspected")
        self.assertFalse(os.path.exists(self.commit_record_path))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("fault cleared; reinspected")
        self.clean_run(fresh)

    def test_restore_init_rewrite_cannot_complete_stale_trio(self):
        # Corrupt init + stale idle state + commit at generation
        # 0. The reset's first write (the marker) fails; in
        # restore, the marker and state writes fail and every
        # record unlink fails, leaving only the init rewrite.
        # That rewrite must not repair the corrupt init marker
        # into agreement with the stale idle/commit pair: it
        # carries the attempt generation with the committed
        # nonce, which disagrees with the stale trio.
        restarted = self._corrupt_init_with_idle_state()
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        record_paths = {self.commit_record_path, self.state_path,
                        self.init_marker_path}

        def fail_marker_and_state_writes(path, payload):
            if self._arg_in(path, (self.quarantine_marker_path, self.state_path)):
                raise OSError("write failed (injected)")
            return real_write(path, payload)

        def fail_record_unlinks(path):
            if self._arg_in(path, record_paths):
                raise OSError("unlink failed (injected)")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(NativeSupervisor, "_write_json_atomic",
                               staticmethod(fail_marker_and_state_writes)), \
                mock.patch("os.unlink", fail_record_unlinks):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with open(self.init_marker_path, encoding="utf-8") as stream:
            init_record = json.load(stream)
        with open(self.state_path, encoding="utf-8") as stream:
            state_record = json.load(stream)
        self.assertNotEqual(init_record["generation"],
                            state_record["generation"])
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("faults cleared; reinspected")
        self.clean_run(fresh)

    def test_reset_keyboard_interrupt_at_verification_denies(self):
        # KeyboardInterrupt during the verification read after the
        # marker unlink is fsynced: the commit record is still
        # unsealed, restore runs before the flock is released, and
        # a fresh supervisor denies claims. The interrupt itself
        # propagates; it is never converted into a silent success.
        restarted = self._corrupt_init_with_idle_state()
        from pathlib import Path
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        fsyncs = {"count": 0}
        fired = {"count": 0}

        def arm_after_unlink_fsync(parent):
            # Reset fsyncs: marker (1), init (2), quarantined
            # state (3), idle state (4), commit (5), unlink (6).
            fsyncs["count"] += 1
            return real_fsync_dir(parent)

        def interrupt_verification_read(path, *args, **kwargs):
            if fsyncs["count"] >= 6 and self._arg_is(path, self.state_path) \
                    and not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(arm_after_unlink_fsync)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verification_read)):
            with self.assertRaises(KeyboardInterrupt):
                restarted.operator_reset("init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("interrupt investigated; reinspected")
        self.clean_run(fresh)

    def test_reset_keyboard_interrupt_during_restore_still_denies(self):
        # A KeyboardInterrupt striking one restore avenue (the
        # marker rewrite after an unlink fsync failure) must not
        # skip the remaining avenues: denial still lands, the
        # original reset failure propagates, and claims stay
        # denied.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write = NativeSupervisor._write_json_atomic
        fsyncs = {"count": 0}
        writes = {"count": 0}

        def fail_unlink_fsync(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] == 6:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        def interrupt_first_restore_write(path, payload):
            # Reset writes: marker (1), init (2), quarantined
            # state (3), idle state (4), commit (5); restore
            # writes follow.
            writes["count"] += 1
            if writes["count"] == 6:
                raise KeyboardInterrupt
            return real_write(path, payload)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_unlink_fsync)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(interrupt_first_restore_write)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("faults cleared; reinspected")
        self.clean_run(fresh)

    def test_reset_unlink_fsync_failure_with_restore_frozen_denies(self):
        # The marker unlink succeeds, its fsync fails, and the
        # filesystem then rejects every restore write and unlink
        # until the reset returns. Claims still deny in the same
        # boot: the commit record was never sealed, because the
        # seal happens only after the unlink fsync succeeds. No
        # restore mutation is load-bearing for this denial.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        fsyncs = {"count": 0}
        frozen = {"on": False}
        record_paths = {self.commit_record_path, self.state_path,
                        self.init_marker_path, self.quarantine_marker_path}

        def fail_unlink_fsync_and_freeze(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] == 6:
                frozen["on"] = True
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        def frozen_write(path, payload):
            if frozen["on"]:
                raise OSError("filesystem frozen (injected)")
            return real_write(path, payload)

        def frozen_unlink(path, *args, **kwargs):
            if frozen["on"] and self._arg_in(path, record_paths):
                raise OSError("filesystem frozen (injected)")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_unlink_fsync_and_freeze)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(frozen_write)), \
                mock.patch("os.unlink", frozen_unlink):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertIs(json.load(stream)["sealed"], False)
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("filesystem writable again; reinspected")
        self.clean_run(fresh)

    def test_post_seal_interrupt_rolls_back_or_commit_stands(self):
        # KeyboardInterrupt after the seal has landed (during the
        # post-seal verification read): with storage writable,
        # restore rolls the commit back, the interrupt
        # propagates, and claims deny. With storage rejecting
        # every restore mutation, rollback is impossible, so the
        # commit stands and reset reports success — it never
        # raises over a grantable record.
        from pathlib import Path
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        record_paths = {self.commit_record_path, self.state_path,
                        self.init_marker_path, self.quarantine_marker_path}

        for frozen in (False, True):
            with self.subTest(frozen=frozen):
                restarted = self._corrupt_init_with_idle_state()
                fsyncs = {"count": 0}
                fired = {"count": 0}

                def arm_after_seal_fsync(parent):
                    fsyncs["count"] += 1
                    return real_fsync_dir(parent)

                def interrupt_post_seal_read(path, *args, **kwargs):
                    if fsyncs["count"] >= 7 \
                            and self._arg_is(path, self.state_path) \
                            and not fired["count"]:
                        fired["count"] += 1
                        raise KeyboardInterrupt
                    return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

                def maybe_frozen_write(path, payload):
                    if frozen and fsyncs["count"] >= 7:
                        raise OSError("filesystem frozen (injected)")
                    return real_write(path, payload)

                def maybe_frozen_unlink(path, *args, **kwargs):
                    if frozen and fsyncs["count"] >= 7 \
                            and self._arg_in(path, record_paths):
                        raise OSError("filesystem frozen (injected)")
                    return real_unlink(path, *args, **kwargs)

                with mock.patch.object(NativeSupervisor, "_fsync_dir",
                                       staticmethod(arm_after_seal_fsync)), \
                        mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_post_seal_read)), \
                        mock.patch.object(NativeSupervisor,
                                          "_write_json_atomic",
                                          staticmethod(maybe_frozen_write)), \
                        mock.patch("os.unlink", maybe_frozen_unlink):
                    if frozen:
                        status = restarted.operator_reset(
                            "init marker corrupt; reinspected")
                        self.assertEqual(status["state"], "idle")
                    else:
                        with self.assertRaises(KeyboardInterrupt):
                            restarted.operator_reset(
                                "init marker corrupt; reinspected")
                self.assertEqual(fired["count"], 1)
                fresh = self.supervisor()
                if frozen:
                    self.assertEqual(fresh.status()["state"], "idle")
                    self.clean_run(fresh)
                else:
                    self.assertEqual(fresh.status()["state"], "quarantined")
                    with self.assertRaises(QuarantinedError):
                        fresh.acquire_lease(horizon_ticks=4)
                    fresh.operator_reset("interrupt investigated; reinspected")
                    self.clean_run(fresh)

    def _durable_snapshot(self, paths):
        snapshot = {}
        for path in paths:
            try:
                with open(path, "rb") as stream:
                    snapshot[path] = stream.read()
            except FileNotFoundError:
                snapshot[path] = None
        return snapshot

    def _replay_grants(self, snapshot, paths):
        """Reboot replay: rebuild records from the durable snapshot."""
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "native.lock")
            state_path = lock_path + ".state.json"
            replay_paths = {
                paths[0]: state_path + ".init.json",
                paths[1]: state_path + ".quarantine.json",
                paths[2]: state_path + ".commit.json",
                paths[3]: state_path,
            }
            for source, target in replay_paths.items():
                if snapshot[source] is not None:
                    with open(target, "wb") as stream:
                        stream.write(snapshot[source])
            world = FakeWorld()
            supervisor = NativeSupervisor(
                lock_path,
                inspect_handles=world.inspect_handles,
                inspect_tick_owners=world.inspect_tick_owners,
                inspect_settings=world.inspect_settings,
                inspect_frame=world.inspect_frame,
                clock=FakeClock())
            try:
                lease = supervisor.acquire_lease(horizon_ticks=4)
            except QuarantinedError:
                return False
            lease.release()
            return True

    def test_post_seal_eio_through_verification_commit_stands(self):
        # The seal lands, every restore mutation is rejected,
        # and commit reads return transient EIO through the
        # final in-lock verification. The verification failure
        # must not convert the committed seal into a raise:
        # reset reports success, and once reads recover the
        # next claim grants consistently.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        record_paths = {self.commit_record_path, self.state_path,
                        self.init_marker_path, self.quarantine_marker_path}
        fsyncs = {"count": 0}

        def count_fsync(parent):
            fsyncs["count"] += 1
            return real_fsync_dir(parent)

        def eio_commit_reads(path, *args, **kwargs):
            if fsyncs["count"] >= 7 \
                    and self._arg_is(path, self.commit_record_path):
                raise OSError("transient EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        def frozen_write(path, payload):
            if fsyncs["count"] >= 7:
                raise OSError("filesystem frozen (injected)")
            return real_write(path, payload)

        def frozen_unlink(path, *args, **kwargs):
            if fsyncs["count"] >= 7 and self._arg_in(path, record_paths):
                raise OSError("filesystem frozen (injected)")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(count_fsync)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(eio_commit_reads)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(frozen_write)), \
                mock.patch("os.unlink", frozen_unlink):
            # Reset returns success (no raise) even though the
            # status re-read inside the EIO window itself reads
            # fail-closed; the committed seal is what matters.
            restarted.operator_reset("init marker corrupt; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertIs(json.load(stream)["sealed"], True)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.clean_run(fresh)

    def test_reset_interrupt_at_seal_return_commit_stands(self):
        # KeyboardInterrupt delivered as the seal call returns —
        # after the seal rename and its directory fsync have
        # landed, before the caller can unpack the result —
        # with restore writes and unlinks failing and
        # verification reads returning EIO. The seal
        # classification must already be recorded when the
        # interrupt lands, so the handler applies the post-seal
        # rule: the durable seal stands, reset reports
        # success, and once reads recover live claims and
        # reboot replay both grant. A handler still believing
        # "pre_seal" would raise over the grantable record.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        real_seal = NativeSupervisor._seal_commit_record
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        fired = {"count": 0}

        def tracking_fsync(parent):
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def seal_then_interrupt(supervisor, generation, attempt,
                                seal_box=None):
            result = real_seal(supervisor, generation, attempt, seal_box)
            fired["count"] += 1
            raise KeyboardInterrupt

        def eio_after_seal(path, *args, **kwargs):
            if fired["count"] and str(path) in (
                    self.state_path, self.commit_record_path):
                raise OSError("transient EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        def frozen_write(path, payload):
            if fired["count"]:
                raise OSError("filesystem frozen (injected)")
            return real_write(path, payload)

        def frozen_unlink(path, *args, **kwargs):
            if fired["count"] and self._arg_in(path, record_paths):
                raise OSError("filesystem frozen (injected)")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(tracking_fsync)), \
                mock.patch.object(NativeSupervisor,
                                  "_seal_commit_record",
                                  seal_then_interrupt), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(eio_after_seal)), \
                mock.patch.object(NativeSupervisor, "_write_json_atomic",
                                  staticmethod(frozen_write)), \
                mock.patch("os.unlink", frozen_unlink):
            restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)

    def test_post_unlock_status_interrupt_reset_still_succeeds(self):
        # A single KeyboardInterrupt during the status() read
        # after unlock must not convert a committed reset into
        # a raise over the sealed record: reset reports the
        # committed outcome and claims grant consistently.
        from pathlib import Path
        from opg.native_supervisor import _HostLock
        restarted = self._corrupt_init_with_idle_state()
        real_release = _HostLock.release
        real_read_text = NativeSupervisor._read_record_text
        armed = {"on": False}
        fired = {"count": 0}

        def release_then_arm(lock, token=None):
            real_release(lock, token)
            armed["on"] = True

        def interrupt_status_read(path, *args, **kwargs):
            if armed["on"] and self._arg_is(path, self.state_path) \
                    and not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(_HostLock, "release", release_then_arm), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_status_read)):
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.clean_run(fresh)

    def test_post_seal_rollback_durability_decides_outcome(self):
        # Seal fsync succeeds, the next read is interrupted,
        # and restore renames/unlinks land while every restore
        # directory fsync fails: the rollback is not durable,
        # so the commit stands — reset reports success, live
        # claims grant, and reboot replay of the last durable
        # directory state grants consistently. When the
        # rollback fsyncs succeed instead, reset raises and
        # both live claims and reboot replay deny.
        from pathlib import Path
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text

        for rollback_fsync_fails in (True, False):
            with self.subTest(rollback_fsync_fails=rollback_fsync_fails):
                restarted = self._corrupt_init_with_idle_state()
                durable = {"snapshot": self._durable_snapshot(record_paths)}
                fsyncs = {"count": 0}
                fired = {"count": 0}

                def tracking_fsync(parent):
                    fsyncs["count"] += 1
                    if rollback_fsync_fails and fsyncs["count"] >= 8:
                        raise SupervisorError(
                            "directory fsync failed (injected)")
                    result = real_fsync_dir(parent)
                    durable["snapshot"] = self._durable_snapshot(
                        record_paths)
                    return result

                def interrupt_post_seal_read(path, *args, **kwargs):
                    if fsyncs["count"] >= 7 \
                            and self._arg_is(path, self.state_path) \
                            and not fired["count"]:
                        fired["count"] += 1
                        raise KeyboardInterrupt
                    return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

                with mock.patch.object(NativeSupervisor, "_fsync_dir",
                                       staticmethod(tracking_fsync)), \
                        mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_post_seal_read)):
                    if rollback_fsync_fails:
                        status = restarted.operator_reset(
                            "init marker corrupt; reinspected")
                        self.assertEqual(status["state"], "idle")
                    else:
                        with self.assertRaises(KeyboardInterrupt):
                            restarted.operator_reset(
                                "init marker corrupt; reinspected")
                self.assertEqual(fired["count"], 1)
                fresh = self.supervisor()
                if rollback_fsync_fails:
                    self.assertEqual(fresh.status()["state"], "idle")
                    self.assertTrue(self._replay_grants(
                        durable["snapshot"], record_paths))
                    self.clean_run(fresh)
                else:
                    self.assertEqual(fresh.status()["state"],
                                     "quarantined")
                    with self.assertRaises(QuarantinedError):
                        fresh.acquire_lease(horizon_ticks=4)
                    self.assertFalse(self._replay_grants(
                        durable["snapshot"], record_paths))
                    fresh.operator_reset(
                        "interrupt investigated; reinspected")
                    self.clean_run(fresh)

    def test_holder_record_interrupt_releases_flock(self):
        # KeyboardInterrupt at the holder-record fsync must
        # release the flock and close the descriptor: a rival
        # kernel flock acquires immediately and the supervisor
        # truthfully reports the lock not held.
        import fcntl
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        real_fsync = os.fsync
        fired = {"count": 0}

        def interrupt_first_fsync(fd):
            if not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_fsync(fd)

        rival = self.supervisor()
        with mock.patch("os.fsync", interrupt_first_fsync):
            with self.assertRaises(KeyboardInterrupt):
                rival.acquire_lease(horizon_ticks=4)
        self.assertEqual(fired["count"], 1)
        self.assertFalse(rival.status()["lock_held"])
        probe_fd = os.open(self.lock_path, os.O_RDWR)
        try:
            fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
        finally:
            os.close(probe_fd)
        self.clean_run(rival)

    def test_holder_record_serialization_interrupt_releases_flock(self):
        # KeyboardInterrupt during holder-record serialization
        # (os.getpid / JSON encoding, before any record byte is
        # written) must release the flock exactly like one at
        # the holder-record fsync: the serialization runs
        # inside the cleanup guard, so a rival kernel flock
        # acquires immediately and held reports truthfully.
        import fcntl
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        real_getpid = os.getpid
        real_dumps = json.dumps

        for fault in ("getpid", "dumps"):
            with self.subTest(fault=fault):
                fired = {"count": 0}

                def interrupt_getpid():
                    if not fired["count"]:
                        fired["count"] += 1
                        raise KeyboardInterrupt
                    return real_getpid()

                def interrupt_dumps(*args, **kwargs):
                    if not fired["count"]:
                        fired["count"] += 1
                        raise KeyboardInterrupt
                    return real_dumps(*args, **kwargs)

                rival = self.supervisor()
                if fault == "getpid":
                    patcher = mock.patch("os.getpid", interrupt_getpid)
                else:
                    patcher = mock.patch("json.dumps", interrupt_dumps)
                with patcher:
                    with self.assertRaises(KeyboardInterrupt):
                        rival.acquire_lease(horizon_ticks=4)
                self.assertEqual(fired["count"], 1)
                self.assertFalse(rival.status()["lock_held"])
                probe_fd = os.open(self.lock_path, os.O_RDWR)
                try:
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    fcntl.flock(probe_fd, fcntl.LOCK_UN)
                finally:
                    os.close(probe_fd)
                self.clean_run(rival)

    def test_rollback_fsync_interrupt_records_durable_denial(self):
        # The first rollback directory fsync completes, then
        # KeyboardInterrupt arrives before its caller records
        # completion; later directory syncs fail while
        # reassertion writes would land. The completed fsync
        # made the denial durable, so it must govern: reset
        # raises, live claims deny, and reboot replay of the
        # last durable directory state denies — never a
        # reported success whose replay denies.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        syncs = {"count": 0}
        fired = {"count": 0}

        def fault_sync(parent):
            syncs["count"] += 1
            if syncs["count"] >= 9:
                raise SupervisorError(
                    "directory fsync failed (injected)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            if syncs["count"] == 8:
                # First rollback fsync is durable; the interrupt
                # arrives before completion is recorded.
                raise KeyboardInterrupt
            return result

        def interrupt_verify_read(path, *args, **kwargs):
            if syncs["count"] == 7 and self._arg_is(path, self.state_path) \
                    and not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fault_sync)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verify_read)):
            with self.assertRaises(KeyboardInterrupt):
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        self.assertGreaterEqual(syncs["count"], 9)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        self.assertFalse(self._replay_grants(
            durable["snapshot"], record_paths))
        fresh.operator_reset("interrupt investigated; reinspected")
        self.clean_run(fresh)

    def test_transition_return_interrupt_reports_committed_reset(self):
        # KeyboardInterrupt delivered at _transition()'s return
        # boundary, after reset persistence completes: the
        # committed outcome was recorded in shared state before
        # the return, so operator_reset reports the committed
        # reset instead of raising over the grantable record.
        import sys
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        real_fsync_dir = NativeSupervisor._fsync_dir

        def tracking_fsync(parent):
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_at_transition_return(frame, event, arg):
            if frame.f_code is NativeSupervisor._transition.__code__:
                if event == "return" \
                        and frame.f_locals.get("clear_quarantine"):
                    sys.settrace(None)
                    raise KeyboardInterrupt
                return interrupt_at_transition_return
            return None

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(tracking_fsync)):
            sys.settrace(interrupt_at_transition_return)
            try:
                status = restarted.operator_reset(
                    "init marker corrupt; reinspected")
            finally:
                sys.settrace(None)
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)

    def test_flock_interrupt_boundaries_release_flock(self):
        # KeyboardInterrupt at the first line after flock()
        # succeeds (holder registration boundary) and on the
        # token-return line: the cleanup guard covers from
        # flock success through token return, so the flock is
        # released, held reports False, and a rival kernel
        # flock acquires immediately.
        import fcntl
        import inspect
        import sys
        from opg.native_supervisor import _HostLock
        source_lines, first_line = inspect.getsourcelines(
            _HostLock.acquire)
        flock_line = first_line + next(
            index for index, line in enumerate(source_lines)
            if "fcntl.flock(fd, fcntl.LOCK_EX" in line)
        return_line = first_line + next(
            index for index, line in enumerate(source_lines)
            if line.strip().startswith("return")
            and "token" in line)

        for boundary in ("after_flock", "token_return"):
            with self.subTest(boundary=boundary):
                with tempfile.TemporaryDirectory() as tmp:
                    path = os.path.join(tmp, "native.lock")
                    lock = _HostLock(path)
                    victim = {"fd": None, "fired": False}

                    def trace_lock(frame, event, arg):
                        if frame.f_code is _HostLock.acquire.__code__:
                            if event == "line" and not victim["fired"]:
                                if boundary == "after_flock" \
                                        and frame.f_lineno > flock_line:
                                    victim["fd"] = frame.f_locals.get(
                                        "fd")
                                    victim["fired"] = True
                                    sys.settrace(None)
                                    raise KeyboardInterrupt
                                if boundary == "token_return" \
                                        and frame.f_lineno == return_line:
                                    victim["fd"] = frame.f_locals.get(
                                        "fd")
                                    victim["fired"] = True
                                    sys.settrace(None)
                                    raise KeyboardInterrupt
                            return trace_lock
                        return None

                    sys.settrace(trace_lock)
                    try:
                        with self.assertRaises(KeyboardInterrupt):
                            lock.acquire()
                    finally:
                        sys.settrace(None)
                    self.assertTrue(victim["fired"])
                    rival_fd = os.open(path, os.O_RDWR)
                    rival_blocked = False
                    try:
                        try:
                            fcntl.flock(rival_fd,
                                        fcntl.LOCK_EX | fcntl.LOCK_NB)
                        except BlockingIOError:
                            rival_blocked = True
                        else:
                            fcntl.flock(rival_fd, fcntl.LOCK_UN)
                    finally:
                        os.close(rival_fd)
                    try:
                        self.assertFalse(lock.held)
                        self.assertFalse(rival_blocked)
                    finally:
                        if rival_blocked and victim["fd"] is not None:
                            try:
                                os.close(victim["fd"])
                            except OSError:
                                pass

    def test_acquire_return_interrupt_does_not_strand_flock(self):
        # KeyboardInterrupt delivered after acquire() succeeds
        # but before operator_reset records the token: the
        # token was recorded in shared state inside acquire(),
        # so the cleanup handler releases the flock and the
        # reset raises over a still-quarantined world.
        import fcntl
        from opg.native_supervisor import _HostLock
        restarted = self._corrupt_init_with_idle_state()
        real_acquire = _HostLock.acquire

        def acquire_then_interrupt(lock):
            real_acquire(lock)
            raise KeyboardInterrupt

        try:
            with mock.patch.object(_HostLock, "acquire",
                                   acquire_then_interrupt):
                with self.assertRaises(KeyboardInterrupt):
                    restarted.operator_reset(
                        "init marker corrupt; reinspected")
            self.assertFalse(restarted.status()["lock_held"])
            probe_fd = os.open(self.lock_path, os.O_RDWR)
            try:
                fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(probe_fd, fcntl.LOCK_UN)
            finally:
                os.close(probe_fd)
            fresh = self.supervisor()
            self.assertEqual(fresh.status()["state"], "quarantined")
            fresh.operator_reset("interrupt investigated; reinspected")
            self.clean_run(fresh)
        finally:
            held_token = getattr(restarted._lock, "_token", None)
            if held_token is not None:
                restarted._lock.release(held_token)

    def test_rollback_sync_interrupt_before_fsync_not_durable(self):
        # The first rollback directory sync is interrupted
        # BEFORE the fsync runs and every later rollback sync
        # fails: no rollback fsync ever completed, so the
        # rollback denial is not durable and the sealed commit
        # stands — reset reports success, live claims grant,
        # and reboot replay grants. Counting the uncompleted
        # sync as durable would raise over the grantable
        # durable record.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        syncs = {"count": 0}
        fired = {"count": 0}

        def fault_sync(parent):
            syncs["count"] += 1
            if syncs["count"] == 8:
                # Interrupt delivered before the rollback fsync
                # runs: the sync never completed.
                raise KeyboardInterrupt
            if syncs["count"] >= 9:
                raise SupervisorError(
                    "directory fsync failed (injected)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_verify_read(path, *args, **kwargs):
            if syncs["count"] == 7 and self._arg_is(path, self.state_path) \
                    and not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fault_sync)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verify_read)):
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertEqual(fired["count"], 1)
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)

    def test_restore_return_interrupt_still_reasserts_seal(self):
        # Rollback mutations land visibly but every rollback
        # sync fails, so _restore_quarantine_visibility reaches
        # its return with (True, False). A KeyboardInterrupt
        # delivered at that return boundary must not skip seal
        # reassertion: the rollback outcome was recorded in
        # shared state before the return, so reset reasserts
        # the durable seal, reports success, and live claims
        # and reboot replay both grant.
        import sys
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        syncs = {"count": 0}
        fired = {"count": 0}
        restore_returns = []

        def fault_sync(parent):
            syncs["count"] += 1
            if syncs["count"] >= 8:
                raise SupervisorError(
                    "directory fsync failed (injected)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_verify_read(path, *args, **kwargs):
            if syncs["count"] == 7 and self._arg_is(path, self.state_path) \
                    and not fired["count"]:
                fired["count"] += 1
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        def interrupt_at_restore_return(frame, event, arg):
            if frame.f_code is NativeSupervisor \
                    ._restore_quarantine_visibility.__code__:
                if event == "return" and not restore_returns:
                    restore_returns.append(arg)
                    sys.settrace(None)
                    raise KeyboardInterrupt
                return interrupt_at_restore_return
            return None

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fault_sync)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verify_read)):
            sys.settrace(interrupt_at_restore_return)
            try:
                status = restarted.operator_reset(
                    "init marker corrupt; reinspected")
            finally:
                sys.settrace(None)
        self.assertEqual(fired["count"], 1)
        self.assertEqual(restore_returns, [(True, False)])
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)


    def test_fsync_completion_recorded_despite_interrupt_at_recording(self):
        # An interrupt delivered after os.fsync completes but
        # before its recording must not misclassify the sync:
        # _fsync_dir retries a confirming fsync, records
        # durability exactly, and only then propagates.
        import sys
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        real_fsync = os.fsync
        calls = {"count": 0}

        def interrupting_fsync(fd):
            calls["count"] += 1
            result = real_fsync(fd)
            if calls["count"] == 1:
                raise KeyboardInterrupt
            return result

        try:
            with mock.patch.object(os, "fsync", interrupting_fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(os.path.dirname(self.state_path))
        finally:
            NativeSupervisor._durability_box_local.box = None
        self.assertTrue(box["durable"])
        self.assertGreaterEqual(calls["count"], 2)

    def test_undelivered_token_traceback_does_not_pin_flock(self):
        # Interrupt at _HostLock.acquire()'s return and at
        # acquire_lease()'s return; retain the caught
        # exceptions (and their tracebacks). A rival must
        # still flock immediately: handlers clear strong
        # token/lease references before propagating.
        import sys
        from opg.native_supervisor import _HostLock
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "idle")
        lock_path = supervisor._lock._path

        def interrupt_at_return(code):
            def tracer(frame, event, arg):
                if frame.f_code is code:
                    if event == "return":
                        sys.settrace(None)
                        raise KeyboardInterrupt
                    return tracer
                return None
            return tracer

        retained = []
        # Interrupt at the delivery call's return: the
        # exception lands inside acquire()'s guard, whose
        # handler abandons the hold and clears every strong
        # token reference before propagating.
        sys.settrace(interrupt_at_return(
            _HostLock._take_pending_token.__code__))
        try:
            supervisor._lock.acquire()
        except KeyboardInterrupt as exc:
            retained.append(exc)
        finally:
            sys.settrace(None)
        self.assertEqual(len(retained), 1)
        self._assert_rival_can_flock(lock_path)

        sys.settrace(interrupt_at_return(
            NativeSupervisor._take_pending_lease.__code__))
        try:
            supervisor.acquire_lease(horizon_ticks=4)
        except KeyboardInterrupt as exc:
            retained.append(exc)
        finally:
            sys.settrace(None)
        self.assertEqual(len(retained), 2)
        self._assert_rival_can_flock(lock_path)
        self.assertFalse(supervisor._lock.held)
        # The interrupted lease left a persisted leased
        # state: a fresh supervisor quarantines it, reset
        # after reinspection, then run clean.
        fresh = self.supervisor()
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("undelivered lease investigated")
        self.clean_run(fresh)

    def test_close_retry_never_closes_reused_descriptor(self):
        # Interrupt after os.close succeeds but before the
        # close is recorded; another opener reuses the
        # descriptor number. The retry must recognize the
        # identity change and leave the unrelated
        # descriptor open.
        from opg.native_supervisor import _HostLock
        supervisor = self.supervisor()
        token = supervisor._lock.acquire()
        fd = supervisor._lock._fd
        real_close = os.close
        reused = {}

        def interrupting_close(close_fd):
            result = real_close(close_fd)
            if close_fd == fd and "fd" not in reused:
                reused["fd"] = os.open(self.state_path, os.O_RDONLY)
                raise KeyboardInterrupt
            return result

        box = {}
        with mock.patch.object(os, "close", interrupting_close):
            _HostLock._unlock_close(fd, box)
        self.assertTrue(box.get("closed"))
        self.assertEqual(reused["fd"], fd)
        # The reused descriptor is still open and readable.
        os.fstat(reused["fd"])
        os.close(reused["fd"])
        supervisor._lock._fd = None
        supervisor._lock._token_ref = None
        del token

    def test_finally_guard_entry_interrupt_reports_verified_reset(self):
        # Interrupt on entry to _reset_finally_guard after
        # the commit is verified: operator_reset returns
        # its recorded success instead of raising over
        # grantable records.
        import sys
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        fired = []

        def interrupt_at_guard(frame, event, arg):
            if frame.f_code is NativeSupervisor \
                    ._reset_finally_guard.__code__ and event == "call":
                fired.append(frame.f_locals["outcome_box"]["committed"])
                sys.settrace(None)
                raise KeyboardInterrupt
            return None

        sys.settrace(interrupt_at_guard)
        try:
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        finally:
            sys.settrace(None)
        self.assertEqual(fired, [True])
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertTrue(self._replay_grants(
            self._durable_snapshot(record_paths), record_paths))
        self.clean_run(fresh)

    def test_finally_line_interrupt_reports_verified_reset(self):
        # Interrupt delivered at operator_reset's finally
        # lines themselves (the finally's try line, which
        # its own handler does not cover) after the commit
        # is verified: the outermost guard still reports
        # the recorded committed success instead of raising
        # over grantable records.
        import inspect
        import linecache
        import sys
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        source_lines, first_line = inspect.getsourcelines(
            NativeSupervisor._operator_reset_body)
        finally_try_line = None
        for offset, text in enumerate(source_lines):
            if "_reset_finally_guard(" in text:
                finally_try_line = first_line + offset - 1
                break
        self.assertIsNotNone(finally_try_line)
        self.assertEqual(
            linecache.getline(
                inspect.getsourcefile(
                    NativeSupervisor._operator_reset_body),
                finally_try_line).strip(), "try:")
        fired = []

        def interrupt_at_finally(frame, event, arg):
            if frame.f_code is NativeSupervisor \
                    ._operator_reset_body.__code__:
                if event == "line" \
                        and frame.f_lineno == finally_try_line:
                    fired.append(
                        frame.f_locals["outcome_box"]["committed"])
                    sys.settrace(None)
                    raise KeyboardInterrupt
                return interrupt_at_finally
            return None

        sys.settrace(interrupt_at_finally)
        try:
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        finally:
            sys.settrace(None)
        self.assertEqual(fired, [True])
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertTrue(self._replay_grants(
            self._durable_snapshot(record_paths), record_paths))
        self.clean_run(fresh)

    def test_post_fsync_eio_replay_denial_fails_closed(self):
        # The first rollback directory fsync completes (so
        # denial is the durable state) but an interrupt
        # lands before its completion is recorded, and
        # every later directory fsync fails EIO. The
        # re-asserted trio is visible but its confirming
        # fsync never completes, so the commit is not
        # replay-durable: reset must fail closed — raise,
        # live claims deny, and reboot replay of the last
        # durable snapshot denies too — never report idle
        # over a replay that quarantines.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync = os.fsync
        real_read_text = NativeSupervisor._read_record_text
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        syncs = {"count": 0}

        def injected_fsync(fd):
            import stat
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                return real_fsync(fd)
            syncs["count"] += 1
            if syncs["count"] == 8:
                # Rollback fsync completes, then the
                # interrupt lands before recording; the
                # confirming retries fail EIO, leaving
                # completion ambiguous.
                real_fsync(fd)
                durable["snapshot"] = self._durable_snapshot(
                    record_paths)
                raise KeyboardInterrupt
            if syncs["count"] > 8:
                raise OSError("directory fsync EIO (injected)")
            result = real_fsync(fd)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_verification_read(path, *args, **kwargs):
            if syncs["count"] >= 7 \
                    and self._arg_is(path, self.state_path) \
                    and not interrupt_verification_read.fired:
                interrupt_verification_read.fired = True
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))
        interrupt_verification_read.fired = False

        with mock.patch("os.fsync", injected_fsync), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verification_read)):
            with self.assertRaises(KeyboardInterrupt):
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
        self.assertTrue(interrupt_verification_read.fired)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        self.assertFalse(self._replay_grants(
            durable["snapshot"], record_paths))
        fresh.operator_reset("interrupt investigated; reinspected")
        self.clean_run(fresh)

    def test_mixed_retry_fsync_ambiguity_is_sticky(self):
        # Sol r14 defect 1: the rollback directory-fsync
        # retry sequence is EIO, then an interrupt after
        # the fsync completed (denial is the durable
        # state), then EIO. Classifying the sequence by
        # its first exception loses the ambiguity and a
        # later re-assertion reports idle while replay
        # quarantines. Ambiguity must stay sticky until a
        # confirming fsync completes: reset raises, live
        # claims deny, and reboot replay denies.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync = os.fsync
        real_read_text = NativeSupervisor._read_record_text
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        syncs = {"count": 0}

        def injected_fsync(fd):
            import stat
            if not stat.S_ISDIR(os.fstat(fd).st_mode):
                return real_fsync(fd)
            syncs["count"] += 1
            if syncs["count"] == 8:
                raise OSError("directory fsync EIO (injected)")
            if syncs["count"] == 9:
                # The fsync completes, then the interrupt
                # lands before its completion is recorded.
                real_fsync(fd)
                durable["snapshot"] = self._durable_snapshot(
                    record_paths)
                raise KeyboardInterrupt
            if syncs["count"] > 9:
                raise OSError("directory fsync EIO (injected)")
            result = real_fsync(fd)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_verification_read(path, *args, **kwargs):
            if syncs["count"] >= 7 \
                    and self._arg_is(path, self.state_path) \
                    and not interrupt_verification_read.fired:
                interrupt_verification_read.fired = True
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))
        interrupt_verification_read.fired = False

        with mock.patch("os.fsync", injected_fsync), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verification_read)):
            with self.assertRaises(KeyboardInterrupt):
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
        self.assertTrue(interrupt_verification_read.fired)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        self.assertFalse(self._replay_grants(
            durable["snapshot"], record_paths))
        fresh.operator_reset("interrupt investigated; reinspected")
        self.clean_run(fresh)

    def test_visible_only_denial_does_not_raise_over_durable_seal(self):
        # Sol r14 defect 2: the rollback fsync is
        # interrupted before completion (the durable seal
        # still governs replay) and every denial fsync
        # cleanly reports EIO, so denial is visible but
        # provably not durable. Raising over that
        # visible-only denial would diverge from replay,
        # which grants. Once a confirming fsync can
        # complete, the sealed trio is re-asserted
        # durably and the commit stands: reset reports
        # success, live claims grant, and replay grants.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        calls = {"count": 0}

        def injected_fsync_dir(parent):
            calls["count"] += 1
            if calls["count"] == 8:
                # Rollback fsync interrupted before it
                # completes: ambiguity is recorded, but the
                # durable snapshot still holds the seal.
                box = NativeSupervisor._active_durability_box()
                if box is not None:
                    box["unknown"] = True
                raise KeyboardInterrupt
            if 9 <= calls["count"] <= 22:
                raise SupervisorError(
                    "directory fsync failed (injected EIO)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def interrupt_verification_read(path, *args, **kwargs):
            if calls["count"] >= 7 \
                    and self._arg_is(path, self.state_path) \
                    and not interrupt_verification_read.fired:
                interrupt_verification_read.fired = True
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))
        interrupt_verification_read.fired = False

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(injected_fsync_dir)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(interrupt_verification_read)):
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertTrue(interrupt_verification_read.fired)
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)

    def test_verification_eio_never_records_commit_over_denial(self):
        # Sol r14 defect 3: the rollback fsync is
        # interrupted before completion, restore and
        # re-assertion fsyncs fail, and the fail-closed
        # denial fsync then completes — denial is durable
        # in the snapshot — but the fallback's
        # verification read returns EIO. A failed
        # verification read must never record a commit
        # once a denial mutation has landed: reset
        # raises, live claims deny, and replay denies.
        from pathlib import Path
        restarted = self._corrupt_init_with_idle_state()
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        durable = {"snapshot": self._durable_snapshot(record_paths)}
        calls = {"count": 0}

        def injected_fsync_dir(parent):
            calls["count"] += 1
            if calls["count"] == 8:
                box = NativeSupervisor._active_durability_box()
                if box is not None:
                    box["unknown"] = True
                raise KeyboardInterrupt
            if 9 <= calls["count"] <= 17:
                raise SupervisorError(
                    "directory fsync failed (injected EIO)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(record_paths)
            return result

        def eio_verification_read(path, *args, **kwargs):
            if calls["count"] >= 18 \
                    and self._arg_is(path, self.state_path):
                raise OSError("state read EIO (injected)")
            if calls["count"] >= 7 \
                    and self._arg_is(path, self.state_path) \
                    and not eio_verification_read.fired:
                eio_verification_read.fired = True
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))
        eio_verification_read.fired = False

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(injected_fsync_dir)), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(eio_verification_read)):
            with self.assertRaises(KeyboardInterrupt):
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        self.assertFalse(self._replay_grants(
            durable["snapshot"], record_paths))
        fresh.operator_reset("interrupt investigated; reinspected")
        self.clean_run(fresh)

    def test_wrapper_handler_interrupt_reports_recorded_commit(self):
        # Sol r14 defect 4: an interrupt delivered at the
        # operator_reset wrapper handler's own outcome
        # check, after the commit is recorded, must not
        # reach the caller. The recorded outcome is
        # re-read in a loop that absorbs the interrupt:
        # the reset returns success with the flock
        # released, matching the grantable records.
        import inspect
        import sys
        restarted = self._corrupt_init_with_idle_state()
        source_lines, first_line = inspect.getsourcelines(
            NativeSupervisor.operator_reset)
        check_line = None
        for offset, text in enumerate(source_lines):
            if "committed = bool(" in text:
                check_line = first_line + offset
                break
        self.assertIsNotNone(check_line)
        fired = []

        def failing_report(note, outcome_box, token_box):
            outcome_box["committed"] = True
            restarted._state = "idle"
            restarted._detail = "operator reset after reinspection"
            raise OSError("injected failure after commit")

        def interrupt_at_check(frame, event, arg):
            if frame.f_code is NativeSupervisor.operator_reset.__code__:
                if event == "line" and frame.f_lineno == check_line \
                        and not fired:
                    fired.append(True)
                    raise KeyboardInterrupt
                return interrupt_at_check
            return None

        with mock.patch.object(restarted, "_operator_reset_body",
                               side_effect=failing_report):
            sys.settrace(interrupt_at_check)
            try:
                status = restarted.operator_reset(
                    "init marker corrupt; reinspected")
            finally:
                sys.settrace(None)
        self.assertEqual(fired, [True])
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])

    def test_release_fstat_eio_retains_registration_and_retries(self):
        # Sol r14 defect 5: the release identity check's
        # initial fstat raises EIO. EIO proves nothing
        # about closure: the registration must be retained
        # and release must retry until the owned
        # descriptor is verifiably closed, so a contender
        # can acquire afterwards and held never reports
        # False while the descriptor still holds the lock.
        import errno
        import fcntl
        from opg.native_supervisor import _HostLock
        lock = _HostLock(self.lock_path)
        token = lock.acquire()
        real_fstat = os.fstat
        failures = {"count": 0}

        def eio_once(fd):
            if failures["count"] == 0:
                failures["count"] += 1
                raise OSError(errno.EIO, "fstat EIO (injected)")
            return real_fstat(fd)

        with mock.patch.object(os, "fstat", eio_once):
            lock.release(token)
        self.assertEqual(failures["count"], 1)
        self.assertFalse(lock.held)
        contender = os.open(self.lock_path, os.O_RDWR)
        try:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(contender)
        del token

    def test_close_retry_never_closes_same_inode_replacement(self):
        # Sol r14 defect 6: the close succeeds, the
        # descriptor number is immediately reused by a
        # replacement open description of the same inode
        # holding its own flock, and an interrupt lands
        # before the close is recorded. The retry must
        # distinguish open descriptions (sentinel file
        # position and F_GETFL flags), not just the
        # inode: the replacement stays open and locked,
        # and a contender remains blocked.
        import fcntl
        from opg.native_supervisor import _HostLock
        lock = _HostLock(self.lock_path)
        token = lock.acquire()
        owner_fd = lock._fd
        real_close = os.close
        replacement = {}

        def close_and_reuse(close_fd):
            result = real_close(close_fd)
            if close_fd == owner_fd and "fd" not in replacement:
                replacement["fd"] = os.open(
                    self.lock_path, os.O_RDWR)
                self.assertEqual(replacement["fd"], owner_fd)
                fcntl.flock(replacement["fd"],
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
                raise KeyboardInterrupt
            return result

        with mock.patch.object(os, "close", close_and_reuse):
            lock.release(token)
        self.assertFalse(lock.held)
        # The replacement description is still open and
        # still holds its flock.
        os.fstat(replacement["fd"])
        contender = os.open(self.lock_path, os.O_RDWR)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender,
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(contender)
            os.close(replacement["fd"])
        del token

    def test_close_retry_never_closes_same_class_replacement(self):
        # The replacement description is a rival hold taken
        # through this same _HostLock class, which records
        # its own sentinel position at acquire time. The
        # sentinel offset is randomized per acquire, so the
        # rival description is distinguishable from ours:
        # the interrupted close retry must leave the rival
        # descriptor open and its flock held.
        import fcntl
        from opg.native_supervisor import _HostLock
        lock = _HostLock(self.lock_path)
        token = lock.acquire()
        owner_fd = lock._fd
        rival = _HostLock(self.lock_path)
        rival_token = {}
        real_close = os.close

        def close_and_reacquire(close_fd):
            result = real_close(close_fd)
            if close_fd == owner_fd and "token" not in rival_token:
                rival_token["token"] = rival.acquire()
                self.assertEqual(rival._fd, owner_fd)
                raise KeyboardInterrupt
            return result

        with mock.patch.object(os, "close", close_and_reacquire):
            lock.release(token)
        self.assertFalse(lock.held)
        self.assertTrue(rival.held)
        os.fstat(rival._fd)
        contender = os.open(self.lock_path, os.O_RDWR)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender,
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(contender)
        rival.release(rival_token["token"])
        self.assertFalse(rival.held)
        del token

    def test_trio_partial_write_never_persists_partial_commit(self):
        # The sealed-trio reassertion used by the
        # fail-closed fallback must verify the trio
        # visible before any fsync: when the state-record
        # write keeps failing, a completing fsync must
        # never persist the partial trio behind a commit
        # reported as standing. Readable denial is fsynced
        # durable instead, and replay denies.
        supervisor = self.supervisor()
        self._quarantine(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt

        def failing_state_write(*args, **kwargs):
            raise OSError("state write EIO (injected)")

        with mock.patch.object(supervisor, "_write_state_record",
                               failing_state_write):
            result = supervisor._reassert_trio_durably(
                generation, attempt, "idle",
                "operator reset after reinspection")
        self.assertEqual(result, "denial_durable")
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        self.assertFalse(self._replay_grants(
            self._durable_snapshot(record_paths), record_paths))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("partial trio investigated; reinspected")
        self.clean_run(fresh)

    def _record_paths(self):
        return [self.init_marker_path, self.quarantine_marker_path,
                self.commit_record_path, self.state_path]

    @staticmethod
    def _arg_is(arg, record_path):
        """Whether a syscall argument names ``record_path``.

        Record mutations are descriptor-relative: rename
        and unlink arguments carry the record's bare name
        with a dir_fd, while reads and stats by path
        carry the full path. Fault guards match either
        spelling of the same record.
        """
        return str(arg) == str(record_path) \
            or os.path.basename(str(record_path)) == str(arg)

    @classmethod
    def _arg_in(cls, arg, record_paths):
        return any(cls._arg_is(arg, record_path)
                   for record_path in record_paths)

    def _scripted_reset_faults(self, fsync_script):
        """Phase-scripted storage faults for reset outcome tests.

        ``fsync_script(phase, index)`` returns "real" (the
        directory fsync completes and the durable snapshot
        advances), "eio" (clean storage failure), or
        "complete_ki" (the fsync completes, then
        KeyboardInterrupt is delivered, so completion is
        unrecorded). Phases advance reset -> sealed (the
        seventh reset directory fsync: marker, init,
        quarantined state, idle state, commit, marker
        unlink, seal) -> restore (the sealed-phase state
        read is interrupted) -> reassert -> fallback ->
        trio. The control dict carries the durable
        snapshot and fault flags tests arm:
        ``mutations_rejected``, ``commit_write_fails``,
        ``seal_write_fails``, ``commit_read_eio``, plus
        ``on_reassert`` / ``on_fallback`` entry hooks.
        Returns (control, exit_stack); enter the stack for
        the faulted reset.
        """
        import contextlib
        import errno
        import stat as stat_module
        from pathlib import Path

        record_paths = self._record_paths()
        ctl = {"phase": "reset",
               "snapshot": self._durable_snapshot(record_paths),
               "fsync_counts": {}, "fsync_dir_calls": 0,
               "mutations_rejected": False,
               "reject_mutations_on_restore": False,
               "commit_write_fails": False,
               "seal_write_fails": False,
               "commit_read_eio": False,
               "on_reassert": None, "on_fallback": None}
        real_fsync = os.fsync
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_write_json_atomic = NativeSupervisor._write_json_atomic
        real_unlink_record = NativeSupervisor._unlink_record
        real_write_commit = NativeSupervisor._write_commit_record
        real_reassert = NativeSupervisor._reassert_sealed_commit
        real_fallback = \
            NativeSupervisor._fail_closed_after_unproven_commit
        real_trio = NativeSupervisor._reassert_trio_durably
        real_read_text = NativeSupervisor._read_record_text

        def scripted_fsync(fd):
            if not stat_module.S_ISDIR(os.fstat(fd).st_mode):
                return real_fsync(fd)
            phase = ctl["phase"]
            index = ctl["fsync_counts"].get(phase, 0)
            ctl["fsync_counts"][phase] = index + 1
            action = fsync_script(phase, index)
            if action == "eio":
                raise OSError(errno.EIO,
                              "directory fsync EIO (injected)")
            result = real_fsync(fd)
            ctl["snapshot"] = self._durable_snapshot(record_paths)
            if action == "complete_ki":
                raise KeyboardInterrupt
            return result

        def counting_fsync_dir(parent):
            ctl["fsync_dir_calls"] += 1
            if ctl["phase"] == "reset" \
                    and ctl["fsync_dir_calls"] >= 7:
                ctl["phase"] = "sealed"
            return real_fsync_dir(parent)

        def scripted_read_text(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path) \
                    and ctl["commit_read_eio"]:
                raise OSError(errno.EIO,
                              "commit read EIO (injected)")
            if self._arg_is(path, self.state_path) \
                    and ctl["phase"] == "sealed":
                ctl["phase"] = "restore"
                if ctl["reject_mutations_on_restore"]:
                    ctl["mutations_rejected"] = True
                raise KeyboardInterrupt
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        def scripted_write_json_atomic(cls, path, payload):
            if ctl["mutations_rejected"]:
                raise OSError(
                    "mutation rejected before landing (injected)")
            return real_write_json_atomic(path, payload)

        def scripted_unlink_record(supervisor, path):
            if ctl["mutations_rejected"]:
                raise OSError(
                    "unlink rejected before landing (injected)")
            return real_unlink_record(supervisor, path)

        def scripted_write_commit(supervisor, generation, **kwargs):
            if kwargs.get("sealed") and ctl["seal_write_fails"]:
                ctl["seal_write_fails"] = False
                ctl["commit_read_eio"] = True
                ctl["mutations_rejected"] = True
                raise OSError("seal rename failed (injected)")
            if kwargs.get("sealed") and ctl["commit_write_fails"]:
                raise OSError("commit rewrite EIO (injected)")
            return real_write_commit(supervisor, generation, **kwargs)

        def scripted_reassert(supervisor, *args, **kwargs):
            ctl["phase"] = "reassert"
            if ctl["on_reassert"] is not None:
                ctl["on_reassert"]()
            return real_reassert(supervisor, *args, **kwargs)

        def scripted_fallback(supervisor, *args, **kwargs):
            ctl["phase"] = "fallback"
            if ctl["on_fallback"] is not None:
                ctl["on_fallback"]()
            return real_fallback(supervisor, *args, **kwargs)

        def scripted_trio(supervisor, *args, **kwargs):
            ctl["phase"] = "trio"
            return real_trio(supervisor, *args, **kwargs)

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            os, "fsync", scripted_fsync))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_fsync_dir",
            staticmethod(counting_fsync_dir)))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_read_record_text", staticmethod(scripted_read_text)))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_write_json_atomic",
            classmethod(scripted_write_json_atomic)))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_unlink_record",
            scripted_unlink_record))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_write_commit_record",
            scripted_write_commit))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_reassert_sealed_commit",
            scripted_reassert))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_fail_closed_after_unproven_commit",
            scripted_fallback))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_reassert_trio_durably",
            scripted_trio))
        return ctl, stack

    def test_sentinel_content_token_randomized_and_position_bounded(self):
        # Sol r15 defect 1 + r16 defect 5: the acquire-time
        # sentinel is a 16-byte random content token written
        # into the lock file (128-bit entropy) plus a
        # randomized file position bounded below 2**43, so
        # an ordinary same-class replacement acquire cannot
        # reproduce the first hold's sentinel, and acquire
        # stays inside the ~16 TiB seek bound ext4 imposes
        # on extent-mapped 4 KiB-block files.
        from opg.native_supervisor import _HostLock
        lock = _HostLock(self.lock_path)
        offsets = []
        tokens = []
        for _ in range(4):
            token = lock.acquire()
            sentinel = lock._fd_sentinel
            offsets.append(sentinel[2])
            tokens.append(sentinel[4])
            self.assertEqual(
                len(sentinel[4]), _HostLock._SENTINEL_TOKEN_BYTES)
            self.assertEqual(
                os.pread(lock._fd, len(sentinel[4]), sentinel[5]),
                sentinel[4])
            lock.release(token)
            del token
        for offset in offsets:
            self.assertGreater(offset, _HostLock._SENTINEL_OFFSET)
            self.assertEqual(
                (offset - _HostLock._SENTINEL_OFFSET - 0x1000)
                % 0x1000, 0)
            self.assertLess(offset, 1 << 43)
        self.assertGreater(len(set(offsets)), 1)
        self.assertGreater(len(set(tokens)), 1)

    def test_partial_trio_fsync_reports_reset_failure(self):
        # Sol r15 defect 2, end to end: the fallback denial
        # removes the commit record, the sealed trio
        # rewrite then fails, and a completing fsync
        # persists readable denial. The reset must report
        # failure (denial proven), never success over a
        # partial trio: live claims and reboot replay both
        # deny.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            if phase == "restore":
                return "eio"
            if phase == "reassert":
                return "complete_ki" if index == 0 else "eio"
            if phase == "fallback":
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["on_fallback"] = lambda: ctl.__setitem__(
            "commit_write_fails", True)
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("partial trio investigated; reinspected")
        self.clean_run(restarted)

    def test_fallback_denial_durable_requires_landed_mutation(self):
        # Sol r15 defect 3: both fallback denial mutations
        # fail before landing, yet the confirming fsync
        # completes. The fsync persisted the sealed grant,
        # not denial: the reset must classify the synced
        # state by re-reading the disk and report the
        # commit standing, not raise over a grantable
        # record while live claims and replay grant.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            if phase == "restore":
                return "eio"
            if phase == "reassert":
                if index == 0:
                    return "eio"
                if index == 1:
                    return "complete_ki"
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["reject_mutations_on_restore"] = True
        with stack:
            status = restarted.operator_reset(
                "init corrupt; reinspected")
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        self.assertTrue(self._replay_grants(
            ctl["snapshot"], record_paths))
        self.clean_run(restarted)

    def test_ambiguity_carries_across_reassert_retry(self):
        # Sol r15 defect 4: the fallback's confirming
        # fsync completes over landed denial, but an
        # interrupt lands at the classification line
        # before the decision is recorded. The retry must
        # carry the recorded outcome (denial proven
        # durable) instead of re-deriving a clean slate:
        # with retry fsyncs failing, the reset raises and
        # live claims and replay both deny, instead of
        # recording a commit over durable denial.
        import inspect
        import sys
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()
        fallback_code = NativeSupervisor \
            ._fail_closed_after_unproven_commit.__code__
        source_lines, first_line = inspect.getsourcelines(
            NativeSupervisor._fail_closed_after_unproven_commit)
        classify_line = None
        for offset, text in enumerate(source_lines):
            if 'if sync_proven and (' in text:
                classify_line = first_line + offset
                break
        self.assertIsNotNone(classify_line)

        def script(phase, index):
            if phase == "restore":
                return "eio"
            if phase == "reassert":
                return "complete_ki" if index == 0 else "eio"
            if phase == "fallback":
                return "eio" if index < 2 else "real"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["on_reassert"] = lambda: ctl.__setitem__(
            "commit_write_fails", True)
        fired = []

        def interrupt_at_classify(frame, event, arg):
            if frame.f_code is fallback_code:
                if event == "line" \
                        and frame.f_lineno == classify_line \
                        and not fired:
                    fired.append(True)
                    ctl["commit_write_fails"] = False
                    raise KeyboardInterrupt
                return interrupt_at_classify
            return None

        with stack:
            sys.settrace(interrupt_at_classify)
            try:
                with self.assertRaises((KeyboardInterrupt,
                                        SupervisorError)):
                    restarted.operator_reset(
                        "init corrupt; reinspected")
            finally:
                sys.settrace(None)
        self.assertEqual(fired, [True])
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("ambiguity investigated; reinspected")
        self.clean_run(restarted)

    def test_unreadable_commit_record_fails_reset_closed(self):
        # Sol r15 defect 5: the seal rename fails before
        # landing, commit reads then fail with EIO, and
        # recovery mutations are rejected. The seal is
        # unproven, so no commit may be recorded:
        # operator_reset must raise with the world
        # quarantined, not return a quarantined status
        # normally over a recorded commit.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["seal_write_fails"] = True
        with stack:
            with self.assertRaises((OSError, SupervisorError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset("seal failure investigated; reinspected")
        self.clean_run(restarted)

    def test_wrapper_outcome_branch_interrupt_absorbed(self):
        # Sol r15 defect 6: an interrupt delivered at the
        # wrapper's outcome branch itself — after the
        # recorded commit was read — must not escape. The
        # branch runs inside the protected loop, so the
        # recorded commit still returns success with the
        # flock released.
        import inspect
        import sys
        restarted = self._corrupt_init_with_idle_state()
        source_lines, first_line = inspect.getsourcelines(
            NativeSupervisor.operator_reset)
        branch_line = None
        for offset, text in enumerate(source_lines):
            if text.strip() == "if not committed:":
                branch_line = first_line + offset
                break
        self.assertIsNotNone(branch_line)
        fired = []

        def failing_report(note, outcome_box, token_box):
            outcome_box["committed"] = True
            restarted._state = "idle"
            restarted._detail = "operator reset after reinspection"
            raise OSError("injected failure after commit")

        def interrupt_at_branch(frame, event, arg):
            if frame.f_code is NativeSupervisor.operator_reset.__code__:
                if event == "line" \
                        and frame.f_lineno == branch_line \
                        and not fired:
                    fired.append(True)
                    raise KeyboardInterrupt
                return interrupt_at_branch
            return None

        with mock.patch.object(restarted, "_operator_reset_body",
                               side_effect=failing_report):
            sys.settrace(interrupt_at_branch)
            try:
                status = restarted.operator_reset(
                    "init corrupt; reinspected")
            finally:
                sys.settrace(None)
        self.assertEqual(fired, [True])
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])

    def test_incomplete_flock_release_surfaces_distinctly(self):
        # Sol r15 defect 7: persistent EIO from the
        # release identity check (fstat) exhausts the
        # release retry budgets. The reset committed
        # durably but the flock is still held:
        # operator_reset must raise ReleaseIncompleteError
        # instead of reporting ordinary success with
        # lock_held True and contenders blocked. The
        # registration is retained: once identity checks
        # succeed and the token dies, reaping frees the
        # flock and claims work again.
        import errno
        import fcntl
        import gc
        restarted = self._corrupt_init_with_idle_state()
        real_fstat = os.fstat
        real_release_lock = NativeSupervisor._release_lock
        armed = {"on": False, "fd": None}

        def arm_eio(supervisor, token):
            armed["fd"] = supervisor._lock._fd
            armed["on"] = True
            return real_release_lock(supervisor, token)

        def eio_fstat(fd):
            if armed["on"] and fd == armed["fd"]:
                raise OSError(errno.EIO, "fstat EIO (injected)")
            return real_fstat(fd)

        with mock.patch.object(NativeSupervisor, "_release_lock",
                               arm_eio), \
                mock.patch.object(os, "fstat", eio_fstat):
            with self.assertRaises(ReleaseIncompleteError):
                restarted.operator_reset(
                    "init corrupt; reinspected")
            status = restarted.status()
            self.assertEqual(status["state"], "idle")
            self.assertTrue(status["lock_held"])
            contender = os.open(self.lock_path, os.O_RDWR)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(contender,
                                fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(contender)
            armed["on"] = False
        gc.collect()
        self.assertFalse(restarted.status()["lock_held"])
        self.clean_run(restarted)

    def test_acquire_succeeds_under_ext4_seek_bound(self):
        # Sol r16 defect 5: ext4 bounds seeks on
        # extent-mapped 4 KiB-block files to roughly
        # 16 TiB; a sentinel offset reaching ~1 EiB made
        # nearly every acquire fail with EINVAL. With the
        # kernel bound modeled, acquire and release must
        # succeed and the recorded position stays below
        # 2**43.
        import errno
        from opg.native_supervisor import _HostLock
        real_lseek = os.lseek

        def bounded_lseek(fd, offset, whence):
            if whence == os.SEEK_SET and offset >= (1 << 44):
                raise OSError(
                    errno.EINVAL, "seek beyond ext4 bound (modeled)")
            return real_lseek(fd, offset, whence)

        lock = _HostLock(self.lock_path)
        with mock.patch.object(os, "lseek", bounded_lseek):
            token = lock.acquire()
            self.assertLess(lock._fd_sentinel[2], 1 << 43)
            lock.release(token)
        self.assertFalse(lock.held)
        del token

    def test_content_token_distinguishes_same_position_replacement(self):
        # Sol r16 defect 5: with the position draw forced
        # equal, the content token alone must distinguish
        # a same-class replacement description: the stale
        # close retry leaves the rival descriptor open and
        # its flock held.
        import fcntl
        from opg.native_supervisor import _HostLock
        real_urandom = os.urandom
        draws = {"token": 0}

        def scripted_urandom(count):
            if count == 3:
                return b"\x01\x02\x03"
            if count == 6:
                return b"\x01\x02\x03\x04\x05\x06"
            if count == 16:
                draws["token"] += 1
                return bytes([draws["token"]]) * 16
            return real_urandom(count)

        lock = _HostLock(self.lock_path)
        rival = _HostLock(self.lock_path)
        rival_token = {}
        real_close = os.close
        with mock.patch.object(os, "urandom", scripted_urandom):
            token = lock.acquire()
            owner_fd = lock._fd

            def close_and_reacquire(close_fd):
                result = real_close(close_fd)
                if close_fd == owner_fd and "token" not in rival_token:
                    rival_token["token"] = rival.acquire()
                    self.assertEqual(rival._fd, owner_fd)
                    raise KeyboardInterrupt
                return result

            with mock.patch.object(os, "close", close_and_reacquire):
                lock.release(token)
        self.assertFalse(lock.held)
        self.assertTrue(rival.held)
        os.fstat(rival._fd)
        contender = os.open(self.lock_path, os.O_RDWR)
        try:
            with self.assertRaises(BlockingIOError):
                fcntl.flock(contender,
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
        finally:
            os.close(contender)
        rival.release(rival_token["token"])
        self.assertFalse(rival.held)
        del token

    def test_forced_equal_sentinel_is_trust_boundary(self):
        # Documented bound (ownership.md): trusted
        # in-process code that reproduces the full
        # sentinel — content token, position, and flags —
        # on the reused descriptor number is
        # indistinguishable from the original description.
        # Asserted so a future change notices if the
        # boundary moves.
        import fcntl
        from opg.native_supervisor import _HostLock

        def fixed_urandom(count):
            return bytes(range(count))

        lock = _HostLock(self.lock_path)
        rival = _HostLock(self.lock_path)
        rival_token = {}
        real_close = os.close
        with mock.patch.object(os, "urandom", fixed_urandom):
            token = lock.acquire()
            owner_fd = lock._fd

            def close_and_reacquire(close_fd):
                result = real_close(close_fd)
                if close_fd == owner_fd and "token" not in rival_token:
                    rival_token["token"] = rival.acquire()
                    self.assertEqual(rival._fd, owner_fd)
                    raise KeyboardInterrupt
                return result

            with mock.patch.object(os, "close", close_and_reacquire):
                lock.release(token)
        # The replacement reproduced the sentinel exactly,
        # so the stale retry closed it: its descriptor is
        # gone and the flock is free. This is the
        # documented operator-trust bound.
        with self.assertRaises(OSError):
            os.fstat(rival._fd)
        contender = os.open(self.lock_path, os.O_RDWR)
        try:
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(contender, fcntl.LOCK_UN)
        finally:
            os.close(contender)
        del token

    def test_fallback_accounts_for_rollback_landed_denial(self):
        # Sol r16 defect 1: a quarantine marker lands
        # during rollback and its fsync is
        # interrupt-ambiguous; every later mutation is
        # rejected, the fallback fsync completes, and
        # commit reads return EIO. The completing fsync
        # persisted the rollback marker, so the reset must
        # raise — attempt-wide denial accounting — never
        # record a commit over denial live claims and
        # replay both report.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            if phase == "restore":
                if index == 0:
                    ctl["mutations_rejected"] = True
                    return "complete_ki"
                return "eio"
            if phase == "reassert":
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["on_fallback"] = lambda: ctl.__setitem__(
            "commit_read_eio", True)
        real_unlink = os.unlink

        def guarded_unlink(path, *args, **kwargs):
            if ctl["mutations_rejected"] \
                    and self._arg_is(path, self.quarantine_marker_path):
                raise OSError("marker unlink rejected (injected)")
            return real_unlink(path, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "unlink", guarded_unlink))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError, OSError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "rollback denial investigated; reinspected")
        self.clean_run(restarted)

    def test_fallback_no_rollback_denial_still_commits_under_eio(self):
        # Sol r16 defect 1 control: no rollback mutation
        # lands, the fallback fsync completes over the
        # sealed trio, and verification reads return EIO.
        # Nothing denial-side landed during the attempt,
        # so the confirmed seal governs and the commit
        # stands.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            if phase == "restore":
                return "eio"
            if phase == "reassert":
                return "complete_ki" if index == 0 else "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["reject_mutations_on_restore"] = True
        ctl["on_fallback"] = lambda: ctl.__setitem__(
            "commit_read_eio", True)
        with stack:
            # Returns normally: the commit stands. The
            # status re-read under EIO still reports
            # quarantined (claims deny while records are
            # unreadable), so the idle outcome is asserted
            # after reads recover, below.
            restarted.operator_reset("init corrupt; reinspected")
        self.assertTrue(self._replay_grants(
            ctl["snapshot"], record_paths))
        status = restarted.status()
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        self.clean_run(restarted)

    def test_fallback_fsync_over_reasserted_trio_reports_commit(self):
        # Sol r17B outcome O1: a denial marker lands during
        # rollback and its fsync is interrupt-ambiguous;
        # re-assertion then lands the full grant trio
        # (init, state, sealed commit, marker unlink) but
        # commit reads return EIO, so the trio is never
        # verified by re-read; the fallback's own denial
        # mutations are rejected and its fsync completes.
        # That fsync persisted the re-asserted trio, not
        # the superseded rollback denial, so the reset
        # must report success matching replay — classifying
        # denial durable from fsync completion plus the
        # earlier denial landing alone raises over a
        # durable grant.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            if phase == "restore":
                return "complete_ki" if index == 0 else "eio"
            if phase == "reassert":
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["on_reassert"] = lambda: ctl.__setitem__(
            "commit_read_eio", True)
        ctl["on_fallback"] = lambda: ctl.__setitem__(
            "mutations_rejected", True)
        with stack:
            restarted.operator_reset("init corrupt; reinspected")
        self.assertTrue(self._replay_grants(
            ctl["snapshot"], record_paths))
        status = restarted.status()
        self.assertEqual(status["state"], "idle")
        self.assertFalse(status["lock_held"])
        self.clean_run(restarted)

    def test_fallback_fsync_over_standing_denial_still_raises(self):
        # Sol r17B outcome O1 control: the rollback denial
        # lands and re-assertion lands the trio writes, but
        # the marker unlink is rejected, so the grant
        # avenues never complete and the marker still
        # denies. The fallback fsync completes over that
        # standing denial: the reset must raise, and live
        # claims and replay both deny.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()
        real_unlink = os.unlink

        def script(phase, index):
            if phase == "restore":
                return "complete_ki" if index == 0 else "eio"
            if phase == "reassert":
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["on_reassert"] = lambda: ctl.__setitem__(
            "commit_read_eio", True)

        def guarded_unlink(path, *args, **kwargs):
            if ctl["phase"] in ("reassert", "fallback") \
                    and self._arg_is(path, self.quarantine_marker_path):
                raise OSError("marker unlink rejected (injected)")
            return real_unlink(path, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "unlink", guarded_unlink))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError, OSError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "standing denial investigated; reinspected")
        self.clean_run(restarted)

    def _pending_classification_outcome(self, supervisor):
        # Records for Sol r18's 'pending' probe, on a real
        # supervisor: the attempt trio (init, idle state,
        # sealed commit at generation 1) is visible, the
        # quarantine marker still stands, and the outcome
        # box records a completed fallback fsync over the
        # outstanding rollback denial whose durable-state
        # classification was interrupted — pending, with
        # ambiguity already cleared by that fsync.
        attempt = "a" * 32
        supervisor._write_init_marker(1, attempt=attempt)
        supervisor._write_state_record(
            "idle", "", generation=1, attempt=attempt)
        supervisor._write_commit_record(
            1, attempt=attempt, sealed=True)
        supervisor._write_quarantine_marker(
            "rollback denial standing", generation=1,
            attempt=attempt)
        outcome = {
            "state": "landed", "generation": 1,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": supervisor._attempt,
            "target_state": "idle", "target_detail": "",
            "denial_landed": True, "denial_unknown": False,
            "denial_unknown_dirs": set(),
            "denial_fsync_completed": True,
            "denial_classification_pending": True,
            "grant_avenues": {"init", "state", "commit"},
            "grant_overwrite_landed": False,
            "grant_overwrite_verified": False,
            "committed": False}
        return attempt, outcome

    def test_pending_denial_classification_blocks_commit(self):
        # Sol r18 'pending' probe: classification pending,
        # commit reads failing, marker unlink rejected.
        # Re-assertion rounds exhaust without verifying
        # the trio; standing on the landed seal would
        # record committed=True beside the pending flag
        # and report success while the durable state
        # (marker standing) denies. The pending
        # classification must complete through the
        # fallback instead: the reset fails, no commit
        # is recorded, and claims deny.
        import errno
        from pathlib import Path
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._pending_classification_outcome(
            supervisor)
        real_read_text = NativeSupervisor._read_record_text
        real_unlink = os.unlink

        def commit_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        def marker_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.quarantine_marker_path):
                raise OSError(errno.EIO, "marker unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(commit_eio)), \
                    mock.patch.object(os, "unlink", marker_unlink_eio):
                result = supervisor._reassert_recorded(
                    1, attempt, "idle", "", outcome,
                    denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertFalse(outcome["denial_classification_pending"])
        self.assertTrue(outcome["denial_durable"])
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_pending_classification_resolving_to_grant_commits(self):
        # Sol r18 'pending' control: same pending
        # classification, but commit reads recover and
        # the marker unlink lands, so re-assertion
        # verifies the sealed trio and its confirming
        # fsync completes over it. That fsync resolves
        # the classification as a durable grant: the
        # commit stands, the pending flag is cleared,
        # and claims grant.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._pending_classification_outcome(
            supervisor)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            result = supervisor._reassert_recorded(
                1, attempt, "idle", "", outcome,
                denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_classification_pending"])
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_uncertain_denial_rename_invalidates_grant_proof(self):
        # Sol r20 defect 1: pending classification with a
        # verified grant overwrite; the fallback's marker
        # rename takes effect and then raises
        # KeyboardInterrupt, the destination read returns
        # EIO so the landing is unproven, the commit
        # unlink returns EIO, the confirming fsync
        # persists the marker, and verification reads
        # fail. The uncertain denial mutation may have
        # replaced the visible state the grant proof
        # described, so it must invalidate that proof:
        # the fallback fails closed with denial durable
        # instead of recording a commit over a durable
        # marker.
        import builtins
        import errno
        from pathlib import Path
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        outcome["grant_overwrite_verified"] = True
        real_replace = os.replace
        real_open = builtins.open
        real_unlink = os.unlink
        real_read_text = NativeSupervisor._read_record_text
        record_paths = {self.state_path, self.commit_record_path,
                        self.init_marker_path,
                        self.quarantine_marker_path}

        def marker_rename_then_interrupt(src, dst, *args, **kwargs):
            result = real_replace(src, dst, *args, **kwargs)
            if self._arg_is(dst, self.quarantine_marker_path):
                raise KeyboardInterrupt(
                    "interrupt after marker rename (injected)")
            return result

        def marker_read_eio(path, mode="r", *args, **kwargs):
            if self._arg_is(path, self.quarantine_marker_path) \
                    and "b" in mode:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_open(path, mode, *args, **kwargs)

        real_os_open = os.open

        def marker_readback_eio(path, flags, *args, **kwargs):
            # The rename classification reads the
            # destination back through os.open inside
            # the pinned directory; EIO there leaves
            # the landing unproven, exactly like the
            # builtins.open read EIO above.
            if self._arg_is(path, self.quarantine_marker_path) \
                    and flags & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_os_open(path, flags, *args, **kwargs)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def record_read_eio(path, *args, **kwargs):
            if self._arg_in(path, record_paths):
                raise OSError(errno.EIO, "record read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    os, "replace", marker_rename_then_interrupt), \
                    mock.patch.object(builtins, "open", marker_read_eio), \
                    mock.patch.object(os, "unlink", commit_unlink_eio), \
                    mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(record_read_eio)):
                result = supervisor._fail_closed_after_unproven_commit(
                    1, attempt, "idle", "", outcome,
                    denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(outcome["grant_overwrite_verified"])
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_interrupt_after_grant_fsync_keeps_commit(self):
        # Sol r20 defect 2: denial already proven durable;
        # re-assertion verifies the replacement trio and
        # its directory fsync completes, and a
        # KeyboardInterrupt lands immediately before the
        # stale denial flag is cleared. The fsync's
        # completion is recorded in shared state at the
        # fsync itself, so the interrupt cannot turn the
        # durable grant into a reported failure: the
        # commit stands and claims grant.
        import inspect
        import sys
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        outcome["denial_classification_pending"] = False
        outcome["denial_durable"] = True
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._reassert_sealed_commit)
        flag_lines = [
            start + index for index, line in enumerate(source_lines)
            if '_record_grant_fsync_completion(' in line]
        self.assertTrue(flag_lines)
        # The durable-box recording after the fsync
        # rounds (later call sites record an earlier
        # proven grant fsync on the seal-standing
        # paths, which this scenario does not take).
        target_line = flag_lines[1]
        fired = []

        def tracer(frame, event, arg):
            if event == "line" and frame.f_lineno == target_line \
                    and frame.f_code.co_name == "_reassert_sealed_commit" \
                    and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt before stale flag cleared (injected)")
            return tracer

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            sys.settrace(tracer)
            try:
                result = supervisor._reassert_recorded(
                    1, attempt, "idle", "", outcome,
                    denial_unknown=False)
            finally:
                sys.settrace(None)
        finally:
            sink_local.box = None
        self.assertTrue(fired)
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_uncertain_mutation_interrupt_at_every_line_fails_closed(self):
        # Sol r21 defect: _record_uncertain_mutation set
        # denial_landed before clearing the grant proofs
        # and before marking the durability box, so a
        # KeyboardInterrupt at line 1784 left stale proofs
        # standing; the fallback absorbed the interrupt,
        # synced the marker, and recorded a commit over
        # it. The invalidation is now a single leading
        # update, and the fallback re-derives uncertainty
        # from its own interrupted mutation and from
        # marker visibility. Inject an interrupt at every
        # statement line of the helper: every injection
        # must fail closed with denial durable, never a
        # commit over the synced marker.
        import ast
        import builtins
        import errno
        import inspect
        import sys
        import textwrap
        from pathlib import Path
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._record_uncertain_mutation)
        tree = ast.parse(textwrap.dedent("".join(source_lines)))
        function = tree.body[0]
        docstring_lines = set()
        if function.body and isinstance(
                function.body[0], ast.Expr):
            docstring_lines = set(range(
                function.body[0].lineno,
                function.body[0].end_lineno + 1))
        # Statement lines reachable on the denial path:
        # the grant/else branches never execute here and
        # get their own injections in the grant-side
        # test below.
        denial_lines = set()
        for stmt in function.body:
            if stmt.lineno in docstring_lines:
                continue
            if isinstance(stmt, ast.If):
                denial_lines.add(stmt.lineno)
                for branch_stmt in stmt.body:
                    for node in ast.walk(branch_stmt):
                        if isinstance(node, ast.stmt):
                            denial_lines.add(node.lineno)
            else:
                denial_lines.add(stmt.lineno)
        target_lines = sorted(
            start + lineno - 1 for lineno in denial_lines)
        self.assertTrue(target_lines)
        real_replace = os.replace
        real_open = builtins.open
        real_unlink = os.unlink
        real_read_text = NativeSupervisor._read_record_text

        def marker_rename_then_interrupt(src, dst, *args, **kwargs):
            result = real_replace(src, dst, *args, **kwargs)
            if self._arg_is(dst, self.quarantine_marker_path):
                raise KeyboardInterrupt(
                    "interrupt after marker rename (injected)")
            return result

        def marker_read_eio(path, mode="r", *args, **kwargs):
            if self._arg_is(path, self.quarantine_marker_path) \
                    and "b" in mode:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_open(path, mode, *args, **kwargs)

        real_os_open = os.open

        def marker_readback_eio(path, flags, *args, **kwargs):
            # The rename classification reads the
            # destination back through os.open inside
            # the pinned directory; EIO there leaves
            # the landing unproven, exactly like the
            # builtins.open read EIO above.
            if self._arg_is(path, self.quarantine_marker_path) \
                    and flags & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_os_open(path, flags, *args, **kwargs)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def record_read_eio(path, *args, **kwargs):
            if str(path) in {self.state_path,
                             self.commit_record_path,
                             self.init_marker_path,
                             self.quarantine_marker_path}:
                raise OSError(errno.EIO, "record read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        for target_line in target_lines:
            with self.subTest(line=target_line):
                # Fresh directory per injection: the
                # previous iteration leaves a durable
                # quarantine marker behind.
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                self.lock_path = os.path.join(
                    tmp.name, "native.lock")
                self.state_path = self.lock_path + ".state.json"
                self.init_marker_path = \
                    self.state_path + ".init.json"
                self.quarantine_marker_path = \
                    self.state_path + ".quarantine.json"
                self.commit_record_path = \
                    self.state_path + ".commit.json"
                self.world = FakeWorld()
                self.clock = FakeClock()
                supervisor = self.supervisor()
                self.clean_run(supervisor)
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                outcome["grant_overwrite_verified"] = True
                fired = []

                def tracer(frame, event, arg,
                           target_line=target_line, fired=fired):
                    if event == "line" \
                            and frame.f_lineno == target_line \
                            and frame.f_code.co_name == \
                                "_record_uncertain_mutation" \
                            and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt inside uncertain-mutation "
                            "recording (injected)")
                    return tracer

                sink_local = NativeSupervisor._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "replace",
                            marker_rename_then_interrupt), \
                            mock.patch.object(
                                builtins, "open", marker_read_eio), \
                            mock.patch.object(
                                os, "open", marker_readback_eio), \
                            mock.patch.object(
                                os, "unlink", commit_unlink_eio), \
                            mock.patch.object(
                                NativeSupervisor, "_read_record_text", staticmethod(record_read_eio)):
                        sys.settrace(tracer)
                        try:
                            result = supervisor \
                                ._fail_closed_after_unproven_commit(
                                    1, attempt, "idle", "", outcome,
                                    denial_unknown=False)
                        finally:
                            sys.settrace(None)
                finally:
                    sink_local.box = None
                self.assertTrue(
                    fired, f"line {target_line} never executed")
                self.assertFalse(result)
                self.assertFalse(outcome["committed"])
                self.assertTrue(outcome["denial_durable"])
                self.assertTrue(
                    os.path.exists(self.quarantine_marker_path))

    def test_uncertain_mutation_inactive_sink_fails_closed(self):
        # Sol r21 inactive-sink probe: the same uncertain
        # denial rename, but the outcome is not installed
        # as the thread-local ambiguity sink. The helper
        # must still mark the durability box, and the
        # fallback must re-derive the uncertainty from
        # its own interrupted mutation and marker
        # visibility: classification fails closed instead
        # of recording a commit over the synced marker.
        import builtins
        import errno
        from pathlib import Path
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        outcome["grant_overwrite_verified"] = True
        real_replace = os.replace
        real_open = builtins.open
        real_unlink = os.unlink
        real_read_text = NativeSupervisor._read_record_text
        record_paths = {self.state_path, self.commit_record_path,
                        self.init_marker_path,
                        self.quarantine_marker_path}

        def marker_rename_then_interrupt(src, dst, *args, **kwargs):
            result = real_replace(src, dst, *args, **kwargs)
            if self._arg_is(dst, self.quarantine_marker_path):
                raise KeyboardInterrupt(
                    "interrupt after marker rename (injected)")
            return result

        def marker_read_eio(path, mode="r", *args, **kwargs):
            if self._arg_is(path, self.quarantine_marker_path) \
                    and "b" in mode:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_open(path, mode, *args, **kwargs)

        real_os_open = os.open

        def marker_readback_eio(path, flags, *args, **kwargs):
            # The rename classification reads the
            # destination back through os.open inside
            # the pinned directory; EIO there leaves
            # the landing unproven, exactly like the
            # builtins.open read EIO above.
            if self._arg_is(path, self.quarantine_marker_path) \
                    and flags & os.O_ACCMODE == os.O_RDONLY:
                raise OSError(errno.EIO, "marker read EIO (injected)")
            return real_os_open(path, flags, *args, **kwargs)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def record_read_eio(path, *args, **kwargs):
            if self._arg_in(path, record_paths):
                raise OSError(errno.EIO, "record read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = None
        with mock.patch.object(
                os, "replace", marker_rename_then_interrupt), \
                mock.patch.object(builtins, "open", marker_read_eio), \
                mock.patch.object(os, "unlink", commit_unlink_eio), \
                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(record_read_eio)):
            result = supervisor._fail_closed_after_unproven_commit(
                1, attempt, "idle", "", outcome,
                denial_unknown=False)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(outcome["grant_overwrite_verified"])
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_uncertain_grant_mutation_revokes_proofs_until_fresh_read(self):
        # Sol r21 grant-side note: an uncertain grant
        # rename can change visibility while an earlier
        # durable denial still governs replay, so it
        # revokes the grant proofs built before it and
        # blocks proof-based classification shortcuts
        # until fresh evidence rebuilds them. A grant
        # state rewrite lands under interrupt with its
        # destination read failing: avenues and verified
        # proof clear, grant_mutation_uncertain sets, and
        # the fallback — denial mutations proven not
        # landed, fsync completing, verification reads
        # failing — fails closed instead of classifying
        # by the revoked landing proof. A later
        # re-assertion whose re-read verifies the trio
        # supplies the fresh evidence and the commit
        # stands.
        import builtins
        import errno
        import inspect
        import sys
        from pathlib import Path
        # Grant-branch invalidation line: interrupt at
        # the grant sink.update itself. The trio write
        # loop re-records the uncertainty, so the
        # revocation must still be in effect afterwards.
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._record_uncertain_mutation)
        sink_update_lines = [
            start + index for index, line in enumerate(source_lines)
            if "sink.update({" in line]
        self.assertEqual(len(sink_update_lines), 2)
        grant_update_lines = [sink_update_lines[1]]
        real_replace = os.replace
        real_open = builtins.open
        real_unlink = os.unlink
        real_read_text = NativeSupervisor._read_record_text

        def scripted_replace(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.state_path):
                result = real_replace(src, dst, *args, **kwargs)
                raise KeyboardInterrupt(
                    "interrupt after state rename (injected)")
            if self._arg_is(dst, self.quarantine_marker_path):
                raise OSError(
                    errno.EIO, "marker rename EIO (injected)")
            return real_replace(src, dst, *args, **kwargs)

        def state_read_eio(path, mode="r", *args, **kwargs):
            if self._arg_is(path, self.state_path) and "b" in mode:
                raise OSError(errno.EIO, "state read EIO (injected)")
            return real_open(path, mode, *args, **kwargs)

        real_stat = os.stat

        def state_stat_eio(path, *args, **kwargs):
            # The state destination's identity is also
            # unobservable, so destination-state
            # re-derivation cannot prove the interrupted
            # rename landed either: the landing stays
            # genuinely unproven, which is this test's
            # premise. (Identity-proven landings are
            # covered by the re-derivation regressions.)
            if self._arg_is(path, self.state_path):
                raise OSError(errno.EIO, "state stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def record_read_eio(path, *args, **kwargs):
            if str(path) in {self.state_path,
                             self.commit_record_path,
                             self.init_marker_path,
                             self.quarantine_marker_path}:
                raise OSError(errno.EIO, "record read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        # The durability box is marked on every uncertain
        # recording, sink or no sink, so box-folding
        # callers see the uncertainty.
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        try:
            side_local.side = "grant"
            NativeSupervisor._record_uncertain_mutation()
            self.assertTrue(box["uncertain"])
            self.assertFalse(box["landed"])
            side_local.side = "denial"
            NativeSupervisor._record_uncertain_mutation()
            # Sol r28: an uncertain denial mutation
            # records uncertainty only — never a
            # landing a fsync could be proven to have
            # persisted.
            self.assertFalse(box["landed"])
            self.assertTrue(box["uncertain"])
        finally:
            side_local.side = None
            NativeSupervisor._durability_box_local.box = None
        supervisor = None
        outcome = None
        attempt = None
        for target_line in grant_update_lines:
            with self.subTest(line=target_line):
                tmp = tempfile.TemporaryDirectory()
                self.addCleanup(tmp.cleanup)
                self.lock_path = os.path.join(
                    tmp.name, "native.lock")
                self.state_path = self.lock_path + ".state.json"
                self.init_marker_path = \
                    self.state_path + ".init.json"
                self.quarantine_marker_path = \
                    self.state_path + ".quarantine.json"
                self.commit_record_path = \
                    self.state_path + ".commit.json"
                self.world = FakeWorld()
                self.clock = FakeClock()
                supervisor = self.supervisor()
                self.clean_run(supervisor)
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                outcome["grant_overwrite_verified"] = True
                outcome["grant_mutation_uncertain"] = False
                fired = []

                def tracer(frame, event, arg,
                           target_line=target_line, fired=fired):
                    if event == "line" \
                            and frame.f_lineno == target_line \
                            and frame.f_code.co_name == \
                                "_record_uncertain_mutation" \
                            and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt inside grant-uncertainty "
                            "recording (injected)")
                    return tracer

                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "replace", scripted_replace), \
                            mock.patch.object(
                                builtins, "open", state_read_eio), \
                            mock.patch.object(
                                os, "stat", state_stat_eio), \
                            mock.patch.object(
                                os, "unlink", commit_unlink_eio), \
                            mock.patch.object(
                                NativeSupervisor, "_read_record_text", staticmethod(record_read_eio)):
                        sys.settrace(tracer)
                        try:
                            trio = supervisor._reassert_trio_durably(
                                1, attempt, "idle", "")
                        finally:
                            sys.settrace(None)
                        self.assertTrue(fired)
                        # Sol r35 B1: the trio was never
                        # verified visible and its avenue
                        # proof is incomplete, so reads-fail
                        # exhaustion is unresolved, not a
                        # clean failure.
                        self.assertEqual(trio, "unresolved")
                        self.assertTrue(
                            outcome["grant_mutation_uncertain"])
                        self.assertFalse(
                            outcome["grant_overwrite_verified"])
                        self.assertFalse(
                            outcome["grant_overwrite_landed"])
                        self.assertNotIn(
                            "state", outcome["grant_avenues"])
                        result = supervisor \
                            ._fail_closed_after_unproven_commit(
                                1, attempt, "idle", "", outcome,
                                denial_unknown=False)
                        self.assertFalse(result)
                        self.assertFalse(outcome["committed"])
                        self.assertTrue(outcome["denial_durable"])
                finally:
                    sink_local.box = None
        # Fresh evidence: reads recover, re-assertion
        # verifies the trio by re-read, the uncertainty
        # clears, and the commit stands.
        sink_local.box = outcome
        try:
            result = supervisor._reassert_sealed_commit(
                1, attempt, "idle", "", outcome,
                denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["grant_mutation_uncertain"])
        self.assertFalse(outcome["denial_durable"])
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def _unlink_landed_mark_line(self):
        # Line of the success-path landing record in
        # _unlink_record: an interrupt delivered there
        # lands after os.unlink succeeded but before the
        # landing is recorded — the window Sol r22's
        # masked_unlink probe injected.
        import inspect
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._unlink_record)
        # The landed mark is the successful-path landed
        # classification: the last classification call
        # whose argument is "landed" (later classification
        # calls record uncertainty for other outcomes).
        candidates = [
            start + index for index, line in enumerate(source_lines)
            if '_record_mutation_classification(' in line
            and '"landed"' in "".join(
                source_lines[index:index + 4])]
        self.assertTrue(candidates)
        return candidates[-1]

    def _masked_unlink_fallback(self, supervisor, attempt, outcome,
                                install_sink):
        # Sol r22 masked_unlink, end to end: the fallback's
        # marker rename fails with its temp link intact
        # (proven not landed), the commit unlink then
        # succeeds but an interrupt lands before its
        # landing is recorded, the confirming fsync
        # persists the missing commit record, and
        # verification reads fail. The marker's proven
        # non-landing must not dismiss the unlink's
        # interruption: classification fails closed and
        # never records a commit replay denies (missing
        # commit record quarantines).
        import errno
        import sys
        target_line = self._unlink_landed_mark_line()
        real_replace = os.replace
        fired = []

        def marker_rename_rejected(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.quarantine_marker_path):
                raise OSError(
                    errno.EIO, "marker rename EIO (injected)")
            return real_replace(src, dst, *args, **kwargs)

        def tracer(frame, event, arg):
            if event == "line" \
                    and frame.f_lineno == target_line \
                    and frame.f_code.co_name == "_unlink_record" \
                    and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt at unlink landed mark (injected)")
            return tracer

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome if install_sink else None
        try:
            with mock.patch.object(
                    os, "replace", marker_rename_rejected), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                sys.settrace(tracer)
                try:
                    result = supervisor \
                        ._fail_closed_after_unproven_commit(
                            1, attempt, "idle", "", outcome,
                            denial_unknown=False)
                finally:
                    sys.settrace(None)
        finally:
            sink_local.box = None
        self.assertTrue(fired)
        return result

    def test_earlier_nonlanding_cannot_mask_interrupted_unlink(self):
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        result = self._masked_unlink_fallback(
            supervisor, attempt, outcome, install_sink=True)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(outcome["grant_overwrite_landed"])
        self.assertTrue(outcome["denial_landed"])
        # The unlink really landed and the marker really
        # did not: replay quarantines on the missing
        # commit record, agreeing with the raised reset.
        self.assertFalse(os.path.exists(self.commit_record_path))
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_nonlanding_masking_inactive_sink(self):
        # The same masking window with no outcome
        # installed as the ambiguity sink: per-mutation
        # dismissal reads the durability box alone, so
        # the fallback still fails closed.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        result = self._masked_unlink_fallback(
            supervisor, attempt, outcome, install_sink=False)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(outcome["grant_overwrite_landed"])
        self.assertFalse(os.path.exists(self.commit_record_path))
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_later_nonlanding_cannot_mask_interrupted_marker(self):
        # Symmetric masking window: the fallback's marker
        # rename lands but an interrupt preempts its
        # landing record, and the commit unlink then
        # provably does not land (EIO, record present).
        # The unlink's proven non-landing must not dismiss
        # the marker write's interruption: classification
        # fails closed with denial durable (the marker is
        # the visible state the confirming fsync
        # persisted), never a recorded commit.
        import errno
        import inspect
        import sys
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._write_json_atomic)
        # The landed mark is the successful-path landed
        # classification: the last classification call
        # whose argument is "landed" (later classification
        # calls record uncertainty for other outcomes).
        candidates = [
            start + index for index, line in enumerate(source_lines)
            if '_record_mutation_classification(' in line
            and '"landed"' in "".join(
                source_lines[index:index + 4])]
        self.assertTrue(candidates)
        target_line = candidates[-1]
        real_unlink = os.unlink
        fired = []

        def commit_unlink_rejected(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def tracer(frame, event, arg):
            if event == "line" \
                    and frame.f_lineno == target_line \
                    and frame.f_code.co_name == "_write_json_atomic" \
                    and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt at write landed mark (injected)")
            return tracer

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    os, "unlink", commit_unlink_rejected), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                sys.settrace(tracer)
                try:
                    result = supervisor \
                        ._fail_closed_after_unproven_commit(
                            1, attempt, "idle", "", outcome,
                            denial_unknown=False)
                finally:
                    sys.settrace(None)
        finally:
            sink_local.box = None
        self.assertTrue(fired)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(outcome["grant_overwrite_landed"])
        self.assertTrue(outcome["denial_landed"])
        # The marker really landed and the commit record
        # really survived: replay quarantines on the
        # marker, agreeing with the raised reset.
        self.assertTrue(os.path.exists(self.quarantine_marker_path))
        self.assertTrue(os.path.exists(self.commit_record_path))
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_mutation_classification_is_per_mutation(self):
        # Landing classification is tracked per mutation
        # (operation, target record, attempt): one
        # mutation's proven non-landing never proves
        # another mutation in the same box not landed —
        # not across targets (state write vs commit
        # write), not across operations (commit unlink
        # vs state unlink), and a stronger fact for the
        # same mutation is never downgraded.
        import errno
        import inspect
        import sys
        from pathlib import Path
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt = "a" * 32
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        box_local = NativeSupervisor._durability_box_local
        real_replace = os.replace
        real_unlink = os.unlink

        def state_rename_rejected(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.state_path):
                raise OSError(
                    errno.EIO, "state rename EIO (injected)")
            return real_replace(src, dst, *args, **kwargs)

        def commit_unlink_rejected(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def landed_mark_line(function):
            source_lines, start = inspect.getsourcelines(function)
            candidates = [
                start + index
                for index, line in enumerate(source_lines)
                if '_record_mutation_classification(' in line
                and '"landed"' in "".join(
                    source_lines[index:index + 4])]
            self.assertTrue(candidates)
            return candidates[-1]

        def interrupt_at(target_line, function_name):
            fired = []

            def tracer(frame, event, arg):
                if event == "line" \
                        and frame.f_lineno == target_line \
                        and frame.f_code.co_name == function_name \
                        and not fired:
                    fired.append(True)
                    raise KeyboardInterrupt(
                        "interrupt at landed mark (injected)")
                return tracer
            return tracer, fired

        box = {"landed": False, "durable": False}
        sink_local.box = {"generation": 1, "attempt": attempt}
        side_local.side = "denial"
        box_local.box = box
        try:
            # State write: rename rejected, temp survives
            # — proven not landed for THIS mutation.
            with mock.patch.object(
                    os, "replace", state_rename_rejected):
                with self.assertRaises(OSError):
                    supervisor._write_state_record(
                        "quarantined", "probe",
                        generation=1, attempt=attempt)
            self.assertTrue(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.state_path)))
            # Commit write: rename lands, interrupt at
            # the landed mark. The state write's proven
            # non-landing must not dismiss it.
            tracer, fired = interrupt_at(
                landed_mark_line(
                    NativeSupervisor._write_json_atomic),
                "_write_json_atomic")
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._write_commit_record(
                        1, attempt=attempt, sealed=True)
            finally:
                sys.settrace(None)
            self.assertTrue(fired)
            self.assertFalse(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.commit_record_path)))
            self.assertTrue(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.state_path)))
            # Commit unlink: rejected, record present —
            # proven not landed. State unlink: lands
            # under interrupt at the landed mark — the
            # commit unlink's non-landing must not
            # dismiss it either.
            with mock.patch.object(
                    os, "unlink", commit_unlink_rejected):
                landed, _durable = supervisor._unlink_record(
                    Path(self.commit_record_path))
            self.assertFalse(landed)
            self.assertTrue(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "unlink", Path(self.commit_record_path)))
            tracer, fired = interrupt_at(
                landed_mark_line(NativeSupervisor._unlink_record),
                "_unlink_record")
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._unlink_record(Path(self.state_path))
            finally:
                sys.settrace(None)
            self.assertTrue(fired)
            self.assertFalse(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "unlink", Path(self.state_path)))
            self.assertTrue(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "unlink", Path(self.commit_record_path)))
            # Precedence: a stronger fact for the same
            # mutation is never downgraded by a weaker
            # later record.
            key = NativeSupervisor._mutation_key(
                "write", Path(self.init_marker_path), attempt)
            NativeSupervisor._record_mutation_classification(
                box, key, "not_landed")
            self.assertTrue(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.init_marker_path)))
            NativeSupervisor._record_mutation_classification(
                box, key, "uncertain")
            self.assertFalse(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.init_marker_path)))
            NativeSupervisor._record_mutation_classification(
                box, key, "landed")
            NativeSupervisor._record_mutation_classification(
                box, key, "not_landed")
            self.assertFalse(
                NativeSupervisor._mutation_proven_not_landed(
                    box, "write", Path(self.init_marker_path)))
            self.assertEqual(box["mutations"][key], "landed")
        finally:
            box_local.box = None
            side_local.side = None
            sink_local.box = None

    def _classification_lines(self, state):
        # Lines the classification recording actually
        # executes for this state, collected by tracing
        # one recording: interrupt subTests target
        # exactly the statements an interrupt can
        # preempt on this recording path.
        import sys
        code = NativeSupervisor \
            ._record_mutation_classification.__func__.__code__
        lines = []

        def collector(frame, event, arg):
            if event == "line" and frame.f_code is code:
                lines.append(frame.f_lineno)
            return collector

        box = {"landed": False, "durable": False}
        key = ("write", "probe", "a" * 32)
        sys.settrace(collector)
        try:
            NativeSupervisor._record_mutation_classification(
                box, key, state)
        finally:
            sys.settrace(None)
        return sorted(set(lines))

    def _interrupt_classification(self, target_line, state, op):
        fired = []
        code = NativeSupervisor \
            ._record_mutation_classification.__func__.__code__

        def tracer(frame, event, arg):
            if event == "line" and frame.f_code is code \
                    and frame.f_lineno == target_line \
                    and frame.f_locals.get("state") == state \
                    and frame.f_locals.get("key", (None,))[0] == op \
                    and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt at classification recording "
                    "(injected)")
            return tracer
        return tracer, fired

    def _fresh_supervisor(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.lock_path = os.path.join(tmp.name, "native.lock")
        self.state_path = self.lock_path + ".state.json"
        self.init_marker_path = self.state_path + ".init.json"
        self.quarantine_marker_path = \
            self.state_path + ".quarantine.json"
        self.commit_record_path = self.state_path + ".commit.json"
        self.world = FakeWorld()
        self.clock = FakeClock()
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        return supervisor

    def _fallback_with_rejected_denial(self, supervisor, attempt,
                                       outcome, tracer=None):
        import errno
        import sys
        real_replace = os.replace
        real_unlink = os.unlink

        def marker_rename_rejected(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.quarantine_marker_path):
                raise OSError(
                    errno.EIO, "marker rename EIO (injected)")
            return real_replace(src, dst, *args, **kwargs)

        def commit_unlink_rejected(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    os, "replace", marker_rename_rejected), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_rejected), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                if tracer is not None:
                    sys.settrace(tracer)
                try:
                    return supervisor \
                        ._fail_closed_after_unproven_commit(
                            1, attempt, "idle", "", outcome,
                            denial_unknown=False)
                finally:
                    sys.settrace(None)
        finally:
            sink_local.box = None

    def test_not_landed_recording_interrupt_rederived(self):
        # Sol r23: the marker rename is rejected with its
        # temp link intact (proven not landed), the
        # commit unlink is rejected too, the confirming
        # fsync persists the sealed grant, and reads
        # fail. An interrupt at any statement of the
        # not_landed classification recording preempts
        # the record, but the marker's absence proves
        # the rename never landed: the fallback must
        # still resolve the grant, never record durable
        # denial over it.
        supervisor = self._fresh_supervisor()
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        result = self._fallback_with_rejected_denial(
            supervisor, attempt, outcome)
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        for target_line in self._classification_lines("not_landed"):
            with self.subTest(line=target_line):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                tracer, fired = self._interrupt_classification(
                    target_line, "not_landed", "write")
                result = self._fallback_with_rejected_denial(
                    supervisor, attempt, outcome, tracer)
                self.assertTrue(fired)
                self.assertTrue(result)
                self.assertTrue(outcome["committed"])
                self.assertFalse(outcome["denial_durable"])
                self.assertFalse(
                    os.path.exists(self.quarantine_marker_path))
                self.assertTrue(
                    os.path.exists(self.commit_record_path))
                self.assertEqual(
                    supervisor.status()["state"], "idle")

    def test_landed_recording_interrupt_rederived(self):
        # The marker rename lands; an interrupt at any
        # statement of its landed classification
        # recording loses the record, but the visible
        # marker proves the landing: the fallback fails
        # closed with denial durable, agreeing with
        # replay.
        import errno
        import sys
        for target_line in self._classification_lines("landed"):
            with self.subTest(line=target_line):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                real_unlink = os.unlink

                def commit_unlink_rejected(path, *args,
                                           **kwargs):
                    if self._arg_is(path, self.commit_record_path):
                        raise OSError(
                            errno.EIO,
                            "commit unlink EIO (injected)")
                    return real_unlink(path, *args, **kwargs)

                tracer, fired = self._interrupt_classification(
                    target_line, "landed", "write")
                sink_local = NativeSupervisor \
                    ._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "unlink", commit_unlink_rejected), \
                            mock.patch.object(
                                supervisor, "_load_state",
                                side_effect=OSError(
                                    "read EIO (injected)")):
                        sys.settrace(tracer)
                        try:
                            result = supervisor \
                                ._fail_closed_after_unproven_commit(
                                    1, attempt, "idle", "",
                                    outcome, denial_unknown=False)
                        finally:
                            sys.settrace(None)
                finally:
                    sink_local.box = None
                self.assertTrue(fired)
                self.assertFalse(result)
                self.assertFalse(outcome["committed"])
                self.assertTrue(outcome["denial_durable"])
                self.assertTrue(
                    os.path.exists(self.quarantine_marker_path))
                self.assertEqual(
                    supervisor.status()["state"], "quarantined")

    def test_unlink_landed_recording_interrupt_rederived(self):
        # The commit unlink lands; an interrupt at any
        # statement of its landed classification
        # recording loses the record, but the commit
        # record's absence proves the landing: the
        # fallback fails closed, never committing over
        # the missing commit record replay denies.
        for target_line in self._classification_lines("landed"):
            with self.subTest(line=target_line):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                tracer, fired = self._interrupt_classification(
                    target_line, "landed", "unlink")
                # Marker rename rejected, commit unlink
                # allowed to land:
                import errno
                import sys
                real_replace = os.replace

                def marker_rename_rejected(src, dst, *args,
                                           **kwargs):
                    if self._arg_is(dst, self.quarantine_marker_path):
                        raise OSError(
                            errno.EIO,
                            "marker rename EIO (injected)")
                    return real_replace(src, dst, *args, **kwargs)

                sink_local = NativeSupervisor \
                    ._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "replace", marker_rename_rejected), \
                            mock.patch.object(
                                supervisor, "_load_state",
                                side_effect=OSError(
                                    "read EIO (injected)")):
                        sys.settrace(tracer)
                        try:
                            result = supervisor \
                                ._fail_closed_after_unproven_commit(
                                    1, attempt, "idle", "",
                                    outcome, denial_unknown=False)
                        finally:
                            sys.settrace(None)
                finally:
                    sink_local.box = None
                self.assertTrue(fired)
                self.assertFalse(result)
                self.assertFalse(outcome["committed"])
                self.assertTrue(outcome["denial_durable"])
                self.assertFalse(
                    os.path.exists(self.commit_record_path))
                self.assertEqual(
                    supervisor.status()["state"], "quarantined")

    def test_uncertain_recording_interrupt_rederived(self):
        # The marker rename's landing is genuinely
        # unobservable: rename rejected, destination and
        # temp stats fail, so the mutation layer records
        # uncertainty. An interrupt at any statement of
        # that recording still fails closed — the
        # marker's unobservable destination proves
        # nothing dismissible — but uncertainty never
        # resolves as durable denial (Sol r29): the
        # classification stays pending for a retry
        # whose stats can settle the landing.
        import errno
        import sys
        for target_line in self._classification_lines("uncertain"):
            with self.subTest(line=target_line):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                real_replace = os.replace
                real_unlink = os.unlink
                real_stat = os.stat

                def marker_rename_rejected(src, dst, *args,
                                           **kwargs):
                    if self._arg_is(dst, self.quarantine_marker_path):
                        raise OSError(
                            errno.EIO,
                            "marker rename EIO (injected)")
                    return real_replace(src, dst, *args, **kwargs)

                def commit_unlink_rejected(path, *args,
                                           **kwargs):
                    if self._arg_is(path, self.commit_record_path):
                        raise OSError(
                            errno.EIO,
                            "commit unlink EIO (injected)")
                    return real_unlink(path, *args, **kwargs)

                def marker_stat_eio(path, *args, **kwargs):
                    if self._arg_is(path, self.quarantine_marker_path) \
                            or ".quarantine.json.tmp" in str(path):
                        raise OSError(
                            errno.EIO, "marker stat EIO (injected)")
                    return real_stat(path, *args, **kwargs)

                tracer, fired = self._interrupt_classification(
                    target_line, "uncertain", "write")
                sink_local = NativeSupervisor \
                    ._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "replace", marker_rename_rejected), \
                            mock.patch.object(
                                os, "unlink",
                                commit_unlink_rejected), \
                            mock.patch.object(
                                os, "stat", marker_stat_eio), \
                            mock.patch.object(
                                supervisor, "_load_state",
                                side_effect=OSError(
                                    "read EIO (injected)")):
                        sys.settrace(tracer)
                        try:
                            result = supervisor \
                                ._fail_closed_after_unproven_commit(
                                    1, attempt, "idle", "",
                                    outcome, denial_unknown=False)
                        finally:
                            sys.settrace(None)
                finally:
                    sink_local.box = None
                self.assertTrue(fired)
                self.assertFalse(result)
                self.assertFalse(outcome["committed"])
                self.assertFalse(outcome["denial_durable"])
                self.assertTrue(
                    outcome["denial_classification_pending"])

    def test_grant_landing_rederived_by_identity(self):
        # Grant-side symmetry: the trio state rename
        # lands under interrupt with its content read
        # failing, so the mutation layer records
        # uncertainty and revokes the proofs. The
        # destination identity changed, proving the
        # rename landed: the avenue is re-derived, the
        # revocation this mutation caused is undone,
        # and the fallback's landing proof resolves
        # the grant under failing reads.
        import builtins
        import errno
        from pathlib import Path
        supervisor = self._fresh_supervisor()
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        outcome["grant_avenues"] = {
            "init", "commit", "marker_absent"}
        outcome["grant_overwrite_landed"] = False
        real_replace = os.replace
        real_open = builtins.open
        real_unlink = os.unlink
        real_read_text = NativeSupervisor._read_record_text

        def scripted_replace(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.state_path):
                result = real_replace(src, dst, *args, **kwargs)
                raise KeyboardInterrupt(
                    "interrupt after state rename (injected)")
            if self._arg_is(dst, self.quarantine_marker_path):
                raise OSError(
                    errno.EIO, "marker rename EIO (injected)")
            return real_replace(src, dst, *args, **kwargs)

        def state_read_eio(path, mode="r", *args, **kwargs):
            if self._arg_is(path, self.state_path) and "b" in mode:
                raise OSError(errno.EIO, "state read EIO (injected)")
            return real_open(path, mode, *args, **kwargs)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def record_read_eio(path, *args, **kwargs):
            if str(path) in {self.state_path,
                             self.commit_record_path,
                             self.init_marker_path,
                             self.quarantine_marker_path}:
                raise OSError(errno.EIO, "record read EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    os, "replace", scripted_replace), \
                    mock.patch.object(
                        builtins, "open", state_read_eio), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        NativeSupervisor, "_read_record_text", staticmethod(record_read_eio)):
                trio = supervisor._reassert_trio_durably(
                    1, attempt, "idle", "")
                self.assertEqual(trio, "clean_failure")
                self.assertIn("state", outcome["grant_avenues"])
                self.assertFalse(
                    outcome["grant_mutation_uncertain"])
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        1, attempt, "idle", "", outcome,
                        denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_rollback_landing_rederived_by_identity(self):
        # Rollback: the marker avenue lands but an
        # interrupt preempts its classification
        # recording, and every other avenue is rejected.
        # The marker's changed destination identity
        # re-derives the landing, so the confirming
        # fsync proves the denial durable instead of
        # the outcome flipping to a seal-stands success
        # on a lost record.
        import errno
        import sys
        for target_line in self._classification_lines("landed"):
            with self.subTest(line=target_line):
                supervisor = self._fresh_supervisor()
                real_replace = os.replace
                real_unlink = os.unlink

                def only_marker_lands(src, dst, *args, **kwargs):
                    if self._arg_is(dst, self.quarantine_marker_path):
                        return real_replace(
                            src, dst, *args, **kwargs)
                    raise OSError(
                        errno.EIO, "rename EIO (injected)")

                def unlink_rejected(path, *args, **kwargs):
                    raise OSError(
                        errno.EIO, "unlink EIO (injected)")

                tracer, fired = self._interrupt_classification(
                    target_line, "landed", "write")
                restore_box = {}
                with mock.patch.object(
                        os, "replace", only_marker_lands), \
                        mock.patch.object(
                            os, "unlink", unlink_rejected):
                    sys.settrace(tracer)
                    try:
                        restored, durable = supervisor \
                            ._restore_quarantine_visibility(
                                "probe", 1, "a" * 32,
                                supervisor._attempt,
                                restore_box=restore_box)
                    finally:
                        sys.settrace(None)
                self.assertTrue(fired)
                self.assertTrue(restored)
                self.assertTrue(durable)
                self.assertTrue(restore_box["durable_denial"])
                self.assertTrue(
                    os.path.exists(self.quarantine_marker_path))

    def test_marker_stat_eio_never_reports_denial_over_grant(self):
        # Sol r24 defect 1: both fallback denial mutations
        # are proven not landed, the confirming fsync
        # completes over the sealed grant, and verification
        # reads fail. A marker stat failure in the
        # destination re-derivation proves neither presence
        # nor absence, so it must not flip the outcome to
        # durable denial: the grant resolves identically
        # whether the marker is observed absent or its
        # stat fails.
        import errno
        for stat_fault in (False, "marker", "commit"):
            with self.subTest(stat_fault=stat_fault):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                real_replace = os.replace
                real_unlink = os.unlink
                real_stat = os.stat
                fsync_done = []

                def marker_rename_rejected(src, dst, *args,
                                           **kwargs):
                    if self._arg_is(dst, self.quarantine_marker_path):
                        raise OSError(
                            errno.EIO,
                            "marker rename EIO (injected)")
                    return real_replace(src, dst, *args, **kwargs)

                def commit_unlink_rejected(path, *args,
                                           **kwargs):
                    if self._arg_is(path, self.commit_record_path):
                        raise OSError(
                            errno.EIO,
                            "commit unlink EIO (injected)")
                    return real_unlink(path, *args, **kwargs)

                def marker_stat_after_fsync(path, *args,
                                            **kwargs):
                    fault_path = {
                        "marker": self.quarantine_marker_path,
                        "commit": self.commit_record_path,
                    }.get(stat_fault)
                    if fault_path is not None and fsync_done \
                            and self._arg_is(path, fault_path):
                        raise OSError(
                            errno.EIO,
                            "destination stat EIO (injected)")
                    return real_stat(path, *args, **kwargs)

                real_fsync_dir = supervisor._fsync_dir

                def fsync_then_fault(path):
                    real_fsync_dir(path)
                    fsync_done.append(True)

                sink_local = NativeSupervisor \
                    ._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "replace",
                            marker_rename_rejected), \
                            mock.patch.object(
                                os, "unlink",
                                commit_unlink_rejected), \
                            mock.patch.object(
                                os, "stat",
                                marker_stat_after_fsync), \
                            mock.patch.object(
                                supervisor, "_fsync_dir",
                                fsync_then_fault), \
                            mock.patch.object(
                                supervisor, "_load_state",
                                side_effect=OSError(
                                    "read EIO (injected)")):
                        result = supervisor \
                            ._fail_closed_after_unproven_commit(
                                1, attempt, "idle", "",
                                outcome, denial_unknown=False)
                finally:
                    sink_local.box = None
                self.assertTrue(fsync_done)
                self.assertTrue(result)
                self.assertTrue(outcome["committed"])
                self.assertFalse(outcome["denial_durable"])
                self.assertEqual(
                    supervisor.status()["state"], "idle")
                self.clean_run(supervisor)

    def test_snapshot_interrupt_never_skips_rollback_avenues(self):
        # Sol r24 defect 2 (rollback): an interrupt during
        # the first avenue's snapshot — at its destination
        # stat, at its grant-proof snapshot, or at both
        # the stat and the write that follows — must not
        # skip the independent denial avenues. The
        # snapshot failure leaves the identity unknown
        # and the avenue proceeds; the marker and state
        # writes are still attempted and the rollback
        # outcome is recorded as completed only because
        # avenues actually ran.
        for injection in ("stat", "snapshot", "stat+write"):
            with self.subTest(injection=injection):
                supervisor = self._fresh_supervisor()
                real_stat = os.stat
                real_replace = os.replace
                fired = []
                writes = {"marker": 0, "state": 0}

                def stat_interrupt_once(path, *args, **kwargs):
                    if injection != "snapshot" \
                            and self._arg_is(path, self.quarantine_marker_path) \
                            and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt at identity snapshot "
                            "(injected)")
                    return real_stat(path, *args, **kwargs)

                real_snapshot = NativeSupervisor \
                    ._snapshot_grant_proofs.__func__

                def snapshot_interrupt_once(cls, sink):
                    if injection == "snapshot" and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt at proof snapshot "
                            "(injected)")
                    return real_snapshot(cls, sink)

                def marker_write_interrupt(src, dst, *args,
                                           **kwargs):
                    if injection == "stat+write" \
                            and self._arg_is(dst, self.quarantine_marker_path):
                        raise KeyboardInterrupt(
                            "interrupt at marker write "
                            "(injected)")
                    return real_replace(src, dst, *args,
                                        **kwargs)

                real_marker_write = \
                    supervisor._write_quarantine_marker
                real_state_write = \
                    supervisor._write_state_record

                def counting_marker_write(*args, **kwargs):
                    writes["marker"] += 1
                    return real_marker_write(*args, **kwargs)

                def counting_state_write(*args, **kwargs):
                    writes["state"] += 1
                    return real_state_write(*args, **kwargs)

                restore_box = {}
                with mock.patch.object(
                        os, "stat", stat_interrupt_once), \
                        mock.patch.object(
                            os, "replace",
                            marker_write_interrupt), \
                        mock.patch.object(
                            NativeSupervisor,
                            "_snapshot_grant_proofs",
                            classmethod(
                                snapshot_interrupt_once)), \
                        mock.patch.object(
                            supervisor,
                            "_write_quarantine_marker",
                            counting_marker_write), \
                        mock.patch.object(
                            supervisor, "_write_state_record",
                            counting_state_write):
                    restored, durable = supervisor \
                        ._restore_quarantine_visibility(
                            "probe", 1, "a" * 32,
                            supervisor._attempt,
                            restore_box=restore_box)
                self.assertTrue(fired)
                self.assertGreaterEqual(writes["marker"], 1)
                self.assertGreaterEqual(writes["state"], 1)
                self.assertTrue(restored)
                self.assertTrue(durable)
                self.assertTrue(restore_box["completed"])
                self.assertTrue(restore_box["durable_denial"])
                if injection != "stat+write":
                    self.assertTrue(os.path.exists(
                        self.quarantine_marker_path))

    def test_snapshot_interrupt_never_skips_grant_mutations(self):
        # Sol r24 defect 2 (grant loop): an interrupt
        # during a trio mutation's snapshot — at its
        # destination stat or at its grant-proof
        # snapshot — must not abort the remaining grant
        # mutations. The snapshot failure leaves the
        # identity unknown, the write proceeds, and the
        # trio still lands durably with every avenue
        # recorded.
        for injection in ("stat", "snapshot"):
            with self.subTest(injection=injection):
                supervisor = self._fresh_supervisor()
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                outcome["grant_avenues"] = {
                    "init", "commit", "marker_absent"}
                outcome["grant_overwrite_landed"] = False
                real_stat = os.stat
                fired = []

                def stat_interrupt_once(path, *args, **kwargs):
                    if injection == "stat" \
                            and self._arg_is(path, self.state_path) \
                            and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt at identity snapshot "
                            "(injected)")
                    return real_stat(path, *args, **kwargs)

                real_snapshot = NativeSupervisor \
                    ._snapshot_grant_proofs.__func__

                def snapshot_interrupt_once(cls, sink):
                    if injection == "snapshot" and not fired:
                        fired.append(True)
                        raise KeyboardInterrupt(
                            "interrupt at proof snapshot "
                            "(injected)")
                    return real_snapshot(cls, sink)

                sink_local = NativeSupervisor \
                    ._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            os, "stat", stat_interrupt_once), \
                            mock.patch.object(
                                NativeSupervisor,
                                "_snapshot_grant_proofs",
                                classmethod(
                                    snapshot_interrupt_once)):
                        trio = supervisor \
                            ._reassert_trio_durably(
                                1, attempt, "idle", "")
                finally:
                    sink_local.box = None
                self.assertTrue(fired)
                self.assertEqual(trio, "durable")
                self.assertIn("state", outcome["grant_avenues"])
                self.assertFalse(
                    outcome["grant_mutation_uncertain"])
                self.assertEqual(
                    supervisor.status()["state"], "idle")
                self.clean_run(supervisor)

    def test_third_interrupt_never_skips_rollback_avenues(self):
        # Sol r25 defect 1: the marker write is
        # interrupted, the recovery's _box_landed fold is
        # interrupted, and the outer guard's fold is
        # interrupted at its first line. The remaining
        # independent avenues must still run: the state
        # write lands durably and the rollback outcome
        # records denial_unknown instead of escaping
        # after one marker attempt with zero state
        # writes.
        import linecache
        import sys
        supervisor = self._fresh_supervisor()
        writes = {"marker": 0, "state": 0}
        real_marker_write = supervisor._write_quarantine_marker
        real_state_write = supervisor._write_state_record
        real_box_landed = NativeSupervisor._box_landed.__func__
        state = {"box_raised": False, "fold_raised": False}

        def marker_write_interrupt_once(*args, **kwargs):
            writes["marker"] += 1
            if writes["marker"] == 1:
                raise KeyboardInterrupt(
                    "interrupt at marker write (injected)")
            return real_marker_write(*args, **kwargs)

        def counting_state_write(*args, **kwargs):
            writes["state"] += 1
            return real_state_write(*args, **kwargs)

        def box_landed_interrupt_once(cls, box):
            if not state["box_raised"]:
                state["box_raised"] = True
                raise KeyboardInterrupt(
                    "interrupt at recovery fold (injected)")
            return real_box_landed(cls, box)

        def tracer(frame, event, arg):
            if frame.f_code.co_name in (
                    "_restore_quarantine_visibility",
                    "_rollback_write_avenue"):
                if event == "line" and state["box_raised"] \
                        and not state["fold_raised"] \
                        and linecache.getline(
                            frame.f_code.co_filename,
                            frame.f_lineno).strip() == \
                        'if box.get("durable"):':
                    state["fold_raised"] = True
                    raise KeyboardInterrupt(
                        "interrupt at outer fold (injected)")
                return tracer
            return None

        restore_box = {}
        escaped = None
        with mock.patch.object(
                supervisor, "_write_quarantine_marker",
                marker_write_interrupt_once), \
                mock.patch.object(
                    supervisor, "_write_state_record",
                    counting_state_write), \
                mock.patch.object(
                    NativeSupervisor, "_box_landed",
                    classmethod(box_landed_interrupt_once)):
            sys.settrace(tracer)
            try:
                restored, durable = supervisor \
                    ._restore_quarantine_visibility(
                        "probe", 1, "a" * 32,
                        supervisor._attempt,
                        restore_box=restore_box)
            except BaseException as exc:
                escaped = exc
            finally:
                sys.settrace(None)
        self.assertTrue(state["box_raised"])
        self.assertTrue(state["fold_raised"])
        self.assertIsNone(escaped)
        self.assertGreaterEqual(writes["state"], 1)
        self.assertTrue(restored)
        self.assertTrue(durable)
        self.assertTrue(restore_box["denial_unknown"])
        self.assertTrue(restore_box["completed"])
        self.assertTrue(restore_box["durable_denial"])

    def test_interrupt_before_first_avenue_never_completed(self):
        # Sol r25 defect 2: an interrupt delivered before
        # any avenue's write is attempted — at the
        # durability-box creation of every avenue — runs
        # zero writes, so the rollback must not report
        # completed. The reset decision still reaches
        # the post-seal reassertion branch and commits
        # when reassertion records the commit.
        supervisor = self._fresh_supervisor()
        writes = {"marker": 0, "state": 0}
        real_marker_write = supervisor._write_quarantine_marker
        real_state_write = supervisor._write_state_record

        def counting_marker_write(*args, **kwargs):
            writes["marker"] += 1
            return real_marker_write(*args, **kwargs)

        def counting_state_write(*args, **kwargs):
            writes["state"] += 1
            return real_state_write(*args, **kwargs)

        class RaisingBoxLocal:
            # Interrupts every avenue at its durability
            # box registration, before any write is
            # attempted; clearing the box stays allowed.
            def __init__(self):
                self._box = None

            @property
            def box(self):
                return self._box

            @box.setter
            def box(self, value):
                if value is not None:
                    raise KeyboardInterrupt(
                        "interrupt before avenue write "
                        "(injected)")
                self._box = value

        restore_box = {}
        escaped = None
        with mock.patch.object(
                supervisor, "_write_quarantine_marker",
                counting_marker_write), \
                mock.patch.object(
                    supervisor, "_write_state_record",
                    counting_state_write), \
                mock.patch.object(
                    NativeSupervisor,
                    "_durability_box_local",
                    RaisingBoxLocal()):
            try:
                restored, durable = supervisor \
                    ._restore_quarantine_visibility(
                        "probe", 1, "a" * 32,
                        supervisor._attempt,
                        restore_box=restore_box)
            except BaseException as exc:
                escaped = exc
        self.assertIsNone(escaped)
        self.assertEqual(writes, {"marker": 0, "state": 0})
        self.assertFalse(restored)
        self.assertFalse(durable)
        self.assertFalse(restore_box["completed"])

        attempt, outcome = \
            self._grant_proven_by_landings_outcome(supervisor)

        def fake_reassert_recorded(generation, attempt_,
                                   target_state, target_detail,
                                   outcome_box=None,
                                   denial_unknown=False):
            outcome_box["committed"] = True
            outcome_box["denial_classification_pending"] = \
                False
            return True

        with mock.patch.object(
                supervisor, "_reassert_recorded",
                fake_reassert_recorded), \
                mock.patch.object(
                    NativeSupervisor,
                    "_durability_box_local",
                    RaisingBoxLocal()):
            result = supervisor._decide_reset_failure(
                outcome)
        self.assertTrue(result)
        self.assertEqual(outcome["decision"], "commit")

    def test_marker_unlink_enoent_recording_interrupt(self):
        # Sol r25 defect 3: the grant marker unlink
        # returns ENOENT (marker already absent) and
        # recording the marker_absent avenue is
        # interrupted inside the FileNotFoundError
        # handler. The adjacent BaseException handler
        # cannot catch exceptions raised inside that
        # handler, so the recording must be guarded:
        # uncertainty is recorded, the loop retries,
        # and the trio still lands durably.
        supervisor = self._fresh_supervisor()
        attempt, outcome = \
            self._grant_proven_by_landings_outcome(supervisor)
        outcome["grant_avenues"] = {
            "init", "state", "commit"}
        outcome["grant_overwrite_landed"] = False
        real_record = NativeSupervisor \
            ._record_landed_mutation.__func__
        fired = []

        def record_interrupt_once(cls, avenue=None,
                                  dir_identity=None):
            if avenue == "marker_absent" and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt at marker_absent recording "
                    "(injected)")
            return real_record(cls, avenue,
                               dir_identity=dir_identity)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    NativeSupervisor,
                    "_record_landed_mutation",
                    classmethod(record_interrupt_once)):
                trio = supervisor._reassert_trio_durably(
                    1, attempt, "idle", "")
        finally:
            sink_local.box = None
        self.assertTrue(fired)
        self.assertEqual(trio, "durable")
        self.assertIn("marker_absent",
                      outcome["grant_avenues"])
        self.assertFalse(outcome["grant_mutation_uncertain"])
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_completed_rollback_fsync_survives_merge_interrupts(self):
        # Sol r26 defect: the marker rollback fsync
        # completes (denial is the durable state), later
        # denial mutations are rejected, the grant rewrite
        # lands visibly, and every later directory fsync
        # fails EIO. The helper's durability proof reaches
        # the reset decision only through the caller's
        # tuple merge, so an interrupt at the merge, at
        # the caller's guard assignment after an
        # interrupted helper return, or at the helper's
        # recovery fold plus the guard assignment loses
        # the completed fsync: the decision commits and
        # live claims grant while reboot replay of the
        # last durable snapshot quarantines. The completed
        # denial fsync must be on record independently of
        # the helper's return and the caller's merge, so
        # every interrupt point fails closed: reset
        # raises, live claims deny, and replay denies.
        import linecache
        import stat
        import sys
        from pathlib import Path
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync = os.fsync
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_box_landed = NativeSupervisor._box_landed.__func__

        for case in ("merge", "guard_line", "fold_then_guard"):
            with self.subTest(case=case):
                restarted = self._corrupt_init_with_idle_state()
                real_unlink_record = restarted._unlink_record
                real_avenue = restarted._rollback_write_avenue
                durable = {"snapshot": self._durable_snapshot(
                    record_paths)}
                syncs = {"count": 0}
                fired = {"verification": False, "marker_fsync": False,
                         "merge": False, "helper": False,
                         "write_interrupt": False, "box_fold": False,
                         "outer_fold": False, "guard": False}

                def injected_fsync(fd):
                    if not stat.S_ISDIR(os.fstat(fd).st_mode):
                        return real_fsync(fd)
                    syncs["count"] += 1
                    if syncs["count"] > 8:
                        raise OSError(
                            "directory fsync EIO (injected)")
                    result = real_fsync(fd)
                    durable["snapshot"] = self._durable_snapshot(
                        record_paths)
                    if syncs["count"] == 8:
                        fired["marker_fsync"] = True
                    return result

                def interrupt_verification_read(path, *args,
                                                **kwargs):
                    if syncs["count"] >= 7 \
                            and self._arg_is(path, self.state_path) \
                            and not fired["verification"]:
                        fired["verification"] = True
                        raise KeyboardInterrupt
                    return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

                def denial_write_rejected(path, payload):
                    side = getattr(
                        NativeSupervisor._mutation_side_local,
                        "side", None)
                    if fired["marker_fsync"] and side == "denial":
                        raise OSError(
                            "denial mutation rejected (injected)")
                    return real_write(path, payload)

                def denial_unlink_rejected(path):
                    side = getattr(
                        NativeSupervisor._mutation_side_local,
                        "side", None)
                    if fired["marker_fsync"] and side == "denial":
                        raise OSError(
                            "denial unlink rejected (injected)")
                    return real_unlink_record(path)

                def avenue_return_interrupted(path, write):
                    result = real_avenue(path, write)
                    if not fired["helper"]:
                        fired["helper"] = True
                        raise KeyboardInterrupt(
                            "interrupt at helper return (injected)")
                    return result

                real_marker_write = \
                    restarted._write_quarantine_marker

                def marker_write_then_interrupt(*args, **kwargs):
                    result = real_marker_write(*args, **kwargs)
                    if syncs["count"] >= 7 \
                            and not fired["write_interrupt"]:
                        fired["write_interrupt"] = True
                        raise KeyboardInterrupt(
                            "interrupt after marker fsync "
                            "(injected)")
                    return result

                def box_landed_interrupted(cls, box):
                    if fired["write_interrupt"] \
                            and not fired["box_fold"]:
                        fired["box_fold"] = True
                        raise KeyboardInterrupt(
                            "interrupt at recovery fold (injected)")
                    return real_box_landed(cls, box)

                def tracer(frame, event, arg):
                    name = frame.f_code.co_name
                    if name not in ("_restore_quarantine_visibility",
                                    "_rollback_write_avenue"):
                        return None
                    if event == "line":
                        text = linecache.getline(
                            frame.f_code.co_filename,
                            frame.f_lineno).strip()
                        if case == "merge" \
                                and name == \
                                "_restore_quarantine_visibility" \
                                and text.startswith(
                                    "restored, durable_denial,") \
                                and fired["marker_fsync"] \
                                and not fired["merge"]:
                            fired["merge"] = True
                            raise KeyboardInterrupt(
                                "interrupt at tuple merge "
                                "(injected)")
                        if case == "fold_then_guard" \
                                and name == "_rollback_write_avenue" \
                                and text == 'if box.get("durable"):' \
                                and fired["box_fold"] \
                                and not fired["outer_fold"]:
                            fired["outer_fold"] = True
                            raise KeyboardInterrupt(
                                "interrupt at outer fold "
                                "(injected)")
                        if case in ("guard_line", "fold_then_guard") \
                                and name == \
                                "_restore_quarantine_visibility" \
                                and text == "denial_unknown = True" \
                                and (fired["helper"]
                                     or fired["outer_fold"]) \
                                and not fired["guard"]:
                            fired["guard"] = True
                            raise KeyboardInterrupt(
                                "interrupt at guard assignment "
                                "(injected)")
                    return tracer

                class RearmingBoxLocal:
                    # Raising inside a trace function disables
                    # tracing, so after the outer-fold interrupt
                    # the avenue's finally (box cleared here)
                    # re-arms tracing on the live frames before
                    # the caller's guard line executes.
                    def __init__(self):
                        self._box = None

                    @property
                    def box(self):
                        return self._box

                    @box.setter
                    def box(self, value):
                        self._box = value
                        if value is None and fired["outer_fold"] \
                                and not fired["guard"]:
                            frame = sys._getframe(1)
                            while frame is not None:
                                if frame.f_code.co_name in (
                                        "_restore_quarantine_"
                                        "visibility",
                                        "_rollback_write_avenue"):
                                    frame.f_trace = tracer
                                frame = frame.f_back
                            sys.settrace(tracer)

                real_decide = restarted._decide_reset_failure_inner
                decision_seen = {}

                def decide_spy(outcome_box):
                    result = real_decide(outcome_box)
                    decision_seen["result"] = result
                    decision_seen["box"] = {
                        k: v for k, v in outcome_box.items()
                        if k != "denial_unknown_dirs"}
                    return result

                patches = [
                    mock.patch.object(
                        restarted, "_decide_reset_failure_inner",
                        decide_spy),
                    mock.patch("os.fsync", injected_fsync),
                    mock.patch.object(
                        NativeSupervisor, "_read_record_text", staticmethod(interrupt_verification_read)),
                    mock.patch.object(
                        NativeSupervisor, "_write_json_atomic",
                        staticmethod(denial_write_rejected)),
                    mock.patch.object(
                        restarted, "_unlink_record",
                        denial_unlink_rejected),
                ]
                if case == "guard_line":
                    patches.append(mock.patch.object(
                        restarted, "_rollback_write_avenue",
                        avenue_return_interrupted))
                if case == "fold_then_guard":
                    patches.append(mock.patch.object(
                        restarted, "_write_quarantine_marker",
                        marker_write_then_interrupt))
                    patches.append(mock.patch.object(
                        NativeSupervisor, "_box_landed",
                        classmethod(box_landed_interrupted)))
                    patches.append(mock.patch.object(
                        NativeSupervisor, "_durability_box_local",
                        RearmingBoxLocal()))
                for patcher in patches:
                    patcher.start()
                try:
                    sys.settrace(tracer)
                    try:
                        with self.assertRaises(KeyboardInterrupt):
                            restarted.operator_reset(
                                "init marker corrupt; reinspected")
                    finally:
                        sys.settrace(None)
                finally:
                    for patcher in reversed(patches):
                        patcher.stop()
                self.assertTrue(fired["verification"])
                self.assertTrue(fired["marker_fsync"])
                if case == "merge":
                    self.assertTrue(fired["merge"])
                elif case == "guard_line":
                    self.assertTrue(fired["helper"])
                    self.assertTrue(fired["guard"])
                else:
                    self.assertTrue(fired["write_interrupt"])
                    self.assertTrue(fired["box_fold"])
                    self.assertTrue(fired["outer_fold"])
                    self.assertTrue(fired["guard"])
                fresh = self.supervisor()
                self.assertEqual(fresh.status()["state"],
                                 "quarantined")
                with self.assertRaises(QuarantinedError):
                    fresh.acquire_lease(horizon_ticks=4)
                self.assertFalse(self._replay_grants(
                    durable["snapshot"], record_paths))
                fresh.operator_reset(
                    "interrupt investigated; reinspected")
                self.clean_run(fresh)

    def test_denial_fsync_proof_superseded_only_by_grant_fsync(self):
        # Controls for the shared denial-fsync proof
        # (Sol r26 fix): a completed denial fsync
        # governs the fallback decision until a grant
        # fsync completes over a verified trio. With
        # the grant fsync completing, the commit stands
        # and replay grants; with every later fsync
        # failing EIO, the denial stands even though
        # the grant rewrite landed visibly and the
        # proof survives only in the shared fsync box
        # (its recording preempted) — replay of the
        # last durable snapshot denies, and live
        # claims must agree.
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        for case in ("grant_supersedes", "denial_stands"):
            with self.subTest(case=case):
                supervisor = self.supervisor()
                self.clean_run(supervisor)
                attempt = "a" * 32
                # Denial persisted durably: marker write
                # plus its directory fsync complete.
                supervisor._write_quarantine_marker(
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains "
                    "quarantined",
                    generation=1, attempt=attempt)
                durable = {"snapshot": self._durable_snapshot(
                    record_paths)}
                # Grant rewrite lands visibly, fsyncs
                # deferred: replay still follows the
                # denial fsync until a grant fsync
                # completes.
                deferred = NativeSupervisor._dir_fsync_deferred
                deferred.depth = getattr(deferred, "depth", 0) + 1
                try:
                    supervisor._write_init_marker(
                        1, attempt=attempt)
                    supervisor._write_state_record(
                        "idle", "", generation=1, attempt=attempt)
                    supervisor._write_commit_record(
                        1, attempt=attempt, sealed=True)
                    os.unlink(self.quarantine_marker_path)
                finally:
                    deferred.depth -= 1
                outcome = {
                    "state": "landed", "generation": 1,
                    "attempt": attempt, "committed_generation": 0,
                    "committed_attempt": supervisor._attempt,
                    "target_state": "idle", "target_detail": "",
                    "denial_landed": True, "denial_unknown": False,
                    "denial_unknown_dirs": set(),
                    "denial_classification_pending": False,
                    "grant_avenues": {"init", "state", "commit",
                                      "marker_absent"},
                    "grant_overwrite_landed": True,
                    "grant_overwrite_verified": False,
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "committed": False}
                if case == "grant_supersedes":
                    outcome.update({
                        "denial_fsync_completed": True,
                        "denial_fsync_generation": 1,
                        "denial_fsync_covered": [
                            "write:quarantine"],
                        "denial_durable": True})
                else:
                    # Recording preempted: only the shared
                    # fsync box carries the completion.
                    outcome.update({
                        "denial_fsync_completed": False,
                        "denial_durable": False,
                        "denial_fsync_box": {
                            "durable": True,
                            "fsync_dir_identity": (
                                os.stat(os.path.dirname(
                                    self.state_path)).st_dev,
                                os.stat(os.path.dirname(
                                    self.state_path)).st_ino),
                            "mutations": {
                                ("write", "quarantine",
                                 attempt): "landed"},
                            "mutation_dirs": {
                                ("write", "quarantine",
                                 attempt): (
                                    os.stat(os.path.dirname(
                                        self.state_path)).st_dev,
                                    os.stat(os.path.dirname(
                                        self.state_path)).st_ino)}}})

                def tracking_fsync(parent):
                    result = real_fsync_dir(parent)
                    durable["snapshot"] = self._durable_snapshot(
                        record_paths)
                    return result

                def eio_fsync(parent):
                    raise SupervisorError(
                        "directory fsync EIO (injected)")

                def grant_only_fsync(parent):
                    # Fallback denial fsyncs fail EIO; only
                    # the grant fsync over the verified
                    # trio (its box shared into the
                    # outcome before it runs) completes.
                    if outcome.get("grant_fsync_box") is \
                            NativeSupervisor \
                            ._active_durability_box() \
                            and outcome.get("grant_fsync_box"):
                        return tracking_fsync(parent)
                    return eio_fsync(parent)

                sink_local = NativeSupervisor._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    with mock.patch.object(
                            NativeSupervisor, "_fsync_dir",
                            staticmethod(
                                grant_only_fsync
                                if case == "grant_supersedes"
                                else eio_fsync)):
                        result = supervisor \
                            ._fail_closed_after_unproven_commit(
                                1, attempt, "idle", "", outcome)
                finally:
                    sink_local.box = None
                fresh = self.supervisor()
                if case == "grant_supersedes":
                    self.assertTrue(result)
                    self.assertTrue(outcome["committed"])
                    self.assertFalse(outcome["denial_durable"])
                    self.assertEqual(
                        fresh.status()["state"], "idle")
                    self.assertTrue(self._replay_grants(
                        durable["snapshot"], record_paths))
                    self.clean_run(fresh)
                else:
                    self.assertFalse(result)
                    self.assertFalse(outcome["committed"])
                    self.assertTrue(outcome["denial_durable"])
                    self.assertEqual(
                        fresh.status()["state"], "quarantined")
                    with self.assertRaises(QuarantinedError):
                        fresh.acquire_lease(horizon_ticks=4)
                    self.assertFalse(self._replay_grants(
                        durable["snapshot"], record_paths))
                    fresh.operator_reset(
                        "fsync failure investigated; reinspected")
                    self.clean_run(fresh)

    def test_fallback_grant_fsync_supersedes_recorded_denial_proof(
            self):
        # Sol r27B defect 1: denial is recorded durable
        # (completed denial fsync, covered mutations),
        # then every grant avenue lands visibly. The
        # fallback's denial mutations are rejected and
        # its confirming fsync completes, persisting the
        # grant. Both grant classifications — the
        # readable sealed trio and, when reads fail,
        # complete-avenues landing proof — must record
        # the grant completion and supersede the older
        # denial fsync proof; clearing only
        # ``denial_durable`` leaves the stale proof for
        # the commit guard to refuse the commit over
        # the grant replay follows.
        import errno
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_unlink = os.unlink
        for case in ("readable_trio", "landing_proof"):
            with self.subTest(case=case):
                supervisor = self.supervisor()
                self.clean_run(supervisor)
                attempt, outcome = \
                    self._grant_proven_by_landings_outcome(
                        supervisor)
                outcome.update({
                    "denial_classification_pending": False,
                    "denial_durable": True,
                    "denial_fsync_completed": True,
                    "denial_fsync_generation": 1,
                    "denial_fsync_covered": [
                        "write:quarantine"],
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "committed": False})
                durable = {"snapshot": None}

                def tracking_fsync(parent):
                    result = real_fsync_dir(parent)
                    durable["snapshot"] = \
                        self._durable_snapshot(record_paths)
                    return result

                def commit_unlink_eio(path, *args, **kwargs):
                    if self._arg_is(path, self.commit_record_path):
                        raise OSError(
                            errno.EIO,
                            "commit unlink EIO (injected)")
                    return real_unlink(path, *args, **kwargs)

                patches = [
                    mock.patch.object(
                        NativeSupervisor, "_fsync_dir",
                        staticmethod(tracking_fsync)),
                    mock.patch.object(
                        supervisor, "_write_quarantine_marker",
                        side_effect=OSError(
                            "marker write rejected")),
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio)]
                if case == "landing_proof":
                    patches.append(mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")))
                sink_local = \
                    NativeSupervisor._ambiguity_sink_local
                sink_local.box = outcome
                try:
                    for patcher in patches:
                        patcher.start()
                    try:
                        result = supervisor \
                            ._fail_closed_after_unproven_commit(
                                1, attempt, "idle", "",
                                outcome)
                    finally:
                        for patcher in reversed(patches):
                            patcher.stop()
                finally:
                    sink_local.box = None
                self.assertTrue(result)
                self.assertTrue(outcome["committed"])
                self.assertFalse(outcome["denial_durable"])
                self.assertFalse(
                    outcome["denial_fsync_completed"])
                self.assertTrue(
                    outcome["grant_fsync_completed"])
                self.assertFalse(
                    NativeSupervisor._denial_fsync_proven(
                        outcome))
                fresh = self.supervisor()
                self.assertEqual(fresh.status()["state"], "idle")
                self.assertTrue(self._replay_grants(
                    durable["snapshot"], record_paths))
                self.clean_run(fresh)

    def test_box_only_denial_proof_survives_later_failed_fsyncs(
            self):
        # Sol r27B defect 2: a completed denial fsync
        # whose recording was preempted leaves its proof
        # only in the shared fsync box. Grant avenues
        # then land visibly, the fallback's denial
        # mutations are rejected, and every fallback
        # fsync and verification read fails EIO — with
        # the real _fsync_dir running, so its box
        # sharing executes. The later fsyncs must not
        # erase the surviving box proof: denial stands,
        # replay of the last durable snapshot denies,
        # and no commit is recorded.
        import errno
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt = "a" * 32
        supervisor._write_quarantine_marker(
            "operator reset could not durably clear "
            "quarantine evidence; world remains quarantined",
            generation=1, attempt=attempt)
        durable_snapshot = self._durable_snapshot(record_paths)
        deferred = NativeSupervisor._dir_fsync_deferred
        deferred.depth = getattr(deferred, "depth", 0) + 1
        try:
            supervisor._write_init_marker(1, attempt=attempt)
            supervisor._write_state_record(
                "idle", "", generation=1, attempt=attempt)
            supervisor._write_commit_record(
                1, attempt=attempt, sealed=True)
            os.unlink(self.quarantine_marker_path)
        finally:
            deferred.depth -= 1
        outcome = {
            "state": "landed", "generation": 1,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": supervisor._attempt,
            "target_state": "idle", "target_detail": "",
            "denial_landed": True, "denial_unknown": False,
            "denial_unknown_dirs": set(),
            "denial_classification_pending": False,
            "denial_fsync_completed": False,
            "denial_durable": False,
            "denial_fsync_box": {
                "durable": True,
                "fsync_dir_identity": (
                    os.stat(os.path.dirname(
                        self.state_path)).st_dev,
                    os.stat(os.path.dirname(
                        self.state_path)).st_ino),
                "mutations": {
                    ("write", "quarantine", attempt):
                        "landed"},
                "mutation_dirs": {
                    ("write", "quarantine", attempt): (
                        os.stat(os.path.dirname(
                            self.state_path)).st_dev,
                        os.stat(os.path.dirname(
                            self.state_path)).st_ino)}},
            "grant_avenues": {"init", "state", "commit",
                              "marker_absent"},
            "grant_overwrite_landed": True,
            "grant_overwrite_verified": False,
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "committed": False}
        real_unlink = os.unlink
        real_fsync = os.fsync
        import stat as stat_module

        def dir_fsync_eio(fd):
            # Directory fsyncs fail EIO (the real
            # _fsync_dir sharing and retry logic runs);
            # file fsyncs still complete so record
            # writes can land visibly.
            if stat_module.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(
                    errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "fsync", dir_fsync_eio), \
                    mock.patch.object(
                        supervisor, "_write_quarantine_marker",
                        side_effect=OSError(
                            "marker write rejected")), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(outcome))
        # The reset failed closed: this supervisor's
        # state denies and replay of the durable
        # snapshot denies (storage rejected the marker
        # write, so the visible trio remains on disk
        # until the reset below lands).
        self.assertEqual(supervisor._state, "quarantined")
        self.assertFalse(self._replay_grants(
            durable_snapshot, record_paths))
        # Recovery: with storage healthy, a fresh
        # supervisor reads the visible trio and runs.
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.clean_run(fresh)

    def test_fallback_grant_proof_survives_recording_interrupt(
            self):
        # Sol r28 defect 1: the fallback classified its
        # completed confirming fsync as a grant (the
        # re-read verified the sealed trio), but the
        # fsync box stayed registered denial-side until
        # _record_grant_fsync_completion's update ran.
        # A KeyboardInterrupt on that update line, with
        # every later read and fsync failing EIO, lost
        # the grant proof: _reassert_recorded returned
        # False over the grant the fsync persisted. The
        # classification witness is now recorded in
        # shared state before the grant recording runs
        # (the re-read records the box it classified),
        # so the recovery handler proves the grant
        # fsync from shared state and records the
        # commit exactly as the success path would.
        import errno
        import inspect
        import stat as stat_module
        import sys
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = \
            self._grant_proven_by_landings_outcome(
                supervisor)
        outcome.update({
            "denial_durable": True,
            "denial_fsync_covered": ["write:quarantine"],
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "committed": False})
        durable = {"snapshot": None}
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_unlink = os.unlink
        real_fsync = os.fsync
        real_load_state = supervisor._load_state
        fired = []

        def tracking_fsync(parent):
            result = real_fsync_dir(parent)
            durable["snapshot"] = \
                self._durable_snapshot(record_paths)
            return result

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def dir_fsync_eio_after_interrupt(fd):
            if fired and stat_module.S_ISDIR(
                    os.fstat(fd).st_mode):
                raise OSError(
                    errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def load_state_eio_after_interrupt():
            if fired:
                raise OSError(
                    errno.EIO, "read EIO (injected)")
            return real_load_state()

        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._record_grant_fsync_completion)
        update_lines = [
            start + index
            for index, line in enumerate(source_lines)
            if "sink.update({" in line]
        self.assertEqual(len(update_lines), 1)
        target_line = update_lines[0]

        def tracer(frame, event, arg):
            if event == "line" \
                    and frame.f_lineno == target_line \
                    and frame.f_code.co_name == \
                    "_record_grant_fsync_completion" \
                    and not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt on grant recording "
                    "(injected)")
            return tracer

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    NativeSupervisor, "_fsync_dir",
                    staticmethod(tracking_fsync)), \
                    mock.patch.object(
                        supervisor,
                        "_write_quarantine_marker",
                        side_effect=OSError(
                            "marker write rejected")), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        os, "fsync",
                        dir_fsync_eio_after_interrupt), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        load_state_eio_after_interrupt):
                sys.settrace(tracer)
                try:
                    # Phase 1: the fallback classifies
                    # its completed fsync as a grant and
                    # the interrupt preempts the grant
                    # recording's update.
                    with self.assertRaises(KeyboardInterrupt):
                        supervisor \
                            ._fail_closed_after_unproven_commit(
                                1, attempt, "idle", "",
                                outcome)
                finally:
                    sys.settrace(None)
                self.assertTrue(fired)
                self.assertFalse(outcome["committed"])
                # Phase 2: recovery with every later
                # read and fsync failing EIO. The grant
                # proof recorded before the interrupt
                # resolves the pending classification,
                # so the commit stands on the fsync
                # that already persisted the grant.
                result = supervisor._reassert_recorded(
                    1, attempt, "idle", "", outcome,
                    denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertFalse(
            outcome["denial_classification_pending"])
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(outcome))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        self.clean_run(fresh)

    def test_uncertain_only_box_never_proves_durable_denial(
            self):
        # Sol r28 defect 2: _record_uncertain_mutation
        # set the box's aggregate ``landed`` even when
        # the only keyed classification was uncertain,
        # so the retained-box scan promoted an
        # uncertain mutation — a rejected commit unlink
        # whose immediate stat failed, while the grant
        # still stands — to proven durable denial after
        # a confirming fsync. An uncertain-only box now
        # proves nothing: the fsync over it records no
        # denial proof, classification stays resolved,
        # and the grant stands. A landed denial
        # mutation in the box still proves durable
        # denial after the same fsync (control), and
        # the grant-side symmetric case — an uncertain
        # grant mutation — never proves a grant fsync.
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt = "a" * 32
        dir_stat = os.stat(os.path.dirname(self.state_path))
        record_dir_identity = (dir_stat.st_dev, dir_stat.st_ino)
        sink = {
            "state": "landed", "generation": 1,
            "attempt": attempt,
            "record_dir_identity": record_dir_identity,
            "denial_classification_pending": False,
            "denial_durable": False,
            "denial_fsync_completed": False,
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "grant_mutation_uncertain": False,
            "committed": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        box_local = NativeSupervisor._durability_box_local
        sink_local.box = sink
        try:
            # Uncertain-only denial box + confirming
            # fsync: no denial proof.
            box = {"landed": False, "durable": False}
            box_local.box = box
            side_local.side = "denial"
            NativeSupervisor._record_uncertain_mutation(
                ("unlink", "commit", attempt))
            self.assertFalse(box["landed"])
            self.assertTrue(box["uncertain"])
            NativeSupervisor._fsync_dir(
                os.path.dirname(self.state_path))
            self.assertTrue(box["durable"])
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(sink))
            self.assertFalse(
                NativeSupervisor._classification_unresolved(
                    sink))
            # Control: a landed denial mutation in the
            # box proves durable denial after the fsync.
            landed_box = {"landed": False, "durable": False}
            box_local.box = landed_box
            NativeSupervisor._record_mutation_classification(
                landed_box, ("write", "quarantine", attempt),
                "landed",
                dir_identity=record_dir_identity)
            NativeSupervisor._fsync_dir(
                os.path.dirname(self.state_path))
            self.assertTrue(
                NativeSupervisor._denial_fsync_proven(sink))
            # Grant-side symmetric case: an uncertain
            # grant mutation never proves a grant fsync,
            # even over a completed fsync.
            grant_sink = {
                "generation": 1, "attempt": attempt,
                "record_dir_identity": record_dir_identity,
                "grant_mutation_uncertain": False,
                "grant_fsync_completed": False,
                "grant_fsync_box": {},
                "grant_avenues": {"init", "state", "commit",
                                  "marker_absent"},
                "grant_overwrite_landed": True,
                "grant_avenues_complete_seq": 1,
                "grant_event_seq": 1}
            sink_local.box = grant_sink
            grant_box = {"landed": False, "durable": False}
            box_local.box = grant_box
            side_local.side = "grant"
            NativeSupervisor._record_uncertain_mutation(
                ("write", "state", attempt))
            NativeSupervisor._fsync_dir(
                os.path.dirname(self.state_path))
            self.assertIsNone(
                NativeSupervisor._grant_fsync_proven(
                    grant_sink))
        finally:
            side_local.side = None
            box_local.box = None
            sink_local.box = None
        self.clean_run(supervisor)

    def test_unrelated_directory_fsync_mints_no_proof(
            self):
        # Sol r29 defect 1: _fsync_dir stamped a
        # denial-side box with the grant-event sequence
        # for ANY directory it synced, and the grant
        # proof accepted the box without checking which
        # directory the fsync persisted — a real fsync
        # of an unrelated directory superseded durable
        # denial. Boxes now carry the synced
        # directory's identity and proofs accept only
        # the record directory's: the unrelated fsync
        # mints neither a grant proof nor a denial
        # proof, while the record directory's own
        # fsync still proves both (controls).
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt = "a" * 32
        state_dir = os.path.dirname(self.state_path)
        other_dir = os.path.join(self.tmp.name, "other")
        os.mkdir(other_dir)
        dir_stat = os.stat(state_dir)
        record_dir_identity = (dir_stat.st_dev, dir_stat.st_ino)
        sink = {
            "generation": 1, "attempt": attempt,
            "record_dir_identity": record_dir_identity,
            "denial_durable": True,
            "denial_fsync_completed": True,
            "denial_fsync_covered": ["write:quarantine"],
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "grant_mutation_uncertain": False,
            "grant_avenues": set(),
            "grant_event_seq": 0,
            "grant_avenues_complete_seq": 0,
            "committed": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        box_local = NativeSupervisor._durability_box_local
        sink_local.box = sink
        try:
            side_local.side = "grant"
            for avenue in sorted(
                    NativeSupervisor._GRANT_AVENUES):
                NativeSupervisor._record_landed_mutation(
                    avenue)
            self.assertIsNone(
                NativeSupervisor._grant_fsync_proven(sink))
            self.assertTrue(
                NativeSupervisor._denial_fsync_proven(sink))
            # Unrelated directory fsync, denial-side box:
            # no grant proof minted, denial stays proven.
            box = {"landed": False, "durable": False}
            box_local.box = box
            side_local.side = "denial"
            NativeSupervisor._fsync_dir(other_dir)
            self.assertTrue(box["durable"])
            self.assertIsNone(
                NativeSupervisor._grant_fsync_proven(sink))
            self.assertTrue(
                NativeSupervisor._denial_fsync_proven(sink))
            # Control: the record directory's own fsync
            # proves the grant over the complete avenues.
            state_box = {"landed": False, "durable": False}
            box_local.box = state_box
            NativeSupervisor._fsync_dir(state_dir)
            self.assertIsNotNone(
                NativeSupervisor._grant_fsync_proven(sink))
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(sink))
            # Denial side symmetric: a landed denial
            # mutation's unrelated fsync records no
            # denial proof; the record directory's does.
            denial_sink = {
                "generation": 1, "attempt": attempt,
                "record_dir_identity": record_dir_identity,
                "denial_durable": False,
                "denial_fsync_completed": False,
                "grant_fsync_completed": False,
                "grant_fsync_box": {},
                "grant_mutation_uncertain": False,
                "committed": False}
            sink_local.box = denial_sink
            denial_box = {"landed": False, "durable": False}
            box_local.box = denial_box
            NativeSupervisor._record_mutation_classification(
                denial_box, ("write", "quarantine", attempt),
                "landed",
                dir_identity=record_dir_identity)
            NativeSupervisor._fsync_dir(other_dir)
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(
                    denial_sink))
            self.assertFalse(
                denial_sink["denial_fsync_completed"])
            NativeSupervisor._fsync_dir(state_dir)
            self.assertTrue(
                NativeSupervisor._denial_fsync_proven(
                    denial_sink))
        finally:
            side_local.side = None
            box_local.box = None
            sink_local.box = None
        self.clean_run(supervisor)

    def test_fallback_unresolved_marker_stays_pending(
            self):
        # Sol r29 defect 2: the fallback's re-derived
        # ``landed`` included unresolved mutations, so
        # a marker write interrupted with its stat
        # failing counted as landed; the confirming
        # fsync then recorded resolved durable denial
        # and cleared the classification even though
        # the marker never landed and replay grants
        # over the sealed trio. An unresolved mutation
        # now keeps the classification pending with
        # ambiguity recorded — never denial_durable —
        # and a clean retry settles it.
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        record_paths = self._record_paths()
        real_unlink = os.unlink
        real_stat = os.stat

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def marker_stat_eio(path, *args, **kwargs):
            if self._arg_is(path, self.quarantine_marker_path):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_write_quarantine_marker",
                    side_effect=KeyboardInterrupt), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        os, "stat", marker_stat_eio), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertTrue(
            outcome["denial_classification_pending"])
        self.assertTrue(outcome["denial_unknown"])
        # The marker never landed and the confirming
        # fsync persisted the sealed trio: replay
        # grants, so resolved denial would have
        # reported the opposite of the durable state.
        self.assertTrue(self._replay_grants(
            self._durable_snapshot(record_paths),
            record_paths))
        # The world itself was never quarantined on
        # disk: a clean run proceeds over the trio.
        self.clean_run(supervisor)

    def test_failed_record_fsync_inherits_no_unrelated_completion(
            self):
        # Sol r30 defect 1: _fsync_dir overwrote the
        # shared box's directory identity before
        # syncing while retaining durable=True from an
        # unrelated directory's completed fsync, so a
        # record-directory fsync failing EIO on every
        # attempt recorded denial completion under the
        # new identity from the stale bit. Completion
        # is per directory identity now: the failed
        # record sync proves nothing, on either side,
        # while a completing record sync still does
        # (controls).
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt = "a" * 32
        state_dir = os.path.dirname(self.state_path)
        other_dir = os.path.join(self.tmp.name, "other")
        os.mkdir(other_dir)
        dir_stat = os.stat(state_dir)
        record_dir_identity = (dir_stat.st_dev, dir_stat.st_ino)
        sink = {
            "generation": 1, "attempt": attempt,
            "record_dir_identity": record_dir_identity,
            "denial_durable": False,
            "denial_fsync_completed": False,
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "grant_mutation_uncertain": False,
            "committed": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        box_local = NativeSupervisor._durability_box_local
        sink_local.box = sink
        try:
            box = {"landed": False, "durable": False}
            box_local.box = box
            side_local.side = "denial"
            NativeSupervisor._record_mutation_classification(
                box, ("write", "quarantine", attempt),
                "landed",
                dir_identity=record_dir_identity)
            NativeSupervisor._fsync_dir(other_dir)
            self.assertTrue(box["durable"])
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(sink))
            with mock.patch.object(
                    os, "fsync",
                    side_effect=OSError(
                        errno.EIO, "fsync EIO (injected)")):
                with self.assertRaises(SupervisorError):
                    NativeSupervisor._fsync_dir(state_dir)
            self.assertFalse(box["durable"])
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(sink))
            self.assertFalse(sink["denial_durable"])
            self.assertFalse(sink["denial_fsync_completed"])
            # Control: the record directory's own
            # completing fsync proves the denial.
            NativeSupervisor._fsync_dir(state_dir)
            self.assertTrue(box["durable"])
            self.assertTrue(
                NativeSupervisor._denial_fsync_proven(sink))
            # Grant side symmetric: a grant box whose
            # unrelated fsync completed proves no grant
            # when the record sync then fails.
            grant_box = {"landed": False, "durable": False}
            grant_sink = {
                "generation": 1, "attempt": attempt,
                "record_dir_identity": record_dir_identity,
                "denial_durable": False,
                "denial_fsync_completed": False,
                "grant_fsync_completed": False,
                "grant_fsync_box": grant_box,
                "grant_mutation_uncertain": False,
                "committed": False}
            sink_local.box = grant_sink
            box_local.box = grant_box
            side_local.side = "grant"
            NativeSupervisor._fsync_dir(other_dir)
            self.assertTrue(grant_box["durable"])
            with mock.patch.object(
                    os, "fsync",
                    side_effect=OSError(
                        errno.EIO, "fsync EIO (injected)")):
                with self.assertRaises(SupervisorError):
                    NativeSupervisor._fsync_dir(state_dir)
            self.assertFalse(grant_box["durable"])
            self.assertIsNone(
                NativeSupervisor._grant_fsync_proven(
                    grant_sink))
            NativeSupervisor._fsync_dir(state_dir)
            self.assertIsNotNone(
                NativeSupervisor._grant_fsync_proven(
                    grant_sink))
        finally:
            side_local.side = None
            box_local.box = None
            sink_local.box = None
        self.clean_run(supervisor)

    def _replace_state_dir(self):
        # Move the record directory aside and put a
        # fresh directory at its path, returning the
        # moved-aside path for restoration.
        orig = self.tmp.name + "-orig"
        os.rename(self.tmp.name, orig)
        os.mkdir(self.tmp.name)
        return orig

    def _restore_state_dir(self, orig):
        import shutil
        shutil.rmtree(self.tmp.name, ignore_errors=True)
        if os.path.isdir(orig):
            os.rename(orig, self.tmp.name)

    def test_fallback_replacement_after_fsync_open_stays_pending(
            self):
        # Sol r30 defect 2, first direction: the
        # confirming fsync opens directory A, the
        # record path is replaced with B before the
        # fallback stats it, and B's missing commit
        # read as a landing while A's raw durable bit
        # recorded denial_durable. The durability
        # decision now requires the pinned identity,
        # the fsync box identity, and the inspected
        # directory identity to agree: a replacement
        # leaves the classification pending, never
        # resolved as durable denial.
        import stat as stat_module
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        real_fsync = os.fsync
        replaced = []
        orig_holder = []

        def replacing_fsync(fd):
            if not replaced and stat_module.S_ISDIR(
                    os.fstat(fd).st_mode):
                replaced.append(True)
                orig_holder.append(self._replace_state_dir())
            return real_fsync(fd)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    os, "fsync", replacing_fsync):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
            if orig_holder:
                self._restore_state_dir(orig_holder[0])
        self.assertTrue(replaced)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertTrue(
            outcome["denial_classification_pending"])
        self.assertTrue(outcome["denial_unknown"])

    def test_fallback_replacement_before_fsync_open_stays_pending(
            self):
        # Sol r30 defect 2, reverse direction: the
        # decision pins directory A, the path is
        # replaced before the fallback's fsync opens
        # it, so the fsync syncs B and the fallback
        # stats B. The denial-box scan rejected B's
        # box, but the fallback's direct durable
        # write bypassed that check. The direct write
        # now goes through the same identity
        # agreement: pending, never denial_durable.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        real_write_marker = supervisor._write_quarantine_marker
        orig_holder = []

        def replacing_write_marker(*args, **kwargs):
            if not orig_holder:
                orig_holder.append(self._replace_state_dir())
            return real_write_marker(*args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_write_quarantine_marker",
                    side_effect=replacing_write_marker):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
            if orig_holder:
                self._restore_state_dir(orig_holder[0])
        self.assertTrue(orig_holder)
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertTrue(
            outcome["denial_classification_pending"])
        self.assertTrue(outcome["denial_unknown"])

    def test_fallback_same_directory_control_resolves_durable(
            self):
        # Control for the replacement regressions:
        # with no replacement, the pinned, fsync-box,
        # and inspected identities agree, and the
        # fallback still resolves durable denial.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            result = supervisor \
                ._fail_closed_after_unproven_commit(
                    1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        self.assertFalse(
            outcome["denial_classification_pending"])

    def _grant_proven_by_landings_outcome(self, supervisor):
        # Records for Sol r19's probes, on a real
        # supervisor: the attempt trio (init, idle state,
        # sealed commit at generation 1) is visible and
        # the quarantine marker is absent — every grant
        # avenue landed after the rollback denial — while
        # the outcome box records that denial landing.
        attempt = "a" * 32
        supervisor._write_init_marker(1, attempt=attempt)
        supervisor._write_state_record(
            "idle", "", generation=1, attempt=attempt)
        supervisor._write_commit_record(
            1, attempt=attempt, sealed=True)
        if os.path.exists(self.quarantine_marker_path):
            os.unlink(self.quarantine_marker_path)
        outcome = {
            "state": "landed", "generation": 1,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": supervisor._attempt,
            "target_state": "idle", "target_detail": "",
            "denial_landed": True, "denial_unknown": False,
            "denial_unknown_dirs": set(),
            "denial_fsync_completed": True,
            "denial_classification_pending": True,
            "denial_durable": False,
            "grant_avenues": {"init", "state", "commit",
                              "marker_absent"},
            "grant_overwrite_landed": True,
            "grant_overwrite_verified": False,
            "committed": False}
        return attempt, outcome

    def test_pending_classification_grant_proven_by_landings(self):
        # Sol r19 defect 1: classification pending, all
        # four grant avenues proven landed, both fallback
        # denial mutations rejected, the confirming fsync
        # completes over the grant, and verification reads
        # fail. The completed sync persisted the grant, so
        # the classification must resolve as a grant: the
        # commit stands and denial_durable is never
        # recorded over the grant the fsync persisted.
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        real_unlink = os.unlink

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_write_quarantine_marker",
                    side_effect=OSError("marker write rejected")), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError("read EIO (injected)")):
                result = supervisor._fail_closed_after_unproven_commit(
                    1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertTrue(outcome["committed"])
        self.assertFalse(outcome["denial_durable"])
        self.assertFalse(outcome["denial_classification_pending"])
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_proven_durable_denial_blocks_commit_recording(self):
        # Sol r19 defect 2: a retry enters the fallback
        # with denial already proven durable and no
        # classification pending; denial mutations and
        # fsyncs fail cleanly and verification is
        # unreadable. Standing on the landed seal must
        # not record a commit beside the proven denial:
        # the fallback fails, committed stays False, and
        # _record_commit_stands refuses outright.
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._grant_proven_by_landings_outcome(
            supervisor)
        outcome["denial_classification_pending"] = False
        outcome["denial_durable"] = True
        outcome["denial_fsync_completed"] = False
        real_unlink = os.unlink

        def commit_unlink_eio(path, *args, **kwargs):
            if self._arg_is(path, self.commit_record_path):
                raise OSError(errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_write_quarantine_marker",
                    side_effect=OSError("marker write rejected")), \
                    mock.patch.object(
                        os, "unlink", commit_unlink_eio), \
                    mock.patch.object(
                        NativeSupervisor, "_fsync_dir",
                        side_effect=OSError("sync failed cleanly")), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError("read EIO (injected)")):
                result = supervisor._fail_closed_after_unproven_commit(
                    1, attempt, "idle", "", outcome)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])
        # The choke point itself refuses while denial
        # stands proven durable, and re-asserts denial
        # visibly so live claims agree with replay.
        sink_local.box = outcome
        try:
            self.assertFalse(supervisor._record_commit_stands(
                1, attempt, "idle", "", outcome))
        finally:
            sink_local.box = None
        self.assertFalse(outcome["committed"])
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset(
            "proven denial investigated; reinspected")
        self.clean_run(supervisor)

    def test_reassert_recorded_rejects_success_beside_proven_denial(self):
        # Sol r19 defect 2, post-check: a re-assertion
        # success return beside a denial already proven
        # durable (no classification pending) is never a
        # recorded commit. The recording is cleared and
        # the re-assertion reports failure.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._pending_classification_outcome(
            supervisor)
        outcome["denial_classification_pending"] = False
        outcome["denial_durable"] = True

        def fake_reassert(generation, attempt_, target_state,
                          target_detail, outcome_box=None,
                          denial_unknown=False):
            outcome_box["committed"] = True
            return True

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_reassert_sealed_commit",
                    fake_reassert):
                result = supervisor._reassert_recorded(
                    1, attempt, "idle", "", outcome,
                    denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        self.assertTrue(outcome["denial_durable"])

    def test_commit_decision_requires_recorded_commit(self):
        # Sol r19 defect 2, decision acceptance: neither
        # the failure decision nor the wrapper accepts
        # decision="commit" beside an unresolved
        # classification. A stale commit decision with
        # denial proven durable is cleared and re-decided
        # to raise, even when re-assertion reports
        # success without a recorded commit.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        attempt, outcome = self._pending_classification_outcome(
            supervisor)
        outcome["denial_classification_pending"] = False
        outcome["denial_durable"] = True
        outcome["committed"] = True
        outcome["decision"] = "commit"

        def fake_restore(detail, generation, attempt_,
                         committed_attempt, restore_box):
            restore_box["completed"] = True
            return False, False

        def fake_reassert_recorded(generation, attempt_,
                                   target_state, target_detail,
                                   outcome_box=None,
                                   denial_unknown=False):
            outcome_box["committed"] = True
            return True

        with mock.patch.object(
                supervisor, "_restore_quarantine_visibility",
                fake_restore), \
                mock.patch.object(
                    supervisor, "_reassert_recorded",
                    fake_reassert_recorded):
            result = supervisor._run_reset_decision(outcome)
        self.assertFalse(result)
        self.assertEqual(outcome["decision"], "raise")
        self.assertFalse(
            NativeSupervisor._decision_commit_recorded(outcome))

    def test_directory_identity_failure_preserves_ambiguity(self):
        # Sol r17B probe b: ambiguity is keyed by directory
        # identity, but when fstat fails the identity is
        # unknown. A completing fsync whose identity is
        # unknown must clear nothing — the directory at
        # the path may have been replaced since the
        # ambiguous sync — so ambiguity survives a
        # replacement directory's fsync under identity
        # failure. Only a completing fsync with a proven
        # identity settles it.
        import errno
        state_dir = os.path.dirname(self.state_path)
        outcome_box = {"denial_unknown": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome_box
        real_fsync = os.fsync
        real_fstat = os.fstat
        armed = {"ambiguous": True, "calls": 0}

        def identity_eio(fd):
            raise OSError(errno.EIO, "fstat EIO (injected)")

        def scripted_fsync(fd):
            if armed["ambiguous"]:
                armed["calls"] += 1
                if armed["calls"] == 1:
                    real_fsync(fd)
                    raise KeyboardInterrupt
                raise OSError(errno.EIO, "fsync EIO (injected)")
            return real_fsync(fd)

        moved_dir = state_dir + ".moved"
        try:
            with mock.patch.object(os, "fstat", identity_eio), \
                    mock.patch.object(os, "fsync", scripted_fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(state_dir)
                self.assertTrue(outcome_box["denial_unknown"])
                # Replace the directory at the same path;
                # its fsync completes, but with identity
                # still unreadable it settles nothing.
                os.rename(state_dir, moved_dir)
                os.mkdir(state_dir)
                armed["ambiguous"] = False
                NativeSupervisor._fsync_dir(state_dir)
                self.assertTrue(outcome_box["denial_unknown"])
            # Identity readable again: a completing fsync
            # of the directory now at the path settles the
            # unknown-identity ambiguity.
            NativeSupervisor._fsync_dir(state_dir)
            self.assertFalse(outcome_box["denial_unknown"])
        finally:
            sink_local.box = None
            os.rmdir(state_dir)
            os.rename(moved_dir, state_dir)

    def test_seal_inode_reuse_without_content_is_unproven(self):
        # Sol r17B probe c: the seal rename is interrupted
        # before landing, the temp file is removed, and
        # the destination stat returns the temp file's
        # inode (modeled inode reuse by an unrelated
        # file). Inode equality without content
        # verification must not prove the seal landed: the
        # destination still carries the unsealed record,
        # so the seal stays unproven and the reset raises
        # over denial replay also reports.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat
        commit_replaces = {"count": 0}
        reused = {"stat": None}

        def guarded_replace(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.commit_record_path):
                commit_replaces["count"] += 1
                if commit_replaces["count"] == 2:
                    reused["stat"] = real_stat(src)
                    real_unlink(src, dir_fd=kwargs["src_dir_fd"]) \
                        if "src_dir_fd" in kwargs else real_unlink(src)
                    ctl["commit_read_eio"] = True
                    ctl["mutations_rejected"] = True
                    raise KeyboardInterrupt
            return real_replace(src, dst, *args, **kwargs)

        def guarded_stat(path, *args, **kwargs):
            if reused["stat"] is not None \
                    and self._arg_is(path, self.commit_record_path):
                return reused["stat"]
            return real_stat(path, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "replace", guarded_replace))
        stack.enter_context(mock.patch.object(
            os, "stat", guarded_stat))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError, OSError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(commit_replaces["count"], 2)
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "seal failure investigated; reinspected")
        self.clean_run(restarted)

    def test_other_directory_fsync_does_not_clear_ambiguity(self):
        # Sol r16 defect 2: ambiguity is keyed by
        # directory identity. A successful fsync of a
        # different directory on the same thread must not
        # clear the state directory's ambiguity; only a
        # completing fsync of the state directory does.
        import errno
        state_dir = os.path.dirname(self.state_path)
        other_dir = os.path.join(self.tmp.name, "other")
        os.mkdir(other_dir)
        outcome_box = {"denial_unknown": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome_box
        real_fsync = os.fsync
        state_stat = os.stat(state_dir)
        state_identity = (state_stat.st_dev, state_stat.st_ino)
        armed = {"ambiguous": True, "calls": 0}

        def scripted_fsync(fd):
            stat = os.fstat(fd)
            if (stat.st_dev, stat.st_ino) == state_identity \
                    and armed["ambiguous"]:
                armed["calls"] += 1
                if armed["calls"] == 1:
                    real_fsync(fd)
                    raise KeyboardInterrupt
                raise OSError(errno.EIO, "fsync EIO (injected)")
            return real_fsync(fd)

        try:
            with mock.patch.object(os, "fsync", scripted_fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(state_dir)
                self.assertTrue(outcome_box["denial_unknown"])
                NativeSupervisor._fsync_dir(other_dir)
                self.assertTrue(outcome_box["denial_unknown"])
                armed["ambiguous"] = False
                NativeSupervisor._fsync_dir(state_dir)
                self.assertFalse(outcome_box["denial_unknown"])
        finally:
            sink_local.box = None

    def test_ambiguity_survives_other_directory_fsync_end_to_end(self):
        # Sol r16 defect 2, end to end: a denial fsync
        # completes but its recording is interrupted; an
        # unrelated directory fsync is injected before the
        # re-assertion retry; the retry restores the
        # visible trio while every state-directory fsync
        # fails. Ambiguity must survive the unrelated
        # fsync, so the reset fails closed instead of
        # returning idle over a replay that denies.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()
        other_dir = os.path.join(self.tmp.name, "other")
        os.mkdir(other_dir)
        real_fsync = os.fsync
        real_unlink = os.unlink

        def script(phase, index):
            if phase == "restore":
                return "eio"
            if phase == "reassert":
                return "complete_ki" if index == 0 else "eio"
            if phase in ("fallback", "trio"):
                return "eio"
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        ctl["block_marker_unlink"] = False
        ctl["on_reassert"] = lambda: ctl.__setitem__(
            "block_marker_unlink", True)

        def guarded_unlink(path, *args, **kwargs):
            if ctl["block_marker_unlink"] \
                    and self._arg_is(path, self.quarantine_marker_path):
                raise OSError("marker unlink blocked (injected)")
            return real_unlink(path, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "unlink", guarded_unlink))
        current_fallback = NativeSupervisor \
            ._fail_closed_after_unproven_commit
        injected = {"done": False}

        def interrupting_fallback(supervisor, *args, **kwargs):
            if not injected["done"]:
                injected["done"] = True
                with mock.patch.object(os, "fsync", real_fsync):
                    NativeSupervisor._fsync_dir(other_dir)
                ctl["block_marker_unlink"] = False
                raise KeyboardInterrupt
            return current_fallback(supervisor, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_fail_closed_after_unproven_commit",
            interrupting_fallback))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertTrue(injected["done"])
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "ambiguity investigated; reinspected")
        self.clean_run(restarted)

    def test_seal_landing_requires_positive_proof_temp_removed(self):
        # Sol r16 defect 3: the seal rename is interrupted
        # before landing and the temp file is removed
        # independently, so a missing temp file must not
        # prove the seal landed. With commit reads
        # failing, the seal stays unproven and the reset
        # raises over the unsealed record.
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        real_replace = os.replace
        real_unlink = os.unlink
        commit_replaces = {"count": 0}

        def guarded_replace(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.commit_record_path):
                commit_replaces["count"] += 1
                if commit_replaces["count"] == 2:
                    real_unlink(src, dir_fd=kwargs["src_dir_fd"]) \
                        if "src_dir_fd" in kwargs else real_unlink(src)
                    ctl["commit_read_eio"] = True
                    ctl["mutations_rejected"] = True
                    raise KeyboardInterrupt
            return real_replace(src, dst, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "replace", guarded_replace))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError, OSError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(commit_replaces["count"], 2)
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "seal failure investigated; reinspected")
        self.clean_run(restarted)

    def test_seal_landing_stat_eio_is_unproven(self):
        # Sol r16 defect 3: the seal rename is interrupted
        # before landing, the temp file remains, and stat
        # returns EIO — which exists() reads as absence.
        # Landing proof requires the destination to carry
        # the temp file's inode; a failed stat leaves the
        # seal unproven and the reset raises.
        import errno
        restarted = self._corrupt_init_with_idle_state()
        record_paths = self._record_paths()

        def script(phase, index):
            return "real"

        ctl, stack = self._scripted_reset_faults(script)
        real_replace = os.replace
        real_stat = os.stat
        commit_replaces = {"count": 0}
        armed = {"on": False}

        def guarded_replace(src, dst, *args, **kwargs):
            if self._arg_is(dst, self.commit_record_path):
                commit_replaces["count"] += 1
                if commit_replaces["count"] == 2:
                    armed["on"] = True
                    ctl["commit_read_eio"] = True
                    ctl["mutations_rejected"] = True
                    raise KeyboardInterrupt
            return real_replace(src, dst, *args, **kwargs)

        def guarded_stat(path, *args, **kwargs):
            if armed["on"] and (
                    self._arg_is(path, self.commit_record_path)
                    or ".tmp" in str(path)):
                raise OSError(errno.EIO, "stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        stack.enter_context(mock.patch.object(
            os, "replace", guarded_replace))
        stack.enter_context(mock.patch.object(
            os, "stat", guarded_stat))
        with stack:
            with self.assertRaises((KeyboardInterrupt,
                                    SupervisorError, OSError)):
                restarted.operator_reset(
                    "init corrupt; reinspected")
        self.assertEqual(commit_replaces["count"], 2)
        self.assertEqual(restarted.status()["state"], "quarantined")
        self.assertFalse(self._replay_grants(
            ctl["snapshot"], record_paths))
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)
        restarted.operator_reset(
            "seal failure investigated; reinspected")
        self.clean_run(restarted)

    def test_retained_release_incomplete_error_still_reaps(self):
        # Sol r16 defect 4: retaining the
        # ReleaseIncompleteError (and its traceback) keeps
        # the token referenced through traceback frames.
        # Recovery must not wait for the caller to drop
        # it: once fstat succeeds again, the next lock
        # observation reaps the flock, a contender
        # acquires, and a reset retry refuses the
        # already-idle world with the generation unchanged.
        import errno
        import fcntl
        restarted = self._corrupt_init_with_idle_state()
        real_fstat = os.fstat
        real_release_lock = NativeSupervisor._release_lock
        armed = {"on": False, "fd": None}

        def arm_eio(supervisor, token):
            armed["fd"] = supervisor._lock._fd
            armed["on"] = True
            return real_release_lock(supervisor, token)

        def eio_fstat(fd):
            if armed["on"] and fd == armed["fd"]:
                raise OSError(errno.EIO, "fstat EIO (injected)")
            return real_fstat(fd)

        retained = None
        with mock.patch.object(NativeSupervisor, "_release_lock",
                               arm_eio), \
                mock.patch.object(os, "fstat", eio_fstat):
            try:
                restarted.operator_reset(
                    "init corrupt; reinspected")
            except ReleaseIncompleteError as exc:
                retained = exc
            self.assertIsNotNone(retained)
            status = restarted.status()
            self.assertEqual(status["state"], "idle")
            self.assertTrue(status["lock_held"])
            armed["on"] = False
            # The exception is still retained here; the
            # observation itself must reap the flock.
            status = restarted.status()
            self.assertFalse(status["lock_held"])
            contender = os.open(self.lock_path, os.O_RDWR)
            try:
                fcntl.flock(contender,
                            fcntl.LOCK_EX | fcntl.LOCK_NB)
                fcntl.flock(contender, fcntl.LOCK_UN)
            finally:
                os.close(contender)
            generation = restarted._generation
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("already idle; retry")
            self.assertEqual(restarted._generation, generation)
        del retained
        self.clean_run(restarted)

    def test_reset_refusal_not_masked_without_sys_exception(self):
        # Python 3.10 has no sys.exception(); the reset
        # finalizer must fall back to exc_info so a refusal
        # raises the original SupervisorError, never an
        # AttributeError masking it.
        import sys
        supervisor = self.supervisor()
        self._quarantine(supervisor)
        self.world.tick_owners = [{"kind": "client", "owned": False}]
        saved = sys.exception
        del sys.exception
        try:
            with self.assertRaises(SupervisorError):
                supervisor.operator_reset("foreign owner remains")
        finally:
            sys.exception = saved
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def _assert_rival_can_flock(self, lock_path):
        import fcntl
        probe_fd = os.open(lock_path, os.O_RDWR)
        try:
            fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            fcntl.flock(probe_fd, fcntl.LOCK_UN)
        finally:
            os.close(probe_fd)

    def test_host_lock_acquire_return_event_releases_flock(self):
        # A return-event interrupt in a direct _HostLock
        # acquire: the token never reaches the caller, so the
        # flock must be abandoned — held reports False and a
        # rival kernel flock acquires immediately.
        import sys
        from opg.native_supervisor import _HostLock
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "native.lock")
            lock = _HostLock(path)
            fired = {"count": 0}

            def interrupt_at_return(frame, event, arg):
                if frame.f_code is _HostLock.acquire.__code__:
                    if event == "return" and not fired["count"]:
                        fired["count"] += 1
                        sys.settrace(None)
                        raise KeyboardInterrupt
                    return interrupt_at_return
                return None

            sys.settrace(interrupt_at_return)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    lock.acquire()
            finally:
                sys.settrace(None)
            self.assertEqual(fired["count"], 1)
            self.assertFalse(lock.held)
            self._assert_rival_can_flock(path)

    def test_init_handoff_interrupt_releases_flock(self):
        # A KeyboardInterrupt in fresh initialization at the
        # first line after the flock is held — the handoff
        # between lock acquisition and the initialization
        # body — must release the flock: construction raises,
        # held reports False, and a rival kernel flock
        # acquires immediately.
        import linecache
        import sys
        captured = {}

        def interrupt_after_acquire(frame, event, arg):
            if frame.f_code is NativeSupervisor \
                    ._initialize_or_load.__code__:
                if event == "line" and "lock" not in captured:
                    supervisor = frame.f_locals.get("self")
                    if supervisor is not None \
                            and supervisor._lock.held \
                            and frame.f_locals.get("token") is not None:
                        line = linecache.getline(
                            frame.f_code.co_filename,
                            frame.f_lineno).strip()
                        # Fire at the handoff into the guarded
                        # initialization body: the guard's own
                        # line, or the body's first check when
                        # the guard already covers acquisition.
                        if line == "try:" \
                                or "file_preexisted" in line:
                            captured["lock"] = supervisor._lock
                            sys.settrace(None)
                            raise KeyboardInterrupt
                return interrupt_after_acquire
            return None

        sys.settrace(interrupt_after_acquire)
        try:
            with self.assertRaises(KeyboardInterrupt):
                self.supervisor()
        finally:
            sys.settrace(None)
        self.assertIn("lock", captured)
        self.assertFalse(captured["lock"].held)
        self._assert_rival_can_flock(self.lock_path)

    def test_lease_handoff_interrupt_releases_flock(self):
        # Interrupts at the lease handoff — during Lease
        # construction and at acquire_lease's return boundary,
        # after the leased state is persisted but before the
        # caller receives the lease — must release the flock:
        # no lease reached the caller, so held reports False
        # and a rival kernel flock acquires immediately.
        import sys
        from opg.native_supervisor import Lease
        supervisor = self.supervisor()
        self.clean_run(supervisor)

        def interrupting_init(lease, *args, **kwargs):
            raise KeyboardInterrupt

        with mock.patch.object(Lease, "__init__", interrupting_init):
            with self.assertRaises(KeyboardInterrupt):
                supervisor.acquire_lease(horizon_ticks=4)
        self.assertFalse(supervisor.status()["lock_held"])
        self._assert_rival_can_flock(self.lock_path)

        # The persisted leased record is an interrupted lease:
        # a fresh supervisor quarantines it under the free lock.
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        supervisor.operator_reset("lease handoff investigated")
        fired = {"count": 0}

        def interrupt_at_return(frame, event, arg):
            if frame.f_code is NativeSupervisor.acquire_lease.__code__:
                if event == "return" and not fired["count"]:
                    fired["count"] += 1
                    sys.settrace(None)
                    raise KeyboardInterrupt
                return interrupt_at_return
            return None

        sys.settrace(interrupt_at_return)
        try:
            with self.assertRaises(KeyboardInterrupt):
                supervisor.acquire_lease(horizon_ticks=4)
        finally:
            sys.settrace(None)
        self.assertEqual(fired["count"], 1)
        self.assertFalse(supervisor._lock.held)
        self._assert_rival_can_flock(self.lock_path)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        supervisor.operator_reset("lease handoff investigated")
        self.clean_run(supervisor)

    def test_committed_reset_release_interrupt_frees_flock(self):
        # A KeyboardInterrupt on entry to release() after a
        # verified reset, and one at release's descriptor
        # close, must still free the flock before reset
        # reports: release is retry-safe, so reset returns
        # idle with lock_held False, a rival kernel flock
        # acquires, and reboot replay grants.
        import inspect
        import sys
        from opg.native_supervisor import _HostLock
        source_lines, first_line = inspect.getsourcelines(
            _HostLock._unlock_close)
        close_line = first_line + next(
            index for index, line in enumerate(source_lines)
            if "os.close(fd)" in line)
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path, self.state_path]
        real_fsync_dir = NativeSupervisor._fsync_dir

        for boundary in ("release_entry", "release_close",
                         "unlock_close_entry", "release_lock_entry",
                         "release_lock_return", "release_first_line"):
            with self.subTest(boundary=boundary):
                restarted = self._corrupt_init_with_idle_state()
                durable = {"snapshot": self._durable_snapshot(
                    record_paths)}
                fired = {"count": 0}

                def tracking_fsync(parent):
                    result = real_fsync_dir(parent)
                    durable["snapshot"] = self._durable_snapshot(
                        record_paths)
                    return result

                def interrupt_release(frame, event, arg):
                    if frame.f_code is NativeSupervisor \
                            ._release_lock.__code__:
                        if not fired["count"] and (
                                (boundary == "release_lock_entry"
                                 and event == "call")
                                or (boundary == "release_lock_return"
                                    and event == "return")):
                            fired["count"] += 1
                            sys.settrace(None)
                            raise KeyboardInterrupt
                        return interrupt_release
                    if frame.f_code is _HostLock.release.__code__:
                        if not fired["count"] and (
                                (boundary == "release_entry"
                                 and event == "call")
                                or (boundary == "release_first_line"
                                    and event == "line")):
                            fired["count"] += 1
                            sys.settrace(None)
                            raise KeyboardInterrupt
                        return interrupt_release
                    if frame.f_code is _HostLock._unlock_close.__code__:
                        if not fired["count"] and (
                                (boundary == "release_close"
                                 and event == "line"
                                 and frame.f_lineno == close_line)
                                or (boundary == "unlock_close_entry"
                                    and event == "call")):
                            fired["count"] += 1
                            sys.settrace(None)
                            raise KeyboardInterrupt
                        return interrupt_release
                    return None

                with mock.patch.object(
                        NativeSupervisor, "_fsync_dir",
                        staticmethod(tracking_fsync)):
                    sys.settrace(interrupt_release)
                    try:
                        status = restarted.operator_reset(
                            "init marker corrupt; reinspected")
                    finally:
                        sys.settrace(None)
                self.assertEqual(fired["count"], 1)
                self.assertEqual(status["state"], "idle")
                self.assertFalse(status["lock_held"])
                self._assert_rival_can_flock(self.lock_path)
                fresh = self.supervisor()
                self.assertEqual(fresh.status()["state"], "idle")
                self.assertTrue(self._replay_grants(
                    durable["snapshot"], record_paths))
                self.clean_run(fresh)

    def test_denied_claim_preserves_malformed_generation(self):
        # A denied claim's quarantine persistence must not erase
        # a malformed record's generation: malformed state at
        # generation 9 beside a valid generation-0 init/commit
        # still forces the next reset to generation 10, exactly
        # as a direct reset does.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "invalid", "generation": 9,
                       "attempt": "malformed", "detail": "bad"}, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        with open(self.state_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 9)
        fresh.operator_reset("malformed state investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 10)
        self.clean_run(fresh)

    def test_denied_claim_preserves_generation_hidden_by_eio(self):
        # A denied claim must not erase a generation hidden by
        # a transient read error: with EIO on a malformed
        # generation-9 state record during the claim, the
        # denial asserts quarantine through readable records
        # only and never rewrites the unreadable state record
        # at the scanned generation 0, so after reads recover
        # the next reset still advances to generation 10
        # instead of reusing generation 1.
        from pathlib import Path
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "invalid", "generation": 9,
                       "attempt": "malformed", "detail": "bad"}, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        real_read_text = NativeSupervisor._read_record_text

        def eio_state_reads(path, *args, **kwargs):
            if self._arg_is(path, self.state_path):
                raise OSError("transient EIO (injected)")
            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

        with mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(eio_state_reads)):
            with self.assertRaises(QuarantinedError):
                fresh.acquire_lease(horizon_ticks=4)
        with open(self.state_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 9)
        fresh.operator_reset("malformed state investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 10)
        self.clean_run(fresh)

    def test_post_seal_fault_matrix_outcome_matches_grants(self):
        # Adversarial sweep: post-seal interrupt points crossed
        # with restore storage modes, including reboot replay
        # of the last durable directory state. In every cell
        # the reset outcome must match the grant outcome, live
        # and after replay: reset success exactly when claims
        # grant, reset failure exactly when claims deny.
        from pathlib import Path
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        real_replace = os.replace

        interrupts = ("none", "verify_ki", "replace_ki_after",
                      "replace_ki_before", "commit_eio")
        # "reassert_fsync": every rollback directory fsync
        # fails, but the first directory fsync after
        # re-assertion's init rewrite succeeds. If re-assertion
        # fsynced per write, that fsync would persist the
        # still-visible partial rollback and reboot replay
        # would deny behind a reported success; re-assertion
        # must defer its fsync until the sealed trio is
        # verified visible, so the successful fsync persists
        # the grant instead.
        restore_modes = ("writable", "frozen", "fsync_fails",
                         "reassert_fsync")
        for interrupt in interrupts:
            for restore_mode in restore_modes:
                with self.subTest(interrupt=interrupt,
                                  restore_mode=restore_mode):
                    with tempfile.TemporaryDirectory() as tmp:
                        lock_path = os.path.join(tmp, "native.lock")
                        state_path = lock_path + ".state.json"
                        init_path = state_path + ".init.json"
                        quarantine_path = state_path + ".quarantine.json"
                        commit_path = state_path + ".commit.json"
                        record_paths = [init_path, quarantine_path,
                                        commit_path, state_path]
                        world = FakeWorld()

                        def make_supervisor():
                            return NativeSupervisor(
                                lock_path,
                                inspect_handles=world.inspect_handles,
                                inspect_tick_owners=world.inspect_tick_owners,
                                inspect_settings=world.inspect_settings,
                                inspect_frame=world.inspect_frame,
                                clock=FakeClock())

                        seed = make_supervisor()
                        with seed.acquire_lease(horizon_ticks=4) as lease:
                            lease.run(world.make_runner(),
                                      timeout_seconds=30)
                        with open(init_path, "w", encoding="utf-8") as stream:
                            stream.write("{corrupt")
                        restarted = make_supervisor()
                        self.assertEqual(restarted.status()["state"],
                                         "quarantined")
                        durable = {"snapshot": self._durable_snapshot(
                            record_paths)}
                        fsyncs = {"count": 0}
                        commit_replaces = {"count": 0}
                        fired = {"count": 0}
                        post_seal_init_writes = {"count": 0}
                        reassert_fsync_done = {"done": False}

                        def tracking_fsync(parent):
                            fsyncs["count"] += 1
                            if restore_mode == "fsync_fails" \
                                    and fsyncs["count"] >= 8:
                                raise SupervisorError(
                                    "directory fsync failed (injected)")
                            if restore_mode == "reassert_fsync" \
                                    and fsyncs["count"] >= 8:
                                # Rollback fsyncs fail; only the
                                # first fsync after re-assertion's
                                # init rewrite (the second
                                # post-seal init write) succeeds.
                                if post_seal_init_writes["count"] >= 2 \
                                        and not reassert_fsync_done["done"]:
                                    reassert_fsync_done["done"] = True
                                else:
                                    raise SupervisorError(
                                        "directory fsync failed "
                                        "(injected)")
                            result = real_fsync_dir(parent)
                            durable["snapshot"] = \
                                self._durable_snapshot(record_paths)
                            return result

                        def fault_read(path, *args, **kwargs):
                            if interrupt == "verify_ki" \
                                    and fsyncs["count"] >= 7 \
                                    and self._arg_is(path, state_path) \
                                    and not fired["count"]:
                                fired["count"] += 1
                                raise KeyboardInterrupt
                            if interrupt == "commit_eio" \
                                    and fsyncs["count"] >= 7 \
                                    and self._arg_is(path, commit_path):
                                raise OSError("transient EIO (injected)")
                            return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

                        def fault_replace(src, dst, *args, **kwargs):
                            if self._arg_is(dst, commit_path):
                                commit_replaces["count"] += 1
                                if commit_replaces["count"] == 2:
                                    if interrupt == "replace_ki_before":
                                        raise KeyboardInterrupt
                                    if interrupt == "replace_ki_after":
                                        real_replace(src, dst, *args, **kwargs)
                                        raise KeyboardInterrupt
                            return real_replace(src, dst, *args, **kwargs)

                        def fault_write(path, payload):
                            if self._arg_is(path, init_path) \
                                    and fsyncs["count"] >= 7:
                                post_seal_init_writes["count"] += 1
                            if restore_mode == "frozen" \
                                    and fsyncs["count"] >= 7:
                                raise OSError(
                                    "filesystem frozen (injected)")
                            return real_write(path, payload)

                        def fault_unlink(path, *args, **kwargs):
                            if restore_mode == "frozen" \
                                    and fsyncs["count"] >= 7 \
                                    and self._arg_in(path, record_paths):
                                raise OSError(
                                    "filesystem frozen (injected)")
                            return real_unlink(path, *args, **kwargs)

                        reset_succeeded = False
                        with mock.patch.object(
                                NativeSupervisor, "_fsync_dir",
                                staticmethod(tracking_fsync)), \
                                mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(fault_read)), \
                                mock.patch("os.replace", fault_replace), \
                                mock.patch.object(
                                    NativeSupervisor, "_write_json_atomic",
                                    staticmethod(fault_write)), \
                                mock.patch("os.unlink", fault_unlink):
                            try:
                                restarted.operator_reset(
                                    "init marker corrupt; reinspected")
                                reset_succeeded = True
                            except BaseException:
                                reset_succeeded = False
                        fresh = make_supervisor()
                        try:
                            live_lease = fresh.acquire_lease(
                                horizon_ticks=4)
                            live_grants = True
                            live_lease.release()
                        except QuarantinedError:
                            live_grants = False
                        replay_grants = self._replay_grants(
                            durable["snapshot"], record_paths)
                        self.assertEqual(
                            reset_succeeded, live_grants,
                            f"live mismatch: interrupt={interrupt} "
                            f"restore={restore_mode}")
                        self.assertEqual(
                            reset_succeeded, replay_grants,
                            f"replay mismatch: interrupt={interrupt} "
                            f"restore={restore_mode}")

    def test_unconfirmable_seal_decided_by_rollback_durability(self):
        # KeyboardInterrupt delivered from the seal rename
        # itself (after the rename lands) while commit reads
        # return EIO, so seal visibility cannot be confirmed:
        # the outcome is decided by rollback durability. With
        # restore frozen, reset reports success and claims
        # grant once reads recover; with restore writable, the
        # durable rollback lets the interrupt propagate and
        # claims deny.
        from pathlib import Path
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read_text = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        real_unlink = os.unlink
        real_replace = os.replace
        record_paths = {self.commit_record_path, self.state_path,
                        self.init_marker_path, self.quarantine_marker_path}

        for frozen in (True, False):
            with self.subTest(frozen=frozen):
                restarted = self._corrupt_init_with_idle_state()
                fsyncs = {"count": 0}
                commit_replaces = {"count": 0}

                def count_fsync(parent):
                    fsyncs["count"] += 1
                    return real_fsync_dir(parent)

                def eio_commit_reads(path, *args, **kwargs):
                    if commit_replaces["count"] >= 2 \
                            and self._arg_is(path, self.commit_record_path):
                        raise OSError("transient EIO (injected)")
                    return real_read_text(
                path, dir_fd=kwargs.get("dir_fd"))

                def interrupt_seal_replace(src, dst, *args, **kwargs):
                    if self._arg_is(dst, self.commit_record_path):
                        commit_replaces["count"] += 1
                        if commit_replaces["count"] == 2:
                            real_replace(src, dst, *args, **kwargs)
                            raise KeyboardInterrupt
                    return real_replace(src, dst, *args, **kwargs)

                def maybe_frozen_write(path, payload):
                    if frozen and commit_replaces["count"] >= 2:
                        raise OSError("filesystem frozen (injected)")
                    return real_write(path, payload)

                def maybe_frozen_unlink(path, *args, **kwargs):
                    if frozen and commit_replaces["count"] >= 2 \
                            and self._arg_in(path, record_paths):
                        raise OSError("filesystem frozen (injected)")
                    return real_unlink(path, *args, **kwargs)

                with mock.patch.object(NativeSupervisor, "_fsync_dir",
                                       staticmethod(count_fsync)), \
                        mock.patch.object(NativeSupervisor, "_read_record_text", staticmethod(eio_commit_reads)), \
                        mock.patch("os.replace",
                                   interrupt_seal_replace), \
                        mock.patch.object(NativeSupervisor,
                                          "_write_json_atomic",
                                          staticmethod(maybe_frozen_write)), \
                        mock.patch("os.unlink", maybe_frozen_unlink):
                    if frozen:
                        restarted.operator_reset(
                            "init marker corrupt; reinspected")
                    else:
                        with self.assertRaises(KeyboardInterrupt):
                            restarted.operator_reset(
                                "init marker corrupt; reinspected")
                self.assertEqual(commit_replaces["count"], 2)
                fresh = self.supervisor()
                if frozen:
                    self.assertEqual(fresh.status()["state"], "idle")
                    self.clean_run(fresh)
                else:
                    self.assertEqual(fresh.status()["state"],
                                     "quarantined")
                    with self.assertRaises(QuarantinedError):
                        fresh.acquire_lease(horizon_ticks=4)
                    fresh.operator_reset(
                        "interrupt investigated; reinspected")
                    self.clean_run(fresh)

    def test_seal_fsync_failure_commits_same_boot(self):
        # The seal rename is visible but its directory fsync (and
        # the confirming fsync) fail: the reset commits in the
        # same boot and reports success consistently. After a
        # crash the unsealed record may resurrect, which denies
        # claims — the safe direction.
        restarted = self._corrupt_init_with_idle_state()
        real_fsync_dir = NativeSupervisor._fsync_dir
        calls = {"count": 0}

        def fail_from_seal_fsync(parent):
            calls["count"] += 1
            if calls["count"] >= 7:
                raise SupervisorError("directory fsync failed (injected)")
            return real_fsync_dir(parent)

        with mock.patch.object(NativeSupervisor, "_fsync_dir",
                               staticmethod(fail_from_seal_fsync)):
            status = restarted.operator_reset(
                "init marker corrupt; reinspected")
        self.assertEqual(status["state"], "idle")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertIs(json.load(stream)["sealed"], True)
        self.clean_run(restarted)

    def test_unsealed_commit_record_denies_claims(self):
        # A commit record that agrees on generation and nonce but
        # was never sealed is a reset that never reached its
        # commit point: claims deny until operator reset seals a
        # new attempt.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.commit_record_path, encoding="utf-8") as stream:
            commit_record = json.load(stream)
        commit_record["sealed"] = False
        with open(self.commit_record_path, "w", encoding="utf-8") as stream:
            json.dump(commit_record, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("unsealed commit investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertIs(json.load(stream)["sealed"], True)
        self.clean_run(fresh)

    def test_restore_never_unlinks_last_evidence_record(self):
        # Only the commit record remains. The first reset write
        # and every restore write fail: restore must not unlink
        # the sole commit record (it already denies claims by
        # itself), and a fresh supervisor must never
        # fresh-initialize over it.
        supervisor = self.supervisor()
        os.unlink(self.init_marker_path)
        os.unlink(self.state_path)
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")

        def fail_every_write(path, payload):
            raise OSError("write failed (injected)")

        with mock.patch.object(NativeSupervisor, "_write_json_atomic",
                               staticmethod(fail_every_write)):
            with self.assertRaises(SupervisorError):
                restarted.operator_reset("sole commit record; reinspected")
        self.assertTrue(os.path.exists(self.commit_record_path))
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 0)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            fresh.acquire_lease(horizon_ticks=4)
        fresh.operator_reset("fault cleared; reinspected")
        self.clean_run(fresh)

    def test_size_zero_or_partial_lock_file_refuses_fresh_init(self):
        # A lock file left size-zero (holder interrupted between
        # creating it and writing its record) or partial is
        # prior-use evidence by existence: the constructor must
        # refuse fresh initialization, never grant a lease, and
        # operator reset is the path back to idle.
        from opg.native_supervisor import _HostLock
        for payload in (b"", b"{partial"):
            with self.subTest(payload=payload):
                with tempfile.TemporaryDirectory() as tmp:
                    lock_path = os.path.join(tmp, "native.lock")
                    with open(lock_path, "wb") as stream:
                        stream.write(payload)
                    world = FakeWorld()
                    supervisor = NativeSupervisor(
                        lock_path,
                        inspect_handles=world.inspect_handles,
                        inspect_tick_owners=world.inspect_tick_owners,
                        inspect_settings=world.inspect_settings,
                        inspect_frame=world.inspect_frame,
                        clock=FakeClock())
                    self.assertEqual(supervisor.status()["state"],
                                     "quarantined")
                    with self.assertRaises(QuarantinedError):
                        supervisor.acquire_lease(horizon_ticks=4)
                    supervisor.operator_reset(
                        "stale lock file investigated; reinspected")
                    with supervisor.acquire_lease(horizon_ticks=4) as lease:
                        result = lease.run(world.make_runner(),
                                           timeout_seconds=30)
                    self.assertEqual(result["cleanup_status"], "complete")
        # The racing variant: the lock file appears (size zero)
        # after the constructor's first evidence check but before
        # its flock acquisition. The O_EXCL creation check still
        # sees it as prior evidence.
        with tempfile.TemporaryDirectory() as tmp:
            lock_path = os.path.join(tmp, "native.lock")
            world = FakeWorld()
            real_acquire = _HostLock.acquire

            def competitor_creates_then_acquire(lock):
                with open(lock_path, "wb"):
                    pass  # competitor created it, died mid-record
                return real_acquire(lock)

            with mock.patch.object(_HostLock, "acquire",
                                   competitor_creates_then_acquire):
                supervisor = NativeSupervisor(
                    lock_path,
                    inspect_handles=world.inspect_handles,
                    inspect_tick_owners=world.inspect_tick_owners,
                    inspect_settings=world.inspect_settings,
                    inspect_frame=world.inspect_frame,
                    clock=FakeClock())
            self.assertEqual(supervisor.status()["state"], "quarantined")
            with self.assertRaises(QuarantinedError):
                supervisor.acquire_lease(horizon_ticks=4)

    def test_lying_fraction_subclass_timeout_cannot_strand_lease(self):
        # A Fraction subclass is refused outright: its
        # comparisons and backing storage are caller-controlled
        # (even Fraction's own getters resolve the backing
        # attribute dynamically), so no snapshot read through it
        # can be trusted. Refusal happens at validation, before
        # any mutation: the lease returns to idle, the flock is
        # released, and the runner never runs.
        class ErrorDeadline(Fraction):
            def __le__(self, other):
                if other == 0:
                    return False
                raise RuntimeError("comparison failed")

        class NegativeLiar(Fraction):
            def __le__(self, other):
                return False

        class NumeratorLiar(Fraction):
            @property
            def numerator(self):
                return 100

        for liar in (ErrorDeadline(1), NegativeLiar(-5),
                     NumeratorLiar(1)):
            with self.subTest(liar=type(liar).__name__):
                with self.assertRaises(ValueError):
                    NativeSupervisor._canonical_fraction(liar)
                with self.assertRaises(ValueError):
                    NativeSupervisor._validate_timeout(liar, None)

        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(horizon_ticks=4)
        with self.assertRaises(ValueError):
            lease.run(self.world.make_runner(),
                      timeout_seconds=ErrorDeadline(1))
        self.assertEqual(self.world.runner_calls, 0)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertFalse(supervisor.status()["lock_held"])
        self.clean_run(supervisor)

    def test_exact_fraction_timeout_snapshot_cannot_alias_caller(self):
        # An exact Fraction timeout is snapshotted into a NEW
        # Fraction at validation: mutating the caller's object
        # afterwards — here inside the runner, rewriting its
        # numerator from 1 to 100 — cannot move the deadline.
        # Elapsed 2 against the validated timeout 1 breaches.
        original = Fraction(1)
        snapshot = NativeSupervisor._canonical_fraction(original)
        self.assertIs(type(snapshot), Fraction)
        self.assertIsNot(snapshot, original)
        object.__setattr__(original, "_numerator", 100)
        self.assertEqual(original.numerator, 100)
        self.assertEqual(snapshot, Fraction(1))

        timeout = Fraction(1)
        readings = iter([0, 2])
        supervisor = self.supervisor(clock=lambda: next(readings))
        lease = supervisor.acquire_lease(horizon_ticks=4)
        inner_runner = self.world.make_runner()

        def mutating_runner(guard):
            object.__setattr__(timeout, "_numerator", 100)
            return inner_runner(guard)

        with self.assertRaises(TimeoutError):
            lease.run(mutating_runner, timeout_seconds=timeout)
        self.assertEqual(timeout.numerator, 100)
        self.assertEqual(self.world.runner_calls, 1)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        self.assertIn("timed out", supervisor.status()["detail"])
        self.assertFalse(supervisor.status()["lock_held"])

    def test_malformed_record_generation_enters_reset_scan(self):
        # A malformed state record (invalid state value) carrying
        # generation 9 still contributes 9 to the reset scan: the
        # attempt commits generation 10, never 1. The same holds
        # for a malformed init marker carrying generation 20.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "invalid", "generation": 9,
                       "attempt": "malformed", "detail": "bad"}, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        fresh.operator_reset("malformed state investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 10)
        self.clean_run(fresh)
        with open(self.init_marker_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "wrong", "generation": 20}, stream)
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")
        fresh.operator_reset("malformed init investigated; reinspected")
        with open(self.commit_record_path, encoding="utf-8") as stream:
            self.assertEqual(json.load(stream)["generation"], 21)
        self.clean_run(fresh)

    def test_startup_recovery_rereads_state_under_lock(self):
        # A rival completes a verified cleanup between this instance's
        # pre-lock read (which saw "running") and its lock acquisition.
        # Recovery must re-read under the flock and adopt the rival's
        # idle instead of overwriting it with quarantine.
        first = self.supervisor()
        self.clean_run(first)
        # A rival supervisor's records carry the committed
        # generation and attempt nonce; preserve them.
        with open(self.state_path, encoding="utf-8") as stream:
            rival_record = json.load(stream)
        rival_record.update(state="running", detail="rival mid-run")
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump(rival_record, stream)

        from opg.native_supervisor import _HostLock
        real_acquire = _HostLock.acquire

        def rival_finishes_then_acquire(lock):
            rival_record.update(state="idle",
                                detail="rival cleanup verified")
            with open(self.state_path, "w", encoding="utf-8") as stream:
                json.dump(rival_record, stream)
            return real_acquire(lock)

        with mock.patch.object(_HostLock, "acquire", rival_finishes_then_acquire):
            restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "idle")
        self.assertFalse(os.path.exists(self.quarantine_marker_path))
        self.clean_run(restarted)

    def test_startup_recovery_quarantines_still_interrupted_lease(self):
        first = self.supervisor()
        self.clean_run(first)
        with open(self.state_path, encoding="utf-8") as stream:
            record = json.load(stream)
        record.update(state="running", detail="holder killed")
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump(record, stream)
        restarted = self.supervisor()
        self.assertEqual(restarted.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            restarted.acquire_lease(horizon_ticks=4)

    def test_state_file_without_init_marker_fails_closed(self):
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "idle", "detail": "planted"}, stream)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)
        supervisor.operator_reset("planted state rejected; reinspected")
        self.assertTrue(os.path.exists(self.init_marker_path))
        self.clean_run(supervisor)

    def test_replaced_idle_state_cannot_clear_quarantine(self):
        self._quarantine(self.supervisor())
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "idle", "detail": "forged"}, stream)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    # --- Directory-identity durability regressions (Sol r31) ---
    #
    # The record directory is reached through a symlink
    # (``rec`` -> A). A wrapper flips the symlink to a
    # second directory B for the duration of every
    # _fsync_dir call and flips it back afterwards, so a
    # path-based fsync syncs B while every mutation lands
    # in A. Durability may be claimed only when the fsync
    # actually synced A: the directory fsync is pinned to
    # the mutation's directory descriptor, and every
    # durable fold requires the fsync box's identity, the
    # decision's pinned identity, and the inspected
    # identity to agree. ``synced`` records the identity
    # of every directory descriptor os.fsync actually
    # synced, sampled from the descriptor itself.

    def _flip_dirs(self):
        base = os.path.join(self.tmp.name, "flip")
        os.mkdir(base)
        dir_a = os.path.join(base, "A")
        dir_b = os.path.join(base, "B")
        os.mkdir(dir_a)
        os.mkdir(dir_b)
        link = os.path.join(base, "rec")
        os.symlink(dir_a, link)
        return dir_a, dir_b, link

    def _flip_supervisor(self, records_path):
        return NativeSupervisor(
            os.path.join(records_path, "sup.lock"),
            inspect_handles=self.world.inspect_handles,
            inspect_tick_owners=self.world.inspect_tick_owners,
            inspect_settings=self.world.inspect_settings,
            inspect_frame=self.world.inspect_frame,
            clock=self.clock,
            state_path=os.path.join(records_path, "state.json"))

    @staticmethod
    def _identity_of(path):
        stat = os.stat(path)
        return (stat.st_dev, stat.st_ino)

    def _flip_stack(self, link, dir_a, dir_b, synced,
                    fail_first=0):
        import contextlib
        import stat as stat_module
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_fsync = os.fsync
        calls = {"count": 0}

        def flip(target):
            tmp = link + ".flip"
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            os.symlink(target, tmp)
            os.replace(tmp, link)

        def recording_fsync(fd):
            result = real_fsync(fd)
            stat = os.fstat(fd)
            if stat_module.S_ISDIR(stat.st_mode):
                synced.append((stat.st_dev, stat.st_ino))
            return result

        def flipping_fsync_dir(parent):
            calls["count"] += 1
            if calls["count"] <= fail_first:
                raise SupervisorError(
                    "directory fsync EIO (injected)")
            flip(dir_b)
            try:
                return real_fsync_dir(parent)
            finally:
                flip(dir_a)

        stack = contextlib.ExitStack()
        stack.enter_context(mock.patch.object(
            os, "fsync", recording_fsync))
        stack.enter_context(mock.patch.object(
            NativeSupervisor, "_fsync_dir",
            staticmethod(flipping_fsync_dir)))
        return stack, calls

    def _fsync_dir_real(self, path):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    def test_restore_flip_denial_backed_by_record_dir_sync(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation + 1,
            "attempt": "attX",
            "committed_generation": generation,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "reset",
            "record_dir_identity": self._identity_of(dir_a)}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        restore_box = {"restored": False, "durable_denial": False,
                       "denial_unknown": False, "completed": False}
        synced = []
        stack, _calls = self._flip_stack(link, dir_a, dir_b, synced)
        try:
            with stack:
                restored, durable_denial = supervisor \
                    ._restore_quarantine_visibility(
                        "rollback", generation + 1, "attX",
                        attempt, restore_box)
        finally:
            sink_local.box = None
        self.assertTrue(restored)
        self.assertTrue(durable_denial)
        # The durable claim is backed by a fsync of A,
        # the directory the rollback mutations landed in.
        self.assertIn(self._identity_of(dir_a), synced)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(outcome))

    def test_decision_flip_raises_only_on_synced_denial(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation + 1,
            "attempt": "attX",
            "committed_generation": generation,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "reset"}
        synced = []
        stack, _calls = self._flip_stack(link, dir_a, dir_b, synced)
        with stack:
            result = supervisor._decide_reset_failure(outcome)
        self.assertFalse(result)
        self.assertEqual(outcome.get("decision"), "raise")
        self.assertIn(self._identity_of(dir_a), synced)
        fresh = self._flip_supervisor(dir_a)
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_reassert_flip_commit_backed_by_record_dir_sync(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        supervisor._write_quarantine_marker(
            "rollback denial", generation=generation + 1,
            attempt="attX")
        self._fsync_dir_real(dir_a)
        outcome = {
            "state": "landed", "generation": generation + 1,
            "attempt": "attX",
            "committed_generation": generation,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "reset",
            "record_dir_identity": self._identity_of(dir_a),
            "denial_unknown": True,
            "denial_unknown_dirs": {self._identity_of(dir_a)}}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        synced = []
        stack, _calls = self._flip_stack(link, dir_a, dir_b, synced)
        try:
            with stack:
                result = supervisor._reassert_recorded(
                    generation, attempt, "idle", "reset",
                    outcome, denial_unknown=True)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertIn(self._identity_of(dir_a), synced)
        proven = NativeSupervisor._grant_fsync_proven(outcome)
        self.assertIsNotNone(proven)
        self.assertEqual(proven.get("fsync_dir_identity"),
                         self._identity_of(dir_a))
        self.assertTrue(
            NativeSupervisor._commit_recorded(outcome))

    def test_fallback_trio_flip_grant_proof_names_record_dir(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        supervisor._write_quarantine_marker(
            "rollback denial", generation=generation + 1,
            attempt="attX")
        self._fsync_dir_real(dir_a)
        outcome = {
            "state": "landed", "generation": generation + 1,
            "attempt": "attX",
            "committed_generation": generation,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "reset",
            "record_dir_identity": self._identity_of(dir_a),
            "denial_landed": True, "denial_unknown": True,
            "denial_unknown_dirs": {self._identity_of(dir_a)}}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        synced = []
        # The fallback's own fsyncs fail cleanly; the
        # trio fsync then runs under the flip.
        stack, _calls = self._flip_stack(
            link, dir_a, dir_b, synced, fail_first=5)
        try:
            with stack:
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "reset",
                        outcome, denial_unknown=True)
        finally:
            sink_local.box = None
        self.assertTrue(result)
        self.assertIn(self._identity_of(dir_a), synced)
        proven = NativeSupervisor._grant_fsync_proven(outcome)
        self.assertIsNotNone(proven)
        self.assertEqual(proven.get("fsync_dir_identity"),
                         self._identity_of(dir_a))

    def test_trio_denial_flip_backed_by_record_dir_sync(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation + 1,
            "attempt": "attX",
            "committed_generation": generation,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "reset",
            "record_dir_identity": self._identity_of(dir_a),
            "denial_landed": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        synced = []
        stack, calls = self._flip_stack(
            link, dir_a, dir_b, synced, fail_first=5)
        real_unlink = os.unlink

        def marker_unlink_rejected(path, *args, **kwargs):
            if str(path).endswith(".quarantine.json") \
                    and calls["count"] >= 5:
                raise PermissionError(
                    "marker unlink rejected (injected)")
            return real_unlink(path, *args, **kwargs)

        try:
            with stack, mock.patch.object(
                    os, "unlink", marker_unlink_rejected):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "reset",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertTrue(outcome.get("denial_durable"))
        self.assertFalse(
            outcome.get("denial_classification_pending"))
        # The resolved durable denial is backed by a
        # fsync of A, where the denial mutations landed.
        self.assertIn(self._identity_of(dir_a), synced)

    def test_quarantine_transition_flip_syncs_record_dir(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        synced = []
        stack, _calls = self._flip_stack(link, dir_a, dir_b, synced)
        with stack:
            supervisor._transition(
                "quarantined", "flip probe quarantine")
        self.assertIn(self._identity_of(dir_a), synced)
        fresh = self._flip_supervisor(dir_a)
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_operator_reset_flip_syncs_record_dir(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor._transition("quarantined", "flip probe")
        synced = []
        stack, _calls = self._flip_stack(link, dir_a, dir_b, synced)
        with stack:
            status = supervisor.operator_reset("reinspected world")
        self.assertEqual(status["state"], "idle")
        self.assertIn(self._identity_of(dir_a), synced)
        fresh = self._flip_supervisor(dir_a)
        self.assertEqual(fresh.status()["state"], "idle")

    def test_trio_fsync_of_replaced_dir_is_ambiguous(self):
        # The trio mutations land in A but the trio fsync
        # syncs B: neither "durable" nor "denial_durable"
        # may be claimed from B's completion.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        generation, attempt = supervisor._generation, supervisor._attempt
        outcome = {
            "record_dir_identity": self._identity_of(dir_a),
            "generation": generation, "attempt": attempt}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        real_fsync_dir = NativeSupervisor._fsync_dir

        def sync_b(parent):
            return real_fsync_dir(dir_b)

        try:
            with mock.patch.object(
                    NativeSupervisor, "_fsync_dir",
                    staticmethod(sync_b)):
                result = supervisor._reassert_trio_durably(
                    generation, attempt, "idle", "reset")
            self.assertEqual(result, "ambiguous")
            self.assertIsNone(
                NativeSupervisor._grant_fsync_proven(outcome))
            # Denial branch: the trio cannot land (commit
            # rewrite rejected), readable denial stands,
            # and its fsync syncs B instead of A.
            supervisor._write_quarantine_marker(
                "denial", generation=generation + 1,
                attempt="attX")
            real_write_commit = supervisor._write_commit_record

            def commit_rejected(gen, attempt=None, sealed=False):
                raise OSError("commit rewrite EIO (injected)")

            with mock.patch.object(
                    NativeSupervisor, "_fsync_dir",
                    staticmethod(sync_b)), \
                    mock.patch.object(
                        supervisor, "_write_commit_record",
                        commit_rejected):
                result = supervisor._reassert_trio_durably(
                    generation, attempt, "idle", "reset")
            self.assertNotEqual(result, "denial_durable")
            self.assertFalse(
                NativeSupervisor._denial_fsync_proven(outcome))
        finally:
            sink_local.box = None

    def test_grant_completion_recording_requires_matching_box(self):
        dir_a, dir_b, link = self._flip_dirs()
        identity_a = self._identity_of(dir_a)
        identity_b = self._identity_of(dir_b)
        sink = {"record_dir_identity": identity_a,
                "grant_fsync_box": {
                    "durable": True,
                    "fsync_dir_identity": identity_b}}
        # Boxless recording with a mismatched stored box
        # records nothing.
        NativeSupervisor._record_grant_fsync_completion(sink)
        self.assertFalse(sink.get("grant_fsync_completed"))
        # An explicit mismatched box records nothing.
        NativeSupervisor._record_grant_fsync_completion(
            sink, {"durable": True,
                   "fsync_dir_identity": identity_b})
        self.assertFalse(sink.get("grant_fsync_completed"))
        # A matching box records the completion.
        NativeSupervisor._record_grant_fsync_completion(
            sink, {"durable": True,
                   "fsync_dir_identity": identity_a})
        self.assertTrue(sink.get("grant_fsync_completed"))
        self.assertEqual(sink.get("grant_fsync_dir_identity"),
                         identity_a)

    def test_recorded_proof_shortcuts_require_bound_identity(self):
        dir_a, dir_b, link = self._flip_dirs()
        identity_a = self._identity_of(dir_a)
        identity_b = self._identity_of(dir_b)
        grant_sink = {
            "record_dir_identity": identity_a,
            "grant_mutation_uncertain": False,
            "grant_fsync_completed": True,
            "grant_fsync_box": {
                "durable": True,
                "fsync_dir_identity": identity_b}}
        self.assertIsNone(
            NativeSupervisor._grant_fsync_proven(grant_sink))
        grant_sink["grant_fsync_box"] = {
            "durable": True, "fsync_dir_identity": identity_a}
        self.assertIsNotNone(
            NativeSupervisor._grant_fsync_proven(grant_sink))
        denial_sink = {
            "record_dir_identity": identity_a,
            "denial_durable": True,
            "denial_fsync_completed": True,
            "denial_fsync_covered": ["write:quarantine"],
            "denial_fsync_dir_identity": identity_b,
            "grant_mutation_uncertain": False,
            "grant_fsync_completed": False,
            "grant_fsync_box": {}}
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(denial_sink))
        denial_sink["denial_fsync_dir_identity"] = identity_a
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(denial_sink))

    def test_write_rename_into_replaced_dir_fails_closed(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        state_in_a = os.path.join(dir_a, "state.json")
        with open(state_in_a, "rb") as stream:
            before = stream.read()
        real_replace = os.replace
        real_open = os.open

        def flip(target):
            tmp = link + ".flip"
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
            os.symlink(target, tmp)
            real_replace(tmp, link)

        def flipping_open(path, *args, **kwargs):
            # The write pinned A on entry; flip the path
            # to B before the temp file is created. The
            # mutation is descriptor-relative, so the
            # temp file and the rename still land in A;
            # the write then fails closed because the
            # path no longer names the directory its
            # fsync made durable.
            if ".tmp" in str(path):
                flip(dir_b)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(os, "open", flipping_open):
            with self.assertRaises(SupervisorError):
                supervisor._write_state_record(
                    "quarantined", "flip probe")
        # The rename landed in the pinned directory A,
        # never in the replacement B, and the write
        # reported no success for a path replay does
        # not follow.
        with open(state_in_a, "rb") as stream:
            self.assertNotEqual(stream.read(), before)
        self.assertFalse(
            os.path.exists(os.path.join(dir_b, "state.json")))

    # --- Descriptor-relative mutation regressions (red-team r2) ---
    #
    # Fix32 pinned the fsync and verified landings inside
    # the pinned directory, but the mutations themselves
    # (temp creation, rename, unlink) still resolved by
    # path: a symlink flipped between the pin and the
    # mutation diverted the mutation into the replacement
    # directory. Detection did not undo the side effect —
    # a marker removed in the replacement, or a sealed
    # commit written there, made the replacement
    # claimable while the step failed closed for the
    # pinned directory. Plain persistence also reported
    # success after a permanent replacement, claiming a
    # durability replay does not follow. Mutations are
    # now descriptor-relative, and every step re-verifies
    # that the record path still names the pinned
    # directory before reporting success.

    def _flip_to(self, link, target):
        tmp = link + ".flip"
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass
        os.symlink(target, tmp)
        os.replace(tmp, link)

    def _copy_records(self, source, dest):
        import shutil
        for name in os.listdir(source):
            shutil.copy2(os.path.join(source, name),
                         os.path.join(dest, name))

    def test_marker_unlink_flip_cannot_remove_replacement_marker(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor._write_quarantine_marker("quarantine")
        self._copy_records(dir_a, dir_b)
        marker_b = os.path.join(
            dir_b, "state.json.quarantine.json")
        real_unlink = os.unlink

        def flipping_unlink(path, *args, **kwargs):
            if "quarantine.json" in str(path):
                self._flip_to(link, dir_b)
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(os, "unlink", flipping_unlink):
            landed, durable = supervisor._unlink_record(
                supervisor._quarantine_marker_path)
        # The removal acted on the pinned directory A;
        # the replacement B keeps its marker, so claims
        # through the flipped path still deny, and the
        # unlink reports no landing for a path that no
        # longer names the pinned directory.
        self.assertFalse(
            os.path.exists(os.path.join(
                dir_a, "state.json.quarantine.json")))
        self.assertTrue(os.path.exists(marker_b))
        self.assertEqual((landed, durable), (False, False))
        fresh = self._flip_supervisor(link)
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_sealed_write_flip_cannot_complete_replacement_trio(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor._write_commit_record(
            supervisor._generation, sealed=False)
        self._copy_records(dir_a, dir_b)
        real_open = os.open

        def flipping_open(path, *args, **kwargs):
            if ".tmp" in str(path):
                self._flip_to(link, dir_b)
            return real_open(path, *args, **kwargs)

        with mock.patch.object(os, "open", flipping_open):
            with self.assertRaises(SupervisorError):
                supervisor._write_commit_record(
                    supervisor._generation, sealed=True)
        # The sealed commit landed in the pinned
        # directory A only; B's commit is still
        # unsealed and claims through the flipped path
        # still deny.
        with open(os.path.join(
                dir_b, "state.json.commit.json")) as stream:
            self.assertFalse(json.load(stream)["sealed"])
        with open(os.path.join(
                dir_a, "state.json.commit.json")) as stream:
            self.assertTrue(json.load(stream)["sealed"])
        fresh = self._flip_supervisor(link)
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_quarantine_write_permanent_flip_fails_closed(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        real_fsync_dir = NativeSupervisor._fsync_dir

        def flipping_fsync_dir(parent):
            self._flip_to(link, dir_b)
            return real_fsync_dir(parent)

        with mock.patch.object(
                NativeSupervisor, "_fsync_dir",
                staticmethod(flipping_fsync_dir)):
            with self.assertRaises(SupervisorError):
                supervisor._write_quarantine_marker("quarantine")
        # The marker is durable in the pinned directory
        # A, but the write reported no success: the
        # record path no longer names A.
        self.assertTrue(os.path.exists(os.path.join(
            dir_a, "state.json.quarantine.json")))

    def test_marker_unlink_permanent_flip_reports_no_landing(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor._write_quarantine_marker("quarantine")
        self._copy_records(dir_a, dir_b)
        real_fsync_dir = NativeSupervisor._fsync_dir

        def flipping_fsync_dir(parent):
            self._flip_to(link, dir_b)
            return real_fsync_dir(parent)

        with mock.patch.object(
                NativeSupervisor, "_fsync_dir",
                staticmethod(flipping_fsync_dir)):
            landed, durable = supervisor._unlink_record(
                supervisor._quarantine_marker_path)
        self.assertEqual((landed, durable), (False, False))
        self.assertTrue(os.path.exists(os.path.join(
            dir_b, "state.json.quarantine.json")))

    def test_pin_creation_interrupt_leaks_no_pin(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)

        class InterruptingList(list):
            def append(self, item):
                super().append(item)
                raise KeyboardInterrupt("injected at pin append")

        stack = InterruptingList()
        NativeSupervisor._pinned_dir_local.stack = stack
        try:
            with self.assertRaises(KeyboardInterrupt):
                supervisor._write_quarantine_marker("quarantine")
        finally:
            NativeSupervisor._pinned_dir_local.stack = []
        # The interrupted pin creation removed its entry
        # and closed its descriptor: no stale pin
        # governs later fsyncs of this path.
        self.assertEqual(stack, [])

    # --- Red-team round 3 regressions ---
    #
    # Fix33 made mutations descriptor-relative and steps
    # fail closed when the record path leaves the pinned
    # directory, but the round-3 probes confirmed the
    # identity agreement still had unbound legs: a short
    # os.write landed a truncated record as durable
    # success (and a short sentinel pwrite stranded the
    # flock behind a supervisor reporting itself free);
    # record reads and directory opens blocked forever on
    # FIFOs; a directory replaced between the inspection
    # reads and the mutation pin granted a lease on a
    # quarantined replacement; an interrupt at the temp
    # open stranded the temp file and its descriptor; and
    # grant avenues plus landing re-derivations carried
    # no directory identity, so landings split across a
    # replacement minted grant proof for the pinned
    # directory. Writes are now whole-or-failed, reads
    # are nonblocking regular-file reads, pins bind to
    # the inspected directory, and avenues/re-derivations
    # are identity-bound.

    def test_short_write_never_lands_truncated_record(self):
        supervisor = self.supervisor()
        real_write = os.write

        def short_write(fd, data):
            if len(data) > 20:
                return real_write(fd, data[:len(data) // 2])
            return real_write(fd, data)

        with mock.patch.object(os, "write", short_write):
            supervisor._write_state_record(
                "quarantined", "short write probe")
        with open(self.state_path, "rb") as stream:
            record = json.loads(stream.read())
        self.assertEqual(record["state"], "quarantined")
        self.assertEqual(record["detail"], "short write probe")

    def test_short_sentinel_write_never_strands_flock(self):
        supervisor = self.supervisor()
        real_pwrite = os.pwrite

        def short_pwrite(fd, data, offset):
            if len(data) == 16:
                return real_pwrite(fd, data[:8], offset)
            return real_pwrite(fd, data, offset)

        with mock.patch.object(os, "pwrite", short_pwrite):
            lease = supervisor.acquire_lease(horizon_ticks=4)
        lease.release()
        self.assertFalse(supervisor.status()["lock_held"])
        # The flock was really released: a rival acquires.
        rival = self.supervisor()
        rival_lease = rival.acquire_lease(horizon_ticks=4)
        rival_lease.release()

    def _run_with_timeout(self, fn, seconds=5):
        outcome = {}

        def run():
            try:
                outcome["value"] = fn()
            except BaseException as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        thread.join(seconds)
        self.assertFalse(
            thread.is_alive(),
            "operation blocked instead of failing closed")
        return outcome

    def test_fifo_record_fails_closed_without_blocking(self):
        self.supervisor()
        os.unlink(self.state_path)
        os.mkfifo(self.state_path)
        outcome = self._run_with_timeout(
            lambda: self.supervisor().status()["state"])
        self.assertEqual(outcome.get("value"), "quarantined")

    def test_fifo_marker_fails_closed_without_blocking(self):
        self.supervisor()
        os.mkfifo(self.quarantine_marker_path)
        outcome = self._run_with_timeout(
            lambda: self.supervisor().status()["state"])
        self.assertEqual(outcome.get("value"), "quarantined")

    def test_symlink_record_to_dev_zero_fails_closed(self):
        self.supervisor()
        os.unlink(self.state_path)
        os.symlink("/dev/zero", self.state_path)
        outcome = self._run_with_timeout(
            lambda: self.supervisor().status()["state"])
        self.assertEqual(outcome.get("value"), "quarantined")

    def test_symlink_record_is_not_followed(self):
        self.supervisor()
        elsewhere = os.path.join(self.tmp.name, "elsewhere.json")
        with open(self.state_path, "rb") as stream:
            payload = stream.read()
        with open(elsewhere, "wb") as stream:
            stream.write(payload)
        os.unlink(self.state_path)
        os.symlink(elsewhere, self.state_path)
        # The symlink target holds a valid idle record,
        # but a record name that is a link is not a
        # record: claims deny instead of following it.
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease(horizon_ticks=4)

    def test_fifo_record_directory_fails_closed(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        fifo = os.path.join(self.tmp.name, "fifo-dir")
        os.mkfifo(fifo)
        self._flip_to(link, fifo)
        outcome = self._run_with_timeout(
            lambda: supervisor._write_state_record(
                "quarantined", "fifo parent probe"))
        self.assertIn("error", outcome)

    def test_lease_grant_refused_when_dir_replaced_after_load(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor_b = self._flip_supervisor(dir_b)
        supervisor_b._write_quarantine_marker("B quarantined")
        marker_b = os.path.join(
            dir_b, "state.json.quarantine.json")
        real_load = NativeSupervisor._load_state
        flipped = []

        def flipping_load(instance, dir_fd=None):
            result = real_load(instance, dir_fd=dir_fd)
            if not flipped:
                flipped.append(True)
                self._flip_to(link, dir_b)
            return result

        with mock.patch.object(
                NativeSupervisor, "_load_state", flipping_load):
            with self.assertRaises(
                    (SupervisorError, QuarantinedError)):
                supervisor.acquire_lease(horizon_ticks=4)
        self.assertTrue(os.path.exists(marker_b))
        fresh = self._flip_supervisor(link)
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_load_replaced_mid_reads_fails_closed(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        self._copy_records(dir_a, dir_b)
        real_read_state = NativeSupervisor._read_state_record
        flipped = []

        def flipping_read_state(instance, dir_fd=None):
            if not flipped:
                flipped.append(True)
                self._flip_to(link, dir_b)
            return real_read_state(instance, dir_fd=dir_fd)

        with mock.patch.object(
                NativeSupervisor, "_read_state_record",
                flipping_read_state):
            state, _detail = supervisor._load_state()
        # B holds byte-identical copies, so the mixed
        # reads still form a grantable trio — but they
        # straddle a replacement and prove nothing.
        self.assertEqual(state, "quarantined")

    def test_temp_open_interrupt_leaves_no_orphan_or_fd(self):
        supervisor = self.supervisor()
        real_open = os.open

        def interrupting_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if ".tmp" in str(path) and "dir_fd" in kwargs:
                raise KeyboardInterrupt(
                    "injected at temp open")
            return fd

        def fd_count():
            return len(os.listdir("/proc/self/fd"))

        before = fd_count()
        with mock.patch.object(os, "open", interrupting_open):
            with self.assertRaises(KeyboardInterrupt):
                supervisor._write_state_record(
                    "quarantined", "temp leak probe")
        self.assertEqual(fd_count(), before)
        orphans = [name for name in os.listdir(self.tmp.name)
                   if ".tmp" in name]
        self.assertEqual(orphans, [])
        stack = getattr(
            NativeSupervisor._pinned_dir_local, "stack", [])
        self.assertEqual(stack, [])

    def test_grant_avenues_split_across_replacement_mint_no_proof(
            self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        self._flip_supervisor(dir_b)
        identity_a = self._identity_of(dir_a)
        sink = {"generation": 99, "attempt": "attempt-r3",
                "record_dir_identity": identity_a,
                "grant_event_seq": 0, "grant_avenues": set(),
                "grant_avenues_complete_seq": 0,
                "grant_mutation_uncertain": False}
        NativeSupervisor._ambiguity_sink_local.box = sink
        real_write_init = NativeSupervisor._write_init_marker
        real_write_commit = NativeSupervisor._write_commit_record

        def write_init(instance, generation, attempt=None):
            self._flip_to(link, dir_b)
            return real_write_init(
                instance, generation, attempt=attempt)

        def write_commit(instance, generation, attempt=None,
                         sealed=False):
            self._flip_to(link, dir_a)
            return real_write_commit(
                instance, generation, attempt=attempt,
                sealed=sealed)

        try:
            with mock.patch.object(
                    NativeSupervisor, "_write_init_marker",
                    write_init), \
                    mock.patch.object(
                        NativeSupervisor, "_write_commit_record",
                        write_commit):
                supervisor._run_grant_mutations(
                    99, "attempt-r3", "idle", "r3 probe")
        finally:
            NativeSupervisor._ambiguity_sink_local.box = None
        # Init/state avenues landed in B, commit/marker in
        # A: no directory received the whole trio, so no
        # grant proof may mint for A.
        self.assertFalse(
            NativeSupervisor._grant_overwrite_landed(sink))
        box = {"durable": True,
               "fsync_dir_identity": identity_a,
               "mutations": {},
               "grant_event_seq_at_completion": 10 ** 6}
        self.assertIsNone(
            NativeSupervisor._grant_fsync_proven(
                {**sink, "denial_fsync_boxes": [box],
                 "denial_fsync_box": box}))
        replay_a = self._flip_supervisor(dir_a)
        self.assertEqual(replay_a.status()["state"], "quarantined")

    def test_rollback_unlink_rederivation_bound_to_stamped_dir(
            self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        self._flip_supervisor(dir_b)
        os.unlink(os.path.join(dir_b, "state.json.commit.json"))
        sink = {"record_dir_identity": self._identity_of(dir_a)}
        NativeSupervisor._ambiguity_sink_local.box = sink

        def interrupting_unlink(instance, path):
            self._flip_to(link, dir_b)
            raise KeyboardInterrupt("injected in unlink avenue")

        try:
            with mock.patch.object(
                    NativeSupervisor, "_unlink_record",
                    interrupting_unlink):
                flags = supervisor._rollback_unlink_avenue(
                    supervisor._commit_record_path)
        finally:
            NativeSupervisor._ambiguity_sink_local.box = None
        restored, _durable, landed_visible, denial_unknown, \
            _attempted, _stop = flags
        # Absence sampled in B proves nothing about A's
        # commit record, which still stands: the avenue
        # reports uncertainty, never restored denial.
        self.assertTrue(os.path.exists(
            os.path.join(dir_a, "state.json.commit.json")))
        self.assertFalse(restored)
        self.assertFalse(landed_visible)
        self.assertTrue(denial_unknown)

    def test_rollback_write_rederivation_bound_across_flip(self):
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        self._flip_supervisor(dir_b)
        sink = {"record_dir_identity": self._identity_of(dir_a)}
        NativeSupervisor._ambiguity_sink_local.box = sink

        def flipping_write():
            self._flip_to(link, dir_b)
            raise KeyboardInterrupt("injected before rename")

        try:
            flags = supervisor._rollback_write_avenue(
                supervisor._quarantine_marker_path,
                flipping_write)
        finally:
            NativeSupervisor._ambiguity_sink_local.box = None
        restored, _durable, landed_visible, denial_unknown, \
            _attempted = flags
        # The destination identity changed only because
        # the directory flipped; no rename landed. The
        # avenue must not record a landing from the
        # replacement's destination identity.
        self.assertFalse(restored)
        self.assertFalse(landed_visible)
        self.assertTrue(denial_unknown)

    def test_hardlinked_record_write_replaces_only_named_link(
            self):
        supervisor = self.supervisor()
        alias = os.path.join(self.tmp.name, "state-alias.json")
        os.link(self.state_path, alias)
        with open(alias, "rb") as stream:
            before = stream.read()
        supervisor._write_state_record(
            "quarantined", "hardlink probe")
        with open(alias, "rb") as stream:
            self.assertEqual(stream.read(), before)
        with open(self.state_path, "rb") as stream:
            record = json.loads(stream.read())
        self.assertEqual(record["state"], "quarantined")

    def test_dest_identity_in_dir_fifo_does_not_block(self):
        dir_a, dir_b, link = self._flip_dirs()
        fifo = os.path.join(dir_a, "fifo-rec")
        os.mkfifo(fifo)
        dir_fd = os.open(dir_a, os.O_RDONLY)
        self.addCleanup(os.close, dir_fd)
        outcome = {}

        def probe():
            outcome["identity"] = NativeSupervisor \
                ._dest_identity_in_dir(dir_fd, "fifo-rec")

        thread = threading.Thread(target=probe, daemon=True)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        stat = os.lstat(fifo)
        self.assertEqual(
            outcome["identity"], (stat.st_dev, stat.st_ino))

    # -- Sol round 34 (parts A+B) regressions ---------------------------

    @staticmethod
    def _dir_fsync_eio(real_fsync):
        import errno
        import stat as stat_module

        def fsync(fd):
            if stat_module.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError(errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        return fsync

    def test_unlink_does_not_inherit_earlier_write_completion(self):
        # Sol r34 A1: a durability box shared across a
        # marker write and a commit unlink retains the
        # write's sync completion; when the unlink's own
        # syncs all fail, the unlink must not report
        # durable on the earlier sync, which preceded it.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        try:
            supervisor._write_quarantine_marker(
                "r34 A1 probe", generation=1,
                attempt=supervisor._attempt)
            self.assertTrue(box["durable"])
            with mock.patch.object(
                    os, "fsync",
                    self._dir_fsync_eio(os.fsync)):
                landed, durable = supervisor._unlink_record(
                    supervisor._commit_record_path)
        finally:
            NativeSupervisor._durability_box_local.box = None
        self.assertTrue(landed)
        self.assertFalse(durable)
        self.assertFalse(os.path.exists(self.commit_record_path))

    def test_unlink_oserror_path_rechecks_directory_identity(self):
        # Sol r34 A2: the unlink lands in pinned A but
        # reports EIO after the path flipped to B; the
        # OSError return must recheck the pin identity
        # and report not landed for the directory
        # replay follows (B still holds its record).
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        self.clean_run(self._flip_supervisor(dir_b))
        supervisor = self._flip_supervisor(link)
        real_unlink = os.unlink
        flipped = []

        def flipping_unlink(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if not flipped:
                flipped.append(True)
                tmp = link + ".flip"
                os.symlink(dir_b, tmp)
                os.replace(tmp, link)
                raise OSError(5, "unlink EIO (injected)")
            return result

        with mock.patch.object(os, "unlink", flipping_unlink):
            landed, durable = supervisor._unlink_record(
                supervisor._commit_record_path)
        self.assertFalse(os.path.exists(
            os.path.join(dir_a, "state.json.commit.json")))
        self.assertTrue(os.path.exists(
            os.path.join(dir_b, "state.json.commit.json")))
        self.assertFalse(landed)
        self.assertFalse(durable)

    def test_unlink_completion_binds_own_landing_sequence(self):
        # Sol r35 A1: a callback sync completing after
        # the unlink started but before it landed
        # persisted the pre-unlink state; when the
        # unlink's own fsyncs then fail, the unlink
        # must not report durable on that completion.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        syncs_allowed = {"value": True}
        real_fsync = os.fsync
        real_unlink = os.unlink
        record_dir_identity = self._identity_of(self.tmp.name)

        def gated_fsync(fd):
            import stat as stat_module
            if stat_module.S_ISDIR(os.fstat(fd).st_mode) \
                    and not syncs_allowed["value"]:
                raise OSError("dir fsync EIO (injected)")
            return real_fsync(fd)

        def callback_unlink(path, *args, **kwargs):
            # An earlier mutation lands and its sync
            # completes inside the unlink call, before
            # the unlink itself lands.
            try:
                NativeSupervisor \
                    ._record_mutation_classification(
                        box, ("write", "state.json", None),
                        "landed",
                        dir_identity=record_dir_identity)
            except TypeError:
                NativeSupervisor \
                    ._record_mutation_classification(
                        box, ("write", "state.json", None),
                        "landed")
            NativeSupervisor._fsync_dir(self.tmp.name)
            syncs_allowed["value"] = False
            return real_unlink(path, *args, **kwargs)

        try:
            supervisor._write_quarantine_marker("quarantine")
            self.assertTrue(box["durable"])
            with mock.patch.object(os, "fsync", gated_fsync), \
                    mock.patch.object(os, "unlink",
                                      callback_unlink):
                landed, durable = supervisor._unlink_record(
                    supervisor._commit_record_path)
        finally:
            NativeSupervisor._durability_box_local.box = None
        self.assertTrue(landed)
        self.assertFalse(durable)

    def test_unlink_unknown_identity_never_durable(self):
        # Sol r35 A1: an interrupt during the identity
        # fstat is swallowed as an unknown identity;
        # that unknown must leave durability unproven,
        # never zero the comparison into a pass.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        real_fstat = os.fstat
        real_fsync = os.fsync
        fstat_fault = {"armed": False, "fired": False}

        def faulting_fstat(fd):
            import stat as stat_module
            result = real_fstat(fd)
            if fstat_fault["armed"] \
                    and not fstat_fault["fired"] \
                    and stat_module.S_ISDIR(result.st_mode):
                fstat_fault["fired"] = True
                raise KeyboardInterrupt
            return result

        def gated_fsync(fd):
            import stat as stat_module
            if fstat_fault["armed"] \
                    and stat_module.S_ISDIR(
                        real_fstat(fd).st_mode):
                raise OSError("dir fsync EIO (injected)")
            return real_fsync(fd)

        try:
            supervisor._write_quarantine_marker("quarantine")
            self.assertTrue(box["durable"])
            fstat_fault["armed"] = True
            with mock.patch.object(os, "fstat",
                                   faulting_fstat), \
                    mock.patch.object(os, "fsync",
                                      gated_fsync):
                landed, durable = supervisor._unlink_record(
                    supervisor._commit_record_path)
        finally:
            NativeSupervisor._durability_box_local.box = None
        self.assertTrue(fstat_fault["fired"])
        self.assertTrue(landed)
        self.assertFalse(durable)

    def test_identity_mismatch_downgrades_shared_landing(self):
        # Sol r35 A2: an unlink whose identity recheck
        # fails returns (False, False), and the shared
        # per-mutation record must stop counting the
        # landing — a later sync of the replacement
        # directory must not count it as denial made
        # durable there.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        supervisor._write_quarantine_marker("quarantine")
        self._copy_records(dir_a, dir_b)
        box = {"landed": False, "durable": False}
        NativeSupervisor._durability_box_local.box = box
        real_unlink = os.unlink

        def flipping_unlink(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            self._flip_to(link, dir_b)
            return result

        try:
            with mock.patch.object(os, "unlink",
                                   flipping_unlink):
                landed, durable = supervisor._unlink_record(
                    supervisor._quarantine_marker_path)
        finally:
            NativeSupervisor._durability_box_local.box = None
        self.assertFalse(landed)
        self.assertFalse(durable)
        classifications = {
            state for (_op, name, _attempt), state
            in box.get("mutations", {}).items()
            if "quarantine" in name}
        self.assertEqual(classifications, {"uncertain"})
        # A completing sync of directory B records no
        # covered denial from the downgraded landing.
        box["fsync_dir_identity"] = self._identity_of(dir_b)
        box["durable"] = True
        sink = {"record_dir_identity":
                self._identity_of(dir_b)}
        NativeSupervisor._record_denial_fsync_completion(
            sink, box)
        self.assertFalse(sink.get("denial_fsync_completed"))
        self.assertFalse(
            NativeSupervisor._box_covered_denial(box))

    def test_seal_recovery_rejects_foreign_landing_evidence(self):
        # Sol r35 A3: the seal lands in A, its fsync
        # fails, and the path flips to B before the
        # recovery pin. Confirmation in B finds no
        # seal; the rename box's landed evidence from
        # A must not join a sync of B into a durable
        # seal B never held.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        self.clean_run(supervisor)
        supervisor._write_quarantine_marker("quarantine")
        supervisor._load_state()
        generation = supervisor._generation
        attempt = supervisor._attempt
        self._copy_records(dir_a, dir_b)
        os.unlink(os.path.join(
            dir_b, "state.json.commit.json"))
        real_fsync = os.fsync
        dir_syncs = {"count": 0}

        def faulting_fsync(fd):
            import stat as stat_module
            if stat_module.S_ISDIR(os.fstat(fd).st_mode):
                dir_syncs["count"] += 1
                if dir_syncs["count"] == 1:
                    self._flip_to(link, dir_b)
                    raise OSError("seal fsync EIO (injected)")
            return real_fsync(fd)

        seal_box = {}
        with mock.patch.object(os, "fsync", faulting_fsync):
            state, durable, _error = \
                supervisor._seal_commit_record(
                    generation, attempt, seal_box)
        self.assertFalse(durable)
        self.assertNotEqual(state, "landed")

    def test_trio_confirmation_syncs_inspected_directory(self):
        # Sol r35 A4: the trio verification inspects A
        # (the path temporarily names A) while the
        # decision governs B, whose marker cannot be
        # unlinked. Syncing B must never report grant
        # durable from A's verification while B's
        # marker still denies.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        attempt = "a" * 32
        generation = 1
        supervisor._write_init_marker(
            generation, attempt=attempt)
        supervisor._write_state_record(
            "idle", "", generation=generation,
            attempt=attempt)
        supervisor._write_commit_record(
            generation, attempt=attempt, sealed=True)
        self._flip_to(link, dir_b)
        supervisor._write_quarantine_marker("quarantine")
        identity_b = self._identity_of(dir_b)
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "denial_landed": True,
            "denial_unknown": False,
            "denial_unknown_dirs": set(),
            "denial_fsync_completed": False,
            "denial_classification_pending": False,
            "denial_durable": False,
            "grant_avenues": set(),
            "grant_overwrite_landed": False,
            "grant_overwrite_verified": False,
            "committed": False,
            "record_dir_identity": identity_b}
        real_load = NativeSupervisor._load_state
        real_unlink = os.unlink

        def flipping_load(self_, *args, **kwargs):
            self._flip_to(link, dir_a)
            try:
                try:
                    return real_load(self_, *args, **kwargs)
                except TypeError:
                    return real_load(self_)
            finally:
                self._flip_to(link, dir_b)

        def blocked_marker_unlink(path, *args, **kwargs):
            if "quarantine.json" in str(path):
                raise PermissionError(
                    "marker unlink blocked (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(NativeSupervisor,
                                   "_load_state",
                                   flipping_load), \
                    mock.patch.object(os, "unlink",
                                      blocked_marker_unlink):
                trio = supervisor._reassert_trio_durably(
                    generation, attempt, "idle", outcome)
        finally:
            sink_local.box = None
        self.assertNotEqual(trio, "durable")
        self.assertTrue(os.path.exists(os.path.join(
            dir_b, "state.json.quarantine.json")))

    def test_trio_reads_fail_exhaustion_never_commits(self):
        # Sol r35 B1: when every trio read fails and
        # the avenues stay incomplete (the marker
        # unlink cannot land), exhaustion is
        # unresolved — never a clean failure the
        # fallback may commit over a denying marker.
        supervisor = self.supervisor()
        self._quarantine(supervisor)
        supervisor._load_state()
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "denial_landed": True,
            "denial_unknown": False,
            "denial_unknown_dirs": set(),
            "denial_fsync_completed": False,
            "denial_classification_pending": False,
            "denial_durable": False,
            "grant_avenues": set(),
            "grant_overwrite_landed": False,
            "grant_overwrite_verified": False,
            "committed": False}
        real_read = NativeSupervisor._read_record_text
        real_unlink = os.unlink

        def failing_read(path, *args, **kwargs):
            raise OSError("record read EIO (injected)")

        def blocked_marker_unlink(path, *args, **kwargs):
            if "quarantine.json" in str(path):
                raise PermissionError(
                    "marker unlink blocked (injected)")
            return real_unlink(path, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    NativeSupervisor, "_read_record_text",
                    staticmethod(failing_read)), \
                    mock.patch.object(os, "unlink",
                                      blocked_marker_unlink):
                trio = supervisor._reassert_trio_durably(
                    generation, attempt, "idle", outcome)
        finally:
            sink_local.box = None
        self.assertEqual(trio, "unresolved")
        self.assertTrue(os.path.exists(
            self.quarantine_marker_path))

    def test_transient_seal_classification_retries(self):
        # Sol r35 B2: the seal fsync completes, then a
        # transient stat error fails the write's
        # post-fsync recheck and an interrupt preempts
        # the recovery pin, leaving the seal
        # unclassified with commit reads failing. The
        # pre-rollback proof check must retry
        # classification before rollback hides the
        # durable seal: raising here would raise over
        # the trio replay grants.
        seed = self.supervisor()
        self.clean_run(seed)
        with open(self.init_marker_path, "w") as handle:
            handle.write("{corrupt")
        restarted = self.supervisor()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read = NativeSupervisor._read_record_text
        real_stat = os.stat
        real_open = os.open
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path,
                        self.state_path]
        durable = {"snapshot": self._durable_snapshot(
            record_paths)}
        fsyncs = {"count": 0}
        faults = {"commit_reads": 0, "stat_fired": 0,
                  "open_fired": False}

        def tracking_fsync(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] >= 8:
                raise SupervisorError(
                    "directory fsync failed (injected)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(
                record_paths)
            return result

        def fault_read(path, *args, **kwargs):
            if fsyncs["count"] >= 7 \
                    and self._arg_is(
                        path, self.commit_record_path) \
                    and faults["commit_reads"] < 3:
                faults["commit_reads"] += 1
                raise OSError("transient EIO (injected)")
            try:
                return real_read(
                    path, dir_fd=kwargs.get("dir_fd"))
            except TypeError:
                return real_read(path)

        def fault_stat(path, *args, **kwargs):
            # Two transient stat errors: the write's
            # post-fsync recheck and the pre-rollback
            # proof check's identity sampling.
            if fsyncs["count"] >= 7 \
                    and faults["stat_fired"] < 2 \
                    and str(path) == self.tmp.name \
                    and "dir_fd" not in kwargs:
                faults["stat_fired"] += 1
                raise OSError("transient stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        def fault_open(path, *args, **kwargs):
            if fsyncs["count"] == 7 \
                    and not faults["open_fired"] \
                    and str(path) == self.tmp.name:
                faults["open_fired"] = True
                raise KeyboardInterrupt
            return real_open(path, *args, **kwargs)

        reset_succeeded = False
        with mock.patch.object(
                NativeSupervisor, "_fsync_dir",
                staticmethod(tracking_fsync)), \
                mock.patch.object(
                    NativeSupervisor, "_read_record_text",
                    staticmethod(fault_read)), \
                mock.patch.object(os, "stat", fault_stat), \
                mock.patch.object(os, "open", fault_open):
            try:
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
                reset_succeeded = True
            except BaseException:
                pass
        self.assertEqual(faults["stat_fired"], 2)
        self.assertTrue(faults["open_fired"])
        self.assertTrue(reset_succeeded)
        self.assertTrue(self._replay_grants(
            durable["snapshot"], record_paths))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")

    def test_reassertion_shortcut_requires_commit_record(self):
        # Sol r35 B3: the rollback commit unlink lands
        # and re-assertion cannot recreate the commit
        # record; the exhaustion shortcut must not
        # commit on an absent marker and a landed seal
        # while the commit record is missing.
        seed = self.supervisor()
        self.clean_run(seed)
        with open(self.init_marker_path, "w") as handle:
            handle.write("{corrupt")
        restarted = self.supervisor()
        real_fsync_dir = NativeSupervisor._fsync_dir
        real_read = NativeSupervisor._read_record_text
        real_write = NativeSupervisor._write_json_atomic
        record_paths = [self.init_marker_path,
                        self.quarantine_marker_path,
                        self.commit_record_path,
                        self.state_path]
        durable = {"snapshot": self._durable_snapshot(
            record_paths)}
        fsyncs = {"count": 0}

        def tracking_fsync(parent):
            fsyncs["count"] += 1
            if fsyncs["count"] >= 8:
                raise SupervisorError(
                    "directory fsync failed (injected)")
            result = real_fsync_dir(parent)
            durable["snapshot"] = self._durable_snapshot(
                record_paths)
            return result

        def fault_read(path, *args, **kwargs):
            if fsyncs["count"] >= 7 \
                    and self._arg_is(
                        path, self.commit_record_path):
                raise OSError("transient EIO (injected)")
            try:
                return real_read(
                    path, dir_fd=kwargs.get("dir_fd"))
            except TypeError:
                return real_read(path)

        def fault_write(path, payload):
            if fsyncs["count"] >= 7 \
                    and self._arg_is(
                        path, self.commit_record_path):
                raise SupervisorError(
                    "commit write failed (injected)")
            return real_write(path, payload)

        reset_succeeded = False
        with mock.patch.object(
                NativeSupervisor, "_fsync_dir",
                staticmethod(tracking_fsync)), \
                mock.patch.object(
                    NativeSupervisor, "_read_record_text",
                    staticmethod(fault_read)), \
                mock.patch.object(
                    NativeSupervisor, "_write_json_atomic",
                    staticmethod(fault_write)):
            try:
                restarted.operator_reset(
                    "init marker corrupt; reinspected")
                reset_succeeded = True
            except BaseException:
                pass
        self.assertFalse(reset_succeeded)
        self.assertFalse(os.path.exists(
            self.commit_record_path))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"],
                         "quarantined")

    def test_trio_exhaustion_with_marker_visible_never_commits(self):
        # Sol r34 B1: re-assertion rounds exhaust with
        # the quarantine marker still visible (marker
        # removal keeps failing) and every sync cleanly
        # failing. That is visible denial, not a clean
        # failure the commit may stand on: success
        # requires a claimable record.
        supervisor = self.supervisor()
        self._quarantine(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt

        def no_grant_mutations(*args, **kwargs):
            return None

        with mock.patch.object(
                NativeSupervisor, "_run_grant_mutations",
                no_grant_mutations), \
                mock.patch.object(
                    os, "fsync",
                    self._dir_fsync_eio(os.fsync)):
            trio = supervisor._reassert_trio_durably(
                generation, attempt, "idle", "")
        self.assertEqual(trio, "denial_visible")
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    NativeSupervisor, "_run_grant_mutations",
                    no_grant_mutations), \
                    mock.patch.object(
                        os, "fsync",
                        self._dir_fsync_eio(os.fsync)):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "quarantined")

    def test_seal_recovery_syncs_confirmed_directory_only(self):
        # Sol r34 A3: the seal lands in A, its sync
        # fails, recovery confirms the seal in A, then
        # the path flips to B before the confirming
        # sync. Syncing B must not report the seal
        # durable: B never held it.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        seal_box = {}
        fail_dirs = [True]
        real_fsync = os.fsync
        import stat as stat_module

        def fsync(fd):
            if fail_dirs[0] and stat_module.S_ISDIR(
                    os.fstat(fd).st_mode):
                raise OSError(5, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def confirming_seal(instance, gen, att, box=None,
                            dir_fd=None, publish_guard=None):
            tmp = link + ".flip"
            os.symlink(dir_b, tmp)
            os.replace(tmp, link)
            fail_dirs[0] = False
            if box is not None:
                box["state"] = "landed"
            return "landed"

        with mock.patch.object(os, "fsync", fsync), \
                mock.patch.object(
                    NativeSupervisor, "_confirm_seal",
                    confirming_seal):
            state, durable, _error = \
                supervisor._seal_commit_record(
                    generation, attempt, seal_box)
        self.assertEqual(state, "landed")
        self.assertFalse(durable)
        self.assertFalse(seal_box["durable"])

    def test_durable_seal_classified_before_rollback_hides_it(self):
        # Sol r34 B2: the seal write and its directory
        # sync complete, then an interrupt lands before
        # the seal classification is recorded. The
        # failure decision must account for the durable
        # seal (classify before rollback mutations hide
        # it), not raise over the trio replay grants.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "pre_seal", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        real_proven = NativeSupervisor._box_sync_proven
        fired = []

        def interrupting_proven(instance, box, sink):
            if not fired:
                fired.append(True)
                raise KeyboardInterrupt(
                    "interrupt after seal sync (injected)")
            return real_proven(instance, box, sink)

        with mock.patch.object(
                NativeSupervisor, "_box_sync_proven",
                interrupting_proven):
            with self.assertRaises(KeyboardInterrupt):
                supervisor._seal_commit_record(
                    generation, attempt, outcome)
        self.assertTrue(fired)
        self.assertEqual(outcome["state"], "unknown")
        rename_box = outcome.get("seal_rename_box") or {}
        self.assertTrue(rename_box.get("durable"))
        with mock.patch.object(
                os, "fsync",
                self._dir_fsync_eio(os.fsync)):
            decision = supervisor._decide_reset_failure(outcome)
        self.assertTrue(decision)
        self.assertEqual(outcome["decision"], "commit")
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.clean_run(fresh)


    # -- Sol round 36 (parts A+B) regressions ---------------------------

    def test_fallback_sync_must_cover_recovered_landing(self):
        # Sol r36 A1: a sync completing in the shared
        # fallback box before the marker rename lands
        # must not prove the landing durable: the
        # fallback skips its confirming fsync only on
        # a completion covering the landing sequence,
        # never on the bare durable bit.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        real_replace = os.replace
        real_fsync = os.fsync
        import errno
        import stat as stat_module
        state = {"pre_synced": False}

        def fsync(fd):
            if state["pre_synced"] and stat_module.S_ISDIR(
                    os.fstat(fd).st_mode):
                raise OSError(
                    errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not state["pre_synced"]:
                # A same-thread sync completes in the
                # shared box before the rename lands.
                NativeSupervisor._fsync_dir(
                    os.path.dirname(self.state_path))
                state["pre_synced"] = True
            return real_replace(src, dst, *args, **kwargs)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "fsync", fsync), \
                    mock.patch.object(os, "replace", replace):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(state["pre_synced"])
        # The pre-landing sync proves no denial: the
        # classification settles on the grant side
        # (the trio re-asserts over the undurable
        # marker and the durable seal governs), and
        # no durable denial is recorded from the
        # sync that preceded the landing.
        self.assertTrue(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(outcome))
        fresh = self.supervisor()
        self.assertEqual(fresh.status()["state"], "idle")
        self.clean_run(fresh)

    def test_foreign_write_landing_not_paired_with_local_sync(self):
        # Sol r36 A2: a marker rename landing in a
        # replacement directory B (raising after the
        # rename) must not pair with a confirming
        # fsync of the stamped directory A: the
        # landing is uncertain for A, and A — whose
        # trio still stands — records no durable
        # denial.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat
        import errno

        def flip(target):
            tmp = link + ".flip"
            os.symlink(target, tmp)
            os.replace(tmp, link)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not replace.done:
                replace.done = True
                result = real_replace(src, dst, *args, **kwargs)
                flip(dir_a)
                raise OSError(
                    errno.EIO, "replace EIO after landing")
            return real_replace(src, dst, *args, **kwargs)
        replace.done = False

        stat_fail = {"on": False}

        def unlink(path, *args, **kwargs):
            if str(path).endswith(".commit.json"):
                # The write handler's landing proof
                # has run by now; marker stats fail
                # only for the fallback's sampling.
                stat_fail["on"] = True
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def stat(path, *args, **kwargs):
            if stat_fail["on"] and str(path).endswith(
                    ".quarantine.json"):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        flip(dir_b)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        supervisor, "_load_state",
                        side_effect=OSError(
                            "read EIO (injected)")):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertFalse(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(outcome))
        # A's trio was never touched: a fresh
        # supervisor on A still grants.
        fresh = self._flip_supervisor(dir_a)
        self.assertEqual(fresh.status()["state"], "idle")

    def test_seal_retry_does_not_publish_replacement_classification(self):
        # Sol r36 A3: with the decision stamped for A,
        # a retry pinning replacement B must not
        # publish B's seal classification into A's
        # outcome.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        # B holds a sealed commit bound to the same
        # generation and attempt.
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit_bytes = stream.read()
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(commit_bytes)
        tmp = link + ".flip"
        os.symlink(dir_b, tmp)
        os.replace(tmp, link)
        outcome = {
            "state": "unknown",
            "record_dir_identity": self._identity_of(dir_a)}
        seal_state = supervisor._classify_seal_with_retries(
            outcome, generation, attempt)
        self.assertEqual(seal_state, "unknown")
        self.assertEqual(outcome["state"], "unknown")

    def test_replaced_load_is_unreadable_not_readable_denial(self):
        # Sol r36 A4: a load whose final identity
        # check finds the path replaced returns
        # quarantined, but it describes no single
        # directory: it must read as unreadable so
        # re-assertion retries instead of crediting
        # readable denial over the pinned grant.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        pin = NativeSupervisor._pin_dir(link)
        real_read_state = supervisor._read_state_record

        def flipping_read_state(*args, **kwargs):
            tmp = link + ".flip"
            os.symlink(dir_b, tmp)
            os.replace(tmp, link)
            return real_read_state(*args, **kwargs)

        try:
            with mock.patch.object(
                    supervisor, "_read_state_record",
                    flipping_read_state):
                visible_state, _detail = supervisor._load_state(
                    dir_fd=pin["fd"])
        finally:
            NativeSupervisor._unpin_dir(pin)
        self.assertEqual(visible_state, "quarantined")
        self.assertTrue(supervisor._records_unreadable)

    def test_preseal_recovery_syncs_read_directory_only(self):
        # Sol r36 A5: the unsealed-commit recovery
        # reads and syncs through one pin: a path
        # flip between the confirmation read and
        # the confirming fsync must not sync the
        # replacement.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(
                    self.world.make_runner(
                        failure=TimeoutError("deadline")),
                    timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"],
                         "quarantined")
        real_fsync = os.fsync
        real_write_commit = supervisor._write_commit_record
        real_read_commit = supervisor._read_commit_record
        import errno
        import stat as stat_module
        state = {"fail_dirs": False, "flipped": False,
                 "written": False}
        synced = []

        def fsync(fd):
            if stat_module.S_ISDIR(os.fstat(fd).st_mode):
                stat_result = os.fstat(fd)
                synced.append(
                    (stat_result.st_dev, stat_result.st_ino))
                if state["fail_dirs"]:
                    raise OSError(
                        errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def write_commit(*args, **kwargs):
            state["fail_dirs"] = True
            try:
                return real_write_commit(*args, **kwargs)
            finally:
                state["fail_dirs"] = False
                state["written"] = True

        def read_commit(*args, **kwargs):
            result = real_read_commit(*args, **kwargs)
            if state["written"] and not state["flipped"]:
                state["flipped"] = True
                tmp = link + ".flip"
                os.symlink(dir_b, tmp)
                os.replace(tmp, link)
            return result

        with mock.patch.object(os, "fsync", fsync), \
                mock.patch.object(
                    supervisor, "_write_commit_record",
                    write_commit), \
                mock.patch.object(
                    supervisor, "_read_commit_record",
                    read_commit), \
                mock.patch.object(
                    supervisor, "_decide_reset_failure",
                    return_value=False):
            with self.assertRaises(SupervisorError):
                supervisor.operator_reset(
                    "preseal recovery probe")
        self.assertTrue(state["flipped"])
        self.assertIn(self._identity_of(dir_a), synced)
        self.assertNotIn(self._identity_of(dir_b), synced)

    def test_seal_classification_survives_interrupt_after_recording(self):
        # Sol r36 B1: a classification recorded in
        # shared state stays authoritative when an
        # interrupt lands before the retry helper
        # receives the result; the helper must not
        # substitute "unknown" and exhaust.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "unknown",
            "record_dir_identity": self._identity_of(
                os.path.dirname(self.state_path))}
        real_confirm = NativeSupervisor._confirm_seal

        def confirming_then_interrupt(instance, gen, att,
                                      box=None, dir_fd=None,
                                      publish_guard=None):
            real_confirm(instance, gen, att, box,
                         dir_fd=dir_fd)
            raise KeyboardInterrupt(
                "interrupt after recording (injected)")

        with mock.patch.object(
                NativeSupervisor, "_confirm_seal",
                confirming_then_interrupt):
            seal_state = supervisor \
                ._classify_seal_with_retries(
                    outcome, generation, attempt)
        self.assertEqual(seal_state, "landed")
        self.assertEqual(outcome["state"], "landed")

    def test_interrupted_reassertion_checks_directory_before_commit(self):
        # Sol r36 B2: an interrupted re-assertion
        # whose record path has left the pinned
        # directory must apply the same identity
        # check as normal return before accepting
        # the recorded commit.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}

        def departing_reassert(*args, **kwargs):
            tmp = link + ".flip"
            os.symlink(dir_b, tmp)
            os.replace(tmp, link)
            outcome["committed"] = True
            raise KeyboardInterrupt(
                "interrupt after commit recording")

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(
                    supervisor, "_reassert_sealed_commit",
                    departing_reassert):
                result = supervisor._reassert_recorded(
                    generation, attempt, "idle", "",
                    outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertFalse(result)
        self.assertFalse(outcome["committed"])

    # -- Sol round 37 regressions -------------------------------------------

    def test_denial_completion_requires_stamp_when_sequences_recorded(
            self):
        # Sol r37 A1-1: a box carrying landing
        # sequences but no completion stamp cannot
        # prove coverage — the stamp's absence beside
        # recorded sequences means the completion it
        # would bind was never stamped, and a landing
        # sequenced after the sync must not borrow it.
        # A pre-sequence box (no sequence evidence at
        # all) keeps the legacy reading.
        identity = self._identity_of(self.tmp.name)
        key = ("write", "state.json.quarantine.json", "attempt")
        sequenced = {
            "durable": True,
            "fsync_dir_identity": identity,
            "landed": True,
            "mutation_seq": 2,
            "mutation_seqs": {key: 1},
            "mutation_dirs": {key: identity},
            "recovered_landing_seq": 2}
        self.assertFalse(
            NativeSupervisor._box_denial_completion_covers(
                sequenced))
        legacy = {
            "durable": True,
            "fsync_dir_identity": identity,
            "mutations": {key: "landed"},
            "mutation_dirs": {key: identity}}
        self.assertTrue(
            NativeSupervisor._box_denial_completion_covers(
                legacy))

    def test_prelanding_sync_without_stamp_never_proves_denial(self):
        # Sol r37 A1-1: a sync completing before the
        # marker rename sets the durable bit, but its
        # sequence stamp is preempted; the marker then
        # lands with only its aggregate recorded, and
        # every later sync fails. The pre-landing sync
        # persisted the pre-landing state, so no
        # durable denial may be recorded from it.
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        real_replace = os.replace
        real_fsync = os.fsync
        real_record = NativeSupervisor \
            ._record_mutation_classification
        import errno
        import stat as stat_module
        state = {"pre_synced": False, "partial": False}

        def fsync(fd):
            if state["pre_synced"] and stat_module.S_ISDIR(
                    os.fstat(fd).st_mode):
                raise OSError(
                    errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not state["pre_synced"]:
                NativeSupervisor._fsync_dir(
                    os.path.dirname(self.state_path))
                # Simulate the stamp preemption: the
                # durable bit stands, the sequence
                # stamp never landed.
                box = NativeSupervisor \
                    ._active_durability_box()
                box.pop("durable_mutation_seqs", None)
                state["pre_synced"] = True
            return real_replace(src, dst, *args, **kwargs)

        def partial_record(box, key, classification,
                           dir_identity=None):
            if classification == "landed" \
                    and not state["partial"]:
                state["partial"] = True
                seq = box.get("mutation_seq", 0) + 1
                update = {
                    "landed": True,
                    "mutation_seq": seq,
                    "mutation_seqs": {key: seq}}
                if NativeSupervisor._identity_proven(
                        dir_identity):
                    update["mutation_dirs"] = {
                        key: dir_identity}
                box.update(update)
                raise KeyboardInterrupt(
                    "interrupt after aggregate (injected)")
            return real_record(
                box, key, classification,
                dir_identity=dir_identity)

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "fsync", fsync), \
                    mock.patch.object(os, "replace", replace), \
                    mock.patch.object(
                        NativeSupervisor,
                        "_record_mutation_classification",
                        staticmethod(partial_record)):
                supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(state["pre_synced"])
        self.assertTrue(state["partial"])
        self.assertFalse(outcome.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(outcome))

    def test_fallback_verification_binds_load_to_synced_directory(
            self):
        # Sol r37 A1-2: the fallback syncs A with
        # classification pending; the verification
        # load reads B throughout and the path returns
        # to A before the final identity sample. B's
        # marker must not pair with A's sync: the
        # load binds to the synced directory, so the
        # retry reads A's intact trio and the commit
        # stands.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat
        real_load = NativeSupervisor._load_state
        import errno

        def flip(target):
            tmp = link + ".flip"
            os.symlink(target, tmp)
            os.replace(tmp, link)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not replace.done:
                replace.done = True
                result = real_replace(src, dst, *args, **kwargs)
                flip(dir_a)
                raise OSError(
                    errno.EIO, "replace EIO after landing")
            return real_replace(src, dst, *args, **kwargs)
        replace.done = False

        stat_fail = {"on": False}

        def unlink(path, *args, **kwargs):
            if str(path).endswith(".commit.json"):
                stat_fail["on"] = True
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def stat(path, *args, **kwargs):
            if stat_fail["on"] and str(path).endswith(
                    ".quarantine.json"):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        flipped = []

        def flipping_load(instance, dir_fd=None):
            if flipped:
                return real_load(instance, dir_fd=dir_fd)
            flipped.append(True)
            flip(dir_b)
            try:
                return real_load(instance, dir_fd=dir_fd)
            finally:
                flip(dir_a)

        flip(dir_b)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_load_state",
                        flipping_load):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertTrue(flipped)
        self.assertTrue(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(outcome))
        fresh = self._flip_supervisor(dir_a)
        self.assertEqual(fresh.status()["state"], "idle")

    def test_seal_recovery_pin_must_match_decision_directory(self):
        # Sol r37 A2-1: the reset inspected A, the
        # path switches to B before seal recovery
        # pins, and the seal write rejects B. The
        # recovery pin names B, whose sealed commit
        # record must not publish a conclusive
        # classification into A's decision.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit_bytes = stream.read()
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(commit_bytes)
        self._flip_to(link, dir_b)
        seal_box = {}
        local = NativeSupervisor._expected_dir_identity_local
        local.identity = self._identity_of(dir_a)
        try:
            state, durable, _error = \
                supervisor._seal_commit_record(
                    generation, attempt, seal_box)
        finally:
            local.identity = None
        self.assertEqual(state, "unknown")
        self.assertFalse(durable)
        self.assertEqual(seal_box["state"], "unknown")

    def test_seal_retry_unproven_stamp_never_publishes(self):
        # Sol r37 A2-1: with the decision's stamped
        # identity unproven, the retry helper must
        # stay inconclusive — a pin naming the
        # replacement at the path proves nothing
        # about the decision's directory.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit_bytes = stream.read()
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(commit_bytes)
        self._flip_to(link, dir_b)
        outcome = {
            "state": "unknown",
            "record_dir_identity": ("unknown", link)}
        seal_state = supervisor._classify_seal_with_retries(
            outcome, generation, attempt)
        self.assertEqual(seal_state, "unknown")
        self.assertEqual(outcome["state"], "unknown")

    def test_preseal_recovery_rechecks_path_after_confirming_fsync(
            self):
        # Sol r37 A2-2: the unsealed write fails,
        # recovery confirms through a pin on A, and
        # the path switches to B during the
        # confirming fsync. The fsync syncs A, but
        # recovery must detect the mismatch and
        # re-raise the original write error, not
        # proceed to a marker-unlink refusal.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(
                    self.world.make_runner(
                        failure=TimeoutError("deadline")),
                    timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"],
                         "quarantined")
        real_fsync = os.fsync
        real_write_commit = supervisor._write_commit_record
        import errno
        import stat as stat_module
        state = {"fail_dirs": False, "flipped": False,
                 "written": False}
        synced = []

        def fsync(fd):
            if stat_module.S_ISDIR(os.fstat(fd).st_mode):
                stat_result = os.fstat(fd)
                identity = (stat_result.st_dev,
                            stat_result.st_ino)
                synced.append(identity)
                if state["fail_dirs"]:
                    raise OSError(
                        errno.EIO, "dir fsync EIO (injected)")
                if state["written"] and not state["flipped"] \
                        and identity == self._identity_of(dir_a):
                    state["flipped"] = True
                    self._flip_to(link, dir_b)
            return real_fsync(fd)

        def write_commit(*args, **kwargs):
            state["fail_dirs"] = True
            try:
                return real_write_commit(*args, **kwargs)
            finally:
                state["fail_dirs"] = False
                state["written"] = True

        with mock.patch.object(os, "fsync", fsync), \
                mock.patch.object(
                    supervisor, "_write_commit_record",
                    write_commit), \
                mock.patch.object(
                    supervisor, "_decide_reset_failure",
                    return_value=False):
            with self.assertRaises(SupervisorError) as caught:
                supervisor.operator_reset(
                    "preseal recovery recheck probe")
        self.assertTrue(state["flipped"])
        self.assertIn("directory fsync failed",
                      str(caught.exception))
        self.assertNotIn(self._identity_of(dir_b), synced)

    def test_verification_mismatch_survives_unreadable_round(
            self):
        # Sol r38A-1: the fallback syncs A; a
        # verification round pins replacement B and
        # records the mismatch; a later round pins
        # A again but its load is unreadable. The
        # unreadable round must not erase the
        # mismatch: with no verified load, the
        # classification stays pending instead of
        # recording durable denial.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat
        real_fsync = os.fsync
        real_pin = NativeSupervisor._pin_dir
        import errno
        import stat as stat_module

        def flip(target):
            tmp = link + ".flip"
            os.symlink(target, tmp)
            os.replace(tmp, link)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not replace.done:
                replace.done = True
                result = real_replace(src, dst, *args, **kwargs)
                raise OSError(
                    errno.EIO, "replace EIO after landing")
            return real_replace(src, dst, *args, **kwargs)
        replace.done = False

        stat_fail = {"on": False}

        def unlink(path, *args, **kwargs):
            if str(path).endswith(".commit.json"):
                stat_fail["on"] = True
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def stat(path, *args, **kwargs):
            if stat_fail["on"] and str(path).endswith(
                    ".quarantine.json"):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        pin_b_seen = {"done": False}
        load_calls = {"count": 0}

        def pin_dir(parent):
            pin = real_pin(parent)
            identity = NativeSupervisor._dir_identity(
                pin["fd"], parent)
            if identity == self._identity_of(dir_b) \
                    and not pin_b_seen["done"]:
                # A verification round pins B (the
                # mismatch); the path returns to A
                # for the remaining rounds.
                pin_b_seen["done"] = True
                flip(dir_a)
            return pin

        def unreadable_load(instance, dir_fd=None):
            load_calls["count"] += 1
            instance._records_unreadable = True
            instance._inspected_dir_identity = \
                self._identity_of(dir_a)
            if load_calls["count"] == 1:
                # The first verification round read A
                # (unreadable); the path leaves for B
                # before the next round pins it.
                flip(dir_b)
            return "quarantined", "unreadable (injected)"

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_pin_dir",
                        classmethod(
                            lambda cls, parent: pin_dir(parent))), \
                    mock.patch.object(
                        NativeSupervisor, "_load_state",
                        unreadable_load):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertTrue(pin_b_seen["done"])
        self.assertFalse(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertTrue(
            outcome.get("denial_classification_pending"))

    def test_seal_retry_entry_stamp_keeps_inspected_directory(
            self):
        # Sol r38A-2: the reset inspected A, B takes
        # the path, and seal recovery returns
        # unknown. Failure-decision entry must not
        # restamp from the path (adopting B): the
        # stamp derives from the inspected binding,
        # so B's readable commit from another
        # attempt publishes nothing for A's seal.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit = json.loads(stream.read())
        commit["attempt"] = "another-attempt"
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(json.dumps(commit).encode())
        self._flip_to(link, dir_b)
        outcome = {
            "state": "unknown",
            "record_dir_identity": ("unknown", link)}
        supervisor._stamp_record_dir_identity(outcome)
        self.assertEqual(outcome["record_dir_identity"],
                         self._identity_of(dir_a))
        seal_state = supervisor._classify_seal_with_retries(
            outcome, generation, attempt)
        self.assertEqual(seal_state, "unknown")
        self.assertEqual(outcome["state"], "unknown")

    def test_preseal_recovery_pin_failure_keeps_write_error(
            self):
        # Sol r38A-3: the unsealed write fails and
        # the record path is replaced by a
        # non-directory before recovery pins it.
        # The pin's ENOTDIR must not replace the
        # original write error: recovery cannot
        # confirm the original directory, so the
        # write error stands.
        dir_a, dir_b, link = self._flip_dirs()
        supervisor = self._flip_supervisor(link)
        with supervisor.acquire_lease(horizon_ticks=4) as lease:
            with self.assertRaises(TimeoutError):
                lease.run(
                    self.world.make_runner(
                        failure=TimeoutError("deadline")),
                    timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"],
                         "quarantined")
        real_fsync = os.fsync
        real_write_commit = supervisor._write_commit_record
        import errno
        import stat as stat_module
        state = {"fail_dirs": False, "written": False}
        plain_file = os.path.join(self.tmp.name, "plain-file")
        with open(plain_file, "wb") as stream:
            stream.write(b"not a directory")

        def fsync(fd):
            if stat_module.S_ISDIR(os.fstat(fd).st_mode) \
                    and state["fail_dirs"]:
                raise OSError(
                    errno.EIO, "dir fsync EIO (injected)")
            return real_fsync(fd)

        def write_commit(*args, **kwargs):
            state["fail_dirs"] = True
            try:
                return real_write_commit(*args, **kwargs)
            finally:
                state["fail_dirs"] = False
                state["written"] = True
                self._flip_to(link, plain_file)

        with mock.patch.object(os, "fsync", fsync), \
                mock.patch.object(
                    supervisor, "_write_commit_record",
                    write_commit), \
                mock.patch.object(
                    supervisor, "_decide_reset_failure",
                    return_value=False):
            with self.assertRaises(SupervisorError) as caught:
                supervisor.operator_reset(
                    "preseal recovery pin probe")
        self.assertTrue(state["written"])
        self.assertIn("directory fsync failed",
                      str(caught.exception))
    def test_completed_sync_survives_interrupt_before_publication(
            self):
        # Sol r38-2: the first fsync completes, an
        # interrupt lands after completion but before
        # the completion update publishes, and both
        # confirming retries fail storage-side. The
        # completed sync must retain its evidence —
        # durable with its sequence stamp — instead
        # of vanishing from both durability and
        # ambiguity records.
        import errno

        class InterruptingBox(dict):
            armed = False

            def get(self, key, default=None):
                if self.armed and key == \
                        "durable_mutation_seqs":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt before publication "
                        "(injected)")
                return super().get(key, default)

        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        box = InterruptingBox(
            {"landed": False, "durable": False})
        sink = {"record_dir_identity": identity,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                result = real_fsync(fd)
                box.armed = True
                return result
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        box_local.box = box
        sink_local.box = sink
        side_local.side = "denial"
        try:
            with mock.patch.object(os, "fsync", fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
        finally:
            box_local.box = None
            sink_local.box = None
            side_local.side = previous_side
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 0)
        self.assertFalse(box["unknown"])
        self.assertFalse(sink.get("denial_unknown"))

    def test_recovery_recorder_requires_completion_sequence(
            self):
        # Sol r38-1: a sync completes at sequence 0;
        # before its denial recording runs, a
        # same-thread marker landing records sequence
        # 1 and an interrupt preempts the marker's
        # own sync; every retry then fails. The
        # pre-landing sync persisted the pre-landing
        # state, so the recovery recording must not
        # accept the sequence-1 landing as covered
        # denial.
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": False, "durable": False}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        real_record = NativeSupervisor \
            ._record_denial_fsync_completion
        state = {"landed": False}

        def fsync(fd):
            if state["landed"]:
                raise OSError(
                    errno.EIO, "retry fsync EIO (injected)")
            return real_fsync(fd)

        def record(cls, sink_arg, box_arg):
            if not state["landed"]:
                state["landed"] = True
                box_arg.update({
                    "landed": True,
                    "mutation_seq": 1,
                    "mutation_seqs": {key: 1},
                    "mutation_dirs": {key: identity},
                    "mutations": {key: "landed"}})
                raise KeyboardInterrupt(
                    "interrupt after landing (injected)")
            return real_record(sink_arg, box_arg)

        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        box_local.box = box
        sink_local.box = sink
        side_local.side = "denial"
        try:
            with mock.patch.object(os, "fsync", fsync), \
                    mock.patch.object(
                        NativeSupervisor,
                        "_record_denial_fsync_completion",
                        classmethod(record)):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
        finally:
            box_local.box = None
            sink_local.box = None
            side_local.side = previous_side
        self.assertTrue(state["landed"])
        self.assertTrue(box["durable"])
        self.assertFalse(sink.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(sink))
        # Positive control: a completion stamped at
        # the landing's own sequence does cover it.
        covered_sink = {"record_dir_identity": identity,
                        "generation": 1}
        covered_box = {
            "durable": True,
            "fsync_dir_identity": identity,
            "durable_mutation_seqs": {identity: 1},
            "mutation_seq": 1,
            "mutation_seqs": {key: 1},
            "mutation_dirs": {key: identity},
            "mutations": {key: "landed"},
            "landed": True}
        NativeSupervisor._record_denial_fsync_completion(
            covered_sink, covered_box)
        self.assertTrue(covered_sink.get("denial_durable"))

    def test_failure_entry_keeps_seal_bound_to_inspected_dir(
            self):
        # Sol r38-3 / r38A-2: the reset inspected A;
        # after pre-seal verification B takes the
        # path, the seal write refuses B, and
        # immediate recovery returns unknown. The
        # path stays at B through failure-decision
        # entry: the entry stamp must keep A's
        # binding (never sample B from the path),
        # so the seal retry stays inconclusive
        # instead of publishing B's not_landed for
        # A's seal.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit = json.loads(stream.read())
        commit["attempt"] = "another-attempt"
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(json.dumps(commit).encode())
        self._flip_to(link, dir_b)
        outcome = {
            "state": "pre_seal", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        local = NativeSupervisor._expected_dir_identity_local
        local.identity = self._identity_of(dir_a)
        try:
            state, durable, _error = \
                supervisor._seal_commit_record(
                    generation, attempt, outcome)
        finally:
            local.identity = None
        self.assertEqual(state, "unknown")
        self.assertFalse(durable)
        # Failure-decision entry: stamp, then retry.
        supervisor._stamp_record_dir_identity(outcome)
        self.assertEqual(outcome["record_dir_identity"],
                         self._identity_of(dir_a))
        seal_state = supervisor._classify_seal_with_retries(
            outcome, generation, attempt)
        self.assertEqual(seal_state, "unknown")
        self.assertEqual(outcome["state"], "unknown")

    def test_seal_recovery_interrupt_releases_pin(self):
        # Sol r38-4: the seal write fails, recovery
        # pins the record directory, and an interrupt
        # lands during the identity check. The pin
        # must be released — descriptor closed, stack
        # entry removed — so no later same-thread
        # sync adopts the abandoned descriptor.
        import errno
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        parent = os.path.dirname(self.state_path)
        real_pin = NativeSupervisor._pin_dir
        real_identity = NativeSupervisor._dir_identity
        state = {"armed": False, "pin_fd": None}

        def write_commit(*args, **kwargs):
            state["armed"] = True
            raise OSError(
                errno.EIO, "seal write EIO (injected)")

        def pin_dir(cls, parent_arg):
            pin = real_pin(parent_arg)
            state["pin_fd"] = pin["fd"]
            return pin

        def dir_identity(cls, fd, parent_arg):
            if state["armed"]:
                state["armed"] = False
                raise KeyboardInterrupt(
                    "interrupt at identity check "
                    "(injected)")
            return real_identity(fd, parent_arg)

        seal_box = {}
        with mock.patch.object(
                supervisor, "_write_commit_record",
                write_commit), \
                mock.patch.object(
                    NativeSupervisor, "_pin_dir",
                    classmethod(pin_dir)), \
                mock.patch.object(
                    NativeSupervisor, "_dir_identity",
                    classmethod(dir_identity)):
            with self.assertRaises(KeyboardInterrupt):
                supervisor._seal_commit_record(
                    generation, attempt, seal_box)
        self.assertIsNotNone(state["pin_fd"])
        self.assertIsNone(
            NativeSupervisor._pinned_dir_fd(parent))
        with self.assertRaises(OSError):
            os.fstat(state["pin_fd"])

    def test_post_fsync_landing_not_stamped_durable(self):
        # Sol r39-1: the fsync syscall returns, a
        # same-thread marker landing records sequence
        # 1 before the completion's sequence is
        # sampled, an interrupt preempts publication,
        # and both retries fail. The completion
        # covers only what the syscall synced
        # (sequence 0), so the post-sync landing
        # gains no durability proof.
        import errno

        class InterruptingBox(dict):
            armed = False

            def get(self, key, default=None):
                if self.armed and key == \
                        "durable_mutation_seqs":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt before publication "
                        "(injected)")
                return super().get(key, default)

        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = InterruptingBox(
            {"landed": False, "durable": False})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                result = real_fsync(fd)
                box.update({
                    "landed": True,
                    "mutation_seq": 1,
                    "mutation_seqs": {key: 1},
                    "mutation_dirs": {key: identity},
                    "mutations": {key: "landed"}})
                box.armed = True
                return result
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        box_local.box = box
        sink_local.box = sink
        side_local.side = "denial"
        try:
            with mock.patch.object(os, "fsync", fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
        finally:
            box_local.box = None
            sink_local.box = None
            side_local.side = previous_side
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 0)
        self.assertFalse(sink.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(sink))
        self.assertFalse(
            NativeSupervisor._box_denial_completion_covers(
                box))

    def test_older_completion_retains_newer_sync_ambiguity(
            self):
        # Sol r39-2: the first sync completes at
        # sequence 0; a landing records sequence 1
        # and an interrupt preempts publication; the
        # second syscall completes but its wrapper
        # raises before completion records; the
        # third attempt fails storage-side. The
        # sequence-0 proof stands, and the
        # sequence-1 sync stays ambiguous in both
        # the box and the shared sink.
        import errno

        class InterruptingBox(dict):
            armed = False

            def get(self, key, default=None):
                if self.armed and key == \
                        "durable_mutation_seqs":
                    self.armed = False
                    dict.update(self, {
                        "landed": True,
                        "mutation_seq": 1,
                        "mutation_seqs": {key_landing: 1},
                        "mutation_dirs": {
                            key_landing: identity},
                        "mutations": {key_landing: "landed"}})
                    raise KeyboardInterrupt(
                        "interrupt before publication "
                        "(injected)")
                return super().get(key, default)

        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key_landing = ("write",
                       "state.json.quarantine.json",
                       "attempt")
        box = InterruptingBox(
            {"landed": False, "durable": False})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                result = real_fsync(fd)
                box.armed = True
                return result
            if calls["count"] == 2:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after second syscall "
                    "(injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        box_local.box = box
        sink_local.box = sink
        side_local.side = "denial"
        try:
            with mock.patch.object(os, "fsync", fsync):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
        finally:
            box_local.box = None
            sink_local.box = None
            side_local.side = previous_side
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 0)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))
        self.assertTrue(
            sink.get("denial_classification_pending"))
        self.assertFalse(sink.get("denial_durable"))
        self.assertFalse(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_seal_retry_unbound_attempt_uses_landing_dir(
            self):
        # Sol r39-3: the deciding load's identity
        # sample failed, so the seal attempt binds
        # no directory at entry. The seal rename
        # lands in A (recorded), _fsync_dir fails
        # before stamping an identity, and the path
        # moves to B — holding an older attempt's
        # readable commit — before recovery pins
        # it. Classification must use A's recorded
        # landing evidence (staying inconclusive
        # while the path names B), never a fresh
        # decision stamp sampled from B.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        with open(os.path.join(
                dir_a, "state.json.commit.json"), "rb") as stream:
            commit = json.loads(stream.read())
        commit["attempt"] = "another-attempt"
        with open(os.path.join(
                dir_b, "state.json.commit.json"), "wb") as stream:
            stream.write(json.dumps(commit).encode())
        supervisor._inspected_dir_identity = None
        outcome = {
            "state": "pre_seal", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False}
        state = {"flipped": False}

        def failing_fsync_dir(parent):
            if not state["flipped"]:
                state["flipped"] = True
                self._flip_to(link, dir_b)
            raise SupervisorError(
                "directory fsync failed (injected)")

        local = NativeSupervisor._expected_dir_identity_local
        local.identity = None
        try:
            with mock.patch.object(
                    NativeSupervisor, "_fsync_dir",
                    staticmethod(failing_fsync_dir)):
                seal_state, durable, _error = \
                    supervisor._seal_commit_record(
                        generation, attempt, outcome)
        finally:
            local.identity = None
        self.assertTrue(state["flipped"])
        rename_box = outcome.get("seal_rename_box") or {}
        self.assertTrue(
            NativeSupervisor._box_landed_in_dir(
                rename_box, self._identity_of(dir_a)))
        self.assertEqual(seal_state, "unknown")
        self.assertFalse(durable)
        self.assertEqual(outcome.get("seal_dir_identity"),
                         self._identity_of(dir_a))
        # Failure-decision entry: the stamp derives
        # from the recorded landing directory, and
        # the retry publishes nothing from B.
        supervisor._stamp_record_dir_identity(outcome)
        self.assertEqual(outcome["record_dir_identity"],
                         self._identity_of(dir_a))
        classified = supervisor._classify_seal_with_retries(
            outcome, generation, attempt)
        self.assertEqual(classified, "unknown")
        self.assertEqual(outcome["state"], "unknown")

    def test_seal_recovery_pin_return_interrupt_releases(
            self):
        # Sol r39-4: the seal write fails and an
        # interrupt lands as _pin_dir returns to
        # the recovery — after the pin entry is
        # registered, before the caller's cleanup
        # could be entered. The pin must still be
        # released: descriptor closed, stack entry
        # removed, no later sync adopts it.
        import errno
        import sys
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        parent = os.path.dirname(self.state_path)
        real_pin = NativeSupervisor._pin_dir
        state = {"armed": False, "pin_fd": None}

        def write_commit(*args, **kwargs):
            state["armed"] = True
            raise OSError(
                errno.EIO, "seal write EIO (injected)")

        def pin_dir(cls, parent_arg):
            pin = real_pin(parent_arg)
            state["pin_fd"] = pin["fd"]
            return pin

        def tracer(frame, event, arg):
            if state["armed"] and event == "return" \
                    and frame.f_code is pin_dir.__code__:
                state["armed"] = False
                raise KeyboardInterrupt(
                    "interrupt at pin return (injected)")
            return tracer

        seal_box = {}
        with mock.patch.object(
                supervisor, "_write_commit_record",
                write_commit), \
                mock.patch.object(
                    NativeSupervisor, "_pin_dir",
                    classmethod(pin_dir)):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._seal_commit_record(
                        generation, attempt, seal_box)
            finally:
                sys.settrace(None)
        self.assertIsNotNone(state["pin_fd"])
        self.assertIsNone(
            NativeSupervisor._pinned_dir_fd(parent))
        with self.assertRaises(OSError):
            os.fstat(state["pin_fd"])

    def test_verification_replaced_load_stays_sticky(self):
        # Sol r39-5: the fallback syncs A; a
        # verification round pins A, the path
        # switches to B before the pinned load
        # samples it after reading, and returns to
        # A after the load. The load records the
        # replacement (unreadable, inspected A);
        # remaining rounds are unreadable. The
        # observed replacement stays sticky, so
        # the classification stays pending instead
        # of resolving durable denial on the final
        # A sample.
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat
        real_load = NativeSupervisor._load_state
        real_read_state = NativeSupervisor._read_state_record
        import errno

        def flip(target):
            tmp = link + ".flip"
            os.symlink(target, tmp)
            os.replace(tmp, link)

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not replace.done:
                replace.done = True
                result = real_replace(src, dst, *args, **kwargs)
                raise OSError(
                    errno.EIO, "replace EIO after landing")
            return real_replace(src, dst, *args, **kwargs)
        replace.done = False

        stat_fail = {"on": False}

        def unlink(path, *args, **kwargs):
            if str(path).endswith(".commit.json"):
                stat_fail["on"] = True
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def stat(path, *args, **kwargs):
            if stat_fail["on"] and str(path).endswith(
                    ".quarantine.json"):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        load_state = {"calls": 0, "armed": False,
                      "replaced_seen": False}

        def read_state(instance, dir_fd=None):
            result = real_read_state(instance, dir_fd=dir_fd)
            if load_state["armed"]:
                load_state["armed"] = False
                flip(dir_b)
            return result

        def load(instance, dir_fd=None):
            load_state["calls"] += 1
            if load_state["calls"] == 1:
                load_state["armed"] = True
                try:
                    result = real_load(
                        instance, dir_fd=dir_fd)
                finally:
                    flip(dir_a)
                load_state["replaced_seen"] = "replaced" in \
                    instance._unreadable_records
                return result
            instance._records_unreadable = True
            instance._unreadable_records = frozenset(
                {"commit"})
            instance._inspected_dir_identity = \
                self._identity_of(dir_a)
            return "quarantined", "unreadable (injected)"

        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_read_state_record",
                        read_state), \
                    mock.patch.object(
                        NativeSupervisor, "_load_state", load):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertTrue(load_state["replaced_seen"])
        self.assertFalse(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertTrue(
            outcome.get("denial_classification_pending"))

    def _fsync_box_sink(self, box, sink, fsync):
        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        side_local = NativeSupervisor._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        box_local.box = box
        sink_local.box = sink
        side_local.side = "denial"
        try:
            with mock.patch.object(os, "fsync", fsync):
                yield
        finally:
            box_local.box = None
            sink_local.box = None
            side_local.side = previous_side

    def _run_fsync_probe_subprocess(self, body, timeout=25):
        # Run one _fsync_dir probe in a subprocess so a
        # hang defect demonstrates itself as a timeout
        # instead of hanging the suite. The body runs
        # with box/sink/parent/identity/key/result and
        # a run() helper in scope; it installs its
        # injections and calls run(). The probe prints
        # one PROBE-RESULT JSON line.
        import subprocess
        import sys
        import tempfile
        script = (
            "import json, os, sys, tempfile, threading\n"
            "import _thread\n"
            "from unittest import mock\n"
            "sys.path.insert(0, os.getcwd())\n"
            "from opg.native_supervisor import "
            "NativeSupervisor\n"
            "parent = tempfile.mkdtemp()\n"
            "st = os.stat(parent)\n"
            "identity = (st.st_dev, st.st_ino)\n"
            "key = ('write', "
            "'state.json.quarantine.json', 'attempt')\n"
            "box = {'landed': True, 'durable': False,\n"
            "       'mutation_seq': 1,\n"
            "       'mutation_seqs': {key: 1},\n"
            "       'mutation_dirs': {key: identity},\n"
            "       'mutations': {key: 'landed'}}\n"
            "sink = {'record_dir_identity': identity,\n"
            "        'generation': 1,\n"
            "        'denial_unknown_dirs': set()}\n"
            "result = {}\n"
            "def run():\n"
            "    NativeSupervisor._durability_box_local"
            ".box = box\n"
            "    NativeSupervisor._ambiguity_sink_local"
            ".box = sink\n"
            "    NativeSupervisor._mutation_side_local"
            ".side = 'denial'\n"
            "    try:\n"
            "        NativeSupervisor._fsync_dir(parent)\n"
            "        result['raised'] = None\n"
            "    except BaseException as exc:\n"
            "        result['raised'] = type(exc).__name__\n"
            "    finally:\n"
            "        NativeSupervisor._durability_box_local"
            ".box = None\n"
            "        NativeSupervisor._ambiguity_sink_local"
            ".box = None\n"
            "        NativeSupervisor._mutation_side_local"
            ".side = None\n"
            + body
            + "result['durable'] = bool(box.get('durable'))\n"
            "result['unknown'] = bool(box.get('unknown'))\n"
            "result['denial_durable'] = bool("
            "sink.get('denial_durable'))\n"
            "result['denial_unknown'] = bool("
            "sink.get('denial_unknown'))\n"
            "result['proven'] = bool(NativeSupervisor"
            "._denial_fsync_proven(sink))\n"
            "print('PROBE-RESULT ' + json.dumps(result))\n")
        with tempfile.NamedTemporaryFile(
                "w", suffix=".py", delete=False) as handle:
            handle.write(script)
            script_path = handle.name
        try:
            proc = subprocess.run(
                [sys.executable, script_path],
                capture_output=True, text=True,
                timeout=timeout)
        except subprocess.TimeoutExpired:
            self.fail(
                "fsync probe hung past %ss (hang defect)"
                % timeout)
        finally:
            os.unlink(script_path)
        for line in proc.stdout.splitlines():
            if line.startswith("PROBE-RESULT "):
                return json.loads(line[len("PROBE-RESULT "):])
        self.fail(
            "fsync probe produced no result: rc=%s "
            "stdout=%r stderr=%r"
            % (proc.returncode, proc.stdout[-2000:],
               proc.stderr[-2000:]))

    def test_returned_fsync_completion_proof_survives(
            self):
        # Sol r40-1: one sequenced denial landing;
        # the first fsync returns, an interrupt
        # lands after the completion flag is set
        # but before its sequence stamp, and both
        # retries fail EIO. Recovery must publish
        # the completed attempt's start-bound
        # sequence as durable denial proof.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"armed": False, "fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line":
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if state["armed"] and not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt after completion flag "
                        "(injected)")
                if text == "completed_this_call = True":
                    state["armed"] = True
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertFalse(box["unknown"])
        self.assertTrue(sink.get("denial_durable"))
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_interrupt_between_fsync_attempts_keeps_ambiguity(
            self):
        # Sol r40-2: the first fsync wrapper raises
        # after its syscall may have completed; a
        # second interrupt lands at the next
        # iteration's attempt initialization. The
        # earlier ambiguity must survive in the box
        # and sink instead of exiting before the
        # recovery publication.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after syscall (injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"inits": 0, "fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line":
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text == "attempt_seq = None":
                    state["inits"] += 1
                    if state["inits"] == 2:
                        state["fired"] = True
                        raise KeyboardInterrupt(
                            "interrupt at retry init "
                            "(injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(calls["count"], 2)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))

    def test_older_completion_recorder_return_keeps_pending(
            self):
        # Sol r40-3: mutation 1 completes its
        # fsync; at the first recorder call
        # mutation 2 lands and interrupts; attempt
        # 2 raises after its syscall may have
        # completed and attempt 3 fails EIO. On
        # recovery the real recorder runs and an
        # interrupt lands at its return: the
        # sequence-1 proof and sequence-2 ambiguity
        # coexist with classification pending.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key1 = ("write", "state.json.quarantine.json",
                "attempt")
        key2 = ("unlink", "state.json.commit.json",
                "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key1: 1},
               "mutation_dirs": {key1: identity},
               "mutations": {key1: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        real_recorder = \
            NativeSupervisor._record_denial_fsync_completion
        calls = {"fsync": 0, "recorder": 0}

        def fsync(fd):
            calls["fsync"] += 1
            if calls["fsync"] == 1:
                return real_fsync(fd)
            if calls["fsync"] == 2:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after second syscall "
                    "(injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        def recorder(cls, sink_arg, box_arg):
            calls["recorder"] += 1
            if calls["recorder"] == 1:
                box_arg.update({
                    "mutation_seq": 2,
                    "mutation_seqs": {key1: 1, key2: 2},
                    "mutation_dirs": {key1: identity,
                                      key2: identity},
                    "mutations": {key1: "landed",
                                  key2: "landed"}})
                raise KeyboardInterrupt(
                    "interrupt at first recorder "
                    "(injected)")
            real_recorder(sink_arg, box_arg)
            raise KeyboardInterrupt(
                "interrupt at recorder return "
                "(injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    NativeSupervisor,
                    "_record_denial_fsync_completion",
                    classmethod(recorder)):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["fsync"], 3)
        self.assertEqual(calls["recorder"], 2)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_durable"))
        self.assertIn(
            "write:state.json.quarantine.json",
            sink.get("denial_fsync_covered", []))
        self.assertTrue(sink.get("denial_unknown"))
        self.assertTrue(
            sink.get("denial_classification_pending"))

    def test_aggregate_fallback_rejects_unsequenced_landing(
            self):
        # Sol r40-4: a durable box with an A
        # completion at sequence 1, a landed B
        # mutation stamped sequence 1, and a landed
        # A mutation with a directory entry but no
        # sequence entry. Neither the coverage
        # predicate nor the recorder may credit the
        # A landing through the aggregate fallback.
        identity_a = (1, 10)
        identity_b = (1, 20)
        old = ("write", "quarantine", "t")
        new = ("unlink", "commit", "t")
        box = {"durable": True,
               "fsync_dir_identity": identity_a,
               "durable_mutation_seqs": {identity_a: 1},
               "mutation_seq": 1,
               "mutation_seqs": {old: 1},
               "mutation_dirs": {old: identity_b,
                                 new: identity_a},
               "mutations": {old: "landed",
                             new: "landed"},
               "landed": True}
        sink = {"record_dir_identity": identity_a}
        self.assertFalse(
            NativeSupervisor
            ._box_denial_completion_covers(box))
        NativeSupervisor._record_denial_fsync_completion(
            sink, box)
        self.assertFalse(sink.get("denial_durable"))
        self.assertFalse(sink.get("denial_fsync_completed"))
        # Positive control: a landing whose
        # sequence and directory recorded but whose
        # per-mutation record an interrupt preempted
        # still credits through the aggregate.
        preempted = {"durable": True,
                     "fsync_dir_identity": identity_a,
                     "durable_mutation_seqs":
                         {identity_a: 1},
                     "mutation_seq": 1,
                     "mutation_seqs": {new: 1},
                     "mutation_dirs": {new: identity_a},
                     "mutations": {},
                     "landed": True}
        self.assertTrue(
            NativeSupervisor
            ._box_denial_completion_covers(preempted))

    def test_classify_seal_pin_return_interrupt_releases(
            self):
        # Sol r40-5a: the return-boundary
        # injection from
        # test_seal_recovery_pin_return_interrupt_
        # releases applied to a pin acquired by
        # _classify_seal_with_retries: the round
        # must release the registered entry before
        # retrying instead of stranding it.
        import sys
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        parent = os.path.dirname(self.state_path)
        outcome = {
            "state": "unknown",
            "record_dir_identity":
                self._identity_of(parent)}
        real_pin = NativeSupervisor._pin_dir
        state = {"armed": True, "pin_fd": None}

        def pin_dir(cls, parent_arg):
            pin = real_pin(parent_arg)
            if state["armed"]:
                state["pin_fd"] = pin["fd"]
            return pin

        def tracer(frame, event, arg):
            if state["armed"] and event == "return" \
                    and frame.f_code is pin_dir.__code__:
                state["armed"] = False
                raise KeyboardInterrupt(
                    "interrupt at pin return (injected)")
            return tracer

        with mock.patch.object(
                NativeSupervisor, "_pin_dir",
                classmethod(pin_dir)):
            sys.settrace(tracer)
            try:
                classified = supervisor \
                    ._classify_seal_with_retries(
                        outcome, generation, attempt)
            finally:
                sys.settrace(None)
        self.assertEqual(classified, "landed")
        self.assertIsNotNone(state["pin_fd"])
        self.assertIsNone(
            NativeSupervisor._pinned_dir_fd(parent))
        with self.assertRaises(OSError):
            os.fstat(state["pin_fd"])

    def _verification_pin_wrapper(self, on_verify_pin):
        import inspect
        real_pin = NativeSupervisor._pin_dir

        def pin_dir(cls, parent_arg):
            caller = inspect.currentframe().f_back
            if caller.f_code.co_name == \
                    "_fail_closed_after_unproven_commit" \
                    and "expected_identities" \
                    in caller.f_locals:
                return on_verify_pin(real_pin, parent_arg)
            return real_pin(parent_arg)

        return pin_dir

    def _fallback_denial_mocks(self, load):
        import errno
        real_replace = os.replace
        real_unlink = os.unlink
        real_stat = os.stat

        def replace(src, dst, *args, **kwargs):
            if str(dst).endswith(".quarantine.json") \
                    and not replace.done:
                replace.done = True
                result = real_replace(src, dst, *args,
                                      **kwargs)
                raise OSError(
                    errno.EIO, "replace EIO after landing")
            return real_replace(src, dst, *args, **kwargs)
        replace.done = False

        stat_fail = {"on": False}

        def unlink(path, *args, **kwargs):
            if str(path).endswith(".commit.json"):
                stat_fail["on"] = True
                raise OSError(
                    errno.EIO, "commit unlink EIO (injected)")
            return real_unlink(path, *args, **kwargs)

        def stat(path, *args, **kwargs):
            if stat_fail["on"] and str(path).endswith(
                    ".quarantine.json"):
                raise OSError(
                    errno.EIO, "marker stat EIO (injected)")
            return real_stat(path, *args, **kwargs)

        return replace, unlink, stat

    def test_verification_pin_return_interrupt_releases(
            self):
        # Sol r40-5b: the return-boundary
        # injection applied to a pin acquired by
        # the fallback verification loop: the round
        # must release the registered entry before
        # retrying instead of stranding it for a
        # later sync to adopt.
        import sys
        supervisor = self.supervisor()
        self.clean_run(supervisor)
        generation = supervisor._generation
        attempt = supervisor._attempt
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": identity}
        state = {"armed": True, "pin_fd": None,
                 "raise_at_return": False}

        def on_verify_pin(real_pin, parent_arg):
            pin = real_pin(parent_arg)
            if state["armed"]:
                state["pin_fd"] = pin["fd"]
                state["raise_at_return"] = True
            return pin

        pin_dir = self._verification_pin_wrapper(
            on_verify_pin)

        def tracer(frame, event, arg):
            if state["raise_at_return"] \
                    and event == "return" \
                    and frame.f_code is pin_dir.__code__:
                state["raise_at_return"] = False
                state["armed"] = False
                raise KeyboardInterrupt(
                    "interrupt at pin return (injected)")
            return tracer

        def load(instance, dir_fd=None):
            instance._records_unreadable = True
            instance._unreadable_records = frozenset(
                {"commit"})
            instance._inspected_dir_identity = identity
            return "quarantined", "unreadable (injected)"

        replace, unlink, stat = \
            self._fallback_denial_mocks(load)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_pin_dir",
                        classmethod(pin_dir)), \
                    mock.patch.object(
                        NativeSupervisor, "_load_state", load):
                sys.settrace(tracer)
                try:
                    result = supervisor \
                        ._fail_closed_after_unproven_commit(
                            generation, attempt, "idle", "",
                            outcome, denial_unknown=False)
                finally:
                    sys.settrace(None)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertFalse(result)
        self.assertTrue(outcome.get("denial_durable"))
        self.assertIsNotNone(state["pin_fd"])
        self.assertIsNone(
            NativeSupervisor._pinned_dir_fd(parent))
        with self.assertRaises(OSError):
            os.fstat(state["pin_fd"])

    def test_verification_pin_failure_mismatch_stays_pending(
            self):
        # Sol r40-6a: before the first verification
        # pin the record path points at a
        # non-directory, so the pin fails ENOTDIR
        # and the failure handler samples the
        # mismatch; the path is restored to A and
        # the last two pins fail EIO with samples
        # seeing A. The observed mismatch keeps
        # classification pending even though no
        # load completes.
        import errno
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        file_target = os.path.join(
            self.tmp.name, "flip", "afile")
        with open(file_target, "wb") as stream:
            stream.write(b"not a directory")

        def flip(target):
            tmp = link + ".flip"
            os.symlink(target, tmp)
            os.replace(tmp, link)

        verify_pins = {"count": 0}

        def on_verify_pin(real_pin, parent_arg):
            verify_pins["count"] += 1
            if verify_pins["count"] == 1:
                flip(file_target)
                return real_pin(parent_arg)
            if verify_pins["count"] == 2:
                flip(dir_a)
            raise OSError(
                errno.EIO, "verify pin EIO (injected)")

        pin_dir = self._verification_pin_wrapper(
            on_verify_pin)

        def load(instance, dir_fd=None):
            raise AssertionError(
                "no verification load may run")

        replace, unlink, stat = \
            self._fallback_denial_mocks(load)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_pin_dir",
                        classmethod(pin_dir)):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertEqual(verify_pins["count"], 3)
        self.assertFalse(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertTrue(
            outcome.get("denial_classification_pending"))

    def test_verification_raising_load_replaced_stays_pending(
            self):
        # Sol r40-6b: a verification load raises
        # after setting the "replaced" signal and
        # later rounds never complete (pins fail
        # EIO, samples see A). The recorded
        # replacement keeps classification pending
        # instead of resolving durable denial on
        # the final A sample.
        import errno
        dir_a, dir_b, link = self._flip_dirs()
        self.clean_run(self._flip_supervisor(dir_a))
        supervisor = self._flip_supervisor(link)
        generation = supervisor._generation
        attempt = supervisor._attempt
        outcome = {
            "state": "landed", "generation": generation,
            "attempt": attempt, "committed_generation": 0,
            "committed_attempt": attempt,
            "target_state": "idle", "target_detail": "",
            "committed": False,
            "record_dir_identity": self._identity_of(dir_a)}
        verify_pins = {"count": 0}

        def on_verify_pin(real_pin, parent_arg):
            verify_pins["count"] += 1
            if verify_pins["count"] == 1:
                return real_pin(parent_arg)
            raise OSError(
                errno.EIO, "verify pin EIO (injected)")

        pin_dir = self._verification_pin_wrapper(
            on_verify_pin)
        load_state = {"calls": 0}

        def load(instance, dir_fd=None):
            load_state["calls"] += 1
            instance._records_unreadable = True
            instance._unreadable_records = frozenset(
                {"replaced"})
            instance._inspected_dir_identity = \
                self._identity_of(dir_a)
            raise OSError(
                errno.EIO, "verification load EIO "
                "(injected)")

        replace, unlink, stat = \
            self._fallback_denial_mocks(load)
        sink_local = NativeSupervisor._ambiguity_sink_local
        sink_local.box = outcome
        try:
            with mock.patch.object(os, "replace", replace), \
                    mock.patch.object(os, "unlink", unlink), \
                    mock.patch.object(os, "stat", stat), \
                    mock.patch.object(
                        NativeSupervisor, "_pin_dir",
                        classmethod(pin_dir)), \
                    mock.patch.object(
                        NativeSupervisor, "_load_state", load):
                result = supervisor \
                    ._fail_closed_after_unproven_commit(
                        generation, attempt, "idle", "",
                        outcome, denial_unknown=False)
        finally:
            sink_local.box = None
        self.assertTrue(replace.done)
        self.assertEqual(verify_pins["count"], 3)
        self.assertEqual(load_state["calls"], 1)
        self.assertFalse(result)
        self.assertFalse(outcome.get("denial_durable"))
        self.assertTrue(
            outcome.get("denial_classification_pending"))

    # -- Sol round 41 regressions (fix round 42) -------------------------

    def test_returned_fsync_proof_survives_stamp_interrupt(
            self):
        # Sol r41-1: the first fsync returns; an
        # interrupt lands before the completion stamp
        # is stored (on entry to the stamp, or
        # between its two stores), and both retries
        # fail EIO. Recovery must publish the
        # start-bound sequence-1 proof, grant stamp
        # included.
        import contextlib
        import errno
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        for mode in ("line", "opcode"):
            with self.subTest(mode=mode):
                box = {"landed": True, "durable": False,
                       "mutation_seq": 1,
                       "mutation_seqs": {key: 1},
                       "mutation_dirs": {key: identity},
                       "mutations": {key: "landed"}}
                sink = {"record_dir_identity": identity,
                        "generation": 1,
                        "grant_event_seq": 7,
                        "denial_unknown_dirs": set()}
                real_fsync = os.fsync
                calls = {"count": 0}
                state = {"armed": False, "fired": False,
                         "opcodes": 0}

                def fsync(fd):
                    calls["count"] += 1
                    if calls["count"] == 1:
                        result = real_fsync(fd)
                        state["armed"] = True
                        return result
                    raise OSError(
                        errno.EIO,
                        "retry fsync EIO (injected)")

                def tracer(frame, event, arg):
                    if frame.f_code.co_name == "_fsync_dir":
                        frame.f_trace_opcodes = True
                        if state["armed"] \
                                and not state["fired"]:
                            if mode == "line" \
                                    and event == "line":
                                state["fired"] = True
                                raise KeyboardInterrupt(
                                    "interrupt before "
                                    "completion stamp "
                                    "(injected)")
                            if mode == "opcode" \
                                    and event == "opcode":
                                state["opcodes"] += 1
                                if state["opcodes"] >= 5:
                                    state["fired"] = True
                                    raise KeyboardInterrupt(
                                        "interrupt between "
                                        "completion stores "
                                        "(injected)")
                    return tracer

                with contextlib.contextmanager(
                        self._fsync_box_sink)(
                            box, sink, fsync):
                    sys.settrace(tracer)
                    try:
                        with self.assertRaises(
                                KeyboardInterrupt):
                            NativeSupervisor._fsync_dir(
                                parent)
                    finally:
                        sys.settrace(None)
                self.assertTrue(state["fired"])
                self.assertEqual(calls["count"], 3)
                self.assertTrue(box["durable"])
                self.assertEqual(
                    box["durable_mutation_seqs"][identity],
                    1)
                self.assertEqual(
                    box.get("grant_event_seq_at_completion"),
                    7)
                self.assertFalse(box["unknown"])
                self.assertTrue(sink.get("denial_durable"))
                self.assertTrue(
                    NativeSupervisor
                    ._denial_fsync_proven(sink))

    def test_retry_loop_header_interrupt_keeps_ambiguity(
            self):
        # Sol r41-2: the first fsync wrapper raises
        # after its syscall may have completed; a
        # second interrupt lands at the retry loop
        # header, before the next attempt's guard.
        # The first attempt's ambiguity must survive
        # in the box and sink.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after syscall (injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"headers": 0, "fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line":
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text == "while stage != \"done\":" \
                        and frame.f_locals.get(
                            "attempt_index") == 1 \
                        and frame.f_locals.get(
                            "stage") == "attempts":
                    state["headers"] += 1
                    if state["headers"] == 1:
                        state["fired"] = True
                        raise KeyboardInterrupt(
                            "interrupt at loop header "
                            "(injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(calls["count"], 1)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))

    def test_unbounded_ambiguity_keeps_pending_beside_proof(
            self):
        # Sol r41-3: an fsync completes bound to
        # sequence 1, an interrupt preempts its
        # stamp, the second fsync interrupts and
        # its handler cannot even sample the
        # mutation sequence (unbounded ambiguity),
        # and the last retry fails EIO. The
        # sequence-1 proof, the unbounded
        # ambiguity, and pending classification
        # must coexist; the recorder must not
        # clear pending merely because the current
        # sequence equals the covered sequence.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")

        class InterruptingBox(dict):
            armed_stamp = False
            armed_handler = False

            def get(self, key_arg, default=None):
                if self.armed_stamp and key_arg == \
                        "durable_mutation_seqs":
                    self.armed_stamp = False
                    raise KeyboardInterrupt(
                        "interrupt before stamp "
                        "(injected)")
                if self.armed_handler and key_arg == \
                        "mutation_seq":
                    self.armed_handler = False
                    raise KeyboardInterrupt(
                        "interrupt sampling sequence "
                        "(injected)")
                return super().get(key_arg, default)

        box = InterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                result = real_fsync(fd)
                box.armed_stamp = True
                return result
            if calls["count"] == 2:
                real_fsync(fd)
                box.armed_handler = True
                raise KeyboardInterrupt(
                    "interrupt after second syscall "
                    "(injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_durable"))
        self.assertIn(
            "write:state.json.quarantine.json",
            sink.get("denial_fsync_covered", []))
        self.assertTrue(sink.get("denial_unknown"))
        self.assertTrue(
            sink.get("denial_classification_pending"))

    def test_aggregate_fallback_credits_retry_over_prior(
            self):
        # Sol r41-4a: a prior not_landed record
        # for a key must not veto the sequenced
        # landing a retry recorded before its
        # record replacement was preempted.
        identity = (1, 10)
        key = ("write", "quarantine", "t")
        box = {"durable": True,
               "fsync_dir_identity": identity,
               "durable_mutation_seqs": {identity: 1},
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "not_landed"},
               "landed": True}
        sink = {"record_dir_identity": identity}
        self.assertTrue(
            NativeSupervisor
            ._box_denial_completion_covers(box))
        NativeSupervisor._record_denial_fsync_completion(
            sink, box)
        self.assertTrue(sink.get("denial_durable"))
        self.assertEqual(
            sink.get("denial_fsync_covered"),
            ["aggregate"])
        self.assertFalse(
            sink.get("denial_classification_pending"))

    def test_aggregate_fallback_unsequenced_stays_pending(
            self):
        # Sol r41-4b: a separate unsequenced
        # landed record must not veto a sequenced
        # aggregate landing's proof; the
        # unsequenced record stays pending. A
        # later landing past the covered sequence
        # likewise keeps the proof with pending
        # classification.
        identity = (1, 10)
        sequenced = ("write", "quarantine", "t")
        unsequenced = ("unlink", "commit", "t")
        box = {"durable": True,
               "fsync_dir_identity": identity,
               "durable_mutation_seqs": {identity: 1},
               "mutation_seq": 1,
               "mutation_seqs": {sequenced: 1},
               "mutation_dirs": {sequenced: identity,
                                 unsequenced: identity},
               "mutations": {unsequenced: "landed"},
               "landed": True}
        sink = {"record_dir_identity": identity}
        self.assertTrue(
            NativeSupervisor
            ._box_denial_completion_covers(box))
        NativeSupervisor._record_denial_fsync_completion(
            sink, box)
        self.assertTrue(sink.get("denial_durable"))
        self.assertTrue(
            sink.get("denial_classification_pending"))
        later = ("write", "state", "t")
        box2 = {"durable": True,
                "fsync_dir_identity": identity,
                "durable_mutation_seqs": {identity: 1},
                "mutation_seq": 2,
                "mutation_seqs": {sequenced: 1,
                                  later: 2},
                "mutation_dirs": {sequenced: identity,
                                  later: identity},
                "mutations": {later: "landed"},
                "landed": True}
        sink2 = {"record_dir_identity": identity}
        self.assertTrue(
            NativeSupervisor
            ._box_denial_completion_covers(box2))
        NativeSupervisor._record_denial_fsync_completion(
            sink2, box2)
        self.assertTrue(sink2.get("denial_durable"))
        self.assertTrue(
            sink2.get("denial_classification_pending"))

    def _pin_return_probe(self, predicate):
        import inspect
        real_pin = NativeSupervisor._pin_dir
        state = {"armed": True, "pin_fd": None,
                 "raise_at_return": False}

        def pin_dir(cls, parent_arg):
            caller = inspect.currentframe().f_back
            if state["armed"] and predicate(caller):
                pin = real_pin(parent_arg)
                state["pin_fd"] = pin["fd"]
                state["raise_at_return"] = True
                return pin
            return real_pin(parent_arg)

        def tracer(frame, event, arg):
            if state["raise_at_return"] \
                    and event == "return" \
                    and frame.f_code is pin_dir.__code__:
                state["raise_at_return"] = False
                state["armed"] = False
                raise KeyboardInterrupt(
                    "interrupt at pin return (injected)")
            return tracer

        return pin_dir, tracer, state

    def _fresh_site_state(self, name):
        import contextlib
        saved = (self.lock_path, self.state_path,
                 self.init_marker_path,
                 self.quarantine_marker_path,
                 self.commit_record_path,
                 self.world, self.clock)

        @contextlib.contextmanager
        def manager():
            site_dir = os.path.join(self.tmp.name, name)
            os.makedirs(site_dir, exist_ok=True)
            self.lock_path = os.path.join(
                site_dir, "native.lock")
            self.state_path = self.lock_path + ".state.json"
            self.init_marker_path = \
                self.state_path + ".init.json"
            self.quarantine_marker_path = \
                self.state_path + ".quarantine.json"
            self.commit_record_path = \
                self.state_path + ".commit.json"
            self.world = FakeWorld()
            self.clock = FakeClock()
            try:
                yield
            finally:
                (self.lock_path, self.state_path,
                 self.init_marker_path,
                 self.quarantine_marker_path,
                 self.commit_record_path,
                 self.world, self.clock) = saved

        return manager()

    def test_pin_return_interrupt_releases_at_all_callers(
            self):
        # Sol r41-5: a pin acquisition interrupted
        # at its return boundary — entry
        # registered, assignment preempted — must
        # release the descriptor at every pin
        # caller, not strand it for a later
        # same-thread sync to adopt.
        import errno
        import sys
        from pathlib import Path

        def caller_named(name):
            return lambda frame: \
                frame.f_code.co_name == name

        def fallback_confirmation(frame):
            return frame.f_code.co_name == \
                "_fail_closed_after_unproven_commit" \
                and "marker_interrupted" in frame.f_locals \
                and "recovered_landing" \
                not in frame.f_locals \
                and "expected_identities" \
                not in frame.f_locals

        def fallback_recovery(frame):
            return frame.f_code.co_name == \
                "_fail_closed_after_unproven_commit" \
                and "recovered_landing" in frame.f_locals

        def first_persist_pin():
            seen = {"count": 0}

            def predicate(frame):
                if frame.f_code.co_name != \
                        "_persist_state_inner_body":
                    return False
                seen["count"] += 1
                return seen["count"] == 1

            return predicate

        def quarantine(supervisor):
            with supervisor.acquire_lease(
                    horizon_ticks=4) as lease:
                with self.assertRaises(TimeoutError):
                    lease.run(
                        self.world.make_runner(
                            failure=TimeoutError(
                                "deadline")),
                        timeout_seconds=30,
                        expected_ticks=5)

        def drive_bound_dest():
            self.clean_run()
            result = NativeSupervisor \
                ._bound_dest_identity(
                    Path(self.state_path))
            self.assertEqual(result[1], "unknown")

        def drive_atomic_write():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            supervisor._write_state_record(
                "idle", "pin probe")

        def drive_unlink():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            supervisor._unlink_record(
                supervisor._commit_record_path)

        def drive_evidence_count():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            self.assertEqual(
                supervisor._evidence_record_count(), 0)

        def drive_rollback_confirm():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            supervisor._rollback_confirm_fsync()

        def fallback_outcome(supervisor):
            return {
                "state": "landed",
                "generation": supervisor._generation,
                "attempt": supervisor._attempt,
                "committed_generation": 0,
                "committed_attempt": supervisor._attempt,
                "target_state": "idle",
                "target_detail": "",
                "committed": False,
                "record_dir_identity": self._identity_of(
                    os.path.dirname(self.state_path))}

        def drive_fallback_confirmation():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            outcome = fallback_outcome(supervisor)

            def load(instance, dir_fd=None):
                instance._records_unreadable = True
                instance._unreadable_records = frozenset(
                    {"commit"})
                instance._inspected_dir_identity = \
                    self._identity_of(
                        os.path.dirname(self.state_path))
                return "quarantined", "unreadable (injected)"

            replace, unlink, stat = \
                self._fallback_denial_mocks(load)
            sink_local = \
                NativeSupervisor._ambiguity_sink_local
            sink_local.box = outcome
            try:
                with mock.patch.object(
                        os, "replace", replace), \
                        mock.patch.object(
                            os, "unlink", unlink), \
                        mock.patch.object(
                            os, "stat", stat):
                    supervisor \
                        ._fail_closed_after_unproven_commit(
                            supervisor._generation,
                            supervisor._attempt,
                            "idle", "", outcome,
                            denial_unknown=False)
            finally:
                sink_local.box = None

        def drive_fallback_recovery():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            outcome = fallback_outcome(supervisor)
            real_replace = os.replace
            real_unlink = os.unlink
            real_record = NativeSupervisor \
                ._record_mutation_classification
            done = {"replace": False, "record": False}

            def replace(src, dst, *args, **kwargs):
                if str(dst).endswith(".quarantine.json") \
                        and not done["replace"]:
                    done["replace"] = True
                    result = real_replace(
                        src, dst, *args, **kwargs)
                    raise OSError(
                        errno.EIO,
                        "replace EIO after landing")
                return real_replace(src, dst, *args, **kwargs)

            def unlink(path, *args, **kwargs):
                if str(path).endswith(".commit.json"):
                    raise OSError(
                        errno.EIO,
                        "commit unlink EIO (injected)")
                return real_unlink(path, *args, **kwargs)

            def partial_record(box, key, classification,
                               dir_identity=None):
                if classification == "landed" \
                        and key[1].endswith(
                            ".quarantine.json") \
                        and not done["record"]:
                    done["record"] = True
                    raise KeyboardInterrupt(
                        "interrupt at marker "
                        "classification (injected)")
                return real_record(
                    box, key, classification,
                    dir_identity=dir_identity)

            def load(instance, dir_fd=None):
                instance._records_unreadable = True
                instance._unreadable_records = frozenset(
                    {"commit"})
                instance._inspected_dir_identity = \
                    self._identity_of(
                        os.path.dirname(self.state_path))
                return "quarantined", "unreadable (injected)"

            sink_local = \
                NativeSupervisor._ambiguity_sink_local
            sink_local.box = outcome
            try:
                with mock.patch.object(
                        os, "replace", replace), \
                        mock.patch.object(
                            os, "unlink", unlink), \
                        mock.patch.object(
                            NativeSupervisor,
                            "_record_mutation_classification",
                            staticmethod(partial_record)), \
                        mock.patch.object(
                            NativeSupervisor,
                            "_load_state", load):
                    supervisor \
                        ._fail_closed_after_unproven_commit(
                            supervisor._generation,
                            supervisor._attempt,
                            "idle", "", outcome,
                            denial_unknown=False)
            finally:
                sink_local.box = None
            self.assertTrue(done["replace"])
            self.assertTrue(done["record"])

        def drive_grant_mutations():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            supervisor._run_grant_mutations(
                supervisor._generation,
                supervisor._attempt, "idle", "")

        def drive_trio_reassertion():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            result = supervisor._reassert_trio_durably(
                supervisor._generation,
                supervisor._attempt, "idle", "")
            self.assertEqual(result, "durable")

        def drive_trio_verification():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            self.assertFalse(
                supervisor._sealed_trio_verified(
                    supervisor._generation,
                    supervisor._attempt, "idle"))

        def drive_sealed_reassertion():
            supervisor = self.supervisor()
            self.clean_run(supervisor)
            self.assertTrue(
                supervisor._reassert_sealed_commit(
                    supervisor._generation,
                    supervisor._attempt, "idle", "", {}))

        def drive_preseal_recovery():
            supervisor = self.supervisor()
            quarantine(supervisor)
            real_fsync = os.fsync
            real_write_commit = \
                supervisor._write_commit_record
            import stat as stat_module
            state = {"fail_dirs": False}

            def fsync(fd):
                if state["fail_dirs"] and \
                        stat_module.S_ISDIR(
                            os.fstat(fd).st_mode):
                    raise OSError(
                        errno.EIO,
                        "dir fsync EIO (injected)")
                return real_fsync(fd)

            def write_commit(*args, **kwargs):
                state["fail_dirs"] = True
                try:
                    return real_write_commit(
                        *args, **kwargs)
                finally:
                    state["fail_dirs"] = False

            with mock.patch.object(os, "fsync", fsync), \
                    mock.patch.object(
                        supervisor, "_write_commit_record",
                        write_commit), \
                    mock.patch.object(
                        supervisor,
                        "_decide_reset_failure",
                        return_value=False):
                supervisor.operator_reset(
                    "preseal recovery pin probe")

        def drive_preseal_marker_unlink():
            supervisor = self.supervisor()
            quarantine(supervisor)
            supervisor.operator_reset(
                "preseal marker pin probe")

        sites = [
            ("bound_dest",
             caller_named("_bound_dest_identity"),
             drive_bound_dest),
            ("atomic_write",
             caller_named("_write_json_atomic"),
             drive_atomic_write),
            ("record_unlink",
             caller_named("_unlink_record"),
             drive_unlink),
            ("evidence_count",
             caller_named("_evidence_record_count"),
             drive_evidence_count),
            ("rollback_confirmation",
             caller_named("_rollback_confirm_fsync"),
             drive_rollback_confirm),
            ("fallback_confirmation",
             fallback_confirmation,
             drive_fallback_confirmation),
            ("fallback_recovery",
             fallback_recovery,
             drive_fallback_recovery),
            ("grant_mutations",
             caller_named("_run_grant_mutations"),
             drive_grant_mutations),
            ("trio_reassertion",
             caller_named("_reassert_trio_durably"),
             drive_trio_reassertion),
            ("trio_verification",
             caller_named("_sealed_trio_verified"),
             drive_trio_verification),
            ("sealed_reassertion",
             caller_named("_reassert_sealed_commit"),
             drive_sealed_reassertion),
            ("preseal_recovery",
             first_persist_pin(),
             drive_preseal_recovery),
            ("preseal_marker_unlink",
             first_persist_pin(),
             drive_preseal_marker_unlink),
        ]
        for name, predicate, drive in sites:
            with self.subTest(site=name), \
                    self._fresh_site_state(name):
                pin_dir, tracer, state = \
                    self._pin_return_probe(predicate)
                parent = os.path.dirname(self.state_path)
                with mock.patch.object(
                        NativeSupervisor, "_pin_dir",
                        classmethod(pin_dir)):
                    sys.settrace(tracer)
                    try:
                        try:
                            drive()
                        except BaseException:
                            pass
                    finally:
                        sys.settrace(None)
                self.assertIsNotNone(
                    state["pin_fd"],
                    f"pin site {name} never reached")
                self.assertIsNone(
                    NativeSupervisor._pinned_dir_fd(parent))
                with self.assertRaises(OSError):
                    os.fstat(state["pin_fd"])

    def test_interrupted_harvest_keeps_fd_until_worker_done(
            self):
        # Sol r42-1: the first worker pauses before
        # its syscall; the caller is interrupted
        # while harvesting it, with the worker
        # marked stopped the way an interrupted
        # CPython join can leave it, and both
        # retries fail EIO. The caller must keep
        # the directory fd open until the worker
        # truly finishes and must harvest its
        # proof, never abandon it to EBADF.
        import contextlib
        import errno
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}
        paused = threading.Event()
        release = threading.Event()
        observed = {"fd_valid": None, "error": None}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                paused.set()
                release.wait(10)
                # Give a caller that abandons the
                # worker time to close the fd.
                threading.Event().wait(0.5)
                try:
                    os.fstat(fd)
                    observed["fd_valid"] = True
                except OSError as exc:
                    observed["fd_valid"] = False
                    observed["error"] = exc
                    raise
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        real_join = threading.Thread.join
        join_state = {"fired": False}

        def join(thread, timeout=None):
            target = getattr(thread, "_target", None)
            if target is not None and getattr(
                    target, "__name__", "") == "_run_fsync" \
                    and not join_state["fired"]:
                # An interrupted join whose tstate
                # lock was acquired as the signal
                # landed marks the thread stopped
                # while its target still runs
                # (bpo-45274): reproduce that state.
                join_state["fired"] = True
                if hasattr(thread, "_is_stopped"):
                    thread._is_stopped = True
                release.set()
                raise KeyboardInterrupt(
                    "interrupt in join (injected)")
            return real_join(thread, timeout)

        trace_state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and paused.is_set() \
                    and not trace_state["fired"]:
                trace_state["fired"] = True
                release.set()
                raise KeyboardInterrupt(
                    "interrupt while harvesting "
                    "(injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    threading.Thread, "join", join):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
                release.set()
        self.assertTrue(observed["fd_valid"],
                        observed["error"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_interrupted_start_harvests_launched_worker(
            self):
        # Sol r42-2: Thread.start launches the
        # worker, the worker pauses before its
        # syscall, and an interrupt lands at the
        # start return boundary. The caller must
        # account for the launched worker — keep
        # its fd valid, harvest its proof, and
        # issue no duplicate inline fsync.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}
        paused = threading.Event()
        release = threading.Event()
        observed = {"fd_valid": None, "error": None}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                paused.set()
                release.wait(10)
                try:
                    os.fstat(fd)
                    observed["fd_valid"] = True
                except OSError as exc:
                    observed["fd_valid"] = False
                    observed["error"] = exc
                    raise
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        import _thread
        real_launch = _thread.start_new_thread
        starts = {"count": 0}

        def launch(func, args):
            ident = real_launch(func, args)
            if type(getattr(func, "__self__", None)) \
                    .__name__ == "_FsyncWorker":
                starts["count"] += 1
                if starts["count"] == 1:
                    raise KeyboardInterrupt(
                        "interrupt at start return "
                        "(injected)")
            return ident

        def release_worker():
            if paused.wait(10):
                release.set()

        timer = threading.Timer(0.05, release_worker)
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    _thread, "start_new_thread", launch), \
                mock.patch.object(
                    threading, "_start_new_thread", launch):
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                timer.cancel()
                release.set()
        self.assertTrue(observed["fd_valid"],
                        observed["error"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_worker_start_failure_never_fsyncs_inline(
            self):
        # Sol r42-3: when no worker can start, the
        # fsync must not run inline on the caller
        # thread, where an interrupt at the
        # syscall's C return loses the returned
        # fsync's proof. The attempt fails closed
        # as a plain failure (the syscall never
        # ran), and a later attempt whose worker
        # starts retains the proof exactly.
        import contextlib
        import errno
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync
        real_start = threading.Thread.start

        import _thread
        real_launch = _thread.start_new_thread

        # Every worker start fails; an interrupt
        # waits at the real fsync's C return.
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        def start_fail(func, args):
            raise RuntimeError(
                "can't start new thread")

        profile_state = {"fired": False}

        def profile(frame, event, arg):
            if event == "c_return" and arg is real_fsync \
                    and not profile_state["fired"]:
                profile_state["fired"] = True
                raise KeyboardInterrupt(
                    "interrupt at fsync C return "
                    "(injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    _thread, "start_new_thread",
                    start_fail), \
                mock.patch.object(
                    threading, "_start_new_thread",
                    start_fail):
            sys.setprofile(profile)
            try:
                with self.assertRaises(SupervisorError):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.setprofile(None)
        self.assertEqual(calls["count"], 0)
        self.assertFalse(box["durable"])
        self.assertFalse(box["unknown"])
        self.assertFalse(sink.get("denial_unknown"))

        # The first worker start fails, the next
        # attempt's worker runs: the proof lands.
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        calls = {"count": 0}
        starts = {"count": 0}

        def fsync_ok(fd):
            calls["count"] += 1
            return real_fsync(fd)

        def start_fail_once(func, args):
            starts["count"] += 1
            if starts["count"] == 1:
                raise RuntimeError(
                    "can't start new thread")
            return real_launch(func, args)

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok), \
                mock.patch.object(
                    _thread, "start_new_thread",
                    start_fail_once), \
                mock.patch.object(
                    threading, "_start_new_thread",
                    start_fail_once):
            # The first attempt's failure still
            # propagates, exactly like an EIO the
            # confirming retry then settles; the
            # retry worker's proof is retained.
            with self.assertRaises(SupervisorError):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 1)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_loop_to_recovery_interrupt_keeps_ambiguity(
            self):
        # Sol r42-4: the first fsync interrupts,
        # both retries fail EIO, and a second
        # interrupt lands on the transition from
        # the retry loop into recovery
        # publication. The first attempt's
        # ambiguity must still be published in
        # the box and the sink.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after syscall (injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and calls["count"] == 3 \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text == "if interrupt is not None:":
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt at recovery "
                        "transition (injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))

    def test_recovery_settles_older_unbounded_ambiguity(
            self):
        # Sol r42-5: the first fsync interrupts
        # and its handler cannot sample the
        # mutation sequence (unbounded ambiguity,
        # marker event 2); the second attempt
        # starts after the marker, completes, and
        # its publication is interrupted; the
        # third fails EIO. Recovery must publish
        # the second attempt's proof and settle
        # the older ambiguity — never re-date
        # the marker past the proof.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")

        class InterruptingBox(dict):
            armed_handler = False
            armed_stamp = False

            def get(self, key_arg, default=None):
                if self.armed_handler and key_arg == \
                        "mutation_seq":
                    self.armed_handler = False
                    raise KeyboardInterrupt(
                        "interrupt sampling sequence "
                        "(injected)")
                if self.armed_stamp and key_arg == \
                        "durable_mutation_seqs":
                    self.armed_stamp = False
                    raise KeyboardInterrupt(
                        "interrupt before stamp "
                        "(injected)")
                return super().get(key_arg, default)

        box = InterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                box.armed_handler = True
                raise KeyboardInterrupt(
                    "first attempt interrupt (injected)")
            if calls["count"] == 2:
                result = real_fsync(fd)
                box.armed_stamp = True
                return result
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertFalse(box["unknown"])
        self.assertTrue(sink.get("denial_durable"))
        self.assertFalse(sink.get("denial_unknown"))
        self.assertFalse(
            sink.get("denial_classification_pending"))
        self.assertLess(
            box["ambiguous_unbounded_events"][identity],
            box["durable_attempt_events"][identity])
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

        # Guard against over-settling: a later
        # attempt's unbounded ambiguity stands
        # beside the proof even when its marker
        # recording is itself preempted and only
        # the older marker remains in the box.
        class CounterInterruptingBox(InterruptingBox):
            armed_counter = False

            def get(self, key_arg, default=None):
                if self.armed_counter and key_arg == \
                        "fsync_event_counter":
                    self.armed_counter = False
                    raise KeyboardInterrupt(
                        "interrupt recording marker "
                        "(injected)")
                return super().get(key_arg, default)

        box = CounterInterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        calls = {"count": 0}

        def fsync_late_unbounded(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                box.armed_handler = True
                raise KeyboardInterrupt(
                    "first attempt interrupt (injected)")
            if calls["count"] == 2:
                result = real_fsync(fd)
                box.armed_stamp = True
                return result
            box.armed_handler = True
            box.armed_counter = True
            raise KeyboardInterrupt(
                "third attempt interrupt (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(
                    box, sink, fsync_late_unbounded):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertTrue(
            sink.get("denial_classification_pending"))

    def test_launch_to_harvest_interrupt_harvests_worker(
            self):
        # Sol r43-1: the first worker pauses before
        # its syscall, Thread.start() returns, and
        # an interrupt lands between launch and
        # harvest. The caller must still harvest
        # the worker — its descriptor stays valid
        # and its proof is collected — before the
        # retries run, never abandoning it to
        # EBADF after the descriptor closes.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}
        release = threading.Event()
        observed = {"fd_valid": None, "error": None}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                release.wait(10)
                try:
                    os.fstat(fd)
                    observed["fd_valid"] = True
                except OSError as exc:
                    observed["fd_valid"] = False
                    observed["error"] = exc
                    raise
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text in ("if launched:",
                            "_harvest_entry(entry)"):
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt between launch and "
                        "harvest (injected)")
            return tracer

        timer = threading.Timer(0.4, release.set)
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
                timer.cancel()
                release.set()
        self.assertTrue(state["fired"])
        # A caller that abandoned the worker lets
        # it observe the closed descriptor only
        # after the sync exits: give the delayed
        # worker its chance to report before
        # judging the descriptor's fate.
        for _ in range(40):
            if observed["fd_valid"] is not None:
                break
            threading.Event().wait(0.05)
        self.assertTrue(observed["fd_valid"],
                        observed["error"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_pending_bootstrap_worker_harvested(
            self):
        # Sol r43-2: the first worker is paused in
        # its bootstrap before claiming the target,
        # the caller is interrupted at the launch
        # return after native creation, and the
        # worker stays pending past any grace
        # deadline. Neither the launched marker nor
        # an ident can prove the pending bootstrap
        # will never run: the caller must wait for
        # the worker itself, keep its descriptor
        # valid, and harvest its proof.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}
        observed = {"fd_valid": None, "error": None}

        def fsync(fd):
            calls["count"] += 1
            try:
                os.fstat(fd)
                observed["fd_valid"] = True
            except OSError as exc:
                observed["fd_valid"] = False
                observed["error"] = exc
                raise
            return real_fsync(fd)

        import _thread
        real_launch = _thread.start_new_thread
        release = threading.Event()
        launches = {"count": 0}

        def launch(func, args):
            if type(getattr(func, "__self__", None)) \
                    .__name__ != "_FsyncWorker":
                return real_launch(func, args)
            launches["count"] += 1
            if launches["count"] == 1:
                def delayed_bootstrap():
                    release.wait(10)
                    func(*args)

                ident = real_launch(
                    delayed_bootstrap, ())
                raise KeyboardInterrupt(
                    "interrupt after native launch "
                    "(injected)")
            raise RuntimeError(
                "creation refused on retry (injected)")

        timer = threading.Timer(2.5, release.set)
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    _thread, "start_new_thread", launch), \
                mock.patch.object(
                    threading, "_start_new_thread",
                    launch):
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                timer.cancel()
                release.set()
            # A caller that abandoned the pending
            # bootstrap lets it observe the closed
            # descriptor only after the sync exits:
            # give the delayed worker its chance to
            # report before judging the descriptor.
            for _ in range(40):
                if observed["fd_valid"] is not None:
                    break
                threading.Event().wait(0.05)
        self.assertTrue(observed["fd_valid"],
                        observed["error"])
        self.assertEqual(calls["count"], 1)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_publication_header_interrupt_keeps_ambiguity(
            self):
        # Sol r43-3: the first fsync interrupts,
        # both retries fail EIO, and a second
        # interrupt lands on the recovery
        # publication loop's own header. The
        # pending ambiguity must already stand in
        # the box and the shared sink; publication
        # must never fall through to a bare exit
        # that discards it.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after syscall (injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and calls["count"] == 3 \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text in (
                        "for _publish_try in range(10):",
                        "_publish_guard()"):
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt at publication "
                        "header (injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))

    def test_publication_read_interrupt_keeps_evidence(
            self):
        # Sol r43-3: every publication attempt's
        # covered-list sample interrupts. The
        # minimal evidence — ambiguity, and a
        # completed attempt's proof — must be
        # published through a path with no such
        # read before it, and publication must
        # retry until the evidence stands instead
        # of exhausting into a bare exit.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync

        class CoveredInterruptingSink(dict):
            def get(self, key_arg, default=None):
                if key_arg == "denial_fsync_covered":
                    raise KeyboardInterrupt(
                        "interrupt sampling covered "
                        "(injected)")
                return super().get(key_arg, default)

        # Ambiguity: first fsync interrupts, both
        # retries fail EIO.
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = CoveredInterruptingSink(
            {"record_dir_identity": identity,
             "generation": 1,
             "denial_unknown_dirs": set()})
        calls = {"count": 0}

        def fsync_ambiguous(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "interrupt after syscall (injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(
                    box, sink, fsync_ambiguous):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["unknown"])
        self.assertTrue(sink["denial_unknown"])
        self.assertIn(identity,
                      sink["denial_unknown_dirs"])

        # Proof: the first fsync completes, its
        # inline stamp is interrupted, and both
        # retries fail EIO. Recovery must publish
        # the holder's proof despite the covered
        # sample interrupting.
        class StampInterruptingBox(dict):
            armed = False

            def get(self, key_arg, default=None):
                if self.armed and key_arg == \
                        "durable_mutation_seqs":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt before stamp "
                        "(injected)")
                return super().get(key_arg, default)

        box = StampInterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = CoveredInterruptingSink(
            {"record_dir_identity": identity,
             "generation": 1,
             "denial_unknown_dirs": set()})
        calls = {"count": 0}

        def fsync_proof(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                result = real_fsync(fd)
                box.armed = True
                return result
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(
                    box, sink, fsync_proof):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        self.assertEqual(calls["count"], 3)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_publication_interrupt_manufactures_no_ambiguity(
            self):
        # Sol r43-4: every attempt's outcome is
        # known — a completed proof published, or
        # three clean EIO failures — and an
        # interrupt lands during recovery
        # publication, with the handler's sequence
        # sample interrupted too. Publication
        # interrupts classify by phase: with no
        # syscall in flight they propagate without
        # stamping ambiguity or an unbounded
        # marker past the completed attempt.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync

        class SeqInterruptingBox(dict):
            armed = False

            def get(self, key_arg, default=None):
                if self.armed and key_arg == \
                        "mutation_seq":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt sampling sequence "
                        "(injected)")
                return super().get(key_arg, default)

        def make_tracer(box, state):
            def tracer(frame, event, arg):
                if frame.f_code.co_name in (
                        "_fsync_dir", "_publish_step") \
                        and event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text in (
                            "if interrupt is not None:",
                            'phase = "settled"'):
                        state["fired"] = True
                        box.armed = True
                        raise KeyboardInterrupt(
                            "interrupt during "
                            "publication (injected)")
                return tracer
            return tracer

        # Completed proof stands; no marker is
        # stamped past it and classification
        # does not reopen.
        box = SeqInterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        state = {"fired": False}

        def fsync_ok(fd):
            return real_fsync(fd)

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok):
            sys.settrace(make_tracer(box, state))
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertTrue(box["durable"])
        self.assertFalse(box["unknown"])
        self.assertFalse(
            sink.get("denial_classification_pending"))
        self.assertNotIn(
            identity,
            box.get("ambiguous_unbounded_events")
            or {})
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

        # Three clean EIO failures stay a known
        # failure: the publication interrupt
        # manufactures no ambiguity.
        box = SeqInterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        state = {"fired": False}

        def fsync_eio(fd):
            raise OSError(
                errno.EIO, "fsync EIO (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_eio):
            sys.settrace(make_tracer(box, state))
            try:
                with self.assertRaises(SupervisorError):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertFalse(box["durable"])
        self.assertFalse(box["unknown"])
        self.assertFalse(sink.get("denial_unknown"))

    def test_r44_1_launch_interrupt_redrives_worker(
            self):
        # Sol r44-1: an interrupt at the native
        # launch call, before any thread is created,
        # must not strand the harvest waiting for a
        # completion no thread can set: launch is
        # re-driven and the worker's proof lands.
        body = (
            "real_launch = _thread.start_new_thread\n"
            "state = {'fired': False}\n"
            "def launch(func, args):\n"
            "    if not state['fired']:\n"
            "        state['fired'] = True\n"
            "        raise KeyboardInterrupt("
            "'interrupt at launch (injected)')\n"
            "    return real_launch(func, args)\n"
            "with mock.patch.object("
            "_thread, 'start_new_thread', launch), \\\n"
            "        mock.patch.object("
            "threading, '_start_new_thread', launch):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r44_2_bootstrap_failure_resolves_attempt(
            self):
        # Sol r44-2: the worker bootstrap fails
        # before the target runs (its first event
        # set raises). The attempt must resolve as
        # a failure with descriptor cleanup, never
        # strand the caller waiting for a started
        # or done signal no thread can set; a
        # confirming attempt then lands the proof.
        body = (
            "real_set = threading.Event.set\n"
            "main_ident = _thread.get_ident()\n"
            "state = {'fired': False}\n"
            "def set_event(event):\n"
            "    if not state['fired'] and "
            "_thread.get_ident() != main_ident:\n"
            "        state['fired'] = True\n"
            "        raise RuntimeError("
            "'bootstrap failure (injected)')\n"
            "    return real_set(event)\n"
            "with mock.patch.object("
            "threading.Event, 'set', set_event):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r44_3_refusal_handler_interrupt_resolves(
            self):
        # Sol r44-3: native launch is refused and
        # an interrupt lands on the refusal
        # recording itself. The confirmed refusal
        # must still resolve the attempt as EAGAIN
        # (SupervisorError), release the duplicate,
        # and never strand the harvest.
        body = (
            "import linecache\n"
            "def launch(func, args):\n"
            "    raise RuntimeError("
            "'cant start new thread')\n"
            "state = {'fired': False}\n"
            "def tracer(frame, event, arg):\n"
            "    if event == 'line' and "
            "not state['fired']:\n"
            "        text = linecache.getline("
            "frame.f_code.co_filename, "
            "frame.f_lineno).strip()\n"
            "        if text in ("
            "'self.launch_refused = True',\n"
            "                    "
            "'self._state = \"refused\"'):\n"
            "            state['fired'] = True\n"
            "            raise KeyboardInterrupt("
            "'interrupt recording refusal "
            "(injected)')\n"
            "    return tracer\n"
            "fds_before = len(os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object("
            "_thread, 'start_new_thread', launch), \\\n"
            "        mock.patch.object("
            "threading, '_start_new_thread', launch):\n"
            "    sys.settrace(tracer)\n"
            "    try:\n"
            "        run()\n"
            "    finally:\n"
            "        sys.settrace(None)\n"
            "result['fired'] = state['fired']\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        # The confirmed refusal resolves and the
        # injected interrupt propagates (first
        # recorded error wins); the duplicate is
        # released either way.
        self.assertIn(result["raised"],
                      ("KeyboardInterrupt",
                       "SupervisorError"))
        self.assertFalse(result["durable"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r46_1_bootstrap_claim_interrupt_resolves(
            self):
        # r46-1 (red-team): an interrupt at the
        # bootstrap's claim-lock entry, or at its
        # completion-event set, must not exit the
        # wrapper with no claim taken and no
        # terminal outcome: the launch already
        # stands as launched, so nothing would
        # ever set done and the harvest would wait
        # forever. The claim decision and the done
        # set retry until they land, the target
        # runs exactly once, and done is set.
        from opg.native_supervisor import _FsyncWorker

        class FlakyLock:
            def __init__(self):
                self._real = threading.Lock()
                self.fired = False

            def __enter__(self):
                if not self.fired:
                    self.fired = True
                    raise KeyboardInterrupt(
                        "claim lock entry (injected)")
                return self._real.__enter__()

            def __exit__(self, *args):
                return self._real.__exit__(*args)

        ran = []
        done = threading.Event()
        worker = _FsyncWorker(
            target=lambda: ran.append(1), done=done,
            outcome={})
        worker._claim_lock = FlakyLock()
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(
            done.wait(5),
            "bootstrap claim interrupt lost the "
            "terminal outcome")
        self.assertEqual(ran, [1])

        class FlakyEvent(threading.Event):
            def __init__(self):
                super().__init__()
                self.fired = False

            def set(self):
                if not self.fired:
                    self.fired = True
                    raise KeyboardInterrupt(
                        "done set (injected)")
                return super().set()

        ran = []
        done = FlakyEvent()
        worker = _FsyncWorker(
            target=lambda: ran.append(1), done=done,
            outcome={})
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(
            done.wait(5),
            "bootstrap done-set interrupt lost the "
            "terminal outcome")
        self.assertEqual(ran, [1])

    def test_r46_2_dup_adoption_interrupt_no_fd_leak(
            self):
        # r46-2 (red-team): the dup succeeds but
        # an interrupt at its return preempts
        # registration, and a second interrupt
        # inside the snapshot-diff adoption scan
        # preempts the re-derivation. The sync
        # must still adopt the created duplicate
        # (or close it) instead of leaking it
        # beside a second duplicate: descriptor
        # count is unchanged and the proof lands.
        body = (
            "real_dup2 = os.dup2\n"
            "real_fstat = os.fstat\n"
            "state = {'dup_fired': False,\n"
            "         'fstat_fired': False}\n"
            "def dup2(fd, slot, inheritable=True):\n"
            "    if not state['dup_fired']:\n"
            "        state['dup_fired'] = True\n"
            "        real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "        raise KeyboardInterrupt("
            "'interrupt at dup return (injected)')\n"
            "    return real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "def fstat(fd):\n"
            "    if state['dup_fired'] and "
            "not state['fstat_fired']:\n"
            "        state['fstat_fired'] = True\n"
            "        raise KeyboardInterrupt("
            "'interrupt inside adoption "
            "(injected)')\n"
            "    return real_fstat(fd)\n"
            "fds_before = len(os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object(os, 'dup2', dup2), \\\n"
            "        mock.patch.object("
            "os, 'fstat', fstat):\n"
            "    run()\n"
            "result['dup_fired'] = state['dup_fired']\n"
            "result['fstat_fired'] = state['fstat_fired']\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["dup_fired"])
        self.assertTrue(result["fstat_fired"])
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r47_1_bootstrap_persistent_fault_terminates(
            self):
        # r47-1 (red-team): fix46's retry-until-
        # landed bootstrap loops spin forever when
        # the underlying operation fails
        # persistently instead of interrupting
        # once. A claim lock, launched marker, done
        # event, or outcome store that always
        # raises OSError (or always interrupts)
        # must still leave a terminal outcome the
        # harvest can settle on: the target never
        # runs on a failed claim, a recorded
        # OSError outcome stands, and done (or the
        # owner's terminal flag) settles the wait.
        import time

        from opg.native_supervisor import _FsyncWorker

        class AlwaysOSErrorLock:
            def __init__(self):
                self._real = threading.Lock()

            def __enter__(self):
                raise OSError(
                    5, "EIO lock entry (injected)")

            def __exit__(self, *args):
                return False

        class AlwaysOSErrorEvent(threading.Event):
            def set(self):
                raise OSError(
                    5, "EIO event set (injected)")

        class AlwaysKIEvent(threading.Event):
            def set(self):
                raise KeyboardInterrupt(
                    "done set KI always (injected)")

        class AlwaysOSErrorDict(dict):
            def setdefault(self, key, value=None):
                raise OSError(
                    5, "EIO setdefault (injected)")

        def wait_terminal(worker, timeout=5):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if worker._owner_terminal \
                        or worker._terminal_outcome:
                    return True
                time.sleep(0.01)
            return False

        # Claim lock entry persistently fails:
        # the claim fails closed, the target never
        # runs, and done carries the outcome.
        ran = []
        done = threading.Event()
        outcome = {}
        worker = _FsyncWorker(
            target=lambda: ran.append(1), done=done,
            outcome=outcome)
        worker._claim_lock = AlwaysOSErrorLock()
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(
            done.wait(5),
            "persistent claim-lock fault hung the "
            "bootstrap")
        self.assertEqual(ran, [])
        self.assertIsInstance(
            outcome.get("error"), OSError)

        # Launched marker persistently fails after
        # the claim lands: the owner records the
        # failure and signals; the target does not
        # run on a claim whose marker never landed.
        ran = []
        done = threading.Event()
        outcome = {}
        worker = _FsyncWorker(
            target=lambda: ran.append(1), done=done,
            outcome=outcome)
        worker._launched_marker = AlwaysOSErrorEvent()
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(
            done.wait(5),
            "persistent marker fault hung the "
            "bootstrap")
        self.assertEqual(ran, [])
        self.assertIsInstance(
            outcome.get("error"), OSError)

        # Done set persistently fails: the target
        # ran and the owner's terminal flag settles
        # the harvest in done's place.
        for event_type in (AlwaysOSErrorEvent,
                           AlwaysKIEvent):
            ran = []
            worker = _FsyncWorker(
                target=lambda: ran.append(1),
                done=event_type(), outcome={})
            self.assertEqual(worker.start(), "launched")
            self.assertTrue(
                wait_terminal(worker),
                "persistent done-set fault hung the "
                "bootstrap")
            self.assertTrue(worker._owner_terminal)
            self.assertEqual(ran, [1])

        # Outcome store persistently fails on
        # setdefault: the target error is still
        # recorded (direct assignment or the
        # plain-attribute fallback) and done sets.
        done = threading.Event()
        outcome = AlwaysOSErrorDict()

        def boom():
            raise RuntimeError("target boom")

        worker = _FsyncWorker(
            target=boom, done=done, outcome=outcome)
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(
            done.wait(5),
            "persistent outcome-store fault hung "
            "the bootstrap")
        recorded = outcome.get("error") \
            or worker._outcome_error
        self.assertIsInstance(recorded, RuntimeError)

    def test_r47_5_bootstrap_baseexception_outcomes(
            self):
        # r47-5 (red-team): a worker target raising
        # SystemExit, GeneratorExit, or a custom
        # BaseException still leaves a terminal
        # outcome: the error is recorded and done
        # is set, so the harvest settles.
        from opg.native_supervisor import _FsyncWorker

        class Weird(BaseException):
            pass

        for exc_type in (SystemExit, GeneratorExit,
                         Weird):
            done = threading.Event()
            outcome = {}

            def boom(exc_type=exc_type):
                raise exc_type("injected")

            worker = _FsyncWorker(
                target=boom, done=done,
                outcome=outcome)
            self.assertEqual(worker.start(), "launched")
            self.assertTrue(
                done.wait(5),
                "%s target lost the terminal outcome"
                % exc_type.__name__)
            self.assertIsInstance(
                outcome.get("error"), exc_type)

    def test_r47_2_dup_persistent_interrupt_fails_closed(
            self):
        # r47-2 (red-team): a dup interrupted on
        # every call, or an adoption scan whose
        # fstat interrupts on every call, must
        # fail the attempt closed instead of
        # spinning the dup/adoption loops. The
        # sync terminates with the interrupt
        # propagated, no proof, and ambiguity
        # recorded; descriptors leak only within
        # the bounded dup count when the scan
        # itself can never identify them.
        body = (
            "def dup2(fd, slot, inheritable=True):\n"
            "    raise KeyboardInterrupt("
            "'dup KI always (injected)')\n"
            "fds_before = len(os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object(os, 'dup2', dup2):\n"
            "    run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertTrue(result["unknown"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

        body = (
            "real_dup2 = os.dup2\n"
            "real_fstat = os.fstat\n"
            "state = {'dup_done': False}\n"
            "def dup2(fd, slot, inheritable=True):\n"
            "    real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "    state['dup_done'] = True\n"
            "    raise KeyboardInterrupt("
            "'dup return (injected)')\n"
            "def fstat(fd):\n"
            "    if state['dup_done']:\n"
            "        raise KeyboardInterrupt("
            "'fstat KI always (injected)')\n"
            "    return real_fstat(fd)\n"
            "fds_before = len(os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object(os, 'dup2', dup2):\n"
            "    with mock.patch.object("
            "os, 'fstat', fstat):\n"
            "        run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertTrue(result["unknown"])
        self.assertLessEqual(
            result["fds_after"] - result["fds_before"],
            4,
            "persistent adoption fault leaked past "
            "the dup bound")

    def test_r47_3_recorder_persistent_failure_terminates(
            self):
        # r47-3 (red-team): a completion recorder
        # that raises on every call must not spin
        # publication forever, and giving up its
        # obligation must not manufacture ambiguity
        # after the known outcome (r44-6 class):
        # the box proof stands, denial is proven
        # through the box scan, and no unknown flag
        # is set.
        for raised, raiser in (
                ("KeyboardInterrupt",
                 "raise KeyboardInterrupt("
                 "'recorder KI always (injected)')"),
                ("SupervisorError",
                 "raise OSError(5, "
                 "'EIO recorder (injected)')")):
            body = (
                "def rec(cls, sink_, box_):\n"
                "    " + raiser + "\n"
                "fds_before = len("
                "os.listdir('/proc/self/fd'))\n"
                "with mock.patch.object("
                "NativeSupervisor, "
                "'_record_denial_fsync_completion', "
                "classmethod(rec)):\n"
                "    run()\n"
                "result['fds_before'] = fds_before\n"
                "result['fds_after'] = len("
                "os.listdir('/proc/self/fd'))\n")
            result = self._run_fsync_probe_subprocess(
                body)
            self.assertEqual(result["raised"], raised)
            self.assertTrue(result["durable"])
            self.assertTrue(result["proven"])
            self.assertFalse(result["unknown"])
            self.assertFalse(result["denial_unknown"])
            self.assertEqual(result["fds_before"],
                             result["fds_after"])

    def test_r47_4_close_persistent_interrupt_terminates(
            self):
        # r47-4 (red-team): a close interrupted on
        # every call must not spin the worker's
        # finally or the closing stage: the sync
        # terminates with the interrupt propagated
        # and the completed fsync's proof standing.
        # (The injected close never closes, so the
        # descriptor count reflects the mock, not
        # a leak the code chose.)
        body = (
            "def close(fd):\n"
            "    raise KeyboardInterrupt("
            "'close KI always (injected)')\n"
            "with mock.patch.object(os, 'close', close):\n"
            "    run()\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])
        self.assertFalse(result["unknown"])

    def test_r48_1_worker_creation_persistent_fault(
            self):
        # r48-4 (red-team): worker construction
        # interrupted on every call must fail the
        # attempt closed instead of re-entering
        # the run substate forever (the entry
        # exists, so no stage-handler branch
        # advanced the attempt).
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "def bad_init(self, target, done, "
            "outcome):\n"
            "    raise KeyboardInterrupt("
            "'worker init KI always (injected)')\n"
            "fds_before = len("
            "os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', bad_init):\n"
            "    run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertTrue(result["unknown"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r48_2_start_persistent_interrupt(self):
        # r48-4 (red-team): thread creation
        # interrupted on every call must fail the
        # attempt closed instead of spinning the
        # harvest's start re-drive forever.
        body = (
            "def bad_start(fn, args):\n"
            "    raise KeyboardInterrupt("
            "'start_new_thread KI always "
            "(injected)')\n"
            "fds_before = len("
            "os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object("
            "_thread, 'start_new_thread', "
            "bad_start):\n"
            "    run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertTrue(result["unknown"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r48_3_done_is_set_persistent_fault(self):
        # r48-4 (red-team): a done event whose
        # is_set interrupts on every call must
        # not spin the harvest: the terminal
        # flags settle it, and the completed
        # fsync's proof stands cleanly.
        body = (
            "class KIIsSetEvent(threading.Event):\n"
            "    def is_set(self):\n"
            "        raise KeyboardInterrupt("
            "'is_set KI always (injected)')\n"
            "def event_factory(*args, **kwargs):\n"
            "    return KIIsSetEvent()\n"
            "fds_before = len("
            "os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object("
            "threading, 'Event', event_factory):\n"
            "    run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertIsNone(result["raised"])
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])
        self.assertFalse(result["unknown"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r48_4_no_settle_under_concurrent_claim(
            self):
        # r48-2 (red-team): a failed claim signals
        # done while a concurrent bootstrap is
        # paused between its claim decision and
        # its claim store. The harvest must not
        # settle on done and close the duplicate
        # under the claiming owner (its fsync
        # then fails EBADF on the closed
        # descriptor): it re-checks the claim
        # under the lock and waits for the claim
        # to resolve. Since r50-1 the resolution
        # is cancel-wins: the failed claim's
        # plain-store cancellation completed with
        # a terminal outcome while the bootstrap
        # was mid-section, so the bootstrap
        # un-claims on its post-store re-check
        # and never fsyncs the duplicate; the
        # harvest closes it only after the claim
        # resolved, and the retry attempt's fsync
        # proves durability.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "order = []\n"
            "order_lock = threading.Lock()\n"
            "def log(ev):\n"
            "    with order_lock:\n"
            "        order.append(ev)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "def fsync_log(fd):\n"
            "    log(('fsync-enter', "
            "threading.current_thread().name, fd))\n"
            "    try:\n"
            "        r = real_fsync(fd)\n"
            "    except OSError as e:\n"
            "        log(('fsync-ebadf', "
            "threading.current_thread().name, fd))\n"
            "        raise\n"
            "    log(('fsync-ok', "
            "threading.current_thread().name, fd))\n"
            "    return r\n"
            "def close_log(fd):\n"
            "    log(('close', "
            "threading.current_thread().name, fd))\n"
            "    return real_close(fd)\n"
            "release_t1 = threading.Event()\n"
            "t1_paused = threading.Event()\n"
            "class SelectiveLock:\n"
            "    def __init__(self):\n"
            "        self._real = threading.Lock()\n"
            "        self.first_ident = None\n"
            "    def __enter__(self):\n"
            "        ident = threading.get_ident()\n"
            "        if ident == "
            "threading.main_thread().ident:\n"
            "            return "
            "self._real.__enter__()\n"
            "        if self.first_ident is None:\n"
            "            self.first_ident = ident\n"
            "            return "
            "self._real.__enter__()\n"
            "        if ident == self.first_ident:\n"
            "            return "
            "self._real.__enter__()\n"
            "        raise OSError(5, "
            "'lock EIO selective (injected)')\n"
            "    def __exit__(self, *args):\n"
            "        return self._real.__exit__(*args)\n"
            "class PausingWorker(_FsyncWorker):\n"
            "    def __getattribute__(self, name):\n"
            "        val = "
            "super().__getattribute__(name)\n"
            "        if name == '_claimed' "
            "and val is False:\n"
            "            ident = "
            "threading.get_ident()\n"
            "            lock = "
            "super().__getattribute__"
            "('_claim_lock')\n"
            "            if ident != "
            "threading.main_thread().ident "
            "and getattr(lock, 'first_ident', "
            "None) == ident "
            "and not t1_paused.is_set():\n"
            "                import traceback\n"
            "                stack = "
            "traceback.extract_stack()\n"
            "                if any(f.name == "
            "'_bootstrap' for f in stack):\n"
            "                    t1_paused.set()\n"
            "                    log(('t1-paused', "
            "threading.current_thread().name))\n"
            "                    "
            "release_t1.wait(10)\n"
            "                    log(('t1-released', "
            "threading.current_thread().name))\n"
            "        return val\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    orig_init(self, target, done, "
            "outcome)\n"
            "    self._claim_lock = SelectiveLock()\n"
            "    self.__class__ = PausingWorker\n"
            "src = open('opg/native_supervisor.py')"
            ".readlines()\n"
            "launched_line = None\n"
            "for i, line in enumerate(src, 1):\n"
            "    if 'self._ident = ident' in line:\n"
            "        launched_line = i + 1\n"
            "        break\n"
            "def main_tracer(frame, event, arg):\n"
            "    if frame.f_code.co_filename"
            ".endswith('native_supervisor.py') "
            "and event == 'line' "
            "and frame.f_lineno == launched_line:\n"
            "        raise KeyboardInterrupt("
            "'start interrupted after thread "
            "create (injected)')\n"
            "    return main_tracer\n"
            "threading.Timer(1.5, "
            "release_t1.set).start()\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    with mock.patch.object("
            "os, 'fsync', fsync_log):\n"
            "        with mock.patch.object("
            "os, 'close', close_log):\n"
            "            sys.settrace(main_tracer)\n"
            "            try:\n"
            "                run()\n"
            "            finally:\n"
            "                sys.settrace(None)\n"
            "result['order'] = [list(ev) "
            "for ev in order]\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=30)
        order = result["order"]
        self.assertTrue(
            any(ev[0] == "t1-paused" for ev in order),
            "claim interleaving never staged: %r"
            % (order,))
        self.assertFalse(
            any(ev[0] == "fsync-ebadf" for ev in order),
            "fsync ran on a descriptor closed "
            "under its owner: %r" % (order,))
        first_main_close = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "close"
             and ev[1] == "MainThread"), None)
        first_fsync = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "fsync-enter"), None)
        t1_released = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "t1-released"), None)
        self.assertIsNotNone(first_fsync)
        self.assertIsNotNone(t1_released)
        self.assertTrue(
            first_main_close is None
            or t1_released < first_main_close,
            "harvest closed the duplicate before "
            "the pending claim resolved: %r"
            % (order,))
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r48_5_outcome_record_fallbacks(self):
        # r48-1/r48-3 (red-team): the fallback
        # outcome record and the terminal flag
        # stores retry past finite interrupts, so
        # one interrupt at a plain-attribute
        # store loses neither the outcome nor
        # the harvest's settle witness; the
        # outcome store's bound (8th interrupt)
        # falls back, the 7th still lands.
        import time

        from opg.native_supervisor import _FsyncWorker

        class SetdefaultKI(dict):
            def setdefault(self, key, value=None):
                raise KeyboardInterrupt(
                    "setdefault KI always (injected)")

        class FlakySetdefault(dict):
            def __init__(self, count):
                super().__init__()
                self.count = count

            def setdefault(self, key, value=None):
                if self.count > 0:
                    self.count -= 1
                    raise KeyboardInterrupt(
                        "setdefault KI (injected)")
                return super().setdefault(key, value)

        class AttrFaultWorker(_FsyncWorker):
            fault_attr = None
            fault_count = 0

            def __setattr__(self, name, value):
                if name == type(self).fault_attr \
                        and type(self).fault_count > 0 \
                        and value not in (None, False):
                    type(self).fault_count -= 1
                    raise KeyboardInterrupt(
                        "attr store KI (injected)")
                return super().__setattr__(name, value)

        class AlwaysOSErrorLock:
            def __enter__(self):
                raise OSError(
                    5, "EIO lock entry (injected)")

            def __exit__(self, *args):
                return False

        def wait_terminal(worker, timeout=5):
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if worker._owner_terminal \
                        or worker._terminal_outcome:
                    return True
                time.sleep(0.01)
            return False

        def make_worker(target, done, outcome):
            worker = AttrFaultWorker.__new__(
                AttrFaultWorker)
            _FsyncWorker.__init__(
                worker, target=target, done=done,
                outcome=outcome)
            return worker

        # Bound boundary: 7 setdefault interrupts
        # land in the dict; the 8th falls back.
        for count, in_dict in ((7, True), (8, False)):
            done = threading.Event()
            outcome = FlakySetdefault(count)

            def boom():
                raise RuntimeError("target boom")

            worker = make_worker(boom, done, outcome)
            self.assertEqual(worker.start(), "launched")
            self.assertTrue(done.wait(5))
            if in_dict:
                self.assertIsInstance(
                    outcome.get("error"), RuntimeError)
            else:
                self.assertIsInstance(
                    worker._outcome_error, RuntimeError)

        # One interrupt at the fallback store:
        # the outcome still lands.
        AttrFaultWorker.fault_attr = "_outcome_error"
        AttrFaultWorker.fault_count = 1
        done = threading.Event()
        worker = make_worker(
            boom, done, SetdefaultKI())
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(wait_terminal(worker))
        self.assertIsInstance(
            worker._outcome_error, RuntimeError)

        # One interrupt at the owner flag store:
        # both flags still land.
        AttrFaultWorker.fault_attr = "_owner_terminal"
        AttrFaultWorker.fault_count = 1
        ran = []
        done = threading.Event()
        worker = make_worker(
            lambda: ran.append(1), done, {})
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(wait_terminal(worker))
        self.assertTrue(worker._owner_terminal)
        self.assertTrue(worker._terminal_outcome)
        self.assertEqual(ran, [1])

        # One interrupt at the failed-claim flag
        # store: the terminal flag still lands.
        AttrFaultWorker.fault_attr = "_terminal_outcome"
        AttrFaultWorker.fault_count = 1
        ran = []
        done = threading.Event()
        outcome = {}
        worker = make_worker(
            lambda: ran.append(1), done, outcome)
        worker._claim_lock = AlwaysOSErrorLock()
        self.assertEqual(worker.start(), "launched")
        self.assertTrue(wait_terminal(worker))
        self.assertTrue(worker._terminal_outcome)
        self.assertEqual(ran, [])
        self.assertIsInstance(
            outcome.get("error"), OSError)

    def test_r48_6_store_fault_plain_oserror(self):
        # r48-3 (red-team): with the outcome
        # store persistently faulted, a plain
        # fsync OSError still classifies as a
        # plain failure — the store fault must
        # not replace the syscall's outcome with
        # manufactured ambiguity, and the stage
        # classifier must consult the fallback
        # record instead of detouring through an
        # empty completion holder.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "class FaultDict(dict):\n"
            "    def setdefault(self, k, v=None):\n"
            "        raise KeyboardInterrupt("
            "'setdefault KI always (injected)')\n"
            "    def __setitem__(self, k, v):\n"
            "        raise KeyboardInterrupt("
            "'setitem KI always (injected)')\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    entry = target.__defaults__[0]\n"
            "    faulted = FaultDict()\n"
            "    entry['outcome'] = faulted\n"
            "    orig_init(self, target, done, "
            "faulted)\n"
            "def fsync(fd):\n"
            "    raise OSError(5, "
            "'fsync EIO always (injected)')\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    with mock.patch.object("
            "os, 'fsync', fsync):\n"
            "        run()\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "SupervisorError")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])

    def test_r48_7_lock_recheck_persistent_fault(
            self):
        # r48-4 (red-team): a claim lock whose
        # entry interrupts on every call must
        # still let the harvest settle: the
        # claim fails closed through the plain
        # fallback, and the harvest's lock
        # re-check falls back to plain reads
        # past its bound.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "class KILock:\n"
            "    def __enter__(self):\n"
            "        raise KeyboardInterrupt("
            "'lock KI always (injected)')\n"
            "    def __exit__(self, *args):\n"
            "        return False\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    orig_init(self, target, done, "
            "outcome)\n"
            "    self._claim_lock = KILock()\n"
            "fds_before = len("
            "os.listdir('/proc/self/fd'))\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    run()\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len("
            "os.listdir('/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(
            result["raised"], "SupervisorError")
        self.assertFalse(result["durable"])
        self.assertFalse(result["proven"])
        self.assertFalse(result["unknown"])
        self.assertEqual(result["fds_before"],
                         result["fds_after"])

    def test_r49_1_forced_settle_cancels_pending_claim(
            self):
        # r49-1 (red-team): the forced witness
        # fallback settles while a bootstrap is
        # paused before its claim store (the
        # outcome read fault makes the synthetic
        # error the witness). The settle must not
        # close the duplicate under the pending
        # claim: the late claim then fsyncs a
        # descriptor number the next attempt
        # reused (EBADF, or a close of the next
        # attempt's duplicate). The close cancels
        # the claim under the claim lock first,
        # so the claiming owner is observed and
        # its fsync completes on its own
        # duplicate.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "order = []\n"
            "order_lock = threading.Lock()\n"
            "def log(ev):\n"
            "    with order_lock:\n"
            "        order.append(ev)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "def fsync_log(fd):\n"
            "    log(('fsync-enter', "
            "threading.get_ident(), fd))\n"
            "    try:\n"
            "        r = real_fsync(fd)\n"
            "    except OSError:\n"
            "        log(('fsync-ebadf', "
            "threading.get_ident(), fd))\n"
            "        raise\n"
            "    log(('fsync-ok', "
            "threading.get_ident(), fd))\n"
            "    return r\n"
            "def close_log(fd):\n"
            "    log(('close', "
            "threading.get_ident(), fd))\n"
            "    return real_close(fd)\n"
            "release_b1 = threading.Event()\n"
            "b1_paused = threading.Event()\n"
            "b1_ident = {}\n"
            "class PausingLock:\n"
            "    def __init__(self):\n"
            "        self._real = threading.Lock()\n"
            "    def __enter__(self):\n"
            "        ident = threading.get_ident()\n"
            "        self._real.__enter__()\n"
            "        if ident != "
            "threading.main_thread().ident "
            "and not b1_paused.is_set():\n"
            "            b1_ident['id'] = ident\n"
            "            b1_paused.set()\n"
            "            log(('b1-paused', ident))\n"
            "            release_b1.wait(30)\n"
            "            log(('b1-released', ident))\n"
            "        return self\n"
            "    def __exit__(self, *args):\n"
            "        return self._real.__exit__(*args)\n"
            "class FaultGetDict(dict):\n"
            "    def get(self, k, d=None):\n"
            "        raise KeyboardInterrupt("
            "'outcome get KI always (injected)')\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    entry = target.__defaults__[0]\n"
            "    faulted = FaultGetDict()\n"
            "    entry['outcome'] = faulted\n"
            "    orig_init(self, target, done, "
            "faulted)\n"
            "    self._claim_lock = PausingLock()\n"
            "threading.Timer(16, "
            "release_b1.set).start()\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    with mock.patch.object("
            "os, 'fsync', fsync_log):\n"
            "        with mock.patch.object("
            "os, 'close', close_log):\n"
            "            run()\n"
            "            release_b1.set()\n"
            "            for _ in range(100):\n"
            "                with order_lock:\n"
            "                    done_b1 = any("
            "ev[0] in ('fsync-ok', "
            "'fsync-ebadf') and ev[1] == "
            "b1_ident.get('id') for ev in order)\n"
            "                if done_b1:\n"
            "                    break\n"
            "                "
            "threading.Event().wait(0.1)\n"
            "result['order'] = [list(ev) "
            "for ev in order]\n"
            "result['b1_ident'] = "
            "b1_ident.get('id')\n"
            "result['main_ident'] = "
            "threading.main_thread().ident\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=40)
        order = result["order"]
        self.assertTrue(
            any(ev[0] == "b1-paused" for ev in order),
            "pending-claim interleaving never "
            "staged: %r" % (order,))
        self.assertFalse(
            any(ev[0] == "fsync-ebadf" for ev in order),
            "fsync ran on a descriptor closed "
            "under its pending claim: %r" % (order,))
        b1_fsync = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "fsync-ok"
             and ev[1] == result["b1_ident"]), None)
        self.assertIsNotNone(b1_fsync)
        dup_fd = order[b1_fsync][2]
        main_close = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "close"
             and ev[1] == result["main_ident"]
             and ev[2] == dup_fd), None)
        self.assertTrue(
            main_close is None or b1_fsync < main_close,
            "settle closed the duplicate before "
            "the pending claim's fsync ran: %r"
            % (order,))
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r49_2_start_bound_cancels_pending_claim(
            self):
        # r49-1 (red-team): thread creation
        # interrupted after the thread exists on
        # every re-drive exhausts the start
        # bound while the first bootstrap is
        # paused before its claim. The bound
        # settle must cancel the claim before
        # closing the duplicate, so the worker
        # starting just past the bound is
        # adopted by its owner instead of
        # fsyncing a closed, reused descriptor.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "order = []\n"
            "order_lock = threading.Lock()\n"
            "def log(ev):\n"
            "    with order_lock:\n"
            "        order.append(ev)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "def fsync_log(fd):\n"
            "    log(('fsync-enter', "
            "threading.get_ident(), fd))\n"
            "    try:\n"
            "        r = real_fsync(fd)\n"
            "    except OSError:\n"
            "        log(('fsync-ebadf', "
            "threading.get_ident(), fd))\n"
            "        raise\n"
            "    log(('fsync-ok', "
            "threading.get_ident(), fd))\n"
            "    return r\n"
            "def close_log(fd):\n"
            "    log(('close', "
            "threading.get_ident(), fd))\n"
            "    return real_close(fd)\n"
            "release_b1 = threading.Event()\n"
            "b1_paused = threading.Event()\n"
            "b1_ident = {}\n"
            "class PausingLock:\n"
            "    def __init__(self):\n"
            "        self._real = threading.Lock()\n"
            "    def __enter__(self):\n"
            "        ident = threading.get_ident()\n"
            "        self._real.__enter__()\n"
            "        if ident != "
            "threading.main_thread().ident "
            "and not b1_paused.is_set():\n"
            "            b1_ident['id'] = ident\n"
            "            b1_paused.set()\n"
            "            log(('b1-paused', ident))\n"
            "            release_b1.wait(30)\n"
            "            log(('b1-released', ident))\n"
            "        return self\n"
            "    def __exit__(self, *args):\n"
            "        return self._real.__exit__(*args)\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    orig_init(self, target, done, "
            "outcome)\n"
            "    self._claim_lock = PausingLock()\n"
            "real_start_new_thread = "
            "_thread.start_new_thread\n"
            "def create_then_ki(fn, args):\n"
            "    ident = "
            "real_start_new_thread(fn, args)\n"
            "    raise KeyboardInterrupt("
            "'start interrupted after thread "
            "create (injected)')\n"
            "threading.Timer(20, "
            "release_b1.set).start()\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    with mock.patch.object("
            "os, 'fsync', fsync_log):\n"
            "        with mock.patch.object("
            "os, 'close', close_log):\n"
            "            with mock.patch.object("
            "_thread, 'start_new_thread', "
            "create_then_ki):\n"
            "                run()\n"
            "            release_b1.set()\n"
            "            for _ in range(100):\n"
            "                with order_lock:\n"
            "                    done_b1 = any("
            "ev[0] in ('fsync-ok', "
            "'fsync-ebadf') and ev[1] == "
            "b1_ident.get('id') for ev in order)\n"
            "                if done_b1:\n"
            "                    break\n"
            "                "
            "threading.Event().wait(0.1)\n"
            "result['order'] = [list(ev) "
            "for ev in order]\n"
            "result['b1_ident'] = "
            "b1_ident.get('id')\n"
            "result['main_ident'] = "
            "threading.main_thread().ident\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=45)
        order = result["order"]
        self.assertTrue(
            any(ev[0] == "b1-paused" for ev in order),
            "pending-claim interleaving never "
            "staged: %r" % (order,))
        self.assertFalse(
            any(ev[0] == "fsync-ebadf" for ev in order),
            "late starter fsynced a descriptor "
            "closed under its pending claim: %r"
            % (order,))
        b1_fsync = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "fsync-ok"
             and ev[1] == result["b1_ident"]), None)
        self.assertIsNotNone(b1_fsync)
        dup_fd = order[b1_fsync][2]
        main_close = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "close"
             and ev[1] == result["main_ident"]
             and ev[2] == dup_fd), None)
        self.assertTrue(
            main_close is None or b1_fsync < main_close,
            "start-bound settle closed the "
            "duplicate before the late starter's "
            "fsync ran: %r" % (order,))
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r49_3_closing_cancels_pending_claim(
            self):
        # r49-1 (red-team): the first entry's
        # harvests return unresolved past their
        # outer bound (its owner-terminal read
        # faults on the main thread) while its
        # bootstrap is paused before its claim,
        # so the closing stage reaches the
        # unresolved entry with the claim still
        # pending. Closing must cancel the
        # claim before closing the duplicate,
        # never close it under the pending
        # claim for the late fsync to hit a
        # reused descriptor number. The staging
        # is deterministic (r51-3): the fault
        # is scoped to the first worker, so the
        # retry attempt settles and proves
        # durability on its own completion
        # instead of racing the publish; only
        # the first worker's lock pauses, so
        # the pending claim is the first
        # entry's regardless of thread
        # scheduling; the bootstrap pauses
        # before the claim lock, so closing
        # takes the lock, cancels, and closes;
        # the pause releases on the observed
        # close of the first duplicate, not on
        # a wall-clock timer; and the pending
        # claim is tracked by its duplicate
        # descriptor, not by thread identity,
        # which a later worker thread can
        # reuse. The earlier staging raced an
        # exact fault budget and a 20 s timer
        # against worker scheduling, and its
        # durability assertion depended on
        # retry workers completing before a
        # publish the faulted harvests no
        # longer gated.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "order = []\n"
            "order_lock = threading.Lock()\n"
            "def log(ev):\n"
            "    with order_lock:\n"
            "        order.append(ev)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "real_dup2 = os.dup2\n"
            "entry1_fd = [None]\n"
            "def dup_log(fd, slot, "
            "inheritable=True):\n"
            "    r = real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "    if entry1_fd[0] is None:\n"
            "        entry1_fd[0] = slot\n"
            "    log(('dup', "
            "threading.get_ident(), slot))\n"
            "    return r\n"
            "def fsync_log(fd):\n"
            "    log(('fsync-enter', "
            "threading.get_ident(), fd))\n"
            "    try:\n"
            "        r = real_fsync(fd)\n"
            "    except OSError:\n"
            "        log(('fsync-ebadf', "
            "threading.get_ident(), fd))\n"
            "        raise\n"
            "    log(('fsync-ok', "
            "threading.get_ident(), fd))\n"
            "    return r\n"
            "release_b1 = threading.Event()\n"
            "b1_paused = threading.Event()\n"
            "def close_log(fd):\n"
            "    log(('close', "
            "threading.get_ident(), fd))\n"
            "    r = real_close(fd)\n"
            "    if threading.get_ident() == "
            "threading.main_thread().ident "
            "and fd == entry1_fd[0]:\n"
            "        release_b1.set()\n"
            "    return r\n"
            "class PausingLock:\n"
            "    def __init__(self, wid):\n"
            "        self._real = threading.Lock()\n"
            "        self._wid = wid\n"
            "    def __enter__(self):\n"
            "        ident = threading.get_ident()\n"
            "        if self._wid == 0 and ident != "
            "threading.main_thread().ident "
            "and not b1_paused.is_set():\n"
            "            b1_paused.set()\n"
            "            log(('b1-paused', ident))\n"
            "            release_b1.wait(30)\n"
            "            log(('b1-released', ident))\n"
            "        self._real.__enter__()\n"
            "        return self\n"
            "    def __exit__(self, *args):\n"
            "        return self._real.__exit__(*args)\n"
            "workers = []\n"
            "faulted_reads = [0]\n"
            "import inspect as _inspect\n"
            "class AttrReadFaultWorker("
            "_FsyncWorker):\n"
            "    def __getattribute__(self, name):\n"
            "        if name == '_owner_terminal' "
            "and threading.get_ident() == "
            "threading.main_thread().ident "
            "and workers and self is workers[0] "
            "and _inspect.currentframe()"
            ".f_back.f_code.co_name == "
            "'_worker_terminal':\n"
            "            faulted_reads[0] += 1\n"
            "            raise KeyboardInterrupt("
            "'owner_terminal read KI "
            "(injected)')\n"
            "        return "
            "super().__getattribute__(name)\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    orig_init(self, target, done, "
            "outcome)\n"
            "    self._claim_lock = "
            "PausingLock(len(workers))\n"
            "    self.__class__ = "
            "AttrReadFaultWorker\n"
            "    workers.append(self)\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    with mock.patch.object("
            "os, 'fsync', fsync_log):\n"
            "        with mock.patch.object("
            "os, 'close', close_log):\n"
            "            with mock.patch.object("
            "os, 'dup2', dup_log):\n"
            "                run()\n"
            "                for _ in range(100):\n"
            "                    if workers and "
            "workers[0]._terminal_outcome:\n"
            "                        break\n"
            "                    "
            "threading.Event().wait(0.1)\n"
            "result['order'] = [list(ev) "
            "for ev in order]\n"
            "result['entry1_fd'] = entry1_fd[0]\n"
            "result['main_ident'] = "
            "threading.main_thread().ident\n"
            "result['faulted_reads'] = "
            "faulted_reads[0]\n"
            "result['b1_terminal'] = bool("
            "workers and "
            "workers[0]._terminal_outcome)\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=45)
        order = result["order"]
        self.assertTrue(
            any(ev[0] == "b1-paused" for ev in order),
            "pending-claim interleaving never "
            "staged: %r" % (order,))
        self.assertGreaterEqual(
            result["faulted_reads"], 200,
            "first harvest never returned "
            "unresolved past its outer bound: %r"
            % (order,))
        self.assertTrue(result["b1_terminal"])
        self.assertFalse(
            any(ev[0] == "fsync-ebadf" for ev in order),
            "closing closed a duplicate under "
            "its pending claim: %r" % (order,))
        self.assertFalse(
            any(ev[0] == "fsync-enter"
                and ev[2] == result["entry1_fd"]
                for ev in order),
            "cancelled pending claim still ran "
            "its fsync: %r" % (order,))
        b1_released = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "b1-released"), None)
        self.assertIsNotNone(b1_released)
        entry1_close = next(
            (i for i, ev in enumerate(order)
             if ev[0] == "close"
             and ev[1] == result["main_ident"]
             and ev[2] == result["entry1_fd"]),
            None)
        self.assertTrue(
            entry1_close is not None
            and entry1_close < b1_released,
            "closing never closed the duplicate "
            "before the pending claim resolved: "
            "%r" % (order,))
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r50_1_plain_cancel_mid_claim_section_unclaims(
            self):
        # r50-1 (red-team): a plain-store
        # cancellation (the failed-claim fallback,
        # whose lock entry faulted) completes while
        # a bootstrap is mid-claim-section — after
        # its cancelled check, before its claim
        # store. The cancellation's claimed
        # re-checks read the claim not yet landed
        # and it stamps a terminal outcome, so the
        # harvest re-check and the duplicate-close
        # fallback treat cancelled + unclaimed +
        # terminal as proof no claim can land. The
        # bootstrap must not then store its claim
        # and run the fsync under that proof (on a
        # duplicate the close may already have
        # closed and a later attempt reused): it
        # re-checks the cancellation after the
        # claim store, un-claims, and takes the
        # cancelled exit without running the
        # target.
        from opg.native_supervisor import _FsyncWorker
        paused = threading.Event()
        release = threading.Event()
        ran = []

        class ClaimHook:
            def __bool__(self):
                if not paused.is_set():
                    paused.set()
                    release.wait(10)
                return False

        done = threading.Event()
        outcome = {}
        worker = _FsyncWorker(
            target=lambda: ran.append(True),
            done=done, outcome=outcome)
        worker._claimed = ClaimHook()
        thread = threading.Thread(
            target=worker._bootstrap)
        thread.start()
        self.assertTrue(
            paused.wait(5),
            "bootstrap never paused mid-claim")
        # The plain-store cancellation completes:
        # cancelled stamped, outcome recorded,
        # done signaled, terminal outcome stamped.
        worker._cancelled = True
        outcome["error"] = OSError(
            5, "claim failed closed (injected)")
        done.set()
        worker._terminal_outcome = True
        release.set()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(
            ran, [],
            "target ran under a completed "
            "plain-store cancellation")
        self.assertFalse(worker._claimed)
        self.assertTrue(worker._cancelled)
        self.assertTrue(worker._terminal_outcome)
        self.assertTrue(done.is_set())

    def test_r50_2_hung_fsync_settles_bounded(self):
        # r50-2 (red-team): a worker whose fsync
        # syscall never returns produces no
        # completion, no error, and no done signal,
        # so the witness fallback never fires and
        # the harvest wait strands forever (with
        # the supervisor mutex behind it). The
        # total harvest wait is bounded: past the
        # cycle bound the attempt settles
        # fail-closed with ambiguity noted, the
        # bounded attempt sequence retries, and
        # the sync fails closed instead of
        # hanging.
        body = (
            "never = threading.Event()\n"
            "with mock.patch.object(\n"
            "        os, 'fsync',\n"
            "        lambda fd: never.wait(120)):\n"
            "    run()\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=120)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertTrue(result["unknown"])
        self.assertTrue(result["denial_unknown"])
        self.assertFalse(result["proven"])

    def test_r51_1_dead_bootstrap_settles_bounded(self):
        # r51-1 (red-team): a bootstrap that dies
        # without a terminal outcome — here a
        # persistent fault in the claim loop's
        # handler reads kills the thread before
        # any claim, cancellation, or flag lands
        # — never claims and never cancels, so a
        # harvest bound counting claimed cycles
        # only resets every cycle and strands
        # the harvest (and the supervisor mutex
        # behind it) forever. The total harvest
        # wait is bounded on every cycle: past
        # the bound the attempt settles
        # fail-closed with ambiguity noted, the
        # bounded attempt sequence retries, and
        # the sync fails closed instead of
        # hanging.
        body = (
            "from opg.native_supervisor import "
            "_FsyncWorker\n"
            "main_ident = "
            "threading.main_thread().ident\n"
            "class ClaimedReadFaultWorker("
            "_FsyncWorker):\n"
            "    def __getattribute__(self, name):\n"
            "        if name == '_claimed' and "
            "threading.get_ident() != main_ident:\n"
            "            raise KeyboardInterrupt("
            "'claimed read KI (injected)')\n"
            "        return "
            "super().__getattribute__(name)\n"
            "orig_init = _FsyncWorker.__init__\n"
            "def patched_init(self, target, done, "
            "outcome):\n"
            "    orig_init(self, target, done, "
            "outcome)\n"
            "    self.__class__ = "
            "ClaimedReadFaultWorker\n"
            "with mock.patch.object("
            "_FsyncWorker, '__init__', "
            "patched_init):\n"
            "    run()\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=120)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertTrue(result["unknown"])
        self.assertTrue(result["denial_unknown"])
        self.assertFalse(result["proven"])

    def test_r51_2_late_completion_stamp_by_coverage(
            self):
        # r51-2 (red-team): an abandoned owner's
        # late completion appends after the
        # retry's, and selecting the proof stamp
        # by append order re-dates it to the
        # older attempt's sequence and event —
        # retaining ambiguity the retry's
        # completion settles (the retry started
        # after the older ambiguity arose and
        # bound its coverage past it). The stamp
        # is the widest-coverage completion:
        # sequence, then event. Here the first
        # fsync hangs past the harvest bound
        # (its settle noting faults on the
        # sequence sample, leaving unbounded
        # ambiguity), the retry completes, and
        # the abandoned owner completes last;
        # the retry's stamp settles the
        # ambiguity instead of the late stamp
        # retaining it.
        body = (
            "class FaultDict(dict):\n"
            "    fault_armed = [False]\n"
            "    def get(self, k, default=None):\n"
            "        if k == 'mutation_seq' and "
            "FaultDict.fault_armed[0]:\n"
            "            FaultDict.fault_armed[0] "
            "= False\n"
            "            raise KeyboardInterrupt("
            "'mutation_seq sample KI "
            "(injected)')\n"
            "        return super().get(k, default)\n"
            "box = FaultDict(box)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "release1 = threading.Event()\n"
            "fsync_calls = [0]\n"
            "fd1 = [None]\n"
            "fd1_closed = threading.Event()\n"
            "call_lock = threading.Lock()\n"
            "def fsync_mock(fd):\n"
            "    with call_lock:\n"
            "        fsync_calls[0] += 1\n"
            "        n = fsync_calls[0]\n"
            "    if n == 1:\n"
            "        fd1[0] = fd\n"
            "        FaultDict.fault_armed[0] = True\n"
            "        release1.wait(60)\n"
            "    return real_fsync(fd)\n"
            "def close_mock(fd):\n"
            "    r = real_close(fd)\n"
            "    if fd == fd1[0]:\n"
            "        fd1_closed.set()\n"
            "    elif fd1[0] is not None and not "
            "release1.is_set():\n"
            "        release1.set()\n"
            "        fd1_closed.wait(10)\n"
            "    return r\n"
            "with mock.patch.object("
            "os, 'fsync', fsync_mock):\n"
            "    with mock.patch.object("
            "os, 'close', close_mock):\n"
            "        run()\n"
            "result['fsync_calls'] = fsync_calls[0]\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertEqual(result["fsync_calls"], 2)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r52_1_harvest_escape_redrives_bounded(self):
        # r52-1 (red-team): a persistent interrupt
        # escaping the harvest's own outer handler
        # — struck at the handler's counter line
        # after a fault inside the harvest wait —
        # re-enters the harvest substate with every
        # internal bound (witness, claimed, total,
        # outer) reset, so the cycle bounds never
        # accumulate and a hung fsync strands the
        # sync (and the supervisor mutex behind
        # it) forever. Stage re-drives of an
        # existing substate are bounded: past the
        # bound the attempt fails, the bounded
        # sequence classifies it, and the sync
        # fails closed instead of hanging.
        body = (
            "import linecache\n"
            "never = threading.Event()\n"
            "fired = {'worker_line': 0, "
            "'outer_line': 0}\n"
            "def on_line(code, lineno):\n"
            "    if code.co_name != "
            "'_harvest_entry':\n"
            "        return\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if text == 'worker = "
            "entry[\"worker\"]':\n"
            "        fired['worker_line'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'harvest worker line KI "
            "(injected)')\n"
            "    if text == 'outer_failures "
            "+= 1':\n"
            "        fired['outer_line'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'harvest outer handler KI "
            "(injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r52-harvest-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    with mock.patch.object(\n"
            "            os, 'fsync',\n"
            "            lambda fd: never.wait(120)):\n"
            "        run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired_outer'] = "
            "fired['outer_line']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertGreaterEqual(
            result["fired_outer"], 8)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])
        self.assertTrue(result["unknown"])
        self.assertTrue(result["denial_unknown"])
        self.assertFalse(result["proven"])

    def test_r52_2_run_escape_redrives_bounded(self):
        # r52-1 (red-team), run substate: a
        # persistent interrupt at the run phase's
        # harvest assignment re-enters the run
        # substate forever — the worker is already
        # created and started, so no progress
        # marker ever lands and the harvest is
        # never reached, however cleanly the
        # worker's fsync completes. The same
        # re-drive bound fails the attempt past
        # the bound; settling then harvests the
        # completed workers and publishes their
        # proof instead of hanging.
        body = (
            "import linecache\n"
            "fired = {'n': 0}\n"
            "def on_line(code, lineno):\n"
            "    if code.co_name != '_fsync_dir':\n"
            "        return\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if text == 'attempt_phase = "
            "\"harvest\"':\n"
            "        fired['n'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'run harvest assignment KI "
            "(injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r52-run-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired'] = fired['n']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertGreaterEqual(result["fired"], 8)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r52_3_recorder_preserves_retained_pending(
            self):
        # r52-2 (red-team): a bound-settled attempt
        # whose ambiguity sample faults leaves
        # unbounded ambiguity, and the marker
        # recording faults both at noting time and
        # at the minimal publication's re-stamp, so
        # no marker event reaches the box. The
        # publication retains the ambiguity (unknown
        # flags standing, classification pending
        # stamped) beside the abandoned owner's
        # late completion, but the recorder —
        # whose only unbounded evidence was the
        # absent marker — overwrote the pending
        # flag with False, splitting the ambiguity
        # readers (pending resolved, unknown
        # standing). Retained unknown for the
        # synced directory keeps the classification
        # pending beside the recorded proof.
        body = (
            "import inspect\n"
            "class FaultDict(dict):\n"
            "    sample_armed = [False]\n"
            "    def get(self, k, default=None):\n"
            "        if k == 'mutation_seq' and "
            "FaultDict.sample_armed[0]:\n"
            "            FaultDict.sample_armed[0] "
            "= False\n"
            "            raise KeyboardInterrupt("
            "'mutation_seq sample KI "
            "(injected)')\n"
            "        return super().get(k, default)\n"
            "    def __setitem__(self, k, v):\n"
            "        if k == "
            "'fsync_event_counter':\n"
            "            for frame in "
            "inspect.stack():\n"
            "                if frame.function == "
            "'_record_unbounded_marker':\n"
            "                    raise "
            "KeyboardInterrupt('marker alloc KI "
            "(injected)')\n"
            "        return super().__setitem__(k, v)\n"
            "box = FaultDict(box)\n"
            "real_fsync = os.fsync\n"
            "real_close = os.close\n"
            "release1 = threading.Event()\n"
            "fd1_closed = threading.Event()\n"
            "fsync_calls = [0]\n"
            "fd1 = [None]\n"
            "call_lock = threading.Lock()\n"
            "def fsync_mock(fd):\n"
            "    with call_lock:\n"
            "        fsync_calls[0] += 1\n"
            "        n = fsync_calls[0]\n"
            "    if n == 1:\n"
            "        fd1[0] = fd\n"
            "        FaultDict.sample_armed[0] "
            "= True\n"
            "        release1.wait(60)\n"
            "        return real_fsync(fd)\n"
            "    if n == 2:\n"
            "        release1.set()\n"
            "        fd1_closed.wait(10)\n"
            "    raise OSError(5, 'retry fsync EIO "
            "(injected)')\n"
            "def close_mock(fd):\n"
            "    r = real_close(fd)\n"
            "    if fd == fd1[0]:\n"
            "        fd1_closed.set()\n"
            "    return r\n"
            "with mock.patch.object("
            "os, 'fsync', fsync_mock):\n"
            "    with mock.patch.object("
            "os, 'close', close_mock):\n"
            "        run()\n"
            "result['fsync_calls'] = fsync_calls[0]\n"
            "result['pending'] = bool(sink.get("
            "'denial_classification_pending'))\n"
            "result['unresolved'] = bool("
            "NativeSupervisor"
            "._classification_unresolved(sink))\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=90)
        self.assertEqual(result["fsync_calls"], 3)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertTrue(result["unknown"])
        self.assertTrue(result["denial_unknown"])
        self.assertTrue(result["pending"])
        self.assertTrue(result["unresolved"])
        self.assertTrue(result["proven"])

    def test_r54_1_classify_advance_resets_redrive(
            self):
        # r54-1 (red-team): the re-drive count is
        # keyed to the (attempt, substate) it
        # re-drives. The classify advance — unlike
        # the handler advances — did not reset it,
        # so seven finite run escapes spent by an
        # EIO attempt carried into the next attempt
        # and its first finite escape exhausted it
        # before its completed worker was ever
        # harvested. Keyed counting lets the
        # healthy attempt harvest and classify its
        # completion; only the confirming attempt
        # remains.
        body = (
            "import linecache\n"
            "real_fsync = os.fsync\n"
            "fsync_calls = [0]\n"
            "lock = threading.Lock()\n"
            "def fsync_mock(fd):\n"
            "    with lock:\n"
            "        fsync_calls[0] += 1\n"
            "        n = fsync_calls[0]\n"
            "    if n == 1:\n"
            "        raise OSError(5, 'attempt0 "
            "fsync EIO (injected)')\n"
            "    return real_fsync(fd)\n"
            "fired = {'n': 0}\n"
            "state = {'harvested': False, "
            "'budget': 7}\n"
            "harvest_calls = {'n': 0}\n"
            "def on_line(code, lineno):\n"
            "    if code.co_name != '_fsync_dir':\n"
            "        return\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if text == '_harvest_entry(entry)' "
            "and not state['harvested']:\n"
            "        state['harvested'] = True\n"
            "        state['budget'] = "
            "fired['n'] + 1\n"
            "    if text == '_harvest_entry(entry)':\n"
            "        harvest_calls['n'] += 1\n"
            "    if text == 'attempt_phase = "
            "\"harvest\"':\n"
            "        if fired['n'] < "
            "state['budget']:\n"
            "            fired['n'] += 1\n"
            "            raise KeyboardInterrupt(\n"
            "                'run harvest "
            "assignment KI (injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r54-classify-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    with mock.patch.object(\n"
            "            os, 'fsync', fsync_mock):\n"
            "        run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired'] = fired['n']\n"
            "result['fsync_calls'] = fsync_calls[0]\n"
            "result['harvest_calls'] = "
            "harvest_calls['n']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertEqual(result["fired"], 8)
        self.assertEqual(result["fsync_calls"], 3)
        self.assertEqual(result["harvest_calls"], 3)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r54_2_substate_transition_resets_redrive(
            self):
        # r54-1 (red-team), substate scope: seven
        # finite run escapes followed by seven
        # finite harvest escapes in one attempt
        # exhausted the attempt on the harvest's
        # first escape, because the run's escapes
        # consumed the harvest's budget even though
        # they reset none of the harvest's internal
        # counters. Keyed per substate, the harvest
        # recovers inside the attempt and only the
        # confirming attempt follows.
        body = (
            "import linecache\n"
            "real_fsync = os.fsync\n"
            "fsync_calls = [0]\n"
            "lock = threading.Lock()\n"
            "def fsync_mock(fd):\n"
            "    with lock:\n"
            "        fsync_calls[0] += 1\n"
            "    return real_fsync(fd)\n"
            "fired = {'run': 0, 'worker': 0, "
            "'outer': 0}\n"
            "def on_line(code, lineno):\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if code.co_name == '_fsync_dir' "
            "and text == 'attempt_phase = "
            "\"harvest\"':\n"
            "        if fired['run'] < 7:\n"
            "            fired['run'] += 1\n"
            "            raise KeyboardInterrupt(\n"
            "                'run harvest "
            "assignment KI (injected)')\n"
            "    if code.co_name == "
            "'_harvest_entry':\n"
            "        if text == 'worker = "
            "entry[\"worker\"]':\n"
            "            if fired['worker'] < 7:\n"
            "                fired['worker'] += 1\n"
            "                raise "
            "KeyboardInterrupt(\n"
            "                    'harvest worker "
            "line KI (injected)')\n"
            "        if text == 'outer_failures "
            "+= 1':\n"
            "            if fired['outer'] < 7:\n"
            "                fired['outer'] += 1\n"
            "                raise "
            "KeyboardInterrupt(\n"
            "                    'harvest outer "
            "handler KI (injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r54-substate-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    with mock.patch.object(\n"
            "            os, 'fsync', fsync_mock):\n"
            "        run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired_run'] = fired['run']\n"
            "result['fired_worker'] = "
            "fired['worker']\n"
            "result['fsync_calls'] = fsync_calls[0]\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertEqual(result["fired_run"], 7)
        self.assertEqual(result["fired_worker"], 7)
        self.assertEqual(result["fsync_calls"], 2)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r54_3_finite_escapes_under_bound_recover(
            self):
        # r54-1 boundary guard: seven finite
        # escapes in one substate — one under the
        # bound — still re-drive and recover
        # inside the attempt; the keying must not
        # fail a healthy attempt early. The eighth
        # escape would fail the attempt into the
        # bounded sequence (r52-1/r52-2).
        body = (
            "import linecache\n"
            "fired = {'n': 0}\n"
            "harvest_calls = {'n': 0}\n"
            "def on_line(code, lineno):\n"
            "    if code.co_name != '_fsync_dir':\n"
            "        return\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if text == 'attempt_phase = "
            "\"harvest\"' and fired['n'] < 7:\n"
            "        fired['n'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'run harvest assignment "
            "KI (injected)')\n"
            "    if text == '_harvest_entry(entry)':\n"
            "        harvest_calls['n'] += 1\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r54-boundary-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired'] = fired['n']\n"
            "result['harvest_calls'] = "
            "harvest_calls['n']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertEqual(result["fired"], 7)
        self.assertEqual(result["harvest_calls"], 2)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r54_4_bookkeeping_fault_stays_bounded(
            self):
        # r54-1 bookkeeping guard: an interrupt
        # struck at the re-drive keying itself —
        # inside the stage handler — cannot skip
        # or double-count the bound into a loop:
        # the handler's own raise leaves the stage
        # loop for the bounded safety net, which
        # harvests the completed worker and
        # publishes its proof while the interrupt
        # propagates.
        body = (
            "import linecache\n"
            "fired = {'escape': 0, 'book': 0}\n"
            "def on_line(code, lineno):\n"
            "    if code.co_name != '_fsync_dir':\n"
            "        return\n"
            "    text = linecache.getline(\n"
            "        code.co_filename, "
            "lineno).strip()\n"
            "    if text == 'attempt_phase = "
            "\"harvest\"' and fired['escape'] < 3:\n"
            "        fired['escape'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'run harvest assignment "
            "KI (injected)')\n"
            "    if text == 'redrive_current = (' "
            "and fired['book'] < 1:\n"
            "        fired['book'] += 1\n"
            "        raise KeyboardInterrupt(\n"
            "            'redrive keying KI "
            "(injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r54-bookkeeping-probe')\n"
            "mon.register_callback(\n"
            "    3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired_escape'] = "
            "fired['escape']\n"
            "result['fired_book'] = fired['book']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertEqual(result["fired_escape"], 1)
        self.assertEqual(result["fired_book"], 1)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertFalse(result["unknown"])
        self.assertFalse(result["denial_unknown"])
        self.assertTrue(result["proven"])

    def test_r55_1_setup_reclaim_closes_no_rival_fd(
            self):
        # r55-1 (red-team round 11): the setup open
        # succeeds but an interrupt preempts its
        # registration, while a concurrent holder
        # opens the same directory and a flock
        # descriptor inside the snapshot window.
        # The reclaim must close only this call's
        # leaked descriptor: closing the rival
        # directory descriptor wedges its sync, and
        # closing the flock descriptor silently
        # releases a flock its holder believes held.
        body = (
            "import fcntl\n"
            "real_open = os.open\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def open_mock(path, flags, mode=0o777, "
            "*, dir_fd=None):\n"
            "    if not state['fired'] "
            "and dir_fd is None "
            "and str(path) == parent "
            "and flags & os.O_DIRECTORY:\n"
            "        state['fired'] = True\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        rival['lock_fd'] = real_open("
            "os.path.join(parent, 'native.lock'), "
            "os.O_CREAT | os.O_RDWR, 0o600)\n"
            "        fcntl.flock(rival['lock_fd'], "
            "fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "        own = real_open(path, flags, "
            "mode)\n"
            "        rival['own'] = own\n"
            "        raise KeyboardInterrupt("
            "'setup open return preempted "
            "(injected)')\n"
            "    if dir_fd is not None:\n"
            "        return real_open(path, flags, "
            "mode, dir_fd=dir_fd)\n"
            "    return real_open(path, flags, mode)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "fds_before = len(os.listdir("
            "'/proc/self/fd'))\n"
            "with mock.patch.object(os, 'open', "
            "open_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_dir_alive'] = alive("
            "rival['dir_fd'])\n"
            "result['rival_lock_alive'] = alive("
            "rival['lock_fd'])\n"
            "result['own_alive'] = alive("
            "rival['own'])\n"
            "probe_fd = real_open(os.path.join("
            "parent, 'native.lock'), os.O_RDWR)\n"
            "try:\n"
            "    fcntl.flock(probe_fd, "
            "fcntl.LOCK_EX | fcntl.LOCK_NB)\n"
            "    result['flock_held'] = False\n"
            "except BlockingIOError:\n"
            "    result['flock_held'] = True\n"
            "os.close(probe_fd)\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len(os.listdir("
            "'/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["rival_dir_alive"])
        self.assertTrue(result["rival_lock_alive"])
        self.assertTrue(result["flock_held"])
        # No scan claim is made (r62-5): a
        # snapshot diff cannot prove the
        # leaked descriptor is this call's
        # against an ordinary open outside
        # the lock, so it leaks bounded
        # beside the two rival descriptors
        # instead of risking a foreign close.
        self.assertTrue(result["own_alive"])
        self.assertEqual(
            result["fds_after"],
            result["fds_before"] + 3)

    def test_r55_1_dup_adoption_closes_no_rival_fd(
            self):
        # r55-1 (red-team round 11): the dup
        # succeeds but an interrupt preempts its
        # registration, while a concurrent pin
        # opens the same directory inside the
        # snapshot window. Adoption must re-derive
        # this entry's duplicate by its
        # open-description sentinel, never adopt
        # or close the rival pin descriptor: the
        # sync still proves durable and the rival
        # descriptor survives.
        body = (
            "real_dup2 = os.dup2\n"
            "real_open = os.open\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def dup(fd, slot, inheritable=True):\n"
            "    if not state['fired']:\n"
            "        state['fired'] = True\n"
            "        real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "        rival['own'] = slot\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        raise KeyboardInterrupt("
            "'dup return preempted (injected)')\n"
            "    return real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "fds_before = len(os.listdir("
            "'/proc/self/fd'))\n"
            "with mock.patch.object(os, 'dup2', dup):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_dir_alive'] = alive("
            "rival['dir_fd'])\n"
            "result['fds_before'] = fds_before\n"
            "result['fds_after'] = len(os.listdir("
            "'/proc/self/fd'))\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])
        self.assertTrue(result["rival_dir_alive"])
        # The rival descriptor is the only
        # addition: the adopted duplicate was
        # closed by its worker exactly once.
        self.assertEqual(
            result["fds_after"],
            result["fds_before"] + 1)

    def test_r55_2_pin_release_entry_interrupt_leaks_no_pin(
            self):
        # r55-2 (red-team round 11): an interrupt
        # delivered as a pin release is entered —
        # before its body can run — must not strand
        # the pin: the bounded release retries
        # until the release lands, then propagates
        # the interrupt. Repeated release-entry
        # faults leave the pin stack empty and the
        # descriptor count unchanged, so no stale
        # pin governs a later sync and no
        # descriptor leaks accumulate.
        from pathlib import Path

        path = Path(self.state_path)
        real_release = NativeSupervisor._release_pin
        fds_before = len(os.listdir("/proc/self/fd"))
        for _round in range(3):
            fired = {"count": 0}

            def release(pin, pins_before):
                fired["count"] += 1
                if fired["count"] == 1:
                    raise KeyboardInterrupt(
                        "release entry preempted "
                        "(injected)")
                return real_release(pin, pins_before)

            with mock.patch.object(
                    NativeSupervisor, "_release_pin",
                    classmethod(
                        lambda cls, p, b: release(p, b))):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._write_json_atomic(
                        path, {"schema": "x",
                               "attempt": "a"})
            self.assertGreaterEqual(fired["count"], 2)
            stack = getattr(
                NativeSupervisor._pinned_dir_local,
                "stack", [])
            self.assertEqual(stack, [])
        self.assertEqual(
            len(os.listdir("/proc/self/fd")), fds_before)

    def test_r56_1_reclaim_close_retry_closes_no_rival(
            self):
        # r56-1 (red-team round 12): the reclaim
        # close lands but an interrupt preempts
        # its success registering, and a rival
        # reuses the descriptor number before the
        # bounded retry. The retry must verify
        # the number still names the owned
        # description before closing again:
        # closing the rival's descriptor wedges
        # its holder.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def open_mock(path, flags, mode=0o777, "
            "*, dir_fd=None):\n"
            "    if not state.get('opened') "
            "and dir_fd is None "
            "and str(path) == parent "
            "and flags & os.O_DIRECTORY:\n"
            "        state['opened'] = True\n"
            "        own = real_open(path, flags, "
            "mode)\n"
            "        rival['own'] = own\n"
            "        raise KeyboardInterrupt("
            "'setup open return preempted "
            "(injected)')\n"
            "    if dir_fd is not None:\n"
            "        return real_open(path, flags, "
            "mode, dir_fd=dir_fd)\n"
            "    return real_open(path, flags, mode)\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        raise KeyboardInterrupt("
            "'reclaim close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'open', "
            "open_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['own_alive'] = alive("
            "rival['own'])\n")
        result = self._run_fsync_probe_subprocess(body)
        # No reclaim close is attempted on
        # the unproven descriptor (r62-5):
        # it leaks bounded, and no rival
        # reuse window ever opens. The
        # verified-retry discipline this
        # test exercised now guards the
        # drain and entry closes (r56-3,
        # r62-3).
        self.assertFalse(result["fired"])
        self.assertTrue(result["own_alive"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")

    def test_r56_2_stamp_fault_restores_pin_offset(
            self):
        # r56-2 (red-team round 12): the sentinel
        # stamp lands on the caller's pin but an
        # interrupt preempts its registration, so
        # the entry proceeds sentinel-less. The
        # stamped offset must still be restored
        # once the entry is terminal: leaving it
        # pollutes the pin's file position for
        # every later user of that pin.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'fired': False}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if not state['fired'] "
            "and fd == pin_fd and offset > 0 "
            "and whence == os.SEEK_SET:\n"
            "        state['fired'] = True\n"
            "        real_lseek(fd, offset, whence)\n"
            "        raise KeyboardInterrupt("
            "'sentinel stamp return preempted "
            "(injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["durable"])
        self.assertEqual(result["pin_offset"], 0)

    def test_r56_3_entry_close_retry_closes_no_rival(
            self):
        # r56-3 (red-team round 12): the entry
        # duplicate's close lands but an
        # interrupt preempts fd_closed marking,
        # and a rival reuses the number before
        # the retry. The retry must verify the
        # number still names the duplicate's
        # description: an unverified retry closes
        # the rival's descriptor.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "real_dup2 = os.dup2\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    own = real_dup2(fd, slot, inheritable=inheritable)\n"
            "    if 'own' not in rival:\n"
            "        rival['own'] = slot\n"
            "    return own\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        raise KeyboardInterrupt("
            "'entry close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_reused'] = ("
            "rival.get('dir_fd') == rival.get('own'))\n"
            "result['rival_alive'] = alive("
            "rival['dir_fd'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["rival_reused"])
        self.assertTrue(result["rival_alive"])
        self.assertTrue(result["durable"])

    def test_r56_4_release_retry_closes_no_rival(
            self):
        # r56-4 (red-team round 12): a pin
        # release unpins and closes, then an
        # interrupt makes the bounded release
        # retry the whole release. The retry
        # must not close the pin's descriptor
        # number again: a rival may have reused
        # it in between.
        from pathlib import Path

        path = Path(self.state_path)
        parent = os.path.dirname(self.state_path)
        real_unpin = NativeSupervisor._unpin_dir
        rival = {}
        state = {"fired": False}

        def unpin(entry):
            real_unpin(entry)
            if not state["fired"]:
                state["fired"] = True
                rival["fd"] = os.open(
                    parent,
                    os.O_RDONLY | os.O_DIRECTORY)
                rival["reused"] = (
                    rival["fd"] == entry["fd"])
                raise KeyboardInterrupt(
                    "release retry preempted "
                    "(injected)")

        with mock.patch.object(
                NativeSupervisor, "_unpin_dir",
                classmethod(
                    lambda cls, e: unpin(e))):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._write_json_atomic(
                    path, {"schema": "x",
                           "attempt": "a"})
        self.assertTrue(state["fired"])
        self.assertTrue(rival["reused"])
        try:
            os.fstat(rival["fd"])
        except OSError:
            self.fail("release retry closed the "
                      "rival descriptor")
        os.close(rival["fd"])
        stack = getattr(
            NativeSupervisor._pinned_dir_local,
            "stack", [])
        self.assertEqual(stack, [])

    def test_r56_4_unpin_removal_fault_keeps_pin_live(
            self):
        # r56-4 (red-team round 12): persistent
        # interrupts at the pin stack removal
        # must not leave the entry stranded on
        # the stack with its descriptor closed —
        # a later sync would adopt the closed
        # number after reuse. Either the entry
        # leaves the stack with its descriptor
        # closed exactly once, or it stays with
        # the descriptor still open.
        from pathlib import Path

        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        stack = NativeSupervisor._pinned_dir_local.stack
        real_stack = stack

        class FaultyStack(list):
            faults = 8

            def __getitem__(self, index):
                if FaultyStack.faults > 0:
                    FaultyStack.faults -= 1
                    raise KeyboardInterrupt(
                        "stack removal preempted "
                        "(injected)")
                return super().__getitem__(index)

        faulty = FaultyStack(real_stack)
        NativeSupervisor._pinned_dir_local.stack = faulty
        try:
            try:
                NativeSupervisor._release_pin_bounded(
                    pin, [])
            except KeyboardInterrupt:
                pass
            on_stack = any(
                entry is pin for entry in faulty)
            try:
                os.fstat(pin["fd"])
                fd_open = True
            except OSError:
                fd_open = False
            self.assertEqual(on_stack, fd_open)
            if fd_open:
                NativeSupervisor._unpin_dir(pin)
        finally:
            NativeSupervisor._pinned_dir_local.stack = \
                real_stack
            real_stack[:] = [
                entry for entry in real_stack
                if entry is not pin]

    def test_r56_5_dir_close_retry_closes_no_rival(
            self):
        # r56-5 (red-team round 12): the setup
        # directory descriptor's close lands but
        # an interrupt preempts dir_fd_closed
        # marking, and a rival reuses the number
        # before the retry. The retry must verify
        # the number still names the owned
        # description before closing again.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def open_mock(path, flags, mode=0o777, "
            "*, dir_fd=None):\n"
            "    fd = real_open(path, flags, mode, "
            "dir_fd=dir_fd) if dir_fd is not None "
            "else real_open(path, flags, mode)\n"
            "    if dir_fd is None "
            "and str(path) == parent "
            "and flags & os.O_DIRECTORY "
            "and 'own' not in rival:\n"
            "        rival['own'] = fd\n"
            "    return fd\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        raise KeyboardInterrupt("
            "'dir close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'open', "
            "open_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_reused'] = ("
            "rival.get('dir_fd') == rival.get('own'))\n"
            "result['rival_alive'] = alive("
            "rival['dir_fd'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["rival_reused"])
        self.assertTrue(result["rival_alive"])
        self.assertTrue(result["durable"])

    def test_r57_1_entry_close_same_tuple_rival(
            self):
        # r57-1 (red-team round 13): the r56 tuple
        # verification cannot tell two independent
        # opens of one directory apart when flags
        # and offset match — exactly a rival pin
        # or setup open. The duplicate's close
        # lands, a same-tuple rival reuses the
        # number, and the retry must still not
        # close it: verification is by kcmp
        # against a guard duplicate.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "real_dup2 = os.dup2\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    own = real_dup2(fd, slot, inheritable=inheritable)\n"
            "    if 'own' not in rival:\n"
            "        rival['own'] = slot\n"
            "    return own\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_NONBLOCK | os.O_DIRECTORY "
            "| os.O_CLOEXEC)\n"
            "        raise KeyboardInterrupt("
            "'entry close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_reused'] = ("
            "rival.get('dir_fd') == rival.get('own'))\n"
            "result['rival_alive'] = alive("
            "rival['dir_fd'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["rival_reused"])
        self.assertTrue(result["rival_alive"])
        self.assertTrue(result["durable"])

    def test_r57_2_dir_close_same_tuple_rival(
            self):
        # r57-1 (red-team round 13): the setup
        # directory close lands and a same-tuple
        # rival (supervisor flags, offset 0)
        # reuses the number before the retry.
        # Tuple verification alone would retry
        # into the rival; the kcmp guard must
        # stop the retry.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def open_mock(path, flags, mode=0o777, "
            "*, dir_fd=None):\n"
            "    fd = real_open(path, flags, mode, "
            "dir_fd=dir_fd) if dir_fd is not None "
            "else real_open(path, flags, mode)\n"
            "    if dir_fd is None "
            "and str(path) == parent "
            "and flags & os.O_DIRECTORY "
            "and 'own' not in rival:\n"
            "        rival['own'] = fd\n"
            "    return fd\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_NONBLOCK | os.O_DIRECTORY "
            "| os.O_CLOEXEC)\n"
            "        raise KeyboardInterrupt("
            "'dir close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'open', "
            "open_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['rival_reused'] = ("
            "rival.get('dir_fd') == rival.get('own'))\n"
            "result['rival_alive'] = alive("
            "rival['dir_fd'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["rival_reused"])
        self.assertTrue(result["rival_alive"])
        self.assertTrue(result["durable"])

    def test_r57_3_reclaim_close_same_tuple_rival(
            self):
        # r57-1 (red-team round 13): the reclaim
        # close of a leaked setup descriptor
        # lands and a same-tuple rival reuses
        # the number; the verified retry must
        # leave the rival open.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "def open_mock(path, flags, mode=0o777, "
            "*, dir_fd=None):\n"
            "    if not state.get('opened') "
            "and dir_fd is None "
            "and str(path) == parent "
            "and flags & os.O_DIRECTORY:\n"
            "        state['opened'] = True\n"
            "        own = real_open(path, flags, "
            "mode)\n"
            "        rival['own'] = own\n"
            "        raise KeyboardInterrupt("
            "'setup open return preempted "
            "(injected)')\n"
            "    if dir_fd is not None:\n"
            "        return real_open(path, flags, "
            "mode, dir_fd=dir_fd)\n"
            "    return real_open(path, flags, mode)\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_NONBLOCK | os.O_DIRECTORY "
            "| os.O_CLOEXEC)\n"
            "        raise KeyboardInterrupt("
            "'reclaim close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'open', "
            "open_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['own_alive'] = alive("
            "rival['own'])\n")
        result = self._run_fsync_probe_subprocess(body)
        # No reclaim close is attempted on
        # the unproven descriptor (r62-5):
        # the same-tuple rival window never
        # opens because the leaked
        # descriptor is never closed on
        # scan evidence.
        self.assertFalse(result["fired"])
        self.assertTrue(result["own_alive"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")

    def test_r57_4_verification_fault_closes_no_rival(
            self):
        # r57-2 (red-team round 13): the close
        # lands, a rival reuses the number, and
        # the verification fstat itself faults.
        # The faulted verification proves
        # nothing: the retry must re-verify
        # (bounded) or leak, never close blind
        # into the rival.
        body = (
            "real_open = os.open\n"
            "real_close = os.close\n"
            "real_dup2 = os.dup2\n"
            "real_fstat = os.fstat\n"
            "rival = {}\n"
            "state = {'fired': False, "
            "'verify_faulted': False}\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    own = real_dup2(fd, slot, inheritable=inheritable)\n"
            "    if 'own' not in rival:\n"
            "        rival['own'] = slot\n"
            "    return own\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_close(fd)\n"
            "        rival['dir_fd'] = real_open("
            "parent, os.O_RDONLY "
            "| os.O_DIRECTORY)\n"
            "        raise KeyboardInterrupt("
            "'entry close return preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def fstat_mock(fd):\n"
            "    if state['fired'] "
            "and not state['verify_faulted'] "
            "and fd == rival.get('own'):\n"
            "        state['verify_faulted'] = True\n"
            "        raise KeyboardInterrupt("
            "'verification fstat preempted "
            "(injected)')\n"
            "    return real_fstat(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        real_fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'close', close_mock), "
            "mock.patch.object("
            "os, 'fstat', fstat_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['verify_faulted'] = "
            "state['verify_faulted']\n"
            "result['rival_reused'] = ("
            "rival.get('dir_fd') == rival.get('own'))\n"
            "result['rival_alive'] = alive("
            "rival['dir_fd'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertTrue(result["verify_faulted"])
        self.assertTrue(result["rival_reused"])
        self.assertTrue(result["rival_alive"])
        self.assertTrue(result["durable"])

    def test_r57_5_offset_move_close_still_lands(
            self):
        # r57-1 (red-team round 13): the close is
        # preempted before landing while the
        # shared description's offset moves (a
        # stamp or restore on the same
        # description). Tuple verification reads
        # the moved offset as a different
        # description and leaks the duplicate;
        # kcmp verification is offset-blind and
        # the retry lands the close.
        body = (
            "real_close = os.close\n"
            "real_dup2 = os.dup2\n"
            "real_lseek = os.lseek\n"
            "rival = {}\n"
            "state = {'fired': False}\n"
            "fds_before = len(os.listdir("
            "'/proc/self/fd'))\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    own = real_dup2(fd, slot, inheritable=inheritable)\n"
            "    if 'own' not in rival:\n"
            "        rival['own'] = slot\n"
            "        rival['src'] = fd\n"
            "    return own\n"
            "def close_mock(fd):\n"
            "    if not state['fired'] "
            "and rival.get('own') == fd:\n"
            "        state['fired'] = True\n"
            "        real_lseek(rival['src'], 4096, "
            "os.SEEK_SET)\n"
            "        raise KeyboardInterrupt("
            "'close preempted before landing "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "def alive(fd):\n"
            "    try:\n"
            "        os.fstat(fd)\n"
            "        return True\n"
            "    except OSError:\n"
            "        return False\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['dup_still_open'] = alive("
            "rival['own'])\n"
            "result['fds_delta'] = len(os.listdir("
            "'/proc/self/fd')) - fds_before\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertFalse(result["dup_still_open"])
        self.assertEqual(result["fds_delta"], 0)
        self.assertTrue(result["durable"])

    def test_r57_6_unpin_close_fault_leaks_no_fd(
            self):
        # r57-5 (red-team round 13): the unpin
        # close was single-shot — an interrupt
        # preempting it before landing stranded
        # the pin descriptor open with its entry
        # already off the stack, leaking one
        # descriptor per faulted release with no
        # reclaim path left. The verified close
        # retries past the fault and lands.
        from pathlib import Path

        parent = os.path.dirname(self.state_path)
        real_close = os.close
        fds_before = len(os.listdir("/proc/self/fd"))
        for _cycle in range(3):
            pin = NativeSupervisor._pin_dir(parent)
            pin_fd = pin["fd"]
            state = {"fired": False}

            def close_mock(fd, _pf=pin_fd, _s=state):
                if not _s["fired"] and fd == _pf:
                    _s["fired"] = True
                    raise KeyboardInterrupt(
                        "unpin close preempted "
                        "(injected)")
                return real_close(fd)

            with mock.patch.object(
                    os, "close", close_mock):
                NativeSupervisor._release_pin_bounded(
                    pin, [])
            self.assertTrue(state["fired"])
            with self.assertRaises(OSError):
                os.fstat(pin_fd)
        stack = getattr(
            NativeSupervisor._pinned_dir_local,
            "stack", [])
        self.assertEqual(stack, [])
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before)

    def test_r57_7_faulting_orphan_strands_no_other(
            self):
        # r57-6 (red-team round 13): one orphan's
        # faulting unpin aborted the release's
        # orphan loop, stranding every later
        # orphan across all bounded retries.
        # Each unpin is isolated: the remaining
        # orphans are still reclaimed in the
        # same pass, and the noted interrupt
        # propagates afterwards.
        parent = os.path.dirname(self.state_path)
        pin_a = NativeSupervisor._pin_dir(parent)
        pin_b = NativeSupervisor._pin_dir(parent)
        pin_c = NativeSupervisor._pin_dir(parent)
        real_unpin = NativeSupervisor._unpin_dir

        def unpin_mock(entry):
            if entry is pin_b:
                raise KeyboardInterrupt(
                    "orphan removal fault (injected)")
            return real_unpin(entry)

        try:
            with mock.patch.object(
                    NativeSupervisor, "_unpin_dir",
                    classmethod(
                        lambda cls, e: unpin_mock(e))):
                with self.assertRaises(
                        KeyboardInterrupt):
                    NativeSupervisor \
                        ._release_pin_bounded(
                            pin_c, [])
            stack = getattr(
                NativeSupervisor._pinned_dir_local,
                "stack", [])
            self.assertFalse(
                any(e is pin_a for e in stack))
            self.assertTrue(
                any(e is pin_b for e in stack))
            self.assertFalse(
                any(e is pin_c for e in stack))
            with self.assertRaises(OSError):
                os.fstat(pin_a["fd"])
            os.fstat(pin_b["fd"])
            with self.assertRaises(OSError):
                os.fstat(pin_c["fd"])
        finally:
            for pin in (pin_a, pin_b, pin_c):
                try:
                    real_unpin(pin)
                except BaseException:
                    pass

    def test_r57_8_restore_bound_tolerates_five_faults(
            self):
        # r57-4 (red-team round 13): the offset
        # restore retried only three times; a
        # five-fault burst stranded the sentinel
        # offset on the caller's pin, and the
        # next stamp saved the sentinel itself
        # as the offset to restore, making the
        # pollution permanent. The bound now
        # matches every other cleanup bound.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'stamp_done': False, "
            "'restore_faults': 0}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['stamp_done']:\n"
            "        state['stamp_done'] = True\n"
            "        return real_lseek(fd, offset, "
            "whence)\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0 "
            "and state['stamp_done'] "
            "and state['restore_faults'] < 5:\n"
            "        state['restore_faults'] += 1\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['restore_faults'] = "
            "state['restore_faults']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["restore_faults"], 5)
        self.assertEqual(result["pin_offset"], 0)
        self.assertTrue(result["durable"])

    def test_r57_9_restore_interrupt_is_noted(
            self):
        # r57-4 (red-team round 13): a restore
        # interrupt was swallowed silently, so
        # the attempt reported clean evidence
        # for a call its caller cancelled. The
        # interrupt is now noted as an attempt
        # interrupt and propagates, while the
        # retried restore still lands.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'stamp_done': False, "
            "'fired': False}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['stamp_done']:\n"
            "        state['stamp_done'] = True\n"
            "        return real_lseek(fd, offset, "
            "whence)\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0 "
            "and state['stamp_done'] "
            "and not state['fired']:\n"
            "        state['fired'] = True\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(result["pin_offset"], 0)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])

    def test_r57_10_pin_failure_close_fault_leaks_no_fd(
            self):
        # r57-5 (red-team round 13): the pin
        # acquisition failure path closed the
        # just-opened descriptor single-shot; a
        # close preempted before landing leaked
        # it with no entry left to reclaim it.
        # The verified close retries and lands.
        parent = os.path.dirname(self.state_path)
        real_open = os.open
        real_close = os.close
        opened = {}
        state = {"fired": False}

        def open_mock(path, flags, mode=0o777, *,
                      dir_fd=None):
            fd = real_open(path, flags, mode,
                           dir_fd=dir_fd) \
                if dir_fd is not None else \
                real_open(path, flags, mode)
            if dir_fd is None \
                    and str(path) == parent \
                    and flags & os.O_DIRECTORY:
                opened["fd"] = fd
            return fd

        def close_mock(fd):
            if not state["fired"] \
                    and opened.get("fd") == fd:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "pin failure close preempted "
                    "(injected)")
            return real_close(fd)

        stack = getattr(
            NativeSupervisor._pinned_dir_local,
            "stack", None)
        real_stack = stack if stack is not None else []
        NativeSupervisor._pinned_dir_local.stack = \
            real_stack

        class FaultyStack(list):
            def append(self, item):
                raise KeyboardInterrupt(
                    "pin registration preempted "
                    "(injected)")

        faulty = FaultyStack(real_stack)
        NativeSupervisor._pinned_dir_local.stack = faulty
        try:
            with mock.patch.object(
                    os, "open", open_mock), \
                    mock.patch.object(
                        os, "close", close_mock):
                with self.assertRaises(
                        KeyboardInterrupt):
                    NativeSupervisor._pin_dir(parent)
            self.assertTrue(state["fired"])
            with self.assertRaises(OSError):
                os.fstat(opened["fd"])
            self.assertEqual(list(faulty), [])
        finally:
            NativeSupervisor._pinned_dir_local.stack = \
                real_stack

    def test_r57_11_guard_scan_fault_degrades_close(
            self):
        # r57-7 (red-team round 13): guard
        # acquisition used to scan the
        # descriptor set; a persistent scan
        # fault had to degrade the close to
        # its fallback instead of propagating
        # out of the close and leaking the
        # descriptor being closed. The slot
        # guard reserves its number by
        # opening /dev/null (r63-6): a
        # reservation failure now degrades
        # the close to tuple verification
        # the same way.
        import errno
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_open = os.open
        state = {"fired": False}

        def open_mock(path, flags, mode=0o777, *,
                      dir_fd=None):
            if path == "/dev/null":
                state["fired"] = True
                raise OSError(
                    errno.EMFILE,
                    "slot reservation failed "
                    "(injected)")
            if dir_fd is not None:
                return real_open(
                    path, flags, mode,
                    dir_fd=dir_fd)
            return real_open(path, flags, mode)

        with mock.patch.object(
                os, "open", open_mock):
            landed, _noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["fired"])
        self.assertTrue(landed)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_r58_1_capture_interrupt_is_noted(
            self):
        # r58-1 (red-team round 14): the tuple
        # capture swallowed interrupts (an F_GETFL
        # fault returned no identity and the retry
        # succeeded), so the close reported no
        # noted interrupt and a cancelled call
        # could report clean evidence. Capture
        # interrupts now note into the close's
        # ``noted``.
        import fcntl

        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_fcntl = fcntl.fcntl
        state = {"fired": False}

        def fcntl_mock(target, cmd, *args):
            if not state["fired"] \
                    and target == fd \
                    and cmd == fcntl.F_GETFL:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "capture fcntl preempted "
                    "(injected)")
            return real_fcntl(target, cmd, *args)

        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        try:
            with mock.patch.object(
                    fcntl, "fcntl", fcntl_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._kcmp_state = saved_state
        self.assertTrue(state["fired"])
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_r58_2_guard_dup_interrupt_is_noted(
            self):
        # r58-1 (red-team round 14): a guard
        # dup2 interrupted after landing on
        # its reserved slot was recovered,
        # but the interrupt itself was
        # swallowed. The recovery now notes
        # it.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_dup2 = os.dup2
        state = {"fired": False}
        fds_before = len(os.listdir("/proc/self/fd"))

        def dup_mock(target, slot, inheritable=True):
            own = real_dup2(target, slot, inheritable=inheritable)
            if not state["fired"] and target == fd:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "guard dup return preempted "
                    "(injected)")
            return own

        with mock.patch.object(os, "dup2", dup_mock):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["fired"])
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r58_3_guard_scan_interrupt_is_noted(
            self):
        # r58-1 (red-team round 14): a guard
        # acquisition interrupt degraded the
        # close (r57-7) but was swallowed, so
        # the close reported clean. A slot
        # reservation interrupt now notes its
        # interrupt and the reservation
        # retries.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_open = os.open
        state = {"fired": False}

        def open_mock(path, flags, mode=0o777, *,
                      dir_fd=None):
            if not state["fired"] \
                    and path == "/dev/null":
                state["fired"] = True
                raise KeyboardInterrupt(
                    "slot reservation preempted "
                    "(injected)")
            if dir_fd is not None:
                return real_open(
                    path, flags, mode,
                    dir_fd=dir_fd)
            return real_open(path, flags, mode)

        with mock.patch.object(
                os, "open", open_mock):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["fired"])
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_r58_4_probe_transient_failure_reprobes(
            self):
        # r58-2 (red-team round 14): the kcmp
        # probe cached every failure as permanent
        # unavailability — a transient EMFILE on
        # its pipe, or an interrupt, demoted
        # every later close to tuple verification
        # forever. Transient failures now leave
        # the cache unprobed and note interrupts;
        # only a definitive answer caches False.
        # The probe self-tests on a witness
        # descriptor since r62-8; the transient
        # branches are the load failure and a
        # syscall interrupt.
        import ctypes
        import errno
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        try:
            NativeSupervisor._kcmp_state = None

            def cdll_emfile(*args, **kwargs):
                raise OSError(
                    errno.EMFILE, "EMFILE (injected)")

            with mock.patch.object(
                    ctypes, "CDLL", cdll_emfile):
                self.assertIsNone(
                    NativeSupervisor._kcmp_probe(0))
            self.assertIsNone(
                NativeSupervisor._kcmp_state)
            self.assertTrue(
                NativeSupervisor._kcmp_probe(0))

            NativeSupervisor._kcmp_state = None

            class KiLibc:
                def syscall(self, *args):
                    raise KeyboardInterrupt(
                        "probe syscall preempted "
                        "(injected)")

            with mock.patch.object(
                    ctypes, "CDLL",
                    lambda *a, **k: KiLibc()):
                self.assertIsNone(
                    NativeSupervisor._kcmp_probe(0))
            self.assertIsNone(
                NativeSupervisor._kcmp_state)
            self.assertIsInstance(
                NativeSupervisor._take_close_noted(),
                KeyboardInterrupt)
            self.assertTrue(
                NativeSupervisor._kcmp_probe(0))
        finally:
            NativeSupervisor._kcmp_state = saved_state

    def test_r58_5_guard_extras_close_verified(
            self):
        # r58-1 (red-team round 14): proven
        # guards closed single-shot, so a
        # guard close preempted before
        # landing leaked the guard. The slot
        # guard (r63-6) is recovered from its
        # recorded slot after a dup2
        # interrupt — exactly one allocation,
        # no scan extras — and closes through
        # the verified path.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_dup2 = os.dup2
        real_close = os.close
        real_same = NativeSupervisor \
            ._fd_same_description
        slots = []
        state = {"dup_faulted": False,
                 "same_faulted": False,
                 "guard_close_fired": False}
        fds_before = len(os.listdir("/proc/self/fd"))

        def dup2_mock(target, slot,
                      inheritable=True):
            result = real_dup2(
                target, slot,
                inheritable=inheritable)
            if target == fd:
                slots.append(slot)
                if not state["dup_faulted"]:
                    state["dup_faulted"] = True
                    raise KeyboardInterrupt(
                        "guard dup2 return "
                        "preempted (injected)")
            return result

        def same_mock(target, guard):
            # One unverifiable verdict during
            # dup2 recovery: the placeholder
            # identity fallback proves the
            # dup2 landed on the slot.
            if not state["same_faulted"]:
                state["same_faulted"] = True
                return None
            return real_same(target, guard)

        def close_mock(target):
            if slots and target == slots[0] \
                    and not state[
                        "guard_close_fired"]:
                state["guard_close_fired"] = True
                raise KeyboardInterrupt(
                    "guard close preempted "
                    "(injected)")
            return real_close(target)

        with mock.patch.object(
                os, "dup2", dup2_mock), \
                mock.patch.object(
                    os, "close", close_mock), \
                mock.patch.object(
                    NativeSupervisor,
                    "_fd_same_description",
                    classmethod(
                        lambda cls, a, b:
                        same_mock(a, b))):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["dup_faulted"])
        self.assertTrue(state["same_faulted"])
        self.assertTrue(state["guard_close_fired"])
        self.assertEqual(len(slots), 1)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(slots[0])
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r58_6_restore_exhaustion_heals(
            self):
        # r58-3 (red-team round 14): a restore
        # fault burst past the bound stranded the
        # sentinel on the caller's pin, and the
        # next stamp saved the sentinel itself as
        # its restore target, making the
        # pollution permanent. The exhausted
        # restore now records the stranded
        # sentinel, and the next stamp restores
        # the original offset.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'stamp_done': False, "
            "'restore_faults': 0}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['stamp_done']:\n"
            "        state['stamp_done'] = True\n"
            "        return real_lseek(fd, offset, "
            "whence)\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0 "
            "and state['stamp_done'] "
            "and state['restore_faults'] < 20:\n"
            "        state['restore_faults'] += 1\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['restore_faults'] = "
            "state['restore_faults']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        # More faults than one restore bound
        # proves an exhausted restore was healed
        # by a later stamp, not merely retried.
        self.assertGreaterEqual(
            result["restore_faults"], 9)
        self.assertEqual(result["pin_offset"], 0)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])

    def test_r58_7_stamp_interrupt_is_noted(
            self):
        # r58-1 (red-team round 14): a stamp
        # interrupt was swallowed by the stamp's
        # fault handler, so the attempt reported
        # clean evidence for a cancelled call.
        # The stamp now notes its interrupts as
        # attempt interrupts, like the restore
        # (r57-4).
        body = (
            "real_lseek = os.lseek\n"
            "state = {'fired': False}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['fired']:\n"
            "        state['fired'] = True\n"
            "        real_lseek(fd, offset, whence)\n"
            "        raise KeyboardInterrupt("
            "'stamp return preempted "
            "(injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['fired'] = state['fired']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(result["pin_offset"], 0)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])

    def test_r59_1_note_store_interrupt_contained(
            self):
        # r59-1 (red-team round 15): an interrupt
        # delivered inside the noting store itself
        # escaped the helper recording an earlier
        # interrupt, aborting the close and
        # leaking the descriptor. The noting
        # machinery now retries bounded and never
        # raises.
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_fstat = os.fstat
        state = {"fired": False}

        def fstat_mock(target):
            if not state["fired"] and target == fd:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "capture fstat preempted "
                    "(injected)")
            return real_fstat(target)

        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                if value is not None \
                        and self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "note store preempted "
                        "(injected)")
                self._noted = value

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._close_noted_local = faulty
        NativeSupervisor._kcmp_state = False
        try:
            with mock.patch.object(
                    os, "fstat", fstat_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertTrue(state["fired"])
        self.assertEqual(faulty.faults, 1)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_r59_2_take_clear_interrupt_contained(
            self):
        # r59-1 (red-team round 15): an interrupt
        # at the clear inside the take escaped
        # the guard path's final finish after the
        # close had landed. The take now retries
        # bounded and never raises.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_dup2 = os.dup2
        state = {"fired": False}

        def dup_mock(target, slot, inheritable=True):
            own = real_dup2(target, slot, inheritable=inheritable)
            if not state["fired"] and target == fd:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "guard dup return preempted "
                    "(injected)")
            return own

        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                if value is None \
                        and self._noted is not None \
                        and self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "take clear preempted "
                        "(injected)")
                self._noted = value

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = faulty
        fds_before = len(os.listdir("/proc/self/fd"))
        try:
            with mock.patch.object(os, "dup2", dup_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertTrue(state["fired"])
        self.assertEqual(faulty.faults, 1)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r59_3_probe_transient_errno_reprobes(
            self):
        # r59-2 (red-team round 15): the probe
        # cached a transient syscall answer
        # (EINTR) and a transient libc load
        # failure (EMFILE) as permanent
        # unavailability, demoting every later
        # close to tuple verification forever.
        # Transient errnos now reprobe; a
        # definitive EPERM still caches False.
        import ctypes
        import errno
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        try:
            class FakeLibc:
                def __init__(self, err):
                    self.err = err
                    self.calls = 0

                def syscall(self, *args):
                    self.calls += 1
                    if self.calls == 1 and self.err:
                        ctypes.set_errno(self.err)
                        return -1
                    return 0

            fake = FakeLibc(errno.EINTR)
            NativeSupervisor._kcmp_state = None
            with mock.patch.object(
                    ctypes, "CDLL",
                    lambda *a, **k: fake):
                self.assertIsNone(
                    NativeSupervisor._kcmp_probe(0))
                self.assertIsNone(
                    NativeSupervisor._kcmp_state)
                self.assertTrue(
                    NativeSupervisor._kcmp_probe(0))

            fake = FakeLibc(errno.EPERM)
            NativeSupervisor._kcmp_state = None
            with mock.patch.object(
                    ctypes, "CDLL",
                    lambda *a, **k: fake):
                self.assertFalse(
                    NativeSupervisor._kcmp_probe(0))
            self.assertIs(
                NativeSupervisor._kcmp_state, False)

            def cdll_emfile(*args, **kwargs):
                raise OSError(
                    errno.EMFILE, "EMFILE (injected)")

            NativeSupervisor._kcmp_state = None
            with mock.patch.object(
                    ctypes, "CDLL", cdll_emfile):
                self.assertIsNone(
                    NativeSupervisor._kcmp_probe(0))
            self.assertIsNone(
                NativeSupervisor._kcmp_state)
        finally:
            NativeSupervisor._kcmp_state = saved_state

    def test_r59_4_kcmp_syscall_interrupt_contained(
            self):
        # r59-1 (red-team round 15): the kcmp
        # syscall call itself was unguarded, so
        # an interrupt there escaped the verdict,
        # aborted the close, and leaked the
        # guard. The verdict now notes it,
        # answers unverifiable, and the close's
        # bounded verdict retry recovers.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        libc, _sysno = NativeSupervisor._kcmp_state
        real_syscall = libc.syscall
        real_close = os.close
        state = {"close_fired": False,
                 "syscall_fired": False}

        def close_mock(target):
            if target == fd \
                    and not state["close_fired"]:
                state["close_fired"] = True
                raise KeyboardInterrupt(
                    "close preempted (injected)")
            return real_close(target)

        def syscall_mock(*args):
            if not state["syscall_fired"]:
                state["syscall_fired"] = True
                raise KeyboardInterrupt(
                    "kcmp syscall preempted "
                    "(injected)")
            return real_syscall(*args)

        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(
                os, "close", close_mock), \
                mock.patch.object(
                    libc, "syscall", syscall_mock):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["syscall_fired"])
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r59_5_verdict_errno_fail_closed(self):
        # r59-2 (red-team round 15): a verdict
        # syscall answering EINTR or EPERM is
        # unverifiable, never proof either way:
        # the close leaks fail-closed with its
        # guard closed instead of retrying blind
        # or falling back to the tuple.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        import ctypes
        import errno

        parent = os.path.dirname(self.state_path)
        libc, _sysno = NativeSupervisor._kcmp_state
        real_close = os.close
        for err in (errno.EINTR, errno.EPERM):
            fd = os.open(
                parent,
                os.O_RDONLY | os.O_NONBLOCK
                | os.O_DIRECTORY | os.O_CLOEXEC)
            state = {"close_fired": False}

            def close_mock(target, fd=fd,
                           state=state):
                if target == fd \
                        and not state["close_fired"]:
                    state["close_fired"] = True
                    raise KeyboardInterrupt(
                        "close preempted (injected)")
                return real_close(target)

            def syscall_mock(*args, err=err):
                ctypes.set_errno(err)
                return -1

            fds_before = len(
                os.listdir("/proc/self/fd"))
            with mock.patch.object(
                    os, "close", close_mock), \
                    mock.patch.object(
                        libc, "syscall",
                        syscall_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
            self.assertFalse(landed)
            self.assertIsInstance(
                noted, KeyboardInterrupt)
            os.fstat(fd)  # leaked open, fail-closed
            self.assertEqual(
                len(os.listdir("/proc/self/fd")),
                fds_before)
            real_close(fd)

    def test_r59_6_probe_transient_retry_proves_guard(
            self):
        # r59-2 (red-team round 15): a transient
        # probe failure degraded the very close
        # that hit it to tuple verification even
        # though an immediate reprobe proves the
        # guard. Guard acquisition now retries a
        # transient probe bounded.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        import ctypes
        real_dup2 = os.dup2
        state = {"fired": False}
        dup_targets = []

        class KiOnceLibc:
            def syscall(self, *args):
                if not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "probe syscall preempted "
                        "(injected)")
                return 0

        def dup_mock(target, slot, inheritable=True):
            dup_targets.append(target)
            return real_dup2(target, slot, inheritable=inheritable)

        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = None
        try:
            with mock.patch.object(
                    ctypes, "CDLL",
                    lambda *a, **k: KiOnceLibc()), \
                    mock.patch.object(
                        os, "dup2", dup_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._kcmp_state = saved_state
        self.assertTrue(state["fired"])
        self.assertIn(fd, dup_targets)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)

    def test_r59_7_registry_cleaned_on_landed_close(
            self):
        # r59-4 (red-team round 15): registry
        # entries for closed descriptors were
        # retained until a later stamp happened
        # to reuse the number, accumulating
        # stale records for dead descriptions. A
        # landed verified close now removes
        # exactly the entry it snapshotted.
        parent = os.path.dirname(self.state_path)
        saved_registry = \
            NativeSupervisor._stranded_dup_sentinels
        saved_fallback = \
            NativeSupervisor \
            ._stranded_dup_sentinel_fallback_slots
        NativeSupervisor._stranded_dup_sentinels = {}
        NativeSupervisor \
            ._stranded_dup_sentinel_fallback_slots = [
                [None, None, 0] for _ in range(8)]
        try:
            fd = os.open(
                parent,
                os.O_RDONLY | os.O_NONBLOCK
                | os.O_DIRECTORY | os.O_CLOEXEC)
            NativeSupervisor._stranded_dup_sentinels[
                fd] = {"sentinel": 424242,
                       "saved": 0,
                       "identity": None}
            landed, _noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
            self.assertTrue(landed)
            self.assertNotIn(
                fd,
                NativeSupervisor
                ._stranded_dup_sentinels)
            # A leaked (unlanded) close keeps its
            # entry: the description may still be
            # the stranded one.
            fd = os.open(
                parent,
                os.O_RDONLY | os.O_NONBLOCK
                | os.O_DIRECTORY | os.O_CLOEXEC)
            NativeSupervisor._stranded_dup_sentinels[
                fd] = {"sentinel": 424243,
                       "saved": 0,
                       "identity": None}
            real_close = os.close

            def close_mock(target):
                if target == fd:
                    raise KeyboardInterrupt(
                        "close preempted (injected)")
                return real_close(target)

            saved_state = NativeSupervisor._kcmp_state
            NativeSupervisor._kcmp_state = False
            try:
                with mock.patch.object(
                        os, "close", close_mock):
                    landed, _noted = NativeSupervisor \
                        ._close_descriptor_verified(fd)
            finally:
                NativeSupervisor._kcmp_state = \
                    saved_state
            self.assertFalse(landed)
            self.assertIn(
                fd,
                NativeSupervisor
                ._stranded_dup_sentinels)
            real_close(fd)
        finally:
            NativeSupervisor._stranded_dup_sentinels = \
                saved_registry
            NativeSupervisor \
                ._stranded_dup_sentinel_fallback_slots = \
                saved_fallback

    def test_r59_8_stranded_rival_kcmp_close(self):
        # r59-4 cross-mechanism (red-team round
        # 15): a stranded sentinel on the closed
        # description, a same-tuple rival reusing
        # the number (same directory, same flags,
        # offset moved to the sentinel), and a
        # kcmp-guarded close: the verdict tells
        # the rival apart, the rival stays open,
        # and the stranded entry is cleaned.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        saved_registry = \
            NativeSupervisor._stranded_dup_sentinels
        NativeSupervisor._stranded_dup_sentinels = {}
        try:
            fd = os.open(
                parent,
                os.O_RDONLY | os.O_NONBLOCK
                | os.O_DIRECTORY | os.O_CLOEXEC)
            os.lseek(fd, 424242, os.SEEK_SET)
            NativeSupervisor._stranded_dup_sentinels[
                fd] = {"sentinel": 424242,
                       "saved": 0,
                       "identity": None}
            real_close = os.close
            rival = {}

            def close_mock(target):
                if target == fd and "fd" not in rival:
                    real_close(target)
                    rival["fd"] = os.open(
                        parent,
                        os.O_RDONLY | os.O_NONBLOCK
                        | os.O_DIRECTORY
                        | os.O_CLOEXEC)
                    os.lseek(
                        rival["fd"], 424242,
                        os.SEEK_SET)
                    raise KeyboardInterrupt(
                        "close return preempted "
                        "(injected)")
                return real_close(target)

            with mock.patch.object(
                    os, "close", close_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
            self.assertTrue(landed)
            self.assertIsInstance(
                noted, KeyboardInterrupt)
            self.assertEqual(rival["fd"], fd)
            os.fstat(rival["fd"])  # rival untouched
            self.assertNotIn(
                fd,
                NativeSupervisor
                ._stranded_dup_sentinels)
            real_close(rival["fd"])
        finally:
            NativeSupervisor._stranded_dup_sentinels = \
                saved_registry

    def test_r59_9_stamp_faulted_cur_fault_heals(
            self):
        # r59-3 (red-team round 15): a stamp that
        # landed before its registration was
        # preempted lost the sentinel value, and
        # a faulted single-shot CUR read at
        # restore exhaustion swallowed its
        # interrupt and registered nothing, so
        # the next stamp saved the sentinel as
        # its target. The candidate is now
        # recorded before the stamp lseek and
        # the exhaust read retries bounded.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'stamp_done': False, "
            "'restore_faults': 0, 'cur_calls': 0}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_CUR:\n"
            "        state['cur_calls'] += 1\n"
            "        if state['cur_calls'] in (2, 3):\n"
            "            raise KeyboardInterrupt("
            "'exhaust CUR preempted "
            "(injected)')\n"
            "        return real_lseek(fd, offset, "
            "whence)\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['stamp_done']:\n"
            "        state['stamp_done'] = True\n"
            "        real_lseek(fd, offset, whence)\n"
            "        raise KeyboardInterrupt("
            "'stamp return preempted "
            "(injected)')\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0 "
            "and state['stamp_done'] "
            "and state['restore_faults'] < 16:\n"
            "        state['restore_faults'] += 1\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['restore_faults'] = "
            "state['restore_faults']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["restore_faults"], 16)
        self.assertEqual(result["pin_offset"], 0)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])

    def test_r59_10_registry_insert_fault_heals(
            self):
        # r59-3 (red-team round 15): a registry
        # insert fault escaped the restore and
        # lost the stranded record, so the next
        # stamp saved the sentinel as its target
        # — finite insert faults included.
        # Registration now retries bounded and a
        # persistent insert fault falls back to
        # the plain-attribute slot.
        for persistent in (False, True):
            body = (
                "real_lseek = os.lseek\n"
                "state = {'stamp_done': False, "
                "'restore_faults': 0}\n"
                "pin = NativeSupervisor._pin_dir(parent)\n"
                "pin_fd = pin['fd']\n"
                "class FaultyRegistry(dict):\n"
                "    faults = 0\n"
                "    def __setitem__(self, k, v):\n"
                + ("        raise MemoryError("
                   "'registry insert (injected)')\n"
                   if persistent else
                   "        if FaultyRegistry.faults < 2:\n"
                   "            FaultyRegistry.faults += 1\n"
                   "            raise MemoryError("
                   "'registry insert (injected)')\n"
                   "        return super().__setitem__(k, v)\n")
                + "NativeSupervisor._stranded_dup_sentinels = FaultyRegistry()\n"
                "def lseek_mock(fd, offset, whence):\n"
                "    if fd == pin_fd "
                "and whence == os.SEEK_SET "
                "and offset > 0 "
                "and not state['stamp_done']:\n"
                "        state['stamp_done'] = True\n"
                "        return real_lseek(fd, offset, "
                "whence)\n"
                "    if fd == pin_fd "
                "and whence == os.SEEK_SET "
                "and offset == 0 "
                "and state['stamp_done'] "
                "and state['restore_faults'] < 20:\n"
                "        state['restore_faults'] += 1\n"
                "        raise KeyboardInterrupt("
                "'restore preempted (injected)')\n"
                "    return real_lseek(fd, offset, "
                "whence)\n"
                "with mock.patch.object(os, 'lseek', "
                "lseek_mock):\n"
                "    run()\n"
                "result['restore_faults'] = "
                "state['restore_faults']\n"
                "result['pin_offset'] = real_lseek("
                "pin_fd, 0, os.SEEK_CUR)\n"
                "NativeSupervisor._unpin_dir(pin)\n")
            result = self._run_fsync_probe_subprocess(
                body)
            self.assertEqual(
                result["restore_faults"], 20,
                "persistent=%r" % persistent)
            self.assertEqual(
                result["pin_offset"], 0,
                "persistent=%r" % persistent)
            self.assertEqual(
                result["raised"], "KeyboardInterrupt")
            self.assertTrue(result["durable"])

    def test_r59_11_snapshot_iteration_fault_contained(
            self):
        # r59-1 (red-team round 15): an interrupt
        # during the guard scan's iteration (not
        # at its guarded listdir/fstat calls)
        # escaped guard acquisition. The scan
        # now retries escapes bounded, notes
        # them, and returns the snapshot.
        real_listdir = os.listdir
        state = {"fired": False}

        class FaultyNames:
            def __iter__(self):
                if not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "scan iteration preempted "
                        "(injected)")
                return iter(
                    real_listdir("/proc/self/fd"))

        def listdir_mock(path):
            if path == "/proc/self/fd":
                return FaultyNames()
            return real_listdir(path)

        NativeSupervisor._take_close_noted()
        with mock.patch.object(
                os, "listdir", listdir_mock):
            snapshot = NativeSupervisor \
                ._open_fd_set_snapshot()
        self.assertTrue(state["fired"])
        self.assertIsInstance(snapshot, set)
        self.assertIsInstance(
            NativeSupervisor._take_close_noted(),
            KeyboardInterrupt)

    def test_r60_1_take_clear_lands_then_raises(self):
        # r60-1 (red-team round 16): a take whose
        # clear landed and then faulted re-read
        # the cleared store on its retry and
        # returned None, losing the note its
        # first pass had captured — a helper-only
        # interrupt then reported clean evidence.
        # The captured note is now sticky across
        # the take's retries.
        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                self._noted = value
                if value is None and self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "take clear landed then "
                        "raised (injected)")

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = faulty
        try:
            original = KeyboardInterrupt("original")
            NativeSupervisor._note_close_interrupt(
                original)
            taken = NativeSupervisor._take_close_noted()
        finally:
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertEqual(faulty.faults, 1)
        self.assertIs(taken, original)
        self.assertIsNone(faulty._noted)

    def test_r60_2_probe_pipe_eintr_reprobes(self):
        # r60-2 (red-team round 16): the probe's
        # pipe branch cached an EINTR answer as
        # permanent unavailability, unlike the
        # load and syscall branches. A transient
        # pipe EINTR now reprobes. The probe
        # self-tests on a witness descriptor
        # since r62-8, so the transient case is
        # a witness that proves gone (EBADF):
        # it reprobes instead of caching
        # unavailability.
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        parent = os.path.dirname(self.state_path)
        witness = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        gone = os.dup(witness)
        os.close(gone)
        NativeSupervisor._kcmp_state = None
        try:
            self.assertIsNone(
                NativeSupervisor._kcmp_probe(gone))
            self.assertIsNone(
                NativeSupervisor._kcmp_state)
            self.assertTrue(
                NativeSupervisor._kcmp_probe(witness))
        finally:
            NativeSupervisor._kcmp_state = saved_state
            os.close(witness)

    def test_r60_3_guard_acquisition_escape_contained(
            self):
        # r60-3 (red-team round 16): an escape
        # from guard acquisition (a probe return
        # preempted) aborted the verified close
        # before any close attempt, leaking the
        # descriptor an unpin could never retry.
        # Acquisition now retries escapes
        # bounded and the close lands with the
        # interrupt noted.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_probe = NativeSupervisor._kcmp_probe
        state = {"calls": 0}

        def probe_mock(witness=None):
            state["calls"] += 1
            if state["calls"] == 1:
                raise KeyboardInterrupt(
                    "probe return preempted "
                    "(injected)")
            return real_probe(witness)

        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(
                NativeSupervisor, "_kcmp_probe",
                classmethod(
                    lambda cls, witness=None:
                    probe_mock(witness))):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(state["calls"] >= 2)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r60_4_registry_supersede_heals(self):
        # r60-4 (red-team round 16): a stranded
        # record registered into the fallback
        # while a stale dict record for the same
        # fd survived was shadowed by the dict
        # at the next stamp, which cleared both
        # and saved the sentinel as its restore
        # target. Registration now supersedes
        # across stores and the stamp prefers a
        # slot record naming the offset actually
        # on the description.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'stamp_done': False, "
            "'restore_faults': 0, 'sets': 0}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "class FaultyRegistry(dict):\n"
            "    def __setitem__(self, k, v):\n"
            "        state['sets'] += 1\n"
            "        if state['sets'] > 1:\n"
            "            raise MemoryError("
            "'registry insert (injected)')\n"
            "        return super().__setitem__(k, v)\n"
            "NativeSupervisor._stranded_dup_sentinels = FaultyRegistry()\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset > 0 "
            "and not state['stamp_done']:\n"
            "        state['stamp_done'] = True\n"
            "        return real_lseek(fd, offset, "
            "whence)\n"
            "    if fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0 "
            "and state['stamp_done'] "
            "and state['restore_faults'] < 16:\n"
            "        state['restore_faults'] += 1\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "result['restore_faults'] = "
            "state['restore_faults']\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["restore_faults"], 16)
        self.assertEqual(result["pin_offset"], 0)
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertTrue(result["durable"])

    def test_r60_5_fallback_slots_survive_second_strand(
            self):
        # r60-4 (red-team round 16): the single
        # fallback slot lost a stranded record
        # when a second descriptor stranded
        # before the first one's next stamp
        # consumed it, and the first stamp then
        # saved its sentinel permanently. The
        # preallocated slots now hold several
        # descriptors' records at once.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'faulting': True}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "parent2 = tempfile.mkdtemp()\n"
            "st2 = os.stat(parent2)\n"
            "identity2 = (st2.st_dev, st2.st_ino)\n"
            "key2 = ('write', "
            "'state.json.quarantine.json', "
            "'attempt')\n"
            "box2 = {'landed': True, "
            "'durable': False, 'mutation_seq': 1, "
            "'mutation_seqs': {key2: 1}, "
            "'mutation_dirs': {key2: identity2}, "
            "'mutations': {key2: 'landed'}}\n"
            "sink2 = {'record_dir_identity': "
            "identity2, 'generation': 1, "
            "'denial_unknown_dirs': set()}\n"
            "def run2():\n"
            "    NativeSupervisor"
            "._durability_box_local.box = box2\n"
            "    NativeSupervisor"
            "._ambiguity_sink_local.box = sink2\n"
            "    NativeSupervisor"
            "._mutation_side_local.side = "
            "'denial'\n"
            "    try:\n"
            "        NativeSupervisor._fsync_dir("
            "parent2)\n"
            "    except BaseException:\n"
            "        pass\n"
            "    finally:\n"
            "        NativeSupervisor"
            "._durability_box_local.box = None\n"
            "        NativeSupervisor"
            "._ambiguity_sink_local.box = None\n"
            "        NativeSupervisor"
            "._mutation_side_local.side = None\n"
            "pin2 = NativeSupervisor._pin_dir(parent2)\n"
            "pin2_fd = pin2['fd']\n"
            "class FaultyRegistry(dict):\n"
            "    def __setitem__(self, k, v):\n"
            "        raise MemoryError("
            "'registry insert (injected)')\n"
            "NativeSupervisor._stranded_dup_sentinels = FaultyRegistry()\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if state['faulting'] "
            "and fd in (pin_fd, pin2_fd) "
            "and whence == os.SEEK_SET "
            "and offset == 0:\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "    run2()\n"
            "    state['faulting'] = False\n"
            "    run()\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "result['pin2_offset'] = real_lseek("
            "pin2_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n"
            "NativeSupervisor._unpin_dir(pin2)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["pin_offset"], 0)
        self.assertTrue(result["durable"])

    def test_r61_1_take_empty_store_fault_noted(self):
        # r61-1 (red-team round 17): a take with
        # an empty store whose clear faulted
        # swallowed the faulting interrupt and
        # returned None, so a call cancelled at
        # that boundary reported clean evidence.
        # The take now notes its own faults; the
        # retry captures and returns the fault.
        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                self._noted = value
                if value is None and self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "take clear fault (injected)")

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = faulty
        try:
            taken = NativeSupervisor._take_close_noted()
        finally:
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertEqual(faulty.faults, 1)
        self.assertIsInstance(taken, KeyboardInterrupt)
        self.assertIsNone(faulty._noted)

    def test_r61_2_peek_fault_noted(self):
        # r61-1 (red-team round 17): a peek whose
        # read faulted swallowed the interrupt
        # and reported None, and the outermost
        # take then found an empty store. The
        # peek now notes its faults and returns
        # the noted interrupt.
        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                if self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "peek fault (injected)")
                return self._noted

            @noted.setter
            def noted(self, value):
                self._noted = value

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = faulty
        try:
            peeked = NativeSupervisor._peek_close_noted()
            taken = NativeSupervisor._take_close_noted()
        finally:
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertIsInstance(peeked, KeyboardInterrupt)
        self.assertIs(taken, peeked)

    def test_r61_3_entry_take_fault_noted_by_close(
            self):
        # r61-1 (red-team round 17): the verified
        # close's entry clear discarded every
        # note its take returned, including an
        # interrupt raised by the entry clear
        # itself, so the close landed reporting
        # clean evidence for a cancelled call.
        # The entry clear now discards only the
        # note predating the close and re-notes
        # interrupts the clear itself raised.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)

        class FaultyLocal:
            def __init__(self):
                self._noted = None
                self.faults = 0

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                self._noted = value
                if value is None and self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "entry clear fault (injected)")

        faulty = FaultyLocal()
        real_local = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = faulty
        fds_before = len(os.listdir("/proc/self/fd"))
        try:
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._close_noted_local = \
                real_local
        self.assertEqual(faulty.faults, 1)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r61_4_probe_pipe_enomem_reprobes(self):
        # r61-2 (red-team round 17): the probe's
        # pipe and load branches cached an
        # ENOMEM answer as permanent
        # unavailability, demoting every later
        # close to tuple verification although
        # memory exhaustion is transient like
        # the descriptor exhaustion beside it.
        # The probe self-tests on a witness
        # descriptor since r62-8; the load
        # branch's ENOMEM transient is what
        # remains to reprobe.
        import ctypes
        import errno
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        parent = os.path.dirname(self.state_path)
        witness = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)

        def cdll_enomem(*args, **kwargs):
            raise OSError(
                errno.ENOMEM, "ENOMEM (injected)")

        NativeSupervisor._kcmp_state = None
        try:
            with mock.patch.object(
                    ctypes, "CDLL", cdll_enomem):
                self.assertIsNone(
                    NativeSupervisor._kcmp_probe(
                        witness))
                self.assertIsNone(
                    NativeSupervisor._kcmp_state)
            self.assertTrue(
                NativeSupervisor._kcmp_probe(witness))
        finally:
            NativeSupervisor._kcmp_state = saved_state
            os.close(witness)

    def test_r61_5_guard_once_return_escape_recovers(
            self):
        # r61-3 (red-team round 17): an escape
        # at guard acquisition's return after
        # the dup landed made the wrapper retry
        # re-dup blind, leaking one guard per
        # retry — eight across the bound — and
        # degrade the close. The proven guard
        # is now boxed the moment its number is
        # known and recovered on the escape.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_once = NativeSupervisor \
            ._acquire_close_guard_once

        def once_escape(cls, target, depth=0, box=None):
            real_once(target, depth, box)
            raise KeyboardInterrupt(
                "once return preempted (injected)")

        NativeSupervisor._take_close_noted()
        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(
                NativeSupervisor,
                "_acquire_close_guard_once",
                classmethod(once_escape)):
            guard = NativeSupervisor \
                ._acquire_close_guard(fd)
        self.assertIsNotNone(guard)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before + 1)
        self.assertIsInstance(
            NativeSupervisor._take_close_noted(),
            KeyboardInterrupt)
        NativeSupervisor._close_descriptor_verified(fd)
        NativeSupervisor._close_descriptor_verified(
            guard)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r61_6_wrapper_return_escape_close_lands(
            self):
        # r61-3 (red-team round 17): an escape
        # at the guard wrapper's own return
        # boundary aborted the verified close
        # with the guard duped and the
        # descriptor unattempted — a permanent
        # leak for an unpin whose stack entry
        # was already removed. The close now
        # recovers the boxed guard across that
        # boundary and lands.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_wrap = NativeSupervisor \
            ._acquire_close_guard
        state = {"calls": 0}

        def wrap_escape(cls, target, depth=0, box=None):
            state["calls"] += 1
            guard = real_wrap(target, depth, box)
            if state["calls"] == 1:
                raise KeyboardInterrupt(
                    "wrapper return preempted "
                    "(injected)")
            return guard

        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(
                NativeSupervisor,
                "_acquire_close_guard",
                classmethod(wrap_escape)):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r61_7_lock_exit_escape_guard_recovered(
            self):
        # r61-3 (red-team round 17): a reclaim
        # lock release escape after the guard
        # dup landed lost the guard's number
        # and the wrapper's retry leaked the
        # landed dup. The boxed guard is
        # recovered across the lock boundary
        # and the close lands leak-free.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_lock = NativeSupervisor._fd_reclaim_lock

        class FaultyLock:
            def __init__(self, inner):
                self._inner = inner
                self.faults = 0

            def __enter__(self):
                self._inner.acquire()
                return self

            def __exit__(self, *exc):
                self._inner.release()
                if self.faults < 1:
                    self.faults += 1
                    raise KeyboardInterrupt(
                        "lock release preempted "
                        "(injected)")
                return False

        faulty_lock = FaultyLock(real_lock)
        NativeSupervisor._fd_reclaim_lock = faulty_lock
        fds_before = len(os.listdir("/proc/self/fd"))
        try:
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._fd_reclaim_lock = \
                real_lock
        self.assertEqual(faulty_lock.faults, 1)
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        with self.assertRaises(OSError):
            os.fstat(fd)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r61_10_boxed_guard_survives_snapshot_fault(
            self):
        # r61-3 (red-team round 17): a dup that
        # landed and was boxed, an escape at the
        # acquisition return, and a faulted
        # snapshot diff returned None over the
        # live boxed guard, leaking it and
        # degrading the close. The snapshot
        # fault path now recovers the boxed
        # guard.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_store = NativeSupervisor._store_guard_box
        real_snap = NativeSupervisor \
            ._open_fd_set_snapshot
        state = {"store_faults": 0, "snap_calls": 0}

        def store_mock(cls, box, guard):
            real_store(box, guard)
            if state["store_faults"] < 1:
                state["store_faults"] += 1
                raise KeyboardInterrupt(
                    "return preempted after box "
                    "store (injected)")

        def snap_mock(cls):
            state["snap_calls"] += 1
            if state["snap_calls"] == 2:
                return None
            return real_snap()

        NativeSupervisor._take_close_noted()
        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(
                NativeSupervisor, "_store_guard_box",
                classmethod(store_mock)), \
                mock.patch.object(
                    NativeSupervisor,
                    "_open_fd_set_snapshot",
                    classmethod(snap_mock)):
            guard = NativeSupervisor \
                ._acquire_close_guard(fd)
        self.assertIsNotNone(guard)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before + 1)
        NativeSupervisor._close_descriptor_verified(fd)
        NativeSupervisor._close_descriptor_verified(
            guard)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before - 1)

    def test_r61_8_fallback_slots_grow_no_eviction(
            self):
        # r61-21 (Sol R45-13): with all fallback
        # slots occupied, registration evicted
        # a live record (slot 0, later the
        # oldest), so the ninth stranding lost
        # the first owner's recovery record and
        # its next stamp saved the stranded
        # sentinel as its restore target. Slots
        # now grow instead of evicting: all ten
        # stranded records survive and every
        # pin restores to offset 0.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'faulting': True}\n"
            "parents = []\n"
            "pins = []\n"
            "pin_fds = []\n"
            "boxes = []\n"
            "sinks = []\n"
            "for _i in range(10):\n"
            "    _p = tempfile.mkdtemp()\n"
            "    _st = os.stat(_p)\n"
            "    _id = (_st.st_dev, _st.st_ino)\n"
            "    _key = ('write', "
            "'state.json.quarantine.json', "
            "'attempt')\n"
            "    parents.append(_p)\n"
            "    boxes.append("
            "{'landed': True, 'durable': False, "
            "'mutation_seq': 1, "
            "'mutation_seqs': {_key: 1}, "
            "'mutation_dirs': {_key: _id}, "
            "'mutations': {_key: 'landed'}})\n"
            "    sinks.append("
            "{'record_dir_identity': _id, "
            "'generation': 1, "
            "'denial_unknown_dirs': set()})\n"
            "for _p in parents:\n"
            "    _pin = NativeSupervisor._pin_dir(_p)\n"
            "    pins.append(_pin)\n"
            "    pin_fds.append(_pin['fd'])\n"
            "def run_i(i):\n"
            "    NativeSupervisor"
            "._durability_box_local.box = boxes[i]\n"
            "    NativeSupervisor"
            "._ambiguity_sink_local.box = sinks[i]\n"
            "    NativeSupervisor"
            "._mutation_side_local.side = "
            "'denial'\n"
            "    try:\n"
            "        NativeSupervisor._fsync_dir("
            "parents[i])\n"
            "    except BaseException:\n"
            "        pass\n"
            "    finally:\n"
            "        NativeSupervisor"
            "._durability_box_local.box = None\n"
            "        NativeSupervisor"
            "._ambiguity_sink_local.box = None\n"
            "        NativeSupervisor"
            "._mutation_side_local.side = None\n"
            "class FaultyRegistry(dict):\n"
            "    def __setitem__(self, k, v):\n"
            "        raise MemoryError("
            "'registry insert (injected)')\n"
            "NativeSupervisor._stranded_dup_sentinels = FaultyRegistry()\n"
            "pin_fd_set = set(pin_fds)\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if state['faulting'] "
            "and fd in pin_fd_set "
            "and whence == os.SEEK_SET "
            "and offset == 0:\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    for _i in range(10):\n"
            "        run_i(_i)\n"
            "    state['faulting'] = False\n"
            "    for _i in range(10):\n"
            "        run_i(_i)\n"
            "result['offsets'] = [real_lseek("
            "_fd, 0, os.SEEK_CUR) "
            "for _fd in pin_fds]\n"
            "for _pin in pins:\n"
            "    NativeSupervisor._unpin_dir(_pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        offsets = result["offsets"]
        # No live record is evicted: all ten
        # stranded pins restore to offset 0.
        self.assertEqual(offsets, [0] * 10)

    def test_r61_9_slot_write_fault_converges(self):
        # r61-4 guard (red-team round 17): a
        # slot write that lands and then faults
        # mid-registration must converge on the
        # registration retry (the fd-match
        # reselection rewrites the whole slot),
        # so the next stamp still restores the
        # original offset.
        body = (
            "real_lseek = os.lseek\n"
            "state = {'faulting': True}\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "class FaultyRegistry(dict):\n"
            "    def __setitem__(self, k, v):\n"
            "        raise MemoryError("
            "'registry insert (injected)')\n"
            "NativeSupervisor._stranded_dup_sentinels = FaultyRegistry()\n"
            "class FaultySlot(list):\n"
            "    faults = 0\n"
            "    def __setitem__(self, i, v):\n"
            "        super().__setitem__(i, v)\n"
            "        if i == 1 and FaultySlot.faults < 1:\n"
            "            FaultySlot.faults += 1\n"
            "            raise KeyboardInterrupt("
            "'slot write landed then raised "
            "(injected)')\n"
            "NativeSupervisor"
            "._stranded_dup_sentinel_fallback_slots = "
            "[FaultySlot([None, None, 0]) "
            "for _ in range(8)]\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if state['faulting'] "
            "and fd == pin_fd "
            "and whence == os.SEEK_SET "
            "and offset == 0:\n"
            "        raise KeyboardInterrupt("
            "'restore preempted (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "with mock.patch.object(os, 'lseek', "
            "lseek_mock):\n"
            "    run()\n"
            "    state['faulting'] = False\n"
            "    run()\n"
            "result['slot_faults'] = "
            "FaultySlot.faults\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["slot_faults"], 1)
        self.assertEqual(result["pin_offset"], 0)
        self.assertTrue(result["durable"])

    def test_r61_11_tuple_sentinel_spares_rival(self):
        # r61-11 (Sol R45-1): with kcmp
        # unavailable, a close that landed
        # before its interrupt registered
        # retried on the bare description
        # tuple, and an independent reopen of
        # the same directory at the freed
        # number matched it and was closed.
        # The tuple now carries a randomized
        # offset sentinel stamped before the
        # close, so the rival's offset 0
        # mismatches and the close reports
        # landed without touching it.
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        real_close = os.close
        rival = {}

        def close_mock(target):
            if target == fd and "fd" not in rival:
                real_close(target)
                rival["fd"] = os.open(
                    parent,
                    os.O_RDONLY | os.O_NONBLOCK
                    | os.O_DIRECTORY
                    | os.O_CLOEXEC)
                raise KeyboardInterrupt(
                    "close landed then raised "
                    "(injected)")
            return real_close(target)

        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        try:
            with mock.patch.object(
                    os, "close", close_mock):
                landed, noted = NativeSupervisor \
                    ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._kcmp_state = saved_state
        self.assertTrue(landed)
        self.assertIsInstance(
            noted, KeyboardInterrupt)
        self.assertIn("fd", rival)
        # The rival descriptor is untouched.
        os.fstat(rival["fd"])
        real_close(rival["fd"])

    def test_r61_12_receipt_replay_spares_rival(self):
        # r61-12 (Sol R45-2): a close re-entry
        # after the helper landed but before
        # the caller marked the descriptor
        # closed captured a fresh guard for
        # the reused number and closed the
        # rival on its first attempt. The
        # receipt replays the recorded outcome
        # instead of closing again.
        if not NativeSupervisor._kcmp_probe(0):
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        receipt = {}
        real_close = os.close
        state = {"faulted": False}

        def close_mock(target):
            if target == fd and not state["faulted"]:
                state["faulted"] = True
                real_close(target)
                raise KeyboardInterrupt(
                    "close landed then raised "
                    "(injected)")
            return real_close(target)

        with mock.patch.object(os, "close", close_mock):
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(
                    fd, _receipt=receipt)
        self.assertTrue(landed)
        self.assertTrue(receipt["landed"])
        rival = os.open(
            parent,
            os.O_RDONLY | os.O_NONBLOCK
            | os.O_DIRECTORY | os.O_CLOEXEC)
        landed2, _noted2 = NativeSupervisor \
            ._close_descriptor_verified(
                fd, _receipt=receipt)
        self.assertTrue(landed2)
        # The rival at the reused number is
        # untouched by the re-entry.
        os.fstat(rival)
        real_close(rival)

    def test_r61_13_setup_reclaim_never_rescans(self):
        # r61-13 (Sol R45-3): an interrupt
        # inside the setup reclaim left the
        # leak marker set, and the closing
        # backstop rescanned the stale
        # snapshot, claiming a pin another
        # supervisor opened after this call's
        # window. The reclaim decision now
        # retries bounded under the lock and
        # the backstop never rescans.
        body = (
            "real_open = os.open\n"
            "state = {'opens': 0, 'scans': 0, "
            "'locks': 0}\n"
            "pin_holder = {}\n"
            "pin_event = threading.Event()\n"
            "def open_mock(path, flags, *a, **k):\n"
            "    if threading.current_thread() "
            "is threading.main_thread():\n"
            "        state['opens'] += 1\n"
            "        pin_event.set()\n"
            "        raise KeyboardInterrupt("
            "'setup open preempted "
            "(injected)')\n"
            "    return real_open(path, flags, *a, **k)\n"
            "real_listdir = os.listdir\n"
            "def listdir_mock(path):\n"
            "    if path == '/proc/self/fd':\n"
            "        state['scans'] += 1\n"
            "        if state['scans'] == 2:\n"
            "            raise KeyboardInterrupt("
            "'reclaim scan preempted "
            "(injected)')\n"
            "    return real_listdir(path)\n"
            "def pin_thread():\n"
            "    pin_event.wait(10)\n"
            "    pin_holder['pin'] = "
            "NativeSupervisor._pin_dir(parent)\n"
            "thread = threading.Thread("
            "target=pin_thread)\n"
            "thread.start()\n"
            "real_lock = "
            "NativeSupervisor._fd_reclaim_lock\n"
            "class LockWrapper:\n"
            "    def acquire(self, *a, **k):\n"
            "        if threading.current_thread() "
            "is threading.main_thread():\n"
            "            state['locks'] += 1\n"
            "            if state['locks'] == 2:\n"
            "                thread.join()\n"
            "        return real_lock.acquire(*a, **k)\n"
            "    def release(self):\n"
            "        return real_lock.release()\n"
            "    def __enter__(self):\n"
            "        self.acquire()\n"
            "        return self\n"
            "    def __exit__(self, *a):\n"
            "        self.release()\n"
            "        return False\n"
            "NativeSupervisor._fd_reclaim_lock = "
            "LockWrapper()\n"
            "with mock.patch.object(os, 'open', "
            "open_mock), mock.patch.object("
            "os, 'listdir', listdir_mock):\n"
            "    run()\n"
            "thread.join()\n"
            "pin_fd = pin_holder['pin']['fd']\n"
            "try:\n"
            "    os.fstat(pin_fd)\n"
            "    result['pin_open'] = True\n"
            "except OSError:\n"
            "    result['pin_open'] = False\n"
            "result['opens'] = state['opens']\n"
            "NativeSupervisor._unpin_dir("
            "pin_holder['pin'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["pin_open"])
        self.assertGreaterEqual(result["opens"], 1)

    def test_r61_14_borrowed_pin_marker_precedes_return(
            self):
        # r61-14 (Sol R45-4): the setup stage
        # stored dir_fd before pinned_fd, and
        # an interrupt at the second store
        # entered closing with a number and no
        # borrowed marker, closing the pin
        # under its owner. The borrowed marker
        # is now recorded inside the setup
        # open before it returns.
        import inspect
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write",
               "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._fsync_dir)
        target_line = None
        for offset, line in enumerate(source_lines):
            if "pinned_fd = dir_fd" in line:
                target_line = start + offset
                break
        self.assertIsNotNone(target_line)
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    NativeSupervisor._fsync_dir.__code__:
                if event == "line" \
                        and frame.f_lineno \
                        == target_line \
                        and not state["fired"]:
                    state["fired"] = True
                    sys.settrace(None)
                    raise KeyboardInterrupt(
                        "pinned store preempted "
                        "(injected)")
                return tracer
            return None

        NativeSupervisor._durability_box_local.box = box
        NativeSupervisor._ambiguity_sink_local.box = sink
        NativeSupervisor._mutation_side_local.side = \
            "denial"
        try:
            sys.settrace(tracer)
            try:
                with self.assertRaises(
                        KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        finally:
            NativeSupervisor._durability_box_local.box = \
                None
            NativeSupervisor._ambiguity_sink_local.box = \
                None
            NativeSupervisor._mutation_side_local.side = \
                None
        self.assertTrue(state["fired"])
        # The borrowed pin survives closing.
        os.fstat(pin_fd)
        NativeSupervisor._unpin_dir(pin)

    def test_r61_15_pin_rollback_removal_proof(self):
        # r61-15 (Sol R45-5, superseded by
        # r63-15): the pin acquisition
        # rollback used to swallow its
        # removal fault and close
        # unconditionally, leaving a closed
        # descriptor adoptable on the pin
        # stack. The rollback now tombstones
        # the entry and closes through its
        # receipt before removal: an unproven
        # removal leaves a non-adoptable
        # tombstone whose receipt is
        # terminal, and the orphan release
        # only removes it.
        parent = os.path.dirname(self.state_path)

        class FaultyStack(list):
            def __init__(self):
                super().__init__()
                self.append_faulted = False
                self.del_faulting = True

            def append(self, item):
                super().append(item)
                if not self.append_faulted:
                    self.append_faulted = True
                    raise KeyboardInterrupt(
                        "append landed then raised "
                        "(injected)")

            def __delitem__(self, index):
                if self.del_faulting:
                    raise KeyboardInterrupt(
                        "removal preempted "
                        "(injected)")
                return super().__delitem__(index)

        stack = FaultyStack()
        local = NativeSupervisor._pinned_dir_local
        saved = getattr(local, "stack", None)
        local.stack = stack
        try:
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._pin_dir(parent)
            self.assertEqual(len(stack), 1)
            entry = stack[0]
            pin_fd = entry["fd"]
            # Removal unproven: the entry is a
            # tombstone — its descriptor is
            # closed through the receipt, the
            # receipt is terminal, and the
            # number is never handed out as a
            # live pin.
            self.assertTrue(entry["_closing"])
            self.assertTrue(
                entry["_close_receipt"].get(
                    "landed"))
            with self.assertRaises(OSError):
                os.fstat(pin_fd)
            self.assertIsNone(
                NativeSupervisor._pinned_dir_fd(
                    parent))
            rival_fd = os.open(
                parent,
                os.O_RDONLY | os.O_DIRECTORY)
            try:
                stack.del_faulting = False
                NativeSupervisor._release_pin_bounded(
                    None, [])
                self.assertEqual(len(stack), 0)
                # The orphan release replayed
                # the receipt; it never closed
                # again into a reused number.
                os.fstat(rival_fd)
            finally:
                os.close(rival_fd)
            with self.assertRaises(OSError):
                os.fstat(pin_fd)
        finally:
            local.stack = saved

    def test_r61_16_failed_snapshot_claims_nothing(
            self):
        # r61-16 (Sol R45-6): a failed baseline
        # descriptor listing returned an empty
        # set, so adoption treated every
        # descriptor as new and claimed a
        # pre-existing independent open. A
        # failed listing now marks the
        # snapshot unknown, and slot adoption
        # claims only its recorded slot, so
        # the pre-existing open is never
        # claimed.
        body = (
            "rival_fd = os.open(parent, "
            "os.O_RDONLY | os.O_NONBLOCK | "
            "os.O_DIRECTORY | os.O_CLOEXEC)\n"
            "real_listdir = os.listdir\n"
            "real_lseek = os.lseek\n"
            "real_dup2 = os.dup2\n"
            "state = {'listdir': 0, 'dup': 0}\n"
            "def listdir_mock(path):\n"
            "    if path == '/proc/self/fd':\n"
            "        state['listdir'] += 1\n"
            "        if state['listdir'] <= 2:\n"
            "            raise OSError(5, "
            "'listing failed (injected)')\n"
            "    return real_listdir(path)\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if whence == os.SEEK_SET "
            "and offset > 0:\n"
            "        raise OSError(5, "
            "'stamp failed (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    state['dup'] += 1\n"
            "    if state['dup'] == 1:\n"
            "        raise KeyboardInterrupt("
            "'dup preempted (injected)')\n"
            "    return real_dup2(fd, slot, inheritable=inheritable)\n"
            "with mock.patch.object(os, 'listdir', "
            "listdir_mock), mock.patch.object("
            "os, 'lseek', lseek_mock), "
            "mock.patch.object(os, 'dup2', "
            "dup_mock):\n"
            "    run()\n"
            "try:\n"
            "    os.fstat(rival_fd)\n"
            "    result['rival_open'] = True\n"
            "except OSError:\n"
            "    result['rival_open'] = False\n"
            "result['listdir_calls'] = "
            "state['listdir']\n"
            "os.close(rival_fd)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["rival_open"])
        self.assertGreaterEqual(
            result["listdir_calls"], 1)

    def test_r61_17_probe_pipe_assignment_gap(self):
        # r61-17 (Sol R45-8): an interrupt
        # after os.pipe() allocated its ends
        # but before the assignment received
        # them leaked both numbers on every
        # reprobe. The probe now self-tests
        # on a witness descriptor (r62-8)
        # and allocates no pair at all.
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        state = {"calls": 0}

        def pipe_mock():
            state["calls"] += 1
            raise KeyboardInterrupt(
                "probe pipe preempted "
                "(injected)")

        fds_before = len(os.listdir("/proc/self/fd"))
        NativeSupervisor._kcmp_state = None
        try:
            with mock.patch.object(
                    os, "pipe", pipe_mock):
                self.assertTrue(
                    NativeSupervisor._kcmp_probe(0))
        finally:
            NativeSupervisor._kcmp_state = saved_state
        self.assertEqual(state["calls"], 0)
        self.assertEqual(
            len(os.listdir("/proc/self/fd")),
            fds_before)

    def test_r61_18_worker_close_noted_recorded(self):
        # r61-18 (Sol R45-9): the worker
        # discarded the close helper's
        # recorded interrupt and marked the
        # descriptor closed, so the harvest
        # published a clean result for a
        # cancelled call. The noted interrupt
        # is now recorded as the outcome.
        body = (
            "real_dup2 = os.dup2\n"
            "real_close = os.close\n"
            "state = {'dup_fd': None, "
            "'faulted': False}\n"
            "def dup_mock(fd, slot, inheritable=True):\n"
            "    dup_fd = real_dup2(fd, slot, inheritable=inheritable)\n"
            "    state['dup_fd'] = slot if state['dup_fd'] is None else state['dup_fd']\n"
            "    return dup_fd\n"
            "def close_mock(fd):\n"
            "    if fd == state['dup_fd'] "
            "and not state['faulted']:\n"
            "        state['faulted'] = True\n"
            "        raise KeyboardInterrupt("
            "'worker close preempted "
            "(injected)')\n"
            "    return real_close(fd)\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'close', close_mock):\n"
            "    run()\n"
            "result['faulted'] = state['faulted']\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["faulted"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")

    def test_r61_19_claim_lock_acquire_bounded(self):
        # r61-19 (Sol R45-11): the harvest's
        # close path blocked acquiring the
        # claim lock a paused bootstrap held,
        # stranding the call past its cycle
        # bound. Acquisition is now timed and
        # bounded, with the plain-read
        # fallback deciding past the bound.
        import time
        from opg.native_supervisor import \
            _FsyncWorker
        worker = _FsyncWorker(
            target=lambda: None,
            done=threading.Event(), outcome={})
        held = threading.Event()
        release_hold = threading.Event()

        def holder():
            worker._claim_lock.acquire()
            held.set()
            release_hold.wait(10)
            worker._claim_lock.release()

        thread = threading.Thread(target=holder)
        thread.start()
        held.wait(10)
        try:
            started = time.monotonic()
            acquired = worker \
                ._acquire_claim_lock_bounded()
            elapsed = time.monotonic() - started
        finally:
            release_hold.set()
            thread.join(10)
        self.assertFalse(acquired)
        self.assertLess(elapsed, 5.0)
        self.assertTrue(
            worker._acquire_claim_lock_bounded())
        worker._release_claim_lock()

    def test_r61_20_claim_token_ownership(self):
        # r61-20 (Sol R45-12): an interrupt
        # between the claim store and the
        # owner store left a claimed worker
        # with no responsible bootstrap and no
        # terminal flag. Ownership is now
        # derived from the claim token after
        # every fault.
        import inspect
        import sys
        from opg.native_supervisor import \
            _FsyncWorker
        ran = []
        worker = _FsyncWorker(
            target=lambda: ran.append(True),
            done=threading.Event(), outcome={})
        source_lines, start = inspect.getsourcelines(
            _FsyncWorker._bootstrap)
        target_line = None
        for offset, line in enumerate(source_lines):
            if "owner = True" in line \
                    or "is claim_token" in line:
                target_line = start + offset
                break
        self.assertIsNotNone(target_line)
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    _FsyncWorker._bootstrap.__code__:
                if event == "line" \
                        and frame.f_lineno \
                        == target_line \
                        and not state["fired"]:
                    state["fired"] = True
                    sys.settrace(None)
                    raise KeyboardInterrupt(
                        "owner store preempted "
                        "(injected)")
                return tracer
            return None

        sys.settrace(tracer)
        try:
            worker._bootstrap()
        finally:
            sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertTrue(worker._terminal_outcome)
        self.assertTrue(
            ran or worker._outcome_error is not None
            or "error" in worker._outcome)

    def test_r61_21_stamp_safety_net_offset(self):
        # r61-21 (Sol R45-13) safety net: a
        # stranded sentinel whose record was
        # lost past every registration bound
        # must not become the next stamp's
        # restore target. A nonzero offset on
        # a directory descriptor with no
        # record restores to 0.
        body = (
            "real_lseek = os.lseek\n"
            "pin = NativeSupervisor._pin_dir(parent)\n"
            "pin_fd = pin['fd']\n"
            "real_lseek(pin_fd, 424242, "
            "os.SEEK_SET)\n"
            "run()\n"
            "result['pin_offset'] = real_lseek("
            "pin_fd, 0, os.SEEK_CUR)\n"
            "NativeSupervisor._unpin_dir(pin)\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertEqual(result["pin_offset"], 0)
        self.assertTrue(result["durable"])

    def test_r61_22_run_mutex_boundary_releases_flock(
            self):
        # r61-22 (Sol R45-14): an interrupt
        # just before the run's final mutex
        # block never entered the release
        # finally, and the consumed, started
        # lease's close() returned without
        # releasing, retaining the flock in
        # the live process. The boundary is
        # now guarded by an ownership-checked
        # release.
        import inspect
        import sys
        supervisor = self.supervisor()
        self.assertEqual(
            supervisor.status()["state"], "idle")
        lease = supervisor.acquire_lease(
            horizon_ticks=4)
        lock_path = supervisor._lock._path
        source_lines, start = inspect.getsourcelines(
            NativeSupervisor._execute_inner)
        target_line = None
        for offset, line in enumerate(source_lines):
            if line.strip() == "with self._mutex:":
                target_line = start + offset
        self.assertIsNotNone(target_line)
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    NativeSupervisor._execute_inner.__code__:
                if event == "line" \
                        and frame.f_lineno \
                        == target_line \
                        and not state["fired"]:
                    state["fired"] = True
                    sys.settrace(None)
                    raise KeyboardInterrupt(
                        "mutex boundary preempted "
                        "(injected)")
                return tracer
            return None

        def runner(guard):
            for frame in range(1, 6):
                guard.observe(frame, frame)
            return {"cleanup_status": "complete"}

        sys.settrace(tracer)
        try:
            with self.assertRaises(KeyboardInterrupt):
                lease.run(runner, timeout_seconds=30)
        finally:
            sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertFalse(supervisor._lock.held)
        self._assert_rival_can_flock(lock_path)

    def test_r62_1_fallback_close_restores_pin_offset(
            self):
        # r62-1 (Sol R46-1): the tuple-fallback
        # close stamped its sentinel on a
        # description shared with a live pin
        # (a worker's dup of a borrowed pin)
        # and closed without restoring, so
        # the pin retained the sentinel
        # offset even on success. The stamp
        # now runs under the reclaim lock
        # with a restore handle, and the
        # original offset is restored on
        # every outcome.
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        try:
            dup_fd = os.dup(pin_fd)
            landed, _noted = NativeSupervisor \
                ._close_descriptor_verified(dup_fd)
            self.assertTrue(landed)
            with self.assertRaises(OSError):
                os.fstat(dup_fd)
            self.assertEqual(
                os.lseek(pin_fd, 0, os.SEEK_CUR), 0)
        finally:
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._unpin_dir(pin)

    def test_r62_2_receipt_exhaustion_fails_closed(
            self):
        # r62-2 (Sol R46-2): receipt read or
        # started-stamp exhaustion defaulted
        # to a fresh close, so a close could
        # land without a durable started
        # marker and a re-entry could capture
        # a rival's reused number. Exhaustion
        # now leaks bounded instead of
        # closing.
        parent = os.path.dirname(self.state_path)

        class StartedFaultReceipt(dict):
            def __setitem__(self, key, value):
                if key == "started":
                    raise KeyboardInterrupt(
                        "started stamp preempted "
                        "(injected)")
                return super().__setitem__(key, value)

        class ReadFaultReceipt(dict):
            def get(self, key, default=None):
                raise KeyboardInterrupt(
                    "receipt read preempted "
                    "(injected)")

        for receipt in (StartedFaultReceipt(),
                        ReadFaultReceipt()):
            fd = os.open(
                parent,
                os.O_RDONLY | os.O_NONBLOCK
                | os.O_DIRECTORY | os.O_CLOEXEC)
            try:
                landed, _noted = NativeSupervisor \
                    ._close_descriptor_verified(
                        fd, _receipt=receipt)
                self.assertFalse(landed)
                # The descriptor leaks open; it
                # was never closed without a
                # durable started marker.
                os.fstat(fd)
            finally:
                os.close(fd)

    def test_r62_3_setup_slot_never_queues_twice(
            self):
        # r62-3 (Sol R46-3): a setup append
        # that landed before its interrupt
        # registered appended the number a
        # second time on retry, and the
        # drain closed both entries — the
        # second close capturing a rival
        # that reused the number between
        # the closes. The slot now
        # deduplicates and the drain closes
        # through per-candidate receipts.
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write",
               "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_close = os.close
        state = {"append_fired": False,
                 "return_fired": False,
                 "rival": None, "setup_fd": None}
        real_open = os.open

        def open_mock(path, flags, *a, **k):
            fd = real_open(path, flags, *a, **k)
            if state["setup_fd"] is None:
                state["setup_fd"] = fd
            return fd

        def close_mock(fd):
            if fd == state["setup_fd"] \
                    and state["rival"] is None:
                real_close(fd)
                state["rival"] = real_open(
                    parent,
                    os.O_RDONLY | os.O_NONBLOCK
                    | os.O_DIRECTORY | os.O_CLOEXEC)
                raise KeyboardInterrupt(
                    "setup close landed then "
                    "raised (injected)")
            return real_close(fd)

        import linecache
        mon = sys.monitoring
        mon.use_tool_id(4, "r62-3-probe")

        def on_line(code, lineno):
            if code.co_name == "_setup_open_dir" \
                    and not state["append_fired"]:
                text = linecache.getline(
                    code.co_filename, lineno).strip()
                if text == "appended = True":
                    state["append_fired"] = True
                    raise KeyboardInterrupt(
                        "append registration "
                        "preempted (injected)")

        def on_return(code, offset, retval):
            if code.co_name == "_setup_open_dir" \
                    and not state["return_fired"]:
                state["return_fired"] = True
                raise KeyboardInterrupt(
                    "setup return preempted "
                    "(injected)")

        def on_unwind(code, offset, exception):
            # The recovered-append raise (r62-4)
            # unwinds the setup open before any
            # return: the caller's assignment is
            # lost either way, and the drain is
            # what this test exercises.
            if code.co_name == "_setup_open_dir":
                state["return_fired"] = True

        mon.register_callback(
            4, mon.events.LINE, on_line)
        mon.register_callback(
            4, mon.events.PY_RETURN, on_return)
        mon.register_callback(
            4, mon.events.PY_UNWIND, on_unwind)
        mon.set_events(
            4, mon.events.LINE | mon.events.PY_RETURN
            | mon.events.PY_UNWIND)
        NativeSupervisor._durability_box_local.box = box
        NativeSupervisor._ambiguity_sink_local.box = sink
        NativeSupervisor._mutation_side_local.side = \
            "denial"
        try:
            try:
                with mock.patch.object(
                        os, "open", open_mock), \
                        mock.patch.object(
                            os, "close", close_mock):
                    with self.assertRaises(
                            KeyboardInterrupt):
                        NativeSupervisor._fsync_dir(
                            parent)
            finally:
                mon.set_events(4, 0)
                mon.free_tool_id(4)
        finally:
            NativeSupervisor._durability_box_local.box = \
                None
            NativeSupervisor._ambiguity_sink_local.box = \
                None
            NativeSupervisor._mutation_side_local.side = \
                None
        self.assertTrue(state["append_fired"])
        self.assertTrue(state["return_fired"])
        self.assertIsNotNone(state["rival"])
        # The rival at the reused number
        # survives the drain.
        os.fstat(state["rival"])
        real_close(state["rival"])

    def test_r62_4_recovered_append_surfaces_interrupt(
            self):
        # r62-4 (Sol R46-4): a setup append
        # interrupted once and recovered on
        # retry consulted its fault only
        # when every retry failed, so an
        # otherwise clean fsync reported
        # success for a cancelled call. The
        # recovered append now surfaces its
        # interrupt.
        body = (
            "import linecache, sys\n"
            "state = {'fired': False}\n"
            "def tracer(frame, event, arg):\n"
            "    if frame.f_code.co_name == "
            "'_setup_open_dir':\n"
            "        if event == 'line' and not "
            "state['fired']:\n"
            "            text = linecache.getline("
            "frame.f_code.co_filename, "
            "frame.f_lineno).strip()\n"
            "            if 'setup_fd_slot.append' "
            "in text:\n"
            "                state['fired'] = True\n"
            "                raise KeyboardInterrupt("
            "'setup append preempted "
            "(injected)')\n"
            "        return tracer\n"
            "    if frame.f_code.co_name == "
            "'_fsync_dir':\n"
            "        return tracer\n"
            "    return None\n"
            "sys.settrace(tracer)\n"
            "try:\n"
            "    run()\n"
            "finally:\n"
            "    sys.settrace(None)\n"
            "result['fired'] = state['fired']\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["fired"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")
        self.assertFalse(result["durable"])

    def test_r62_5_setup_scan_never_claims_foreign(
            self):
        # r62-5 (Sol R46-5): the setup reclaim
        # scan inferred ownership from a
        # single matching addition, so an
        # ordinary same-process open outside
        # the reclaim lock — landing while
        # the setup open was interrupted
        # before allocating — was queued and
        # closed as this call's descriptor.
        # No scan claim is made now.
        body = (
            "real_open = os.open\n"
            "state = {'foreign': None}\n"
            "def open_mock(path, flags, *a, **k):\n"
            "    if state['foreign'] is None:\n"
            "        state['foreign'] = real_open("
            "path, flags, *a, **k)\n"
            "        raise KeyboardInterrupt("
            "'setup open preempted before "
            "allocating (injected)')\n"
            "    return real_open(path, flags, "
            "*a, **k)\n"
            "with mock.patch.object(os, 'open', "
            "open_mock):\n"
            "    run()\n"
            "try:\n"
            "    os.fstat(state['foreign'])\n"
            "    result['foreign_open'] = True\n"
            "except OSError:\n"
            "    result['foreign_open'] = False\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["foreign_open"])
        self.assertEqual(
            result["raised"], "KeyboardInterrupt")

    def test_r62_5b_unstamped_slot_adoption_proven(
            self):
        # r62-5 (Sol R46-5, superseded by
        # r63-6): unstamped worker adoption
        # claimed an exactly-one
        # identity+flags match from a scan,
        # adopting a pin another supervisor
        # opened between lock windows.
        # Adoption now proves ownership by
        # construction: the dup2 lands on a
        # slot recorded before it runs, so
        # an unstamped slot is adopted and a
        # foreign pin opened in the window
        # is never claimed.
        body = (
            "real_dup2 = os.dup2\n"
            "real_lseek = os.lseek\n"
            "state = {'dups': 0, 'pin': None}\n"
            "def lseek_mock(fd, offset, whence):\n"
            "    if whence == os.SEEK_SET and "
            "offset > (1 << 40):\n"
            "        raise OSError(22, 'stamp "
            "refused (injected)')\n"
            "    return real_lseek(fd, offset, "
            "whence)\n"
            "def dup_mock(fd, slot, "
            "inheritable=True):\n"
            "    state['dups'] += 1\n"
            "    if state['dups'] == 1:\n"
            "        state['pin'] = "
            "NativeSupervisor._pin_dir(parent)\n"
            "        raise KeyboardInterrupt("
            "'dup preempted (injected)')\n"
            "    return real_dup2(fd, slot, "
            "inheritable=inheritable)\n"
            "with mock.patch.object(os, 'dup2', "
            "dup_mock), mock.patch.object("
            "os, 'lseek', lseek_mock):\n"
            "    run()\n"
            "pin_fd = state['pin']['fd']\n"
            "try:\n"
            "    os.fstat(pin_fd)\n"
            "    result['pin_open'] = True\n"
            "except OSError:\n"
            "    result['pin_open'] = False\n"
            "NativeSupervisor._unpin_dir("
            "state['pin'])\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["pin_open"])
        self.assertTrue(result["durable"])

    def test_r62_6_partial_snapshot_is_unknown(self):
        # r62-6 (Sol R46-6): both snapshot
        # helpers silently omitted a live
        # descriptor whose validation raised
        # a non-EBADF OSError, accepting a
        # partial baseline as complete; a
        # later successful validation then
        # presented the descriptor as new.
        # A partial snapshot is now unknown.
        import errno
        parent = os.path.dirname(self.state_path)
        held = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        real_fstat = os.fstat

        def fstat_mock(fd):
            if fd == held:
                raise OSError(
                    errno.EIO, "EIO (injected)")
            return real_fstat(fd)

        try:
            with mock.patch.object(
                    os, "fstat", fstat_mock):
                self.assertIsNone(
                    NativeSupervisor
                    ._open_fd_set_snapshot())
            snapshot = NativeSupervisor \
                ._open_fd_set_snapshot()
            self.assertIn(held, snapshot)
        finally:
            os.close(held)

    def test_r62_7_boxed_guard_never_overwritten(
            self):
        # r62-7 (Sol R46-7): guard recovery
        # retried dup without consulting the
        # box when its comparison was
        # temporarily unverifiable,
        # overwriting a proven live guard's
        # number and leaking it. The box is
        # now consulted before any re-dup.
        try:
            probe_ok = NativeSupervisor._kcmp_probe(0)
        except TypeError:
            probe_ok = NativeSupervisor._kcmp_probe()
        if not probe_ok:
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        # r63-6/8: the guard dup is a dup2 onto
        # a reserved slot, boxed before the
        # dup2 lands. Exactly one dup2 may run:
        # a second reservation would overwrite
        # the boxed slot and leak the first.
        real_dup2 = os.dup2
        state = {"dups": 0, "store_fired": False}
        real_store = NativeSupervisor._store_guard_box

        def dup2_mock(target, slot, inheritable=True):
            state["dups"] += 1
            return real_dup2(
                target, slot,
                inheritable=inheritable)

        def store_mock(box, guard):
            real_store(box, guard)
            if not state["store_fired"]:
                state["store_fired"] = True
                raise KeyboardInterrupt(
                    "guard store landed then "
                    "raised (injected)")

        box = {}
        try:
            with mock.patch.object(
                    os, "dup2", dup2_mock), \
                    mock.patch.object(
                        NativeSupervisor,
                        "_store_guard_box",
                        store_mock), \
                    mock.patch.object(
                        NativeSupervisor,
                        "_fd_same_description",
                        lambda *a, **k: None):
                guard = NativeSupervisor \
                    ._acquire_close_guard(fd, 0, box)
            self.assertIsNotNone(guard)
            self.assertEqual(state["dups"], 1)
            self.assertEqual(box.get("guard"), guard)
            os.close(guard)
        finally:
            os.close(fd)

    def test_r62_8_probe_never_closes_foreign_pipe(
            self):
        # r62-8 (Sol R46-8): probe pipe
        # recovery closed a foreign
        # thread's ordinary pipe pair when
        # it was the only two new FIFOs.
        # The probe now self-tests on a
        # witness descriptor and allocates
        # no pipe.
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        real_pipe = os.pipe
        state = {"calls": 0, "pair": None}

        def pipe_mock():
            state["calls"] += 1
            state["pair"] = real_pipe()
            raise KeyboardInterrupt(
                "probe pipe preempted (injected)")

        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        guard = os.dup(fd)
        NativeSupervisor._kcmp_state = None
        try:
            with mock.patch.object(
                    os, "pipe", pipe_mock):
                verdict = NativeSupervisor \
                    ._fd_same_description(fd, guard)
            self.assertIs(verdict, True)
            self.assertEqual(state["calls"], 0)
        finally:
            NativeSupervisor._kcmp_state = saved_state
            os.close(guard)
            os.close(fd)

    def test_r62_9_probe_leaks_no_pair(self):
        # r62-9 (Sol R46-9): a successfully
        # assigned probe pipe leaked when an
        # interrupt landed at the reclaim
        # lock exit before its cleanup
        # finally was installed. The probe
        # now allocates nothing.
        import platform

        if platform.machine() not in (
                "x86_64", "aarch64"):
            self.skipTest("no kcmp syscall number")
        saved_state = NativeSupervisor._kcmp_state
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        guard = os.dup(fd)
        real_lock = NativeSupervisor._fd_reclaim_lock
        state = {"fired": False}

        class LockWrapper:
            def acquire(self, *a, **k):
                return real_lock.acquire(*a, **k)

            def release(self):
                real_lock.release()
                if not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "lock exit preempted "
                        "(injected)")

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        before = NativeSupervisor \
            ._open_fd_set_snapshot()
        NativeSupervisor._kcmp_state = None
        NativeSupervisor._fd_reclaim_lock = \
            LockWrapper()
        try:
            verdict = NativeSupervisor \
                ._fd_same_description(fd, guard)
        finally:
            NativeSupervisor._fd_reclaim_lock = \
                real_lock
            NativeSupervisor._kcmp_state = saved_state
        after = NativeSupervisor \
            ._open_fd_set_snapshot()
        os.close(guard)
        os.close(fd)
        self.assertIs(verdict, True)
        self.assertEqual(after, before)

    def test_r62_10_stale_note_take_fault_preserved(
            self):
        # r62-10 (Sol R46-10): with a stale
        # note present on entry, an
        # interrupt inside the entry take
        # dropped against the stale note and
        # was discarded with it, so the
        # close reported clean. The take's
        # own fault now surfaces distinctly.
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        stale = KeyboardInterrupt("stale (injected)")
        fault = KeyboardInterrupt(
            "take clear preempted (injected)")

        class FaultyLocal:
            def __init__(self):
                self._noted = stale
                self.fired = False

            @property
            def noted(self):
                return self._noted

            @noted.setter
            def noted(self, value):
                if value is None and not self.fired:
                    self.fired = True
                    raise fault
                self._noted = value

        saved = NativeSupervisor._close_noted_local
        NativeSupervisor._close_noted_local = \
            FaultyLocal()
        try:
            landed, noted = NativeSupervisor \
                ._close_descriptor_verified(fd)
        finally:
            NativeSupervisor._close_noted_local = saved
        self.assertTrue(landed)
        self.assertIs(noted, fault)

    def test_r62_10b_finish_stamp_fault_merged(self):
        # r62-10 (Sol R46-10): an interrupt
        # at the first outcome-receipt store
        # in _finish was noted after
        # final_noted was computed, so the
        # close persisted None and reported
        # clean. Post-stamp notes now merge
        # into the receipt and the return.
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        fault = KeyboardInterrupt(
            "receipt stamp preempted (injected)")

        class StampFaultReceipt(dict):
            def __init__(self):
                super().__init__()
                self.fired = False

            def __setitem__(self, key, value):
                if key == "landed" and not self.fired:
                    self.fired = True
                    raise fault
                return super().__setitem__(key, value)

        receipt = StampFaultReceipt()
        landed, noted = NativeSupervisor \
            ._close_descriptor_verified(
                fd, _receipt=receipt)
        self.assertTrue(landed)
        self.assertIs(noted, fault)
        self.assertIs(receipt["noted"], fault)

    def test_r62_11_timed_acquire_never_strands_lock(
            self):
        # r62-11 (Sol R46-11): a timed
        # acquisition that succeeded and was
        # interrupted before returning
        # retried against its own hold and
        # returned False with the lock
        # stranded. The hold record now
        # adopts the landed acquisition.
        from opg.native_supervisor import \
            _FsyncWorker
        worker = _FsyncWorker(
            target=lambda: None,
            done=threading.Event(), outcome={})
        real_lock = threading.RLock() if hasattr(
            worker._claim_lock, "_is_owned") \
            else threading.Lock()
        state = {"fired": False}

        class FaultyLock:
            def acquire(self, timeout=None):
                acquired = real_lock.acquire(
                    timeout=timeout)
                if acquired and not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "acquire landed then raised "
                        "(injected)")
                return acquired

            def release(self):
                return real_lock.release()

            def _is_owned(self):
                return real_lock._is_owned()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        worker._claim_lock = FaultyLock()
        acquired = worker._acquire_claim_lock_bounded()
        self.assertTrue(acquired)
        worker._release_claim_lock()
        # Cross-thread proof (Sol R47 note): a
        # same-thread reacquisition passes even
        # with an outstanding reentrant count, so
        # prove another thread can acquire.
        acquired_other = {}

        def other_thread():
            acquired_other["ok"] = real_lock.acquire(
                timeout=2)
            if acquired_other["ok"]:
                real_lock.release()

        thread = threading.Thread(
            target=other_thread)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acquired_other.get("ok"))

    def test_r62_12_refusal_never_blocks_harvest(
            self):
        # r62-12 (Sol R46-12): harvest
        # re-drive entered _refuse(), which
        # took the claim lock without a
        # timeout while a bootstrap was
        # paused holding it, blocking the
        # harvest cycle forever. The refusal
        # lock is now bounded.
        from opg.native_supervisor import \
            _FsyncWorker
        worker = _FsyncWorker(
            target=lambda: None,
            done=threading.Event(), outcome={})
        worker._state = "launching"
        worker._grace_waited = True
        worker._claim_lock.acquire()
        result = {}

        def drive():
            try:
                result["state"] = worker.start()
            except BaseException as exc:
                result["state"] = type(exc).__name__

        thread = threading.Thread(target=drive)
        try:
            with mock.patch(
                    "_thread.start_new_thread",
                    side_effect=RuntimeError(
                        "can't start new thread")):
                thread.start()
                thread.join(5)
            self.assertFalse(thread.is_alive())
            self.assertEqual(
                result.get("state"), "launching")
        finally:
            worker._claim_lock.release()
            thread.join(5)

    def test_r62_13_claimed_bootstrap_always_terminal(
            self):
        # r62-13 (Sol R46-13): an interrupt
        # after the claim loop exited and
        # before the target's try/finally
        # was installed exited the bootstrap
        # with the token published and no
        # terminal outcome. The terminal
        # guarantee now stamps the outcome
        # from the token on every exit.
        import linecache
        import sys
        from opg.native_supervisor import \
            _FsyncWorker
        import inspect
        done = threading.Event()
        worker = _FsyncWorker(
            target=lambda: None,
            done=done, outcome={})
        source_lines, start = inspect.getsourcelines(
            _FsyncWorker._bootstrap)
        target_line = None
        for offset, line in enumerate(source_lines):
            if "if claim_error is not None:" in line:
                for back in range(offset - 1, -1, -1):
                    if "owner = self._claimed" \
                            in source_lines[back]:
                        target_line = start + back
                        break
                break
        self.assertIsNotNone(target_line)
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    _FsyncWorker._bootstrap.__code__:
                if event == "line" \
                        and frame.f_lineno \
                        == target_line \
                        and worker._claimed \
                        and not state["fired"]:
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "owner derivation "
                        "preempted (injected)")
                return tracer
            return None

        threading.settrace(tracer)
        try:
            thread = threading.Thread(
                target=worker._bootstrap)
            thread.start()
            thread.join(10)
        finally:
            threading.settrace(None)
        self.assertFalse(thread.is_alive())
        self.assertTrue(state["fired"])
        self.assertTrue(worker._terminal_outcome)
        self.assertTrue(worker._owner_terminal)
        self.assertTrue(done.is_set())

    def test_r62_14_post_run_boundary_releases_flock(
            self):
        # r62-14 (Sol R46-14): an interrupt
        # at the post-run locals (after the
        # runner returned, outside every
        # guard) exited the started run
        # with its flock held. The run's
        # escape guard now releases on any
        # boundary.
        import linecache
        import sys
        supervisor = self.supervisor()
        self.assertEqual(
            supervisor.status()["state"], "idle")
        lease = supervisor.acquire_lease(
            horizon_ticks=4)
        lock_path = supervisor._lock._path
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name in (
                    "_execute", "_execute_inner"):
                if event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text == "clock_fault = False":
                        state["fired"] = True
                        sys.settrace(None)
                        raise KeyboardInterrupt(
                            "post-run boundary "
                            "preempted (injected)")
                return tracer
            return None

        runner = self.world.make_runner()

        sys.settrace(tracer)
        try:
            with self.assertRaises(KeyboardInterrupt):
                lease.run(runner, timeout_seconds=30)
        finally:
            sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertFalse(supervisor._lock.held)
        self._assert_rival_can_flock(lock_path)

    def test_r62_15_incomplete_release_never_success(
            self):
        # r62-15 (Sol R46-15): a normal run
        # reported success while its flock
        # release was incomplete — the
        # finally ignored _release_lock's
        # result. The incomplete release
        # now surfaces distinctly.
        import errno
        from opg.native_supervisor import \
            ReleaseIncompleteError
        supervisor = self.supervisor()
        self.assertEqual(
            supervisor.status()["state"], "idle")
        lease = supervisor.acquire_lease(
            horizon_ticks=4)

        runner = self.world.make_runner()

        with mock.patch.object(
                supervisor._lock, "release",
                side_effect=OSError(
                    errno.EIO,
                    "release identity failing "
                    "(injected)")):
            with self.assertRaises(
                    ReleaseIncompleteError):
                lease.run(runner, timeout_seconds=30)
        # The incomplete release was recorded
        # for reaping: the next lock
        # observation retries it and frees
        # the flock once identity checks
        # succeed again.
        self.assertFalse(supervisor._lock.held)

    def test_r62_16_pin_rollback_owns_descriptor(
            self):
        # r62-16 (Sol R46-16): pin
        # acquisition ran the open before
        # its rollback try, so an interrupt
        # at the entry initialization lost
        # the open descriptor with no
        # rollback owning it. The entry and
        # rollback now precede the open.
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        before = NativeSupervisor \
            ._open_fd_set_snapshot()
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == \
                    "_pin_dir_locked":
                if event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text in (
                            "entry = None",
                            'entry["fd"] = fd'):
                        state["fired"] = True
                        sys.settrace(None)
                        raise KeyboardInterrupt(
                            "pin entry preempted "
                            "(injected)")
                return tracer
            return None

        sys.settrace(tracer)
        try:
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._pin_dir(parent)
        finally:
            sys.settrace(None)
        self.assertTrue(state["fired"])
        after = NativeSupervisor \
            ._open_fd_set_snapshot()
        self.assertEqual(after, before)
        self.assertEqual(
            NativeSupervisor._pin_stack_snapshot(), [])

    def test_r62_17_unpin_derives_removal(self):
        # r62-17 (Sol R46-17): an interrupt
        # after the stack deletion landed
        # but before the removed flag
        # stored made the retry see no entry
        # and skip the close, deleting the
        # ownership record and losing the
        # descriptor. Removal is now
        # derived from the stack state.
        parent = os.path.dirname(self.state_path)

        class FaultyStack(list):
            def __init__(self):
                super().__init__()
                self.fired = False

            def __delitem__(self, index):
                super().__delitem__(index)
                if not self.fired:
                    self.fired = True
                    raise KeyboardInterrupt(
                        "removal landed then raised "
                        "(injected)")

        stack = FaultyStack()
        local = NativeSupervisor._pinned_dir_local
        saved = getattr(local, "stack", None)
        local.stack = stack
        try:
            pin = NativeSupervisor._pin_dir(parent)
            pin_fd = pin["fd"]
            NativeSupervisor._unpin_dir(pin)
            self.assertEqual(len(stack), 0)
            with self.assertRaises(OSError):
                os.fstat(pin_fd)
        finally:
            local.stack = saved

    def test_r63_1_second_run_never_releases_flock(
            self):
        # r63-1 (Sol R47-1): a second Lease.run()
        # during an active run was rejected as
        # consumed, but the run escape guard saw
        # the shared lease token owning the flock
        # and released it under the active runner.
        # The escape guard now answers to the
        # per-invocation run token.
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease(
            horizon_ticks=4)
        entered = threading.Event()
        release = threading.Event()
        outcome = {}

        def runner(guard):
            entered.set()
            release.wait(10)
            return self.world.make_runner()(guard)

        def drive():
            try:
                outcome["result"] = lease.run(
                    runner, timeout_seconds=30)
            except BaseException as exc:
                outcome["error"] = exc

        thread = threading.Thread(target=drive)
        thread.start()
        try:
            self.assertTrue(entered.wait(10))
            with self.assertRaises(SupervisorError):
                lease.run(
                    self.world.make_runner(),
                    timeout_seconds=30)
            # The active runner still owns the
            # flock: a rival cannot flock the
            # lock file.
            self.assertTrue(supervisor._lock.held)
            rival = self.supervisor()
            with self.assertRaises(
                    (LeaseUnavailable,
                     QuarantinedError)):
                rival.acquire_lease(horizon_ticks=4)
        finally:
            release.set()
            thread.join(15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(
            outcome["result"]["cleanup_status"],
            "complete")
        self.assertEqual(
            supervisor.status()["state"], "idle")

    def test_r63_2_stale_run_cannot_mark_newer_lease(
            self):
        # r63-2 (Sol R47-2): mark_release_
        # incomplete marked whichever hold was
        # currently registered, so a resumed old
        # run could mark a newer lease's hold for
        # reaping. The mark now binds to the
        # releasing run's token.
        from opg.native_supervisor import _HostLock
        lock = _HostLock(self.lock_path)
        token_a = lock.acquire()
        self.assertIsNotNone(token_a)
        lock.release(token_a)
        self.assertFalse(lock.held)
        token_b = lock.acquire()
        self.assertIsNotNone(token_b)
        import inspect
        scoped = len(inspect.signature(
            lock.mark_release_incomplete
        ).parameters) > 0

        def mark(token):
            if scoped:
                lock.mark_release_incomplete(token)
            else:
                lock.mark_release_incomplete()

        try:
            mark(token_a)
            self.assertFalse(lock._release_incomplete)
            mark(token_b)
            self.assertTrue(lock._release_incomplete)
        finally:
            lock.release(token_b)

    def test_r63_3_fallback_restores_resting_offset(
            self):
        # r63-3 (Sol R47-3): the fallback close
        # sampled the shared description's offset
        # before taking the reclaim lock, so it
        # could restore another operation's
        # temporary sentinel as the resting
        # offset. Identity is now captured
        # inside the lock.
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        stamped = threading.Event()
        restore_now = threading.Event()
        outcome = {}

        def stamper():
            with NativeSupervisor._fd_reclaim_lock:
                os.lseek(pin_fd, 424242, os.SEEK_SET)
                stamped.set()
                restore_now.wait(10)
                os.lseek(pin_fd, 0, os.SEEK_SET)

        def closer():
            dup_fd = os.dup(pin_fd)
            outcome["dup"] = dup_fd
            outcome["landed"] = NativeSupervisor \
                ._close_descriptor_verified(dup_fd)[0]

        stamp_thread = threading.Thread(
            target=stamper)
        close_thread = threading.Thread(
            target=closer)
        try:
            stamp_thread.start()
            self.assertTrue(stamped.wait(10))
            close_thread.start()
            # Give the close time to sample (the
            # pre-fix capture ran before the lock)
            # and block on the reclaim lock.
            close_thread.join(0.5)
            restore_now.set()
            stamp_thread.join(10)
            close_thread.join(10)
            self.assertFalse(close_thread.is_alive())
            self.assertTrue(outcome["landed"])
            self.assertEqual(
                os.lseek(pin_fd, 0, os.SEEK_CUR), 0)
        finally:
            restore_now.set()
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._unpin_dir(pin)

    def test_r63_4_post_stamp_interrupt_restores(
            self):
        # r63-4 (Sol R47-4): an interrupt at the
        # first statement after the fallback
        # stamp verified left the shared offset
        # stamped, and the started receipt
        # blocked reclaim of the still-open
        # duplicate. The receipt now records
        # the stamp proof before the stamp, so
        # re-entry proves and reclaims it.
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == \
                    "_close_descriptor_verified":
                if event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text in (
                            "if sentinel is not None:",
                            "if stamped_identity "
                            "is not None:"):
                        state["fired"] = True
                        sys.settrace(None)
                        raise KeyboardInterrupt(
                            "post-stamp boundary "
                            "preempted (injected)")
                return tracer
            return None

        receipt = {}
        try:
            dup_fd = os.dup(pin_fd)
            sys.settrace(tracer)
            try:
                with self.assertRaises(
                        KeyboardInterrupt):
                    NativeSupervisor \
                        ._close_descriptor_verified(
                            dup_fd, _receipt=receipt)
            finally:
                sys.settrace(None)
            self.assertTrue(state["fired"])
            # Re-entry with the same receipt
            # reclaims the duplicate and leaves
            # the resting offset restored.
            landed, _noted = NativeSupervisor \
                ._close_descriptor_verified(
                    dup_fd, _receipt=receipt)
            self.assertTrue(landed)
            with self.assertRaises(OSError):
                os.fstat(dup_fd)
            self.assertEqual(
                os.lseek(pin_fd, 0, os.SEEK_CUR), 0)
        finally:
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._unpin_dir(pin)

    def test_r63_5_restore_handle_close_reclaimed(
            self):
        # r63-5 (Sol R47-5): the fallback close's
        # restore handle closed single-attempt;
        # an interrupt before it landed discarded
        # the known fd. The handle now closes
        # verified through its own receipt,
        # recorded on the target receipt.
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        real_close = os.close
        real_dup = os.dup
        real_dup2 = os.dup2
        state = {"restore_fd": None, "faults": 0}

        def dup_spy(fd):
            result = real_dup(fd)
            if state["restore_fd"] is None:
                state["restore_fd"] = result
            return result

        def dup2_spy(target, slot, inheritable=True):
            if state["restore_fd"] is None:
                state["restore_fd"] = slot
            return real_dup2(
                target, slot,
                inheritable=inheritable)

        def close_fault(fd):
            if fd == state["restore_fd"] \
                    and state["faults"] < 3:
                state["faults"] += 1
                raise KeyboardInterrupt(
                    "restore close preempted "
                    "(injected)")
            return real_close(fd)

        receipt = {}
        try:
            dup_fd = real_dup(pin_fd)
            with mock.patch.object(
                    os, "dup", dup_spy), \
                    mock.patch.object(
                        os, "dup2", dup2_spy), \
                    mock.patch.object(
                        os, "close", close_fault):
                landed, _noted = NativeSupervisor \
                    ._close_descriptor_verified(
                        dup_fd, _receipt=receipt)
                # Re-entry reclaims the recorded
                # restore handle if it survived.
                NativeSupervisor \
                    ._close_descriptor_verified(
                        dup_fd, _receipt=receipt)
            self.assertTrue(landed)
            self.assertIsNotNone(state["restore_fd"])
            with self.assertRaises(OSError):
                os.fstat(state["restore_fd"])
            self.assertEqual(
                os.lseek(pin_fd, 0, os.SEEK_CUR), 0)
        finally:
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._unpin_dir(pin)

    def test_r63_6_guard_scan_never_claims_foreign(
            self):
        # r63-6 (Sol R47-6): guard recovery
        # claimed any new alias of the target
        # description, including a foreign dup
        # created outside the reclaim lock while
        # the supervisor's dup never allocated.
        # The guard now dups onto a reserved
        # slot recorded before dup2, so only
        # this acquisition's dup2 can produce
        # the guard.
        try:
            probe_ok = NativeSupervisor._kcmp_probe(0)
        except TypeError:
            probe_ok = NativeSupervisor._kcmp_probe()
        if not probe_ok:
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        real_dup = os.dup
        real_dup2 = os.dup2
        state = {"foreign": None, "fired": False}

        def foreign_once():
            if not state["fired"]:
                state["fired"] = True
                state["foreign"] = real_dup(fd)
                raise KeyboardInterrupt(
                    "dup preempted before "
                    "allocation (injected)")

        def dup_fault(target):
            foreign_once()
            return real_dup(target)

        def dup2_fault(target, slot,
                       inheritable=True):
            foreign_once()
            return real_dup2(
                target, slot,
                inheritable=inheritable)

        guard = None
        try:
            with mock.patch.object(
                    os, "dup", dup_fault), \
                    mock.patch.object(
                        os, "dup2", dup2_fault):
                guard = NativeSupervisor \
                    ._acquire_close_guard(fd, 0, {})
            self.assertIsNotNone(state["foreign"])
            # The foreign alias was never claimed
            # or closed, and is not the guard.
            os.fstat(state["foreign"])
            self.assertIsNotNone(guard)
            self.assertNotEqual(
                guard, state["foreign"])
            self.assertIs(
                NativeSupervisor
                ._fd_same_description(guard, fd),
                True)
        finally:
            if guard is not None:
                try:
                    os.close(guard)
                except OSError:
                    pass
            if state["foreign"] is not None:
                try:
                    os.close(state["foreign"])
                except OSError:
                    pass
            os.close(fd)

    def test_r63_6b_restore_scan_never_claims_foreign(
            self):
        # r63-6 (Sol R47-6), restore path: the
        # fallback restore scan claimed a foreign
        # alias carrying the sentinel and closed
        # it as the restore handle. The handle
        # now dups onto a reserved slot recorded
        # before dup2.
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        saved_state = NativeSupervisor._kcmp_state
        NativeSupervisor._kcmp_state = False
        real_dup = os.dup
        real_dup2 = os.dup2
        state = {"foreign": None, "fired": False}

        def foreign_once(target):
            if not state["fired"]:
                state["fired"] = True
                state["foreign"] = real_dup(target)
                raise KeyboardInterrupt(
                    "restore dup preempted "
                    "(injected)")

        def dup_fault(target):
            foreign_once(target)
            return real_dup(target)

        def dup2_fault(target, slot,
                       inheritable=True):
            foreign_once(target)
            return real_dup2(
                target, slot,
                inheritable=inheritable)

        try:
            dup_fd = real_dup(pin_fd)
            with mock.patch.object(
                    os, "dup", dup_fault), \
                    mock.patch.object(
                        os, "dup2", dup2_fault):
                landed, _noted = NativeSupervisor \
                    ._close_descriptor_verified(dup_fd)
            self.assertTrue(landed)
            self.assertIsNotNone(state["foreign"])
            try:
                os.fstat(state["foreign"])
            except OSError:
                self.fail(
                    "foreign alias was closed")
            with self.assertRaises(OSError):
                os.fstat(dup_fd)
            self.assertEqual(
                os.lseek(pin_fd, 0, os.SEEK_CUR), 0)
        finally:
            if state["foreign"] is not None:
                try:
                    os.close(state["foreign"])
                except OSError:
                    pass
            NativeSupervisor._kcmp_state = saved_state
            NativeSupervisor._unpin_dir(pin)

    def test_r63_7_eintr_exhaustion_snapshot_unknown(
            self):
        # r63-7 (Sol R47-7): a live descriptor
        # whose fstat validation exhausted EINTR
        # retries was omitted from a supposedly
        # complete snapshot, then presented as
        # new by the next scan. EINTR exhaustion
        # now marks the snapshot unknown.
        import errno
        parent = os.path.dirname(self.state_path)
        held = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        real_fstat = os.fstat

        def fstat_mock(fd):
            if fd == held:
                raise OSError(
                    errno.EINTR, "EINTR (injected)")
            return real_fstat(fd)

        try:
            with mock.patch.object(
                    os, "fstat", fstat_mock):
                self.assertIsNone(
                    NativeSupervisor
                    ._open_fd_set_snapshot())
            snapshot = NativeSupervisor \
                ._open_fd_set_snapshot()
            self.assertIn(held, snapshot)
        finally:
            os.close(held)

    def test_r63_8_boxed_guard_survives_scan_recovery(
            self):
        # r63-8 (Sol R47-8): in-lock scan
        # recovery overwrote a boxed guard with
        # an earlier unboxed dup. The guard now
        # occupies a reserved slot boxed before
        # dup2: a dup2 that lands and then
        # faults recovers the same slot, with
        # exactly one allocation and no leak.
        try:
            probe_ok = NativeSupervisor._kcmp_probe(0)
        except TypeError:
            probe_ok = NativeSupervisor._kcmp_probe()
        if not probe_ok:
            self.skipTest("kcmp unavailable")
        parent = os.path.dirname(self.state_path)
        fd = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        real_dup = os.dup
        real_dup2 = os.dup2
        state = {"allocations": 0, "fired": False}

        def dup_fault(target):
            state["allocations"] += 1
            result = real_dup(target)
            if not state["fired"]:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "dup landed then raised "
                    "(injected)")
            return result

        def dup2_fault(target, slot,
                       inheritable=True):
            state["allocations"] += 1
            result = real_dup2(
                target, slot,
                inheritable=inheritable)
            if not state["fired"]:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "dup2 landed then raised "
                    "(injected)")
            return result

        before = NativeSupervisor \
            ._open_fd_set_snapshot()
        box = {}
        guard = None
        try:
            with mock.patch.object(
                    os, "dup", dup_fault), \
                    mock.patch.object(
                        os, "dup2", dup2_fault), \
                    mock.patch.object(
                        NativeSupervisor,
                        "_fd_same_description",
                        lambda *a, **k: None):
                guard = NativeSupervisor \
                    ._acquire_close_guard(fd, 0, box)
            self.assertIsNotNone(guard)
            self.assertEqual(state["allocations"], 1)
            self.assertEqual(box.get("guard"), guard)
            os.close(guard)
            guard = None
            after = NativeSupervisor \
                ._open_fd_set_snapshot()
            self.assertEqual(after, before)
        finally:
            if guard is not None:
                os.close(guard)
            os.close(fd)

    def test_r63_9_setup_assigned_fd_never_lost(
            self):
        # r63-9 (Sol R47-9): an interrupt after
        # the setup open assigned fd but before
        # the slot publication began lost the
        # descriptor. Publication now guards the
        # whole open-to-slot window.
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        before = NativeSupervisor \
            ._open_fd_set_snapshot()
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == \
                    "_setup_open_dir":
                if event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text == "appended = False":
                        state["fired"] = True
                        sys.settrace(None)
                        raise KeyboardInterrupt(
                            "setup handoff preempted "
                            "(injected)")
                return tracer
            return None

        sys.settrace(tracer)
        try:
            try:
                NativeSupervisor._fsync_dir(parent)
            except BaseException:
                pass
        finally:
            sys.settrace(None)
        self.assertTrue(state["fired"])
        NativeSupervisor._fsync_dir(parent)
        after = NativeSupervisor \
            ._open_fd_set_snapshot()
        self.assertEqual(after - before, set())

    def test_r63_10_append_exhaustion_single_close(
            self):
        # r63-10 (Sol R47-10): setup append
        # exhaustion closed the fd directly
        # while its number stayed in the slot,
        # so the drain closed a rival that
        # reused the number. Exhaustion now
        # closes through the drain receipt.
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        state = {"append_faults": 0, "rival": None}
        real_open = os.open
        mon = sys.monitoring
        mon.use_tool_id(5, "r63-10-probe")

        def on_line(code, lineno):
            if code.co_name in (
                    "_setup_open_dir",
                    "_close_dir_fd_step"):
                text = linecache.getline(
                    code.co_filename, lineno).strip()
                if text == "appended = True" \
                        and state["append_faults"] < 8:
                    state["append_faults"] += 1
                    raise KeyboardInterrupt(
                        "append landed then "
                        "raised (injected)")
                if text.startswith(
                        "for candidate in "
                        "list(setup_fd_slot)") \
                        and state["rival"] is None \
                        and state["append_faults"] >= 8:
                    state["rival"] = real_open(
                        parent,
                        os.O_RDONLY
                        | os.O_DIRECTORY)

        mon.register_callback(
            5, mon.events.LINE, on_line)
        mon.set_events(5, mon.events.LINE)
        try:
            try:
                NativeSupervisor._fsync_dir(parent)
            except BaseException:
                pass
        finally:
            mon.set_events(5, 0)
            mon.free_tool_id(5)
        self.assertEqual(state["append_faults"], 8)
        self.assertIsNotNone(state["rival"])
        try:
            # The drain replayed the exhaustion
            # receipt instead of closing the
            # rival's reused number.
            try:
                os.fstat(state["rival"])
            except OSError:
                self.fail(
                    "drain closed the rival's "
                    "reused number")
        finally:
            try:
                os.close(state["rival"])
            except OSError:
                pass

    def test_r63_11_release_fault_keeps_hold_record(
            self):
        # r63-11 (Sol R47-11): claim-lock cleanup
        # cleared the hold record after a
        # faulted release, stranding the RLock.
        # The record now clears only once
        # ownership is proven gone.
        from opg.native_supervisor import \
            _FsyncWorker
        worker = _FsyncWorker(
            target=lambda: None,
            done=threading.Event(), outcome={})
        real_lock = threading.RLock()
        state = {"release_faults": 0}

        class FaultyLock:
            def acquire(self, timeout=None):
                return real_lock.acquire(
                    timeout=timeout)

            def release(self):
                if state["release_faults"] < 2:
                    state["release_faults"] += 1
                    raise KeyboardInterrupt(
                        "release preempted "
                        "(injected)")
                return real_lock.release()

            def _is_owned(self):
                return real_lock._is_owned()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        worker._claim_lock = FaultyLock()
        self.assertTrue(
            worker._acquire_claim_lock_bounded())
        worker._release_claim_lock()
        acquired = {}

        def other_thread():
            acquired["ok"] = real_lock.acquire(
                timeout=2)
            if acquired["ok"]:
                real_lock.release()

        thread = threading.Thread(
            target=other_thread)
        thread.start()
        thread.join(5)
        self.assertFalse(thread.is_alive())
        self.assertTrue(acquired.get("ok"))

    def test_r63_11b_bootstrap_handoff_releases(
            self):
        # r63-11 (Sol R47-11): with another
        # bootstrap already claimed, an interrupt
        # after timed acquisition returned but
        # before the release guard started
        # stranded the claim lock. Acquisition
        # now arms its release immediately.
        import linecache
        import sys
        from opg.native_supervisor import \
            _FsyncWorker
        worker = _FsyncWorker(
            target=lambda: None,
            done=threading.Event(), outcome={})
        worker._claimed = object()
        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    _FsyncWorker._bootstrap.__code__:
                if event == "line" \
                        and not state["fired"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text == "if not acquired:":
                        state["fired"] = True
                        raise KeyboardInterrupt(
                            "claim handoff preempted "
                            "(injected)")
                return tracer
            return None

        # Keep the bootstrap thread alive
        # after _bootstrap returns: a dead
        # thread's ident can be reused by
        # the probing thread, and an RLock
        # stranded under the dead ident
        # would then read as re-entrant
        # instead of held.
        bootstrap_done = threading.Event()
        release_thread = threading.Event()

        def run_bootstrap():
            try:
                worker._bootstrap()
            finally:
                bootstrap_done.set()
                release_thread.wait(10)

        threading.settrace(tracer)
        try:
            thread = threading.Thread(
                target=run_bootstrap)
            thread.start()
            self.assertTrue(
                bootstrap_done.wait(10))
        finally:
            threading.settrace(None)
        self.assertTrue(state["fired"])
        acquired = {}

        def other_thread():
            acquired["ok"] = \
                worker._claim_lock.acquire(
                    timeout=2)
            if acquired["ok"]:
                worker._claim_lock.release()

        other = threading.Thread(
            target=other_thread)
        other.start()
        other.join(5)
        try:
            self.assertFalse(other.is_alive())
            self.assertTrue(acquired.get("ok"))
        finally:
            release_thread.set()
            thread.join(10)

    def test_r63_12_acquire_interrupt_surfaces(
            self):
        # r63-12 (Sol R47-12): the timed-acquire
        # retry absorbed an interrupt and
        # returned clean success, so a cancelled
        # fsync reported clean completion. The
        # absorbed fault now folds into the
        # bootstrap outcome.
        from opg.native_supervisor import \
            _FsyncWorker
        done = threading.Event()
        outcome = {}
        calls = {"target": 0}

        def target():
            calls["target"] += 1

        worker = _FsyncWorker(
            target=target, done=done,
            outcome=outcome)
        real_lock = threading.RLock()
        fault = KeyboardInterrupt(
            "timed acquire preempted (injected)")
        state = {"fired": False}

        class FaultyLock:
            def acquire(self, timeout=None):
                if not state["fired"]:
                    state["fired"] = True
                    raise fault
                return real_lock.acquire(
                    timeout=timeout)

            def release(self):
                return real_lock.release()

            def _is_owned(self):
                return real_lock._is_owned()

            def __enter__(self):
                self.acquire()
                return self

            def __exit__(self, *a):
                self.release()
                return False

        worker._claim_lock = FaultyLock()
        worker._bootstrap()
        self.assertTrue(state["fired"])
        self.assertTrue(worker._terminal_outcome)
        self.assertTrue(done.is_set())
        recorded = outcome.get("error") \
            or worker._outcome_error
        self.assertIs(recorded, fault)
        # The claim still resolves and the
        # target runs; the recorded fault is
        # what keeps the fsync from reporting
        # clean completion evidence.
        self.assertEqual(calls["target"], 1)

    def test_r63_13_claimed_bootstrap_terminal_windows(
            self):
        # r63-13 (Sol R47-13): interrupts at the
        # claim-loop exit, the post-loop try
        # boundary, and the terminal finally's
        # first statement escaped with a
        # published token and no terminal flags.
        # The claim loop now runs inside the
        # terminal guard, whose locals are
        # pre-initialized, with a frame-death
        # backstop.
        import inspect
        import linecache
        import sys
        from opg.native_supervisor import \
            _FsyncWorker
        source_lines, start = inspect.getsourcelines(
            _FsyncWorker._bootstrap)

        def find_line(needle, after=0):
            for offset in range(after, len(source_lines)):
                if needle in source_lines[offset]:
                    return start + offset
            return None

        # Window A: the claim-loop break after
        # the token is published.
        claim_store = find_line(
            "self._claimed = claim_token")
        break_line = find_line(
            "break", claim_store - start)
        # Window B: the first statement of the
        # terminal finally.
        finally_line = None
        for offset in range(
                len(source_lines) - 1, -1, -1):
            if source_lines[offset].strip() \
                    == "finally:":
                finally_line = start + offset + 1
                break
        self.assertIsNotNone(break_line)
        self.assertIsNotNone(finally_line)
        for target_line in (break_line, finally_line):
            with self.subTest(line=target_line):
                done = threading.Event()
                worker = _FsyncWorker(
                    target=lambda: None,
                    done=done, outcome={})
                state = {"fired": False}

                def tracer(frame, event, arg):
                    if frame.f_code is \
                            _FsyncWorker \
                            ._bootstrap.__code__:
                        if event == "line" \
                                and frame.f_lineno \
                                == target_line \
                                and worker._claimed \
                                and not state["fired"]:
                            state["fired"] = True
                            raise KeyboardInterrupt(
                                "terminal window "
                                "preempted "
                                "(injected)")
                        return tracer
                    return None

                threading.settrace(tracer)
                try:
                    thread = threading.Thread(
                        target=getattr(
                            worker,
                            "_bootstrap_entry",
                            worker._bootstrap))
                    thread.start()
                    thread.join(10)
                finally:
                    threading.settrace(None)
                self.assertFalse(thread.is_alive())
                self.assertTrue(state["fired"])
                self.assertTrue(
                    worker._terminal_outcome)
                self.assertTrue(done.is_set())

    def test_r63_14_duplicate_never_publishes_terminal(
            self):
        # r63-14 (Sol R47-14): a duplicate
        # bootstrap whose claim failed published
        # a terminal outcome while the real
        # owner was still running its target.
        # Terminal publication now requires the
        # claim token or a lock-taken
        # cancellation.
        import linecache
        import sys
        from opg.native_supervisor import \
            _FsyncWorker
        done = threading.Event()
        outcome = {}
        target_entered = threading.Event()
        target_release = threading.Event()

        def target():
            target_entered.set()
            target_release.wait(10)

        worker = _FsyncWorker(
            target=target, done=done,
            outcome=outcome)
        paused = threading.Event()
        resume = threading.Event()
        state = {"paused": False}

        def tracer(frame, event, arg):
            if frame.f_code is \
                    _FsyncWorker._bootstrap.__code__ \
                    and threading.current_thread() \
                    is thread_a:
                if event == "line" \
                        and not state["paused"]:
                    text = linecache.getline(
                        frame.f_code.co_filename,
                        frame.f_lineno).strip()
                    if text.startswith(
                            "self._fail_claim("):
                        state["paused"] = True
                        paused.set()
                        resume.wait(10)
                return tracer
            return None

        thread_a = threading.Thread(
            target=worker._bootstrap)
        thread_b = threading.Thread(
            target=worker._bootstrap)
        worker._claim_lock.acquire()
        threading.settrace(tracer)
        try:
            thread_a.start()
            self.assertTrue(paused.wait(15))
            worker._claim_lock.release()
            thread_b.start()
            self.assertTrue(target_entered.wait(10))
            resume.set()
            thread_a.join(10)
            self.assertFalse(thread_a.is_alive())
            # The owner is still inside its
            # target: no terminal outcome may
            # be published yet.
            self.assertFalse(worker._terminal_outcome)
            self.assertFalse(done.is_set())
        finally:
            resume.set()
            target_release.set()
            threading.settrace(None)
        thread_b.join(10)
        self.assertFalse(thread_b.is_alive())
        self.assertTrue(worker._terminal_outcome)
        self.assertTrue(done.is_set())
        self.assertNotIn("error", outcome)

    def test_r63_15_orphan_pin_survives_close_fault(
            self):
        # r63-15 (Sol R47-15): orphan pin
        # cleanup deleted the stack entry before
        # the verified close, so an interrupt
        # there lost the fd for every retry. The
        # entry now stays reachable (marked
        # closing) until its close lands.
        parent = os.path.dirname(self.state_path)
        pins_before = NativeSupervisor \
            ._pin_stack_snapshot()
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        real_close = NativeSupervisor \
            ._close_descriptor_verified
        state = {"faults": 0}

        def close_fault(fd, *args, **kwargs):
            if fd == pin_fd and state["faults"] < 1:
                state["faults"] += 1
                raise KeyboardInterrupt(
                    "orphan close preempted "
                    "(injected)")
            return real_close(fd, *args, **kwargs)

        with mock.patch.object(
                NativeSupervisor,
                "_close_descriptor_verified",
                close_fault):
            # The bounded release retries past
            # the faulted close, reclaims the
            # tombstone, and propagates the
            # noted interrupt.
            with self.assertRaises(
                    KeyboardInterrupt):
                NativeSupervisor \
                    ._release_pin_bounded(
                        None, pins_before)
        with self.assertRaises(OSError):
            os.fstat(pin_fd)
        stack = NativeSupervisor \
            ._pin_stack_snapshot()
        self.assertEqual(
            [e for e in stack
             if e not in pins_before], [])

    def test_r63_16_unpin_receipt_exhaustion_no_close(
            self):
        # r63-16 (Sol R47-16): receipt
        # installation exhaustion let unpin
        # close with no receipt; a retry then
        # closed a rival that reused the number.
        # Exhaustion now raises with the entry
        # and fd intact for the retry.
        parent = os.path.dirname(self.state_path)
        pin = NativeSupervisor._pin_dir(parent)
        pin_fd = pin["fd"]
        state = {"faults": 0}

        class FaultyEntry(dict):
            def get(self, key, default=None):
                if key == "_close_receipt" \
                        and state["faults"] < 8:
                    state["faults"] += 1
                    raise KeyboardInterrupt(
                        "receipt read preempted "
                        "(injected)")
                return super().get(key, default)

            def setdefault(self, key, default=None):
                if key == "_close_receipt" \
                        and state["faults"] < 8:
                    state["faults"] += 1
                    raise KeyboardInterrupt(
                        "receipt install preempted "
                        "(injected)")
                return super().setdefault(
                    key, default)

        faulty = FaultyEntry(pin)
        local = NativeSupervisor._pinned_dir_local
        stack = local.stack
        stack[stack.index(pin)] = faulty
        with self.assertRaises(KeyboardInterrupt):
            NativeSupervisor._unpin_dir(faulty)
        # Nothing closed without a receipt.
        os.fstat(pin_fd)
        rival = os.open(
            parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            NativeSupervisor._unpin_dir(faulty)
            with self.assertRaises(OSError):
                os.fstat(pin_fd)
            os.fstat(rival)
        finally:
            os.close(rival)

    def test_r44_4_finite_harvest_interrupts_keep_proof(
            self):
        # Sol r44-4: the first worker blocks inside
        # fsync while finite interrupts strike
        # every harvest/publication entry in turn.
        # The sync must settle iteratively and
        # publish the worker's success, never exit
        # with the worker abandoned.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}
        release = threading.Event()

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                release.wait(10)
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        targets = (
            "_harvest_entry(entry)",
            "_harvest_entry(entry, settled=settled)",
            "_harvest_outstanding()",
            "_harvest_outstanding(settled=True)",
            "_publish_guard()",
            "_publish_step()",
            "_closing_step()",
        )
        state = {"fired": []}

        def on_line(code, lineno):
            if code.co_name in (
                    "_fsync_dir", "_harvest_outstanding",
                    "_publish_guard") \
                    and len(state["fired"]) < 5:
                text = linecache.getline(
                    code.co_filename, lineno).strip()
                if text in targets:
                    state["fired"].append(text)
                    raise KeyboardInterrupt(
                        "interrupt at %s (injected)" % text)

        mon = sys.monitoring
        mon.use_tool_id(3, "r44-harvest-probe")
        mon.register_callback(3, mon.events.LINE, on_line)
        timer = threading.Timer(0.5, release.set)
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            mon.set_events(3, mon.events.LINE)
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                mon.set_events(3, 0)
                mon.free_tool_id(3)
                timer.cancel()
                release.set()
        self.assertEqual(len(state["fired"]), 5)
        self.assertTrue(box["durable"])
        self.assertEqual(
            box["durable_mutation_seqs"][identity], 1)
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_r44_5_worker_ambiguity_classified_before_resolve(
            self):
        # Sol r44-5: the worker runs the real fsync
        # then raises KeyboardInterrupt; a second
        # interrupt strikes the handler's noting
        # call. The worker's ambiguity must already
        # be classified before the entry resolves,
        # so the box and sink retain it.
        import contextlib
        import errno
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        calls = {"count": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                real_fsync(fd)
                raise KeyboardInterrupt(
                    "worker interrupt after syscall "
                    "(injected)")
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name in (
                    "_fsync_dir",
                    "_classify_entry_outcome") \
                    and event == "line" \
                    and calls["count"] >= 1 \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text in (
                        "_note_attempt_interrupt(exc)",
                        "_note_attempt_interrupt(error)"):
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt at handler noting "
                        "(injected)")
            return tracer

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))
        self.assertIn(identity,
                      sink.get("denial_unknown_dirs", set()))

    def test_r44_6_inline_recorder_interrupt_no_marker(
            self):
        # Sol r44-6: the first worker completes and
        # its proof is harvested; the inline
        # recorder is interrupted at its return and
        # the handler's sequence sample is
        # interrupted too, then both retries fail
        # EIO. The phase settled at harvest, so the
        # recorder interrupt is propagation-only:
        # proof stands, no unbounded marker.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync
        real_recorder = NativeSupervisor \
            ._record_denial_fsync_completion

        class SeqInterruptingBox(dict):
            armed = False

            def get(self, key_arg, default=None):
                if self.armed and key_arg == \
                        "mutation_seq":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt sampling sequence "
                        "(injected)")
                return super().get(key_arg, default)

        box = SeqInterruptingBox(
            {"landed": True, "durable": False,
             "mutation_seq": 1,
             "mutation_seqs": {key: 1},
             "mutation_dirs": {key: identity},
             "mutations": {key: "landed"}})
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        calls = {"count": 0, "recorder": 0}

        def fsync(fd):
            calls["count"] += 1
            if calls["count"] == 1:
                return real_fsync(fd)
            raise OSError(
                errno.EIO, "retry fsync EIO (injected)")

        def recorder(cls, sink_arg, box_arg):
            calls["recorder"] += 1
            real_recorder(sink_arg, box_arg)
            if calls["recorder"] == 1:
                box.armed = True
                raise KeyboardInterrupt(
                    "interrupt at inline recorder "
                    "return (injected)")

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync), \
                mock.patch.object(
                    NativeSupervisor,
                    "_record_denial_fsync_completion",
                    classmethod(recorder)):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        # The interrupted sequence sample consumes
        # the second attempt at its binding; the
        # third attempt's EIO cannot settle a
        # marker that was never stamped.
        self.assertEqual(calls["count"], 2)
        self.assertTrue(box["durable"])
        self.assertFalse(box["unknown"])
        self.assertFalse(sink.get("denial_unknown"))
        self.assertNotIn(
            identity,
            box.get("ambiguous_unbounded_events") or {})
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_r44_7_publication_retry_never_recurses(
            self):
        # Sol r44-7: interrupts strike the
        # publication loop header on every entry,
        # far past the recursion limit's worth of
        # recursive frames. Publication retries
        # iteratively and recovers; no
        # RecursionError escapes.
        body = (
            "import linecache\n"
            "state = {'fired': 0}\n"
            "def on_line(code, lineno):\n"
            "    if state['fired'] < 100000:\n"
            "        text = linecache.getline("
            "code.co_filename, lineno).strip()\n"
            "        if text == 'while not publish_done:' "
            "or text == '_publish_step()' "
            "or (code.co_name == "
            "'_publish_guard' and text == 'while True:'):\n"
            "            state['fired'] += 1\n"
            "            raise KeyboardInterrupt("
            "'interrupt at publication header "
            "(injected)')\n"
            "mon = sys.monitoring\n"
            "mon.use_tool_id(3, 'r44-publish-probe')\n"
            "mon.register_callback("
            "3, mon.events.LINE, on_line)\n"
            "mon.set_events(3, mon.events.LINE)\n"
            "try:\n"
            "    run()\n"
            "finally:\n"
            "    mon.set_events(3, 0)\n"
            "    mon.free_tool_id(3)\n"
            "result['fired'] = state['fired']\n")
        result = self._run_fsync_probe_subprocess(
            body, timeout=60)
        self.assertGreater(result["fired"], 0)
        self.assertEqual(result["raised"],
                         "KeyboardInterrupt")
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

    def test_r44_8_recorder_retry_terminates_and_lands(
            self):
        # Sol r44-8: recorder completion must be
        # explicit evidence, never covered-list
        # identity against a fallback. Three
        # shapes: a no-op (grant) recorder whose
        # return is interrupted forever, a landed
        # update whose covered reads are
        # interrupted, and a pre-update interrupt
        # beside stale coverage.
        import contextlib
        import errno
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync
        real_recorder = NativeSupervisor \
            ._record_denial_fsync_completion

        def fsync_ok(fd):
            return real_fsync(fd)

        # Landed update, covered reads interrupted,
        # recorder return interrupted every time:
        # bounded subprocess so the old hang fails
        # as a timeout.
        body = (
            "class CoveredSink(dict):\n"
            "    def get(self, k, d=None):\n"
            "        if k == 'denial_fsync_covered':\n"
            "            raise KeyboardInterrupt("
            "'covered read (injected)')\n"
            "        return super().get(k, d)\n"
            "sink = CoveredSink(sink)\n"
            "real_rec = NativeSupervisor"
            "._record_denial_fsync_completion\n"
            "def recorder(cls, s, b):\n"
            "    real_rec(s, b)\n"
            "    raise KeyboardInterrupt("
            "'recorder return (injected)')\n"
            "with mock.patch.object("
            "NativeSupervisor, "
            "'_record_denial_fsync_completion', "
            "classmethod(recorder)):\n"
            "    run()\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["durable"])
        self.assertTrue(result["proven"])

        # No-op grant recorder, return interrupted
        # every time: terminates as recorded.
        body = (
            "sink['grant_fsync_box'] = box\n"
            "real_rec = NativeSupervisor"
            "._record_denial_fsync_completion\n"
            "def recorder(cls, s, b):\n"
            "    real_rec(s, b)\n"
            "    raise KeyboardInterrupt("
            "'recorder return (injected)')\n"
            "with mock.patch.object("
            "NativeSupervisor, "
            "'_record_denial_fsync_completion', "
            "classmethod(recorder)):\n"
            "    run()\n"
            "result['grant_noop'] = True\n")
        result = self._run_fsync_probe_subprocess(body)
        self.assertTrue(result["durable"])
        self.assertEqual(result["raised"],
                         "KeyboardInterrupt")

        # False positive: stale coverage stands, the
        # snapshot read interrupts once, and the
        # recorder interrupts before its update.
        # Recovery must retry the update, never
        # declare the stale coverage complete.
        class SnapshotSink(dict):
            armed = True

            def get(self, key_arg, default=None):
                if self.armed and key_arg == \
                        "denial_fsync_covered":
                    self.armed = False
                    raise KeyboardInterrupt(
                        "interrupt sampling covered "
                        "(injected)")
                return super().get(key_arg, default)

        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = SnapshotSink(
            {"record_dir_identity": identity,
             "generation": 1,
             "denial_unknown_dirs": set(),
             "denial_fsync_covered": ["stale"],
             "denial_durable": False})
        sink["denial_fsync_box"] = box
        calls = {"recorder": 0}

        def recorder_pre(cls, sink_arg, box_arg):
            calls["recorder"] += 1
            if calls["recorder"] == 1:
                raise KeyboardInterrupt(
                    "interrupt before recorder update "
                    "(injected)")
            return real_recorder(sink_arg, box_arg)

        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok), \
                mock.patch.object(
                    NativeSupervisor,
                    "_record_denial_fsync_completion",
                    classmethod(recorder_pre)):
            with self.assertRaises(KeyboardInterrupt):
                NativeSupervisor._fsync_dir(parent)
        sink.armed = False
        self.assertEqual(calls["recorder"], 2)
        self.assertTrue(box["durable"])
        self.assertTrue(sink.get("denial_durable"))
        self.assertIn(
            "write:state.json.quarantine.json",
            sink.get("denial_fsync_covered", []))
        self.assertTrue(
            NativeSupervisor._denial_fsync_proven(sink))

    def test_r44_9_dup_and_close_interrupts_leak_no_fd(
            self):
        # Sol r44-9: an interrupt on
        # os.dup2's C-return, before the
        # duplicate is registered, and an
        # interrupt at the refusal path's
        # os.close, before the descriptor
        # is marked closed, must each leave
        # no leaked descriptor.
        import contextlib
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        real_fsync = os.fsync
        real_dup2 = os.dup2
        real_close = os.close

        def fd_count():
            return len(os.listdir("/proc/self/fd"))

        def fsync_ok(fd):
            return real_fsync(fd)

        # Dup2 C-return interrupt: the
        # duplicate lands on its reserved
        # slot but its registration is
        # preempted; ownership is re-derived
        # from the slot.
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        state = {"fired": False}

        def profile(frame, event, arg):
            if event == "c_return" and arg is real_dup2 \
                    and not state["fired"]:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "interrupt at dup C return "
                    "(injected)")

        before = fd_count()
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok):
            sys.setprofile(profile)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.setprofile(None)
        self.assertTrue(state["fired"])
        self.assertTrue(box["durable"])
        self.assertEqual(fd_count(), before)

        # Refusal close interrupt: launch refused,
        # the duplicate's close is preempted; the
        # close retries instead of being marked
        # done.
        import _thread
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        state = {"fired": False}

        def launch_refused(func, args):
            raise RuntimeError("can't start new thread")

        def profile_close(frame, event, arg):
            if event == "c_call" and arg is real_close \
                    and not state["fired"]:
                state["fired"] = True
                raise KeyboardInterrupt(
                    "interrupt at close (injected)")

        before = fd_count()
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok), \
                mock.patch.object(
                    _thread, "start_new_thread",
                    launch_refused), \
                mock.patch.object(
                    threading, "_start_new_thread",
                    launch_refused):
            sys.setprofile(profile_close)
            try:
                with self.assertRaises(SupervisorError):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.setprofile(None)
        self.assertTrue(state["fired"])
        self.assertFalse(box["durable"])
        self.assertEqual(fd_count(), before)

    def test_r44_10_setup_interrupt_propagates_cleanly(
            self):
        # Sol r44-10: an interrupt on the directory
        # identity call during setup must close the
        # descriptor and propagate the original
        # interrupt, never mask it with an unbound
        # cleanup helper.
        import contextlib
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}

        def fsync_ok(fd):
            return os.fsync(fd)

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text == "dir_identity = " \
                        "cls._dir_identity(dir_fd, parent)":
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt at identity "
                        "(injected)")
            return tracer

        before = len(os.listdir("/proc/self/fd"))
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync_ok):
            sys.settrace(tracer)
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
        self.assertTrue(state["fired"])
        self.assertEqual(len(os.listdir("/proc/self/fd")),
                         before)

    def test_safety_net_harvest_classifies_worker_ambiguity(
            self):
        # Fix45 guard: an interrupt at the stage
        # loop's own header while a worker is still
        # outstanding escapes to the safety-net
        # settle; that settle's harvest must still
        # classify the worker's interrupt outcome
        # as ambiguity, never propagation-only.
        import contextlib
        import linecache
        import sys
        parent = os.path.dirname(self.state_path)
        identity = self._identity_of(parent)
        key = ("write", "state.json.quarantine.json",
               "attempt")
        box = {"landed": True, "durable": False,
               "mutation_seq": 1,
               "mutation_seqs": {key: 1},
               "mutation_dirs": {key: identity},
               "mutations": {key: "landed"}}
        sink = {"record_dir_identity": identity,
                "generation": 1,
                "denial_unknown_dirs": set()}
        real_fsync = os.fsync
        release = threading.Event()

        def fsync(fd):
            release.wait(10)
            real_fsync(fd)
            raise KeyboardInterrupt(
                "worker interrupt after syscall "
                "(injected)")

        state = {"fired": False}

        def tracer(frame, event, arg):
            if frame.f_code.co_name == "_fsync_dir" \
                    and event == "line" \
                    and not state["fired"]:
                text = linecache.getline(
                    frame.f_code.co_filename,
                    frame.f_lineno).strip()
                if text == "while stage != \"done\":" \
                        and frame.f_locals.get(
                            "attempt_phase") == "harvest":
                    state["fired"] = True
                    raise KeyboardInterrupt(
                        "interrupt at stage header "
                        "(injected)")
            return tracer

        timer = threading.Timer(0.5, release.set)
        with contextlib.contextmanager(
                self._fsync_box_sink)(box, sink, fsync):
            sys.settrace(tracer)
            timer.start()
            try:
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._fsync_dir(parent)
            finally:
                sys.settrace(None)
                timer.cancel()
                release.set()
        self.assertTrue(state["fired"])
        self.assertTrue(box["unknown"])
        self.assertTrue(sink.get("denial_unknown"))

    def test_pin_snapshot_interrupt_strands_no_box(
            self):
        # Sol r42-6: an interrupt at the pin
        # snapshot, before the acquisition guard,
        # must not strand the thread-local
        # durability box a standalone write (or
        # the rollback confirmation) installed,
        # and must not reclaim a pin held before
        # the snapshot. The same boundary at the
        # remaining snapshot callers leaks
        # neither box nor pin.
        from pathlib import Path
        path = Path(self.state_path)
        parent = path.parent
        box_local = NativeSupervisor._durability_box_local
        sink_local = NativeSupervisor._ambiguity_sink_local
        box_local.box = None
        sink_local.box = None
        pin = NativeSupervisor._pin_dir(parent)
        try:
            with mock.patch.object(
                    NativeSupervisor,
                    "_pin_stack_snapshot",
                    side_effect=KeyboardInterrupt(
                        "snapshot interrupt (injected)")):
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._write_json_atomic(
                        path, {"schema": "probe"})
            self.assertIsNone(
                NativeSupervisor._active_durability_box())
            self.assertEqual(
                NativeSupervisor._pinned_dir_fd(parent),
                pin["fd"])
            # The next standalone write owns its
            # own box and clears it.
            NativeSupervisor._write_json_atomic(
                path, {"schema": "probe", "v": 1})
            self.assertIsNone(
                NativeSupervisor._active_durability_box())
            supervisor = self.supervisor()
            with mock.patch.object(
                    NativeSupervisor,
                    "_pin_stack_snapshot",
                    side_effect=KeyboardInterrupt(
                        "snapshot interrupt (injected)")):
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._rollback_confirm_fsync()
                with self.assertRaises(KeyboardInterrupt):
                    NativeSupervisor._bound_dest_identity(
                        path)
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._evidence_record_count()
                # The trio verification's own guard
                # treats the snapshot interrupt as
                # unverified: fail-closed, no leak.
                self.assertFalse(
                    supervisor._sealed_trio_verified(
                        1, 1, "idle"))
                with self.assertRaises(KeyboardInterrupt):
                    supervisor._unlink_record(path)
            self.assertIsNone(
                NativeSupervisor._active_durability_box())
            self.assertEqual(
                NativeSupervisor._pinned_dir_fd(parent),
                pin["fd"])
        finally:
            NativeSupervisor._unpin_dir(pin)
            box_local.box = None
            sink_local.box = None


if __name__ == "__main__":
    unittest.main()
