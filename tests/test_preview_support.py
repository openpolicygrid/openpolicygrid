import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from opg.captured_policy_case import make_captured_policy_case
from opg.preview_support import preview_support
from test_captured_policy_case import capture_inputs


_PAIRS = {
    "case_created": ("paired_start_recorded", "saved", "graceful_stop"),
    "case_failed": ("paired_start_recorded", "saved", "graceful_stop"),
    "capture_failed": ("paired_start_recorded", "failed", "graceful_stop"),
    "no_eligible_capture": ("paired_start_recorded", "no_eligible_frame_observed", "graceful_stop"),
    "no_started_trial_recorded": ("no_started_trial_recorded", "skipped_no_start", "graceful_stop"),
    "paired_trial_interrupted": ("paired_trial_interrupted", "skipped_interrupted", "actor_left"),
}


def _write(path, item):
    path.write_text(json.dumps(item, sort_keys=True, indent=2) + "\n")


def fixture(session, status="case_created"):
    session.mkdir(mode=0o700)
    directory = session / "recording"
    recording, capture, reason = _PAIRS[status]
    (trace_file, fixture_ticket, receipt, termination), actors = capture_inputs(
        directory, reason=reason, staged=recording == "no_started_trial_recorded"
    )
    directory.chmod(0o700)
    ticket = directory / "capture-ticket.json"
    if capture == "saved":
        fixture_ticket.rename(ticket)
    else:
        fixture_ticket.unlink()
    digest = hashlib.sha256(trace_file.read_bytes()).hexdigest()
    recorded_ticks = json.loads(termination.read_text())["last_tick"]
    _write(directory / "paired-room.json", {
        "schema": "opg.paired-room.v1", "status": recording, "trace_sha256": digest,
        "frame_rows": recorded_ticks, "receipt_status": "matches_local_clean_stop",
        "stop_reason": reason if reason != "graceful_stop" else "signal", "strict_paired_continuity": True,
        "termination_reason": reason, "capture_status": capture,
    })
    summary = {"schema": "opg.capture-policy-room.v1", "status": status, "recording": "recording", "case": None,
               "recording_status": recording, "capture_status": capture, "trace_sha256": digest,
               "termination_reason": reason}
    if status == "case_created":
        case = make_captured_policy_case(trace_file, ticket, receipt, termination, session / "case",
                                         role="car", fixed="gap", baseline_label="private_baseline_label",
                                         candidate_label="private_candidate_label", ticks=30)
        summary.update(case="case", capture_tick=case["capture_tick"], plan_sha256=case["plan_sha256"])
    _write(session / "capture-policy-room.json", summary)
    return summary, actors


@unittest.skipUnless(os.name == "posix", "requires POSIX private artifact reads")
class PreviewSupportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.session = self.root / "private-session-path"

    def assert_unverified(self, status, path=None):
        self.assertEqual(preview_support(path or self.session), {
            "schema": "opg.preview-support.v1", "status": status, "recording": "unverified",
            "termination": "unverified", "recorded_ticks": None, "capture": "unverified", "case": "unverified",
        })

    def test_verified_case_ready_cli_emits_only_sanitized_values(self):
        original, actors = fixture(self.session)
        # Unrelated private artifacts must never be read by support.
        invites = self.session / "recording" / ".seat-invites.json"
        invite_secret = "never-forward-invite"
        _write(invites, {"invites": {"car": invite_secret}})
        support = preview_support(self.session)
        self.assertEqual(support, {
            "schema": "opg.preview-support.v1", "status": "case_ready", "recording": "verified_started",
            "termination": "graceful_stop", "recorded_ticks": 2, "capture": "verified", "case": "verified",
        })
        cmd = [sys.executable, "-m", "opg.preview_support", str(self.session)]
        process = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout), support)
        self.assertEqual(process.stderr, "")
        for secret in (str(self.session), invite_secret, original["trace_sha256"], original["plan_sha256"],
                       "private_baseline_label", "private_candidate_label", "recording_id", "frame_sha256",
                       *(value for actor in actors.values() for value in actor.values())):
            self.assertNotIn(secret, process.stdout)
        self.assertTrue(invites.is_file())

    def test_no_start_and_interruption_need_verified_recordings(self):
        for status, public, recording, ticks, reason in (
            ("no_started_trial_recorded", "no_start", "verified_staging", 0, "graceful_stop"),
            ("paired_trial_interrupted", "interrupted", "verified_started", 2, "actor_left"),
        ):
            with self.subTest(status=status):
                path = self.root / public
                fixture(path, status)
                result = preview_support(path)
                self.assertEqual((result["status"], result["recording"], result["recorded_ticks"],
                                  result["capture"], result["termination"]),
                                 (public, recording, ticks, "skipped", reason))
                receipt = path / "recording" / "receipt.json"
                receipt.write_bytes(b'{"receipt_schema":1}')
                self.assert_unverified("inconsistent", path)

    def test_capture_and_case_errors_are_distinct_from_no_observed_ticket(self):
        for status, capture in (("no_eligible_capture", "not_observed"), ("capture_failed", "failed"),
                                ("case_failed", "verified")):
            with self.subTest(status=status):
                path = self.root / status
                fixture(path, status)
                result = preview_support(path)
                self.assertEqual((result["status"], result["capture"], result["case"]),
                                 (status, capture, "not_created"))
        other = self.root / "case_failed" / "recording" / "capture-ticket.json"
        other.write_text('{"reason":"avoid leaking this"}')
        self.assert_unverified("inconsistent", other.parent.parent)

    def test_swapped_case_or_summary_cannot_claim_ready(self):
        fixture(self.session)
        another = self.root / "another"
        fixture(another)
        shutil.rmtree(self.session / "case")
        shutil.copytree(another / "case", self.session / "case")
        self.assert_unverified("inconsistent")
        _write(self.session / "capture-policy-room.json", {"schema": "opg.capture-policy-room.v1",
              "status": "recording_failed", "recording": "/secret/elsewhere", "case": None,
              "stack": "do not echo me"})
        cmd = [sys.executable, "-m", "opg.preview_support", str(self.session)]
        process = subprocess.run(cmd, capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(process.returncode, 1)
        self.assertNotIn("elsewhere", process.stdout + process.stderr)
        self.assertNotIn("echo me", process.stdout + process.stderr)

    def test_unavailable_and_suspicious_files_fail_closed(self):
        self.assert_unverified("unavailable")
        self.session.mkdir(mode=0o700)
        _write(self.session / "capture-policy-room.json", {"schema": "opg.capture-policy-room.v1",
               "status": "recording_failed", "recording": None, "case": None})
        self.assert_unverified("unavailable")
        shutil.rmtree(self.session)

        fixture(self.session, "no_started_trial_recorded")
        self.session.chmod(0o755)
        self.assert_unverified("inconsistent")
        self.session.chmod(0o700)
        receipt = self.session / "recording" / "receipt.json"
        receipt.unlink()
        self.assert_unverified("unavailable")
        receipt.symlink_to(self.root / "somewhere")
        self.assert_unverified("inconsistent")
        receipt.unlink()
        receipt.write_bytes(b"x" * 4097)
        self.assert_unverified("inconsistent")

    def test_unexpected_capture_artifact_conflicts_with_no_eligible_status(self):
        fixture(self.session, "no_eligible_capture")
        (self.session / "recording" / "capture-ticket.json").write_text("secret unexpectedly present")
        self.assert_unverified("inconsistent")


if __name__ == "__main__":
    unittest.main()
