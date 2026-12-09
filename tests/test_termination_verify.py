import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.engine import ToyEngine
from opg.receipt import write_receipt
from opg.server import FALLBACK, LEASE, Room
from opg.termination_verify import TerminationVerificationError, verify_termination
from opg.trial_end import write_termination


class TerminationVerificationTest(unittest.TestCase):
    def setUp(self):
        workspace = tempfile.TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        directory = Path(workspace.name)
        self.trace, self.receipt, self.sidecar = (directory / name for name in
                                                  ("trace.jsonl", "receipt.json", "end.json"))

    def fixture(self, reason="actor_left", *, paired=True, started=True, tamper_first=False):
        now = 0.
        engine = ToyEngine()
        with self.trace.open("x", encoding="utf-8", newline="\n") as stream:
            room = Room(engine, stream, clock=lambda: now, paired_start=paired,
                        strict_paired_continuity=paired)
            if started:
                for role, action in FALLBACK.items():
                    joined = room.join(role, "policy")
                    if paired:
                        room.ready(joined["actor"], {"action": action})
                room.advance()
                if reason == "actor_left" and paired:
                    room.leave(joined["actor"])
                elif reason == "lease_expired":
                    now = LEASE
                    room.advance()
            room.stop.set()
        engine.close()
        if tamper_first:
            rows = self.trace.read_text().splitlines()
            first = json.loads(rows[1])
            first["applied"][joined["actor"]]["accepted_after_tick"] = 1
            self.trace.write_text(rows[0] + "\n" + json.dumps(first) + "\n")
        digest = hashlib.sha256(self.trace.read_bytes()).hexdigest()
        write_receipt(self.trace, self.receipt, trace_sha256=digest, ticks=room.tick)
        return write_termination(self.trace, self.sidecar, trace_sha256=digest,
                                 last_tick=room.tick, reason=reason)

    def verify(self):
        return verify_termination(self.trace, self.receipt, self.sidecar)

    def run_cli(self):
        return subprocess.run([sys.executable, "-m", "opg.termination_verify",
                               str(self.trace), str(self.receipt), str(self.sidecar)],
                              capture_output=True, text=True, check=False, timeout=5)

    def test_started_plus_cli(self):
        artifact = self.fixture("lease_expired")
        result = self.verify()
        self.assertEqual({key: result[key] for key in artifact}, artifact)
        self.assertEqual(result["trial_audit_status"], "paired_start_recorded")
        self.assertEqual(result["receipt_status"], "matches_local_clean_stop")
        self.assertEqual(result["authentication"], "unverified_unsigned")
        self.assertEqual(result["strict_mode_enabled"], "unverified")
        self.assertEqual(result["termination_reason"], "unverified_reported_metadata")
        process = self.run_cli()
        self.assertEqual(process.returncode, 0, process.stderr)
        self.assertEqual(json.loads(process.stdout), result)

    def test_staging_requires_graceful_stop_and_paired_manifest(self):
        artifact = self.fixture("graceful_stop", started=False)
        result = self.verify()
        self.assertEqual((result["stage"], result["reason"], result["last_tick"]),
                         ("staging", "graceful_stop", 0))
        self.assertEqual(result["trial_audit_status"], "no_started_trial_recorded")
        self.sidecar.write_text(json.dumps(dict(artifact, reason="actor_left")))
        with self.assertRaisesRegex(TerminationVerificationError, "schema or fields"):
            self.verify()

    def test_free_run_cannot_pose_as_paired_even_with_matching_hashes(self):
        self.fixture("graceful_stop", paired=False, started=False)
        with self.assertRaisesRegex(TerminationVerificationError, "paired trial stage"):
            self.verify()

    def test_first_tick_must_establish_synchronized_start(self):
        self.fixture(tamper_first=True)
        with self.assertRaisesRegex(TerminationVerificationError, "paired trial stage"):
            self.verify()

    def test_valid_reason_is_reported_not_attested(self):
        artifact = self.fixture("actor_left")
        self.sidecar.write_text(json.dumps(dict(artifact, reason="graceful_stop")))
        result = self.verify()
        self.assertEqual(result["reason"], "graceful_stop")
        self.assertEqual(result["stage"], "started")
        self.assertEqual(result["termination_reason"], "unverified_reported_metadata")

    def test_sidecar_schema_validation_and_cross_binding(self):
        artifact = self.fixture()
        mutations = [
            ({"termination_schema": True}, "schema"),
            ({"last_tick": True}, "schema"),
            ({"stage": "staging"}, "schema"),
            ({"reason": "unknown"}, "schema"),
            ({"kind": "wrong"}, "schema"),
            ({"other": True}, "schema"),
            ({"trace_sha256": "A" * 64}, "schema"),
            ({"trace_sha256": "0" * 64}, "does not match"),
            ({"last_tick": 2}, "does not match"),
        ]
        for mutation, message in mutations:
            with self.subTest(mutation=mutation):
                self.sidecar.write_text(json.dumps(dict(artifact, **mutation)))
                with self.assertRaisesRegex(TerminationVerificationError, message):
                    self.verify()
        for raw in (json.dumps(artifact)[:-1] + ', "reason": "actor_left"}',
                    '{"reason": NaN}', ' ' * 4097):
            self.sidecar.write_text(raw)
            with self.assertRaisesRegex(TerminationVerificationError, "Malformed"):
                self.verify()
        process = self.run_cli()
        self.assertEqual(process.returncode, 1)
        self.assertEqual(json.loads(process.stdout)["status"], "invalid")

    def test_receipt_mismatch_and_trace_rewrite_fail(self):
        self.fixture()
        receipt = json.loads(self.receipt.read_text())
        self.receipt.write_text(json.dumps(dict(receipt, ticks=2)))
        with self.assertRaisesRegex(TerminationVerificationError, "Clean-stop receipt does not match"):
            self.verify()
        self.receipt.write_text(json.dumps(receipt))
        # Changing only JSON whitespace still changes the bound bytes.
        self.trace.write_bytes(self.trace.read_bytes().replace(b'{"schema"', b'{ "schema"', 1))
        with self.assertRaisesRegex(TerminationVerificationError, "Clean-stop receipt does not match"):
            self.verify()

    def test_missing_file_cli_is_unavailable_and_does_not_leak_path(self):
        process = self.run_cli()
        self.assertEqual(process.returncode, 2)
        self.assertEqual(json.loads(process.stdout)["status"], "unavailable")
        self.assertNotIn(str(self.sidecar), process.stdout)


if __name__ == "__main__":
    unittest.main()
