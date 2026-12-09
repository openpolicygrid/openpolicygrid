import copy
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from opg.decision_fit import fit_decisions
from opg.decision_probes import probe_decisions
from opg.decision_split import build_split
from opg.decision_support import diagnose_support
from opg.scenario import Scenario
from test_decision_split import sample


class DecisionSupportTests(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.train = self.root / "private-train.json"
        holdout = self.root / "private-holdout.json"
        self.train.write_text(json.dumps(sample("a")), encoding="utf-8")
        holdout.write_text(json.dumps(sample("b")), encoding="utf-8")
        self.split = build_split([self.train], [holdout])
        self.fit = fit_decisions(self.split, [self.train])
        holdout.unlink()  # Nothing in this diagnostic is permitted to reopen it.
        self.probe = probe_decisions(self.fit, Scenario.seeded(37, 3), extended_ticks=5)

    def test_fresh_probes_count_range_and_cells_separately(self):
        out = diagnose_support(self.split, self.fit, self.probe, [self.train])
        self.assertEqual(out["training_support"]["recordings"][0]["feature_min"], -2)
        # Training sample has the same threshold leaf, but a fresh probe has a visible peer.
        self.assertEqual(out["cases"][0]["outside_training_feature_range_count"], 3)
        self.assertEqual(out["cases"][0]["first_outside_training_feature_range_tick"], 0)
        self.assertEqual(out["cases"][0]["unseen_training_visibility_leaf_count"], 3)
        self.assertEqual(out["cases"][1]["decision_count"], 5)
        self.assertNotIn("private-", json.dumps(out))

    def test_absence_breaks_low_speed_period_and_rows_are_bound(self):
        probe = copy.deepcopy(self.probe)
        rows = probe["variants"][1]["stump_decisions"]
        for row in rows:
            row["ego_speed"] = 0.05
            row["peer_speed"] = 0.01
        rows[2].update(peer_visible=False, peer_speed=None)
        period = diagnose_support(self.split, self.fit, probe, [self.train])["cases"][1]["mutual_low_speed"]
        self.assertEqual(period, {"both_speeds_reported_count": 4, "decision_count": 4,
                                  "period_count": 2, "longest_period_ticks": 2, "first_tick": 0})
        rows[2]["peer_speed"] = 0
        with self.assertRaisesRegex(ValueError, "unmatched"):
            diagnose_support(self.split, self.fit, probe, [self.train])

    def test_cli_rejects_action_or_fit_mismatch_without_output(self):
        def save(name, data):
            path = self.root / name
            path.write_text(json.dumps(data), encoding="utf-8")
            return str(path)

        probe = copy.deepcopy(self.probe)
        cmd = [sys.executable, "-m", "opg.decision_support", save("split", self.split),
               save("fit", self.fit), save("probe", probe), "--train", str(self.train)]
        good = subprocess.check_output(cmd)
        self.assertEqual(json.loads(good)["schema"], "opg.decision-support.v1")
        probe["variants"][0]["stump_decisions"][0]["action"]["throttle"] = 0.99
        save("probe", probe)
        failed = subprocess.run(cmd, capture_output=True)
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(failed.stdout, b"")
        self.assertNotIn(b"private-", failed.stderr)
