import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opg.decision_fit import split_digest
from opg.decision_score import score_decisions
from opg.decision_split import build_split
from opg.scenario import Scenario
from test_decision_split import sample


class DecisionScoreTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)
        self.train = self.save("private-train", sample("a"))
        first = sample("b")
        first["rows"][0]["action"]["throttle"] = 0
        self.first = self.save("private-first", first)
        second = sample("c")
        row = second["rows"][0]
        row["observation"]["ego"]["x"] = -1
        row["action"]["throttle"] = 1
        second["rows"].append({**row, "source_observation_tick": 3, "applied_tick": 5,
                               "observation": {**row["observation"], "tick": 3}})
        self.second = self.save("private-second", second)
        self.split = build_split([self.train], [self.second, self.first])
        self.split_path = self.save("private-split", self.split)
        self.fit = {
            "schema": "opg.decision-stump-fit.v1", "role": "car",
            "split_sha256": split_digest(self.split), "feature_schema": "opg.policy-input.v1",
            "training_counts": {"recordings": 1, "rows": 1},
            "constant_action": {"steer": 0, "brake": 0, "throttle": 0},
            "stump": {"feature_index": 0, "threshold": -2,
                      "le_action": {"steer": 0, "brake": 0, "throttle": 0},
                      "gt_action": {"steer": 0, "brake": 0, "throttle": 1}},
        }
        self.fit_path = self.save("private-fit", self.fit)

    def save(self, name, value):
        path = self.root / name
        path.write_text(json.dumps(value), encoding="utf-8")
        return path

    def test_scores_each_recording_equally_without_training_exports(self):
        self.train.unlink()
        report = score_decisions(self.split, self.fit, [self.second, self.first])
        fit = report["heldout_action_fit"]
        self.assertEqual([r["row_count"] for r in fit["recordings"]], [1, 2])
        self.assertAlmostEqual(fit["mean_action_mse"]["constant"], 1 / 6)
        self.assertEqual(fit["mean_action_mse"]["stump"], 0)
        self.assertIsNone(report["closed_loop"])

    def test_closed_loop_is_a_fresh_and_separate_measure(self):
        fit = {**self.fit, "stump": {**self.fit["stump"], "threshold": -40}}
        scenario = Scenario.seeded(3, 25)
        report = score_decisions(self.split, fit, [self.first, self.second],
                                 scenario=scenario, fixed="gap")
        closed = report["closed_loop"]
        self.assertEqual(closed["fixed_opposite_policy"], "gap")
        self.assertEqual(closed["metrics"]["constant"]["progress"]["car"]["axis_progress_fraction"], 0)
        self.assertGreater(closed["metrics"]["stump"]["progress"]["car"]["axis_progress_fraction"], 0)

    def test_cli_rejects_tampering_or_incomplete_holdout_before_evaluation(self):
        cmd = [sys.executable, "-m", "opg.decision_score", str(self.split_path),
               str(self.fit_path), "--holdout", str(self.first), "--holdout", str(self.second)]
        output = subprocess.check_output(cmd, text=True)
        self.assertNotIn("private-", output)
        with patch("opg.decision_score.feature_for_issued_row") as extract:
            with self.assertRaises(ValueError):
                score_decisions(self.split, self.fit, [self.first])
            extract.assert_not_called()
        tampered = json.loads(self.second.read_text())
        tampered["rows"][0]["action"]["throttle"] = 0
        self.save(self.second.name, tampered)
        proc = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)
        self.assertFalse(proc.stdout)
        self.assertNotIn("private-", proc.stderr)


if __name__ == "__main__":
    unittest.main()
