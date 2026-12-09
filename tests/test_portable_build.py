"""Smoke test the portable deliverable in a directory with no source checkout."""

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import sys
import tempfile
import unittest
from urllib.request import ProxyHandler, build_opener
import zipfile

from opg.client import LiveClient
from tools.build_portable import ROOT, SOURCE_FILES, build, read_version


@unittest.skipUnless(os.name == "posix", "portable subprocess smoke requires POSIX")
class TestPortableBuild(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.cwd = Path(scratch.name)
        self.archive = self.cwd / "portable app.pyz"
        build(self.archive)
        self.env = dict(os.environ)
        self.env.pop("PYTHONPATH", None)
        self.env.pop("PYTHONHOME", None)

    def command(self, *args):
        # Relative archive path with spaces exercises absolute child reentry.
        return [sys.executable, "-I", self.archive.name, *args]

    def invoke(self, *args):
        return subprocess.run(self.command(*args), cwd=self.cwd, env=self.env,
                              capture_output=True, text=True, timeout=20)

    def test_reproducible_members_and_version(self):
        second = self.cwd / "second.pyz"
        build(second)
        self.assertEqual(self.archive.read_bytes(), second.read_bytes())
        with self.assertRaises(FileExistsError):
            build(second)
        version = read_version(ROOT)
        with zipfile.ZipFile(self.archive) as archive:
            expected = {"__main__.py", *SOURCE_FILES,
                        f"openpolicygrid-{version}.dist-info/METADATA"}
            self.assertEqual(archive.namelist(), sorted(expected))
            self.assertIsNone(archive.testzip())
            self.assertNotIn("opg/carla_engine.py", archive.namelist())
            self.assertNotIn("opg/evidence.py", archive.namelist())
        result = self.invoke("--version")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), f"openpolicygrid portable {version}")

    def test_unavailable_commands_and_carla_abbreviations_rejected(self):
        for args in (("carla-preflight",), ("paired-pack",), ("encounter",),
                     ("encounter-plan",), ("encounter-study",), ("study",),
                     ("server", "--carla-config=local.json"),
                     ("server", "--carla-host", "localhost"),
                     ("server", "--carla-c", "local.json"),
                     ("server", "--c", "local.json")):
            with self.subTest(args=args):
                result = self.invoke(*args)
                self.assertEqual(result.returncode, 2, result.stderr)
                self.assertIn("unavailable in the portable build", result.stderr)
        self.assertFalse((self.cwd / "session.jsonl").exists())
        help_result = self.invoke("server", "--help")
        self.assertEqual(help_result.returncode, 0, help_result.stderr)
        self.assertNotIn("--carla", help_result.stdout)

    @contextmanager
    def running_server(self, *options):
        with subprocess.Popen(self.command("server", "--port=0", "--paired-start", *options),
                              cwd=self.cwd, env=self.env, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True) as child:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=10), "no server readiness line")
                    line = child.stdout.readline()
                if not line:
                    self.fail(f"server exited before readiness: {child.stderr.read()}")
                match = re.search(r"http://127\.0\.0\.1:(\d+)/", line)
                self.assertIsNotNone(match, line)
                yield match[0], match[1]
            finally:
                if child.poll() is None:
                    child.terminate()
                try:
                    child.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()

    def test_serves_embedded_page_and_room_readers(self):
        with self.running_server() as (url, port):
            opener = build_opener(ProxyHandler({}))
            with opener.open(url, timeout=5) as response:
                self.assertEqual(response.headers.get_content_type(), "text/html")
                self.assertEqual(response.read(), (ROOT / "opg/index.html").read_bytes())
            self.assertFalse((self.cwd / "opg").exists())
            for command in ("room-status", "room-check"):
                result = self.invoke(command, "--port", port)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIsInstance(json.loads(result.stdout), dict)

    def test_archive_strict_two_seat_timeout_and_verification(self):
        runnable = self.invoke("paired-room", "pair-output", "--seconds", "0.4",
                               "--strict-paired-continuity")
        self.assertEqual(runnable.returncode, 0, runnable.stderr or runnable.stdout)
        self.assertIn("127.0.0.1", runnable.stdout)
        summary = json.loads((self.cwd / "pair-output" / "paired-room.json").read_bytes())
        self.assertEqual(summary["status"], "no_started_trial_recorded")
        self.assertEqual(summary["frame_rows"], 0)
        verified = self.invoke("termination-verify", "pair-output/trace.jsonl",
                               "pair-output/receipt.json", "pair-output/termination.json")
        self.assertEqual(verified.returncode, 0, verified.stderr or verified.stdout)
        report = json.loads(verified.stdout)
        self.assertEqual((report["stage"], report["reason"]), ("staging", "graceful_stop"))

    def test_archive_reports_on_recorded_paired_trial(self):
        with subprocess.Popen(
            self.command("practice", "recording", "--human-role", "car",
                         "--example-peer", "--seconds", "3", "--save-first-capture"),
            cwd=self.cwd, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        ) as child:
            try:
                with selectors.DefaultSelector() as selector:
                    selector.register(child.stdout, selectors.EVENT_READ)
                    self.assertTrue(selector.select(timeout=10), "no practice readiness line")
                    line = child.stdout.readline()
                match = re.search(r"http://127\.0\.0\.1:\d+/", line)
                self.assertIsNotNone(match, line)
                # Exercise the actual local room via the HTTP client. This is not a browser test.
                car = LiveClient("car", url=match[0])
                car.join()
                self.assertTrue(car.ready({"steer": 0, "throttle": 0, "brake": 1}))
                # Leave both roles in place until practice stops the room.
                stdout, stderr = child.communicate(timeout=10)
                self.assertEqual(child.returncode, 0, stderr or stdout)
            finally:
                if child.poll() is None:
                    child.terminate()
                    try:
                        child.wait(timeout=5)
                    except subprocess.TimeoutExpired:
                        child.kill()
                        child.wait()

        output = self.cwd / "recording"
        practice_report = json.loads((output / "practice.json").read_bytes())
        self.assertEqual(practice_report["capture_status"], "saved")
        trace = output / "trace.jsonl"
        ticket_path = output / "capture-ticket.json"
        raw_ticket = ticket_path.read_bytes()
        trace_arg = str(trace.relative_to(self.cwd))
        ticket_arg = str(ticket_path.relative_to(self.cwd))
        ticket = json.loads(raw_ticket)
        trace_bytes = trace.read_bytes()
        frame = trace_bytes.splitlines(keepends=True)[ticket["tick"]]
        self.assertEqual(hashlib.sha256(frame).hexdigest(), ticket["frame_sha256"])

        audit = self.invoke("trial-audit", trace_arg, "--receipt", "recording/receipt.json")
        self.assertEqual(audit.returncode, 0, audit.stderr or audit.stdout)
        report = json.loads(audit.stdout)
        self.assertEqual(report["status"], "paired_start_recorded")
        self.assertEqual(report["first_simulation_tick"], 1)
        self.assertEqual(report["receipt_status"], "matches_local_clean_stop")
        resolved = self.invoke("capture-resolve", trace_arg, ticket_arg, "--seed", "5", "--ticks", "12")
        self.assertEqual(resolved.returncode, 0, resolved.stderr)
        report = json.loads(resolved.stdout)
        self.assertEqual(report["tick"], ticket["tick"])
        self.assertEqual(report["trace_sha256"], hashlib.sha256(trace_bytes).hexdigest())
        self.assertNotIn(str(self.cwd), resolved.stdout)

        study_args = ("capture-study", trace_arg, ticket_arg, "--role", "car",
                      "--baseline", "yield", "--candidate", "assertive", "--fixed", "walk",
                      "--seed", "5", "--ticks", "12")
        study = self.invoke(*study_args)
        self.assertEqual(study.returncode, 0, study.stderr)
        payload = json.loads(study.stdout)
        self.assertEqual(payload["ticket"], ticket)
        self.assertEqual(payload["trace_sha256"], report["trace_sha256"])
        self.assertEqual(payload["scenario_sha256"], report["scenario_sha256"])
        study_path = self.cwd / "study.json"
        study_path.write_text(study.stdout, encoding="utf-8")
        rendered = self.invoke("encounter-report", study_path.name, "report.html")
        self.assertEqual(rendered.returncode, 0, rendered.stderr)
        html = (self.cwd / "report.html").read_text(encoding="utf-8")
        self.assertIn(f"Capture ticket: recorded tick {ticket['tick']}.", html)
        self.assertIn("Seed 5 · Horizon 12 ticks · 1 selected starts", html)
        self.assertIn(payload["plan_sha256"], html)
        self.assertIn("Exploratory, kinematic results only.", html)
        self.assertNotRegex(html, r"(?i)<(?:script|link|iframe|img|object)\b|(?:src|href)\s*=|url\s*\(")
        self.assertNotIn(str(self.cwd), html)
        self.assertFalse((self.cwd / "opg").exists())

        ticket["frame_sha256"] = "0" * 64
        ticket_path.write_text(json.dumps(ticket), encoding="utf-8")
        mismatch = self.invoke("capture-resolve", trace_arg, ticket_arg)
        self.assertNotEqual(mismatch.returncode, 0)
        self.assertEqual(mismatch.stdout, "")
        refused = self.invoke(*study_args)
        self.assertNotEqual(refused.returncode, 0)
        self.assertEqual(refused.stdout, "")

    def test_practice_runs_both_children_and_saves_staging_receipt(self):
        spec = self.cwd / "peer.json"
        spec.write_text(json.dumps({
            "schema": "opg.rules.v1", "role": "walker", "rules": [],
            "fallback": {"dx": 0, "dy": 0, "speed": 0},
        }), encoding="utf-8")
        result = self.invoke("practice", "recording", "--human-role", "car",
                             "--peer-spec", spec.name, "--seconds", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads((self.cwd / "recording/practice.json").read_bytes())
        self.assertEqual(report["status"], "no_started_trial_recorded")
        self.assertEqual(report["frame_rows"], 0)
        self.assertEqual(report["receipt_status"], "matches_local_clean_stop")
        self.assertTrue((self.cwd / "recording/receipt.json").is_file())

    def test_practice_runs_bundled_peer_without_source_checkout(self):
        result = self.invoke("practice", "built-in-demo", "--human-role", "car",
                             "--example-peer", "--seconds", "2")
        self.assertEqual(result.returncode, 0, result.stderr)
        output = self.cwd / "built-in-demo"
        report = json.loads((output / "practice.json").read_bytes())
        self.assertEqual(report["status"], "no_started_trial_recorded")
        self.assertEqual(report["receipt_status"], "matches_local_clean_stop")
        spec = json.loads((output / "peer-spec.json").read_bytes())
        self.assertEqual(spec["role"], "walker")


if __name__ == "__main__":
    unittest.main()
