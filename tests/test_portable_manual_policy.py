"""Full native zipapp control path using scripted terminal input, not a human."""
from contextlib import contextmanager
from http.client import HTTPConnection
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

from tools.build_portable import build

_CONTROLLER = """
import json
import sys

role, variant = sys.argv[1:]
seen = []
for line in sys.stdin:
    observation = json.loads(line)
    assert set(observation) == {'schema', 'type', 'request_id', 'tick', 'role', 'ego', 'nearby', 'road'}
    assert observation['type'] == 'observation' and observation['schema'] == 'opg.policy-stdio.v1'
    assert observation['role'] == role and observation['request_id'] == len(seen) + 1
    assert 'id' not in observation['ego'] and all('id' not in peer for peer in observation['nearby'])
    assert (observation['tick'] > seen[-1] if seen else observation['tick'] == 0)
    seen.append(observation['tick'])
    reply = {key: observation[key] for key in ('schema', 'request_id', 'tick', 'role')}
    action = ({'dx': 0, 'dy': 1, 'speed': 1.25} if role == 'walker' else
              {'steer': 0, 'throttle': int(variant == 'candidate'),
               'brake': int(variant != 'candidate')})
    reply.update(type='action', action=action)
    print(json.dumps(reply), flush=True)
print(json.dumps({'ticks': seen}), file=sys.stderr)
"""


def _stop(process, timeout=6):
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=3)


def _json(path):
    return json.loads(path.read_bytes())


