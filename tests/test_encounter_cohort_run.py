import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.encounter_cohort_plan import build_cohort_plan
from opg.encounter_cohort_run import run_cohort
from opg.encounter_plan import build_encounter_plan, resolve_plan_cases
from opg.encounter_study import run_encounter_study, run_resolved_encounter_study
from test_encounter_study import make_trace


class EncounterCohortRunTest(unittest.TestCase):
    def setUp(self):
        first = make_trace()
        second = first.replace(b'"speed": 1', b'"speed": 3')
        self.raw = (first, second)
        self.plans = [
            build_encounter_plan(io.BytesIO(raw), at=ticks, role="walker", baseline="gap",
                                 candidate="walk", fixed="yield", horizon_ticks=50)
            for raw, ticks in zip(self.raw, ((1,), (1, 2, 4)), strict=True)
        ]
        self.cohort = build_cohort_plan(self.plans)

    def bindings(self):
        return [(io.BytesIO(raw), plan)
                for raw, plan in zip(self.raw, self.plans, strict=True)]

    def test_equal_recording_means_and_stable_result(self):
        result = run_cohort(self.cohort, self.bindings())
        self.assertEqual(result, run_cohort(self.cohort, reversed(self.bindings())))
        self.assertEqual(result["summary"]["selected_tick_count"], 4)
        self.assertEqual(result["summary"]["recording_count"], 2)
        single = {plan["trace_sha256"]: run_encounter_study(stream, plan)
                  for stream, plan in self.bindings()}
        for recording in result["recordings"]:
            self.assertEqual(recording["pairs"], single[recording["trace_sha256"]]["pairs"])
        for name, actual in result["summary"]["mean_of_recording_metrics"].items():
            first, second = (study["summary"]["metrics"][name] for study in single.values())
            for key, value in actual.items():
                self.assertAlmostEqual(value, (first[key] + second[key]) / 2)
        name = "car_axis_progress_fraction"
        x, y = (study["summary"]["metrics"][name]["baseline_mean"] for study in single.values())
        self.assertNotAlmostEqual(
            result["summary"]["mean_of_recording_metrics"][name]["baseline_mean"],
            (x + 3*y)/4,
        )
        self.assertNotIn("-private", json.dumps(result))

    def test_last_bad_trace_prevents_any_comparison(self):
        bindings = sorted(self.bindings(), key=lambda item: item[1]["trace_sha256"])
        stream, plan = bindings[-1]
        bindings[-1] = (io.BytesIO(stream.read().replace(b'"speed":', b'"speed": ')), plan)
        with patch("opg.encounter_cohort_run.run_resolved_encounter_study") as evaluate:
            with self.assertRaises(ValueError):
                run_cohort(self.cohort, bindings)
            with self.assertRaises(ValueError):
                run_cohort(self.cohort, bindings[:1])
            evaluate.assert_not_called()

    def test_reordered_resolved_starts_fail_before_comparison(self):
        plan = self.plans[1]
        cases = resolve_plan_cases(io.BytesIO(self.raw[1]), plan)
        with patch("opg.encounter_study.evaluate.compare_walkers") as evaluate:
            with self.assertRaisesRegex(ValueError, "does not match"):
                run_resolved_encounter_study(tuple(reversed(cases)), plan)
            evaluate.assert_not_called()

    def test_cli_wrong_binding_writes_no_result(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cohort = root / "cohort.json"
            cohort.write_text(json.dumps(self.cohort))
            command = [sys.executable, "-m", "opg.encounter_cohort_run", str(cohort)]
            for i, (raw, plan) in enumerate(zip(self.raw, self.plans, strict=True)):
                trace = root / f"private-trace-{i}.jsonl"
                path = root / f"private-plan-{i}.json"
                trace.write_bytes(raw)
                path.write_text(json.dumps(plan))
                command.extend(["--recording", str(trace), str(path)])
            output = subprocess.check_output(command, text=True)
            self.assertNotIn("private", output)
            (root / "private-trace-1.jsonl").write_bytes(self.raw[0])
            failed = subprocess.run(command, text=True, capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, "")


if __name__ == "__main__":
    unittest.main()
