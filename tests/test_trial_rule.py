"""Check an explicit declarative-policy handshake over loopback."""
import json
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer
from io import StringIO
from pathlib import Path
import subprocess
import sys
from threading import Thread
from time import monotonic, sleep
import unittest

from opg.client import LiveClient
from opg.engine import ToyEngine
from opg.live_loop import TrialStartError, run_live_policy
from opg.server import Room, handlers


def until(predicate):
    deadline = monotonic() + 3
    while monotonic() < deadline:
        if predicate():
            return
        sleep(.01)
    raise AssertionError("condition did not become true")


class TrialRuleTest(unittest.TestCase):
    def setUp(self):
        self.trace = StringIO()
        self.room = Room(ToyEngine(), self.trace, paired_start=True)
        http = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        self.port = http.server_port
        self.url = f"http://127.0.0.1:{self.port}"
        server = Thread(target=http.serve_forever, kwargs={"poll_interval": .02})
        ticker = Thread(target=self.room.run)
        server.start()
        ticker.start()
        self.addCleanup(http.server_close)
        self.addCleanup(server.join, 2)
        self.addCleanup(http.shutdown)
        self.addCleanup(ticker.join, 2)
        self.addCleanup(self.room.stop.set)

    def test_cli_car_and_manual_peer_apply_explicit_first_actions(self):
        spec = Path(__file__).resolve().parents[1] / "examples/car_rule_policy.json"
        with LiveClient("walker", mode="manual", url=self.url) as walker:
            command = [sys.executable, "-m", "opg.live_rule", str(spec), "--paired-start",
                       "--port", str(self.port), "--seconds", "1"]
            with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True) as proc:
                until(lambda: walker.trial_status()["ready"]["car"])
                self.assertEqual(walker.observe()["tick"], 0)
                walker.ready({"dx": 0, "dy": 1, "speed": 1})
                output, error = proc.communicate(timeout=5)
                self.assertEqual(proc.returncode, 0, error)
        report = json.loads(output)
        self.assertTrue(report["staging"]["ready_acknowledged"])
        self.assertTrue(report["staging"]["release_observed"])
        self.assertEqual(report["clock"]["first_room_tick"], 0)
        self.assertGreater(report["loop"]["accepted_acknowledgments"], 0)
        rows = [json.loads(line) for line in self.trace.getvalue().splitlines()]
        first = rows[1]
        self.assertEqual(first["tick"], 1)
        applied = {entry["role"]: entry for entry in first["applied"].values()}
        self.assertEqual({e["source"] for e in applied.values()}, {"command"})
        self.assertEqual(applied["car"]["action"]["throttle"], .65)
        self.assertEqual(applied["walker"]["action"]["speed"], 1)

    def test_pair_change_aborts_without_relatched_action(self):
        calls = []

        def policy(obs):
            calls.append(obs["tick"])
            return {"steer": 0, "throttle": .4, "brake": 0}

        with ThreadPoolExecutor() as pool:
            with LiveClient("walker", mode="manual", url=self.url) as old:
                run = pool.submit(run_live_policy, "car", policy, url=self.url,
                                  seconds=2, paired_start=True)
                until(lambda: old.trial_status()["ready"]["car"])
            with self.assertRaisesRegex(TrialStartError, "Pair changed"):
                run.result(timeout=3)
        self.assertEqual(calls, [0])
        self.assertEqual(LiveClient("car", url=self.url).trial_status()["tick"], 0)

    def test_missing_peer_times_out_without_calling_policy_and_releases_slot(self):
        def unexpected(_):
            self.fail("no staged peer")
        with self.assertRaisesRegex(TrialStartError, "Timed out"):
            run_live_policy("car", unexpected, url=self.url, seconds=.16,
                            paired_start=True)
        with LiveClient("car", url=self.url):
            pass


if __name__ == "__main__":
    unittest.main()
