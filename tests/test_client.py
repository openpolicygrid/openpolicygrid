import http.client
import io
import json
import threading
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import TestCase, mock

from opg.client import (ClientStateError, LeaseExpired, LiveClient, RoomHTTPError,
                        RoomProtocolError, RoomTransportError, TickRejected)
from opg.engine import ToyEngine
from opg.server import Room, handlers


@contextmanager
def http_server(handler):
    with ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .02})
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}"
        finally:
            server.shutdown()
            thread.join(timeout=2)


class LiveClientTest(TestCase):
    def test_both_roles_submit_and_release_over_loopback(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace)
        bad_proxy = "http://127.0.0.1:1"
        with http_server(handlers(room)) as url, mock.patch.dict("os.environ", {
                "http_proxy": bad_proxy, "HTTP_PROXY": bad_proxy, "no_proxy": "", "NO_PROXY": ""}):
            with LiveClient("car", mode="manual", url=url) as car, LiveClient("walker", url=url) as walker:
                self.assertEqual(car.role, "car")
                self.assertEqual(walker.mode, "policy")
                secret_tokens = tuple(room.tokens)
                self.assertIsNone(car.observe()["ego"])
                with self.assertRaises(RoomHTTPError) as occupied:
                    LiveClient("car", url=url).join()
                self.assertEqual(occupied.exception.status, 400)
                with room.lock:
                    room.advance()
                observation = car.observe()
                self.assertEqual(observation["ego"]["id"], car.actor_id)
                self.assertEqual(observation["nearby"][0]["role"], "walker")
                self.assertNotIn("id", observation["nearby"][0])
                walk_observation = walker.observe()
                self.assertEqual(walk_observation["ego"]["id"], walker.actor_id)
                target = observation["tick"] + 2
                action = {"steer": 0, "throttle": .4, "brake": 0}
                self.assertEqual(car.submit(action, tick=target), target)
                self.assertEqual(walker.submit({"dx": 0, "dy": 1, "speed": 1}, tick=target), target)
                with self.assertRaises(TickRejected):
                    car.submit(action, tick=target)
                with room.lock:
                    room.advance()
                    room.advance()
                with self.assertRaises(TickRejected):
                    car.submit(action, tick=target)
                last = json.loads(trace.getvalue().splitlines()[-1])
                self.assertEqual(last["applied"][car.actor_id]["action"], action)
                self.assertEqual(last["applied"][car.actor_id]["mode"], "manual")
                self.assertEqual(last["applied"][walker.actor_id]["mode"], "policy")
                for secret in secret_tokens:
                    self.assertNotIn(secret, repr(car))
                    self.assertNotIn(secret, repr(walker))
                    self.assertNotIn(secret, trace.getvalue())
            self.assertFalse(room.tokens)
            self.assertFalse(car.release())
            self.assertIsNone(walker.actor_id)
            with self.assertRaises(ClientStateError):
                walker.observe()

    def test_context_body_exception_releases_and_rejoin_after_expiry(self):
        now = [10.0]
        room = Room(ToyEngine(), io.StringIO(), clock=lambda: now[0])
        with http_server(handlers(room)) as url:
            client = LiveClient("walker", url=url)
            with self.assertRaisesRegex(RuntimeError, "policy stopped"):
                with client:
                    with self.assertRaises(ClientStateError):
                        client.join()
                    raise RuntimeError("policy stopped")
            self.assertFalse(room.actors)
            old_actor = client.join()
            now[0] += 6
            with room.lock:
                room.advance()
            with self.assertRaises(LeaseExpired) as fault:
                client.observe()
            self.assertEqual(fault.exception.status, 401)
            self.assertIsNone(client.actor_id)
            self.assertFalse(client.release())
            self.assertNotEqual(client.join(), old_actor)
            now[0] += 6
            with room.lock:
                room.advance()
            self.assertFalse(client.release())
            self.assertIsNone(client.actor_id)

    def test_validation_prevents_non_loopback_and_malformed_actions(self):
        for url in ("https://127.0.0.1:8765", "http://localhost:8765",
                    "http://127.0.0.1.example.org", "http://127.0.0.1:65536",
                    "http://127.0.0.1:0", "http://127.0.0.1:8765/test",
                    "http://127.0.0.1:8765?x=y", "http://u:p@127.0.0.1", "http://[::1]:8765",
                    " http://127.0.0.1:8765", "http://127.0.0.1:8765\n"):
            with self.subTest(url=url), self.assertRaises(ValueError):
                LiveClient("car", url=url)
        for kwargs in ({"role": []}, {"role": "truck"}, {"role": "car", "mode": {}},
                       {"role": "car", "timeout": float("nan")}, {"role": "car", "timeout": True}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                LiveClient(**kwargs)
        car = LiveClient("car")
        for action in ({"dx": 0, "dy": 1, "speed": .5}, {"steer": 0, "throttle": True, "brake": 0},
                       {"steer": float("nan"), "throttle": .5, "brake": 0}):
            with self.subTest(action=action), self.assertRaises(ValueError):
                car.submit(action, tick=1)
        with self.assertRaises(ValueError):
            car.submit({"steer": 0, "throttle": .5, "brake": 0}, tick=True)

    def test_server_cannot_redirect_or_echo_token_in_errors(self):
        private = "example_secret_token"
        requested = []

        class BogusHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def _reply(self, status, body, location=None):
                encoded = json.dumps(body).encode()
                self.send_response(status)
                if location:
                    self.send_header("Location", location)
                self.send_header("Content-Length", str(len(encoded)))
                self.end_headers()
                self.wfile.write(encoded)

            def do_POST(self):
                requested.append((self.path, self.headers.get("Authorization")))
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                if self.path == "/join":
                    self._reply(201, {"actor": "a", "token": private})
                else:
                    self._reply(400, {"error": private})

            def do_GET(self):
                requested.append((self.path, self.headers.get("Authorization")))
                self._reply(307, {"error": private}, "/bad-redirect")

        with http_server(BogusHandler) as url:
            client = LiveClient("car", url=url)
            client.join()
            with self.assertRaises(RoomHTTPError) as redirect:
                client.observe()
            self.assertEqual(redirect.exception.status, 307)
            self.assertNotIn(private, repr(redirect.exception))
            self.assertEqual(requested, [("/join", None), ("/observation", "Bearer " + private)])
            with self.assertRaises(RoomHTTPError) as action:
                client.submit({"steer": 0, "throttle": .5, "brake": 0}, tick=2)
            self.assertNotIn(private, repr(action.exception))
            self.assertNotIn(private, repr(client))
            with mock.patch.object(http.client.HTTPConnection, "request", side_effect=OSError(private)):
                with self.assertRaises(RoomTransportError) as transport:
                    client.observe()
            self.assertNotIn(private, repr(transport.exception))
            self.assertIsNone(transport.exception.__context__)

    def test_malformed_response_errors_hide_json_body(self):
        class InvalidBodyHandler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length", 0)))
                self.send_response(201)
                self.end_headers()
                self.wfile.write(b'{"token":"secret-in-truncated-body"')

        with http_server(InvalidBodyHandler) as url:
            client = LiveClient("car", url=url)
            with self.assertRaises(RoomProtocolError) as failure:
                client.join()
            self.assertNotIn("secret-in-truncated-body", repr(failure.exception))
            self.assertIsNone(failure.exception.__context__)
            self.assertIsNone(client.actor_id)
