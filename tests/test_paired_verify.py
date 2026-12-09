import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_study import run_capture_study
from opg.engine import ToyEngine
from opg.paired_verify import load_verified_paired_input, verify_paired_reference
from opg.receipt import write_receipt
from opg.server import FALLBACK, Room
from opg.trial_audit import audit_trial


class PairedVerifyTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name) / "bundle"
        self.dir.mkdir()
        self.make_bundle()

    def make_bundle(self, *, capture_tick=1, candidate="walk"):
        sink = io.StringIO()
        room = Room(ToyEngine(), sink, paired_start=True, clock=lambda: 1.0)
        for role, action in FALLBACK.items():
            actor = room.join(role, "policy")["actor"]
            room.ready(actor, {"action": action})
        for _ in range(capture_tick):
            room.advance()
        status, raw_ticket = room.capture_ticket()
        self.assertEqual(status, 200)
        self.write("capture-ticket.json", raw_ticket)
        trace = sink.getvalue().encode("utf-8")
        trace_path = self.dir / "trace.jsonl"
        trace_path.write_bytes(trace)
        digest = hashlib.sha256(trace).hexdigest()
        write_receipt(trace_path, self.dir / "receipt.json", trace_sha256=digest, ticks=capture_tick)
        audited = audit_trial(io.BytesIO(trace))
        audited["receipt_status"] = "matches_local_clean_stop"
        self.write("trial-audit.json", audited)
        self.write("capture-study.json", run_capture_study(
            io.BytesIO(trace), raw_ticket, role="walker", baseline="gap",
            candidate=candidate, fixed="yield", ticks=10,
        ))
        self.refresh()

    def write(self, name, payload):
        (self.dir / name).write_text(json.dumps(payload), encoding="utf-8")

    def refresh(self):
        self.write("manifest.json", {"schema": "opg.paired-reference.v1", "files": {
            item.name: hashlib.sha256(item.read_bytes()).hexdigest()
            for item in self.dir.iterdir() if item.name != "manifest.json"
        }})

    def test_real_trace_verified_without_policies(self):
        with patch("opg.evaluate.compare_walkers", side_effect=AssertionError):
            result = verify_paired_reference(self.dir)
        self.assertEqual(result["status"], "verified_local_integrity")
        self.assertEqual(result["tick"], 1)
        self.assertEqual(result["policy_outcomes"], "not_recomputed")

    def test_later_capture_is_separate_from_first_command_audit(self):
        original = self.dir
        self.dir = original.with_name("later")
        self.dir.mkdir()
        self.make_bundle(capture_tick=3)
        result = verify_paired_reference(self.dir)
        self.assertEqual(result["status"], "verified_local_integrity")
        self.assertEqual(result["tick"], 3)
        loaded = load_verified_paired_input(self.dir)
        self.assertEqual(loaded.tick, 3)
        self.assertEqual(json.loads(loaded.plan_json)["cases"][0]["tick"], 3)
        self.assertEqual(json.loads((self.dir / "trial-audit.json").read_bytes())["first_simulation_tick"], 1)

    def test_hash_mismatch_then_binding_mismatch(self):
        target = self.dir / "capture-study.json"
        study = json.loads(target.read_bytes())
        study["study"]["pairs"][0]["comparison_config_sha256"] = "0" * 64
        self.write(target.name, study)
        self.assertEqual(verify_paired_reference(self.dir)["reason"], "artifact_hash_mismatch")
        self.refresh()
        self.assertEqual(verify_paired_reference(self.dir)["status"], "invalid")

    def test_symlink_and_unexpected_entry(self):
        target = self.dir / "capture-ticket.json"
        other = self.dir.parent / "data.json"
        target.replace(other)
        target.symlink_to(other)
        self.assertEqual(verify_paired_reference(self.dir)["reason"], "unsafe_file")
        (self.dir / "other").touch()
        self.assertEqual(verify_paired_reference(self.dir)["reason"], "unexpected_entries")
