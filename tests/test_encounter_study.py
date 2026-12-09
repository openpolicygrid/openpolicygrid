import copy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.encounter import _digest, evaluate_encounter
from opg.encounter_plan import build_encounter_plan
from opg.encounter_study import load_plan, run_encounter_study
from opg.engine import ROAD
from opg.scenario import BACKEND, STEP_SECONDS


def make_trace():
    header = {"type": "manifest", "schema": 1, "step_seconds": STEP_SECONDS,
              "road": ROAD, "backend": BACKEND}
    frames = []
    for tick in (1, 2, 4):
        actors = [
            {"id": "car-private", "role": "car", "x": -4 + tick / 2, "y": 0,
             "yaw": 0, "speed": 1},
            {"id": "walker-private", "role": "walker", "x": 0, "y": -2,
             "yaw": 0, "speed": 0},
        ]
        frames.append({
            "tick": tick, "road": ROAD, "backend": BACKEND, "actors": actors,
            "applied": {a["id"]: {"role": a["role"], "source": "command"} for a in actors},
        })
    return "".join(json.dumps(row) + "\n" for row in (header, *frames)).encode()


class EncounterStudyTest(unittest.TestCase):
    def setUp(self):
        self.raw = make_trace()

    def make_plan(self, role):
        policies = ("yield", "assertive", "gap") if role == "car" else ("gap", "walk", "yield")
        return build_encounter_plan(io.BytesIO(self.raw), at=(2, 4), role=role,
                                    baseline=policies[0], candidate=policies[1], fixed=policies[2],
                                    seed=7, horizon_ticks=20)

    def test_matches_single_encounter_digests_for_both_roles(self):
        for role in ("car", "walker"):
            with self.subTest(role=role):
                plan = self.make_plan(role)
                result = run_encounter_study(io.BytesIO(self.raw), plan)
                self.assertEqual(result["plan_sha256"], _digest(plan))
                self.assertEqual(result["summary"]["pair_count"], 2)
                self.assertEqual([case["tick"] for case in result["pairs"]], [2, 4])
                self.assertNotIn("-private", json.dumps(result))
                fixed_role = "walker" if role == "car" else "car"
                for case in result["pairs"]:
                    single = evaluate_encounter(
                        io.BytesIO(self.raw), tick=case["tick"], role=role, seed=7, ticks=20,
                        baseline=plan["baseline"], candidate=plan["candidate"],
                        **{fixed_role: plan["fixed"]},
                    )
                    for name in ("scenario_sha256", "comparison_config_sha256",
                                 "comparison_result_sha256"):
                        self.assertEqual(case[name], single[name])
                    self.assertEqual(case["first_intervention_action_difference_tick"],
                                     single["comparison"][f"first_{role}_action_difference_tick"])

    def test_all_cases_and_trace_verified_before_policies(self):
        plan = self.make_plan("car")
        wrong_hash = copy.deepcopy(plan)
        wrong_hash["cases"][1]["scenario_sha256"] = "0" * 64
        with patch("opg.encounter_study.evaluate.compare") as comparator:
            for trace, invalid_plan in (
                (self.raw, wrong_hash),
                (self.raw.replace(b'"tick": 1', b'"tick":  1'), plan),
            ):
                with self.assertRaises(ValueError):
                    run_encounter_study(io.BytesIO(trace), invalid_plan)
            comparator.assert_not_called()

    def test_rejects_duplicate_keys_nonstandard_numbers_and_oversized_plans(self):
        for raw in (b'{"role":"car","role":"walker"}', b'{"seed":NaN}', b" " * 65_537):
            with self.subTest(length=len(raw)), self.assertRaises(ValueError):
                load_plan(io.BytesIO(raw))

    def test_cli_is_deterministic_and_keeps_stdout_empty_on_failure(self):
        plan = self.make_plan("walker")
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            trace.write_bytes(self.raw)
            manifest = Path(directory) / "plan.json"
            manifest.write_text(json.dumps(plan), encoding="utf-8")
            command = [sys.executable, "-m", "opg.encounter_study", str(trace), str(manifest)]
            result = subprocess.check_output(command)
            self.assertEqual(result, subprocess.check_output(command))
            self.assertEqual(json.loads(result)["schema"], "opg.encounter-study.v1")
            plan["trace_sha256"] = "0" * 64
            manifest.write_text(json.dumps(plan), encoding="utf-8")
            failed = subprocess.run(command, capture_output=True, check=False)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, b"")


if __name__ == "__main__":
    unittest.main()
