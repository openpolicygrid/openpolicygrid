"""Isolated zipapp smoke test using scripted HTTP clients, not a browser."""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from opg.client import LiveClient
from tools.build_portable import build

_CONTROLLER = """
import json
import sys

throttle, count = float(sys.argv[1]), int(sys.argv[2])
observed = 0
for tick, raw in enumerate(sys.stdin):
    request = json.loads(raw)
    assert request['schema'] == 'opg.policy-stdio.v1' and request['type'] == 'observation'
    assert request['tick'] == tick and request['request_id'] == tick + 1
    assert request['role'] == 'car' and 'id' not in request['ego']
    reply = {key: request[key] for key in ('schema', 'request_id', 'tick', 'role')}
    reply.update(type='action', action={'steer': 0, 'throttle': throttle, 'brake': int(not throttle)})
    print(json.dumps(reply), flush=True)
    observed += 1
assert observed == count
"""


def _json(path):
    return json.loads(path.read_bytes())


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux isolated zipapp protocol smoke")
class PortableCapturePolicyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        workspace = Path(temporary.name)
        self.cwd = workspace / "empty runtime"
        self.cwd.mkdir()
        # Keep the archive out of the working directory, with a relative path
        # containing spaces; child room reentry must locate the same archive.
        self.archive = workspace / "portable app.pyz"
        build(self.archive)
        self.env = dict(os.environ)
        self.env.pop("PYTHONPATH", None)
        self.env.pop("PYTHONHOME", None)

    def command(self, *args):
        return [sys.executable, "-I", str(Path("..") / self.archive.name), *args]

    def invoke(self, *args):
        return subprocess.run(self.command(*args), cwd=self.cwd, env=self.env,
                              capture_output=True, text=True, timeout=10)

    def capture_case(self):
        log, err = self.cwd / "launcher.log", self.cwd / "launcher.err"
        with log.open("wb") as stdout, err.open("wb") as stderr:
            process = subprocess.Popen(
                self.command("capture-policy-room", "session", "--role", "car",
                             "--fixed", "walk", "--baseline-label", "stop",
                             "--candidate-label", "go", "--seed", "7", "--ticks", "25",
                             "--seconds", "8"),
                cwd=self.cwd, env=self.env, stdout=stdout, stderr=stderr,
            )
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    url = re.search(r"http://127\.0\.0\.1:\d+/", log.read_text())
                    if url is not None:
                        break
                    self.assertIsNone(process.poll(), err.read_text())
                    time.sleep(.02)
                else:
                    self.fail("Portable capture room did not announce readiness")

                car = LiveClient("car", mode="manual", url=url[0], timeout=.5)
                walker = LiveClient("walker", mode="policy", url=url[0], timeout=.5)
                car.join()
                walker.join()
                car.ready({"steer": 0, "throttle": .2, "brake": 0})
                walker.ready({"dx": 0, "dy": 1, "speed": 1})
                deadline = time.monotonic() + 2
                while walker.trial_status()["tick"] < 15:
                    self.assertLess(time.monotonic(), deadline, "portable paired room never recorded ticks")
                    car.observe()
                    walker.observe()
                    time.sleep(.015)
                # Keep both scripted clients joined while the launcher handles
                # SIGINT as the expected stop and validates the saved case.
                process.send_signal(signal.SIGINT)
                self.assertEqual(process.wait(timeout=8), 0, log.read_text() + err.read_text())
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=7)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)
        directory = self.cwd / "session"
        summary = _json(directory / "capture-policy-room.json")
        self.assertEqual(summary["status"], "case_created")
        self.assertEqual(summary["recording_status"], "paired_start_recorded")
        self.assertEqual(summary["capture_status"], "saved")
        self.assertEqual(stat.S_IMODE(directory.stat().st_mode), 0o700)
        case = directory / "case"
        self.assertTrue(case.is_dir())
        self.assertEqual(stat.S_IMODE(case.stat().st_mode), 0o700)
        return directory, case, summary

    def offline_arm(self, arm, case):
        result = self.cwd / f"{arm}.json"
        req_read, req_write = os.pipe()
        reply_read, reply_write = os.pipe()
        controller = bridge = None
        try:
            try:
                controller = subprocess.Popen(
                    [sys.executable, "-I", "-c", _CONTROLLER,
                     "0" if arm == "baseline" else "1", "25"],
                    cwd=self.cwd, env=self.env, stdin=req_read, stdout=reply_write,
                    stderr=subprocess.PIPE, text=True,
                )
                bridge = subprocess.Popen(
                    self.command("policy-offline", "car", str(case / "scenario.json"), str(result),
                                 "--plan", str(case / "plan.json"), "--arm", arm),
                    cwd=self.cwd, env=self.env, stdin=reply_read, stdout=req_write,
                    stderr=subprocess.PIPE, text=True,
                )
            finally:
                for fd in (req_read, req_write, reply_read, reply_write):
                    os.close(fd)
            _, bridge_error = bridge.communicate(timeout=10)
            _, controller_error = controller.communicate(timeout=3)
            self.assertEqual(bridge.returncode, 0, bridge_error + controller_error)
            self.assertEqual(controller.returncode, 0, controller_error)
        finally:
            for process in (bridge, controller):
                if process is not None and process.poll() is None:
                    process.kill()
                    process.communicate(timeout=3)
        self.assertEqual(_json(result)["steps"], 25)
        return result

    def test_isolated_capture_case_to_two_offline_arms_and_bound_comparison(self):
        directory, case, summary = self.capture_case()
        moved_case = self.cwd / "relocated case"
        case.rename(moved_case)
        verify = self.invoke("captured-policy-case", "verify", moved_case.name)
        self.assertEqual(verify.returncode, 0, verify.stdout + verify.stderr)
        verified = json.loads(verify.stdout)
        self.assertEqual(verified["status"], "verified_local_captured_policy_case")
        self.assertEqual(verified["plan_sha256"], summary["plan_sha256"])
        self.assertEqual(verified["trace_sha256"], summary["trace_sha256"])
        capture = _json(directory / "recording" / "capture-ticket.json")
        self.assertEqual(verified["capture_tick"], capture["tick"])
        self.assertEqual(verified["frame_sha256"], capture["frame_sha256"])

        baseline = self.offline_arm("baseline", moved_case)
        candidate = self.offline_arm("candidate", moved_case)
        compared = self.invoke("captured-policy-compare", moved_case.name,
                               baseline.name, candidate.name)
        self.assertEqual(compared.returncode, 0, compared.stdout + compared.stderr)
        report = json.loads(compared.stdout)
        self.assertEqual(report["status"], "verified_local_captured_policy_comparison")
        self.assertEqual(report["plan_sha256"], summary["plan_sha256"])
        self.assertEqual(report["arm_file_sha256"], {
            "baseline": hashlib.sha256(baseline.read_bytes()).hexdigest(),
            "candidate": hashlib.sha256(candidate.read_bytes()).hexdigest(),
        })
        progress = report["comparison"]["candidate_minus_baseline"]["progress"]["car"]
        self.assertGreater(progress["axis_progress_fraction"], .02)
        self.assertFalse((self.cwd / "opg").exists())

        tampered = self.cwd / "tampered case"
        shutil.copytree(moved_case, tampered)
        path = tampered / "plan.json"
        plan = _json(path)
        plan["arms"]["candidate"] = "different"
        path.write_text(json.dumps(plan), encoding="utf-8")
        for args in ((tampered.name, baseline.name, candidate.name),
                     (moved_case.name, candidate.name, baseline.name)):
            with self.subTest(args=args):
                rejected = self.invoke("captured-policy-compare", *args)
                self.assertNotEqual(rejected.returncode, 0)
                refused = json.loads(rejected.stdout)
                self.assertEqual(refused["status"], "invalid")
                self.assertNotIn("comparison", refused)


if __name__ == "__main__":
    unittest.main()
