"""Verify issued observation receipts stay at the live client boundary."""
import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from opg.client import LiveClient, RoomProtocolError
from opg.engine import ToyEngine
from opg.live_loop import run_live_policy
from opg.server import Room, handlers


ACTION = {"dx": 0, "dy": 1, "speed": 1}


class IssuedObservationClientsTest(unittest.TestCase):
    def test_explicit_sdk_rejects_invalid_values_without_sending(self):
        client = LiveClient("walker")
        result = {"tick": 1, "ego": None, "nearby": [], "observation_receipt": "a" * 32}
        with patch.object(LiveClient, "_request", return_value=result) as request:
            with self.assertRaisesRegex(RoomProtocolError, "invalid observation receipt"):
                client.observe()
            request.reset_mock()
            for invalid in ("a" * 32 + "\n", True, "z" * 32):
                with self.assertRaisesRegex(ValueError, "Invalid observation receipt"):
                    client.submit(ACTION, tick=2, observation_receipt=invalid)
            request.assert_not_called()

    def test_live_loop_propagates_receipt_but_hides_it_from_controller(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace, decision_receipts=True)
        seen = []

        def policy(observation):
            self.assertNotIn("observation_receipt", observation)
            seen.append(observation["tick"])
            # The action must not use mutable callback metadata to find its receipt.
            observation["tick"] += 50
            observation["observation_receipt"] = "a" * 32
            return ACTION

        with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
            http = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            ticks = threading.Thread(target=room.run)
            http.start()
            ticks.start()
            try:
                stats = run_live_policy("walker", policy, seconds=.32, lead_ticks=1,
                                        url=f"http://127.0.0.1:{server.server_port}")
                self.assertGreater(stats.accepted, 0)
            finally:
                room.stop.set()
                ticks.join(timeout=2)
                server.shutdown()
                http.join(timeout=2)
        rows = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
        commands = [entry for row in rows for entry in row["applied"].values()
                    if entry["source"] == "command"]
        self.assertTrue(commands)
        for entry in commands:
            self.assertIn(entry["source_observation_tick"], seen)
            self.assertEqual(entry["issued_observation"]["tick"], entry["source_observation_tick"])
        self.assertNotIn("observation_receipt", trace.getvalue())
