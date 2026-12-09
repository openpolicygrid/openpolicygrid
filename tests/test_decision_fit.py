import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from opg.decision_fit import (feature_for_issued_row, fit_decisions, select_action,
                              split_digest, validate_fit)
from opg.decision_split import build_split
from opg.policy_input import VECTOR_ORDER
from test_decision_split import sample


class DecisionFitTest(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def save(self, filename, data):
        path = self.root / filename
        path.write_text(json.dumps(data), encoding="utf-8")
        return path

    def test_recording_balanced_mean_and_visibility_signal(self):
        left, right = sample("a"), sample("b")
        row = left["rows"][0]
        row["action"]["throttle"] = 0
        for index in (1, 2):
            duplicate = copy.deepcopy(row)
            duplicate["source_observation_tick"] += index
            duplicate["observation"]["tick"] += index
            duplicate["applied_tick"] += index
            left["rows"].append(duplicate)
        peer = {"role": "walker", "x": 0, "y": 0, "yaw": 0, "speed": 0}
        right["rows"][0]["observation"]["nearby"] = [peer]
        right["rows"][0]["action"]["throttle"] = 1
        a, b = self.save("private-a.json", left), self.save("private-b.json", right)
        h = self.save("holdout.json", sample("c"))
        split = build_split([a, b], [h])
        h.unlink()
        fit = fit_decisions(split, [b, a])
        self.assertEqual(fit, fit_decisions(split, [a, b]))
        self.assertEqual(fit["split_sha256"], split_digest(split))
        self.assertEqual(fit["training_counts"], {"recordings": 2, "rows": 4})
        self.assertEqual(fit["constant_action"]["throttle"], 0.5)
        self.assertEqual(fit["stump"]["feature_index"], 8)
        self.assertEqual(select_action(fit, feature_for_issued_row(row), "stump")["throttle"], 0)
        self.assertEqual(select_action(fit, feature_for_issued_row(right["rows"][0]), "stump")["throttle"], 1)
        self.assertNotIn("private-", json.dumps(fit))
        damaged = copy.deepcopy(fit)
        damaged["stump"]["gt_action"]["throttle"] = 2
        with self.assertRaises(ValueError):
            validate_fit(damaged)

    def test_no_signal_degenerates_to_constant_and_cli_checks_binding(self):
        data = sample("a", "walker")
        train = self.save("training.json", data)
        hold = self.save("holdout.json", sample("b", "walker"))
        split = self.save("split.json", build_split([train], [hold]))
        command = [sys.executable, "-m", "opg.decision_fit", str(split), "--train", str(train)]
        artifact = json.loads(subprocess.check_output(command))
        self.assertEqual(artifact["stump"]["le_action"], artifact["constant_action"])
        self.assertEqual(artifact["stump"]["gt_action"], artifact["constant_action"])
        restricted = json.loads(subprocess.check_output(command + ["--feature", "peer.visible"]))
        self.assertEqual(restricted["stump"]["feature_index"], VECTOR_ORDER.index("peer.visible"))
        self.assertEqual(restricted["stump"]["le_action"], restricted["constant_action"])
        self.assertEqual(restricted["stump"]["gt_action"], restricted["constant_action"])
        data["rows"][0]["action"]["speed"] = 2
        self.save("training.json", data)
        failure = subprocess.run(command, capture_output=True)
        self.assertEqual(failure.returncode, 2)
        self.assertEqual(failure.stdout, b"")
        mismatch = subprocess.run(command[:-1] + [str(hold)], capture_output=True)
        self.assertEqual(mismatch.returncode, 2)
        self.assertEqual(mismatch.stdout, b"")

    def test_predeclared_visibility_avoids_teacher_position_shortcut(self):
        absent, visible = sample("a"), sample("b")
        absent["rows"][0]["action"] = {"steer": 0, "throttle": 0.65, "brake": 0}
        seen = visible["rows"][0]
        seen["observation"]["nearby"] = [{"role": "walker", "x": 0, "y": -6,
                                          "yaw": 0, "speed": 0}]
        seen["action"] = {"steer": 0, "throttle": 0, "brake": 1}
        a, b = self.save("a.json", absent), self.save("b.json", visible)
        h = self.save("holdout.json", sample("c"))
        split = build_split([a, b], [h])
        h.unlink()
        unrestricted = fit_decisions(split, [a, b])
        restricted = fit_decisions(split, [b, a], feature_name="peer.visible")
        self.assertEqual(unrestricted["stump"]["feature_index"], VECTOR_ORDER.index("peer.y"))
        self.assertEqual(restricted["stump"]["feature_index"], VECTOR_ORDER.index("peer.visible"))
        self.assertEqual(restricted["constant_action"], unrestricted["constant_action"])
        counterfactual = copy.deepcopy(seen)
        counterfactual["observation"]["nearby"][0]["y"] = -5
        vector = feature_for_issued_row(counterfactual)
        self.assertEqual(select_action(unrestricted, vector, "stump"), absent["rows"][0]["action"])
        self.assertEqual(select_action(restricted, vector, "stump"), seen["action"])
        with self.assertRaisesRegex(ValueError, "Unknown decision feature"):
            fit_decisions(split, [], feature_name="peer.hidden")
