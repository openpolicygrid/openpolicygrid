import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, build_plan, plan_digest
from opg.policy_suite import build_suite, summarize_suite, validate_suite
from opg.scenario import Scenario


class Policy:
    timeout = 1

    def __init__(self, action):
        self.action = action

    def decide(self, observation):
        return self.action


def fixture(seed):
    scenario = Scenario.seeded(seed, 10)
    plan = build_plan("car", scenario, fixed="gap", baseline_label="stop", candidate_label="move")
    actions = {"baseline": None, "candidate": {"steer": 0, "throttle": 1, "brake": 0}}
    arms = [{"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan), "arm": arm, "label": plan["arms"][arm],
             "steps": scenario.horizon_ticks, "status": "complete",
             "result": run_policy_offline("car", scenario, Policy(action), fixed="gap")}
            for arm, action in actions.items()]
    return plan, arms


class PolicySuiteTests(unittest.TestCase):
    def setUp(self):
        self.bindings = [fixture(3), fixture(8)]
        self.plans = [plan for plan, _ in self.bindings]
        self.suite = build_suite(self.plans)

    def test_matched_suite_order_and_outputs(self):
        self.assertEqual(self.suite, build_suite(self.plans[::-1]))
        reports = summarize_suite(self.suite, self.bindings)
        self.assertEqual(reports, summarize_suite(self.suite, self.bindings[::-1]))
        self.assertEqual(reports["status"], "complete")
        self.assertEqual(reports["complete_cases"], 2)
        for row in reports["cases"]:
            self.assertGreater(row["comparison"]["candidate_minus_baseline"]["progress"]["car"]
                               ["axis_progress_fraction"], 0)

    def test_missing_binding_or_arm_withholds_all_scores(self):
        first, (plan, arms) = self.bindings
        for bindings, expected in [([first], ["baseline", "candidate"]), ([first, (plan, arms[:1])], ["candidate"])]:
            result = summarize_suite(self.suite, bindings)
            self.assertEqual(result["complete_cases"], 1)
            self.assertEqual(result["status"], "incomplete")
            self.assertEqual(next(row for row in result["cases"] if row["status"] == "incomplete")["missing_arms"], expected)
            self.assertNotIn("candidate_minus_baseline", json.dumps(result))

    def test_wrong_or_duplicate_case_and_settings_rejected(self):
        plan, arms = self.bindings[0]
        other, other_arms = self.bindings[1]
        for bindings in [((plan, arms), (plan, arms)), ((plan, other_arms), (other, arms)),
                         ((plan, [arms[0], arms[0]]),)]:
            with self.assertRaises(ValueError):
                summarize_suite(self.suite, bindings)
        with self.assertRaises(ValueError):
            build_suite([plan, plan])
        mismatched = {**other, "fixed_opposite_policy": "walk"}
        with self.assertRaises(ValueError):
            build_suite([plan, mismatched])
        invalid = copy.deepcopy(self.suite)
        invalid["cases"][1]["seed"] += 1
        with self.assertRaises(ValueError):
            validate_suite(invalid)

    def test_cli_verified_and_incomplete_paths(self):
        with tempfile.TemporaryDirectory() as temp:
            directory = Path(temp)
            paths = []
            for i, (plan, arms) in enumerate(self.bindings):
                group = []
                for j, value in enumerate((plan, *arms)):
                    path = directory / f"private-{i}-{j}.json"
                    path.write_text(json.dumps(value))
                    group.append(str(path))
                paths.append(group)
            module = [sys.executable, "-m", "opg.policy_suite"]
            built = subprocess.run([*module, "build", paths[0][0], paths[1][0]], capture_output=True, text=True)
            self.assertEqual(built.returncode, 0, built.stderr)
            self.assertNotIn("private-", built.stdout)
            suite = directory / "suite.json"
            suite.write_text(built.stdout)
            command = [*module, "summarize", str(suite), "--case", *paths[0], "--case"]
            completed = subprocess.run([*command, *paths[1]], capture_output=True, text=True)
            self.assertEqual(completed.returncode, 0, completed.stdout)
            self.assertNotIn("private-", completed.stdout)
            partial = subprocess.run([*command, *paths[1][:-1]], capture_output=True, text=True)
            self.assertEqual(partial.returncode, 1, partial.stdout)
            invalid = subprocess.run([*command, paths[1][0], paths[0][1]], capture_output=True, text=True)
            self.assertEqual(invalid.returncode, 2, invalid.stdout)
            self.assertEqual(json.loads(invalid.stdout)["status"], "invalid")
