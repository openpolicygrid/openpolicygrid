from dataclasses import replace
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.engine import ToyEngine
from opg.evaluate import compare, run
from opg.scenario import Pose, Scenario, from_trace
from opg.server import Room


class ReactiveBenchmarkTest(unittest.TestCase):
    def test_seeded_manifest_round_trip_repeat_and_seed_variation(self):
        scenario = Scenario.seeded(47)
        clone = Scenario.from_manifest(json.loads(json.dumps(scenario.manifest())))
        first = compare(scenario)
        self.assertEqual(first, compare(clone))
        self.assertEqual(first, compare(scenario))
        self.assertNotEqual(scenario.car, Scenario.seeded(48).car)
        self.assertNotEqual(scenario.walker, Scenario.seeded(48).walker)

    def test_unchanged_counterpart_reacts_after_intervention(self):
        for seed in (0, 7, 47):
            with self.subTest(seed=seed):
                paired = compare(Scenario.seeded(seed))
                self.assertEqual(paired["baseline"]["scenario"], paired["candidate"]["scenario"])
                self.assertEqual(paired["baseline"]["policies"]["walker"], "gap")
                self.assertEqual(paired["candidate"]["policies"]["walker"], "gap")
                witness = paired["walker_response"]
                self.assertTrue(witness["after_car_divergence"])
                self.assertTrue(witness["car_observations_differ"])
                self.assertLess(paired["first_car_action_difference_tick"], witness["action_tick"])
                self.assertEqual(witness["observation_tick"] + 1, witness["action_tick"])
                self.assertNotEqual(witness["baseline_walker_action"], witness["candidate_walker_action"])
        ctrl = compare(Scenario.seeded(7), "yield", "yield")
        self.assertIsNone(ctrl["first_car_action_difference_tick"])
        self.assertIsNone(ctrl["walker_response"])

    def test_conflict_progress_and_initial_overlap(self):
        baseline = run(Scenario.seeded(7))["metrics"]
        self.assertTrue(baseline["dual_completion"])
        self.assertEqual(baseline["approximate_overlap_episodes"], 0)
        self.assertGreater(baseline["minimum_signed_point_to_car_box_clearance_m"], 0.0)
        self.assertEqual(baseline["physics_contact"], "unavailable")

        unsafe = Scenario(0, Pose(-4.0, -1.8, 0.0, 3.0), Pose(0.0, -3.4, 0.0, 0.0))
        metrics = run(unsafe, "assertive", "walk")["metrics"]
        self.assertGreater(metrics["approximate_overlap_episodes"], 0)
        self.assertLess(metrics["minimum_signed_point_to_car_box_clearance_m"], 0.0)
        self.assertGreater(metrics["conflict_zone_center_cooccupancy_ticks"], 0)

        initial_overlap = replace(unsafe, car=Pose(0.0, -1.8, 0.0, 0.0),
                                  walker=Pose(0.0, -1.8, 0.0, 0.0))
        self.assertEqual(run(initial_overlap, "stopped", "stopped")["metrics"]["approximate_overlap_episodes"], 1)
        idle = run(Scenario.seeded(7), "stopped", "stopped")["metrics"]
        self.assertFalse(idle["dual_completion"])
        for role in ("car", "walker"):
            self.assertTrue(idle["progress"][role]["timed_out"])
            self.assertEqual(idle["progress"][role]["axis_progress_fraction"], 0.0)

    def test_axis_progress_is_not_off_corridor_completion(self):
        scenario = Scenario(0, Pose(-10.0, -5.0, 0.0, 0.0), Pose(2.0, -5.0, 0.0, 0.0))
        progress = run(scenario, "assertive", "walk")["metrics"]["progress"]
        for role in ("car", "walker"):
            self.assertEqual(progress[role]["axis_progress_fraction"], 1.0)
            self.assertFalse(progress[role]["goal_reached"])
            self.assertIsNone(progress[role]["completion_time_s"])

    def test_invalid_manifest_fields_are_rejected(self):
        manifest = Scenario.seeded(7).manifest()
        for change in ({"step_seconds": 0.1}, {"backend": "carla"}, {"horizon_ticks": True}):
            with self.assertRaises(ValueError):
                Scenario.from_manifest({**manifest, **change})
        with self.assertRaises(ValueError):
            replace(Scenario.seeded(7), car=Pose(float("nan"), -1.8, 0.0, 0.0))

    def test_actual_cli_and_live_room_export(self):
        stream = io.StringIO()
        room = Room(ToyEngine(), stream)
        room.join("car", "manual")
        room.advance()
        room.join("walker", "policy")
        room.advance()
        trace = stream.getvalue()
        with self.assertRaisesRegex(ValueError, "both roles"):
            from_trace(io.StringIO(trace), 1)
        with self.assertRaisesRegex(ValueError, "no frame"):
            from_trace(io.StringIO(trace), 5)

        def cli(*args):
            return json.loads(subprocess.check_output(
                [sys.executable, "-m", "opg.evaluate", *args],
                cwd=Path(__file__).resolve().parents[1], text=True))

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "trace.jsonl"
            path.write_text(trace, encoding="utf-8")
            m = cli("export", str(path), "--tick", "2", "--seed", "4")
            self.assertEqual(m["source"], {"kind": "kinematic_trace_state", "tick": 2})
            self.assertEqual(set(m["initial"]["car"]), {"x", "y", "yaw", "speed"})
            self.assertNotIn("applied", m)
            manifest_path = Path(tmp) / "manifest.json"
            manifest_path.write_text(json.dumps(m), encoding="utf-8")
            self.assertEqual(cli("run", str(manifest_path))["scenario"], m)
            self.assertIsNotNone(cli("compare", str(manifest_path))["walker_response"])
            self.assertEqual(cli("example", "--seed", "7"), Scenario.seeded(7).manifest())


if __name__ == "__main__":
    unittest.main()
