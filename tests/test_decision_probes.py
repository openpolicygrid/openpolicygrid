import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from opg.decision_fit import _digest
from opg.decision_probes import probe_decisions
from opg.scenario import Scenario


def fixture():
    stop = {"steer": 0., "throttle": 0., "brake": 1.}
    return {"schema": "opg.decision-stump-fit.v1", "role": "car", "split_sha256": "a"*64,
            "feature_schema": "opg.policy-input.v1", "training_counts": {"recordings": 1, "rows": 3},
            "constant_action": stop,
            "stump": {"feature_index": 8, "threshold": .5,
                      "le_action": {"steer": 0., "throttle": .65, "brake": 0.},
                      "gt_action": stop}}


class DecisionProbesTest(unittest.TestCase):
    def test_independent_controls_and_scoped_decisions(self):
        fit = fixture()
        scenario = Scenario.seeded(37, 12)
        report = probe_decisions(fit, scenario, extended_ticks=24, peer_variant="walk",
                                 include_scripted_teacher=True)
        self.assertEqual(report["fit_sha256"], _digest(fit))
        original, extended, peer = report["variants"]
        self.assertEqual((original["name"], extended["name"], peer["name"]),
                         ("original", "extended_horizon", "peer_variant"))
        self.assertEqual(original["scenario_sha256"], peer["scenario_sha256"])
        self.assertNotEqual(original["scenario_sha256"], extended["scenario_sha256"])
        self.assertEqual(extended["fixed_opposite_policy"], original["fixed_opposite_policy"])
        self.assertEqual(peer["fixed_opposite_policy"], "walk")
        self.assertEqual(original["stump_decisions"], extended["stump_decisions"][:12])
        self.assertEqual([row["tick"] for row in extended["stump_decisions"]], list(range(24)))
        first = original["stump_decisions"][0]
        self.assertEqual((first["feature_value"], first["peer_visible"], first["leaf"]), (1, True, "gt"))
        self.assertEqual(original["metrics"]["stump"], original["metrics"]["scripted_teacher"])
        self.assertFalse(original["metrics"]["stump"]["dual_completion"])

    def test_validation_and_cli(self):
        scenario = Scenario.seeded(37, 5)
        with patch("opg.decision_probes.run_policy_offline") as run:
            for kwargs in ({"extended_ticks": 4}, {"extended_ticks": 2001},
                           {"peer_variant": "gap"}, {"peer_variant": "unsupported"}):
                with self.assertRaises(ValueError):
                    probe_decisions(fixture(), scenario, **kwargs)
            run.assert_not_called()
        with TemporaryDirectory() as directory:
            fit_path = Path(directory) / "private-fit.json"
            scenario_path = Path(directory) / "private-scenario.json"
            fit_path.write_text(json.dumps(fixture()))
            scenario_path.write_text(json.dumps(scenario.manifest()))
            command = [sys.executable, "-m", "opg.decision_probes", str(fit_path), str(scenario_path)]
            output = subprocess.check_output(command, text=True)
            self.assertNotIn("private", output)
            self.assertEqual(list(json.loads(output)["variants"][0]["metrics"]), ["constant", "stump"])
            failed = subprocess.run(command + ["--extended-ticks", "5"], capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, b"")


if __name__ == "__main__":
    unittest.main()
