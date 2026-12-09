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

from opg.capture_resolve import load_ticket, resolve_capture
from opg.client import LiveClient
from opg.receipt import verify_receipt


@unittest.skipUnless(os.name == "posix", "practice uses POSIX clean stop")
class PracticeCaptureTests(unittest.TestCase):
    def command(self, output, seconds, *flags):
        return [
            sys.executable, "-m", "opg", "practice", str(output),
            "--human-role", "car", "--example-peer", "--seconds", str(seconds), *flags,
        ]

    def test_first_observed_ticket_resolves_after_clean_stop(self):
        with tempfile.TemporaryDirectory() as root:
            output = Path(root) / "session"
            ticket_path = output / "capture-ticket.json"
            with subprocess.Popen(self.command(output, 4, "--save-first-capture"),
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) as process:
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
                        # Keep the same roles present across several polling intervals.
                        deadline = time.monotonic() + .9
                        while time.monotonic() < deadline:
                            surrogate.observe()
                            time.sleep(.025)
                        self.assertFalse(ticket_path.exists(), "published before clean stop")
                    process.send_signal(signal.SIGINT)
                    stdout, stderr = process.communicate(timeout=8)
                finally:
                    if process.poll() is None:
                        process.terminate()
                        process.communicate(timeout=8)
            self.assertEqual(process.returncode, 0, stderr)
            self.assertIn("Saved the first observed eligible capture ticket.", stdout)
            trace_path = output / "trace.jsonl"
            verified = verify_receipt(trace_path, output / "receipt.json")
            with ticket_path.open("rb") as stream:
                ticket = load_ticket(stream)
            self.assertEqual(set(ticket), {"schema", "recording_id", "tick", "frame_sha256"})
            with trace_path.open("rb") as stream:
                resolved = resolve_capture(stream, ticket)
            self.assertEqual(resolved["trace_sha256"], verified["trace_sha256"])
            self.assertLess(ticket["tick"], verified["ticks"], "must not pick the final frame")
            report = json.loads((output / "practice.json").read_text())
            self.assertEqual(report["capture_status"], "saved")
            self.assertEqual(report["human_input"], "not_verified")

    def test_staging_timeout_is_clean_with_or_without_the_option(self):
        for flags in (("--save-first-capture",), ()):
            with self.subTest(flags=flags), tempfile.TemporaryDirectory() as root:
                output = Path(root) / "session"
                result = subprocess.run(self.command(output, .4, *flags),
                                        capture_output=True, text=True, timeout=8)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("No paired trial started", result.stdout)
                self.assertFalse((output / "capture-ticket.json").exists())
                report = json.loads((output / "practice.json").read_text())
                self.assertEqual(report["status"], "no_started_trial_recorded")
                if flags:
                    self.assertEqual(report["capture_status"], "no_eligible_frame_observed")
                    self.assertIn("No eligible capture frame was observed.", result.stdout)
                else:
                    self.assertNotIn("capture_status", report)
                    self.assertNotIn("capture frame", result.stdout)


if __name__ == "__main__":
    unittest.main()
