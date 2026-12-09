import io
import json
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.request import Request, urlopen

from opg.engine import ToyEngine
from opg.server import Room
from opg.timing import summarize


ACTION = dict(steer=0, throttle=.5, brake=0)


class TimingTest(unittest.TestCase):
    def test_deterministic_clock_and_applied_sources(self):
        now = [0.]
        trace = io.StringIO()
        room = Room(ToyEngine(), trace, clock=lambda: now[0])
        car = room.join("car", "manual")
        room.command(car["actor"], dict(tick=1, action=ACTION))
        for timestamp in (.05, .1, .15, .22):
            now[0] = timestamp
            room.advance()

        report = summarize(io.StringIO(trace.getvalue()))
        self.assertEqual(report["ticks"], 4)
        intervals = report["wall_tick_interval_ms"]
        self.assertEqual(intervals["n"], 3)
        self.assertAlmostEqual(intervals["p50"], 50.)
        self.assertAlmostEqual(intervals["p95"], 70.)
        actor = report["by_actor"][0]
        self.assertEqual(actor["actor"], car["actor"])
        self.assertEqual(actor["applied_ticks"], {"new": 1, "held": 2, "watchdog": 1})
        self.assertEqual(actor["enqueue_to_apply_ms"], {"n": 1, "p50": 50., "p95": 50., "max": 50.})
        self.assertNotIn(car["token"], trace.getvalue())

    def test_rejects_old_trace_and_broken_timing(self):
        with self.assertRaisesRegex(ValueError, "record a new run"):
            summarize(['{"type":"manifest"}'])
        manifest = '{"type":"manifest","timing_schema":1}'
        with self.assertRaisesRegex(ValueError, "First tick"):
            summarize([manifest, '{"tick":1,"timing":{"tick_interval_ms":50},"applied":{}}'])
        with self.assertRaisesRegex(ValueError, "consecutive"):
            summarize([manifest, '{"tick":2,"timing":{"tick_interval_ms":null},"applied":{}}'])

    def test_live_http_actions_and_timing_cli(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "live.jsonl"
            server = subprocess.Popen(
                [sys.executable, "-m", "opg.server", "--port", "0", "--trace", str(path)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            try:
                # The server announces its actual bound port; the timeout below
                # bounds waiting on the announcement, including startup defects.
                import selectors
                with selectors.DefaultSelector() as selector:
                    selector.register(server.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=5), "Server did not announce its listening address")
                line = server.stdout.readline()
                base = next((field for field in line.split() if field.startswith("http://")), None)
                self.assertIsNotNone(base, line)

                def call(route, body=None, token=None):
                    headers = {"Authorization": "Bearer " + token} if token else {}
                    data = None if body is None else json.dumps(body).encode()
                    with urlopen(Request(base + route, data=data, headers=headers), timeout=2) as res:
                        return json.load(res)

                car = call("/join", {"role": "car", "mode": "manual"})
                tick = call("/world")["tick"] + 4
                call("/action", {"tick": tick, "action": ACTION}, car["token"])
                deadline = time.monotonic() + 3
                while call("/world")["tick"] < tick + 3:
                    self.assertLess(time.monotonic(), deadline, "Room tick did not advance")
                    time.sleep(.02)
            finally:
                if server.poll() is None:
                    server.send_signal(signal.SIGTERM)
                _, stderr = server.communicate(timeout=5)
            self.assertEqual(server.returncode, 0, stderr)
            data = path.read_text()
            self.assertNotIn(car["token"], data)
            rows = [json.loads(row) for row in data.splitlines()]
            target = next(row for row in rows[1:] if row["tick"] == tick)
            accept = target["applied"][car["actor"]]
            self.assertEqual(accept["source"], "command")
            self.assertLess(accept["accepted_after_tick"], tick)
            self.assertGreaterEqual(accept["enqueue_to_apply_ms"], 0)
            result = subprocess.run(
                [sys.executable, "-m", "opg.timing", str(path)],
                capture_output=True, text=True, timeout=5, check=True,
            )
            report = json.loads(result.stdout)
            enrolled = report["by_role_mode"][0]
            self.assertEqual((enrolled["role"], enrolled["mode"]), ("car", "manual"))
            self.assertEqual(enrolled["applied_ticks"]["new"], 1)
            self.assertGreaterEqual(enrolled["applied_ticks"]["held"], 2)
            self.assertGreaterEqual(enrolled["applied_ticks"]["watchdog"], 1)
            self.assertEqual(enrolled["enqueue_to_apply_ms"]["n"], 1)
            self.assertEqual(report["wall_tick_interval_ms"]["n"], report["ticks"] - 1)


if __name__ == "__main__":
    unittest.main()
