import json
import os
import threading
import time
import unittest

from opg.policy_wire import PolicyWire, PolicyWireError, PolicyWireTimeout, SCHEMA


OBSERVATION = {"tick": 1, "token": "PRIVATE", "ego": {
    "role": "car", "id": "PRIVATE", "x": -13.0, "y": -1.8, "yaw": 0, "speed": 0},
    "nearby": [{"role": "walker", "id": "PRIVATE", "x": 0, "y": -5, "yaw": 0, "speed": 0}],
    "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6, "extra": "PRIVATE"}}
ACTION = {"steer": 0, "throttle": .5, "brake": 0}


@unittest.skipUnless(os.name == "posix", "wire uses POSIX pipes")
class PolicyWireTests(unittest.TestCase):
    def setUp(self):
        self.to_wire, self.send = os.pipe()
        self.recv, self.from_wire = os.pipe()
        for fd in (self.to_wire, self.send, self.recv, self.from_wire):
            self.addCleanup(os.close, fd)

    def wire(self, timeout=1):
        return PolicyWire("car", self.to_wire, self.from_wire, timeout)

    def peer(self, responses):
        received = []
        errors = []

        def exchange():
            try:
                with os.fdopen(os.dup(self.recv), "rb") as source:
                    for make_response in responses:
                        raw = source.readline()
                        request = json.loads(raw)
                        received.append(request)
                        os.write(self.send, make_response(request))
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=exchange, daemon=True)
        thread.start()
        return thread, received, errors

    @staticmethod
    def response(request, action=ACTION, **changes):
        data = {key: request[key] for key in ("schema", "role", "tick", "request_id")}
        data.update(type="action", action=action)
        data.update(changes)
        return json.dumps(data).encode() + b"\n"

    def test_private_projection_and_action_then_abstention(self):
        thread, received, errors = self.peer([self.response, lambda req: self.response(req, None)])
        with self.wire() as bridge:
            self.assertFalse(os.get_blocking(self.to_wire))
            self.assertEqual(bridge(OBSERVATION), ACTION)
            self.assertIsNone(bridge({**OBSERVATION, "tick": 4}))
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertTrue(os.get_blocking(self.to_wire))
        self.assertTrue(os.get_blocking(self.from_wire))
        self.assertEqual([req["request_id"] for req in received], [1, 2])
        self.assertEqual([req["tick"] for req in received], [1, 4])
        self.assertEqual(received[0]["schema"], SCHEMA)
        self.assertEqual(received[0]["type"], "observation")
        self.assertNotIn("PRIVATE", json.dumps(received))
        self.assertEqual(set(received[0]["ego"]), {"role", "x", "y", "yaw", "speed"})

    def test_bad_response_fails_closed(self):
        # Separate exchanges use separate pipe pairs to prevent cross-talk.
        builders = (
            lambda req: self.response(req, tick=0),
            lambda req: self.response(req, request_id=True),
            lambda req: self.response(req, role="walker"),
            lambda req: self.response(req, action={"steer": 0, "throttle": 9, "brake": 0}),
            lambda req: self.response(req).replace(b'"type": "action"', b'"type":"action","type":"action"'),
            lambda req: b"x" * 4096,
        )
        for build in builders:
            with self.subTest(build=build):
                self.setUp()
                thread, _, errors = self.peer([build])
                with self.wire() as bridge:
                    with self.assertRaises(PolicyWireError) as result:
                        bridge(OBSERVATION)
                    self.assertNotIsInstance(result.exception, PolicyWireTimeout)
                    with self.assertRaisesRegex(PolicyWireError, "closed"):
                        bridge({**OBSERVATION, "tick": 2})
                thread.join(1)
                self.assertFalse(thread.is_alive())
                self.assertFalse(errors)

    def test_read_timeout_and_no_reuse(self):
        start = time.monotonic()
        with self.wire(.03) as bridge:
            with self.assertRaises(PolicyWireTimeout):
                bridge(OBSERVATION)
            with self.assertRaisesRegex(PolicyWireError, "closed"):
                bridge({**OBSERVATION, "tick": 2})
        self.assertLess(time.monotonic() - start, .9)

    def test_write_backpressure_respects_same_deadline(self):
        with self.wire(.03) as bridge:
            while True:
                try:
                    os.write(self.from_wire, b"x" * 4096)
                except BlockingIOError:
                    break
            with self.assertRaises(PolicyWireTimeout):
                bridge(OBSERVATION)
