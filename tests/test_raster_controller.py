import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from examples.raster_controller import decide
from opg.policy_wire import _request
from opg.scenario import Pose, Scenario


class RasterControllerTest(unittest.TestCase):
    def test_example_reacts_only_to_reported_occupancy(self):
        ego = dict(role="car", x=0, y=0, yaw=0, speed=0)
        road = dict(half_width=4, crossing_x=0, crossing_half_width=1.6)

        def action(peer):
            return decide(_request("car", 1, dict(tick=0, ego=ego, nearby=peer, road=road)))

        self.assertEqual(action([])["brake"], 1)
        self.assertEqual(action([dict(ego, role="walker", x=2)])["brake"], 1)
        self.assertEqual(action([dict(ego, role="walker", x=4)])["throttle"], 0.2)
        self.assertEqual(action([dict(ego, role="walker", x=18)])["brake"], 1)

    @unittest.skipUnless(os.name == "posix", "the bridge requires POSIX pipes")
    def test_offline_example_replies_and_moves(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "scenario.json"
            output = Path(directory) / "result.json"
            start = Scenario(0, Pose(-7, -1.8, 0, 0), Pose(0, -6, 0, 0), horizon_ticks=8)
            source.write_text(json.dumps(start.manifest()))
            child = subprocess.run(
                [sys.executable, "-m", "examples.raster_controller", "offline", "car",
                 str(source), str(output)], capture_output=True, text=True, timeout=6,
            )
            self.assertEqual(child.returncode, 0, child.stderr)
            report = json.loads(output.read_text())
            self.assertEqual(report["decisions"], 8)
            self.assertGreater(report["outcome"]["metrics"]["progress"]["car"]
                               ["axis_progress_fraction"], 0)


if __name__ == "__main__":
    unittest.main()
