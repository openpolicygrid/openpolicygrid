import io
import json
import subprocess
import sys
import unittest

from opg.live_start import MAX_BYTES, SCHEMA, live_start_digest, load_live_start


class LiveStartTest(unittest.TestCase):
    def setUp(self):
        self.config = {
            "schema": SCHEMA,
            "car": {"x": -10, "y": -1.8, "yaw": -0.0, "speed": 0},
            "walker": {"x": 0, "y": -4.5, "yaw": 1.57, "speed": 0},
        }

    def load(self):
        return load_live_start(io.BytesIO(json.dumps(self.config).encode()))

    def test_numeric_normalization_and_digest(self):
        first = self.load()
        self.assertEqual(json.dumps(first["car"]["yaw"]), "0.0")
        self.config["car"]["x"] = -10.0
        self.config["car"]["yaw"] = 0
        self.assertEqual(first, self.load())
        self.assertEqual(live_start_digest(first), live_start_digest(self.config))
        self.config["car"]["x"] = -9
        self.assertNotEqual(live_start_digest(first), live_start_digest(self.config))

    def test_pose_validates_with_canonical_goals_and_limits(self):
        for role, key, value in (("car", "x", 10), ("walker", "y", 5),
                                 ("walker", "speed", 3), ("car", "yaw", True),
                                 ("car", "speed", float("nan"))):
            with self.subTest(role=role, key=key, value=value):
                old = self.config[role][key]
                self.config[role][key] = value
                with self.assertRaises(ValueError):
                    self.load()
                self.config[role][key] = old

    def test_rejects_duplicates_extras_and_oversize(self):
        for body in (b'{"schema":0,"schema":1}', b'\xff', b" " * (MAX_BYTES + 1)):
            with self.subTest(body=body[:20]), self.assertRaises(ValueError):
                load_live_start(io.BytesIO(body))
        self.config["walker"]["id"] = "not accepted"
        with self.assertRaises(ValueError):
            self.load()

    def test_example_module_prints_valid_distinct_fixture(self):
        raw = subprocess.check_output([sys.executable, "-m", "opg.live_start"])
        example = load_live_start(io.BytesIO(raw))
        self.assertNotEqual(example["car"]["x"], -15)
        self.assertNotEqual(example["walker"]["y"], -6)


if __name__ == "__main__":
    unittest.main()
