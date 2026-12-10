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
T01_ARCHIVE_SHA256 = (
    "d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b"
)
# Current receipt (T11, 2026-12-08): intentional pinned-file changes
# opg/index.html and tests/browser_controls_harness.cjs. Renewal rule:
# docs/release/source-receipt.md, "Receipt renewal".
CURRENT_SOURCE_COMMIT = "909f5b7"
CURRENT_INVENTORY_SHA256 = (
    "855c7ea9878ca7d042a6693eb9b5950ff2e3efad4f6898843d840bea1b2172db"
)
CURRENT_ARCHIVE_SHA256 = (
    "d8ee4ae249f22c9509cd8032c78d79d794e61ee4700ed2ed528eda95269ad902"
)
CURRENT_ARCHIVE_SIZE = 557901
CURRENT_MEMBER_SHA256 = (
    "c70593422e615a29a97aea52b7673a22fb5d0aef0c868ff9640e9821902c86df"
)
CURRENT_CHANGED_PINNED_PATHS = (
    "opg/carla_compare.py",
    "opg/carla_episode_check.py",
    "opg/carla_plan.py",
    "opg/carla_preflight.py",
    "opg/index.html",
    "tests/browser_controls_harness.cjs",
    "tests/test_carla_compare.py",
    "tests/test_carla_episode_check.py",
    "tests/test_carla_plan.py",
    "tests/test_carla_preflight.py",
)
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


def _is_t01_selected(relative):
    """T01 selector predicate (docs/release/source-receipt.md).

    Direct opg/*.py, opg/index.html, all files under tests/, tools/,
    examples/, and root-level *.md plus LICENSE. Caches and bytecode
    are generated output, never selected.
    """
    parts = Path(relative).parts
    if "__pycache__" in parts or Path(relative).suffix in (".pyc", ".pyo"):
        return False
    if relative in ("opg/index.html", "LICENSE"):
        return True
    if len(parts) == 2 and parts[0] == "opg" and relative.endswith(".py"):
        return True
    if parts and parts[0] in ("tests", "tools", "examples"):
        return True
    return len(parts) == 1 and relative.endswith(".md")


def _pinned_t01_paths():
    """T01-selected tracked paths at the pinned source commit.

    The path set comes from `git ls-tree` at PINNED_SOURCE, never from
    the current filesystem, so files added after the pin (this T06
    test, T05's room-contract test, any later evidence) cannot enter
    the inventory. Requires the pinned commit to be present in this
    checkout's Git history.
    """
    result = subprocess.run(
        ["git", "-C", str(ROOT), "ls-tree", "-r", "-z", "--name-only",
         PINNED_SOURCE],
        capture_output=True, timeout=30,
    )
    if result.returncode != 0:
        raise AssertionError(
            f"pinned commit {PINNED_SOURCE} is not available in this "
            f"checkout's Git history: {result.stderr.decode('utf-8', 'replace')}"
        )
    tracked = [
        entry.decode("utf-8")
        for entry in result.stdout.split(b"\0") if entry
    ]
    return sorted(path for path in tracked if _is_t01_selected(path))


def _t01_inventory(candidate_paths=None, byte_overrides=None):
    """Hash current checkout bytes for the pinned T01 path set.

    candidate_paths defaults to the pinned set; any candidate outside
    the pinned set (a post-pin addition) is ignored. byte_overrides
    maps a pinned path to replacement bytes, or to None to simulate a
    missing file; tests use it to prove tampering is detected without
    modifying the real tree. A missing or nonregular pinned path is a
    failure.
    """
    pinned = _pinned_t01_paths()
    pinned_set = set(pinned)
    if candidate_paths is None:
        ordered = pinned
    else:
        ordered = sorted(p for p in candidate_paths if p in pinned_set)
    overrides = byte_overrides or {}
    lines = []
    for relative in ordered:
        if relative in overrides:
            data = overrides[relative]
            if data is None:
                raise AssertionError(f"T01 inventory entry is missing: {relative}")
        else:
            path = ROOT / relative
            if path.is_symlink() or not path.is_file():
                raise AssertionError(
                    f"T01 inventory entry is missing or not a regular file: {relative}"
                )
            data = path.read_bytes()
        lines.append(f"{_sha256(data)}  {relative}\n")
    inventory = "".join(lines)
    return ordered, inventory, _sha256(inventory.encode("utf-8"))


def _historical_t01_inventory():
    """Hash Git blob bytes at the pin for the pinned T01 path set."""
    lines = []
    for relative in _pinned_t01_paths():
        result = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "blob",
             f"{PINNED_SOURCE}:{relative}"],
            capture_output=True, timeout=30,
        )
        if result.returncode != 0:
            raise AssertionError(
                f"pinned blob unavailable for {relative}: "
                f"{result.stderr.decode('utf-8', 'replace')}"
            )
        lines.append(f"{_sha256(result.stdout)}  {relative}\n")
    inventory = "".join(lines)
    return inventory, _sha256(inventory.encode("utf-8"))


