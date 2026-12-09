import json
import os
import threading
import unittest

from opg.carla_plan import compile_plan
from opg.carla_policies import compile_carla_rule, make_carla_wire_callback
from opg.policy_wire import PolicyWire, PolicyWireError, PolicyWireTimeout


ROAD = {"crossing_x": 100, "center_y": 200, "crossing_half_width": 2, "half_width": 4}
BRAKE = {"steer": 0, "throttle": 0, "brake": 1}
DRIVE = {"steer": 0, "throttle": .4, "brake": 0}


def make_plan():
    return compile_plan(
        {"map": "TestTown", "road": ROAD,
         "car": {"blueprint": "vehicle.demo.car", "location": {"x": 92, "y": 199, "z": 1}},
         "walker": {"blueprint": "walker.pedestrian.0001",
                    "location": {"x": 100, "y": 194, "z": 1}, "yaw": 90}},
        car_goal_x=110, walker_goal_y=210, ticks=2,
    )


def scoped(tick=0, *, native_frame=None):
    return {"role": "car", "tick": tick, "native_frame": 101 + tick if native_frame is None else native_frame,
            "ego": {"role": "car", "x": 92, "y": 199, "yaw": 0, "speed": 0, "id": "PRIVATE"},
            "nearby": [{"role": "walker", "x": 100, "y": 194, "yaw": 1.5, "speed": 0,
                        "carla_actor_id": 4321, "token": "PRIVATE"}],
            "road": dict(ROAD)}


def car_rule():
    return {"schema": "opg.rules.v1", "role": "car", "rules": [
        {"when": [{"field": "car.x", "op": "lt", "value": -5},
                  {"field": "walker.y", "op": "lt", "value": -2}],
         "action": DRIVE},
    ], "fallback": BRAKE}


class CarlaRuleTest(unittest.TestCase):
    def test_map_relative_rule_and_explicit_missing_peer(self):
        plan = make_plan()
        callback = compile_carla_rule(car_rule(), "car", plan=plan)
        plan["adapter_config"]["road"]["crossing_x"] = 999
        self.assertEqual(callback(scoped()), DRIVE)
        self.assertEqual(callback({**scoped(1), "nearby": []}), BRAKE)
        self.assertEqual(callback.neutral_missing_count, 1)
        self.assertTrue(callback.policy_id.startswith("rules-v1:"))
        with self.assertRaisesRegex(ValueError, "no longer usable"):
            callback(scoped(2))

    def test_wrong_role_goal_fields_stale_frames_and_reuse_refused(self):
        spec = car_rule()
        with self.assertRaises(ValueError):
            compile_carla_rule(spec, "walker", plan=make_plan())
        spec["rules"][0]["when"][0]["field"] = "car_goal_x"
        with self.assertRaisesRegex(ValueError, "Goal fields"):
            compile_carla_rule(spec, "car", plan=make_plan())
        callback = compile_carla_rule(car_rule(), "car", plan=make_plan())
        callback(scoped())
        with self.assertRaisesRegex(ValueError, "not contiguous"):
            callback(scoped(1, native_frame=101))
        with self.assertRaisesRegex(ValueError, "no longer usable"):
            callback(scoped(1))


@unittest.skipUnless(os.name == "posix", "pipe test requires POSIX")
class CarlaWireTest(unittest.TestCase):
    def setUp(self):
        self.to_wire, self.send = os.pipe()
        self.recv, self.from_wire = os.pipe()
        for fd in (self.to_wire, self.send, self.recv, self.from_wire):
            self.addCleanup(os.close, fd)

    def with_peer(self, actions):
        requests, errors = [], []

        def peer():
            try:
                with os.fdopen(os.dup(self.recv), "rb") as source:
                    for action in actions:
                        request = json.loads(source.readline())
                        requests.append(request)
                        response = {key: request[key] for key in ("schema", "role", "tick", "request_id")}
                        response.update(type="action", action=action)
                        if action == "mismatched":
                            response["tick"] += 1
                        os.write(self.send, json.dumps(response).encode() + b"\n")
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=peer, daemon=True)
        thread.start()
        return thread, requests, errors

    def test_actual_pipe_and_abstention_without_native_metadata(self):
        thread, requests, errors = self.with_peer([DRIVE, None])
        with PolicyWire("car", self.to_wire, self.from_wire, 1) as wire:
            with self.assertRaisesRegex(ValueError, "assigned role"):
                make_carla_wire_callback(wire, "walker", plan=make_plan())
            callback = make_carla_wire_callback(wire, "car", plan=make_plan())
            self.assertEqual(callback(scoped()), DRIVE)
            self.assertEqual(callback(scoped(1)), BRAKE)
            self.assertEqual(callback.abstentions, 1)
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        self.assertEqual([req["tick"] for req in requests], [0, 1])
        self.assertEqual(requests[0]["ego"]["x"], -8)
        self.assertEqual(requests[0]["nearby"][0]["y"], -6)
        self.assertEqual(requests[0]["road"]["center_y"], 0)
        self.assertNotIn("native_frame", requests[0])
        serialized = json.dumps(requests)
        for field in ("PRIVATE", "carla_actor_id", "4321"):
            self.assertNotIn(field, serialized)

    def test_malformed_and_timeout_abort_without_neutral(self):
        thread, _, errors = self.with_peer(["mismatched"])
        with PolicyWire("car", self.to_wire, self.from_wire, 1) as wire:
            callback = make_carla_wire_callback(wire, "car", plan=make_plan())
            with self.assertRaises(PolicyWireError):
                callback(scoped())
            self.assertEqual(callback.abstentions, 0)
            with self.assertRaisesRegex(ValueError, "no longer usable"):
                callback(scoped())
        thread.join(1)
        self.assertFalse(thread.is_alive())
        self.assertFalse(errors)
        with PolicyWire("car", self.to_wire, self.from_wire, .03) as wire:
            callback = make_carla_wire_callback(wire, "car", plan=make_plan())
            with self.assertRaises(PolicyWireTimeout):
                callback(scoped())
            self.assertEqual(callback.abstentions, 0)
