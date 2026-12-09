import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.issued_decision_export import export_issued_decisions, validate_issued_row
from opg.observation_receipts import FIELD
from test_issued_observations import CAR, WALKER, local_room


def fixture():
    with local_room(decision_receipts=True) as (room, trace, request):
        car = request("POST", "/join", {"role": "car", "mode": "manual"})[1]
        walker = request("POST", "/join", {"role": "walker", "mode": "policy"})[1]
        with room.lock:
            room.advance()
        issued = request("GET", "/observation", token=car["token"])[1]
        identifier = issued.pop(FIELD)
        issued["ego"].pop("id")
        self_status = request("POST", "/action",
                              {"tick": 3, "action": CAR, FIELD: identifier}, car["token"])[0]
        if self_status != 202:
            raise AssertionError("Unexpected room refusal")
        request("POST", "/action", {"tick": 3, "action": WALKER, "source_observation_tick": 1},
                walker["token"])
        with room.lock:
            for _ in range(3):
                room.advance()
        return trace.getvalue().encode(), issued, (identifier, car["token"], car["actor"])


def encode(frames):
    return "".join(json.dumps(frame) + "\n" for frame in frames).encode()


class IssuedExportTest(unittest.TestCase):
    def test_actual_http_to_trace_roundtrip_filters_and_hashes(self):
        raw, issued, private = fixture()
        report = export_issued_decisions(io.BytesIO(raw), role="car")
        self.assertEqual(report["trace_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(report["observation_provenance"], "server_issued_scoped")
        self.assertEqual(report["rows"], [{
            "role": "car", "source_observation_tick": 1, "applied_tick": 3,
            "observation": issued, "action": CAR,
        }])
        self.assertEqual(report["exclusions"]["hold"], 1)
        unissued = export_issued_decisions(io.BytesIO(raw), role="walker")
        self.assertEqual(unissued["rows"], [])
        self.assertEqual(unissued["exclusions"]["unissued"], 1)
        rendered = json.dumps(report)
        for value in (*private, "recording_id", "observation_receipt"):
            self.assertNotIn(value, rendered)

    def test_never_reconstructs_from_a_saved_source_frame(self):
        raw, issued, private = fixture()
        frames = [json.loads(line) for line in raw.splitlines()]
        frames[1]["actors"][0]["x"] += 1
        frames[1]["actors"][1]["y"] += 1
        self.assertEqual(export_issued_decisions(io.BytesIO(encode(frames)))["rows"][0]["observation"], issued)

    def test_bad_timing_scope_and_action_are_excluded(self):
        raw, _, private = fixture()
        for case in ("timing", "scope", "extra", "action", "road"):
            with self.subTest(case=case):
                frames = [json.loads(line) for line in raw.splitlines()]
                command = frames[3]["applied"][private[2]]
                if case == "timing":
                    command["accepted_after_tick"] = 3
                    matched = "invalid_source_or_timing"
                elif case == "scope":
                    command["issued_observation"]["nearby"][0]["x"] = 40
                    matched = "invalid_issued_observation"
                elif case == "extra":
                    command["issued_observation"]["ego"]["id"] = "private"
                    matched = "invalid_issued_observation"
                elif case == "road":
                    command["issued_observation"]["road"]["crossing_x"] = False
                    matched = "invalid_issued_observation"
                else:
                    command["action"]["throttle"] = 2
                    matched = "invalid_action"
                report = export_issued_decisions(io.BytesIO(encode(frames)))
                self.assertEqual(report["rows"], [])
                self.assertEqual(report["exclusions"][matched], 1)

    def test_row_cap_still_hashes_and_validates_the_complete_trace(self):
        raw, _, private = fixture()
        frames = [json.loads(line) for line in raw.splitlines()]
        frames[4]["applied"][private[2]] = frames[3]["applied"][private[2]]
        changed = encode(frames)
        report = export_issued_decisions(io.BytesIO(changed), limit=1)
        self.assertEqual(len(report["rows"]), 1)
        self.assertEqual(report["exclusions"]["row_limit"], 1)
        self.assertEqual(report["trace_sha256"], hashlib.sha256(changed).hexdigest())
        frames[4]["tick"] = 6
        with self.assertRaisesRegex(ValueError, "sequence"):
            export_issued_decisions(io.BytesIO(encode(frames)), limit=1)

    def test_validates_each_row_and_refuses_invalid_tail_without_stdout(self):
        raw, _, _ = fixture()
        row = export_issued_decisions(io.BytesIO(raw))["rows"][0]
        self.assertEqual(validate_issued_row(row, role="car"), row)
        with self.assertRaises(ValueError):
            validate_issued_row(row, role="walker")
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "test.jsonl"
            trace.write_bytes(raw)
            command = [sys.executable, "-m", "opg.issued_decision_export", str(trace)]
            success = subprocess.run(command, capture_output=True, text=True, timeout=3)
            self.assertEqual(success.returncode, 0, success.stderr)
            self.assertEqual(json.loads(success.stdout)["rows"], [row])
            trace.write_bytes(raw + b'{"tick":5')
            failure = subprocess.run(command, capture_output=True, text=True, timeout=3)
            self.assertEqual(failure.returncode, 2)
            self.assertEqual(failure.stdout, "")
