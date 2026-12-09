import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix", "requires POSIX pipes")
class ExternalCrossingDemoTest(unittest.TestCase):
    def test_complete_two_arm_reactive_comparison_headlessly(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "comparison"
            command = subprocess.run(
                [sys.executable, "-m", "examples.external_crossing_demo", str(output),
                 "--seed", "13", "--role", "car"],
                capture_output=True, text=True, timeout=60, check=False,
            )
            self.assertEqual(command.returncode, 0, command.stdout + command.stderr)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o700)
            self.assertIn("verified matched local crossing comparison", command.stdout)
            comparison = json.loads((output / "comparison.json").read_text())
            self.assertEqual(comparison["status"], "verified_local_external_crossing_comparison")
            self.assertEqual(comparison["role"], "car")
            self.assertEqual(comparison["horizon_ticks"], 90)
            self.assertEqual(comparison["seed"], 13)
            self.assertGreater(comparison["candidate_minus_baseline"]["car_progress_m"], 4)
            self.assertGreaterEqual(comparison["candidate_minus_baseline"]["external_action_changes"], 1)
            for arm in ("baseline", "candidate"):
                result = json.loads((output / arm / "external-crossing-arm.json").read_text())
                self.assertEqual(result["fresh_command_ticks"], {"car": 90, "walker": 90})
                self.assertEqual(result["plan_sha256"], comparison["plan_sha256"])

    def test_fixed_controller_rejects_non_protocol_input_without_stdout_noise(self):
        command = subprocess.run(
            [sys.executable, "-m", "examples.external_crossing_demo", "--controller", "car", "baseline"],
            capture_output=True, text=True, input="this is not protocol\n", timeout=4, check=False,
        )
        self.assertNotEqual(command.returncode, 0)
        self.assertEqual(command.stdout, "")
        self.assertIn("before a valid complete exchange", command.stderr)


if __name__ == "__main__":
    unittest.main()
