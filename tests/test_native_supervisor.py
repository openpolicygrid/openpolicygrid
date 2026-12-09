"""Exercise the native lease supervisor against fakes; no CARLA required.

Every world contact is an injected fake. These tests verify lease,
quarantine, and reset logic only; they are not host evidence.
"""

import json
import os
import tempfile
import threading
import unittest

from opg.native_supervisor import (
    FrameGuard,
    ForeignFrameError,
    LeaseRefused,
    LeaseUnavailable,
    NativeSupervisor,
    QuarantinedError,
    SupervisorError,
    VerificationError,
)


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
        with supervisor.acquire_lease() as lease:
            return lease.run(
                self.world.make_runner(**runner_kwargs), timeout_seconds=30,
                expected_ticks=runner_kwargs.get("ticks", 4) + 1)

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
        lease = supervisor.acquire_lease()
        self.assertEqual(supervisor.status()["state"], "leased")
        lease.release()
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_lease_runs_exactly_once(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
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
                with supervisor.acquire_lease() as lease:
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
        lease = first.acquire_lease()
        second = self.supervisor()
        with self.assertRaises(LeaseUnavailable):
            second.acquire_lease()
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
                    supervisor.acquire_lease()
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
            supervisor.acquire_lease()
        self.assertEqual(supervisor.status()["state"], "idle")
        self.world.settings = {**self.world.settings, "substepping": False}
        self.clean_run(supervisor)

    def test_handle_drift_between_lease_and_run_refuses(self):
        supervisor = self.supervisor()
        lease = supervisor.acquire_lease()
        self.world.handles = {**self.world.handles, "world": "world-2"}
        with self.assertRaises(LeaseRefused):
            lease.run(self.world.make_runner(), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.assertEqual(self.world.runner_calls, 0)

    # -- frame integrity -----------------------------------------------------------

    def test_foreign_frame_increment_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(ForeignFrameError):
                lease.run(self.world.make_runner(foreign_tick=True),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()
        self.assertEqual(self.world.runner_calls, 1)

    def test_frame_advance_mismatch_without_guard_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(foreign_tick=True, use_guard=False),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_frame_guard_rejects_mismatch_and_non_unit_steps(self):
        guard = FrameGuard(10)
        self.assertEqual(guard.observe(11, 11), 11)
        self.assertEqual(guard.observations, 1)
        with self.assertRaises(ForeignFrameError):
            guard.observe(12, 13)
        with self.assertRaises(ForeignFrameError):
            guard.observe(13, 13)
        with self.assertRaises(ForeignFrameError):
            guard.observe(11, 11)
        self.assertEqual(guard.observations, 1)  # failures do not count

    def test_untouched_guard_quarantines(self):
        # A runner that never calls the guard cannot certify per-tick
        # continuity from its own result, even with a clean advance.
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(use_guard=False),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()

    def test_guard_observations_fewer_than_ticks_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(guard_limit=2),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_expected_tick_count_mismatch_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(),
                          timeout_seconds=30, expected_ticks=4)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_expected_advance_mismatch_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(), timeout_seconds=30,
                          expected_ticks=5, expected_frame_advance=6)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_missing_expected_ticks_refused_before_mutation(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(TypeError):
                lease.run(self.world.make_runner(), timeout_seconds=30)
            with self.assertRaises(ValueError):
                lease.run(self.world.make_runner(), timeout_seconds=30,
                          expected_ticks=-1)
        self.assertEqual(self.world.runner_calls, 0)
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    # -- timeout and teardown ------------------------------------------------------

    def test_timeout_quarantines_and_denies_subsequent_claims(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("rpc deadline")),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()
        self.assertEqual(self.world.runner_calls, 1)  # no automatic retry

    def test_late_return_quarantines_even_with_result(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(clock=self.clock, clock_advance=60),
                          timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_uncertain_teardown_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(VerificationError):
                lease.run(self.world.make_runner(restore=False), timeout_seconds=30, expected_ticks=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()

    def test_runner_failure_with_verified_cleanup_returns_to_idle(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(RuntimeError):
                lease.run(
                    self.world.make_runner(failure=RuntimeError("episode refused")),
                    timeout_seconds=30, expected_ticks=5, expected_frame_advance=5)
        # Cleanup was verified against the snapshot, so the world is reusable.
        self.assertEqual(supervisor.status()["state"], "idle")
        self.clean_run(supervisor)

    def test_runner_failure_with_unverified_cleanup_quarantines(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
            with self.assertRaises(RuntimeError):
                lease.run(
                    self.world.make_runner(failure=RuntimeError("cleanup unknown"),
                                           restore=False),
                    timeout_seconds=30, expected_ticks=5, expected_frame_advance=5)
        self.assertEqual(supervisor.status()["state"], "quarantined")

    # -- quarantine recovery ----------------------------------------------------------

    def test_operator_reset_reenables_lease(self):
        supervisor = self.supervisor()
        with supervisor.acquire_lease() as lease:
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
        with supervisor.acquire_lease() as lease:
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
            supervisor.acquire_lease()
        supervisor.operator_reset("host reinspected after worker kill")
        self.clean_run(supervisor)

    def test_corrupt_state_fails_closed(self):
        with open(self.lock_path + ".state.json", "w", encoding="utf-8") as stream:
            stream.write("{not json")
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")

    def test_quarantine_persists_across_supervisor_instances(self):
        first = self.supervisor()
        with first.acquire_lease() as lease:
            with self.assertRaises(TimeoutError):
                lease.run(self.world.make_runner(failure=TimeoutError("deadline")),
                          timeout_seconds=30, expected_ticks=5)
        second = self.supervisor()
        self.assertEqual(second.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            second.acquire_lease()
        second.operator_reset("reinspected by operator")
        self.clean_run(second)

    # -- durable markers: deletion cannot clear quarantine ---------------------

    def _quarantine(self, supervisor):
        with supervisor.acquire_lease() as lease:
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
            supervisor.acquire_lease()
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
            supervisor.acquire_lease()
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
            restarted.acquire_lease()
        restarted.operator_reset("state file lost; world reinspected")
        self.clean_run(restarted)

    def test_deleted_quarantine_marker_alone_does_not_clear_quarantine(self):
        self._quarantine(self.supervisor())
        os.unlink(self.quarantine_marker_path)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()

    def test_corrupt_quarantine_marker_fails_closed(self):
        self._quarantine(self.supervisor())
        with open(self.quarantine_marker_path, "w", encoding="utf-8") as stream:
            stream.write("{corrupt")
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()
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
            restarted.acquire_lease()

    def test_state_file_without_init_marker_fails_closed(self):
        with open(self.state_path, "w", encoding="utf-8") as stream:
            json.dump({"schema": "opg.native-supervisor-state.v1",
                       "state": "idle", "detail": "planted"}, stream)
        supervisor = self.supervisor()
        self.assertEqual(supervisor.status()["state"], "quarantined")
        with self.assertRaises(QuarantinedError):
            supervisor.acquire_lease()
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
            supervisor.acquire_lease()


if __name__ == "__main__":
    unittest.main()
