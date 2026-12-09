import json
import subprocess
import sys
import threading
import unittest
from http.server import ThreadingHTTPServer
from io import StringIO
from unittest.mock import patch

from opg.client import LiveClient
from opg.engine import ToyEngine
from opg.room_check import _CheckError, check_room
from opg.server import Room, handlers, protocol


class RoomCheckTest(unittest.TestCase):
    def room(self, paired):
        stream = StringIO()
        room = Room(ToyEngine(), stream, paired_start=paired)
        http = ThreadingHTTPServer(("127.0.0.1", 0), handlers(room))
        worker = threading.Thread(target=http.serve_forever, kwargs={"poll_interval": .01})
        worker.start()
        self.addCleanup(http.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(http.shutdown)
        return room, http.server_port, stream

    def test_pair_stage_and_actual_cli(self):
        room, port, stream = self.room(True)
        client = LiveClient("car", url=f"http://127.0.0.1:{port}")
        with client:
            self.assertTrue(client.ready({"steer": 0, "throttle": 0, "brake": 1}))
            [before] = room.actors.values()
            last = before["last"]
            command = [sys.executable, "-m", "opg.room_check", "--port", str(port), "--expect-paired"]
            result = subprocess.run(command + ["--expected-role", "walker"],
                                    check=True, capture_output=True, text=True)
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "compatible")
            self.assertEqual(report["snapshot"]["phase"], "staging")
            self.assertEqual(report["snapshot"]["ready"], {"car": True, "walker": False})
            self.assertEqual(report["admission"], "not_checked")
            self.assertNotIn(before["token"], result.stdout)
            self.assertEqual(before["last"], last)
            occupied = subprocess.run(command + ["--expected-role", "car"],
                                      capture_output=True, text=True)
            self.assertEqual(occupied.returncode, 1)
            self.assertEqual(json.loads(occupied.stdout)["reason"], "expected_role_occupied")
        self.assertEqual(len(stream.getvalue().splitlines()), 1)

    def test_free_run_mismatch_and_stopped(self):
        room, port, _ = self.room(False)
        self.assertEqual(check_room(port=port, expect_paired=True)["reason"], "expected_paired_start")
        room.stop.set()
        self.assertEqual(check_room(port=port)["status"], "stopped")

    def test_old_and_moving_snapshots(self):
        def answer(port, path, deadline):
            if path == "/protocol":
                return 200, protocol()
            if path == "/status":
                return 200, {
                    "schema": 1, "state": "starting", "backend": "kinematic-dev",
                    "snapshot_tick": 0, "slots": {r: {"state": "unclaimed", "mode": None}
                                                  for r in ("car", "walker")},
                }
            raise _CheckError("unsupported", "endpoint_unavailable")

        with patch("opg.room_check._read", side_effect=answer):
            result = check_room()
            self.assertEqual(result["status"], "unsupported")
            self.assertEqual(result["endpoint"], "/trial-status")
        with patch("opg.room_check._read",
                   side_effect=[answer(None, "/protocol", None), answer(None, "/status", None),
                                (200, {"schema": 1, "mode": "paired-start", "phase": "running",
                                       "tick": 1, "ready": {"car": False, "walker": False}}),
                                answer(None, "/status", None)]):
            result = check_room()
            self.assertEqual(result["status"], "inconclusive")
            self.assertIsNone(result["snapshot"])


if __name__ == "__main__":
    unittest.main()
