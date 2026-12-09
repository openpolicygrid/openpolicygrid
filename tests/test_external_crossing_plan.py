import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.crossing_case import crossing_case
from opg.external_crossing_plan import (
    MAX_PLAN_BYTES,
    load_external_crossing_plan,
    make_external_crossing_plan,
    validate_external_crossing_plan,
)
from opg.policy_wire import SCHEMA as WIRE_SCHEMA


def design_hash(plan):
    raw = json.dumps({key: val for key, val in plan.items() if key != "plan_sha256"},
                     sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode("ascii")).hexdigest()


class ExternalCrossingPlanTests(unittest.TestCase):
    def setUp(self):
        tempdir = tempfile.TemporaryDirectory()
        self.addCleanup(tempdir.cleanup)
        self.file = Path(tempdir.name) / "frozen.json"

    def test_designs_are_canonical_and_pair_with_the_other_fixed_role(self):
        expected = {
            "car": {"role": "walker", "action": {"dx": 0, "dy": 1, "speed": 1.4}},
            "walker": {"role": "car", "action": {"steer": 0, "throttle": 0.65, "brake": 0}},
        }
        for role, counterpart in expected.items():
            with self.subTest(role=role):
                plan = make_external_crossing_plan(21, role, "base-21", "candidate_alt.1")
                self.assertEqual(plan["schema"], "opg.external-crossing-plan.v1")
                self.assertEqual(plan["role"], role)
                self.assertEqual(plan["case"], crossing_case(21))
                self.assertEqual(plan["wire_schema"], WIRE_SCHEMA)
                self.assertEqual(plan["counterpart"], counterpart)
                self.assertEqual(plan["action_evidence"], "fresh_commands_both_seats")
                self.assertEqual(plan["variants"], {"baseline": "base-21", "candidate": "candidate_alt.1"})
                self.assertEqual(plan["plan_sha256"], design_hash(plan))
                self.assertEqual(plan, validate_external_crossing_plan(json.loads(json.dumps(plan))))
        self.assertNotEqual(make_external_crossing_plan(21, "car", "a", "b")["plan_sha256"],
                            make_external_crossing_plan(21, "walker", "a", "b")["plan_sha256"])

    def test_label_and_design_input_validation(self):
        for label in ("", " ", "-start", "_start", "é", "car.py ../arg", "/bin/tool", "a" * 49, True, []):
            with self.subTest(label=label), self.assertRaisesRegex(ValueError, "ASCII"):
                make_external_crossing_plan(0, "car", label, "candidate")
        self.assertEqual(make_external_crossing_plan(0, "car", "x" * 48, "baseline")["variants"]["baseline"],
                         "x" * 48)
        with self.assertRaisesRegex(ValueError, "distinct"):
            make_external_crossing_plan(0, "car", "same", "same")
        with self.assertRaisesRegex(ValueError, "external role"):
            make_external_crossing_plan(0, "both", "a", "b")
        for seed in (True, -1, 2**32):
            with self.subTest(seed=seed), self.assertRaisesRegex(ValueError, "seed"):
                make_external_crossing_plan(seed, "car", "a", "b")

    def test_rehashing_cannot_change_fixed_design_or_allow_other_fields(self):
        expected = make_external_crossing_plan(21, "car", "a", "b")
        for changes in (
            {"wire_schema": "other-wire"},
            {"schema": "other-schema"},
            {"action_evidence": "hold_allowed"},
            {"counterpart": {"role": "walker", "action": {"dx": 0, "dy": True, "speed": 1.4}}},
            {"counterpart": {"role": "walker", "action": {"dx": 0, "dy": 1, "speed": 1.5}}},
            {"case": {**expected["case"], "horizon_ticks": 91}},
            {"case": {**expected["case"], "live_start_sha256": "0" * 64}},
            {"role": "walker"},
        ):
            with self.subTest(changes=changes):
                changed = {**copy.deepcopy(expected), **changes}
                changed["plan_sha256"] = design_hash(changed)
                with self.assertRaisesRegex(ValueError, "canonical"):
                    validate_external_crossing_plan(changed)
        for changed in ({**expected, "path": "run-me"}, {**expected, "plan_sha256": "x"},
                        {**expected, "variants": {"baseline": "a", "candidate": "b", "extra": "c"}}):
            with self.assertRaises(ValueError):
                validate_external_crossing_plan(changed)

    def test_loader_rejects_duplicate_nonstandard_or_oversized_data(self):
        plan = make_external_crossing_plan(0, "walker", "a", "b")
        raw = json.dumps(plan)
        self.file.write_text(raw)
        self.assertEqual(load_external_crossing_plan(self.file), plan)
        for malformed in (raw[:-1] + ', "role": "walker"}',
                          raw.replace('"speed": 0.0', '"speed": Infinity', 1), "[" * 2000 + "]" * 2000):
            self.file.write_text(malformed)
            with self.assertRaisesRegex(ValueError, "Malformed"):
                load_external_crossing_plan(self.file)
        self.file.write_bytes(b" " * (MAX_PLAN_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "size limit"):
            load_external_crossing_plan(self.file)

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFO unavailable")
    def test_loader_rejects_nonregular_file_without_blocking(self):
        os.mkfifo(self.file)
        with self.assertRaisesRegex(ValueError, "regular file"):
            load_external_crossing_plan(self.file)

    def test_cli_creates_new_plan_only_and_requires_all_choices(self):
        command = [sys.executable, "-m", "opg.external_crossing_plan", str(self.file),
                   "--seed", "17", "--role", "walker", "--baseline", "v1", "--candidate", "v2"]

        def run(args=command):
            return subprocess.run(args, text=True, capture_output=True, check=False, timeout=5)

        first = run()
        self.assertEqual(first.returncode, 0, first.stderr)
        plan_data = self.file.read_bytes()
        self.assertEqual(load_external_crossing_plan(self.file),
                         make_external_crossing_plan(17, "walker", "v1", "v2"))
        self.assertNotEqual(run().returncode, 0)
        self.assertEqual(self.file.read_bytes(), plan_data)
        alternate = self.file.with_name("other.json")
        self.assertNotEqual(run([*command[:3], str(alternate), *command[4:-2]]).returncode, 0)
        self.assertFalse(alternate.exists())


if __name__ == "__main__":
    unittest.main()
