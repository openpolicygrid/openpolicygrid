"""First-command barrier checks over real loopback HTTP (not Chromium)."""
import json
import shutil
import subprocess
import threading
import unittest
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path

from opg.client import LiveClient, RoomHTTPError
from opg.engine import ToyEngine
from opg.server import Room, handlers


class TrialClientTest(unittest.TestCase):
    def setUp(self):
        self.trace = StringIO()
        self.room = Room(ToyEngine(), self.trace, paired_start=True)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        self.url = f"http://127.0.0.1:{self.http.server_port}"
        self.worker = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": .02})
        self.worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.worker.join, 2)
        self.addCleanup(self.http.shutdown)

    def test_explicit_ready_is_required_and_uses_same_initial_tick(self):
        car = LiveClient("car", url=self.url)
        walker = LiveClient("walker", url=self.url)
        car_action = {"steer": 0, "throttle": 1, "brake": 0}
        walker_action = {"dx": 0, "dy": 1, "speed": 1}
        self.assertEqual(car.trial_status()["phase"], "staging")
        with car, walker:
            self.assertEqual(car.observe()["tick"], 0)
            with self.assertRaisesRegex(RoomHTTPError, "explicitly ready"):
                car.submit(car_action, tick=1)
            self.assertTrue(car.ready(car_action))
            self.room.advance()
            self.assertEqual(walker.trial_status()["ready"], {"car": True, "walker": False})
            self.assertTrue(walker.ready(walker_action))
            self.room.advance()
            self.assertEqual(walker.trial_status()["tick"], 1)
            self.assertEqual(walker.trial_status()["phase"], "running")
            with self.assertRaises(RoomHTTPError):
                walker.ready(walker_action)
        rows = [json.loads(line) for line in self.trace.getvalue().splitlines()]
        self.assertEqual(len(rows), 2)
        applied = {a["role"]:a for a in rows[-1]["applied"].values()}
        self.assertEqual(applied["car"]["action"], car_action)
        self.assertEqual(applied["walker"]["action"], walker_action)

    def test_browser_script_requires_explicit_first_action(self):
        node = shutil.which("node")
        if not node or subprocess.run([node, "-e", "process.exit(typeof fetch==='function'?0:1)"]).returncode:
            self.skipTest("Node.js with native fetch is needed for the client event harness")
        ticker = threading.Thread(target=self.room.run)
        ticker.start()
        try:
            run = subprocess.run(
                [node, str(Path(__file__).with_name("browser_controls_harness.cjs")), self.url, "paired"],
                capture_output=True, text=True, timeout=15)
            self.assertEqual(run.returncode, 0, run.stderr)
        finally:
            self.room.stop.set()
            ticker.join(2)
        first = json.loads(self.trace.getvalue().splitlines()[1])
        applied = {a["role"]:a for a in first["applied"].values()}
        self.assertEqual(first["tick"], 1)
        self.assertEqual(applied["car"]["action"]["throttle"], 1)
        self.assertEqual(applied["walker"]["action"]["speed"], 1)
        self.assertEqual({a["source"] for a in applied.values()}, {"command"})
