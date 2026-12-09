import errno
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.preview_doctor import preview_doctor


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux native preview prerequisites")
class PreviewDoctorTest(unittest.TestCase):
    def test_actual_local_http_and_private_scratch_without_dns_or_leftovers(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            selected = parent / "private-preview-target"
            with (patch("socket.getfqdn", side_effect=AssertionError("reverse lookup forbidden")),
                  patch("socket.getaddrinfo", side_effect=AssertionError("name lookup forbidden"))):
                result = preview_doctor(selected)
            self.assertEqual(result["status"], "ready_for_local_preview")
            self.assertTrue(all(row["status"] == "pass" for row in result["checks"].values()))
            self.assertEqual(set(result["untested"].values()), {"not_tested"})
            self.assertEqual(set(result["untested"]), {"controller", "human_input", "browser", "carla"})
            self.assertFalse(selected.exists())
            self.assertEqual(list(parent.iterdir()), [])
            encoded = json.dumps(result)
            for private in (str(parent), selected.name, "127.0.0.1"):
                self.assertNotIn(private, encoded)

    def test_existing_target_is_untouched_and_unsafe_or_missing_parent_not_probed(self):
        with tempfile.TemporaryDirectory() as temporary:
            parent = Path(temporary)
            target = parent / "do-not-touch"
            target.write_bytes(b"private fixture")
            existing = preview_doctor(target)
            self.assertEqual(existing["status"], "prerequisites_failed")
            self.assertEqual(existing["checks"]["selected_output_path_new"]["reason"],
                             "selected_output_already_exists")
            self.assertEqual(existing["checks"]["private_output_parent_scratch"]["status"], "pass")
            self.assertEqual(target.read_bytes(), b"private fixture")
            link = parent / "unsafe-parent"
            link.symlink_to(parent, target_is_directory=True)
            for path in (link / "preview", target / "preview", parent / "absent" / "preview"):
                report = preview_doctor(path)
                self.assertEqual(report["status"], "prerequisites_failed")
                self.assertEqual(report["checks"]["private_output_parent_scratch"]["status"], "fail")
                self.assertEqual(report["checks"]["selected_output_path_new"]["status"], "not_tested")
                self.assertNotIn(str(path), json.dumps(report))
            self.assertEqual({p.name for p in parent.iterdir()}, {"do-not-touch", "unsafe-parent"})

    def test_permission_and_bind_failures_are_sanitized_distinctly(self):
        with tempfile.TemporaryDirectory() as temporary:
            hint = "private-host-file-info"
            error = PermissionError(errno.EACCES, hint, f"{temporary}/{hint}")
            with patch("opg.preview_doctor.os.mkdir", side_effect=error):
                report = preview_doctor(Path(temporary) / "future")
            self.assertEqual(report["checks"]["private_output_parent_scratch"]["reason"],
                             "private_scratch_create_failed")
            self.assertEqual(report["checks"]["selected_output_path_new"]["status"], "pass")
            self.assertNotIn(hint, json.dumps(report))
            with patch("opg.preview_doctor._LoopbackServer", side_effect=error):
                report = preview_doctor(Path(temporary) / "future")
            self.assertEqual(report["checks"]["ephemeral_loopback_bind"]["status"], "fail")
            self.assertEqual(report["checks"]["local_http_round_trip"]["status"], "not_tested")
            self.assertNotIn(hint, json.dumps(report))

    def test_cli_emits_only_a_sanitized_failure_report(self):
        with tempfile.TemporaryDirectory() as temporary:
            private = Path(temporary) / "never-return-this-target"
            private.mkdir()
            command = subprocess.run(
                [sys.executable, "-m", "opg.preview_doctor", str(private)],
                text=True, capture_output=True, timeout=5, check=False,
            )
            self.assertEqual(command.returncode, 1)
            self.assertEqual(command.stderr, "")
            self.assertNotIn(private.name, command.stdout)
            self.assertEqual(json.loads(command.stdout)["status"], "prerequisites_failed")
            self.assertEqual(list(private.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
