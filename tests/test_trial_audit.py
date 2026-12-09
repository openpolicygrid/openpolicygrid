import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.engine import ToyEngine
from opg.receipt import write_receipt
from opg.server import FALLBACK, Room
from opg.trial_audit import audit_trial


def records(*, paired=True, start=True):
    trace = io.StringIO()
    room = Room(ToyEngine(), trace, paired_start=paired, clock=lambda: 1.0)
    if start and paired:
        for role in FALLBACK:
            actor = room.join(role, "manual")["actor"]
            room.ready(actor, {"action": FALLBACK[role]})
    room.advance()
    if start:
        room.advance()
    return [json.loads(line) for line in trace.getvalue().splitlines()]


def raw(rows):
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


class TrialAuditTest(unittest.TestCase):
    def test_real_room_and_staged_only(self):
        rows = records()
        report = audit_trial(io.BytesIO(raw(rows)))
        self.assertEqual(report["status"], "paired_start_recorded")
        self.assertEqual(report["first_simulation_tick"], 1)
        self.assertEqual(report["frame_rows"], 2)
        self.assertFalse(any(actor in json.dumps(report) for actor in rows[1]["applied"]))
        staged = audit_trial(io.BytesIO(raw(records(start=False))))
        self.assertEqual(staged["status"], "no_started_trial_recorded")
        self.assertEqual(audit_trial(io.BytesIO(raw(records(paired=False))))["status"],
                         "not_paired_trial")

    def test_fallback_not_proof_even_when_structurally_valid(self):
        header, frame, _ = records()
        car = next(a for a in frame["applied"].values() if a["role"] == "car")
        car["source"] = "fallback"
        del car["accepted_after_tick"], car["enqueue_to_apply_ms"]
        result = audit_trial(io.BytesIO(raw([header, frame])))
        self.assertEqual(result["status"], "paired_start_not_established")

    def test_malformed_later_rows_and_truncated_line_are_rejected(self):
        rows = records()
        self.assertEqual(audit_trial(io.BytesIO(raw(rows).rstrip(b"\n")))["status"],
                         "invalid_trace")
        missing = [*rows[:2], {k: v for k, v in rows[2].items() if k != "applied"}]
        self.assertEqual(audit_trial(io.BytesIO(raw(missing)))["status"],
                         "incomplete_command_evidence")
        rows[2]["tick"] = 3
        self.assertEqual(audit_trial(io.BytesIO(raw(rows)))["status"], "invalid_trace")

    def test_cli_checks_exact_receipt_bytes(self):
        rows = records()
        with tempfile.TemporaryDirectory() as tmp:
            trace, receipt = (Path(tmp) / f for f in ("test.jsonl", "receipt.json"))
            trace.write_bytes(raw(rows))
            digest = audit_trial(io.BytesIO(trace.read_bytes()))["trace_sha256"]
            write_receipt(trace, receipt, trace_sha256=digest, ticks=2)
            cmd = [sys.executable, "-m", "opg.trial_audit", str(trace), "--receipt", str(receipt)]
            result = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(json.loads(result.stdout)["receipt_status"], "matches_local_clean_stop")
            trace.write_bytes(trace.read_bytes().replace(b"\n", b" \n", 1))
            result = subprocess.run(cmd, text=True, capture_output=True)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["receipt_status"], "does_not_match")
            self.assertNotIn(tmp, result.stdout)


if __name__ == "__main__":
    unittest.main()
