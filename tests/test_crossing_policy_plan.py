import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.crossing_case import crossing_case
from opg.crossing_policy_plan import (
    MAX_PLAN_BYTES,
    load_crossing_policy_plan,
    make_crossing_policy_plan,
    validate_crossing_policy_plan,
)
from opg.live_rule_adapter import compile_live_rule
from opg.policy_spec import SPEC_VERSION, spec_digest


EXAMPLE = Path(__file__).resolve().parents[1] / "examples" / "crossing_reactive_car.json"
BASELINE = {
    "schema": SPEC_VERSION, "role": "car", "rules": [],
    "fallback": {"steer": 0, "throttle": 0.65, "brake": 0},
}


def design_hash(plan):
    key_ordered = json.dumps({key: val for key, val in plan.items() if key != "plan_sha256"},
                             sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(key_ordered.encode("ascii")).hexdigest()


class CrossingPolicyPlanTests(unittest.TestCase):
    def setUp(self):
        self.reactive = json.loads(EXAMPLE.read_bytes())
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.file = self.directory / "plan.json"

    def test_plan_binds_full_design_and_copies_source_data(self):
        baseline, reactive = copy.deepcopy(BASELINE), copy.deepcopy(self.reactive)
        plan = make_crossing_policy_plan(42, baseline, reactive)
        self.assertEqual(plan["case"], crossing_case(42))
        self.assertEqual(plan["walker"], {"design": "constant-forward-walker-v1",
                                         "constant_action": {"dx": 0, "dy": 1, "speed": 1.4}})
        self.assertEqual(plan["variants"]["baseline"]["spec_sha256"], spec_digest(baseline))
        self.assertEqual(plan["variants"]["candidate"]["spec_sha256"], spec_digest(reactive))
        self.assertEqual(plan["plan_sha256"], design_hash(plan))
        baseline["fallback"]["throttle"] = 1.
        reactive["rules"].clear()
        with patch("os.open", side_effect=AssertionError("validation must not open any paths")):
            canonical = validate_crossing_policy_plan(plan)
        self.assertEqual(canonical, plan)
        self.assertIsNot(canonical["variants"]["candidate"]["spec"], plan["variants"]["candidate"]["spec"])

    def test_specs_are_distinct_bounded_live_car_policies(self):
        different_spelling = copy.deepcopy(BASELINE)
        different_spelling["fallback"]["steer"] = -0.0
        with self.assertRaisesRegex(ValueError, "distinct normalized"):
            make_crossing_policy_plan(0, BASELINE, different_spelling)
        no_live_goal = copy.deepcopy(self.reactive)
        no_live_goal["rules"][0]["when"][0]["field"] = "car_goal_x"
        with self.assertRaisesRegex(ValueError, "unavailable"):
            make_crossing_policy_plan(0, BASELINE, no_live_goal)
        wrong_role = {"schema": SPEC_VERSION, "role": "walker", "rules": [],
                      "fallback": {"dx": 0, "dy": 1, "speed": 1}}
        with self.assertRaisesRegex(ValueError, "role"):
            make_crossing_policy_plan(0, BASELINE, wrong_role)
        with self.assertRaisesRegex(ValueError, "seed"):
            make_crossing_policy_plan(True, BASELINE, self.reactive)
        with self.assertRaisesRegex(ValueError, "Wrong fields"):
            make_crossing_policy_plan(0, BASELINE, {**self.reactive, "executable": "not-a-spec"})

    def test_modified_fixed_design_cannot_be_rehashed_to_match(self):
        original = make_crossing_policy_plan(0, BASELINE, self.reactive)
        for target, field, value in (
            ("walker", "constant_action", {"dx": False, "dy": 1, "speed": 1.4}),
            ("walker", "constant_action", {"dx": 0, "dy": 1, "speed": 2.}),
            ("case", "horizon_ticks", 89),
            ("case", "live_start_sha256", "0" * 64),
        ):
            with self.subTest(target=target, field=field, value=value):
                plan = copy.deepcopy(original)
                plan[target][field] = value
                plan["plan_sha256"] = design_hash(plan)
                with self.assertRaisesRegex(ValueError, "canonical"):
                    validate_crossing_policy_plan(plan)
        plan = copy.deepcopy(original)
        plan["variants"]["baseline"]["spec_sha256"] = "0" * 64
        plan["plan_sha256"] = design_hash(plan)
        with self.assertRaisesRegex(ValueError, "canonical"):
            validate_crossing_policy_plan(plan)
        for plan in ({**original, "plan_sha256": "x"}, {**original, "source": "/tmp/spec.json"}):
            with self.assertRaises(ValueError):
                validate_crossing_policy_plan(plan)

    def test_loader_rejects_duplicate_nonstandard_oversize_or_deep_json(self):
        plan = make_crossing_policy_plan(0, BASELINE, self.reactive)
        good = json.dumps(plan)
        self.file.write_text(good)
        self.assertEqual(load_crossing_policy_plan(self.file), plan)
        for raw in (good[:-1] + ', "schema": "opg.crossing-policy-plan.v1"}',
                    '{"case": NaN}', "[" * 2000 + "]" * 2000):
            self.file.write_text(raw)
            with self.assertRaisesRegex(ValueError, "Malformed"):
                load_crossing_policy_plan(self.file)
        self.file.write_bytes(b" " * (MAX_PLAN_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "size limit"):
            load_crossing_policy_plan(self.file)

    def test_example_uses_live_observation_to_change_action(self):
        case = crossing_case(0)
        rule = compile_live_rule(self.reactive, "car")
        ego = {"role": "car", **case["live_start"]["car"]}
        nearby = {"role": "walker", **case["live_start"]["walker"]}
        startup = rule({"tick": 0, "ego": ego, "nearby": [nearby]})
        brake = rule({"tick": 25, "ego": ego, "nearby": [{**nearby, "y": -2.0}]})
        release = rule({"tick": 75, "ego": ego, "nearby": [{**nearby, "y": 0.0}]})
        self.assertGreater(startup["throttle"], 0)
        self.assertEqual(brake["brake"], 1)
        self.assertEqual(release, startup)

    def test_cli_publishes_once_and_loaded_plan_does_not_need_sources(self):
        baseline = self.directory / "baseline.json"
        candidate = self.directory / "candidate.json"
        baseline.write_text(json.dumps(BASELINE))
        candidate.write_bytes(EXAMPLE.read_bytes())
        command = [sys.executable, "-m", "opg.crossing_policy_plan", "--seed", "7",
                   "--baseline", str(baseline), "--candidate", str(candidate), str(self.file)]

        def run(args=command):
            return subprocess.run(args, text=True, capture_output=True, check=False, timeout=5)

        first = run()
        self.assertEqual(first.returncode, 0, first.stderr)
        data = self.file.read_bytes()
        self.assertNotEqual(run().returncode, 0)
        self.assertEqual(self.file.read_bytes(), data)
        missing_seed = command[:3] + command[5:-1] + [str(self.directory / "bad.json")]
        self.assertNotEqual(run(missing_seed).returncode, 0)
        self.assertFalse((self.directory / "bad.json").exists())
        baseline.unlink()
        candidate.unlink()
        self.assertEqual(load_crossing_policy_plan(self.file), make_crossing_policy_plan(7, BASELINE, self.reactive))
        self.assertNotIn(str(baseline).encode(), data)
        self.assertNotIn(str(candidate).encode(), data)


if __name__ == "__main__":
    unittest.main()
