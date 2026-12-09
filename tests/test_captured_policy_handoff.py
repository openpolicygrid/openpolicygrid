import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.captured_policy_case import make_captured_policy_case
from opg.captured_policy_handoff import make_captured_policy_handoff, verify_captured_policy_handoff
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, load_plan, load_scenario, plan_digest
from test_captured_policy_case import capture_inputs


def _read(path):
    return json.loads(path.read_text())


def _write(path, data):
    path.write_text(json.dumps(data, sort_keys=True, indent=2, allow_nan=False) + "\n")


class _ConstantWire:
    timeout = 1.

    def __init__(self, throttle):
        self.throttle = throttle

    def decide(self, _observation):
        return {"steer": 0., "throttle": self.throttle, "brake": float(not self.throttle)}


@unittest.skipUnless(os.name == "posix", "requires POSIX private safe-open operations")
class CapturedPolicyHandoffTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        sources, self.actors = capture_inputs(self.root / "original-private")
        self.case = self.root / "case"
        make_captured_policy_case(*sources, self.case, role="car", fixed="gap",
                                  baseline_label="before", candidate_label="after", seed=7, ticks=25)
        self.baseline, self.candidate = (self.root / name for name in ("baseline.json", "candidate.json"))
        plan = load_plan(self.case / "plan.json")
        scenario = load_scenario(self.case / "scenario.json")
        for name, path, throttle in (("baseline", self.baseline, 0.), ("candidate", self.candidate, 1.)):
            original = run_policy_offline("car", scenario, _ConstantWire(throttle), fixed="gap")
            _write(path, {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan), "arm": name,
                          "label": plan["arms"][name], "steps": original["decisions"],
                          "status": "complete", "result": original})
        self.output = self.root / "handoff"
        self.manifest = self.output / "captured-policy-handoff.json"

    def make(self):
        return make_captured_policy_handoff(self.case, self.baseline, self.candidate, self.output)

    def _rehash_file(self, name):
        manifest = _read(self.manifest)
        manifest["files"][name] = hashlib.sha256((self.output / name).read_bytes()).hexdigest()
        _write(self.manifest, manifest)

    def test_derived_only_local_bundle_relocates_without_restoring_private_data(self):
        created = self.make()
        self.assertEqual(created["status"], "derived_handoff_created")
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        expected = {"scenario.json", "plan.json", "comparison-summary.json", "captured-policy-handoff.json"}
        self.assertEqual({item.name for item in self.output.iterdir()}, expected)
        for artifact in self.output.iterdir():
            self.assertEqual(stat.S_IMODE(artifact.stat().st_mode), 0o600)
            raw = artifact.read_text()
            self.assertNotIn(str(self.root), raw)
            for actor in self.actors.values():
                self.assertNotIn(actor["token"], raw)
            self.assertNotIn("recording_id", raw)
            self.assertNotIn("issued_observation", raw)
        summary = _read(self.output / "comparison-summary.json")
        self.assertEqual(summary["capture"], created["capture"])
        self.assertGreater(summary["candidate_minus_baseline"]["progress"]["car"]["axis_progress_fraction"], 0.02)
        previous = verify_captured_policy_handoff(self.output)
        self.assertEqual(previous["status"], "verified_derived_consistency")
        self.assertEqual(previous["source_status"], "not_rechecked_without_original_case_and_arms")
        self.assertIn("not_authentication", previous["limits"]["controller_identity"])
        self.baseline.unlink()
        self.candidate.unlink()
        shutil.rmtree(self.case)
        shutil.rmtree(self.root / "original-private")
        moved = self.root / "moved"
        self.output.rename(moved)
        self.assertEqual(verify_captured_policy_handoff(moved), previous)

    def test_extra_missing_and_symlink_artifacts_fail(self):
        self.make()
        extra = self.output / "trace.jsonl"
        extra.write_text("Not part of this package.")
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            verify_captured_policy_handoff(self.output)
        extra.unlink()
        plan = self.output / "plan.json"
        plan.unlink()
        with self.assertRaisesRegex(ValueError, "Missing"):
            verify_captured_policy_handoff(self.output)
        plan.symlink_to(self.case / "plan.json")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            verify_captured_policy_handoff(self.output)

    def test_tampered_deltas_fail_even_with_updated_file_hash(self):
        self.make()
        name = "comparison-summary.json"
        target = self.output / name
        summary = _read(target)
        summary["candidate_minus_baseline"]["abstentions"] += 1
        _write(target, summary)
        with self.assertRaisesRegex(ValueError, "digests"):
            verify_captured_policy_handoff(self.output)
        self._rehash_file(name)
        with self.assertRaisesRegex(ValueError, "canonical"):
            verify_captured_policy_handoff(self.output)

    def test_manually_changed_pose_or_manifest_anchor_do_not_cross_bind(self):
        self.make()
        name = "scenario.json"
        target = self.output / name
        old_scenario = target.read_bytes()
        pose = _read(target)
        pose["initial"]["car"]["x"] += 1
        _write(target, pose)
        self._rehash_file(name)
        with self.assertRaisesRegex(ValueError, "bind the captured start"):
            verify_captured_policy_handoff(self.output)
        target.write_bytes(old_scenario)
        self._rehash_file(name)
        manifest = _read(self.manifest)
        manifest["capture"]["trace_sha256"] = "a" * 64
        _write(self.manifest, manifest)
        with self.assertRaisesRegex(ValueError, "canonical"):
            verify_captured_policy_handoff(self.output)

    def test_existing_output_not_overwritten_and_bad_source_writes_nothing(self):
        self.make()
        initial = self.manifest.read_bytes()
        with self.assertRaisesRegex(ValueError, "new owner-private"):
            self.make()
        self.assertEqual(self.manifest.read_bytes(), initial)
        missing = self.root / "must-not-exist"
        with self.assertRaises(ValueError):
            make_captured_policy_handoff(self.case, self.candidate, self.baseline, missing)
        self.assertFalse(missing.exists())
        with patch("opg.captured_policy_compare._read_arm") as read_arm:
            (self.case / "source-trace.jsonl").write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                make_captured_policy_handoff(self.case, self.baseline, self.candidate, missing)
            read_arm.assert_not_called()
        self.assertFalse(missing.exists())

    def test_cli_uses_only_explicit_local_artifact_paths(self):
        cmd = [sys.executable, "-m", "opg.captured_policy_handoff"]
        make = subprocess.run([*cmd, "make", *(str(p) for p in
                              (self.case, self.baseline, self.candidate, self.output))],
                              capture_output=True, text=True, timeout=5, check=False)
        self.assertEqual(make.returncode, 0, make.stdout + make.stderr)
        verify = subprocess.run([*cmd, "verify", str(self.output)], capture_output=True,
                                text=True, timeout=5, check=False)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        result = json.loads(verify.stdout)
        self.assertEqual(result, verify_captured_policy_handoff(self.output))
        self.assertNotIn(str(self.root), verify.stdout)


if __name__ == "__main__":
    unittest.main()
