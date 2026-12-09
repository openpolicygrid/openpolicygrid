import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class DecisionReferenceTest(unittest.TestCase):
    def test_real_local_recording_fit_holdout_and_separate_closed_loop(self):
        with tempfile.TemporaryDirectory() as temp:
            output = Path(temp) / "reference"
            command = [sys.executable, "-m", "examples.generate_decision_reference", str(output)]
            completed = subprocess.run(command, capture_output=True, text=True, timeout=15)
            self.assertEqual(completed.returncode, 0, completed.stderr)

            def load(name):
                return json.loads((output / name).read_bytes())

            manifest = load("manifest.json")
            self.assertEqual(manifest["schema"], "opg.decision-reference.v1")
            self.assertEqual(len(manifest["files"]), 10)
            for name, digest in manifest["files"].items():
                self.assertEqual(digest, hashlib.sha256((output / name).read_bytes()).hexdigest())
            recordings = []
            for name in ("train-a", "train-b", "holdout"):
                exported = load(name + "-issued.json")
                self.assertEqual(exported["trace_sha256"], manifest["files"][name + ".jsonl"])
                self.assertEqual(len(exported["rows"]), 24)
                self.assertTrue(any(row["observation"]["nearby"] for row in exported["rows"]))
                self.assertTrue(any(not row["observation"]["nearby"] for row in exported["rows"]))
                recordings.append(exported["trace_sha256"])
            self.assertEqual(len(set(recordings)), 3)
            split = load("split.json")
            self.assertEqual({item["trace_sha256"] for item in split["partitions"]["train"]},
                             set(recordings[:2]))
            self.assertEqual(split["partitions"]["holdout"][0]["trace_sha256"], recordings[-1])
            fit = load("fit.json")
            self.assertEqual(fit["training_counts"], {"recordings": 2, "rows": 48})
            score = load("score.json")
            self.assertEqual(score["split_sha256"], fit["split_sha256"])
            error = score["heldout_action_fit"]["mean_action_mse"]
            self.assertLess(error["stump"], error["constant"])
            self.assertEqual(score["closed_loop"]["fixed_opposite_policy"], "gap")
            self.assertFalse(score["closed_loop"]["metrics"]["stump"]["dual_completion"])
            refused = subprocess.run(command, capture_output=True, text=True, timeout=4)
            self.assertEqual(refused.returncode, 2)
            self.assertEqual(load("manifest.json"), manifest)
