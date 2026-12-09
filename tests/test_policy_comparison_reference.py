import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(os.name == "posix", "reference requires POSIX pipes")
class PolicyComparisonReferenceTests(unittest.TestCase):
    def test_actual_paired_reference_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / "comparison"
            command = [sys.executable, "-m", "examples.generate_policy_comparison", str(output)]
            subprocess.run(command, check=True, timeout=30, capture_output=True)
            files = {file.name: file.read_bytes() for file in output.iterdir()}
            self.assertEqual(set(files), {"scenario.json", "plan.json", "baseline.json",
                                         "candidate.json", "comparison.json"})
            baseline = json.loads(files["baseline.json"])
            candidate = json.loads(files["candidate.json"])
            report = json.loads(files["comparison.json"])
            self.assertEqual((baseline["arm"], candidate["arm"]), ("baseline", "candidate"))
            self.assertEqual(baseline["plan_sha256"], candidate["plan_sha256"])
            self.assertEqual(baseline["plan_sha256"], report["plan_sha256"])
            self.assertEqual(report["status"], "complete")
            self.assertGreater(report["candidate_minus_baseline"]["progress"]["car"]
                               ["axis_progress_fraction"], 0)
            self.assertEqual(report["controller_identity"], "operator_declaration_only")
            repeated = subprocess.run(command, timeout=5, capture_output=True)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual({file.name: file.read_bytes() for file in output.iterdir()}, files)


if __name__ == "__main__":
    unittest.main()
