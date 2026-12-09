"""Loopback regression coverage; the participant is an API surrogate, not a browser."""
import json
import os
from pathlib import Path
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from opg.client import LiveClient
from opg.receipt import verify_receipt


ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ("capture-ticket.json", "capture-study.json", "capture-report.html")


@unittest.skipUnless(sys.platform.startswith("linux"), "portable practice verified on Linux")
class PracticeReviewIntegrationTests(unittest.TestCase):
    def env(self):
        return {key: value for key, value in os.environ.items() if not key.startswith("PYTHON")}

    def run_started(self, command, output, *, cwd, env):
        with subprocess.Popen(command, cwd=cwd, env=env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as process:
            try:
                self.assertTrue(select.select([process.stdout], [], [], 5)[0])
                line = process.stdout.readline()
                url = re.search(r"http://127\.0\.0\.1:[0-9]+/", line)
                self.assertIsNotNone(url, line)
                with LiveClient("car", mode="manual", url=url[0]) as surrogate:
                    surrogate.ready({"steer": 0, "throttle": .1, "brake": 0})
                    deadline = time.monotonic() + 3
                    while surrogate.trial_status()["phase"] != "running":
                        self.assertLess(time.monotonic(), deadline, "room stayed staging")
                        surrogate.observe()
                        time.sleep(.025)
                    deadline = time.monotonic() + .9
                    while time.monotonic() < deadline:
                        surrogate.observe()
                        time.sleep(.025)
                    for name in ARTIFACTS:
                        self.assertFalse((output / name).exists(), "published before clean stop")
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=10)
            finally:
                if process.poll() is None:
                    process.terminate()
                    process.communicate(timeout=10)
        self.assertEqual(process.returncode, 0, stderr)
        report = json.loads((output / "practice.json").read_text())
        verified = verify_receipt(output / "trace.jsonl", output / "receipt.json")
        self.assertEqual(verified["status"], "matches_local_clean_stop")
        self.assertEqual(report["trace_sha256"], verified["trace_sha256"])
        self.assertEqual(report["status"], "paired_start_recorded")
        self.assertEqual(report["capture_status"], "saved")
        self.assertEqual(report["human_input"], "not_verified")
        return report, stdout, stderr

    def args(self, output, seconds):
        return [str(output), "--human-role", "car", "--example-peer",
                "--seconds", str(seconds), "--review"]

    def test_portable_loopback_review_and_staging_skip(self):
        with tempfile.TemporaryDirectory() as root:
            work = Path(root)
            archive = work / "opg.pyz"
            subprocess.run([sys.executable, str(ROOT / "tools/build_portable.py"), str(archive)],
                           cwd=work, env=self.env(), capture_output=True, check=True, timeout=10)
            base = [sys.executable, "-I", str(archive), "practice"]
            output = work / "review"
            report, stdout, _ = self.run_started(base + self.args(output, 6), output,
                                                  cwd=work, env=self.env())
            self.assertEqual(report["review_status"], "saved")
            self.assertIn("Saved the local review to capture-report.html.", stdout)
            for name in ARTIFACTS:
                self.assertTrue((output / name).is_file())
            study = json.loads((output / ARTIFACTS[1]).read_text())
            self.assertEqual(study["ticket"], json.loads((output / ARTIFACTS[0]).read_text()))
            self.assertEqual(study["trace_sha256"], report["trace_sha256"])
            html = (output / ARTIFACTS[2]).read_text()
            self.assertIn("The fixed bundled policy is not the live peer.", html)
            self.assertNotIn("<script", html.lower())
            check = subprocess.run([sys.executable, "-I", str(archive), "capture-resolve",
                                    str(output / "trace.jsonl"), str(output / ARTIFACTS[0])],
                                   cwd=work, env=self.env(), capture_output=True, text=True,
                                   check=True, timeout=8)
            self.assertEqual(json.loads(check.stdout)["trace_sha256"], report["trace_sha256"])

            staging = work / "staging"
            result = subprocess.run(base + self.args(staging, .4), cwd=work, env=self.env(),
                                    capture_output=True, text=True, timeout=8)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Skipped the local review", result.stdout)
            report = json.loads((staging / "practice.json").read_text())
            self.assertEqual(report["capture_status"], "no_eligible_frame_observed")
            self.assertEqual(report["review_status"], "no_eligible_frame_observed")
            for name in ARTIFACTS:
                self.assertFalse((staging / name).exists())

    def test_review_error_does_not_discard_clean_recording(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "session"
            wrapped = (
                "from unittest.mock import patch\n"
                "from opg.practice import main\n"
                "with patch('opg.practice.write_practice_review', side_effect=ValueError('detail')):\n"
                "    main()\n"
            )
            report, _, stderr = self.run_started(
                [sys.executable, "-c", wrapped, *self.args(output, 6)], output,
                cwd=ROOT, env=self.env())
            self.assertEqual(report["review_status"], "failed")
            self.assertIn("the verified recording was saved", stderr)
            self.assertNotIn("detail", stderr)
            self.assertTrue((output / ARTIFACTS[0]).is_file())
            for name in ARTIFACTS[1:]:
                self.assertFalse((output / name).exists())


if __name__ == "__main__":
    unittest.main()
