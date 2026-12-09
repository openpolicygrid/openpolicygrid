import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg import evidence_verify as verifier

ROOT = Path(__file__).resolve().parents[1]
SECRET = "private-name-should-not-leave-the-verifier"


def _manifest(directory, **changes):
    result = {
        "evidence_schema": 1,
        "trace_sha256": "a" * 64,
        "files": {"trace-audit.json": hashlib.sha256(b"{}\n").hexdigest()},
        "sections": {"timing_summary": "not_requested", "kinematic_encounter": "not_requested"},
    } | changes
    (directory / "manifest.json").write_text(json.dumps(result), encoding="utf-8")
    return result


@unittest.skipUnless(verifier._safe_open_supported(), "POSIX descriptor-relative verification required")
class EvidenceVerifyTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.parent = Path(self.tmp.name).resolve()
        self.directory = self.parent / SECRET
        self.directory.mkdir()
        self.audit = self.directory / "trace-audit.json"
        self.audit.write_bytes(b"{}\n")
        _manifest(self.directory)

    def cli(self, directory=None):
        return subprocess.run(
            [sys.executable, "-m", "opg.evidence_verify", str(directory or self.directory)],
            cwd=ROOT, capture_output=True, timeout=12,
        )

    def test_real_demo_export_cli_matches_without_touching_the_bundle(self):
        demo, bundle = self.parent / "demo", self.parent / "evidence"
        subprocess.run(
            [sys.executable, "-m", "opg.local_demo", str(demo)],
            cwd=ROOT, capture_output=True, check=True, timeout=25,
        )
        trace = demo / "trace.jsonl"
        source = trace.read_bytes()
        receipt = self.parent / "receipt.json"
        receipt.write_text(json.dumps({
            "receipt_schema": 1, "kind": "opg_room_clean_stop",
            "trace_sha256": hashlib.sha256(source).hexdigest(),
            "ticks": len(source.splitlines()) - 1,
        }), encoding="utf-8")
        subprocess.run(
            [sys.executable, "-m", "opg.evidence", str(trace), str(bundle),
             "--timing", "--encounter", "walker", "--receipt", str(receipt)],
            cwd=ROOT, capture_output=True, check=True, timeout=20,
        )
        before = {p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in bundle.iterdir()}
        result = self.cli(bundle)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "matches_manifest")
        self.assertEqual(report["manifest"], "integrity_fields_valid")
        self.assertEqual(report["findings"], [])
        self.assertEqual(report["reports"], dict.fromkeys((
            "trace-audit.json", "timing-summary.json", "encounter-comparison.json",
            "clean-stop-verification.json",
        ), "matches_manifest"))
        self.assertTrue(all(not value for key, value in report.items() if key.endswith("_verified")))
        self.assertNotIn(hashlib.sha256(source).hexdigest().encode(), result.stdout)
        self.assertNotIn(str(bundle).encode(), result.stdout)
        self.assertEqual({p.name: (p.read_bytes(), p.stat().st_mtime_ns) for p in bundle.iterdir()}, before)

    def test_changed_and_missing_report_are_distinguished(self):
        self.audit.write_bytes(b"{} ")
        changed = self.cli()
        self.assertEqual(changed.returncode, 1)
        self.assertEqual(json.loads(changed.stdout)["reports"]["trace-audit.json"], "hash_mismatch")
        self.audit.unlink()
        missing = self.cli()
        self.assertEqual(missing.returncode, 1)
        self.assertEqual(json.loads(missing.stdout)["reports"]["trace-audit.json"], "missing_file")
        self.assertNotIn(SECRET.encode(), changed.stdout + changed.stderr + missing.stdout + missing.stderr)

    def test_invalid_manifest_never_exposes_untrusted_fields_or_paths(self):
        for edit, code in (
            ({"trace_sha256": SECRET}, "manifest_source_digest_invalid"),
            ({"files": {"trace-audit.json": "a" * 64, "../" + SECRET: "b" * 64}},
             "manifest_reports_invalid"),
            ({"files": {"trace-audit.json": SECRET}}, "manifest_reports_invalid"),
            ({"evidence_schema": True}, "manifest_schema_unsupported"),
            ({"sections": {"timing_summary": "included", "kinematic_encounter": "not_requested"}},
             "manifest_sections_invalid"),
            ({"sections": {"timing_summary": {}, "kinematic_encounter": "not_requested"}},
             "manifest_sections_invalid"),
        ):
            with self.subTest(code=code):
                _manifest(self.directory, **edit)
                result = self.cli()
                self.assertEqual(result.returncode, 1)
                self.assertEqual(json.loads(result.stdout)["manifest"], code)
                self.assertNotIn(SECRET.encode(), result.stdout + result.stderr)
        manifest = self.directory / "manifest.json"
        for broken in (b'{"a": 1, "a": 2}', b'{"field": Infinity}', b'\xff', b'[' * 2000):
            manifest.write_bytes(broken)
            self.assertEqual(verifier.verify(self.directory)["manifest"], "manifest_invalid_json")

    def test_extra_files_and_undeclared_reports_are_invalid(self):
        for name in (SECRET, "timing-summary.json"):
            with self.subTest(name=name):
                added = self.directory / name
                added.write_text(SECRET, encoding="utf-8")
                result = verifier.verify(self.directory)
                self.assertEqual(result["findings"], ["unexpected_entries"])
                self.assertNotIn(SECRET, json.dumps(result))
                added.unlink()

    def test_unsafe_dirs_reports_and_manifest_are_not_followed(self):
        relayed = self.parent / "relayed"
        relayed.symlink_to(self.directory, target_is_directory=True)
        self.assertIn("unsafe_directory", verifier.verify(relayed)["findings"])
        intermediate = self.parent / "intermediate"
        intermediate.symlink_to(self.parent, target_is_directory=True)
        self.assertIn("unsafe_directory", verifier.verify(intermediate / SECRET)["findings"])
        self.assertIn("unsafe_directory", verifier.verify(self.directory / ".." / SECRET)["findings"])
        target = self.parent / "target"
        target.write_bytes(b"{}\n")
        self.audit.unlink()
        for make in (lambda path: path.symlink_to(target),
                     lambda path: os.link(target, path),
                     lambda path: os.mkfifo(path)):
            make(self.audit)
            self.assertEqual(verifier.verify(self.directory)["reports"]["trace-audit.json"], "unsafe_file")
            self.audit.unlink()
        manifest = self.directory / "manifest.json"
        manifest.unlink()
        manifest.symlink_to(target)
        self.assertEqual(verifier.verify(self.directory)["manifest"], "unsafe_file")
        self.assertEqual(target.read_bytes(), b"{}\n")

    def test_size_and_unavailability(self):
        with self.audit.open("wb") as handle:
            handle.truncate(verifier._REPORT_LIMIT + 1)
        self.assertEqual(verifier.verify(self.directory)["reports"]["trace-audit.json"], "file_too_large")
        with (self.directory / "manifest.json").open("wb") as handle:
            handle.truncate(verifier._MANIFEST_LIMIT + 1)
        self.assertEqual(verifier.verify(self.directory)["manifest"], "file_too_large")
        request = self.cli(self.parent / "missing")
        self.assertEqual(request.returncode, 2)
        self.assertEqual(json.loads(request.stdout)["status"], "unreadable_bundle")

    def test_mutation_after_hashing_is_not_mistaken_for_a_match(self):
        real = verifier._read_file

        def read_then_change(*args, **kwargs):
            value = real(*args, **kwargs)
            if args[1] == "trace-audit.json":
                self.audit.write_bytes(b"changed")
            return value

        with patch("opg.evidence_verify._read_file", side_effect=read_then_change):
            result = verifier.verify(self.directory)
        self.assertEqual(result["status"], "invalid_bundle")
        self.assertIn("bundle_changed", result["findings"])


if __name__ == "__main__":
    unittest.main()
