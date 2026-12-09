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
        self.assertEqual(summary["client_errors"], {})
        self.assertAlmostEqual(summary["sim_seconds"], 25 * 0.05)
        self.assertIn("NOT RUN", summary["native"])


if __name__ == "__main__":
    unittest.main()
