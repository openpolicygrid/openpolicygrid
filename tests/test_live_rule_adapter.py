import unittest

from opg.evaluate import Observation, PolicyContext
from opg.live_rule_adapter import compile_live_rule
from opg.policy_spec import SPEC_VERSION, compile_spec
from opg.scenario import Pose
from opg.server import FALLBACK


CAR_GO = {"steer": 0, "throttle": 1, "brake": 0}
CAR_SLOW = {"steer": 0, "throttle": .3, "brake": 0}
WALK = {"dx": 0, "dy": 1, "speed": 1}


def obs(tick, role="car", peer=None):
    return {"tick": tick,
            "ego": {"role": role, "x": 1, "y": 2, "yaw": 0, "speed": 0},
            "nearby": [] if peer is None else [peer]}


def spec(role, field, action, fallback):
    return {"schema": SPEC_VERSION, "role": role,
            "rules": [{"when": [{"field": field, "op": "lt", "value": 2}],
                       "action": action}], "fallback": fallback}


class LiveRuleTests(unittest.TestCase):
    def test_relative_tick_preserves_gaps_and_matches_offline(self):
        table = spec("car", "tick", CAR_GO, CAR_SLOW)
        adapter = compile_live_rule(table, "car")
        offline = compile_spec(table, "car")
        self.assertEqual(adapter.policy_id, offline.name)
        actor = offline.factory(PolicyContext("car", 0))
        pose = Pose(1, 2, 0, 0)
        for room_tick, relative_tick in [(200, 0), (203, 3)]:
            self.assertEqual(adapter(obs(room_tick)),
                             actor(Observation(relative_tick, pose, pose, 35, 15)))
        self.assertEqual(adapter.first_room_tick, 200)
        self.assertEqual(adapter.last_room_tick, 203)
        self.assertEqual(adapter.neutral_missing_count, 0)

    def test_stops_if_counterpart_missing_even_after_visible(self):
        table = spec("walker", "car.speed", WALK, {"dx": 0, "dy": -1, "speed": 1})
        adapter = compile_live_rule(table, "walker")
        peer = {"role": "car", "x": 1, "y": 2, "yaw": 0, "speed": 0}
        self.assertEqual(adapter(obs(8, "walker")), FALLBACK["walker"])
        self.assertEqual(adapter(obs(9, "walker", peer)), WALK)
        self.assertEqual(adapter(obs(10, "walker")), FALLBACK["walker"])
        self.assertEqual(adapter.neutral_missing_count, 2)

    def test_any_counterpart_dependency_requires_visible_counterpart(self):
        table = spec("car", "car.x", CAR_GO, CAR_SLOW)
        table["rules"].append(spec("car", "walker.x", CAR_GO, CAR_SLOW)["rules"][0])
        adapter = compile_live_rule(table, "car")
        self.assertEqual(adapter(obs(8)), FALLBACK["car"])

    def test_unavailable_goal_fields_rejected_before_join(self):
        with self.assertRaisesRegex(ValueError, "Goal fields"):
            compile_live_rule(spec("car", "car_goal_x", CAR_GO, CAR_SLOW), "car")

    def test_invalid_ready_observation_does_not_change_counters(self):
        adapter = compile_live_rule(spec("car", "tick", CAR_GO, CAR_SLOW), "car")
        adapter(obs(5))
        peer = {"role": "walker", "x": 1, "y": 2, "yaw": 0, "speed": 0}
        for bad in (obs(4), obs(True), obs(6, "walker"), obs(6, peer={**peer, "yaw": float("inf")}),
                    {**obs(6), "ego": None}, {**obs(6), "nearby": [peer, peer]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                adapter(bad)
        self.assertEqual(adapter.last_room_tick, 5)
