import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.crossing_onset_design import (
    MAX_DESIGN_BYTES,
    load_crossing_onset_design,
    make_crossing_onset_design,
    validate_crossing_onset_design,
)
from opg.encounter import _digest
from opg.scenario import Scenario


class CrossingOnsetDesignTests(unittest.TestCase):
    def test_prediction_uses_declared_motion_and_not_evaluated_outcomes(self):
        with patch("opg.evaluate.run", side_effect=AssertionError("must not simulate")), patch(
                "opg.engine.ToyEngine.step", side_effect=AssertionError("must not step")):
            design = make_crossing_onset_design()
        step, baseline = design["step_seconds"], design["base_onset_tick"]
        nominal = design["nominal_arrival"]
        walker_speed = design["walker_speed_mps"]
        self.assertGreater(walker_speed, 0)
        self.assertLessEqual(walker_speed, 2.5)
        self.assertEqual(design["car_policies"], ["assertive", "yield", "stopped"])
        expected_order = ["walker_first", "near_overlap", "car_first"]
        self.assertEqual([row["geometry"] for row in design["geometries"]], expected_order)
        for row in design["geometries"]:
            by_geometry = [cell for cell in design["cells"] if cell["geometry"] == row["geometry"]]
            scenario = Scenario.from_manifest(by_geometry[0]["scenario"])
            self.assertEqual(scenario.car.speed, nominal["car_speed_mps"])
            self.assertEqual(scenario.car.y, nominal["walker_near_lane_y_m"])
            self.assertEqual(scenario.walker.x, nominal["car_crossing_x_m"])
            car_s = (nominal["car_crossing_x_m"] - scenario.car.x) / nominal["car_speed_mps"]
            walker_s = baseline * step + (nominal["walker_near_lane_y_m"] - scenario.walker.y) / walker_speed
            difference = car_s - walker_s
            self.assertAlmostEqual(row["nominal_car_arrival_s"], car_s)
            self.assertAlmostEqual(row["nominal_walker_arrival_s"], walker_s)
            self.assertAlmostEqual(row["nominal_car_minus_walker_s"], difference)
            threshold = nominal["near_overlap_threshold_s"]
            expected = ("near_overlap" if abs(difference) <= threshold else
                        "walker_first" if difference > 0 else "car_first")
            self.assertEqual(row["geometry"], expected)
        self.assertEqual([row["nominal_car_minus_walker_s"] for row in design["geometries"]], [1.5, 0., -1.5])

    def test_full_factorial_geometry_is_identical_under_every_onset(self):
        design = make_crossing_onset_design()
        self.assertEqual(len(design["cells"]), 9)
        self.assertEqual(design["offsets_ticks"], [-12, 0, 12])
        self.assertEqual(design["horizon_ticks"], 200)
        self.assertEqual([cell["onset_tick"] for cell in design["cells"]], [18, 30, 42] * 3)
        starts = {}
        for cell in design["cells"]:
            scenario = Scenario.from_manifest(cell["scenario"])
            self.assertEqual(scenario, Scenario.from_manifest(
                starts.setdefault(cell["geometry"], cell["scenario"])))
            self.assertEqual(scenario.walker.speed, 0.)
            self.assertIsNone(scenario.source_tick)
            self.assertEqual(scenario.horizon_ticks, design["horizon_ticks"])
            self.assertEqual(cell["onset_tick"], design["base_onset_tick"] + cell["offset_ticks"])
            self.assertGreaterEqual(cell["onset_tick"], 0)
            seconds_to_goal = (scenario.walker_goal_y - scenario.walker.y) / design["walker_speed_mps"]
            self.assertGreaterEqual((scenario.horizon_ticks - cell["onset_tick"]) * design["step_seconds"],
                                    seconds_to_goal)
        self.assertEqual(len({case["seed"] for case in starts.values()}), 3)

    def test_canonical_validation_rejects_altered_or_trimmed_even_when_rehashed(self):
        design = make_crossing_onset_design()
        self.assertEqual(validate_crossing_onset_design(json.loads(json.dumps(design))), design)
        for modifications in (
            {"cells": design["cells"][1:]}, {"cells": list(reversed(design["cells"]))},
            {"offsets_ticks": [-12, 0]}, {"base_onset_tick": 12}, {"horizon_ticks": 240},
            {"walker_speed_mps": 2.0}, {"car_policies": ["assertive", "yield"]},
        ):
            with self.subTest(modifications=modifications):
                bad = {**design, **modifications}
                bad["design_sha256"] = _digest({key: value for key, value in bad.items()
                                                   if key != "design_sha256"})
                with self.assertRaisesRegex(ValueError, "frozen benchmark"):
                    validate_crossing_onset_design(bad)
        bad = copy.deepcopy(design)
        bad["cells"][0]["scenario"]["initial"]["walker"]["speed"] = True
        with self.assertRaisesRegex(ValueError, "frozen benchmark"):
            validate_crossing_onset_design(bad)

    @unittest.skipUnless(os.name == "posix", "requires safe POSIX file loading")
    def test_cli_writes_only_once_and_loader_rejects_bad_sources(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            file = root / "frozen.json"
            args = [sys.executable, "-m", "opg.crossing_onset_design", str(file)]
            run = subprocess.run(args, capture_output=True, text=True, check=False, timeout=5)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(load_crossing_onset_design(file), make_crossing_onset_design())
            raw = file.read_bytes()
            repeat = subprocess.run(args, capture_output=True, text=True, check=False, timeout=5)
            self.assertEqual(repeat.returncode, 2)
            self.assertEqual(file.read_bytes(), raw)
            link = root / "link.json"
            link.symlink_to(file)
            with self.assertRaisesRegex(ValueError, "unsafe"):
                load_crossing_onset_design(link)
            file.write_bytes(raw.rstrip()[:-1] + b', "schema": "opg.crossing-onset-design.v1"}')
            with self.assertRaisesRegex(ValueError, "Malformed"):
                load_crossing_onset_design(file)
            file.write_bytes(b" " * (MAX_DESIGN_BYTES + 1))
            with self.assertRaisesRegex(ValueError, "oversized"):
                load_crossing_onset_design(file)


if __name__ == "__main__":
    unittest.main()
