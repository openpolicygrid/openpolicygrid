"""T06 release inventory: the portable preview rebuilds reproducibly.

Builds the portable zipapp only into private temporary directories and
checks that the archive is exactly the declared runtime allowlist, that
two same-source builds are byte-identical, that version/Python
requirements agree everywhere they are stated, that no sensitive,
generated, or source-only files are packaged, and that the packaged
sources still match the T01 pinned-source inventory. Help, version, and
preview-doctor are exercised from an unrelated clean cwd without
PYTHONPATH. This is a trusted-local loopback preview only: nothing here
validates hosting, a public service, native CARLA, macOS, or Windows.
"""

import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
import zipfile

from tools.build_portable import ROOT, SOURCE_FILES, build, read_version

EXPECTED_VERSION = "0.75.0"
PINNED_SOURCE = "729c849361b89388fab8581ec97c3824b7505e4f"
T01_INVENTORY_SHA256 = (
    "97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4"
)
T01_INVENTORY_FILES = 347
SELF_PATH = "tests/test_release_inventory.py"
RECEIPT_PATH = ROOT / "docs" / "release" / "source-receipt.md"

# Basenames that are session evidence or generated output, never release
# members. Runtime module names such as opg/receipt.py are not evidence
# files and are covered by the exact allowlist check instead.
SENSITIVE_BASENAMES = {
    ".seat-invites.json",
    "seat-invites.json",
    "session.jsonl",
    "trace.jsonl",
    "receipt.json",
    "termination.json",
    "capture-ticket.json",
    "paired-room.json",
    "practice.json",
}


def _sha256(data):
    return hashlib.sha256(data).hexdigest()


def _t01_inventory():
    """Recompute the T01 selector inventory over the working tree.

    Selector (docs/release/source-receipt.md): direct opg/*.py,
    opg/index.html, all files under tests/, tools/, examples/, and
    root-level *.md plus LICENSE. This T06 test file is excluded: it is
    release evidence added after the pin, not pinned source. Caches and
    bytecode are excluded as generated output.
    """
    selected = set()
    for path in ROOT.glob("opg/*.py"):
        selected.add(path.relative_to(ROOT).as_posix())
    selected.add("opg/index.html")
    for dirname in ("tests", "tools", "examples"):
        for path in (ROOT / dirname).rglob("*"):
            if not path.is_file():
                continue
            if "__pycache__" in path.parts or path.suffix in (".pyc", ".pyo"):
                continue
            selected.add(path.relative_to(ROOT).as_posix())
    for path in ROOT.glob("*.md"):
        selected.add(path.relative_to(ROOT).as_posix())
    selected.add("LICENSE")
    selected.discard(SELF_PATH)
    ordered = sorted(selected)
    lines = []
    for relative in ordered:
        path = ROOT / relative
        if path.is_symlink() or not path.is_file():
            raise AssertionError(f"T01 inventory entry is not a regular file: {relative}")
        lines.append(f"{_sha256(path.read_bytes())}  {relative}\n")
    inventory = "".join(lines)
    return ordered, inventory, _sha256(inventory.encode("utf-8"))


def _member_inventory(archive_path):
    """Sorted '<sha256>  <member>' inventory of one built archive."""
    with zipfile.ZipFile(archive_path) as archive:
        lines = [
            f"{_sha256(archive.read(name))}  {name}\n"
            for name in sorted(archive.namelist())
        ]
    inventory = "".join(lines)
    return inventory, _sha256(inventory.encode("utf-8"))


