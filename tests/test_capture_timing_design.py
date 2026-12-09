import copy
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_timing_design import (
    MAX_CASES,
    MAX_DESIGN_BYTES,
    load_capture_timing_design,
    make_capture_timing_design,
    resolve_capture_timing_cases,
    validate_capture_timing_design,
)
from opg.captured_policy_case import make_captured_policy_case
from opg.encounter import _digest
from test_captured_policy_case import capture_inputs


_SETTINGS = {"role": "car", "baseline": "yield", "candidate": "assertive", "fixed": "gap",
             "delays": [4, 0, 2]}


@unittest.skipUnless(os.name == "posix", "captured cases require POSIX safe-open semantics")
class CaptureTimingDesignTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.case_a, self.source_a = self.case("a", seed=17)
        self.case_b, _ = self.case("b", seed=18)
        self.out = self.root / "design.json"

    def case(self, label, *, seed=0, ticks=30, role="car", sources=None, baseline="before"):
        if sources is None:
            sources, _ = capture_inputs(self.root / ("source-" + label))
        path = self.root / ("case-" + label)
        make_captured_policy_case(*sources, path, role=role, fixed="gap" if role == "car" else "yield",
                                  baseline_label=baseline, candidate_label="after", seed=seed, ticks=ticks)
        return path, sources

    def make(self, case_dirs=None, **settings):
        selected = (self.case_a, self.case_b) if case_dirs is None else case_dirs
        return make_capture_timing_design(selected, **{**_SETTINGS, **settings})

    def test_canonical_order_explicit_controls_matched_settings_and_paths_absent(self):
        forward = self.make()
        reverse = self.make([self.case_b, self.case_a], delays=(2, 0, 4))
        self.assertEqual(forward, reverse)
        self.assertEqual(forward["actuation_delays_ticks"], [0, 2, 4])
        self.assertEqual(forward["delay_role"], "walker")
        self.assertEqual(forward["planned_steps"], 2 * 2 * 3 * 30)
        self.assertEqual(forward["case_count"], 2)
        self.assertEqual(sorted(case["seed"] for case in forward["cases"]), [17, 18])
        self.assertEqual([entry["trace_sha256"] for entry in forward["cases"]],
                         sorted(entry["trace_sha256"] for entry in forward["cases"]))
        self.assertEqual(_digest({k: v for k, v in forward.items() if k != "design_sha256"}),
                         forward["design_sha256"])
        self.assertNotIn(str(self.root), json.dumps(forward))
        self.assertNotIn("source-trace.jsonl", json.dumps(forward))

    def test_resolution_checks_exact_case_returns_verified_scenarios_and_can_relocate(self):
        design = self.make()
        moved = self.root / "moved-case"
        self.case_a.rename(moved)
        cases = resolve_capture_timing_cases(design, (self.case_b, moved))
        self.assertEqual([case["trace_sha256"] for case in cases],
                         [decl["trace_sha256"] for decl in design["cases"]])
        self.assertEqual({case["scenario"]["seed"] for case in cases}, {17, 18})
        relabel, _ = self.case("relabeled", seed=17, sources=self.source_a, baseline="different")
        with self.assertRaisesRegex(ValueError, "exact frozen"):
            resolve_capture_timing_cases(design, [relabel, self.case_b])
        with self.assertRaisesRegex(ValueError, "exact frozen"):
            resolve_capture_timing_cases(design, [moved, moved])

    def test_duplicate_recording_role_and_horizon_mismatch_reject(self):
        same_trace, _ = self.case("same-trace", seed=20, sources=self.source_a)
        wrong_role, _ = self.case("walker", role="walker")
        wrong_ticks, _ = self.case("longer", ticks=31)
        for path, error in [(same_trace, "distinct"), (wrong_role, "role"), (wrong_ticks, "horizon")]:
            with self.subTest(path=path.name), self.assertRaisesRegex(ValueError, error):
                self.make([self.case_a, path])
        for bad in ([], [self.case_a], [self.case_a] * (MAX_CASES + 1)):
            with self.subTest(size=len(bad)), self.assertRaisesRegex(ValueError, "explicit"):
                self.make(bad)

    def test_reject_bad_delay_policy_and_full_experiment_budget(self):
        for delays in ([0], [1, 2], [0, 0], [0, -1], [0, 21], [0, True], [0, 1.5]):
            with self.subTest(delays=delays), self.assertRaises(ValueError):
                self.make(delays=delays)
        for bad in ({"baseline": "assertive"}, {"fixed": "yield"}, {"role": "both"}, {"candidate": "gap"}):
            with self.subTest(setting=bad), self.assertRaises(ValueError):
                self.make(**bad)
        long_a, _ = self.case("long-a", ticks=12_000)
        long_b, _ = self.case("long-b", ticks=12_000)
        with self.assertRaisesRegex(ValueError, "planned step budget"):
            self.make([long_a, long_b], delays=[0, 1, 2])

    def test_canonical_structure_and_case_order_cannot_be_rehashed_to_override_contract(self):
        original = self.make()
        for changed in (
            {"case_count": True}, {"planned_steps": 1}, {"delay_role": "car"},
            {"cases": list(reversed(original["cases"]))}, {"actuation_delays_ticks": [2, 0, 4]},
            {"cases": [{**original["cases"][0], "path": "/unopened"}, original["cases"][1]]},
        ):
            with self.subTest(changed=changed), self.assertRaises(ValueError):
                manifest = {**copy.deepcopy(original), **changed}
                manifest["design_sha256"] = _digest({k: v for k, v in manifest.items() if k != "design_sha256"})
                validate_capture_timing_design(manifest)
        bad_hash = {**original, "design_sha256": "0" * 64}
        with patch("opg.capture_timing_design.verify_captured_policy_case") as verify:
            with self.assertRaisesRegex(ValueError, "digest"):
                resolve_capture_timing_cases(bad_hash, (self.case_a, self.case_b))
            verify.assert_not_called()

    def test_cli_new_only_and_loader_rejects_duplicates_oversize_and_symlinks(self):
        cmd = [sys.executable, "-m", "opg.capture_timing_design", str(self.out),
               str(self.case_a), str(self.case_b), "--role", "car", "--baseline", "yield",
               "--candidate", "assertive", "--fixed", "gap", "--delays", "0", "2", "4"]
        first = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
        self.assertEqual(first.returncode, 0, first.stderr)
        raw = self.out.read_bytes()
        self.assertEqual(load_capture_timing_design(self.out), self.make())
        repeated = subprocess.run(cmd, capture_output=True, text=True, check=False, timeout=5)
        self.assertEqual(repeated.returncode, 2)
        self.assertEqual(self.out.read_bytes(), raw)
        link = self.root / "symlink-design.json"
        link.symlink_to(self.out)
        with self.assertRaisesRegex(ValueError, "unsafe"):
            load_capture_timing_design(link)
        good = raw.rstrip()
        self.out.write_bytes(good[:-1] + b', "schema": "opg.capture-timing-design.v1"}')
        with self.assertRaisesRegex(ValueError, "Malformed"):
            load_capture_timing_design(self.out)
        self.out.write_bytes(b" " * (MAX_DESIGN_BYTES + 1))
        with self.assertRaisesRegex(ValueError, "oversized"):
            load_capture_timing_design(self.out)


if __name__ == "__main__":
    unittest.main()
