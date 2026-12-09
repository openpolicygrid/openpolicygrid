"""T35: verify room pacing summary math against hand-computed values.

Percentiles use the nearest-rank method: rank = ceil(p/100 * n), value at
that 1-based rank of the sorted samples.  Every expected number below is
computed by hand from that definition, not copied from the tool output.
"""

import importlib.util
import os
import unittest

_PATH = os.path.join(os.path.dirname(__file__), "..", "tools", "perf",
                     "room_pacing.py")
_SPEC = importlib.util.spec_from_file_location("room_pacing", _PATH)
room_pacing = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(room_pacing)


class PercentileTests(unittest.TestCase):
    def test_nearest_rank_hand_computed(self):
        values = [10, 20, 30, 40, 50, 60, 70, 80, 90, 100]  # n=10
        # p50: ceil(0.50*10)=5 -> 50; p95: ceil(9.5)=10 -> 100;
        # p99: ceil(9.9)=10 -> 100; p10: ceil(1)=1 -> 10.
        self.assertEqual(room_pacing.percentile(values, 50), 50)
        self.assertEqual(room_pacing.percentile(values, 95), 100)
        self.assertEqual(room_pacing.percentile(values, 99), 100)
        self.assertEqual(room_pacing.percentile(values, 10), 10)

    def test_single_and_missing_samples(self):
        self.assertEqual(room_pacing.percentile([7.5], 50), 7.5)
        self.assertEqual(room_pacing.percentile([7.5], 99), 7.5)
        self.assertIsNone(room_pacing.percentile([], 50))

    def test_invalid_pct_rejected_even_when_empty(self):
        # An invalid percentile is a caller bug, not missing data: it
        # must raise even when there are no samples to rank.
        for bad in (0, -5, 100.5, float("nan")):
            with self.assertRaises(ValueError, msg=f"pct={bad}"):
                room_pacing.percentile([], bad)
            with self.assertRaises(ValueError, msg=f"pct={bad}"):
                room_pacing.percentile([1.0], bad)
        self.assertIsNone(room_pacing.percentile([], 95))


class SummarizeSamplesTests(unittest.TestCase):
    def test_hand_computed_summary(self):
        summary = room_pacing.summarize_samples(
            [30, 10, 20, 40], outlier_threshold_ms=35)
        # sorted [10,20,30,40]: p50 ceil(2)=2 -> 20; p95 ceil(3.8)=4 -> 40;
        # p99 -> 40; mean 100/4=25; one value (40) above 35.
        self.assertEqual(summary["count"], 4)
        self.assertEqual(summary["min_ms"], 10)
        self.assertEqual(summary["p50_ms"], 20)
        self.assertEqual(summary["p95_ms"], 40)
        self.assertEqual(summary["p99_ms"], 40)
        self.assertEqual(summary["max_ms"], 40)
        self.assertEqual(summary["mean_ms"], 25)
        self.assertEqual(summary["outlier_count"], 1)

    def test_zero_elapsed_is_a_valid_sample(self):
        summary = room_pacing.summarize_samples([0, 0, 5])
        # sorted [0,0,5]: p50 ceil(1.5)=2 -> 0; p95 ceil(2.85)=3 -> 5.
        self.assertEqual(summary["count"], 3)
        self.assertEqual(summary["min_ms"], 0)
        self.assertEqual(summary["p50_ms"], 0)
        self.assertEqual(summary["p95_ms"], 5)
        self.assertAlmostEqual(summary["mean_ms"], 5 / 3)

    def test_missing_samples_are_none_not_zero(self):
        summary = room_pacing.summarize_samples([])
        self.assertEqual(summary["count"], 0)
        for key in ("min_ms", "p50_ms", "p95_ms", "p99_ms", "max_ms",
                    "mean_ms"):
            self.assertIsNone(summary[key], key)
        self.assertEqual(summary["outlier_count"], 0)

    def test_outlier_is_retained_and_counted(self):
        summary = room_pacing.summarize_samples(
            [1.0] * 99 + [1000.0], outlier_threshold_ms=55.0)
        # n=100: p50 rank 50 -> 1; p99 rank 99 -> 1; max keeps the outlier;
        # mean = (99 + 1000)/100 = 10.99.  The tail is counted, not dropped.
        self.assertEqual(summary["p50_ms"], 1.0)
        self.assertEqual(summary["p99_ms"], 1.0)
        self.assertEqual(summary["max_ms"], 1000.0)
        self.assertEqual(summary["outlier_count"], 1)
        self.assertAlmostEqual(summary["mean_ms"], 10.99)

    def test_invalid_samples_rejected(self):
        with self.assertRaises(ValueError):
            room_pacing.summarize_samples([-1])
        with self.assertRaises(ValueError):
            room_pacing.summarize_samples([float("nan")])


