import hashlib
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
from opg.evidence_verify import _Problem
from opg.paired_pack import pack_paired_reference
from opg.paired_verify import verify_paired_reference
from opg.receipt import write_receipt
from opg.server import FALLBACK, Room


class PairedPackTest(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.paths = [self.root / name for name in
                      ("private-trace", "private-receipt", "private-ticket", "private-study")]
        sink = io.StringIO()
        room = Room(ToyEngine(), sink, paired_start=True, clock=lambda: 1.0)
        for role, action in FALLBACK.items():
            room.ready(room.join(role, "policy")["actor"], {"action": action})
        for _ in range(3):
            room.advance()
        status, ticket = room.capture_ticket()
        self.assertEqual(status, 200)
        trace = sink.getvalue().encode()
        self.paths[0].write_bytes(trace)
        write_receipt(*self.paths[:2], trace_sha256=hashlib.sha256(trace).hexdigest(), ticks=3)
        self.paths[2].write_text(json.dumps(ticket))
        self.paths[3].write_text(json.dumps(run_capture_study(
            io.BytesIO(trace), ticket, role="walker", baseline="gap",
            candidate="walk", fixed="yield", ticks=10,
        )))
        self.out = self.root / "bundle"

    def test_cli_matching_later_capture_and_no_overwrite(self):
        command = [sys.executable, "-m", "opg.paired_pack", *map(str, self.paths), str(self.out)]
        result = json.loads(subprocess.check_output(command))
        self.assertEqual(result["tick"], 3)
        self.assertEqual(verify_paired_reference(self.out)["status"], "verified_local_integrity")
        for source, name in zip(self.paths, ("trace.jsonl", "receipt.json",
                                             "capture-ticket.json", "capture-study.json"), strict=True):
            self.assertEqual(source.read_bytes(), (self.out / name).read_bytes())
        marker = self.out / "marker"
        marker.write_text("unchanged")
        failed = subprocess.run(command, capture_output=True)
        self.assertEqual(failed.returncode, 1)
        self.assertEqual(json.loads(failed.stdout)["reason"], "output_exists")
        self.assertEqual(marker.read_text(), "unchanged")
        self.assertNotIn(b"private", failed.stdout)

    def test_mismatch_and_symlink_never_publish(self):
        ticket = self.paths[2]
        target = self.root / "link"
        target.symlink_to(ticket)
        with self.assertRaises(_Problem):
            pack_paired_reference(*self.paths[:2], target, self.paths[-1], self.out)
        value = json.loads(ticket.read_bytes())
        value["frame_sha256"] = "0" * 64
        ticket.write_text(json.dumps(value))
        with patch("opg.evaluate.compare_walkers", side_effect=AssertionError):
            with self.assertRaises(_Problem):
                pack_paired_reference(*self.paths, self.out)
        self.assertFalse(self.out.exists())

    def test_success_does_not_execute_policy_and_bad_receipt_refuses(self):
        with patch("opg.evaluate.compare_walkers", side_effect=AssertionError):
            self.assertEqual(pack_paired_reference(*self.paths, self.out)["status"], "packed")
        receipt = self.paths[1]
        value = json.loads(receipt.read_bytes())
        value["ticks"] += 1
        receipt.write_text(json.dumps(value))
        bad_output = self.root / "bad-receipt"
        with self.assertRaisesRegex(_Problem, "receipt_mismatch"):
            pack_paired_reference(*self.paths, bad_output)
        self.assertFalse(bad_output.exists())
