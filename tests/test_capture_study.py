import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_study import run_capture_study
from opg.engine import ToyEngine
from opg.server import FALLBACK, Room


class CaptureStudyTests(unittest.TestCase):
    def setUp(self):
        traced = io.StringIO()
        room = Room(ToyEngine(), traced, clock=lambda: 1.0)
        owners = [room.join(role, "policy") for role in ("car", "walker")]
        for role, owner in zip(("car", "walker"), owners, strict=True):
            room.command(owner["actor"], {"tick": 1, "action": FALLBACK[role]})
        room.advance()
        status, self.ticket = room.capture_ticket()
        self.assertEqual(status, 200)
        self.raw = traced.getvalue().encode("utf-8")
        self.private_values = [owner[key] for owner in owners for key in ("actor", "token")]

    def test_cli_compares_real_room_frame(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "private-trace.jsonl"
            trace.write_bytes(self.raw)
            ticket = Path(tmp) / "private-ticket.json"
            ticket.write_text(json.dumps(self.ticket))
            args = [sys.executable, "-m", "opg.capture_study", str(trace), str(ticket),
                    "--role", "walker", "--baseline", "gap", "--candidate", "walk",
                    "--fixed", "yield", "--ticks", "60"]
            result = subprocess.check_output(args, text=True)
            data = json.loads(result)
            self.assertEqual(data["schema"], "opg.capture-study.v1")
            self.assertEqual(data["ticket"], self.ticket)
            self.assertEqual(data["plan_sha256"], data["study"]["plan_sha256"])
            self.assertEqual(data["scenario_sha256"], data["study"]["pairs"][0]["scenario_sha256"])
            self.assertEqual(data["study"]["pairs"][0]["tick"], 1)
            self.assertIsNotNone(data["study"]["pairs"][0]["first_intervention_action_difference_tick"])
            for secret in [*self.private_values, str(trace), str(ticket)]:
                self.assertNotIn(json.dumps(secret), result)
            bad = {**self.ticket, "recording_id": "0" * 32}
            ticket.write_text(json.dumps(bad))
            failed = subprocess.run(args, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, "")

    def test_changes_between_reads_rejected_before_policy(self):
        # Change only whitespace on the manifest, keeping the frame identical.
        raw = self.raw
        changed = b" " + raw

        class ChangingTrace(io.BytesIO):
            def seek(self, offset, whence=0):
                super().seek(0)
                super().write(changed)
                return super().seek(offset, whence)

        with patch("opg.encounter_study.evaluate.compare_walkers") as compare:
            with self.assertRaisesRegex(ValueError, "Trace SHA-256"):
                run_capture_study(ChangingTrace(raw), self.ticket, role="walker",
                                  baseline="gap", candidate="walk", fixed="yield")
            compare.assert_not_called()