class RealTimeFactorAndGateTests(unittest.TestCase):
    def test_real_time_factor(self):
        self.assertEqual(room_pacing.real_time_factor(300.0, 300.0), 1.0)
        self.assertAlmostEqual(room_pacing.real_time_factor(285.0, 300.0), 0.95)
        self.assertIsNone(room_pacing.real_time_factor(300.0, 0))
        self.assertIsNone(room_pacing.real_time_factor(300.0, None))

    def test_gate_pass_and_fail_paths(self):
        good = room_pacing.summarize_samples([10.0] * 100)
        verdict = room_pacing.evaluate_gate(
            rtf=1.0, wall_step_summary=good,
            unclassified_missed=0, unclassified_overflow=0)
        self.assertTrue(verdict["passed"])
        # The p95 gate is defined on wall_step (tick duration excluding
        # pacing sleep); advance-only p95 is reference, never gated.
        self.assertIn("wall_step", verdict["metric"])
        self.assertIn("excluding pacing sleep", verdict["metric"])
        self.assertIn("not gated", verdict["metric"])

        slow_rtf = room_pacing.evaluate_gate(
            rtf=0.90, wall_step_summary=good,
            unclassified_missed=0, unclassified_overflow=0)
        self.assertFalse(slow_rtf["passed"])
        self.assertFalse(slow_rtf["checks"]["real_time_factor_gte_0.95"])

        tail = room_pacing.summarize_samples([60.0] * 100)
        slow_tail = room_pacing.evaluate_gate(
            rtf=1.0, wall_step_summary=tail,
            unclassified_missed=0, unclassified_overflow=0)
        self.assertFalse(slow_tail["passed"])
        self.assertFalse(slow_tail["checks"]["p95_wall_step_lte_55ms"])

        missing = room_pacing.summarize_samples([])
        no_data = room_pacing.evaluate_gate(
            rtf=None, wall_step_summary=missing,
            unclassified_missed=0, unclassified_overflow=0)
        self.assertFalse(no_data["passed"])

        unclassified = room_pacing.evaluate_gate(
            rtf=1.0, wall_step_summary=good,
            unclassified_missed=1, unclassified_overflow=0)
        self.assertFalse(unclassified["passed"])
        self.assertFalse(unclassified["checks"]["no_unclassified_missed"])


class ScheduleAndIntervalTests(unittest.TestCase):
    def test_interval_tracker_excludes_warmup_crossing(self):
        tracker = room_pacing.StepIntervalTracker(warmup_steps=2)
        # Warmup starts at 0.00/0.05; steady window opens at 5.00, so
        # the 4.95 s crossing interval must never be recorded.
        for step, start in enumerate([0.0, 0.05, 5.0, 5.05, 5.10]):
            tracker.record(step, start)
        self.assertEqual(len(tracker.intervals_ms), 2)  # 3 steady - 1
        for interval in tracker.intervals_ms:
            self.assertAlmostEqual(interval, 50.0)

    def test_schedule_stall_resync_and_rtf(self):
        # Binary-exact times (multiples of 0.25) keep the scripted
        # schedule free of float-representation noise.
        schedule = room_pacing.PacingSchedule(0.5, 1000.0)
        self.assertEqual(schedule.after_step(1000.5), 0.0)
        # Step overruns: target 1001.0, now 1001.75 -> 750 ms late.
        self.assertEqual(schedule.after_step(1001.75), 0.0)
        self.assertEqual(schedule.stalls, 1)
        self.assertEqual(schedule.max_lateness_ms, 750.0)
        self.assertEqual(schedule.target, 1001.75)  # resynchronized
        # Next on-time step waits zero; a fast step waits the remainder.
        self.assertEqual(schedule.after_step(1002.25), 0.0)
        self.assertEqual(schedule.after_step(1002.5), 0.25)
        self.assertEqual(schedule.stalls, 1)  # no double-tick catch-up
        # RTF reflects executed steps: 4 steps = 2.0 s sim over the
        # 2.5 s scripted wall window.
        self.assertEqual(
            room_pacing.real_time_factor(4 * 0.5, 2.5), 0.8)

    def test_schedule_reset_clears_warmup_stalls(self):
        schedule = room_pacing.PacingSchedule(0.05, 0.0)
        schedule.after_step(0.20)
        self.assertEqual(schedule.stalls, 1)
        schedule.reset(10.0)
        self.assertEqual(schedule.stalls, 0)
        self.assertEqual(schedule.max_lateness_ms, 0.0)
        self.assertAlmostEqual(schedule.after_step(10.05), 0.0)

    def test_residuals_hand_computed(self):
        client = {
            "car": {"input_sample": [1.0, 2.0], "policy_compute": [0.5, 1.0],
                    "queue": [0.5, 2.0]},      # sums 2.0, 5.0
            "walker": {"input_sample": [2.0, 1.0],
                       "policy_compute": [1.0, 1.0],
                       "queue": [1.0, 1.0]},   # sums 4.0, 3.0
        }
        residuals = room_pacing.compute_residuals_ms(
            [10.0, 20.0], [3.0, 4.0], [1.0, 2.0], client)
        # Step 1: 10 - 3 - 1 - max(2,4) = 2; step 2: 20 - 4 - 2 - 5 = 9.
        self.assertEqual(residuals, [2.0, 9.0])


