from copy import deepcopy
import unittest

from opg.carla_observation import PROJECTION_SCHEMA, project_carla_observation
from opg.policy_wire import _request
from test_carla_plan import config_fixture, make_plan


class CarlaObservationTest(unittest.TestCase):
    def setUp(self):
        config = config_fixture()
        config["road"].update(crossing_x=100, center_y=-20)
        config["car"]["location"].update(x=85, y=-21)
        config["walker"]["location"].update(x=100, y=-28)
        self.plan = make_plan(config, car_goal_x=110, walker_goal_y=-12)
        self.observation = {
            "role": "car", "tick": 2, "native_frame": 91,
            "ego": dict(role="car", x=88.5, y=-21, yaw=0.1, speed=3, id="private"),
            "nearby": [dict(role="walker", x=99, y=-24, yaw=1.4, speed=0, id="peer")],
            "road": self.plan["adapter_config"]["road"] | {"private": "side data"},
            "map_path": "/private",
        }

    def test_relative_coordinates_and_wire_compatibility(self):
        old = deepcopy(self.observation)
        result = project_carla_observation(self.observation, plan=self.plan)
        self.assertEqual(PROJECTION_SCHEMA, "opg.carla-observation-projection.v1")
        self.assertEqual(result, {
            "role": "car", "tick": 2, "native_frame": 91,
            "ego": dict(role="car", x=-11.5, y=-1, yaw=0.1, speed=3),
            "nearby": [dict(role="walker", x=-1, y=-4, yaw=1.4, speed=0)],
            "road": dict(crossing_x=0, center_y=0, crossing_half_width=2, half_width=4),
        })
        self.assertNotIn("native_frame", _request("car", 1, result))
        self.assertEqual(self.observation, old)

    def test_absence_and_exact_scope_boundary(self):
        obs = deepcopy(self.observation)
        obs["nearby"] = []
        self.assertEqual(project_carla_observation(obs, plan=self.plan)["nearby"], [])
        obs["nearby"] = [dict(role="walker", x=110.5, y=-21, yaw=0, speed=0)]
        self.assertEqual(project_carla_observation(obs, plan=self.plan)["nearby"][0]["x"], 10.5)
        obs["nearby"][0]["x"] += 0.001
        with self.assertRaisesRegex(ValueError, "radius"):
            project_carla_observation(obs, plan=self.plan)

    def test_rejects_mismatches_and_invalid_numbers(self):
        obs = self.observation
        for patch in (
            {"role": "unknown"}, {"tick": False}, {"tick": 12}, {"native_frame": -1},
            {"native_frame": True}, {"nearby": obs["nearby"] * 2},
            {"ego": obs["ego"] | {"x": float("nan")}},
            {"ego": obs["ego"] | {"speed": -1}},
            {"ego": obs["ego"] | {"role": "walker"}},
            {"road": obs["road"] | {"crossing_x": 101}},
            {"road": obs["road"] | {"center_y": -19}},
            {"road": obs["road"] | {"half_width": 5}},
        ):
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                project_carla_observation(obs | patch, plan=self.plan)


if __name__ == "__main__":
    unittest.main()
