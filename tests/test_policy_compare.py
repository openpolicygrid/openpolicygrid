import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.evaluate import RUNNER_VERSION
from opg.policy_compare import compare_arms
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, PLAN_SCHEMA, plan_digest, scenario_digest
from opg.policy_wire import SCHEMA as WIRE_SCHEMA
from opg.scenario import Scenario


class _Policy:
    timeout = 1

    def __init__(self, action):
        self.action = action

    def decide(self, observation):
        return self.action


class PolicyCompareTests(unittest.TestCase):
    def setUp(self):
        self.scenario = Scenario.seeded(1, 10)
        self.plan = {
            "schema": PLAN_SCHEMA, "scenario_sha256": scenario_digest(self.scenario),
            "seed": 1, "horizon_ticks": 10, "role": "car", "fixed_opposite_policy": "gap",
            "wire_schema": WIRE_SCHEMA, "runner": RUNNER_VERSION,
            "arms": {"baseline": "stop", "candidate": "move"},
        }
        self.baseline = self.run_arm("baseline", None)
        self.candidate = self.run_arm("candidate", {"steer": 0, "throttle": 1, "brake": 0})

    def run_arm(self, name, action):
        return {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(self.plan),
                "arm": name, "label": self.plan["arms"][name], "steps": 10, "status": "complete",
                "result": run_policy_offline("car", self.scenario, _Policy(action), fixed="gap")}

    def test_completed_comparison_is_order_invariant(self):
        report = compare_arms(self.plan, self.candidate, self.baseline)
        self.assertEqual(report, compare_arms(self.plan, self.baseline, self.candidate))
        self.assertEqual(report["status"], "complete")
        diffs = report["candidate_minus_baseline"]
        self.assertGreater(diffs["progress"]["car"]["axis_progress_fraction"], 0)
        self.assertIsNone(diffs["progress"]["car"]["completion_time_s"])
        self.assertEqual(diffs["abstentions"], -10)
        self.assertEqual(report["controller_identity"], "operator_declaration_only")

    def test_missing_never_scored(self):
        for arms, missing in (((), ["baseline", "candidate"]), ((self.baseline,), ["candidate"])):
            report = compare_arms(self.plan, *arms)
            self.assertEqual(report["status"], "incomplete")
            self.assertEqual(report["missing_arms"], missing)
            self.assertNotIn("candidate_minus_baseline", report)
            self.assertNotIn("arms", report)

    def test_duplicates_and_tampering_fail(self):
        with self.assertRaises(ValueError):
            compare_arms(self.plan, self.baseline, self.baseline)
        failures = [
            lambda arm: arm.update(label="someone-else"),
            lambda arm: arm.update(steps=9),
            lambda arm: arm["result"]["outcome"].update(scenario=Scenario.seeded(2, 10).manifest()),
            lambda arm: arm["result"].update(fixed_opposite_policy="walk"),
            lambda arm: arm["result"]["outcome"]["metrics"].update(approximate_overlap_episodes=True),
        ]
        for tamper in failures:
            arm = copy.deepcopy(self.candidate)
            tamper(arm)
            with self.assertRaises(ValueError):
                compare_arms(self.plan, self.baseline, arm)

    def test_cli_no_paths_and_strict_json(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            plan, base, candidate = (root / f"private-{n}.json" for n in ("plan", "candidate-file", "baseline-file"))
            for path, value in ((plan, self.plan), (base, self.baseline), (candidate, self.candidate)):
                path.write_text(json.dumps(value))
            command = [sys.executable, "-m", "opg.policy_compare", str(plan), str(base)]
            good = subprocess.run([*command, str(candidate)], capture_output=True, text=True)
            self.assertEqual(good.returncode, 0, good.stderr)
            self.assertNotIn("private-", good.stdout)
            incomplete = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(incomplete.returncode, 1)
            self.assertEqual(json.loads(incomplete.stdout)["missing_arms"], ["candidate"])
            candidate.write_text('{"schema":"a","schema":"b"}')
            invalid = subprocess.run([*command, str(candidate)], capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 2)
            self.assertEqual(json.loads(invalid.stdout)["status"], "invalid")
