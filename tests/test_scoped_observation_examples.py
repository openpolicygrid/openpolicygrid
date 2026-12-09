"""Exercise the documented v1 role examples and their scope boundaries."""

import io
import json
import os
from pathlib import Path
import re
import unittest

from opg.engine import ToyEngine
from opg.live_start import SCHEMA as LIVE_START_SCHEMA
from opg.policy_input import VECTOR_ORDER, observation_vector
from opg.policy_wire import MAX_WIRE_INT, PolicyWire, PolicyWireError, _request
from opg.server import Room, handlers


DOC = Path(__file__).resolve().parents[1] / "docs" / "contracts" / "observability.md"
AT_RADIUS = {
    "car": {"x": -15, "y": -2, "yaw": 0.1, "speed": 2},
    "walker": {"x": 7, "y": -2, "yaw": 1.5, "speed": 0.75},
}
ZERO_POSE = {"x": 0, "y": 0, "yaw": 0, "speed": 0}


class ScopedObservationExamplesTest(unittest.TestCase):
    def room_observations(self, poses, *, paired_start=True):
        engine = ToyEngine(live_start={"schema": LIVE_START_SCHEMA, **poses})
        room = Room(engine, io.StringIO(), clock=lambda: 100.0, paired_start=paired_start)
        seats = {role: room.join(role, "policy") for role in poses}
        handler_type = handlers(room)
        # Exercise the real observation route without starting an HTTP socket.
        handler = object.__new__(handler_type)
        handler.command = "GET"
        observations = {}
        for role, seat in seats.items():
            handler.headers = {"Authorization": f"Bearer {seat['token']}"}
            with room.lock:
                status, observation = handler.route("/observation", {})
            self.assertEqual(status, 200)
            if paired_start:
                self.assertEqual(observation["ego"]["id"], seat["actor"])
                for peer in observation["nearby"]:
                    self.assertNotIn("id", peer)
            observations[role] = observation
        return observations

    def test_public_examples_match_both_roles_at_exactly_22_metres(self):
        examples = [json.loads(block) for block in re.findall(
            r"^```json\n(.*?)^```$", DOC.read_text(encoding="utf-8"), re.M | re.S
        )]
        self.assertEqual([example["role"] for example in examples], ["car", "walker"])
        observations = self.room_observations(AT_RADIUS)
        expected_vectors = {
            "car": (-15, -2, 0.1, 2, 7, -2, 1.5, 0.75, 1),
            "walker": (7, -2, 1.5, 0.75, -15, -2, 0.1, 2, 1),
        }
        for example in examples:
            role = example["role"]
            with self.subTest(role=role):
                request = _request(role, 1, observations[role])
                self.assertEqual(request, example)
                self.assertEqual(len(request["nearby"]), 1)
                self.assertEqual(observation_vector(example), expected_vectors[role])

    def test_peer_just_outside_planar_radius_has_zero_fill_and_mask(self):
        poses = {**AT_RADIUS, "walker": {**AT_RADIUS["walker"], "y": -1.5}}
        for role, observation in self.room_observations(poses).items():
            with self.subTest(role=role):
                self.assertEqual(observation["nearby"], [])
                request = _request(role, 1, observation)
                self.assertEqual(observation_vector(request)[4:], (0,) * 5)

    def test_equal_zero_poses_are_distinguished_from_missing_peer_by_mask(self):
        self.assertEqual(VECTOR_ORDER, (
            "ego.x", "ego.y", "ego.yaw", "ego.speed",
            "peer.x", "peer.y", "peer.yaw", "peer.speed", "peer.visible",
        ))
        observations = self.room_observations(dict.fromkeys(AT_RADIUS, ZERO_POSE))
        for role, observation in observations.items():
            with self.subTest(role=role):
                request = _request(role, 1, observation)
                self.assertEqual(len(request["nearby"]), 1)
                peer, = request["nearby"]
                self.assertNotEqual(peer["role"], role)
                self.assertEqual(observation_vector(request), (0,) * 8 + (1,))
                self.assertEqual(observation_vector({**request, "nearby": []}), (0,) * 9)

    def test_invalid_pose_field_is_rejected_before_policy_use(self):
        for role, observation in self.room_observations(AT_RADIUS).items():
            request = _request(role, 1, observation)
            for value in (True, float("nan"), float("inf"), MAX_WIRE_INT + 1):
                with self.subTest(role=role, speed=value):
                    ego = {**request["ego"], "speed": value}
                    with self.assertRaises(PolicyWireError):
                        _request(role, 1, {**observation, "ego": ego})
                    with self.assertRaises(ValueError):
                        observation_vector({**request, "ego": ego})

    def test_policy_requests_allow_only_scoped_fields(self):
        for role, observation in self.room_observations(AT_RADIUS).items():
            with self.subTest(role=role):
                raw = {
                    **observation,
                    "nearby": [{**observation["nearby"][0], "id": "peer-id"}],
                    "road": {**observation["road"], "hidden_goal": 12},
                    "native_frame": 43,
                    "observation_receipt": "private-receipt",
                    "token": "private-token",
                    "world": {"actors": [observation["ego"]]},
                    "goals": {"walker_y": 5},
                    "rgb": [[255, 0, 0]],
                    "schematic": "spectator-frame",
                }
                self.assertEqual(_request(role, 1, raw), _request(role, 1, observation))

    def test_missing_ego_is_a_room_response_without_a_policy_request(self):
        for role, observation in self.room_observations(AT_RADIUS, paired_start=False).items():
            with self.subTest(role=role):
                self.assertEqual(observation, {"tick": 0, "ego": None, "nearby": []})
                with self.assertRaises(PolicyWireError):
                    _request(role, 1, observation)

    @unittest.skipUnless(os.name == "posix", "wire uses POSIX pipes")
    def test_missing_ego_with_valid_road_writes_no_policy_request_bytes(self):
        to_wire, send = os.pipe()
        recv, from_wire = os.pipe()
        for fd in (to_wire, send, recv, from_wire):
            self.addCleanup(os.close, fd)
        observation = {
            "tick": 1,
            "ego": None,
            "nearby": [],
            "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6},
        }
        with PolicyWire("car", to_wire, from_wire, timeout=1) as bridge:
            with self.assertRaises(PolicyWireError):
                bridge.decide(observation)
        os.set_blocking(recv, False)
        with self.assertRaises(BlockingIOError):
            os.read(recv, 1)


if __name__ == "__main__":
    unittest.main()
