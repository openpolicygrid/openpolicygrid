import copy
import json
import subprocess
import sys
import unittest

from opg.client import CAR_ACTION, WALKER_ACTION
from opg.policy_input import example_observation, observation_vector, policy_input_contract
from opg.policy_wire import MAX_LINE_BYTES, MAX_WIRE_INT, SCHEMA, _request


class PolicyInputTest(unittest.TestCase):
    def test_contract_matches_projected_wire_shapes_and_action_bounds(self):
        for role, bounds in (("car", CAR_ACTION), ("walker", WALKER_ACTION)):
            contract = policy_input_contract(role)
            example = example_observation(role)
            self.assertEqual(contract["wire_schema"], SCHEMA)
            self.assertEqual(contract["frame"]["maximum_bytes_including_newline"], MAX_LINE_BYTES)
            self.assertEqual(set(contract["observation"]["exact_fields"]), set(example))
            self.assertEqual(set(contract["observation"]["exact_fields"]["ego"]["exact_fields"]),
                             set(example["ego"]))
            actions = contract["action_reply"]["exact_fields"]["action"]["exact_fields"]
            self.assertEqual({k: (a["minimum"], a["maximum"]) for k, a in actions.items()}, bounds)

    def test_visible_and_missing_peers_remain_distinct_and_projected(self):
        raw = example_observation("walker")
        self.assertEqual(observation_vector(raw), (0, -6, 0, 0, 0, 0, 0, 0, 0))
        raw["nearby"] = [{"role": "car", "x": 0, "y": 0, "yaw": 0, "speed": 0, "id": "private"}]
        raw["ego"]["id"] = "private"
        raw["road"].update(center_y=1, secret="private")
        raw["token"] = "private"
        projected = _request("walker", 1, raw)
        self.assertNotIn("private", json.dumps(projected))
        self.assertEqual(observation_vector(projected), (0, -6, 0, 0, 0, 0, 0, 0, 1))
        with self.assertRaises(ValueError):
            observation_vector(raw)

    def test_invalid_numbers_schema_role_and_sequence_are_rejected(self):
        for invalid in (float("nan"), float("inf"), True, MAX_WIRE_INT + 1):
            example = example_observation("car")
            example["ego"]["speed"] = invalid
            with self.assertRaises(ValueError):
                observation_vector(example)
        for key, invalid in (("schema", "other"), ("request_id", 0), ("role", "other"),
                             ("tick", True)):
            example = copy.deepcopy(example_observation("car"))
            example[key] = invalid
            with self.assertRaises(ValueError):
                observation_vector(example)

    def test_cli_returns_example_json(self):
        result = json.loads(subprocess.check_output(
            [sys.executable, "-m", "opg.policy_input", "walker", "--example"]))
        self.assertEqual(result["vector"], list(observation_vector(result["observation"])))
        self.assertEqual(len(result["vector_order"]), 9)


if __name__ == "__main__":
    unittest.main()
