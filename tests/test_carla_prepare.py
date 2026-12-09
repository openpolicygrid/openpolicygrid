"""Offline and explicitly injected read-only CARLA preparation checks."""
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.carla_plan import compile_plan, plan_digest
from opg.carla_prepare import prepare
from test_carla_preflight import CONFIG, ReadOnlyAPI

ROOT = Path(__file__).resolve().parents[1]


class CarlaPrepareTest(unittest.TestCase):
    def setUp(self):
        self.plan = compile_plan(CONFIG, car_goal_x=12, walker_goal_y=10, ticks=24)

    def test_offline_never_preflights_or_imports(self):
        with patch("opg.carla_prepare.preflight") as inspect:
            report = prepare(self.plan)
            self.assertEqual(report["mode"], "offline")
            self.assertEqual(report["status"], "offline_valid")
            self.assertEqual(report["plan_sha256"], plan_digest(self.plan))
            self.assertEqual(report["checks"], [])
            for kwargs in ({"port": 2000}, {"timeout": 1},
                           {"inspect_local": True, "port": 0},
                           {"inspect_local": True, "timeout": float("nan")}):
                with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                    prepare(self.plan, **kwargs)
            invalid = dict(self.plan, horizon_ticks=0)
            with self.assertRaises(ValueError):
                prepare(invalid, inspect_local=True)
            inspect.assert_not_called()

    def test_fake_loopback_only_and_sanitized(self):
        api = ReadOnlyAPI()
        report = prepare(self.plan, inspect_local=True, port=2070, timeout=1.25,
                         carla_module=api.module())
        self.assertEqual(report["status"], "metadata_checks_passed")
        self.assertEqual(api.calls[:2], [("client", "127.0.0.1", 2070), ("timeout", 1.25)])
        self.assertIn({"check": "walker_ground_support", "status": "unverified"}, report["checks"])
        self.assertNotIn("TestTown", json.dumps(report))
        api.server_version = "/private/mismatch"
        failed = prepare(self.plan, inspect_local=True, carla_module=api.module())
        self.assertEqual(failed["status"], "failed")
        self.assertNotIn("/private/mismatch", json.dumps(failed))

    def test_cli_offline_and_unknown_flags_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "private-name.json"
            path.write_text(json.dumps(self.plan), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.carla_prepare", str(path)]
            result = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=4)
            self.assertEqual(result.returncode, 0)
            self.assertEqual(json.loads(result.stdout)["status"], "offline_valid")
            for flags in (("--port", "2001"), ("--host", "127.0.0.1"), ("--execute",),
                          ("--inspec",), ("--timeout", "1")):
                result = subprocess.run(cmd + list(flags), cwd=ROOT, text=True,
                                        capture_output=True, timeout=4)
                self.assertEqual(result.returncode, 2)
                self.assertFalse(result.stdout)
            path.write_bytes(b" " * 32769)
            result = subprocess.run(cmd, cwd=ROOT, text=True, capture_output=True, timeout=4)
            self.assertEqual(result.returncode, 2)
            self.assertNotIn(str(path), result.stderr)


if __name__ == "__main__":
    unittest.main()
