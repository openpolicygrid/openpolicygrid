import contextlib
import io
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from opg.engine import ToyEngine
from opg.server import Room


FAKE_ENTRY_POINT = """
import os
from pathlib import Path
from opg import engine, server

kind = os.environ["OPG_TEST_FAULT"]

class FaultEngine(engine.ToyEngine):
    def step(self, actions, dt):
        if kind == "tick" and actions:
            raise OSError("fake tick failure")
        return super().step(actions, dt)

    def remove(self, ident):
        if kind == "remove":
            raise ValueError("fake remove failure")
        return super().remove(ident)

    def close(self):
        Path(os.environ["OPG_TEST_MARKER"]).write_text("engine closed", encoding="utf-8")

if kind == "trace":
    class FaultTrace:
        def __init__(self, *a, **kw):
            self.stream = open(*a, **kw)
            self.writes = 0
        def __enter__(self):
            return self
        def __exit__(self, *args):
            self.stream.close()
        def write(self, value):
            self.writes += 1
            if self.writes > 1:
                raise OSError("fake trace failure")
            self.stream.write(value)
    server.open = FaultTrace

engine.ToyEngine = FaultEngine
server.main()
"""


class ServerLifecycleTest(unittest.TestCase):
    @contextlib.contextmanager
    def launch(self, fault):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            trace, marker = directory / "trace.jsonl", directory / "closed"
            with subprocess.Popen(
                [sys.executable, "-c", FAKE_ENTRY_POINT, "--port", "0", "--trace", str(trace)],
                env=dict(os.environ, OPG_TEST_FAULT=fault, OPG_TEST_MARKER=str(marker)),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as proc:
                lines = queue.Queue()
                threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
                try:
                    try:
                        announcement = lines.get(timeout=5)
                    except queue.Empty:
                        self.fail("Server did not announce its listening socket")
                    self.assertIn("http://127.0.0.1:", announcement)
                    yield proc, announcement.rstrip().split()[-1].rstrip("/"), trace, marker
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=5)

    def request(self, base, route, body=None, token=None):
        headers = {"Authorization": "Bearer " + token} if token else {}
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(base + route, headers=headers, data=data), timeout=3) as response:
            return json.load(response)

    def assert_failed_and_closed(self, proc, marker, diagnostic):
        self.assertNotEqual(proc.wait(timeout=5), 0)
        self.assertIn(diagnostic, proc.stderr.read())
        self.assertEqual(marker.read_text(encoding="utf-8"), "engine closed")

    def test_tick_failure_closes_engine_and_exits_nonzero(self):
        with self.launch("tick") as (proc, base, trace, marker):
            self.request(base, "/join", {"role": "car", "mode": "manual"})
            self.assert_failed_and_closed(proc, marker, "fake tick failure")

    def test_trace_failure_closes_engine_and_exits_nonzero(self):
        with self.launch("trace") as (proc, base, trace, marker):
            self.assert_failed_and_closed(proc, marker, "fake trace failure")

    def test_backend_remove_failure_is_fatal_but_bad_request_is_not(self):
        with self.launch("remove") as (proc, base, trace, marker):
            with self.assertRaises(HTTPError) as bad:
                self.request(base, "/join", {"role": [], "mode": "manual"})
            with bad.exception as reply:
                self.assertEqual(reply.code, 400)
            actor = self.request(base, "/join", {"role": "walker", "mode": "policy"})
            with self.assertRaises(HTTPError) as failed:
                self.request(base, "/leave", {}, actor["token"])
            with failed.exception as reply:
                self.assertEqual(reply.code, 503)
                self.assertEqual(json.load(reply), {"error": "Simulation stopped"})
            self.assert_failed_and_closed(proc, marker, "fake remove failure")

    @unittest.skipUnless(os.name == "posix", "POSIX SIGTERM required")
    def test_sigterm_flushes_trace_and_closes_engine(self):
        with self.launch("none") as (proc, base, trace, marker):
            deadline = time.monotonic() + 3
            while self.request(base, "/world")["tick"] < 1:
                if time.monotonic() >= deadline:
                    self.fail("Room never produced its first frame")
                time.sleep(.01)
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=5), 0)
            self.assertEqual(marker.read_text(encoding="utf-8"), "engine closed")
            rows = [json.loads(line) for line in trace.read_text(encoding="utf-8").splitlines()]
            self.assertEqual(rows[0]["type"], "manifest")
            self.assertGreaterEqual(len(rows), 2)

    def test_optional_carla_frame_and_unverified_contact_status_are_traced(self):
        class FrameEngine(ToyEngine):
            frame = None

            def step(self, actions, dt):
                self.frame = 0 if self.frame is None else self.frame + 1
                super().step(actions, dt)

            def contact_status(self):
                return {"completeness": "unverified", "pending_callbacks": 0}

        trace = io.StringIO()
        room = Room(FrameEngine(), trace)
        self.assertNotIn("carla_frame", room.snapshot)
        room.advance()
        self.assertEqual(room.snapshot["carla_frame"], 0)
        self.assertEqual(room.snapshot["carla_contact_status"]["completeness"], "unverified")
        frame = json.loads(trace.getvalue().splitlines()[-1])
        self.assertEqual(frame["carla_frame"], 0)
        self.assertEqual(frame["carla_contact_status"]["pending_callbacks"], 0)
