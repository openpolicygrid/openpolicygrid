import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class ResearchReferenceTests(unittest.TestCase):
    def test_cli_produces_identical_hashed_offline_examples_without_clobbering(self):
        with tempfile.TemporaryDirectory() as tmp:
            first, second = (Path(tmp) / name for name in ("first", "second"))
            command = [sys.executable, "-m", "examples.generate_research_reference"]
            for out in (first, second):
                subprocess.run([*command, str(out)], check=True, capture_output=True)
            manifest = json.loads((first / "manifest.json").read_bytes())
            self.assertEqual((first / "manifest.json").read_bytes(),
                             (second / "manifest.json").read_bytes())
            self.assertEqual(set(manifest["files"]), {p.name for p in first.iterdir()} - {"manifest.json"})
            for name, expected_hash in manifest["files"].items():
                content = (first / name).read_bytes()
                self.assertEqual(hashlib.sha256(content).hexdigest(), expected_hash)
                self.assertEqual(content, (second / name).read_bytes())
            cohort = json.loads((first / "cohort.report.json").read_bytes())
            self.assertEqual(cohort["summary"]["recording_count"], 2)
            self.assertEqual(cohort["summary"]["selected_tick_count"], 5)
            timing = json.loads((first / "timing-factorial.json").read_bytes())
            self.assertEqual(timing["schema"], "opg.timing-factorial.v1")
            self.assertEqual(len(timing["pairs"]), 3)
            self.assertEqual(set(timing["pairs"][0]["arms"]),
                             {"neither", "observation_only", "actuation_only", "both"})
            existing = subprocess.run([*command, str(first)], capture_output=True, check=False)
            self.assertNotEqual(existing.returncode, 0)
            self.assertEqual(json.loads((first / "manifest.json").read_bytes()), manifest)
