import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.encounter import _digest
from opg.encounter_plan import SPEC_SCHEMA, build_encounter_plan
from opg.encounter_study import SPEC_STUDY_SCHEMA, run_encounter_study
from opg.policy_spec import SPEC_VERSION, spec_digest

from test_encounter_study import make_trace


def spec(threshold=-4, role="walker"):
    if role == "walker":
        field = "walker.y"
        action = {"dx": 0, "dy": 1, "speed": 1.4}
        fallback = {"dx": 0, "dy": 0, "speed": 0}
    else:
        field = "car.x"
        action = {"steer": 0, "throttle": 1, "brake": 0}
        fallback = {"steer": 0, "throttle": 0, "brake": 1}
    return {"schema": SPEC_VERSION, "role": role,
            "rules": [{"when": [{"field": field, "op": "ge", "value": threshold}],
                       "action": action}], "fallback": fallback}


class EncounterSpecStudyTest(unittest.TestCase):
    def plan(self, rules, role="walker"):
        return build_encounter_plan(
            io.BytesIO(make_trace()), at=(2, 4), role=role, candidate_spec=rules,
            baseline="stopped", fixed="yield" if role == "walker" else "gap",
            horizon_ticks=20,
        )

    def study(self, plan):
        return run_encounter_study(io.BytesIO(make_trace()), plan)

    def test_declarative_candidates_in_both_roles(self):
        for role in ("car", "walker"):
            with self.subTest(role=role):
                rules = spec(role=role)
                plan = self.plan(rules, role)
                higher_gate = self.plan(spec(20, role), role)
                self.assertEqual(plan["schema"], SPEC_SCHEMA)
                self.assertEqual(plan["candidate_spec"]["sha256"], spec_digest(rules))
                self.assertEqual(plan["candidate_spec"]["sha256"], _digest(plan["candidate_spec"]["spec"]))
                self.assertIs(type(plan["candidate_spec"]["spec"]["rules"][0]["when"][0]["value"]), float)
                self.assertEqual(plan["candidate"], "rules-v1:" + spec_digest(rules))
                study, changed = self.study(plan), self.study(higher_gate)
                self.assertEqual(study["schema"], SPEC_STUDY_SCHEMA)
                self.assertEqual(study["plan_sha256"], _digest(plan))
                self.assertNotEqual(plan["candidate"], higher_gate["candidate"])
                self.assertEqual(study["summary"]["pair_count"], 2)
                for left, right in zip(study["pairs"], changed["pairs"]):
                    self.assertNotEqual(left["comparison_config_sha256"], right["comparison_config_sha256"])
                    self.assertNotEqual(left["comparison_result_sha256"], right["comparison_result_sha256"])
                    self.assertNotEqual(left["candidate"], right["candidate"])
                    self.assertEqual(left["first_intervention_action_difference_tick"], 1)
                    self.assertIsNone(right["first_intervention_action_difference_tick"])

    def test_bad_specs_or_identity_fail_before_any_policy_runs(self):
        plan = self.plan(spec())
        with patch("opg.encounter_study.evaluate.compare_walkers") as compare:
            for mutate in (
                lambda p: p["candidate_spec"]["spec"]["rules"][0]["when"][0].update(value=-3),
                lambda p: p["candidate_spec"].update(version="future"),
                lambda p: p.update(candidate="walk"),
                lambda p: p["cases"][-1].update(scenario_sha256="0" * 64),
            ):
                bad = copy.deepcopy(plan)
                mutate(bad)
                with self.assertRaises(ValueError):
                    self.study(bad)
            compare.assert_not_called()
        with self.assertRaisesRegex(ValueError, "role"):
            self.plan(spec(role="car"))

    def test_cli_embeds_canonical_spec_and_does_not_need_original_file(self):
        with tempfile.TemporaryDirectory() as directory:
            folder = Path(directory)
            trace = folder / "trace.jsonl"
            plan_path = folder / "plan.json"
            original = folder / "private-rule-filename.json"
            trace.write_bytes(make_trace())
            original.write_text(json.dumps(spec()), encoding="utf-8")
            command = [
                sys.executable, "-m", "opg.encounter_plan", str(trace), "--at", "2,4",
                "--role", "walker", "--baseline", "stopped", "--fixed", "yield",
                "--candidate-spec", str(original), "--ticks", "20",
            ]
            first = subprocess.check_output(command)
            original.write_text(json.dumps(spec(-4.0), indent=8, sort_keys=True), encoding="utf-8")
            self.assertEqual(first, subprocess.check_output(command))
            self.assertNotIn(original.name.encode(), first)
            self.assertNotEqual(subprocess.run(command + ["--candidate", "walk"],
                                               capture_output=True).returncode, 0)
            original.unlink()
            plan_path.write_bytes(first)
            report = subprocess.check_output([sys.executable, "-m", "opg.encounter_study",
                                              str(trace), str(plan_path)])
            self.assertEqual(json.loads(report)["schema"], SPEC_STUDY_SCHEMA)


if __name__ == "__main__":
    unittest.main()
