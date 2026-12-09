import unittest

from opg.policy_input import example_observation
from opg.policy_raster import CENTER, RASTER_SCHEMA, SIZE, rasterize


def request(role, offset=None):
    value = example_observation(role)
    if offset is not None:
        dx, dy = offset
        ego = value["ego"]
        value["nearby"] = [{
            "role": "walker" if role == "car" else "car",
            "x": ego["x"] + dx,
            "y": ego["y"] + dy,
            "yaw": 0,
            "speed": 0,
        }]
    return value


class PolicyRasterTest(unittest.TestCase):
    def test_world_aligned_axes_and_role_planes(self):
        observation = request("walker", (2, -3))
        observation["ego"]["yaw"] = 1.57
        result = rasterize(observation)
        self.assertEqual(result["schema"], RASTER_SCHEMA)
        self.assertEqual(result["peer_state"], "marked")
        self.assertEqual((result["role"], result["tick"], result["size"]), ("walker", 0, 33))
        self.assertEqual(result["planes"]["walker"][CENTER][CENTER], 1)
        self.assertEqual(result["planes"]["car"][CENTER - 3][CENTER + 2], 1)
        for plane in result["planes"].values():
            self.assertEqual((len(plane), {len(row) for row in plane}), (SIZE, {SIZE}))
            self.assertEqual(sum(map(sum, plane)), 1)
        self.assertEqual(result, rasterize(observation))

    def test_ties_overlap_and_clip_are_explicit(self):
        ties = rasterize(request("walker", (-0.5, 0.5)))
        self.assertEqual(ties["planes"]["car"][CENTER + 1][CENTER], 1)
        overlap = rasterize(request("car", (0, 0)))
        self.assertTrue(all(plane[CENTER][CENTER] == 1 for plane in overlap["planes"].values()))
        edge = rasterize(request("walker", (-16.5, 0)))
        self.assertEqual(edge["planes"]["car"][CENTER][0], 1)
        outside = rasterize(request("walker", (16.5, 0)))
        self.assertEqual(outside["peer_state"], "outside")
        self.assertEqual(sum(map(sum, outside["planes"]["car"])), 0)
        absent = rasterize(request("walker"))
        self.assertEqual(absent["peer_state"], "absent")
        self.assertEqual(absent["planes"], outside["planes"])

    def test_rejects_nonprojected_observation(self):
        observation = request("car")
        observation["ego"]["id"] = "private-id"
        with self.assertRaises(ValueError):
            rasterize(observation)
        observation = request("car", (1, 2))
        observation["nearby"][0]["speed"] = float("nan")
        with self.assertRaises(ValueError):
            rasterize(observation)
