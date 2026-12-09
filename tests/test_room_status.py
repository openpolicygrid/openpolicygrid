import contextlib
import io
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from opg.client import LiveClient
from opg.engine import ToyEngine
from opg.room_status import RoomStatusError, fetch_room_status, main
from opg.server import LEASE, Room, handlers


@contextlib.contextmanager
def listener(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as httpd:
        serving = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.01})
        serving.start()
        try:
            yield httpd.server_port
        finally:
            httpd.shutdown()
            serving.join()


class RoomStatusTests(unittest.TestCase):
    def test_start_join_tick_expiry_and_stop(self):
        now = [0.0]
        room = Room(ToyEngine(), io.StringIO(), clock=lambda: now[0])
        with listener(handlers(room)) as port:
            status = fetch_room_status(port=port)
            self.assertEqual((status["state"], status["snapshot_tick"]), ("starting", 0))
            self.assertEqual(status["slots"], dict.fromkeys(("car", "walker"),
                {"state": "unclaimed", "mode": None}))
            client = LiveClient("car", mode="manual", url=f"http://127.0.0.1:{port}")
            actor = client.join()
            with room.lock:
                original_lease_time = room.actors[actor]["last"]
                token = room.actors[actor]["token"]
            expected = {"state": "joining", "mode": "manual"}
            self.assertEqual(fetch_room_status(port=port)["slots"]["car"], expected)

            now[0] = 1.0
            with room.lock:
                room.advance()
            status = fetch_room_status(port=port)
            self.assertEqual((status["state"], status["snapshot_tick"]), ("running", 1))
            self.assertEqual(status["slots"]["car"], {"state": "active", "mode": "manual"})
            self.assertNotIn(actor, json.dumps(status))
            self.assertNotIn(token, json.dumps(status))
            with room.lock:
                self.assertEqual(room.actors[actor]["last"], original_lease_time)
                self.assertEqual(room.actors[actor]["queue"], {})

            now[0] += LEASE
            self.assertEqual(fetch_room_status(port=port)["slots"]["car"]["state"], "active")
            with room.lock:
                room.advance()
            self.assertEqual(fetch_room_status(port=port)["slots"]["car"]["state"], "unclaimed")
            room.fail(RuntimeError("private simulator detail"))
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = main(["--port", str(port)])
            self.assertEqual(code, 1)
            self.assertEqual(json.loads(out.getvalue())["state"], "stopped")
            self.assertNotIn("private simulator detail", out.getvalue())

    def test_rejects_redirects_oversize_and_extra_role_data(self):
        payload = Room(ToyEngine(), io.StringIO()).status()
        payload["slots"]["car"]["token"] = "example-secret"
        cases = [
            (302, b"{}", "unavailable"),
            (200, b"x" * 4097, "size"),
            (200, json.dumps(payload).encode(), "slot schema"),
        ]
        for code, body, error in cases:
            class Stub(BaseHTTPRequestHandler):
                def do_GET(self):
                    self.send_response(code)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Location", "http://127.0.0.1:1/")
                    self.end_headers()
                    try:
                        self.wfile.write(body)
                    except (BrokenPipeError, ConnectionResetError):
                        pass

                def log_message(self, *_):
                    pass

            with self.subTest(code=code, error=error), listener(Stub) as port:
                with self.assertRaisesRegex(RoomStatusError, error):
                    fetch_room_status(port=port)

    def test_validates_port_and_timeout(self):
        for options in ({"port": 0}, {"port": 65536}, {"port": True},
                        {"timeout": float("inf")}, {"timeout": float("nan")},
                        {"timeout": 11}, {"timeout": 0}):
            with self.subTest(options=options), self.assertRaises(RoomStatusError):
                fetch_room_status(**options)
