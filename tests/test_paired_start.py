import io
import json
from pathlib import Path
import tempfile
import threading
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from opg.engine import ToyEngine
from opg.server import FALLBACK, LEASE, Room, handlers, serve
from test_room_status import listener


class PairedStartTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.0
        self.engine = ToyEngine()
        self.trace = io.StringIO()
        self.room = Room(self.engine, self.trace, clock=lambda: self.now, paired_start=True)

    def test_first_tick_uses_replaced_validated_actions_not_fallback(self):
        owners = {role: self.room.join(role, "manual") for role in FALLBACK}
        pre = self.engine.snapshot()
        self.room.ready(owners["car"]["actor"], {"action": FALLBACK["car"]})
        self.now = 0.25
        self.room.advance()
        self.assertEqual(self.engine.snapshot(), pre)
        self.assertIsNone(self.room.last_tick_start)
        self.assertEqual(len(self.trace.getvalue().splitlines()), 1)
        go = {"steer": 0, "throttle": 1, "brake": 0}
        self.room.ready(owners["car"]["actor"], {"action": go})
        self.room.ready(owners["walker"]["actor"], {"action": {"dx": 0, "dy": 1, "speed": 1}})
        self.now = 0.30
        self.room.advance()
        manifest, first = [json.loads(s) for s in self.trace.getvalue().splitlines()]
        self.assertEqual(manifest["trial_start"], "paired-start")
        self.assertEqual(first["tick"], 1)
        self.assertEqual(first["timing"]["tick_interval_ms"], None)
        self.assertEqual(first["applied"][owners["car"]["actor"]]["action"], go)
        self.assertEqual({row["source"] for row in first["applied"].values()}, {"command"})
        self.assertEqual({row["accepted_after_tick"] for row in first["applied"].values()}, {0})
        self.assertEqual(self.room.capture_ticket()[0], 200)
        self.assertEqual(self.room.trial_status()["phase"], "running")
        self.room.leave(owners["walker"]["actor"])
        self.room.advance()
        self.assertEqual(self.room.tick, 2)

    def test_prestart_expiry_clears_other_roles_ready(self):
        car = self.room.join("car", "manual")["actor"]
        walker = self.room.join("walker", "policy")["actor"]
        self.room.ready(car, {"action": FALLBACK["car"]})
        self.now = LEASE - 0.1
        self.room.ready(walker, {"action": FALLBACK["walker"]})
        self.now = LEASE + 0.1
        self.room.advance()
        self.assertNotIn(car, self.room.actors)
        self.assertIn(walker, self.room.actors)
        self.assertEqual(self.room.trial_status()["ready"], {"car": False, "walker": False})
        self.assertEqual(self.room.tick, 0)
        self.assertEqual([a["role"] for a in self.room.snapshot["actors"]], ["walker"])
        replacement = self.room.join("car", "manual")["actor"]
        self.room.ready(replacement, {"action": FALLBACK["car"]})
        self.room.advance()
        self.assertEqual(self.room.tick, 0)

    def test_authenticated_http_ready_and_readonly_status(self):
        join = self.room.join("car", "manual")
        with listener(handlers(self.room)) as port:
            base = f"http://127.0.0.1:{port}"
            def call(path, body=None, token=None):
                headers = {"Authorization": f"Bearer {token}"} if token is not None else {}
                data = None if body is None else json.dumps(body).encode()
                try:
                    response = urlopen(Request(base+path, data=data, headers=headers), timeout=2)
                except HTTPError as error:
                    response = error
                with response:
                    return response.code, json.load(response)

            request = {"action": FALLBACK["car"]}
            self.assertEqual(call("/ready", request)[0], 401)
            self.assertEqual(call("/action", {"tick": 1, **request}, join["token"])[0], 409)
            self.assertEqual(call("/ready", {"action": {}}, join["token"])[0], 400)
            self.assertEqual(call("/ready", request, join["token"]), (200, {"ready": True}))
            self.now = 1.0
            self.assertEqual(call("/trial-status"), (200, {
                "schema": 1, "mode": "paired-start", "phase": "staging", "tick": 0,
                "ready": {"car": True, "walker": False},
            }))
            self.assertEqual(self.room.actors[join["actor"]]["last"], 0.0)
            code, obs = call("/observation", token=join["token"])
            self.assertEqual((code, obs["tick"], obs["ego"]["role"]), (200, 0, "car"))
            self.room.stop.set()
            self.assertEqual(call("/trial-status")[0], 503)

    def test_clean_zero_step_receipt_and_no_change_to_free_run(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "trace.jsonl"
            receipt = Path(tmp) / "receipt.json"
            stop = threading.Event()
            stop.set()
            serve(ToyEngine(), 0, trace, stop, paired_start=True, receipt_path=receipt)
            self.assertEqual(json.loads(receipt.read_text())["ticks"], 0)
            self.assertEqual(len(trace.read_text().splitlines()), 1)
        trace = io.StringIO()
        room = Room(ToyEngine(), trace)
        room.advance()
        self.assertEqual(room.tick, 1)
        self.assertNotIn("trial_start", json.loads(trace.getvalue().splitlines()[0]))


if __name__ == "__main__":
    unittest.main()
