import json
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import unittest

from opg.client import LiveClient
from opg.policy_spec import spec_digest
from opg.receipt import verify_receipt


class PracticeTests(unittest.TestCase):
    def arguments(self, destination, seconds):
        return [
            sys.executable, "-m", "opg.practice", str(destination),
            "--human-role", "car", "--peer-spec", "examples/walker_rule_policy.json",
            "--seconds", str(seconds),
        ]

    def test_no_operator_creates_clean_header_only_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "saved"
            result = subprocess.run(self.arguments(saved, .35), check=True,
                                    capture_output=True, text=True, timeout=8)
            self.assertIn("No paired trial started", result.stdout)
            report = json.loads((saved / "practice.json").read_text())
            self.assertEqual(report["status"], "no_started_trial_recorded")
            self.assertEqual(report["frame_rows"], 0)
            self.assertEqual(report["declared_policy"]["sha256"],
                             spec_digest(json.loads((saved / "peer-spec.json").read_text())))
            self.assertEqual(verify_receipt(saved / "trace.jsonl", saved / "receipt.json")["ticks"], 0)
            again = subprocess.run(self.arguments(saved, .35), capture_output=True, timeout=8)
            self.assertNotEqual(again.returncode, 0)

    def test_manual_api_surrogate_and_interrupt_keep_verified_room_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "saved"
            process = subprocess.Popen(self.arguments(saved, 4), stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True)
            try:
                line = process.stdout.readline()
                url = re.search(r"http://127\.0\.0\.1:[0-9]+/", line)[0]
                with LiveClient("car", mode="manual", url=url) as surrogate:
                    surrogate.ready({"throttle": 0.1, "steer": 0, "brake": 0})
                    import time
                    deadline = time.monotonic() + 2
                    while surrogate.trial_status()["phase"] != "running":
                        self.assertLess(time.monotonic(), deadline)
                        surrogate.observe()
                        time.sleep(.025)
                process.send_signal(signal.SIGINT)
                process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0)
                report = json.loads((saved / "practice.json").read_text())
                self.assertEqual(report["status"], "paired_start_recorded")
                self.assertEqual(report["human_input"], "not_verified")
                self.assertEqual(report["receipt_status"], "matches_local_clean_stop")
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=8)
