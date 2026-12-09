import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_resolve import load_ticket, resolve_capture
from opg.encounter_plan import build_encounter_plan
from test_encounter_study import make_trace


def fixture():
    records = [json.loads(line) for line in make_trace().splitlines()]
    records[0]["recording_id"] = "ab" * 16
    records[-1]["tick"] = 3
    return records


def encode(records, tick=2):
    frames = [json.dumps(record).encode() + b"\n" for record in records]
    ticket = {
        "schema": "opg.capture-ticket.v1", "recording_id": records[0]["recording_id"],
        "tick": tick, "frame_sha256": hashlib.sha256(frames[tick]).hexdigest(),
    }
    return b"".join(frames), ticket


class CaptureResolveTest(unittest.TestCase):
    def test_exact_resolution_matches_plan_without_running_policies(self):
        trace, ticket = encode(fixture())
        with patch("opg.evaluate.run") as simulation:
            result = resolve_capture(io.BytesIO(trace), ticket, seed=3, ticks=17)
            plan = build_encounter_plan(io.BytesIO(trace), at=[2], role="car", baseline="yield",
                                        candidate="assertive", fixed="gap", seed=3, horizon_ticks=17)
            simulation.assert_not_called()
        self.assertEqual(result["trace_sha256"], plan["trace_sha256"])
        self.assertEqual(result["scenario_sha256"], plan["cases"][0]["scenario_sha256"])
        self.assertEqual(result["encounter_args"],
                         ["encounter", "TRACE", "--tick", "2", "--seed", "3", "--ticks", "17"])
        self.assertNotIn("-private", json.dumps(result))

    def test_refuses_other_recordings_or_modified_and_truncated_frames(self):
        trace, ticket = encode(fixture())
        lines = trace.splitlines(keepends=True)
        mismatches = (
            trace.replace(b'"recording_id"', b'"legacy_id"', 1),
            trace.replace(ticket["recording_id"].encode(), b"c" * 32, 1),
            b"".join(lines[:2] + [lines[2].replace(b'"tick":', b'"tick": ', 1)] + lines[3:]),
            b"".join(lines[:2]), b"".join(lines[:3] + [lines[3].rstrip(b"\n")]),
            b"".join(lines[:1] + lines[2:]),
        )
        for bad in mismatches:
            with self.subTest(data=bad):
                with self.assertRaises(ValueError):
                    resolve_capture(io.BytesIO(bad), ticket)

    def test_current_pair_and_pose_required_even_when_hash_matches(self):
        replaced = fixture()
        replaced[2]["actors"][0]["id"] = "replacement"
        already_goal = fixture()
        already_goal[2]["actors"][0]["x"] = 10
        for frames in (replaced, already_goal):
            trace, ticket = encode(frames)
            with self.assertRaises(ValueError):
                resolve_capture(io.BytesIO(trace), ticket)

    def test_strict_ticket_and_cli_no_partial_stdout(self):
        trace, ticket = encode(fixture())
        raw = json.dumps(ticket).encode()
        for invalid in (b" " * 1025, raw[:-1] + b', "tick": 2}', b"[]",
                        json.dumps({**ticket, "tick": True}).encode(),
                        json.dumps({**ticket, "frame_sha256": "A" * 64}).encode()):
            with self.assertRaises(ValueError):
                load_ticket(io.BytesIO(invalid))
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory)
            trace_path, ticket_path = path / "trace.jsonl", path / "ticket.json"
            trace_path.write_bytes(trace)
            ticket_path.write_bytes(raw)
            args = [sys.executable, "-m", "opg.capture_resolve", str(trace_path), str(ticket_path)]
            ok = subprocess.run(args, capture_output=True, text=True, check=True)
            self.assertEqual(json.loads(ok.stdout)["tick"], 2)
            self.assertNotIn(directory, ok.stdout)
            trace_path.write_bytes(trace[:-1])
            failed = subprocess.run(args, capture_output=True, text=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, "")


if __name__ == "__main__":
    unittest.main()