class TestReleaseInventory(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)
        self.first_dir = self.scratch / "first"
        self.second_dir = self.scratch / "second"
        self.clean_cwd = self.scratch / "unrelated"
        for directory in (self.first_dir, self.second_dir, self.clean_cwd):
            directory.mkdir()
        self.first = self.first_dir / "openpolicygrid.pyz"
        self.second = self.second_dir / "openpolicygrid.pyz"
        build(self.first)
        build(self.second)
        self.env = dict(os.environ)
        self.env.pop("PYTHONPATH", None)
        self.env.pop("PYTHONHOME", None)

    def invoke_clean(self, *args):
        """Run the archive from an unrelated cwd, isolated, no PYTHONPATH."""
        return subprocess.run(
            [sys.executable, "-I", str(self.first), *args],
            cwd=self.clean_cwd, env=self.env,
            capture_output=True, text=True, timeout=30,
        )

    def test_two_builds_byte_identical_and_builder_refuses_overwrite(self):
        first_bytes = self.first.read_bytes()
        second_bytes = self.second.read_bytes()
        self.assertEqual(first_bytes, second_bytes)
        self.assertEqual(_sha256(first_bytes), _sha256(second_bytes))
        with self.assertRaises(FileExistsError):
            build(self.first)
        self.assertEqual(self.first.read_bytes(), first_bytes)

    def test_documented_cli_build_twice_matches_function_build(self):
        cli_first = self.scratch / "cli-first.pyz"
        cli_second = self.scratch / "cli-second.pyz"
        for output in (cli_first, cli_second):
            result = subprocess.run(
                [sys.executable, "tools/build_portable.py", str(output)],
                cwd=ROOT, env=self.env, capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(cli_first.read_bytes(), cli_second.read_bytes())
        self.assertEqual(cli_first.read_bytes(), self.first.read_bytes())

    def test_archive_member_inventory_matches_allowlist_exactly(self):
        version = read_version(ROOT)
        expected = sorted(
            {"__main__.py", *SOURCE_FILES,
             f"openpolicygrid-{version}.dist-info/METADATA"}
        )
        with zipfile.ZipFile(self.first) as archive:
            self.assertEqual(archive.namelist(), expected)
            self.assertEqual(len(expected), len(SOURCE_FILES) + 2)
            self.assertIsNone(archive.testzip())
            for info in archive.infolist():
                self.assertEqual(info.date_time, (1980, 1, 1, 0, 0, 0), info.filename)
                self.assertEqual(info.create_system, 3, info.filename)
                self.assertEqual(info.external_attr, 0o100644 << 16, info.filename)
                self.assertEqual(info.compress_type, zipfile.ZIP_STORED, info.filename)
        inventory, digest = _member_inventory(self.first)
        second_inventory, second_digest = _member_inventory(self.second)
        self.assertEqual(inventory, second_inventory)
        self.assertEqual(digest, second_digest)
        self.assertEqual(
            [line.split("  ", 1)[1] for line in inventory.splitlines()],
            expected,
        )

    def test_archive_members_match_source_bytes_and_embedded_html(self):
        with zipfile.ZipFile(self.first) as archive:
            for name in SOURCE_FILES:
                self.assertEqual(
                    archive.read(name), (ROOT / name).read_bytes(), name,
                )
            html = archive.read("opg/index.html")
            bootstrap = archive.read("__main__.py").decode("utf-8")
        self.assertTrue(html.startswith(b"<!doctype html>"))
        self.assertIn(b"<title>OpenPolicyGrid | Crosswalk</title>", html)
        self.assertNotIn("VERSION_SENTINEL", bootstrap)
        self.assertIn(
            f'print("openpolicygrid portable {EXPECTED_VERSION}")', bootstrap,
        )
        self.assertIn("sys.version_info < (3, 10)", bootstrap)
        self.assertIn("requires Python 3.10 or newer", bootstrap)
        self.assertIn("Native CARLA is not included in the portable build.", bootstrap)

    def test_version_and_python_requirement_agree_everywhere(self):
        self.assertEqual(read_version(ROOT), EXPECTED_VERSION)
        pyproject = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
        self.assertRegex(pyproject, r'(?m)^version = "0\.75\.0"$')
        self.assertRegex(pyproject, r'(?m)^requires-python = ">=3\.10"$')
        self.assertRegex(pyproject, r"(?m)^dependencies = \[\]$")
        with zipfile.ZipFile(self.first) as archive:
            metadata = archive.read(
                f"openpolicygrid-{EXPECTED_VERSION}.dist-info/METADATA"
            ).decode("ascii")
        self.assertEqual(
            metadata,
            "Metadata-Version: 2.1\n"
            "Name: openpolicygrid\n"
            f"Version: {EXPECTED_VERSION}\n"
            "Requires-Python: >=3.10\n",
        )

    def test_no_sensitive_generated_or_source_only_files_packaged(self):
        with zipfile.ZipFile(self.first) as archive:
            names = archive.namelist()
            root_marker = str(ROOT).encode("utf-8")
            for name in names:
                self.assertFalse(name.startswith(("examples/", "tests/", "tools/", "docs/")), name)
                self.assertNotIn("__pycache__", name)
                self.assertNotIn(".git/", name)
                self.assertNotIn(Path(name).name, SENSITIVE_BASENAMES, name)
                self.assertFalse(name.endswith((".pyc", ".pyo", ".pyz", ".jsonl")), name)
                self.assertNotIn(root_marker, archive.read(name), name)
        for name in names:
            self.assertFalse(name.startswith("opg/carla_"), name)
        self.assertNotIn("opg/evidence.py", names)
        self.assertNotIn("pyproject.toml", names)
        # Examples stay source-only: present in the checkout, never packaged.
        example_files = sorted(
            path.relative_to(ROOT).as_posix()
            for path in (ROOT / "examples").rglob("*") if path.is_file()
        )
        self.assertTrue(example_files)
        for example in example_files:
            self.assertNotIn(example, names)

    def test_t01_source_inventory_tie_back(self):
        receipt = RECEIPT_PATH.read_text(encoding="utf-8")
        self.assertIn(PINNED_SOURCE, receipt)
        self.assertIn(T01_INVENTORY_SHA256, receipt)
        self.assertIn(f"Inventory files | {T01_INVENTORY_FILES}", receipt)
        ordered, _inventory, digest = _t01_inventory()
        self.assertEqual(len(ordered), T01_INVENTORY_FILES)
        self.assertEqual(digest, T01_INVENTORY_SHA256)
        inventoried = set(ordered)
        for name in SOURCE_FILES:
            self.assertIn(name, inventoried)
            path = ROOT / name
            self.assertTrue(path.is_file() and not path.is_symlink(), name)
            self.assertEqual(path.resolve(), path, name)

    def test_help_and_version_in_clean_unrelated_cwd_without_pythonpath(self):
        version = self.invoke_clean("--version")
        self.assertEqual(version.returncode, 0, version.stderr)
        self.assertEqual(
            version.stdout.strip(), f"openpolicygrid portable {EXPECTED_VERSION}",
        )
        help_result = self.invoke_clean("--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("Usage: python openpolicygrid.pyz COMMAND [OPTIONS]", help_result.stdout)
        self.assertIn("preview-doctor", help_result.stdout)
        server_help = self.invoke_clean("server", "--help")
        self.assertEqual(server_help.returncode, 0, server_help.stderr)
        self.assertIn("loopback only", server_help.stdout)
        self.assertIn("Native CARLA is not included", server_help.stdout)
        self.assertNotIn("--carla", server_help.stdout)
        doctor_help = self.invoke_clean("preview-doctor", "--help")
        self.assertEqual(doctor_help.returncode, 0, doctor_help.stderr)
        self.assertIn("without starting a room", doctor_help.stdout)
        # Help/version must not create runtime state in the clean cwd.
        self.assertEqual(list(self.clean_cwd.iterdir()), [])

    @unittest.skipUnless(os.name == "posix", "preview-doctor checks POSIX process/pipe support")
    def test_preview_doctor_in_clean_cwd_reports_ready_without_invites(self):
        session = self.clean_cwd / "preview-session"
        result = self.invoke_clean("preview-doctor", str(session))
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)
        report = json.loads(result.stdout)
        self.assertEqual(report["schema"], "opg.preview-doctor.v1")
        self.assertEqual(report["status"], "ready_for_local_preview")
        for check, outcome in report["checks"].items():
            self.assertEqual(outcome["status"], "pass", check)
        self.assertEqual(
            report["untested"],
            {"controller": "not_tested", "human_input": "not_tested",
             "browser": "not_tested", "carla": "not_tested"},
        )
        lowered = result.stdout.lower()
        self.assertNotIn("invite", lowered)
        self.assertNotIn("seat", lowered)
        # The doctor checks prerequisites only: it must not create the
        # chosen output entry or start a room.
        self.assertFalse(session.exists())
        self.assertEqual(list(self.clean_cwd.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
