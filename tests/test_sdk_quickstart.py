"""Smoke-test each caller-owned SDK process over bounded JSONL stdin/stdout."""

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
import io
import json
import subprocess
import sys
from threading import Thread
import unittest
from unittest import mock

from examples.policy_sdk_v1.common import decide
from opg.engine import ToyEngine
from opg.live_loop import run_live_policy
from opg.policy_wire import PolicyWire
from opg.server import Room, handlers


def observation(role, request_id, nearby):
    peer_role = "walker" if role == "car" else "car"
    return {"schema": "opg.policy-stdio.v1", "type": "observation",
            "request_id": request_id, "tick": request_id, "role": role,
            "ego": {"role": role, "x": 0, "y": -2, "yaw": 0, "speed": 0.5},
            "nearby": ([{"role": peer_role, "x": 0, "y": -2, "yaw": 0, "speed": 0.5}]
                       if nearby else []),
            "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}}


class SDKQuickstartTests(unittest.TestCase):
    def test_each_role_handles_valid_empty_and_malformed_frames(self):
        for role in ("car", "walker"):
            with self.subTest(role=role):
                frames = [observation(role, 1, True), observation(role, 2, False)]
                payload = b"".join((json.dumps(item) + "\n").encode() for item in frames) + b"{bad}\n"
                result = subprocess.run(
                    [sys.executable, "-m", f"examples.policy_sdk_v1.{role}"],
                    input=payload, capture_output=True, timeout=2,
                )
                self.assertEqual(result.returncode, 2)
                replies = [json.loads(line) for line in result.stdout.splitlines()]
                self.assertEqual(len(replies), 2)
                for request, reply in zip(frames, replies):
                    self.assertEqual({key: reply[key] for key in
                                      ("schema", "request_id", "role", "tick")},
                                     {key: request[key] for key in
                                      ("schema", "request_id", "role", "tick")})
                    self.assertEqual(reply["type"], "action")
                    self.assertIsInstance(reply["action"], dict)
                self.assertIn(b"invalid", result.stderr)

    def test_decide_allows_null_and_rejects_unbounded_inference(self):
        frame = (json.dumps(observation("car", 1, True)) + "\n").encode()
        out = io.BytesIO()
        with mock.patch.object(sys, "stdout", mock.Mock(buffer=out)):
            self.assertTrue(decide("car", frame, inference=lambda role, req: None))
            self.assertFalse(decide("car", frame, inference=lambda role, req: {
                "steer": 9, "throttle": 0, "brake": 0}))
            self.assertFalse(decide("car", frame, inference=lambda role, req: {
                "steer": 0, "throttle": 0}))
        replies = [json.loads(line) for line in out.getvalue().splitlines()]
        self.assertEqual(len(replies), 1)
        self.assertIsNone(replies[0]["action"])

    @unittest.skipUnless(sys.platform.startswith(("linux", "darwin")),
                         "wire uses POSIX pipes")
    def test_both_sdk_processes_drive_one_room_via_private_pipes(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace)
        stats = {}
        errors = {}

        def drive(role, port):
            proc = subprocess.Popen(
                [sys.executable, "-m", f"examples.policy_sdk_v1.{role}"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE)
            try:
                with PolicyWire(role, proc.stdout.fileno(), proc.stdin.fileno(),
                                timeout=2) as wire:
                    stats[role] = run_live_policy(
                        role, wire.decide, seconds=1.2,
                        url=f"http://127.0.0.1:{port}")
            except Exception as exc:  # surfaced by assertions below
                errors[role] = exc
            finally:
                proc.stdin.close()
                proc.wait(timeout=5)
                proc.stdout.close()
                proc.stderr.close()

        with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
            http = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
            tick = Thread(target=room.run)
            http.start()
            tick.start()
            try:
                threads = [Thread(target=drive, args=(role, server.server_port))
                           for role in ("car", "walker")]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(10)
            finally:
                room.stop.set()
                tick.join(2)
                server.shutdown()
                http.join(2)
        self.assertFalse(errors, errors)
        for role in ("car", "walker"):
            self.assertGreater(stats[role].accepted, 0, role)
        with room.lock:
            frames = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
        applied_roles = {command["role"] for row in frames
                         for command in row["applied"].values()
                         if command["source"] == "command"}
        self.assertEqual(applied_roles, {"car", "walker"})


if __name__ == "__main__":
    unittest.main()
