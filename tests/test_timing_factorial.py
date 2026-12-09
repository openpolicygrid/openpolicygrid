import json
import subprocess
import sys
import unittest
from unittest.mock import patch

from opg import evaluate
from opg.encounter import _digest
from opg.scenario import Scenario
from opg.study import METRICS
from opg.timing_factorial import ARMS, SCHEMA, timing_factorial


class TimingFactorialTest(unittest.TestCase):
    def test_arms_and_contrasts_match_independent_runs(self):
        kwargs = dict(role="walker", observation_ticks=3, actuation_ticks=2,
                      horizon_ticks=250)
        result = timing_factorial((1, 4), **kwargs)
        self.assertEqual(result, timing_factorial((1, 4), **kwargs))
        self.assertEqual(result["design_sha256"], _digest(result["design"]))
        self.assertEqual(result["physics_contact"], "unavailable")
        for pair in result["pairs"]:
            s = Scenario.seeded(pair["seed"], 250)
            self.assertEqual(pair["scenario_sha256"], _digest(s.manifest()))
            for arm, (obs, act) in zip(ARMS, ((0, 0), (3, 0), (0, 2), (3, 2)), strict=True):
                expected = evaluate.run(s, delay=evaluate.TimingDelay("walker", obs, act))
                self.assertEqual(pair["arms"][arm]["result_sha256"], _digest(expected))
            for metric in METRICS:
                n, o, a, b = (pair["arms"][arm]["metrics"][metric] for arm in ARMS)
                effects = pair["effects"]
                self.assertAlmostEqual(effects["observation_only_minus_neither"][metric], o - n)
                self.assertAlmostEqual(effects["actuation_only_minus_neither"][metric], a - n)
                self.assertAlmostEqual(effects["both_minus_neither"][metric], b - n)
                self.assertAlmostEqual(effects["interaction"][metric], b - o - a + n)
        for contrast, metrics in result["summary"]["mean_effects"].items():
            for metric, actual in metrics.items():
                self.assertAlmostEqual(actual, sum(p["effects"][contrast][metric]
                                                   for p in result["pairs"]) / 2)

    def test_invalid_design_does_not_run_policies(self):
        base = dict(role="car", observation_ticks=1, actuation_ticks=2, horizon_ticks=500)
        invalid = (
            ([], {}), ([1, 1], {}), ([True], {}), ([2**32], {}), (range(33), {}),
            ([1], {"observation_ticks": 0}), ([1], {"actuation_ticks": 0}),
            ([1], {"actuation_ticks": 21}), ([1], {"observation_ticks": True}),
            ([1], {"role": "none"}), ([1], {"walker": "invalid"}),
            ([1], {"horizon_ticks": True}), (range(32), {"horizon_ticks": 1200}),
        )
        with patch("opg.timing_factorial.evaluate.run") as run:
            for seeds, overrides in invalid:
                with self.subTest(seeds=seeds, options=overrides), self.assertRaises(ValueError):
                    timing_factorial(seeds, **(base | overrides))
            run.assert_not_called()

    def test_cli(self):
        command = [sys.executable, "-m", "opg.timing_factorial", "--seeds", "7",
                   "--role", "car", "--observation-ticks", "2", "--actuation-ticks", "1"]
        output = json.loads(subprocess.check_output(command))
        self.assertEqual(output["schema"], SCHEMA)
        self.assertEqual(set(output["pairs"][0]["arms"]), set(ARMS))
        failed = subprocess.run(command[:-1] + ["0"], capture_output=True, text=True)
        self.assertNotEqual(failed.returncode, 0)
        self.assertEqual(failed.stdout, "")


if __name__ == "__main__":
    unittest.main()
