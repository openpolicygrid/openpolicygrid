import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from opg import evaluate
from opg.encounter import _digest
from opg.scenario import Scenario
from opg.timing_study import timing_study


class TimingStudyTest(unittest.TestCase):
    def test_deterministic_pairs_match_direct_runs(self):
        design = dict(role="walker", observation_ticks=2, actuation_ticks=1,
                      horizon_ticks=50)
        first = timing_study([1, 3], **design)
        self.assertEqual(first, timing_study([1, 3], **design))
        self.assertEqual(first["design_sha256"], _digest(first["design"]))
        self.assertEqual([row["seed"] for row in first["pairs"]], [1, 3])
        self.assertEqual(first["summary"]["seed_count"], 2)
        for row in first["pairs"]:
            scenario = Scenario.seeded(row["seed"], 50)
            self.assertEqual(row["baseline_result_sha256"], _digest(evaluate.run(scenario)))
            expected = evaluate.run(scenario, delay=evaluate.TimingDelay("walker", 2, 1))
            self.assertEqual(row["delayed_result_sha256"], _digest(expected))
            for name, difference in row["delayed_minus_baseline"].items():
                self.assertAlmostEqual(difference, row["delayed"][name] - row["baseline"][name])

    def test_invalid_batches_fail_before_running(self):
        invalid = [
            ([1, 1], {"actuation_ticks": 2}),
            ([1], {}),
            ([1], {"actuation_ticks": True}),
            ([1], {"observation_ticks": evaluate.MAX_TIMING_DELAY_TICKS + 1}),
            (range(32), {"actuation_ticks": 2, "horizon_ticks": 12_000}),
            (range(33), {"actuation_ticks": 2}),
        ]
        with patch("opg.timing_study.evaluate.run") as runner:
            for seeds, options in invalid:
                with self.subTest(options=options), self.assertRaises(ValueError):
                    timing_study(seeds, role="car", **options)
            runner.assert_not_called()

    def test_cli(self):
        command = [sys.executable, "-m", "opg.timing_study", "--role", "car",
                   "--seeds", "7", "1", "--ticks", "20"]
        valid = subprocess.run(command + ["--actuation-ticks", "2"], text=True,
                               capture_output=True, check=True)
        result = json.loads(valid.stdout)
        self.assertEqual(result["design"]["seeds"], [7, 1])
        self.assertEqual(result["physics_contact"], "unavailable")
        invalid = subprocess.run(command, text=True, capture_output=True)
        self.assertNotEqual(invalid.returncode, 0)
        self.assertEqual(invalid.stdout, "")


if __name__ == "__main__":
    unittest.main()
