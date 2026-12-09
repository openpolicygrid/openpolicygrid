import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from opg.captured_policy_case import make_captured_policy_case
from opg.captured_policy_compare import compare_captured_policies
from opg.client import LiveClient
from opg.practice import _announce, _stop

_CONTROLLER = """
import json
import sys

throttle = float(sys.argv[1])
for tick, line in enumerate(sys.stdin):
    request = json.loads(line)
    assert request['tick'] == tick and request['role'] == 'car'
    assert 'id' not in request['ego']
    reply = {key: request[key] for key in ('schema', 'request_id', 'tick', 'role')}
    reply.update(type='action', action={'steer': 0, 'throttle': throttle, 'brake': int(not throttle)})
    print(json.dumps(reply), flush=True)
"""


def _capture(root):
    recording = root / "live"
    recording.mkdir()
    trace, receipt, ticket = (recording / name for name in
                              ("trace.jsonl", "receipt.json", "capture-ticket.json"))
    term = recording / "termination.json"
    announcement = root / "room.log"
    with announcement.open("wb") as log:
        room = subprocess.Popen(
            [sys.executable, "-m", "opg", "server", "--port", "0", "--paired-start",
             "--strict-paired-continuity", "--trace", str(trace), "--receipt", str(receipt),
             "--termination", str(term)],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        try:
            ready = _announce(announcement, room, [])
            if ready is None:
                raise RuntimeError("No strict room")
            url, port = ready
            car = LiveClient("car", mode="manual", url=url)
            walker = LiveClient("walker", mode="policy", url=url)
            car.join()
            walker.join()
            car.ready({"steer": 0, "throttle": .2, "brake": 0})
            walker.ready({"dx": 0, "dy": 1, "speed": 1.2})
            until = time.monotonic() + 3
            while time.monotonic() < until:
                conn = HTTPConnection("127.0.0.1", port, timeout=.5)
                try:
                    conn.request("GET", "/capture-ticket")
                    with conn.getresponse() as response:
                        raw = response.read(4097)
                        if response.status == 200:
                            ticket.write_bytes(raw)
                            break
                finally:
                    conn.close()
                time.sleep(.01)
            else:
                raise RuntimeError("No eligible recorded capture")
        finally:
            exit_code = _stop(room, signal.SIGTERM)
    if exit_code != 0:
        raise RuntimeError("Strict room did not stop cleanly")
    return recording


def _run_arm(root, case_dir, arm, throttle):
    output = root / (arm + ".json")
    req_read, req_write = os.pipe()
    resp_read, resp_write = os.pipe()
    controller = bridge = None
    try:
        try:
            controller = subprocess.Popen(
                [sys.executable, "-c", _CONTROLLER, str(throttle)],
                stdin=req_read, stdout=resp_write, stderr=subprocess.PIPE, text=True,
            )
            bridge = subprocess.Popen(
                [sys.executable, "-m", "opg.policy_offline", "car",
                 str(case_dir / "scenario.json"), str(output),
                 "--plan", str(case_dir / "plan.json"), "--arm", arm],
                stdout=req_write, stdin=resp_read, stderr=subprocess.PIPE, text=True,
            )
        finally:
            for fd in (req_read, req_write, resp_read, resp_write):
                os.close(fd)
        _, bridge_error = bridge.communicate(timeout=12)
        _, controller_error = controller.communicate(timeout=3)
        if bridge.returncode or controller.returncode:
            raise RuntimeError(f"Offline policy harness failed: {bridge_error} / {controller_error}")
    finally:
        for process in (bridge, controller):
            if process is not None and process.poll() is None:
                process.kill()
                process.communicate(timeout=3)
    return output


@unittest.skipUnless(os.name == "posix", "requires POSIX pipes and subprocess shutdown")
class CapturedPolicyCompareTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        recording = _capture(cls.root)
        cls.case_dir = cls.root / "case"
        # Use the case builder with the exact strict live evidence, then run
        # unrelated fresh externally controlled offline arms from the case.
        make_captured_policy_case(
            recording / "trace.jsonl", recording / "capture-ticket.json",
            recording / "receipt.json", recording / "termination.json",
            cls.case_dir, role="car", fixed="walk", baseline_label="stop",
            candidate_label="go", seed=7, ticks=25,
        )
        cls.baseline = _run_arm(cls.root, cls.case_dir, "baseline", 0)
        cls.candidate = _run_arm(cls.root, cls.case_dir, "candidate", 1)

    def test_actual_capture_two_caller_owned_policy_offline_arms(self):
        result = compare_captured_policies(self.case_dir, self.baseline, self.candidate)
        self.assertEqual(result["status"], "verified_local_captured_policy_comparison")
        self.assertGreaterEqual(result["capture"]["source_tick"], 1)
        for arm in ("baseline", "candidate"):
            digest = hashlib.sha256(getattr(self, arm).read_bytes()).hexdigest()
            self.assertEqual(result["arm_file_sha256"][arm], digest)
        progress = result["comparison"]["candidate_minus_baseline"]["progress"]["car"]
        self.assertGreater(progress["axis_progress_fraction"], .02)
        self.assertIn("not a live participant", result["limits"]["counterpart"])
        command = subprocess.run(
            [sys.executable, "-m", "opg.captured_policy_compare", str(self.case_dir),
             str(self.baseline), str(self.candidate)],
            capture_output=True, text=True, timeout=5, check=False,
        )
        self.assertEqual(command.returncode, 0, command.stderr)
        self.assertEqual(json.loads(command.stdout), result)

    def test_relocated_case_keeps_exact_input_bindings(self):
        relocated = self.root / "relocated-copy"
        shutil.copytree(self.case_dir, relocated)
        self.assertEqual(
            compare_captured_policies(relocated, self.baseline, self.candidate),
            compare_captured_policies(self.case_dir, self.baseline, self.candidate),
        )

    def test_rejects_swapped_missing_and_wrong_plan_arms(self):
        with self.assertRaisesRegex(ValueError, "declared baseline arm"):
            compare_captured_policies(self.case_dir, self.candidate, self.baseline)
        with self.assertRaises(OSError):
            compare_captured_policies(self.case_dir, self.baseline, self.root / "absent")
        path = self.root / "substituted-candidate.json"
        result = json.loads(self.candidate.read_text())
        result["plan_sha256"] = "0" * 64
        path.write_text(json.dumps(result))
        with self.assertRaisesRegex(ValueError, "completed plan contract"):
            compare_captured_policies(self.case_dir, self.baseline, path)

    def test_refuses_case_tampering_before_reading_unrelated_arms(self):
        tampered = self.root / "tampered-case"
        shutil.copytree(self.case_dir, tampered)
        path = tampered / "plan.json"
        plan = json.loads(path.read_text())
        plan["arms"]["candidate"] = "another-label"
        path.write_text(json.dumps(plan))
        with patch("opg.captured_policy_compare._read_arm") as reader:
            with self.assertRaises(ValueError):
                compare_captured_policies(tampered, self.baseline, self.candidate)
            reader.assert_not_called()


if __name__ == "__main__":
    unittest.main()
