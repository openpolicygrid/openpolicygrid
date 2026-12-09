import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from opg.carla_plan import (accepted_plan_digests, compile_plan, legacy_plan_digest,
                            load_plan, plan_digest, validate_plan)


def config_fixture():
    return {
        "map": "TestTown",
        "road": {"crossing_x": 0, "center_y": 0, "crossing_half_width": 2, "half_width": 4},
        "car": {"blueprint": "vehicle.demo.car", "location": {"x": -15, "y": -1, "z": 1}},
        "walker": {"blueprint": "walker.pedestrian.0001",
                   "location": {"x": 0, "y": -8, "z": 1}, "yaw": 90},
    }


def make_plan(config=None, **kwargs):
    values = {"car_goal_x": 10, "walker_goal_y": 8, "ticks": 12, "timeout": 2}
    return compile_plan(config_fixture() if config is None else config, **(values | kwargs))


class CarlaPlanTest(unittest.TestCase):
    def test_canonical_bound_plan_and_copy(self):
        config = config_fixture()
        first = make_plan(config)
        serialized = json.dumps(first, indent=2)
        self.assertEqual(first, load_plan(io.BytesIO(serialized.encode())))
        self.assertEqual(plan_digest(first), plan_digest(validate_plan(first)))
        self.assertEqual(first["adapter_config"]["car"]["yaw"], 0.0)
        self.assertEqual(first["step_seconds"], 0.05)
        config["road"]["crossing_x"] = 10
        self.assertEqual(first["adapter_config"]["road"]["crossing_x"], 0.0)

    def test_rejects_ambiguous_or_outside_contract(self):
        for options in ({"car_goal_x": 2}, {"walker_goal_y": 4}, {"ticks": True},
                        {"ticks": 2001}, {"timeout": 0}, {"timeout": 121},
                        {"car_goal_x": float("inf")}, {"walker_goal_y": float("nan")}):
            with self.subTest(options=options), self.assertRaises(ValueError):
                make_plan(**options)
        with self.assertRaises(ValueError):
            make_plan({"schema": "opg.crosswalk.v1"})
        plan = make_plan()
        plan["step_seconds"] = 0.1
        with self.assertRaises(ValueError):
            validate_plan(plan)
        for data in (b'{"schema":1,"schema":2}', b'{"schema":NaN}', b" " * 32769):
            with self.assertRaises(ValueError):
                load_plan(io.BytesIO(data))

    def test_yaw_is_canonicalized_modulo_360_for_digest(self):
        # Fix round 7 (D-5): equivalent yaws must digest identically.
        base = make_plan()
        for yaw in (360, 360.0, -0.0, 720):
            with self.subTest(yaw=yaw):
                config = config_fixture()
                config["car"]["yaw"] = yaw
                self.assertEqual(plan_digest(make_plan(config)), plan_digest(base))
                self.assertEqual(make_plan(config)["adapter_config"]["car"]["yaw"], 0.0)
        config = config_fixture()
        config["car"]["yaw"] = 720.5
        other = config_fixture()
        other["car"]["yaw"] = 0.5
        self.assertEqual(plan_digest(make_plan(config)), plan_digest(make_plan(other)))
        config = config_fixture()
        config["walker"]["yaw"] = 450
        self.assertEqual(make_plan(config)["adapter_config"]["walker"]["yaw"], 90.0)
        config = config_fixture()
        config["walker"]["yaw"] = -90
        self.assertEqual(make_plan(config)["adapter_config"]["walker"]["yaw"], 270.0)
        config = config_fixture()
        config["car"]["yaw"] = -10
        self.assertEqual(make_plan(config)["adapter_config"]["car"]["yaw"], 350.0)

    def test_yaw_decimal_equivalents_and_wrap_idempotence(self):
        # Fix round 8 (Sol r8 defect 7): float modulo made 360.1
        # differ from 0.1 and -1e-20 normalize to 360.0.
        digests = {}
        for yaw in (0.1, 360.1, 720.1):
            config = config_fixture()
            config["car"]["yaw"] = yaw
            plan = make_plan(config)
            digests[yaw] = plan_digest(plan)
            self.assertEqual(plan["adapter_config"]["car"]["yaw"], 0.1)
        self.assertEqual(len(set(digests.values())), 1)
        for yaw in (-1e-20, 360.0, -360.0, 359.9999999999999):
            config = config_fixture()
            config["car"]["yaw"] = yaw
            plan = make_plan(config)
            self.assertEqual(plan["adapter_config"]["car"]["yaw"], 0.0)
            self.assertEqual(plan_digest(plan), plan_digest(make_plan()))
            # Idempotent: revalidating the canonical plan is stable.
            self.assertEqual(validate_plan(plan), plan)

    def test_legacy_v1_digest_preserved_for_stored_yaw(self):
        # Fix round 8 (Sol r8 defect 8): a stored v1 plan with
        # verbatim yaw -10.0 keeps its pre-canonicalization
        # digest as an accepted binding.
        config = config_fixture()
        config["car"]["yaw"] = -10.0
        plan = make_plan(config)
        self.assertEqual(plan["adapter_config"]["car"]["yaw"], 350.0)
        stored = json.loads(json.dumps(plan))
        stored["adapter_config"]["car"]["yaw"] = -10.0
        legacy = legacy_plan_digest(stored)
        self.assertNotEqual(legacy, plan_digest(stored))
        self.assertEqual(accepted_plan_digests(stored),
                         {plan_digest(stored), legacy})
        # The legacy digest is exactly the old verbatim-yaw hash.
        old_form = json.loads(json.dumps(plan))
        old_form["adapter_config"]["car"]["yaw"] = -10.0
        expected = __import__("hashlib").sha256(json.dumps(
            old_form, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        self.assertEqual(legacy, expected)

    def test_blueprint_length_limit_matches_preflight(self):
        # Fix round 8 (Sol r8 defect 10): 161-char blueprint
        # rejected by both validators.
        config = config_fixture()
        config["car"]["blueprint"] = "vehicle." + "x" * 153
        self.assertEqual(len(config["car"]["blueprint"]), 161)
        with self.assertRaises(ValueError):
            make_plan(config)

    def test_cli_compiles_without_echoing_input_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp, "private-placement.json")
            path.write_text(json.dumps(config_fixture()))
            cmd = [sys.executable, "-m", "opg.carla_plan", str(path),
                   "--car-goal-x", "10", "--walker-goal-y", "8", "--ticks", "12"]
            ok = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertNotIn(str(path), ok.stdout)
            self.assertEqual(json.loads(ok.stdout), make_plan(timeout=30))
            bad = subprocess.run(cmd + ["--timeout", "NaN"], capture_output=True, text=True)
            self.assertNotEqual(bad.returncode, 0)
            self.assertEqual(bad.stdout, "")


if __name__ == "__main__":
    unittest.main()
