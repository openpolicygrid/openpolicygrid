import json
from pathlib import Path
import subprocess
import sys
import unittest

from opg.evaluate import compare, compare_walkers
from opg.scenario import Scenario
from opg.study import MAX_SEEDS, paired_study


ROOT = Path(__file__).resolve().parents[1]


class PairedStudyTest(unittest.TestCase):
    def test_default_comparators_and_deterministic_input_order(self):
        seeds = [13, 7, 0]
        for role, compare_one, teammate in (
            ("car", compare, "walker"), ("walker", compare_walkers, "car"),
        ):
            with self.subTest(role=role):
                report = paired_study(iter(seeds), role=role)
                self.assertEqual(report, paired_study(seeds, role=role))
                self.assertEqual(report["design"]["seeds"], seeds)
                self.assertEqual([p["seed"] for p in report["pairs"]], seeds)
                self.assertEqual(report["design"]["fixed_role"], teammate)
                self.assertEqual(report["physics_contact"], "unavailable")
                for seed, pair in zip(seeds, report["pairs"]):
                    scenario = Scenario.seeded(seed)
                    one = compare_one(scenario)
                    self.assertEqual(pair["scenario"], scenario.manifest())
                    self.assertEqual(pair["first_intervention_action_difference_tick"],
                                     one[f"first_{role}_action_difference_tick"])
                    self.assertEqual(pair["reaction_witness"], one[f"{teammate}_response"])
                    for arm in ("baseline", "candidate"):
                        metrics = one[arm]["metrics"]
                        self.assertEqual(pair[arm]["dual_completion"], int(metrics["dual_completion"]))
                        self.assertEqual(pair[arm]["approximate_overlap_episodes"],
                                         metrics["approximate_overlap_episodes"])
                        for r in ("car", "walker"):
                            self.assertEqual(pair[arm][f"{r}_axis_progress_fraction"],
                                             metrics["progress"][r]["axis_progress_fraction"])

    def test_metrics_and_negative_controls(self):
        report = paired_study([7, 0], candidate="stopped")
        for metric in ("dual_completion", "car_axis_progress_fraction", "walker_axis_progress_fraction"):
            summary = report["summary"]["metrics"][metric]
            self.assertEqual(summary, {
                "baseline_mean": 1.0, "candidate_mean": 0.0, "mean_candidate_minus_baseline": -1.0,
                "pairs_with_positive_delta": 0, "pairs_with_negative_delta": 2,
                "pairs_with_zero_delta": 0,
            })
        self.assertEqual(report["summary"]["metrics"]["approximate_overlap_episodes"]["pairs_with_zero_delta"], 2)

        identical = paired_study([7, 0], baseline="gap", candidate="gap", role="walker")
        self.assertEqual(identical["summary"]["reaction"], {
            "pairs_with_changed_command": 0, "pairs_with_witness": 0,
            "witness_rate_over_all_pairs": 0.0,
        })
        open_loop = paired_study([7, 0], role="walker", fixed_policy="assertive")
        self.assertEqual(open_loop["summary"]["reaction"]["pairs_with_changed_command"], 2)
        self.assertEqual(open_loop["summary"]["reaction"]["pairs_with_witness"], 0)

    def test_all_pairs_count_even_without_witness_before_horizon(self):
        report = paired_study([7, 0, 13, 2], role="walker", horizon_ticks=139)
        self.assertEqual(report["summary"]["pair_count"], 4)
        self.assertEqual(report["summary"]["reaction"], {
            "pairs_with_changed_command": 4, "pairs_with_witness": 1,
            "witness_rate_over_all_pairs": 0.25,
        })
        witness = report["pairs"][0]["reaction_witness"]
        self.assertEqual(witness["action_tick"], 135)
        self.assertGreater(witness["action_tick"], report["pairs"][0]["first_intervention_action_difference_tick"])
        self.assertTrue(witness["walker_observations_differ"])
        self.assertEqual(report["summary"]["metrics"]["car_axis_progress_fraction"]["pairs_with_zero_delta"], 3)

    def test_reject_duplicate_invalid_and_wrong_role(self):
        for seeds, options in (
            (None, {}), ([], {}), ([7, 7], {}), ([-1], {}), ([True], {}),
            ([2**32], {}), (range(MAX_SEEDS+1), {}), ([7], {"horizon_ticks": 0}),
            ([7], {"role": "bicycle"}), ([7], {"baseline": "gap"}),
            ([7], {"role": "walker", "fixed_policy": "gap"}),
        ):
            with self.subTest(seeds=seeds, options=options), self.assertRaises(ValueError):
                paired_study(seeds, **options)

    def test_cli_emits_reproducible_standalone_json_and_errors(self):
        base = [sys.executable, "-m", "opg.study"]
        args = ["--seeds", "7", "0", "--role", "walker", "--baseline", "gap",
                "--candidate", "walk", "--car", "yield"]
        first = subprocess.check_output(base+args, cwd=ROOT)
        self.assertEqual(first, subprocess.check_output(base+args, cwd=ROOT))
        parsed = json.loads(first)
        self.assertEqual(parsed["summary"]["pair_count"], 2)
        self.assertEqual(parsed["summary"]["reaction"]["pairs_with_witness"], 2)
        for wrong, error in (
            ([], "--seeds"),
            (["--seeds", "7", "7"], "seeds must be distinct"),
            (["--seeds", "7", "--role", "walker", "--walker", "gap"], "--walker fixes"),
        ):
            got = subprocess.run(base+wrong, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(got.returncode, 2)
            self.assertIn(error, got.stderr)


if __name__ == "__main__":
    unittest.main()
