import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.scenario import Scenario


@unittest.skipUnless(os.name == "posix", "the bridge requires POSIX pipes")
class OfflineStdioExampleTest(unittest.TestCase):
    def test_standalone_parent_finishes_fresh_episode_without_overwriting(self):
        with tempfile.TemporaryDirectory() as directory:
            source = Path(directory) / "scenario.json"
            output = Path(directory) / "result.json"
            source.write_text(json.dumps(Scenario.seeded(seed=7, horizon_ticks=10).manifest()))
            cmd = [sys.executable, "-m", "examples.offline_stdio_controller",
                   "walker", str(source), str(output)]
            completed = subprocess.run(cmd, capture_output=True, text=True, timeout=6)
            self.assertEqual(completed.returncode, 0, completed.stderr)
            result = json.loads(output.read_text())
            self.assertEqual(result["schema"], "opg.policy-offline-result.v1")
            self.assertEqual(result["decisions"], 10)
            self.assertGreater(result["outcome"]["metrics"]["progress"]["walker"]
                               ["axis_progress_fraction"], 0)
            original = output.read_bytes()
            refused = subprocess.run(cmd, capture_output=True, timeout=6)
            self.assertNotEqual(refused.returncode, 0)
            self.assertEqual(output.read_bytes(), original)
