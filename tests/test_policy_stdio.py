"""Exercise the bridge through private pipes and an actual loopback room."""

from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from io import StringIO
import json
import subprocess
import sys
from threading import Thread
import unittest

from opg.engine import ToyEngine
from opg.server import Room, handlers


@contextmanager
def local_room():
    trace = StringIO()
    room = Room(ToyEngine(), trace)
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
        http = Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        tick = Thread(target=room.run)
        http.start()
        tick.start()
        try:
            yield room, server.server_port, trace
        finally:
            room.stop.set()
            tick.join(2)
            server.shutdown()
            http.join(2)


class PolicyStdioTest(unittest.TestCase):
    def test_no_sdk_parent_controls_walker_and_leaves(self):
        with local_room() as (room, port, trace):
            child = subprocess.run(
                [sys.executable, "-m", "examples.stdio_controller", "walker",
                 "--port", str(port), "--seconds", ".35"],
                capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(child.returncode, 0, child.stderr)
            self.assertEqual(child.stdout, "")
            stats = json.loads(child.stderr)
            self.assertGreater(stats["loop"]["accepted_acknowledgments"], 0)
            self.assertEqual(stats["application_status"], "not_observed_by_client")
            self.assertEqual(room.status()["slots"]["walker"]["state"], "unclaimed")
            with room.lock:
                frames = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
            self.assertTrue(any(command["source"] == "command" and command["role"] == "walker"
                                for row in frames for command in row["applied"].values()))

    def test_timeout_emits_only_request_and_submits_no_action(self):
        with local_room() as (room, port, trace):
            with subprocess.Popen(
                [sys.executable, "-m", "opg.policy_stdio", "car", "--port", str(port),
                 "--seconds", "2", "--reply-timeout", ".05"],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            ) as child:
                # Keep stdin open without replying so this is a timeout, not EOF.
                try:
                    child.wait(timeout=5)
                finally:
                    if child.poll() is None:
                        child.kill()
                stdout, stderr = child.communicate()
            self.assertEqual(child.returncode, 2)
            self.assertIn(b"exchange timed out", stderr)
            requests = [json.loads(line) for line in stdout.splitlines()]
            self.assertEqual(len(requests), 1)
            frame = requests[0]
            self.assertEqual(frame["role"], "car")
            self.assertEqual(set(frame["ego"]), {"role", "x", "y", "yaw", "speed"})
            self.assertEqual(room.status()["slots"]["car"]["state"], "unclaimed")
            with room.lock:
                frames = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
            self.assertFalse(any(command["source"] == "command"
                                 for row in frames for command in row["applied"].values()))
