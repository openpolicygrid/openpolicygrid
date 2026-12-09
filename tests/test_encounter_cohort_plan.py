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
from opg.encounter_cohort_plan import build_cohort_plan, load_cohort_plan, validate_cohort_plan
from opg.encounter_plan import build_encounter_plan

from test_encounter_plan import CONFIG, make_frame, make_trace


def make_plan(count, y, **updates):
    frames = [make_frame(tick, walker_y=y) for tick in range(1, count + 1)]
    return build_encounter_plan(
        io.BytesIO(make_trace(*frames)), at=list(range(1, count + 1)),
        **{**CONFIG, **updates},
    )


class TestEncounterCohortPlan(unittest.TestCase):
    def test_explicit_manifest_is_deterministic_path_free_and_policy_free(self):
        first, second = make_plan(1, -3), make_plan(2, -2)
        with patch("opg.evaluate.compare_walkers", side_effect=AssertionError("must not run")):
            result = build_cohort_plan([first, second])
            self.assertEqual(result, build_cohort_plan(iter([second, first])))
            validate_cohort_plan(result)
        self.assertEqual(result["design"], CONFIG)
        self.assertEqual(result["recordings"], sorted([
            {"trace_sha256": plan["trace_sha256"], "plan_sha256": _digest(plan)}
            for plan in (first, second)], key=lambda entry: entry["trace_sha256"]))
        self.assertEqual(load_cohort_plan(io.BytesIO(json.dumps(result).encode())), result)

    def test_valid_declarative_pair_and_mismatched_design(self):
        spec = {"schema": "opg.rules.v1", "role": "walker", "rules": [],
                "fallback": {"dx": 0, "dy": 1, "speed": 1}}
        config = {"candidate": None, "candidate_spec": spec}
        left, right = make_plan(1, -3, **config), make_plan(1, -2, **config)
        self.assertEqual(build_cohort_plan([left, right])["design"]["candidate"], left["candidate"])
        for valid, invalid in ((left, make_plan(1, -2)),
                               (make_plan(1, -3), make_plan(1, -2, seed=8)),
                               (make_plan(1, -3), make_plan(1, -2, horizon_ticks=6))):
            with self.assertRaisesRegex(ValueError, "same policies"):
                build_cohort_plan([valid, invalid])

    def test_caps_duplicates_and_shape(self):
        first, second = make_plan(32, -3), make_plan(32, -2)
        self.assertEqual(len(build_cohort_plan([first, second])["recordings"]), 2)
        with self.assertRaisesRegex(ValueError, "64"):
            build_cohort_plan([first, second, make_plan(1, -1)])
        with self.assertRaisesRegex(ValueError, "distinct"):
            build_cohort_plan([first, first])
        with self.assertRaisesRegex(ValueError, "2..12"):
            build_cohort_plan([first] * 13)
        cohort = build_cohort_plan([first, second])
        unordered = copy.deepcopy(cohort)
        unordered["recordings"].reverse()
        with self.assertRaisesRegex(ValueError, "sorted"):
            validate_cohort_plan(unordered)
        with self.assertRaisesRegex(ValueError, "duplicate"):
            load_cohort_plan(io.BytesIO(b'{"schema":1,"schema":2}'))
        with self.assertRaises(ValueError):
            validate_cohort_plan({**cohort, "design": {**cohort["design"], "seed": True}})

    def test_cli_emits_only_manifest_or_error(self):
        with tempfile.TemporaryDirectory() as directory:
            one, two = (Path(directory, filename) for filename in ("one.json", "two.json"))
            a, b = make_plan(1, -3), make_plan(1, -2)
            one.write_text(json.dumps(a))
            two.write_text(json.dumps(b))
            cmd = [sys.executable, "-m", "opg.encounter_cohort_plan"]
            self.assertEqual(json.loads(subprocess.check_output([*cmd, one, two])),
                             build_cohort_plan([a, b]))
            duplicate = subprocess.run([*cmd, one, one], capture_output=True)
            self.assertEqual(duplicate.returncode, 2)
            self.assertEqual(duplicate.stdout, b"")


if __name__ == "__main__":
    unittest.main()