class FakeClockRunTests(unittest.TestCase):
    def test_fake_clock_run_accounts_every_step(self):
        summary = room_pacing.PacingRun(
            steps=30, warmup_steps=5, fake_clock=True).run()
        self.assertEqual(summary["profile"], "fake-clock")
        self.assertIsNone(summary["real_time_factor"])
        self.assertEqual(summary["counters"]["steps_executed"], 30)
        self.assertEqual(summary["counters"]["warmup_steps_excluded"], 5)
        # 25 steady steps x 2 roles, every steady tick applies a command.
        self.assertEqual(summary["counters"]["applied_command"], 50)
        self.assertEqual(summary["counters"]["applied_hold"], 0)
        self.assertEqual(summary["counters"]["applied_fallback"], 0)
        self.assertEqual(summary["counters"]["queue_drops"], 0)
        self.assertEqual(summary["wall_step_ms"]["count"], 25)
        self.assertEqual(summary["stages_ms"]["input_sample"]["count"], 50)
        self.assertEqual(summary["stages_ms"]["world_tick"]["count"], 25)
        # Intervals are steady-to-steady only: 25 steady steps give 24
        # intervals; the warmup-crossing interval is excluded.
        self.assertEqual(summary["step_interval_ms"]["count"], 24)
        # One residual per steady step, never negative beyond clock
        # granularity (wall contains advance + handoff + client path).
        self.assertEqual(summary["residual_ms"]["count"], 25)
        self.assertGreaterEqual(summary["residual_ms"]["min_ms"], -1e-6)
        self.assertEqual(summary["client_errors"], {})
        self.assertAlmostEqual(summary["sim_seconds"], 25 * 0.05)
        self.assertIn("NOT RUN", summary["native"])

    def test_fake_clock_stall_resync_counts_once(self):
        durations = [0.05] * 12
        durations[5] = 0.12  # steady step overruns DT by 70 ms
        summary = room_pacing.PacingRun(
            steps=12, warmup_steps=2, fake_clock=True,
            fake_step_durations=durations).run()
        self.assertEqual(summary["counters"]["steps_executed"], 12)
        self.assertEqual(summary["counters"]["stalls"], 1)
        self.assertEqual(summary["counters"]["overruns_resynced"], 1)
        self.assertAlmostEqual(
            summary["counters"]["max_lateness_ms"], 70.0, places=6)
        # Resync means no catch-up double tick: 10 steady steps, every
        # steady tick still applies both commands.
        self.assertEqual(summary["wall_step_ms"]["count"], 10)
        self.assertEqual(summary["step_interval_ms"]["count"], 9)
        self.assertEqual(summary["counters"]["applied_command"], 20)
        self.assertEqual(summary["counters"]["queue_drops"], 0)
        self.assertEqual(summary["client_errors"], {})


if __name__ == "__main__":
    unittest.main()
