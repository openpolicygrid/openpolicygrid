import http.client
import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from opg.engine import ToyEngine
from opg.server import Room, handlers


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.time = 100.0
        self.trace = io.StringIO()
        self.room = Room(ToyEngine(), self.trace, clock=lambda: self.time)
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        worker = threading.Thread(target=self.httpd.serve_forever,
                                  kwargs={"poll_interval": .02})
        worker.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.httpd.shutdown)

    def request(self, method, path, payload=None, token=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.httpd.server_port,
                                                timeout=2)
        headers = {"Authorization": "Bearer " + token} if token else {}
        if payload is not None:
            headers["Content-Type"] = "application/json"
        try:
            connection.request(method, path, None if payload is None else json.dumps(payload), headers)
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def test_static_discovery_schema_and_no_room_side_effects(self):
        status, headers, original = self.request("GET", "/protocol")
        self.assertEqual(status, 200)
        self.assertEqual(headers["Content-Type"], "application/json")
        self.assertEqual(headers["Cache-Control"], "no-store")
        schema = json.loads(original)
        self.assertEqual(schema["name"], "openpolicygrid-room")
        self.assertEqual(schema["version"], {"major": 1, "minor": 0})
        self.assertEqual(schema["scope"], "loopback-development")
        self.assertIs(schema["experimental"], True)
        self.assertEqual(schema["step_seconds"], .05)
        self.assertEqual(schema["lease_seconds"], 5)
        self.assertEqual(schema["roles"], ["car", "walker"])
        self.assertEqual(schema["modes"], ["manual", "policy"])
        action = schema["action"]
        self.assertIs(action["bounds_inclusive"], True)
        self.assertIs(action["exact_fields"], True)
        self.assertIs(action["one_per_actor_per_tick"], True)
        self.assertEqual(action["hold_ticks"], 2)
        self.assertEqual(action["tick_window"], {
            "relative_to": "room_tick_at_acceptance", "min_offset": 1, "max_offset": 6,
        })
        for role, expected in {
            "car": {"steer": (-1, 1), "throttle": (0, 1), "brake": (0, 1)},
            "walker": {"dx": (-1, 1), "dy": (-1, 1), "speed": (0, 2.5)},
        }.items():
            self.assertEqual(action["roles"][role]["fields"], {
                field: {"type": "number", "min": lo, "max": hi}
                for field, (lo, hi) in expected.items()
            })
        status, _, registered = self.request("POST", "/join", {"role": "car", "mode": "manual"})
        self.assertEqual(status, 201)
        actor = json.loads(registered)
        with self.room.lock:
            self.room.advance()
        self.time += 2
        before = self.trace.getvalue()
        status, _, populated = self.request("GET", "/protocol", token=actor["token"])
        self.assertEqual((status, populated), (200, original))
        status, _, anonymous = self.request("GET", "/protocol")
        self.assertEqual((status, anonymous), (200, original))
        self.assertNotIn(actor["token"].encode(), populated)
        self.assertNotIn(actor["actor"].encode(), populated)
        self.assertEqual(self.room.actors[actor["actor"]]["last"], 100.0)
        self.assertEqual(self.room.tick, 1)
        self.assertEqual(self.trace.getvalue(), before)
        self.assertEqual(self.request("GET", "/observation")[0], 401)

    def test_advertised_tick_and_action_limits_match_real_requests(self):
        action_info = json.loads(self.request("GET", "/protocol")[2])["action"]
        minimum, maximum = (action_info["tick_window"][key]
                            for key in ("min_offset", "max_offset"))
        for role, mode in (("car", "manual"), ("walker", "policy")):
            with self.subTest(role=role):
                status, _, registered = self.request("POST", "/join", {"role": role, "mode": mode})
                self.assertEqual(status, 201)
                actor = json.loads(registered)
                fields = action_info["roles"][role]["fields"]
                action = {field: spec["max"] for field, spec in fields.items()}

                def submit(offset, controls=action):
                    return self.request("POST", "/action",
                                        {"tick": self.room.tick + offset, "action": controls},
                                        token=actor["token"])[0]

                self.assertEqual(submit(minimum - 1), 400)
                self.assertEqual(submit(maximum + 1), 400)
                first_field = next(iter(fields))
                self.assertEqual(submit(minimum, {**action, first_field: action[first_field] + 1}), 400)
                self.assertEqual(submit(minimum, {**action, "unknown": 0}), 400)
                self.assertEqual(submit(minimum), 202)
                self.assertEqual(submit(minimum), 400)
                self.assertEqual(submit(maximum), 202)

                with self.room.lock:
                    for _ in range(minimum + action_info["hold_ticks"] + 1):
                        self.room.advance()
                count = action_info["hold_ticks"]
                recent = [json.loads(line)["applied"][actor["actor"]]
                          for line in self.trace.getvalue().splitlines()[-(count + 2):]]
                self.assertEqual([item["source"] for item in recent],
                                 ["command"] + ["hold"] * count + ["fallback"])
                self.assertEqual(recent[-1]["action"], action_info["roles"][role]["fallback"])


if __name__ == "__main__":
    unittest.main()