def _assert_packaged_within_pinned(packaged):
    """Fail if any packaged source lies outside the pinned T01 set."""
    pinned_set = set(_pinned_t01_paths())
    outside = sorted(name for name in packaged if name not in pinned_set)
    if outside:
        raise AssertionError(
            f"packaged source outside the pinned T01 set: {outside}"
        )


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
        # Two-receipt model (Sol ruling 2026-12-08): the historical
        # T01 receipt is verified against Git blob bytes at the pin;
        # the current receipt binds the working tree after intentional
        # pinned-file changes. See docs/release/source-receipt.md.
        receipt = RECEIPT_PATH.read_text(encoding="utf-8")
        self.assertIn(PINNED_SOURCE, receipt)
        self.assertIn(T01_INVENTORY_SHA256, receipt)
        self.assertIn(T01_ARCHIVE_SHA256, receipt)
        self.assertIn(f"Inventory files | {T01_INVENTORY_FILES}", receipt)
        self.assertIn(CURRENT_INVENTORY_SHA256, receipt)
        self.assertIn(CURRENT_ARCHIVE_SHA256, receipt)
        self.assertIn(CURRENT_MEMBER_SHA256, receipt)
        for changed in CURRENT_CHANGED_PINNED_PATHS:
            self.assertIn(changed, receipt)
        pinned = _pinned_t01_paths()
        self.assertEqual(len(pinned), T01_INVENTORY_FILES)
        self.assertNotIn(SELF_PATH, pinned)
        _hist_inventory, hist_digest = _historical_t01_inventory()
        self.assertEqual(hist_digest, T01_INVENTORY_SHA256)
        ordered, _inventory, digest = _t01_inventory()
        self.assertEqual(ordered, pinned)
        self.assertEqual(len(ordered), T01_INVENTORY_FILES)
        self.assertEqual(digest, CURRENT_INVENTORY_SHA256)
        changed = tuple(
            relative for relative in pinned
            if _sha256((ROOT / relative).read_bytes())
            != _sha256(subprocess.run(
                ["git", "-C", str(ROOT), "cat-file", "blob",
                 f"{PINNED_SOURCE}:{relative}"],
                capture_output=True, timeout=30, check=True,
            ).stdout)
        )
        self.assertEqual(changed, CURRENT_CHANGED_PINNED_PATHS)
        _assert_packaged_within_pinned(SOURCE_FILES)
        for name in SOURCE_FILES:
            path = ROOT / name
            self.assertTrue(path.is_file() and not path.is_symlink(), name)
            self.assertEqual(path.resolve(), path, name)

    def test_historical_archive_rebuilds_from_pin(self):
        export = self.scratch / "pin-export"
        export.mkdir()
        archive_tar = subprocess.run(
            ["git", "-C", str(ROOT), "archive", PINNED_SOURCE],
            capture_output=True, timeout=60,
        )
        self.assertEqual(archive_tar.returncode, 0, archive_tar.stderr)
        untar = subprocess.run(
            ["tar", "-x", "-C", str(export)],
            input=archive_tar.stdout, capture_output=True, timeout=60,
        )
        self.assertEqual(untar.returncode, 0, untar.stderr)
        output = self.scratch / "historical.pyz"
        built = subprocess.run(
            [sys.executable, "tools/build_portable.py", str(output)],
            cwd=export, env=self.env, capture_output=True, text=True,
            timeout=60,
        )
        self.assertEqual(built.returncode, 0, built.stderr)
        self.assertEqual(_sha256(output.read_bytes()), T01_ARCHIVE_SHA256)

    def test_current_archive_matches_current_receipt(self):
        for archive_path in (self.first, self.second):
            data = archive_path.read_bytes()
            self.assertEqual(_sha256(data), CURRENT_ARCHIVE_SHA256)
            self.assertEqual(len(data), CURRENT_ARCHIVE_SIZE)
            _inventory, member_digest = _member_inventory(archive_path)
            self.assertEqual(member_digest, CURRENT_MEMBER_SHA256)

    def test_post_pin_addition_leaves_tie_back_unchanged(self):
        pinned = _pinned_t01_paths()
        # Post-pin evidence files (this test, T05's room-contract test,
        # a hypothetical later addition) are not tracked at the pin, so
        # adding them to the candidate set cannot move the digest.
        candidates = pinned + [
            SELF_PATH,
            "tests/test_room_contract_snapshot.py",
            "tests/test_post_pin_addition_simulation.py",
        ]
        ordered, _inventory, digest = _t01_inventory(candidate_paths=candidates)
        self.assertEqual(ordered, pinned)
        self.assertEqual(len(ordered), T01_INVENTORY_FILES)
        self.assertEqual(digest, CURRENT_INVENTORY_SHA256)

    def test_pinned_byte_change_or_missing_file_fails_tie_back(self):
        _ordered, _inventory, digest = _t01_inventory(
            byte_overrides={"opg/engine.py": b"tampered pinned bytes\n"},
        )
        self.assertNotEqual(digest, CURRENT_INVENTORY_SHA256)
        with self.assertRaises(AssertionError):
            _t01_inventory(byte_overrides={"opg/engine.py": None})
        with self.assertRaises(AssertionError):
            _assert_packaged_within_pinned(
                [*SOURCE_FILES, "opg/not_in_pinned_source.py"],
            )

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
