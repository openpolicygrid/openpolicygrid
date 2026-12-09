"""Runtime integration against an isolated synthetic zipapp."""
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
from urllib.request import urlopen
from zipfile import ZipFile

from opg import portable_runtime
from opg.client import LiveClient

_ROOT = Path(__file__).resolve().parents[1]
_BOOTSTRAP = """\
from pathlib import Path
from opg.portable_runtime import set_archive_path
from opg.__main__ import main

set_archive_path(Path(__file__).parent.resolve())
raise SystemExit(main())
"""


class PortableRuntimeTests(unittest.TestCase):
    def test_source_commands_and_explicit_archive_registration(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(portable_runtime, "_archive", None):
            self.assertEqual(portable_runtime.opg_command(), [sys.executable, "-m", "opg"])
            with self.assertRaises(ValueError):
                portable_runtime.set_archive_path("relative.pyz")
            with self.assertRaises(ValueError):
                portable_runtime.set_archive_path(Path(tmp))
            archive = Path(tmp) / "runtime with spaces.pyz"
            archive.touch()
            with patch.dict(os.environ, {"OPG_ARCHIVE_PATH": str(archive)}):
                self.assertEqual(portable_runtime.opg_command(), [sys.executable, "-m", "opg"])
            portable_runtime.set_archive_path(archive)
            self.assertEqual(portable_runtime.opg_command(), [sys.executable, str(archive.resolve())])

    @unittest.skipUnless(os.name == "posix", "practice requires POSIX signals")
    def test_clean_cwd_practice_serves_packaged_page_and_launches_live_rule(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "runtime with spaces.pyz"
            clean_cwd = root / "clean"
            clean_cwd.mkdir()
            page = _ROOT / "opg" / "index.html"
            with ZipFile(archive, "w") as zipped:
                zipped.writestr("__main__.py", _BOOTSTRAP)
                for path in sorted((_ROOT / "opg").glob("*.py")) + [page]:
                    zipped.write(path, path.relative_to(_ROOT).as_posix())
            env = os.environ.copy()
            env.pop("PYTHONPATH", None)
            env["PYTHONNOUSERSITE"] = "1"
            command = [
                sys.executable, "-S", str(archive), "practice", "saved",
                "--human-role", "car", "--peer-spec",
                str(_ROOT / "examples" / "walker_rule_policy.json"), "--seconds", "10",
            ]
            with subprocess.Popen(command, cwd=clean_cwd, env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as process:
                try:
                    line = process.stdout.readline()
                    match = re.search(r"http://127\.0\.0\.1:[0-9]+/", line)
                    self.assertIsNotNone(match, line)
                    url = match[0]
                    with urlopen(url, timeout=2) as response:
                        self.assertEqual(response.headers.get_content_type(), "text/html")
                        self.assertEqual(response.read(), page.read_bytes())
                    with LiveClient("car", mode="manual", url=url) as surrogate:
                        surrogate.ready({"throttle": .1, "steer": 0, "brake": 0})
                        deadline = time.monotonic() + 4
                        while surrogate.trial_status()["phase"] != "running":
                            self.assertLess(time.monotonic(), deadline, "live-rule child did not pair")
                            surrogate.observe()
                            time.sleep(.025)
                    process.send_signal(signal.SIGINT)
                    _, error = process.communicate(timeout=8)
                    self.assertEqual(process.returncode, 0, error)
                    report = json.loads((clean_cwd / "saved" / "practice.json").read_text())
                    self.assertEqual(report["status"], "paired_start_recorded")
                    self.assertEqual(report["receipt_status"], "matches_local_clean_stop")
                finally:
                    if process.poll() is None:
                        process.send_signal(signal.SIGTERM)
                        try:
                            process.communicate(timeout=8)
                        except subprocess.TimeoutExpired:
                            process.kill()
                            process.communicate()
