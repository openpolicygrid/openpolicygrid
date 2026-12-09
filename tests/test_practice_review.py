import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from opg.engine import ToyEngine
from opg.practice_review import write_practice_review
from opg.receipt import write_receipt
from opg.server import FALLBACK, Room


class PracticeReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.output = Path(tmp.name)
        traced = io.StringIO()
        room = Room(ToyEngine(), traced, clock=lambda: 1.0)
        owners = [room.join(role, "policy") for role in ("car", "walker")]
        for role, owner in zip(("car", "walker"), owners, strict=True):
            room.command(owner["actor"], {"tick": 1, "action": FALLBACK[role]})
        room.advance()
        status, self.ticket = room.capture_ticket()
        self.assertEqual(status, 200)
        raw = traced.getvalue().encode()
        self.trace = self.output / "trace.jsonl"
        self.trace.write_bytes(raw)
        write_receipt(self.trace, self.output / "receipt.json",
                      trace_sha256=hashlib.sha256(raw).hexdigest(), ticks=1)
        self.ticket_path = self.output / "capture-ticket.json"
        self.ticket_path.write_text(json.dumps(self.ticket))
        self.study = self.output / "capture-study.json"
        self.html = self.output / "capture-report.html"
        self.secrets = [owner[key] for owner in owners for key in ("actor", "token")]

    def test_role_defaults_determinism_and_no_private_fields(self):
        for role, policies in [("car", ("yield", "assertive", "gap")),
                               ("walker", ("gap", "walk", "yield"))]:
            with self.subTest(role=role):
                previous = None
                for _ in range(2):
                    self.assertEqual(write_practice_review(self.output, human_role=role), "saved")
                    result, html = self.study.read_text(), self.html.read_text()
                    data = json.loads(result)
                    self.assertEqual(data["ticket"], self.ticket)
                    plan = data["study"]["plan"]
                    self.assertEqual(plan["role"], role)
                    self.assertEqual(plan["horizon_ticks"], 400)
                    self.assertEqual(tuple(plan[key] for key in ("baseline", "candidate", "fixed")),
                                     policies)
                    self.assertIn("fixed bundled policy is not the live peer", html)
                    self.assertIn("Neither run rewinds the room", html)
                    for secret in [*self.secrets, str(self.output)]:
                        self.assertNotIn(secret, result + html)
                    if previous is not None:
                        self.assertEqual(previous, (result, html))
                    previous = result, html
                    self.study.unlink()
                    self.html.unlink()

    def test_bad_receipt_prevents_policy_execution(self):
        self.trace.write_bytes(b" " + self.trace.read_bytes())
        with patch("opg.practice_review.run_capture_study") as run:
            self.assert_failed_no_outputs()
            run.assert_not_called()

    def test_wrong_ticket_prevents_policy_execution(self):
        self.ticket_path.write_text(json.dumps({**self.ticket, "frame_sha256": "0" * 64}))
        with patch("opg.encounter_study.evaluate.compare_walkers") as run:
            self.assert_failed_no_outputs()
            run.assert_not_called()

    def test_invalid_render_has_no_outputs(self):
        with patch("opg.practice_review.render_report", side_effect=ValueError(str(self.output))):
            self.assert_failed_no_outputs()

    def test_oversized_trace_has_no_outputs(self):
        with patch("opg.practice_review._MAX_TRACE_BYTES", 1):
            self.assert_failed_no_outputs()

    def test_save_does_not_overwrite_collision(self):
        self.html.write_text("existing")
        with self.assertRaises(ValueError):
            write_practice_review(self.output, human_role="walker")
        self.assertFalse(self.study.exists())
        self.assertEqual(self.html.read_text(), "existing")

    def test_partial_publish_rolls_back_without_overwriting_competitor(self):
        from os import link

        def race(source, destination):
            if Path(destination) == self.html:
                self.html.write_text("competitor")
            return link(source, destination)

        with patch("opg.practice_review.os.link", side_effect=race):
            with self.assertRaises(ValueError):
                write_practice_review(self.output, human_role="walker")
        self.assertFalse(self.study.exists())
        self.assertEqual(self.html.read_text(), "competitor")
        self.assertEqual(list(self.output.glob(".practice-review-*")), [])

    def assert_failed_no_outputs(self):
        with self.assertRaisesRegex(ValueError, r"^Could not write the local practice review\.$"):
            write_practice_review(self.output, human_role="walker")
        self.assertFalse(self.study.exists())
        self.assertFalse(self.html.exists())
