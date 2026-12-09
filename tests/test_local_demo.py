import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


ROOT = Path(__file__).resolve().parents[1]


class LocalDemoTest(unittest.TestCase):
    def run_demo(self, output, *flags):
        return subprocess.run(
            [sys.executable, "-m", "opg.local_demo", str(output), *flags],
            cwd=ROOT, capture_output=True, text=True, timeout=20,
        )

    def check_demo(self, output, manual, policy, compare):
        self.assertEqual({p.name for p in output.iterdir()},
                         {"trace.jsonl", "encounter.json", "playback.html"})
        raw = (output / "trace.jsonl").read_bytes()
        frames = [json.loads(line) for line in raw.splitlines()]
        self.assertEqual(frames[0]["backend"], "kinematic-dev")
        for forbidden in (b'"token"', b'"authorization"', b'Bearer '):
            self.assertNotIn(forbidden, raw)
        command_roles = {(action["mode"], action["role"])
                         for frame in frames[1:]
                         for action in frame["applied"].values()
                         if action["source"] == "command"}
        self.assertEqual(command_roles, {("manual", manual), ("policy", policy)})
        paired = [frame for frame in frames[1:] if len(frame["actors"]) == 2]
        self.assertGreater(len(paired), 1)
        axis = "x" if manual == "car" else "y"
        positions = [next(actor[axis] for actor in frame["actors"] if actor["role"] == manual)
                     for frame in paired]
        self.assertGreater(max(positions), positions[0])
        report = json.loads((output / "encounter.json").read_text())
        self.assertEqual(report["source"]["trace_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(report["source"]["selection"], "first_paired_command_tick")
        self.assertEqual(set(report["source"]["first_applied_command_ticks"]), {"car", "walker"})
        expected_label = "baseline_car" if compare == "car" else "baseline_walker"
        self.assertIn(expected_label, report["policies"])
        self.assertIn("Recorded states only", (output / "playback.html").read_text())

    def test_both_role_assignments_and_artifacts(self):
        with tempfile.TemporaryDirectory() as home:
            for manual, policy in (("car", "walker"), ("walker", "car")):
                with self.subTest(manual=manual):
                    output = Path(home) / manual
                    result = self.run_demo(output, "--manual-role", manual)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    self.assertIn("no human/browser input or CARLA physics", result.stdout)
                    self.check_demo(output, manual, policy, manual)

    def test_does_not_overwrite_existing_output_directory(self):
        with tempfile.TemporaryDirectory() as home:
            output = Path(home) / "keep"
            output.mkdir()
            keep = output / "original.txt"
            keep.write_text("intact")
            result = self.run_demo(output)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("already exists", result.stderr)
            self.assertEqual(keep.read_text(), "intact")
            self.assertEqual(list(output.iterdir()), [keep])
