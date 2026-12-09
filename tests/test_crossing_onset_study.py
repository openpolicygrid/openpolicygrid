import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg import evaluate
from opg.crossing_onset_design import make_crossing_onset_design
from opg.crossing_onset_study import _rank, crossing_onset_study
from opg.encounter import _digest
from opg.scenario import STEP_SECONDS, Scenario


@unittest.skipUnless(os.name == "posix", "design loader uses POSIX private open")
class CrossingOnsetStudyTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.design_path = Path(workspace.name, "design.json").resolve()
        self.design = make_crossing_onset_design()
        self.design_path.write_text(json.dumps(self.design), encoding="utf-8")

    def test_reports_exact_27_fresh_runs_with_unchanged_design_and_geometry(self):
        raw = self.design_path.read_bytes()
        report = crossing_onset_study(self.design_path)
        self.assertEqual(report, crossing_onset_study(self.design_path))
        self.assertEqual(self.design_path.read_bytes(), raw)
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["completed_runs"], 27)
        self.assertEqual(report["horizon_ticks"], 200)
        self.assertEqual(len(report["cells"]), 9)
        seen_geometries = {}
        for result, cell in zip(report["cells"], self.design["cells"], strict=True):
            self.assertEqual(result["geometry"], cell["geometry"])
            self.assertEqual(result["offset_ticks"], cell["offset_ticks"])
            self.assertEqual(result["scenario_sha256"], _digest(cell["scenario"]))
            seen_geometries.setdefault(result["geometry"], result["scenario_sha256"])
            self.assertEqual(seen_geometries[result["geometry"]], result["scenario_sha256"])
            car_progress = {name: row["progress"]["car"]["axis_progress_fraction"]
                            for name, row in result["arms"].items()}
            actual_delta = car_progress["assertive"] - car_progress["yield"]
            self.assertEqual(result["assertive_minus_yield_car_axis_progress_fraction"], actual_delta)
            self.assertEqual(result["rank"], _rank(actual_delta))
            for arm in result["arms"].values():
                self.assertEqual(arm["recorded_steps"], 200)
                self.assertEqual(arm["first_positive_walker_observation_tick"], cell["onset_tick"])
                self.assertEqual(arm["first_positive_walker_action_step"], cell["onset_tick"] + 1)
            stopped = result["arms"]["stopped"]["progress"]["car"]
            self.assertTrue(stopped["completion_right_censored"])
            self.assertIsNone(stopped["completion_time_s"])
        self.assertEqual(len(set(seen_geometries.values())), 3)
        for level in report["summary_by_offset"]:
            self.assertEqual(level["complete_geometry_pairs"], 3)
            self.assertEqual(sum(level["rank_counts"].values()), 3)

    def test_scheduled_neutral_prefix_and_metrics_recompute_from_independent_evaluation(self):
        cell = next(row for row in self.design["cells"]
                    if row["geometry"] == "near_overlap" and row["offset_ticks"] == 12)
        report = crossing_onset_study(self.design_path)
        row = next(r for r in report["cells"] if r["geometry"] == cell["geometry"]
                   and r["offset_ticks"] == cell["offset_ticks"])
        scenario = Scenario.from_manifest(cell["scenario"])
        horizon = scenario.horizon_ticks
        onset = cell["onset_tick"]

        def script(_context):
            return lambda obs: {
                "dx": 0.0,
                "dy": 1.0 if obs.tick >= onset and obs.walker.y < obs.walker_goal_y else 0.0,
                "speed": 1.5 if obs.tick >= onset and obs.walker.y < obs.walker_goal_y else 0.0,
            }

        def center(car, walker):
            return math.hypot(car.x - walker.x, car.y - walker.y)

        for arm, arm_report in row["arms"].items():
            result, frames = evaluate.run(
                scenario, arm, evaluate.LocalPolicy("scripted-crossing-onset-v1", script),
                capture=True,
            )
            self.assertEqual(arm_report["result_sha256"], _digest(result))
            self.assertEqual(len(frames), horizon)
            self.assertTrue(all(frame["actions"]["walker"] == {"dx": 0, "dy": 0, "speed": 0}
                                for frame in frames[:onset]))
            self.assertEqual(frames[onset]["observed"].tick, onset)
            self.assertGreater(frames[onset]["actions"]["walker"]["speed"], 0)
            self.assertEqual(frames[onset]["tick"], onset + 1)
            self.assertEqual(arm_report["dual_completion"], result["metrics"]["dual_completion"])
            distances = [center(frame["observed"].car, frame["observed"].walker)
                         for frame in frames]
            # Read the final sample independently by advancing only the last action.
            last = frames[-1]["observed"]
            engine = scenario.reset()
            try:
                for role in ("car", "walker"):
                    pose = getattr(last, role)
                    engine.actors[role].update(vars(pose))
                engine.step(frames[-1]["actions"], STEP_SECONDS)
                final = engine.actors
                distances.append(math.hypot(final["car"]["x"] - final["walker"]["x"],
                                            final["car"]["y"] - final["walker"]["y"]))
            finally:
                engine.close()
            self.assertEqual(arm_report["minimum_sampled_center_distance_m"], min(distances))

    def test_bad_design_or_bad_recorded_actions_never_produce_partial_report(self):
        real = evaluate.run

        def breaks_onset(*args, **kwargs):
            result, frames = real(*args, **kwargs)
            frames[0]["actions"]["walker"] = {"dx": 0, "dy": 1, "speed": 1.5}
            return result, frames

        with patch("opg.crossing_onset_study.evaluate.run", side_effect=breaks_onset):
            with self.assertRaisesRegex(ValueError, "frozen onset"):
                crossing_onset_study(self.design_path)

        self.design["cells"].pop()
        self.design_path.write_text(json.dumps(self.design), encoding="utf-8")
        with patch("opg.crossing_onset_study.evaluate.run") as mocked:
            with self.assertRaises(ValueError):
                crossing_onset_study(self.design_path)
            mocked.assert_not_called()
        refused = subprocess.run(
            [sys.executable, "-m", "opg.crossing_onset_study", str(self.design_path)],
            capture_output=True, text=True, timeout=5, check=False,
        )
        self.assertNotEqual(refused.returncode, 0)
        invalid = json.loads(refused.stdout)
        self.assertEqual(invalid["status"], "invalid")
        self.assertNotIn("cells", invalid)


if __name__ == "__main__":
    unittest.main()
