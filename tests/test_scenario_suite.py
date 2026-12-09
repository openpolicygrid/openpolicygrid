import copy
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.evaluate import compare, compare_walkers
from opg.scenario import Scenario
from opg.scenario_suite import MANIFEST_SCHEMA, REPORT_SCHEMA, example_suite, run_suite


ROOT = Path(__file__).resolve().parents[1]
CLI = [sys.executable, "-m", "opg.scenario_suite"]
CASES = ["early-pedestrian", "late-pedestrian", "close-ambiguous", "occupied-approach"]


class ScenarioSuiteTest(unittest.TestCase):
    def test_examples_are_concrete_variations_not_seed_samples(self):
        manifest = example_suite()
        self.assertEqual(manifest["schema"], MANIFEST_SCHEMA)
        self.assertEqual([item["case_id"] for item in manifest["cases"]], CASES)
        scenes = [Scenario.from_manifest(item["scenario"]) for item in manifest["cases"]]
        self.assertEqual({scene.seed for scene in scenes}, {0})
        self.assertEqual(len({(scene.car, scene.walker) for scene in scenes}), len(CASES))
        self.assertEqual({scene.horizon_ticks for scene in scenes}, {400})
        self.assertLess(scenes[0].car.x, scenes[1].car.x)
        self.assertLess(scenes[1].walker.y, scenes[0].walker.y)
        self.assertGreater(scenes[2].car.x, scenes[1].car.x)

    def test_paired_results_and_no_witness_cases_are_retained(self):
        for role, fixed, comparator in (
            ("car", "walker", compare), ("walker", "car", compare_walkers),
        ):
            with self.subTest(role=role):
                manifest = example_suite(role=role)
                report = run_suite(manifest)
                self.assertEqual(report["schema"], REPORT_SCHEMA)
                self.assertEqual(report["physics_contact"], "unavailable")
                self.assertEqual(report["manifest"], manifest)
                self.assertEqual(report["summary"]["case_count"], 4)
                self.assertEqual([pair["case_id"] for pair in report["pairs"]], CASES)
                self.assertEqual(report["summary"]["cases_with_reaction_witness"],
                                 1 if role == "car" else 2)
                for entry, pair in zip(manifest["cases"], report["pairs"]):
                    with self.subTest(case_id=entry["case_id"]):
                        expected = comparator(Scenario.from_manifest(entry["scenario"]))
                        self.assertEqual(pair["baseline_metrics"], expected["baseline"]["metrics"])
                        self.assertEqual(pair["candidate_metrics"], expected["candidate"]["metrics"])
                        self.assertEqual(pair["candidate_minus_baseline"],
                                         expected["candidate_minus_baseline"])
                        changed = pair["first_intervention_action_difference_tick"]
                        self.assertEqual(changed, expected[f"first_{role}_action_difference_tick"])
                        if pair["reaction_witness"] is not None:
                            self.assertEqual(pair["reaction_witness"], expected[f"{fixed}_response"])
                            self.assertGreater(pair["reaction_witness"]["action_tick"], changed)
                            self.assertTrue(pair["reaction_witness"][f"{role}_observations_differ"])
                self.assertTrue(any(pair["reaction_witness"] is None for pair in report["pairs"]))
        car = run_suite(example_suite())
        self.assertEqual(car["pairs"][-1]["baseline_metrics"]["approximate_overlap_episodes"], 0)
        self.assertEqual(car["pairs"][-1]["candidate_metrics"]["approximate_overlap_episodes"], 1)
        identical = run_suite(example_suite(role="walker", baseline="gap", candidate="gap"))
        self.assertEqual(identical["summary"]["cases_with_changed_command"], 0)
        self.assertEqual(identical["summary"]["cases_with_reaction_witness"], 0)

    def test_manifest_design_validation(self):
        for mutation, error in (
            (lambda m: m["design"].update(baseline_policy="walk"), "baseline_policy must be a car policy"),
            (lambda m: m["design"].update(candidate_policy=None), "design must predeclare"),
            (lambda m: m["design"].update(fixed_role="car"), "design must predeclare"),
            (lambda m: m["cases"][0].update(case_id="../escape"), "kebab-case case_id"),
            (lambda m: m["cases"][1].update(case_id=CASES[0]), "duplicate case_id"),
            (lambda m: m["cases"][0]["scenario"].update(unrecognized=1), "scenario must contain exactly"),
            (lambda m: m["cases"][0]["scenario"]["initial"]["walker"].update(x=6), "crosswalk corridor"),
            (lambda m: m["cases"][0]["scenario"].update(source={"kind": "kinematic_trace_state", "tick": 1}),
             "not an imported trace"),
        ):
            with self.subTest(error=error):
                manifest = example_suite()
                mutation(manifest)
                with self.assertRaisesRegex(ValueError, error):
                    run_suite(manifest)

        manifest = example_suite()
        duplicate_scene = copy.deepcopy(manifest["cases"][0]["scenario"])
        duplicate_scene.update(seed=7, horizon_ticks=25)
        manifest["cases"][1]["scenario"] = duplicate_scene
        with self.assertRaisesRegex(ValueError, "repeats a start pose"):
            run_suite(manifest)

    def test_cli_json_is_reproducible_and_predeclared(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "suite.json"
            for role in ("car", "walker"):
                with self.subTest(role=role):
                    path.write_bytes(subprocess.check_output(CLI+["example", "--role", role], cwd=ROOT))
                    saved = json.loads(path.read_bytes())
                    first = subprocess.check_output(CLI+["run", str(path)], cwd=ROOT)
                    path.write_text(json.dumps(saved, separators=(",", ":")), encoding="utf-8")
                    self.assertEqual(first, subprocess.check_output(CLI+["run", str(path)], cwd=ROOT))
                    report = json.loads(first)
                    digest = hashlib.sha256(json.dumps(saved, sort_keys=True, ensure_ascii=True,
                        separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()
                    self.assertEqual(report["manifest_sha256"], digest)
                    self.assertEqual(report["manifest"]["design"]["intervention_role"], role)
                    checked = subprocess.run(CLI+["run", str(path), "--role", role],
                                             cwd=ROOT, capture_output=True, text=True)
                    self.assertEqual(checked.returncode, 2)
                    self.assertIn("unrecognized arguments", checked.stderr)

            path.write_text('{"schema":"first","schema":"second"}', encoding="utf-8")
            duplicate = subprocess.run(CLI+["run", str(path)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(duplicate.returncode, 2)
            self.assertIn("duplicate JSON keys", duplicate.stderr)

        wrong_role = subprocess.run(CLI+["example", "--role", "walker", "--walker", "gap"],
                                    cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(wrong_role.returncode, 2)
        self.assertIn("--walker fixes", wrong_role.stderr)


if __name__ == "__main__":
    unittest.main()
