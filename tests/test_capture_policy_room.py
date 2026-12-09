from http.client import HTTPConnection
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from opg.capture_policy_room import capture_policy_room
from opg.captured_policy_case import verify_captured_policy_case
from test_captured_policy_case import capture_inputs


SETTINGS = {"role": "car", "fixed": "gap", "baseline_label": "before", "candidate_label": "after",
            "seed": 17, "ticks": 30}
MODULE = "opg.capture_policy_room"


@unittest.skipUnless(os.name == "posix", "paired room requires POSIX")
class CapturePolicyRoomTests(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.root = Path(tempdir.name).resolve()
        self.output = self.root / "output"

    def simulated_recording(self, *, status="paired_start_recorded", capture="saved", reason="graceful_stop",
                            include_ticket=True):
        def launch(recording, **kwargs):
            self.assertEqual(kwargs, {"seconds": 0.3, "require_invite": True,
                                      "strict_paired_continuity": True, "save_first_capture": True})
            sources, _ = capture_inputs(recording, reason=reason, staged=(status == "no_started_trial_recorded"))
            trace, ticket, _, end = sources
            if include_ticket:
                ticket.rename(recording / "capture-ticket.json")
            else:
                ticket.unlink()
            termination = json.loads(end.read_text())
            (recording / "paired-room.json").write_text(json.dumps({
                "schema": "opg.paired-room.v1", "status": status, "strict_paired_continuity": True,
                "receipt_status": "matches_local_clean_stop", "capture_status": capture,
                "termination_reason": reason, "frame_rows": termination["last_tick"],
                "trace_sha256": hashlib.sha256(trace.read_bytes()).hexdigest(),
            }))
            return status
        return launch

    def run_simulated(self, launch):
        with patch(MODULE + ".paired_room", side_effect=launch):
            return capture_policy_room(self.output, **SETTINGS, seconds=.3, require_invite=True)

    def assert_no_case(self, report, expected_status):
        self.assertEqual(report["status"], expected_status)
        self.assertIsNone(report["case"])
        self.assertFalse((self.output / "case").exists())
        self.assertTrue((self.output / "recording" / "trace.jsonl").is_file())
        self.assertEqual(json.loads((self.output / "capture-policy-room.json").read_text()), report)

    def test_eligible_capture_creates_verified_case_without_changing_recording(self):
        report = self.run_simulated(self.simulated_recording())
        self.assertEqual(report["status"], "case_created")
        self.assertEqual(report["capture_tick"], 1)
        self.assertEqual(report["case"], "case")
        self.assertEqual(report["recording"], "recording")
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        case = verify_captured_policy_case(self.output / "case")
        self.assertEqual(case["plan_sha256"], report["plan_sha256"])
        self.assertEqual(case["trace_sha256"], report["trace_sha256"])
        self.assertEqual(case["plan"]["fixed_opposite_policy"], "gap")
        self.assertEqual(case["plan"]["horizon_ticks"], 30)
        trace = (self.output / "recording" / "trace.jsonl").read_bytes()
        self.assertEqual((self.output / "case" / "source-trace.jsonl").read_bytes(), trace)
        self.assertEqual((self.output / "recording" / "capture-ticket.json").read_bytes(),
                         (self.output / "case" / "source-ticket.json").read_bytes())

    def test_clean_staging_interruption_and_no_observed_capture_keep_recording(self):
        outcomes = (
            ("no_started_trial_recorded", "skipped_no_start", "graceful_stop", "no_started_trial_recorded"),
            ("paired_trial_interrupted", "skipped_interrupted", "actor_left", "paired_trial_interrupted"),
            ("paired_start_recorded", "no_eligible_frame_observed", "graceful_stop", "no_eligible_capture"),
            ("paired_start_recorded", "failed", "graceful_stop", "capture_failed"),
        )
        for status, capture, reason, expected in outcomes:
            with self.subTest(expected=expected):
                report = self.run_simulated(
                    self.simulated_recording(status=status, capture=capture, reason=reason, include_ticket=False)
                )
                self.assert_no_case(report, expected)
                shutil.rmtree(self.output)

    def test_case_build_failure_preserves_recording_and_ticket(self):
        with patch(MODULE + ".make_captured_policy_case", side_effect=ValueError("fixture case rejected")):
            report = self.run_simulated(self.simulated_recording())
        self.assert_no_case(report, "case_failed")
        self.assertTrue((self.output / "recording" / "capture-ticket.json").is_file())
        self.assertNotIn("fixture case rejected", json.dumps(report))

    def test_unexpected_room_failure_preserves_available_diagnostics(self):
        def bad(recording, **_kwargs):
            recording.mkdir()
            (recording / "trace.jsonl").write_text("{}\n")
            raise RuntimeError("test: potentially sensitive launcher detail")
        report = self.run_simulated(bad)
        self.assert_no_case(report, "recording_failed")
        self.assertNotIn("sensitive", json.dumps(report))

    def test_invalid_settings_are_rejected_before_room_side_effects(self):
        choices = ({"fixed": "yield"}, {"baseline_label": "after"}, {"candidate_label": "x/y"},
                   {"ticks": 0}, {"seed": -1}, {"seconds": 0}, {"require_invite": 1})
        for overrides in choices:
            with self.subTest(overrides=overrides), patch(MODULE + ".paired_room") as launch:
                with self.assertRaises(ValueError):
                    capture_policy_room(self.output, **{**SETTINGS, **overrides})
                launch.assert_not_called()
                self.assertFalse(self.output.exists())

    def test_symlinked_parent_and_existing_output_do_not_launch(self):
        actual = self.root / "actual"
        actual.mkdir()
        link = self.root / "link"
        link.symlink_to(actual, target_is_directory=True)
        with patch(MODULE + ".paired_room") as launch:
            with self.assertRaisesRegex(ValueError, "without symlinks"):
                capture_policy_room(link / "out", **SETTINGS)
            with self.assertRaises(FileExistsError):
                capture_policy_room(actual, **SETTINGS)
            launch.assert_not_called()
        self.assertEqual(list(actual.iterdir()), [])

    def test_loopback_cli_creates_case_with_two_ready_local_clients(self):
        command = [sys.executable, "-m", MODULE, str(self.output), "--role", "car",
                   "--fixed", "gap", "--baseline-label", "before", "--candidate-label", "after",
                   "--seconds", "1.25", "--ticks", "30"]
        log = self.root / "launcher.log"
        with log.open("wb") as stream, subprocess.Popen(
            command, stdout=stream, stderr=subprocess.STDOUT
        ) as proc:
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    port = re.search(r"http://127\.0\.0\.1:(\d+)/", log.read_text())
                    if port:
                        break
                    if proc.poll() is not None:
                        self.fail(log.read_text())
                    time.sleep(.01)
                else:
                    self.fail("Loopback room did not announce itself.")
                conn = HTTPConnection("127.0.0.1", int(port[1]), timeout=2)
                try:
                    def call(route, body, token=None):
                        headers = {"Authorization": f"Bearer {token}"} if token else {}
                        conn.request("POST", route, body=json.dumps(body), headers=headers)
                        with conn.getresponse() as reply:
                            self.assertIn(reply.status, (200, 201))
                            return json.load(reply)

                    actions = {"car": {"steer": 0, "throttle": .65, "brake": 0},
                               "walker": {"dx": 0, "dy": 1, "speed": 1.4}}
                    ids = {role: call("/join", {"mode": "policy", "role": role}) for role in actions}
                    for role, action in actions.items():
                        call("/ready", {"action": action}, ids[role]["token"])
                finally:
                    conn.close()
                self.assertEqual(proc.wait(timeout=8), 0, log.read_text())
                report = json.loads((self.output / "capture-policy-room.json").read_text())
                self.assertEqual(report["status"], "case_created")
                self.assertGreaterEqual(report["capture_tick"], 1)
                case = verify_captured_policy_case(self.output / "case")
                self.assertEqual(report["plan_sha256"], case["plan_sha256"])
                for seat in ids.values():
                    self.assertNotIn(seat["token"], log.read_text())
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=5)


if __name__ == "__main__":
    unittest.main()
