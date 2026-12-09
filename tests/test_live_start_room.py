import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.engine import ToyEngine
from opg.live_start import live_start_digest
from opg.server import Room


class ConfiguredRoomTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "schema": "opg.live-start.v1",
            "car": {"x": -12.0, "y": -2.0, "yaw": 0.0, "speed": 3.0},
            "walker": {"x": 0.0, "y": -3.7, "yaw": 1.5, "speed": 0.0},
        }

    def test_applies_immutable_initial_poses_on_join_and_rejoin(self):
        engine = ToyEngine(live_start=self.config)
        trace = io.StringIO()
        room = Room(engine, trace)
        manifest = json.loads(trace.getvalue())
        self.assertEqual(manifest["live_start"], {
            "config": self.config, "sha256": live_start_digest(self.config),
        })
        expected = dict(self.config["car"])
        self.config["car"]["x"] = -30.0
        engine.live_start["car"]["x"] = -35.0
        walker = room.join("walker", "policy")["actor"]
        owner = room.join("car", "manual")["actor"]
        self.assertEqual(engine.actors[walker]["y"], -3.7)
        self.assertEqual(engine.actors[owner], dict(id=owner, role="car", **expected))
        engine.actors[owner]["speed"] = 1.0
        room.leave(owner)
        replacement = room.join("car", "policy")["actor"]
        self.assertEqual(engine.actors[replacement], dict(id=replacement, role="car", **expected))

    def test_default_manifest_and_spawn_unchanged(self):
        engine = ToyEngine()
        trace = io.StringIO()
        room = Room(engine, trace)
        self.assertNotIn("live_start", json.loads(trace.getvalue()))
        actor = room.join("walker", "manual")["actor"]
        self.assertEqual(engine.actors[actor], {
            "id": actor, "role": "walker", "x": 0.0, "y": -6.0, "yaw": 0.0, "speed": 0.0,
        })

    def test_cli_rejects_bad_or_conflicting_config_before_trace_creation(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, trace = root / "config.json", root / "trace.jsonl"
            config.write_text("{}")
            command = [sys.executable, "-m", "opg", "server", "--live-start", str(config),
                       "--trace", str(trace), "--port", "0"]
            for extra in ([], ["--carla-config", "unused.json"]):
                result = subprocess.run(command + extra, text=True, capture_output=True, timeout=4)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertFalse(trace.exists())

    def test_cli_creates_manifest_with_config_and_no_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            config, trace = root / "private-config.json", root / "trace.jsonl"
            config.write_text(json.dumps(self.config))
            command = [sys.executable, "-m", "opg", "server", "--live-start", str(config),
                       "--trace", str(trace), "--port", "0"]
            with subprocess.Popen(command, text=True, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE) as process:
                try:
                    self.assertIn("127.0.0.1:", process.stdout.readline())
                finally:
                    process.terminate()
                    process.communicate(timeout=4)
                self.assertEqual(process.returncode, 0)
            header = trace.read_text().splitlines()[0]
            self.assertNotIn(str(config), header)
            self.assertEqual(json.loads(header)["live_start"]["config"], self.config)


if __name__ == "__main__":
    unittest.main()
