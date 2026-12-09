import json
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
from opg.policy_spec import load_spec, spec_digest
from opg.receipt import verify_receipt


class BuiltinPracticeTests(unittest.TestCase):
    def command(self, saved, role, *flags):
        return [
            sys.executable, "-m", "opg.practice", str(saved), "--human-role", role,
            "--seconds", "4", *flags,
        ]

    def test_builtin_reaches_paired_start_for_either_role(self):
        controls = {
            "car": {"steer": 0, "throttle": 0.1, "brake": 0},
            "walker": {"dx": 0, "dy": 1, "speed": 1.4},
        }
        for human_role, peer_role in (("car", "walker"), ("walker", "car")):
            with self.subTest(human_role=human_role), tempfile.TemporaryDirectory() as tmp:
                saved = Path(tmp) / "saved"
                with subprocess.Popen(self.command(saved, human_role, "--example-peer"),
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      text=True) as process:
                    try:
                        self.assertTrue(select.select([process.stdout], [], [], 5)[0],
                                        "No practice room announcement")
                        line = process.stdout.readline()
                        match = re.search(r"http://127\.0\.0\.1:[0-9]+/", line)
                        self.assertIsNotNone(match, line)
                        example_notice = process.stdout.readline()
                        with LiveClient(human_role, mode="manual", url=match[0]) as surrogate:
                            surrogate.ready(controls[human_role])
                            deadline = time.monotonic() + 3
                            while surrogate.trial_status()["phase"] != "running":
                                self.assertLess(time.monotonic(), deadline)
                                surrogate.observe()
                                time.sleep(.025)
                        process.send_signal(signal.SIGINT)
                        stdout, stderr = process.communicate(timeout=8)
                    finally:
                        if process.poll() is None:
                            process.terminate()
                            process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0, stderr)
                self.assertIn(f"Built-in {peer_role} example: illustrative", example_notice)
                self.assertIn("Saved a paired recording.", stdout)
                spec = json.loads((saved / "peer-spec.json").read_text())
                with (Path(__file__).resolve().parents[1] / "examples"
                      / f"{peer_role}_rule_policy.json").open("rb") as example:
                    self.assertEqual(spec, load_spec(example))
                report = json.loads((saved / "practice.json").read_text())
                self.assertEqual(report["status"], "paired_start_recorded")
                self.assertEqual(report["declared_policy"],
                                 {"role": peer_role, "sha256": spec_digest(spec)})
                self.assertEqual(report["human_input"], "not_verified")
                verified = verify_receipt(saved / "trace.jsonl", saved / "receipt.json")
                self.assertEqual(report["frame_rows"], verified["ticks"])

    def test_peer_options_are_exclusive_and_required(self):
        with tempfile.TemporaryDirectory() as tmp:
            saved = Path(tmp) / "saved"
            for flags in ((), ("--example-peer", "--peer-spec", "unused.json")):
                with self.subTest(flags=flags):
                    result = subprocess.run(self.command(saved, "car", *flags), timeout=5,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 2, result.stderr)
                    self.assertIn("--peer-spec", result.stderr)
                    self.assertIn("--example-peer", result.stderr)
                    self.assertFalse(saved.exists())
