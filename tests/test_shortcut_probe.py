import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ShortcutProbeTest(unittest.TestCase):
    def test_reproduces_shortcut_without_calling_it_a_rollout_win(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "shortcut"
            command = [sys.executable, "-m", "examples.generate_shortcut_probe", str(output)]
            subprocess.run(command, check=True, capture_output=True, timeout=15)
            report = json.loads((output / "summary.json").read_text())
            design = json.loads((output / "design.json").read_text())
            manifest = json.loads((output / "manifest.json").read_text())
            self.assertEqual(len(manifest), 11)
            for filename, expected in manifest.items():
                self.assertEqual(hashlib.sha256((output / filename).read_bytes()).hexdigest(),
                                 expected)
            scenes = list(design["scenarios"].values())
            self.assertEqual(scenes[0]["initial"]["car"], scenes[1]["initial"]["car"])
            self.assertNotEqual(scenes[0]["initial"]["walker"]["y"],
                                scenes[1]["initial"]["walker"]["y"])

            unrestricted = report["results"]["unconstrained"]
            restricted = report["results"]["visibility_only"]
            self.assertEqual(unrestricted["selected_feature"], "peer.y")
            self.assertEqual(restricted["selected_feature"], "peer.visible")
            for arm in (unrestricted, restricted):
                self.assertLess(arm["heldout_action_fit"]["mean_action_mse"]["stump"], 1e-12)
                self.assertTrue(arm["fresh_starts"]["reference_y"]["first_action"]
                                ["matches_within_tolerance"])
                self.assertFalse(arm["fresh_starts"]["shifted_y"]["closed_loop_metrics"]
                                 ["fitted"]["dual_completion"])
            bad = unrestricted["fresh_starts"]["shifted_y"]["first_action"]
            good = restricted["fresh_starts"]["shifted_y"]["first_action"]
            self.assertFalse(bad["matches_within_tolerance"])
            self.assertGreater(bad["action"]["throttle"], 0.6)
            self.assertTrue(good["matches_within_tolerance"])
            self.assertAlmostEqual(good["action"]["brake"], 1.0)
            self.assertNotEqual(subprocess.run(command, capture_output=True, timeout=15).returncode, 0)
            self.assertEqual(hashlib.sha256((output / "summary.json").read_bytes()).hexdigest(),
                             manifest["summary.json"])


if __name__ == "__main__":
    unittest.main()