@unittest.skipUnless(sys.platform.startswith("linux"), "native Linux zipapp and POSIX pipes")
class PortableManualPolicyTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        self.cwd = root / "plain runtime"
        self.cwd.mkdir()
        self.pyz = root / "local portable.pyz"
        build(self.pyz)
        self.env = dict(os.environ)
        self.env.pop("PYTHONPATH", None)
        self.env.pop("PYTHONHOME", None)

    def command(self, *args):
        return [sys.executable, "-I", str(Path("..") / self.pyz.name), *args]

    def invoke(self, *args):
        return subprocess.run(self.command(*args), cwd=self.cwd, env=self.env,
                              capture_output=True, text=True, timeout=8)

    @contextmanager
    def bridge(self, role, variant, *args, live_room=None):
        request_read, request_write = os.pipe()
        descriptors = [request_read, request_write]
        controller = bridge = None
        try:
            try:
                reply_read, reply_write = os.pipe()
                descriptors.extend((reply_read, reply_write))
                controller = subprocess.Popen(
                    [sys.executable, "-I", "-c", _CONTROLLER, role, variant],
                    cwd=self.cwd, env=self.env, stdin=request_read, stdout=reply_write,
                    stderr=subprocess.PIPE, text=True,
                )
                bridge = subprocess.Popen(
                    self.command(*args), cwd=self.cwd, env=self.env, stdin=reply_read,
                    stdout=request_write, stderr=subprocess.PIPE, text=True,
                )
            finally:
                for fd in descriptors:
                    os.close(fd)
            yield bridge, controller
        finally:
            try:
                if live_room is not None:
                    _stop(live_room)
            finally:
                for process in (bridge, controller):
                    if process is not None:
                        try:
                            _stop(process, timeout=3)
                        finally:
                            process.communicate(timeout=3)

    def until(self, callback, message):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            result = callback()
            if result:
                return result
            time.sleep(.015)
        self.fail(message)

    @staticmethod
    def http(port, path):
        conn = HTTPConnection("127.0.0.1", port, timeout=.4)
        try:
            conn.request("GET", path)
            with conn.getresponse() as response:
                if response.status != 200:
                    return None
                return json.load(response)
        finally:
            conn.close()

    @staticmethod
    def send(process, commands):
        process.stdin.write(commands)
        process.stdin.flush()

    def capture(self):
        room_log, room_error, manual_log, manual_error = [
            self.cwd / name for name in ("room.log", "room.err", "manual.log", "manual.err")
        ]
        with room_log.open("wb") as log, room_error.open("wb") as err:
            launcher = subprocess.Popen(
                self.command("capture-policy-room", "session", "--role", "car", "--fixed", "walk",
                             "--baseline-label", "stop", "--candidate-label", "go", "--ticks", "25",
                             "--seconds", "12", "--require-invite"),
                cwd=self.cwd, env=self.env, stdout=log, stderr=err, start_new_session=True,
            )
            try:
                def readiness():
                    self.assertIsNone(launcher.poll(), room_error.read_text())
                    return re.search(r"http://127\.0\.0\.1:(\d+)/", room_log.read_text())

                port = int(self.until(readiness, "portable room never announced readiness")[1])
                relative_sidecar = "session/recording/.seat-invites.json"
                invites = _json(self.cwd / relative_sidecar)["invites"]
                with manual_log.open("wb") as manual_out, manual_error.open("wb") as manual_err:
                    manual = subprocess.Popen(
                        self.command("manual-seat", "car", "--port", str(port),
                                     "--seat-invites", relative_sidecar, "--seconds", "18"),
                        cwd=self.cwd, env=self.env, stdin=subprocess.PIPE,
                        stdout=manual_out, stderr=manual_err, start_new_session=True,
                    )
                    try:
                        self.until(lambda: "Joined car as manual" in manual_log.read_text(),
                                   "terminal seat did not join")
                        with self.bridge("walker", "live", "policy-stdio", "walker",
                                         "--port", str(port), "--paired-start", "--seconds", "18",
                                         "--reply-timeout", ".4", "--seat-invites", relative_sidecar,
                                         "--verify-room-stop", "session/recording",
                                         live_room=launcher) as (policy_stdio, controller):
                            def staged():
                                self.assertIsNone(policy_stdio.poll())
                                view = self.http(port, "/trial-status")
                                return view if view and view["ready"]["walker"] else None

                            self.send(manual, b"forward\n")
                            self.until(lambda: "only after the trial starts" in manual_log.read_text(),
                                       "staging movement command was not explicitly refused")
                            view = self.until(staged, "external walker did not stage through pipes")
                            self.assertEqual(view["tick"], 0)
                            self.assertFalse(view["ready"]["car"])
                            self.send(manual, b"ready\n")
                            self.until(lambda: "trial is running" in manual_log.read_text(),
                                       "manual seat did not observe paired release")
                            self.send(manual, b"forward\n")
                            self.until(lambda: "Selected forward" in manual_log.read_text(),
                                       "manual seat did not accept live movement")
                            def ready_to_stop():
                                self.assertIsNone(policy_stdio.poll())
                                status = self.http(port, "/trial-status")
                                return status and status["tick"] >= 16
                            self.until(ready_to_stop, "paired recording did not advance")
                            launcher.send_signal(signal.SIGINT)
                            self.assertEqual(launcher.wait(timeout=8), 0,
                                             room_log.read_text() + room_error.read_text())
                            self.assertEqual(manual.wait(timeout=3), 0, manual_error.read_text())
                            _, policy_diagnostics = policy_stdio.communicate(timeout=3)
                            _, controller_metadata = controller.communicate(timeout=3)
                            self.assertEqual(policy_stdio.returncode, 0, policy_diagnostics)
                            policy_report = json.loads(policy_diagnostics)
                            self.assertEqual(policy_report["loop"]["reason"], "verified_graceful_room_stop")
                            self.assertEqual(controller.returncode, 0, controller_metadata)
                            ticks = json.loads(controller_metadata)["ticks"]
                            self.assertEqual(ticks[0], 0)
                            self.assertGreater(len(ticks), 3)
                    finally:
                        # Stop the room before stopping a still-joined seat on a failure.
                        _stop(launcher)
                        _stop(manual, timeout=3)
                        manual.stdin.close()
            finally:
                _stop(launcher)

        directory = self.cwd / "session"
        summary = _json(directory / "capture-policy-room.json")
        self.assertEqual(summary["status"], "case_created")
        self.assertEqual(summary["termination_reason"], "graceful_stop")
        self.assertEqual(summary["capture_status"], "saved")
        recording = directory / "recording"
        trace = (recording / "trace.jsonl").read_text()
        files = [room_log, room_error, manual_log, manual_error,
                 directory / "capture-policy-room.json", recording / "paired-room.json",
                 directory / "case" / "captured-policy-case.json"]
        disclosure_surface = trace + policy_diagnostics + controller_metadata + "".join(
            path.read_text() for path in files
        )
        for secret in invites.values():
            self.assertNotIn(secret, disclosure_surface)
        self.assertNotIn('"token"', disclosure_surface)
        self.assertNotIn('"observation_receipt"', disclosure_surface)
        self.assertFalse((self.cwd / relative_sidecar).exists())
        frames = [json.loads(line) for line in trace.splitlines()[1:]]
        first = {row["role"]: row for row in frames[0]["applied"].values()}
        self.assertEqual((first["car"]["mode"], first["walker"]["mode"]), ("manual", "policy"))
        self.assertEqual(first["car"]["action"], {"steer": 0, "throttle": 0, "brake": 1})
        self.assertEqual(first["walker"]["action"]["speed"], 1.25)
        self.assertEqual({row["source"] for row in first.values()}, {"command"})
        self.assertTrue(any(row["role"] == "car" and row["mode"] == "manual"
                            and row["source"] == "command" and row["action"]["throttle"] == .4
                            for frame in frames[1:] for row in frame["applied"].values()))
        positions = [next(actor["x"] for actor in frame["actors"] if actor["role"] == "car")
                     for frame in frames]
        self.assertGreater(positions[-1], positions[0])
        return directory / "case", summary

    def test_isolated_manual_and_independent_policy_bridge_capture_then_derived_handoff(self):
        case, summary = self.capture()
        verdict = self.invoke("captured-policy-case", "verify", str(case))
        self.assertEqual(verdict.returncode, 0, verdict.stdout + verdict.stderr)
        self.assertEqual(json.loads(verdict.stdout)["plan_sha256"], summary["plan_sha256"])
        for arm in ("baseline", "candidate"):
            with self.bridge("car", arm, "policy-offline", "car", str(case / "scenario.json"),
                             f"{arm}.json", "--plan", str(case / "plan.json"), "--arm", arm
                             ) as (bridge, controller):
                _, bridge_error = bridge.communicate(timeout=9)
                _, controller_status = controller.communicate(timeout=3)
                self.assertEqual(bridge.returncode, 0, bridge_error + controller_status)
                self.assertEqual(controller.returncode, 0, controller_status)
                self.assertEqual(len(json.loads(controller_status)["ticks"]), 25)
        handoff = self.invoke("captured-policy-handoff", "make", str(case),
                              "baseline.json", "candidate.json", "handoff")
        self.assertEqual(handoff.returncode, 0, handoff.stdout + handoff.stderr)
        private = self.cwd / "handoff"
        self.assertEqual(len(list(private.iterdir())), 4)
        self.assertTrue(all("trace" not in member.name and "ticket" not in member.name
                            for member in private.iterdir()))
        copied = self.cwd / "moved handoff"
        private.rename(copied)
        rechecked = self.invoke("captured-policy-handoff", "verify", copied.name)
        self.assertEqual(rechecked.returncode, 0, rechecked.stdout + rechecked.stderr)
        verified = json.loads(rechecked.stdout)
        self.assertEqual(verified["status"], "verified_derived_consistency")
        self.assertEqual(verified["source_status"], "not_rechecked_without_original_case_and_arms")
        self.assertFalse((self.cwd / "opg").exists())


if __name__ == "__main__":
    unittest.main()
