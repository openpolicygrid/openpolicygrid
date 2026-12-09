"""Exercise the shared CLI rather than each module's parser separately."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]


def cli(*args):
    return subprocess.run(
        [sys.executable, "-m", "opg", *map(str, args)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )


class CLITest(unittest.TestCase):
    def test_top_level_help_lists_public_commands(self):
        implicit = cli()
        explicit = cli("--help")
        self.assertEqual(implicit.returncode, 0, implicit.stderr)
        self.assertEqual(explicit.returncode, 0, explicit.stderr)
        self.assertEqual(implicit.stdout, explicit.stdout)
        for command in ("server", "policy", "replay", "evaluate", "encounter",
                        "compare-view", "trace-audit", "receipt", "evidence", "evidence-verify",
                        "timing", "study",
                        "scenario-suite", "carla-preflight", "local-demo"):
            self.assertIn(command, explicit.stdout)

    def test_child_flags_and_cli_errors_keep_original_behavior(self):
        help_result = cli("server", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("usage: opg server", help_result.stdout)
        self.assertIn("--carla-config", help_result.stdout)
        comparison_help = cli("compare-view", "--help")
        self.assertEqual(comparison_help.returncode, 0, comparison_help.stderr)
        self.assertIn("usage: opg compare-view", comparison_help.stdout)
        audit_help = cli("trace-audit", "--help")
        self.assertEqual(audit_help.returncode, 0, audit_help.stderr)
        self.assertIn("usage: opg trace-audit", audit_help.stdout)
        for command in ("receipt", "evidence", "evidence-verify", "scenario-suite"):
            with self.subTest(command=command):
                child_help = cli(command, "--help")
                self.assertEqual(child_help.returncode, 0, child_help.stderr)
                self.assertIn(f"usage: opg {command}", child_help.stdout)
        self.assertEqual(cli("nonexistent").returncode, 2)
        self.assertEqual(cli("server", "--port", "not-an-integer").returncode, 2)

    def test_evaluate_output_matches_original_module(self):
        arguments = ("example", "--seed", "7")
        through_cli = cli("evaluate", *arguments)
        original = subprocess.run(
            [sys.executable, "-m", "opg.evaluate", *arguments],
            cwd=ROOT, capture_output=True, text=True, check=True, timeout=15,
        )
        self.assertEqual(through_cli.returncode, 0, through_cli.stderr)
        self.assertEqual(through_cli.stdout, original.stdout)
        self.assertEqual(json.loads(through_cli.stdout)["seed"], 7)

    def test_replay_uses_bundled_page(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            output = Path(directory) / "playback.html"
            frame = {
                "tick": 1, "backend": "kinematic-dev", "state": {},
                "events": [], "actors": [],
            }
            trace.write_text(
                json.dumps({"schema": 1, "type": "manifest"}) + "\n"
                + json.dumps(frame) + "\n",
                encoding="utf-8",
            )
            result = cli("replay", trace, output)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("Recorded states only", output.read_text(encoding="utf-8"))

    def test_trace_audit_dispatch_and_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            road = {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
            header = dict(schema=1, type="manifest", backend="kinematic-dev",
                          step_seconds=0.05, road=road)
            row = dict(tick=1, backend="kinematic-dev", road=road, actors=[],
                       applied={}, events=[])
            trace.write_text("\n".join(map(json.dumps, (header, row))) + "\n", encoding="utf-8")
            result = cli("trace-audit", trace)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(json.loads(result.stdout)["structurally_usable"])
            trace.write_bytes(b"not JSON\n")
            result = cli("trace-audit", trace)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertFalse(json.loads(result.stdout)["structurally_usable"])
            self.assertEqual(cli("trace-audit", trace.with_name("missing.jsonl")).returncode, 2)

    def test_scenario_suite_dispatches_example_and_run(self):
        example = cli("scenario-suite", "example", "--role", "walker")
        self.assertEqual(example.returncode, 0, example.stderr)
        with tempfile.TemporaryDirectory() as directory:
            manifest = Path(directory) / "suite.json"
            manifest.write_text(example.stdout, encoding="utf-8")
            result = cli("scenario-suite", "run", manifest)
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["physics_contact"], "unavailable")
        self.assertGreater(report["summary"]["case_count"], 0)

    def test_receipt_dispatch_and_exit_status(self):
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            receipt = Path(directory) / "stop.json"
            raw = b'{"schema":1,"type":"manifest"}\n{"tick":1}\n'
            trace.write_bytes(raw)
            receipt.write_text(json.dumps({
                "receipt_schema": 1,
                "kind": "opg_room_clean_stop",
                "trace_sha256": hashlib.sha256(raw).hexdigest(),
                "ticks": 1,
            }), encoding="utf-8")
            result = cli("receipt", trace, receipt)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads(result.stdout)
            self.assertEqual(report["status"], "matches_local_clean_stop")
            self.assertEqual(report["sensor_completeness"], "unverified")
            trace.write_bytes(raw.replace(b'{"tick":1}', b'{"tick": 1}'))
            result = cli("receipt", trace, receipt)
            self.assertEqual(result.returncode, 1, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "does_not_match")
            result = cli("receipt", trace, receipt.with_name("missing.json"))
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertEqual(json.loads(result.stdout)["status"], "unavailable")

    def test_evidence_dispatches_receipt_option(self):
        help_result = cli("evidence", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertIn("--receipt", help_result.stdout)
        with tempfile.TemporaryDirectory() as directory:
            trace = Path(directory) / "trace.jsonl"
            receipt = Path(directory) / "stop.json"
            output = Path(directory) / "evidence"
            road = {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
            header = dict(schema=1, type="manifest", backend="kinematic-dev",
                          step_seconds=0.05, road=road)
            row = dict(tick=1, backend="kinematic-dev", road=road, actors=[],
                       applied={}, events=[])
            raw = ("\n".join(map(json.dumps, (header, row))) + "\n").encode("utf-8")
            trace.write_bytes(raw)
            receipt.write_text(json.dumps({
                "receipt_schema": 1,
                "kind": "opg_room_clean_stop",
                "trace_sha256": hashlib.sha256(raw).hexdigest(),
                "ticks": 1,
            }), encoding="utf-8")
            result = cli("evidence", trace, output, "--receipt", receipt)
            self.assertEqual(result.returncode, 0, result.stderr)
            manifest = json.loads(result.stdout)
            self.assertEqual(manifest["sections"]["clean_stop_receipt"], "included")
            report = json.loads((output / "clean-stop-verification.json").read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "matches_local_clean_stop")
            self.assertEqual(report["sensor_completeness"], "unverified")

            verified = cli("evidence-verify", output)
            self.assertEqual(verified.returncode, 0, verified.stderr)
            verification = json.loads(verified.stdout)
            self.assertEqual(verification["status"], "matches_manifest")
            self.assertFalse(verification["manifest_authenticity_verified"])
            self.assertFalse(verification["sensor_completeness_verified"])
            (output / "clean-stop-verification.json").write_text("{}\n", encoding="utf-8")
            altered = cli("evidence-verify", output)
            self.assertEqual(altered.returncode, 1, altered.stderr)
            self.assertEqual(json.loads(altered.stdout)["status"], "invalid_bundle")


if __name__ == "__main__":
    unittest.main()
