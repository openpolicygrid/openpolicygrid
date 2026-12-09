import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.evaluate import LocalPolicy, compare, compare_walkers
from opg.scenario import Scenario

ROOT = Path(__file__).resolve().parents[1]


class SymmetricBenchmarkTest(unittest.TestCase):
    def test_same_car_reacts_later_to_changed_walker(self):
        scenario = Scenario.seeded(7)
        trial = compare_walkers(scenario)
        self.assertEqual(trial, compare_walkers(scenario))
        self.assertEqual(trial["first_walker_action_difference_tick"], 1)
        self.assertEqual(trial["baseline"]["scenario"], trial["candidate"]["scenario"])
        self.assertEqual(trial["baseline"]["policies"], {"car": "yield", "walker": "gap"})
        self.assertEqual(trial["candidate"]["policies"], {"car": "yield", "walker": "walk"})
        witness = trial["car_response"]
        self.assertEqual(witness["action_tick"], 135)
        self.assertEqual(witness["observation_tick"], 134)
        self.assertTrue(witness["after_walker_divergence"])
        self.assertTrue(witness["walker_observations_differ"])
        self.assertNotEqual(witness["baseline_walker_observation"], witness["candidate_walker_observation"])
        self.assertNotEqual(witness["baseline_car_action"], witness["candidate_car_action"])

    def test_identical_walkers_and_nonreactive_car_do_not_produce_witness(self):
        scenario = Scenario.seeded(7)
        identical = compare_walkers(scenario, "gap", "gap")
        self.assertIsNone(identical["first_walker_action_difference_tick"])
        self.assertIsNone(identical["car_response"])
        fixed = compare_walkers(scenario, car="assertive")
        self.assertEqual(fixed["first_walker_action_difference_tick"], 1)
        self.assertIsNone(fixed["car_response"])

    def test_fresh_contexts_and_no_witness_for_same_tick_mismatch(self):
        car_contexts, walker_contexts = [], []

        def car_factory(context):
            car_contexts.append(context)
            # Intentionally violates reproducibility via external state.
            throttle = 1.0 if len(car_contexts) == 1 else 0.0
            return lambda obs: {"steer": 0.0, "throttle": throttle, "brake": 0.0}

        def walker_factory(context):
            walker_contexts.append(context)
            return lambda obs: {"dx": 0.0, "dy": 0.0, "speed": 0.0}

        trial = compare_walkers(Scenario.seeded(7, horizon_ticks=10),
                                LocalPolicy("test.wait", walker_factory), "walk",
                                LocalPolicy("test.car", car_factory))
        self.assertEqual(trial["first_walker_action_difference_tick"], 1)
        self.assertIsNone(trial["car_response"])
        self.assertEqual(len(car_contexts), 2)
        self.assertEqual(car_contexts[0], car_contexts[1])
        self.assertIsNot(car_contexts[0], car_contexts[1])
        self.assertEqual(len(walker_contexts), 1)
        self.assertEqual(car_contexts[0].role, "car")
        self.assertEqual(walker_contexts[0].role, "walker")
        self.assertNotEqual(car_contexts[0].seed, walker_contexts[0].seed)

    def test_cli_both_roles_and_role_specific_options(self):
        scenario = Scenario.seeded(7)
        with tempfile.TemporaryDirectory() as path:
            manifest = Path(path) / "scenario.json"
            manifest.write_text(json.dumps(scenario.manifest()), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.evaluate", "compare", str(manifest)]
            walker = subprocess.check_output(
                cmd + ["--role", "walker", "--baseline", "gap", "--candidate", "walk", "--car", "yield"],
                cwd=ROOT,
            )
            self.assertEqual(json.loads(walker), compare_walkers(scenario))
            car = subprocess.check_output(cmd + ["--baseline", "yield", "--walker", "gap"], cwd=ROOT)
            self.assertEqual(json.loads(car), compare(scenario))
            for flags in (["--role", "walker", "--baseline", "assertive"], ["--role", "car", "--candidate", "walk"],
                          ["--role", "walker", "--walker", "gap"], ["--role", "car", "--car", "yield"]):
                failure = subprocess.run(cmd + flags, cwd=ROOT, capture_output=True, text=True)
                self.assertEqual(failure.returncode, 2)
                self.assertIn("error:", failure.stderr)


if __name__ == "__main__":
    unittest.main()
