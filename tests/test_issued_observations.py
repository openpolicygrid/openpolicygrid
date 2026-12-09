import http.client
import io
import json
import threading
import unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer

from opg.engine import ToyEngine
from opg.observation_receipts import FIELD, MAX_PENDING
from opg.server import Room, handlers

CAR = {"steer": 0, "throttle": .25, "brake": 0}
WALKER = {"dx": 0, "dy": 1, "speed": 1}


@contextmanager
def local_room(**kwargs):
    trace = io.StringIO()
    room = Room(ToyEngine(), trace, clock=lambda: 0, **kwargs)
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as httpd:
        thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": .01})
        thread.start()
        def request(method, path, payload=None, token=None):
            conn = http.client.HTTPConnection("127.0.0.1", httpd.server_port, timeout=2)
            headers = {} if token is None else {"Authorization": f"Bearer {token}"}
            try:
                conn.request(method, path, None if payload is None else json.dumps(payload),
                             headers=headers)
                response = conn.getresponse()
                return response.status, json.loads(response.read())
            finally:
                conn.close()
        try:
            yield room, trace, request
        finally:
            httpd.shutdown()
            thread.join(timeout=2)


class IssuedObservationsTest(unittest.TestCase):
    def test_http_receipt_binds_exact_scoped_observation_and_is_single_use(self):
        with local_room(decision_receipts=True) as (room, trace, req):
            car = req("POST", "/join", {"role": "car", "mode": "manual"})[1]
            walk = req("POST", "/join", {"role": "walker", "mode": "policy"})[1]
            with room.lock:
                room.advance()
            status, observation = req("GET", "/observation", token=car["token"])
            self.assertEqual(status, 200)
            identifier = observation.pop(FIELD)
            self.assertRegex(identifier, "^[a-f0-9]{32}$")
            observation["ego"].pop("id")
            self.assertEqual(len(observation["nearby"]), 1)
            self.assertEqual(req("POST", "/action", {"tick": 3, "action": WALKER, FIELD: identifier},
                                 walk["token"])[0], 400)
            self.assertEqual(req("POST", "/action", {"tick": 3, "action": CAR, FIELD: identifier,
                                                     "source_observation_tick": 0}, car["token"])[0], 400)
            self.assertEqual(req("POST", "/action", {"tick": 3, "action": {}, FIELD: identifier},
                                 car["token"])[0], 400)
            with room.lock:
                room.advance()
            self.assertEqual(req("POST", "/action", {"tick": 3, "action": CAR, FIELD: identifier},
                                 car["token"])[0], 202)
            self.assertEqual(req("POST", "/action", {"tick": 4, "action": CAR, FIELD: identifier},
                                 car["token"])[0], 400)
            with room.lock:
                room.advance()
                room.advance()
            self.assertNotIn(identifier, trace.getvalue())
            self.assertNotIn(car["token"], trace.getvalue())
            applied, held = [json.loads(row)["applied"][car["actor"]]
                             for row in trace.getvalue().splitlines()[-2:]]
            self.assertEqual(applied["issued_observation"], observation)
            self.assertEqual(applied["source_observation_tick"], observation["tick"])
            self.assertEqual(held["source"], "hold")
            self.assertNotIn("issued_observation", held)

    def test_pending_capacity_expiry_and_leave_revoke(self):
        with local_room(decision_receipts=True) as (room, _, req):
            key = req("POST", "/join", {"role": "car", "mode": "policy"})[1]["token"]
            with room.lock:
                room.advance()
            observe = lambda: req("GET", "/observation", token=key)[1][FIELD]
            first = observe()
            newest = None
            for _ in range(MAX_PENDING):
                newest = observe()
            self.assertEqual(req("POST", "/action", {"tick": 2, "action": CAR, FIELD: first}, key)[0], 400)
            with room.lock:
                for _ in range(129):
                    room.advance()
            self.assertEqual(req("POST", "/action", {"tick": 131, "action": CAR, FIELD: newest}, key)[0], 400)
            live = observe()
            req("POST", "/leave", {}, key)
            rejoined = req("POST", "/join", {"role": "car", "mode": "policy"})[1]["token"]
            self.assertEqual(req("POST", "/action", {"tick": 131, "action": CAR, FIELD: live}, rejoined)[0], 400)

    def test_opt_out_and_stage_unchanged(self):
        for kwargs in ({}, {"decision_receipts": True, "paired_start": True}):
            with self.subTest(kwargs=kwargs), local_room(**kwargs) as (room, _, req):
                key = req("POST", "/join", {"role": "car", "mode": "policy"})[1]["token"]
                if not kwargs:
                    with room.lock:
                        room.advance()
                self.assertNotIn(FIELD, req("GET", "/observation", token=key)[1])
                result = req("POST", "/action", {"tick": room.tick + 1, "action": CAR,
                                                     FIELD: "0" * 32}, key)
                self.assertEqual(result[0], 409 if kwargs else 400)
