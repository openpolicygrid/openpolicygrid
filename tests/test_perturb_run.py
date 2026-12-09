import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.decision_fit import FEATURE_SCHEMA, SCHEMA as FIT_SCHEMA
from opg.engine import ToyEngine
from opg.perturb_plan import build_perturb_plan
from opg.perturb_run import _rollout, run_perturbations
from opg.policy_input import VECTOR_ORDER
from opg.server import FALLBACK, Room


class PerturbRunTests(unittest.TestCase):
    def setUp(self):
        traced = io.StringIO()
        room = Room(ToyEngine(), traced, clock=lambda: 1.0)
        owners = [room.join(role, "policy") for role in ("car", "walker")]
        for role, owner in zip(("car", "walker"), owners, strict=True):
            room.command(owner["actor"], {"tick": 1, "action": FALLBACK[role]})
        room.advance()
        status, self.ticket = room.capture_ticket()
        self.assertEqual(status, 200)
        self.raw = traced.getvalue().encode()
        self.private = [owner[key] for owner in owners for key in ("actor", "token")]
        self.stop = {"steer": 0.0, "throttle": 0.0, "brake": 1.0}
        self.drive = {"steer": 0.0, "throttle": 0.65, "brake": 0.0}
        self.fit = {
            "schema": FIT_SCHEMA, "role": "car", "split_sha256": "a" * 64,
            "feature_schema": FEATURE_SCHEMA, "training_counts": {"recordings": 1, "rows": 3},
            "constant_action": self.stop,
            "stump": {"feature_index": VECTOR_ORDER.index("peer.y"), "threshold": -5.9,
                      "le_action": self.stop, "gt_action": self.drive},
        }
        self.plan = build_perturb_plan(io.BytesIO(self.raw), self.ticket,
                                       offsets=[("walker.y", 25), ("walker.y", -25)], ticks=12)

    def test_real_capture_changed_and_legitimate_null(self):
        with patch("opg.perturb_run._rollout", wraps=_rollout) as rollout:
            report = run_perturbations(io.BytesIO(self.raw), self.ticket, self.plan,
                                       self.fit, fixed="stopped")
        self.assertEqual(rollout.call_count, 3)
        self.assertEqual(report["capture_tick"], 1)
        self.assertEqual(report["baseline"]["first_applied_action"], self.stop)
        variants = {variant["delta_cm"]: variant for variant in report["variants"]}
        changed, null = variants[25], variants[-25]
        self.assertEqual(changed["first_applied_action"], self.drive)
        self.assertEqual(changed["first_different_applied_action_tick"], 1)
        self.assertEqual(changed["response"], "first_action_changed")
        self.assertEqual(null["first_applied_action"], self.stop)
        self.assertIsNone(null["first_different_applied_action_tick"])
        self.assertEqual(null["response"], "none_within_horizon")
        self.assertEqual(null["compared_through_tick"], 12)
        self.assertEqual(null["goals"]["walker"]["censored_at_tick"], 12)
        self.assertIsNone(null["goals"]["walker"]["first_goal_tick"])
        self.assertFalse(null["joint_goal_reached"])

    def test_later_closed_loop_divergence_is_not_first_action_change(self):
        fit = copy.deepcopy(self.fit)
        fit["stump"]["threshold"] = -5.65
        report = run_perturbations(io.BytesIO(self.raw), self.ticket, self.plan,
                                   fit, fixed="walk")
        shifted = next(variant for variant in report["variants"] if variant["delta_cm"] == 25)
        self.assertEqual(shifted["first_applied_action"], report["baseline"]["first_applied_action"])
        self.assertEqual(shifted["first_different_applied_action_tick"], 3)
        self.assertEqual(shifted["response"], "later_closed_loop_divergence")

    def test_bad_design_rejected_before_any_rollout(self):
        bad_plan = copy.deepcopy(self.plan)
        bad_plan["variants"][1]["scenario_sha256"] = "0" * 64
        with patch("opg.perturb_run.run") as engine:
            for raw, plan in ((self.raw, bad_plan), (b" " + self.raw, self.plan)):
                with self.assertRaises(ValueError):
                    run_perturbations(io.BytesIO(raw), self.ticket, plan, self.fit, fixed="stopped")
            engine.assert_not_called()

    def test_cli_constant_arm(self):
        with tempfile.TemporaryDirectory() as dirname:
            folder = Path(dirname)
            paths = [folder / key for key in ("capture", "ticket", "plan", "fit")]
            payloads = [self.raw, *(json.dumps(value).encode() for value in
                                    (self.ticket, self.plan, self.fit))]
            for path, payload in zip(paths, payloads, strict=True):
                path.write_bytes(payload)
            args = [sys.executable, "-m", "opg.perturb_run", *paths,
                    "--fixed", "stopped", "--arm", "constant"]
            raw = subprocess.check_output(args, text=True)
            output = json.loads(raw)
            self.assertEqual(output["arm"], "constant")
            self.assertEqual({item["response"] for item in output["variants"]},
                             {"none_within_horizon"})
            for private in (*self.private, *map(str, paths)):
                self.assertNotIn(json.dumps(private), raw)
