import copy
from io import BytesIO
import json
from pathlib import Path
import unittest

from opg.evaluate import Observation, PolicyContext, run
from opg.policy_spec import MAX_SPEC_BYTES, compile_spec, load_spec, spec_digest
from opg.scenario import Pose, Scenario

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"


class PolicySpecTest(unittest.TestCase):
    def load_example(self, role):
        with (EXAMPLES / f"{role}_rule_policy.json").open("rb") as source:
            return load_spec(source)

    def test_content_addressed_fresh_instances_and_first_match(self):
        spec = self.load_example("walker")
        policy = compile_spec(spec, "walker")
        self.assertEqual(policy.name, f"rules-v1:{spec_digest(spec)}")
        first = policy.factory(PolicyContext("walker", 1))
        second = policy.factory(PolicyContext("walker", 2))
        self.assertIsNot(first, second)
        obs = Observation(0, Pose(-6, -1.8, 0, 0), Pose(0, 5, 0, 0), 10, 5)
        action = first(obs)
        self.assertEqual(action, {"dx": 0, "dy": 0, "speed": 0})
        action["speed"] = 123
        self.assertEqual(second(obs)["speed"], 0)

    def test_canonical_digest_and_behavior_for_both_roles(self):
        for role in ("car", "walker"):
            with self.subTest(role=role):
                spec = self.load_example(role)
                altered = copy.deepcopy(spec)
                k = altered["rules"][0]["when"][0]
                k["value"] = int(k["value"])
                raw = json.dumps(altered, indent=4, sort_keys=False).encode()
                self.assertEqual(spec_digest(load_spec(BytesIO(raw))), spec_digest(spec))
                k["value"] += 1
                self.assertNotEqual(spec_digest(altered), spec_digest(spec))
                policy = compile_spec(spec, role)
                args = {"car_policy" if role == "car" else "walker_policy": policy}
                scenario = Scenario.seeded(9, 30)
                result = run(scenario, **args)
                self.assertEqual(result["policies"][role]["name"], policy.name)
                self.assertEqual(result, run(scenario, **args))

    def test_strict_fields_action_role_and_caps(self):
        spec = self.load_example("car")
        for edit in (
            lambda s: s.update(filename="never-loaded"),
            lambda s: s["rules"][0]["when"][0].update(field="car.__class__"),
            lambda s: s["rules"][0]["when"][0].update(op="exec"),
            lambda s: s["rules"][0]["when"][0].update(value=float("inf")),
            lambda s: s["rules"][0]["when"][0].update(value=True),
            lambda s: s["fallback"].update(throttle=1.01),
            lambda s: s["fallback"].update(brake=False),
            lambda s: s["rules"][0].update(when=[]),
            lambda s: s["rules"][0]["when"].append(s["rules"][0]["when"][0]),
            lambda s: s.update(rules=s["rules"] * 17),
        ):
            bad = copy.deepcopy(spec)
            edit(bad)
            with self.assertRaises(ValueError):
                compile_spec(bad, "car")
        with self.assertRaises(ValueError):
            compile_spec(spec, "walker")

    def test_invalid_json_is_rejected(self):
        for raw in (b'{"role":"car","role":"walker"}', b"NaN", b"\xff", b" " * (MAX_SPEC_BYTES+1)):
            with self.subTest(length=len(raw)), self.assertRaises(ValueError):
                load_spec(BytesIO(raw))
