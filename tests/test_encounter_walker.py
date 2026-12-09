import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.encounter import evaluate_encounter
from opg.engine import ToyEngine
from opg.server import Room


ROOT = Path(__file__).resolve().parents[1]


def walker_fixture():
    """Record a real Room step with two roles and neutral commands."""
    trace = io.StringIO()
    room = Room(ToyEngine(), trace)
    car = room.join("car", "policy")
    walker = room.join("walker", "manual")
    room.command(car["actor"], {"tick": 1, "action": {"steer": 0, "throttle": 0, "brake": 1}})
    room.command(walker["actor"], {"tick": 1, "action": {"dx": 0, "dy": 0, "speed": 0}})
    room.advance()
    return trace.getvalue().encode(), car["token"], walker["token"]


class WalkerEncounterTest(unittest.TestCase):
    def test_cli_reports_deterministic_paired_walker_comparison(self):
        trace, car_token, walker_token = walker_fixture()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "room.jsonl"
            path.write_bytes(trace)
            cmd = [sys.executable, "-m", "opg.encounter", str(path), "--role", "walker",
                   "--baseline", "gap", "--candidate", "walk", "--car", "yield"]
            output = subprocess.check_output(cmd, cwd=ROOT)
            self.assertEqual(output, subprocess.check_output(cmd, cwd=ROOT))
        report = json.loads(output)
        self.assertEqual(report["source"]["trace_sha256"], hashlib.sha256(trace).hexdigest())
        self.assertEqual(report["source"]["tick"], 1)
        self.assertEqual(report["source"]["first_applied_command_ticks"], {"car": 1, "walker": 1})
        self.assertEqual(report["policies"], {"baseline_walker": "gap", "candidate_walker": "walk",
                                               "car": "yield"})
        comparison = report["comparison"]
        fixed = comparison["car_response"]
        self.assertLess(comparison["first_walker_action_difference_tick"], fixed["action_tick"])
        self.assertEqual(fixed["observation_tick"], fixed["action_tick"] - 1)
        self.assertNotEqual(fixed["baseline_car_action"], fixed["candidate_car_action"])
        for arm, policy in (("baseline", "gap"), ("candidate", "walk")):
            self.assertEqual(comparison[arm]["scenario"], report["scenario"])
            self.assertEqual(comparison[arm]["policies"], {"car": "yield", "walker": policy})
            self.assertEqual(comparison[arm]["metrics"]["physics_contact"], "unavailable")
        for token in (car_token, walker_token):
            self.assertNotIn(token.encode(), output)

    def test_source_controls_do_not_drive_the_comparison(self):
        raw, _, _ = walker_fixture()
        original = evaluate_encounter(io.BytesIO(raw), role="walker")
        header, frame_bytes = raw.splitlines()
        frame = json.loads(frame_bytes)
        recorded = next(a for a in frame["applied"].values() if a["role"] == "walker")
        recorded["action"] = {"dx": 0, "dy": 1, "speed": 2}
        modified = header + b"\n" + json.dumps(frame).encode() + b"\n"
        changed_trace = evaluate_encounter(io.BytesIO(modified), role="walker")
        self.assertNotEqual(original["source"]["trace_sha256"], changed_trace["source"]["trace_sha256"])
        for field in ("scenario_sha256", "comparison_config_sha256", "comparison_result_sha256"):
            self.assertEqual(original[field], changed_trace[field])
        changed_car = evaluate_encounter(io.BytesIO(raw), role="walker", car="stopped")
        self.assertNotEqual(original["comparison_config_sha256"], changed_car["comparison_config_sha256"])
        self.assertIsNone(changed_car["comparison"]["car_response"])

    def test_rejects_policies_for_the_wrong_role(self):
        raw, _, _ = walker_fixture()
        cases = [
            ({"role": "walker", "baseline": "yield"}, "baseline_walker"),
            ({"role": "walker", "walker": "gap"}, "--walker"),
            ({"role": "walker", "car": "walk"}, "Invalid car"),
            ({"role": "car", "baseline": "walk"}, "baseline_car"),
            ({"role": "car", "car": "yield"}, "--car"),
        ]
        for options, message in cases:
            with self.subTest(options=options), self.assertRaisesRegex(ValueError, message):
                evaluate_encounter(io.BytesIO(raw), **options)


if __name__ == "__main__":
    unittest.main()
