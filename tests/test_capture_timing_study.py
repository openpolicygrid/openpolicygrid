import json
import os
from pathlib import Path
import sys
import tempfile
import subprocess
import unittest
from unittest.mock import patch

from opg import capture_timing_study as timing
from opg.capture_timing_design import make_capture_timing_design
from opg.captured_policy_case import make_captured_policy_case
from opg.encounter import _digest
from opg.scenario import Scenario
from test_captured_policy_case import capture_inputs


class CaptureTimingRankingTest(unittest.TestCase):
    def test_absolute_tie_and_strict_reversal_boundaries(self):
        tol = timing.TIE_TOLERANCE
        self.assertEqual(timing._rank(tol), "tie")
        self.assertEqual(timing._rank(-tol), "tie")
        self.assertEqual(timing._rank(tol * 2), "candidate_ahead")
        self.assertEqual(timing._rank(-tol * 2), "baseline_ahead")
        self.assertEqual(timing._transition("baseline_ahead", "candidate_ahead"), "strict_reversal")
        self.assertEqual(timing._transition("candidate_ahead", "tie"), "tie_at_delayed_only")
        self.assertEqual(timing._transition("tie", "candidate_ahead"), "tie_at_zero_only")
        self.assertEqual(timing._transition("tie", "tie"), "tie_at_both")


@unittest.skipUnless(os.name == "posix", "captured cases require POSIX owner-private files")
class CaptureTimingStudyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.path = Path(temporary.name).resolve()
        self.cases = []
        for seed in (7, 9):
            source, _ = capture_inputs(self.path / f"source-{seed}")
            out = self.path / f"case-{seed}"
            make_captured_policy_case(*source, out, role="car", fixed="walk",
                                      baseline_label="old", candidate_label="new", seed=seed, ticks=25)
            self.cases.append(out)
        self.design = self.path / "design.json"
        self._freeze()

    def _freeze(self):
        design = make_capture_timing_design(
            self.cases, role="car", baseline="yield", candidate="assertive",
            fixed="gap", delays=[0, 3],
        )
        self.design.write_text(json.dumps(design), encoding="utf-8")

    def test_real_cohort_is_order_independent_and_zero_control_matches_evaluator(self):
        report = timing.capture_timing_study(self.design, self.cases)
        self.assertEqual(report, timing.capture_timing_study(self.design, reversed(self.cases)))
        self.assertEqual(report["status"], "complete")
        self.assertEqual(report["summary_by_delay"][0]["complete_pairs"], 2)
        self.assertEqual(report["summary_by_delay"][0]["strict_reversal_fraction"], 0)
        self.assertEqual(report["ranking"]["metric"], "target_axis_progress_fraction")
        scenarios = {
            obj["seed"]: Scenario.from_manifest(obj)
            for obj in (json.loads((case / "scenario.json").read_text()) for case in self.cases)
        }
        for row in report["pairs"]:
            result = timing.evaluate.run(scenarios[row["seed"]], "yield", "gap")
            self.assertEqual(row["levels"][0]["baseline"]["result_sha256"], _digest(result))
        cli = subprocess.run(
            [sys.executable, "-m", "opg.capture_timing_study", str(self.design),
             *map(str, reversed(self.cases))],
            capture_output=True, text=True, timeout=5, check=False,
        )
        self.assertEqual(cli.returncode, 0, cli.stdout + cli.stderr)
        self.assertEqual(json.loads(cli.stdout), report)

    def test_synthetic_reversal_and_stable_control_are_counted_per_complete_case(self):
        calls = []

        def run(scenario, car, walker, **kwargs):
            calls.append((scenario.seed, car, walker, kwargs))
            delay = kwargs.get("delay")
            # This injected outcome is a classification fixture, not a
            # claimed reversal from the actual captured cohort.
            progress = .5 if car == "yield" else (.4 if scenario.seed == 7 and delay is None else .7)
            return {"metrics": {"progress": {"car": {"axis_progress_fraction": progress}}}}

        with patch("opg.capture_timing_study.evaluate.run", side_effect=run):
            report = timing.capture_timing_study(self.design, self.cases)
        zero, shifted = report["summary_by_delay"]
        self.assertEqual(zero["transition_counts"]["stable_rank"], 2)
        self.assertEqual(shifted["complete_pairs"], 2)
        self.assertEqual(shifted["transition_counts"]["strict_reversal"], 1)
        self.assertEqual(shifted["transition_counts"]["stable_rank"], 1)
        self.assertEqual(shifted["strict_reversal_fraction"], .5)
        for seed, car, walker, kwargs in calls:
            self.assertIn(seed, (7, 9))
            self.assertIn(car, ("yield", "assertive"))
            self.assertEqual(walker, "gap")
            if kwargs:
                self.assertEqual(kwargs["delay"].role, "walker")
                self.assertEqual(kwargs["delay"].observation_ticks, 0)
                self.assertEqual(kwargs["delay"].actuation_ticks, 3)
        self.assertEqual(len(calls), 8)
        self.assertEqual(sum(not kwargs for *_, kwargs in calls), 4)

    def test_corrupt_or_missing_cohort_refuses_before_any_evaluator_work(self):
        with patch("opg.capture_timing_study.evaluate.run") as run:
            with self.assertRaises((ValueError, OSError)):
                timing.capture_timing_study(self.design, self.cases[:1])
            plan = self.cases[0] / "plan.json"
            plan.write_bytes(plan.read_bytes() + b" ")
            with self.assertRaises((ValueError, OSError)):
                timing.capture_timing_study(self.design, self.cases)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
