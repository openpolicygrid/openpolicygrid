"""Follow the native terminal guide with an isolated Linux archive and scripted input."""
from contextlib import ExitStack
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


def _stop(child):
    if child.poll() is None:
        child.terminate()
        try:
            child.wait(timeout=6)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3)


def _read_json(path):
    return json.loads(path.read_bytes())


def _trial(port):
    client = HTTPConnection("127.0.0.1", port, timeout=.4)
    try:
        client.request("GET", "/trial-status")
        with client.getresponse() as result:
            return json.load(result)
    finally:
        client.close()


@unittest.skipUnless(sys.platform.startswith("linux"), "native Linux terminal preview")
class TerminalPreviewTest(unittest.TestCase):
    def until(self, predicate, reason):
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline:
            state = predicate()
            if state:
                return state
            time.sleep(.02)
        self.fail(reason)

    def test_portable_export_manual_and_illustrative_peer_to_clean_case(self):
        with tempfile.TemporaryDirectory() as workspace:
            root = Path(workspace)
            cwd = root / "terminal sandbox"
            cwd.mkdir()
            archive = root / "portable preview.pyz"
            build(archive)
            env = dict(os.environ)
            env.pop("PYTHONPATH", None)
            env.pop("PYTHONHOME", None)
            python = [sys.executable, "-I", str(Path("..") / archive.name)]

            def invoke(*args):
                return subprocess.run(python + list(args), cwd=cwd, env=env, capture_output=True,
                                      text=True, timeout=8)

            with ExitStack() as processes:
                def start(label, *args, input_pipe=False):
                    path = cwd / (label + ".log")
                    output = processes.enter_context(path.open("wb"))
                    child = subprocess.Popen(
                        python + list(args), cwd=cwd, env=env, stdout=output, stderr=subprocess.STDOUT,
                        stdin=subprocess.PIPE if input_pipe else subprocess.DEVNULL,
                        start_new_session=True,
                    )
                    if child.stdin is not None:
                        processes.callback(child.stdin.close)
                    processes.callback(_stop, child)
                    return child, path

                export = invoke("preview-seat-spec", "walker", "example-walker.json")
                self.assertEqual(export.returncode, 0, export.stderr)
                self.assertEqual(_read_json(cwd / "example-walker.json")["role"], "walker")
                room, room_log = start(
                    "room", "capture-policy-room", "session", "--role", "car", "--fixed", "walk",
                    "--baseline-label", "before", "--candidate-label", "after", "--ticks", "25",
                    "--seconds", "12", "--require-invite",
                )
                port = int(self.until(
                    lambda: re.search(r"http://127\.0\.0\.1:(\d+)/", room_log.read_text()),
                    "archive room did not print readiness",
                )[1])
                invite = "session/recording/.seat-invites.json"
                manual, manual_log = start("manual", "manual-seat", "car", "--port", str(port),
                                           "--seconds", "18", "--seat-invites", invite, input_pipe=True)
                peer, peer_log = start("peer", "live-rule", "example-walker.json", "--port", str(port),
                                       "--seconds", "18", "--paired-start", "--seat-invites", invite)
                # In a failing test, also stop the launcher before cleaning up either seat.
                processes.callback(_stop, room)

                def staging():
                    self.assertIsNone(manual.poll(), manual_log.read_text())
                    self.assertIsNone(peer.poll(), peer_log.read_text())
                    view = _trial(port)
                    return view if view["ready"]["walker"] else None

                prestart = self.until(staging, "the illustrative peer did not explicitly stage")
                self.assertEqual(prestart["tick"], 0)
                self.assertFalse(prestart["ready"]["car"])

                def type_line(command):
                    manual.stdin.write((command + "\n").encode("ascii"))
                    manual.stdin.flush()

                type_line("ready")
                self.until(lambda: "trial is running" in manual_log.read_text(),
                           "manual seat did not observe paired release")
                type_line("forward")
                self.until(lambda: "Selected forward" in manual_log.read_text(),
                           "manual seat did not select forward")
                self.until(lambda: _trial(port)["tick"] >= 12, "no sustained running interval")
                type_line("brake")
                self.until(lambda: "Selected brake" in manual_log.read_text(),
                           "manual seat did not select brake")
                self.until(lambda: _trial(port)["tick"] >= 17, "no braking command interval")
                room.send_signal(signal.SIGINT)
                self.assertEqual(room.wait(timeout=8), 0, room_log.read_text())
                self.assertEqual(manual.wait(timeout=3), 0, manual_log.read_text())
                # The declarative peer may report its listener closing; it does not
                # authenticate graceful stop. The launcher/case evidence does that.
                peer.wait(timeout=3)

            session = cwd / "session"
            summary = _read_json(session / "capture-policy-room.json")
            self.assertEqual(summary["status"], "case_created")
            self.assertEqual(summary["termination_reason"], "graceful_stop")
            self.assertEqual(summary["capture_status"], "saved")
            trace = (session / "recording" / "trace.jsonl").read_text()
            frames = [json.loads(line) for line in trace.splitlines()[1:]]
            first = {row["role"]: row for row in frames[0]["applied"].values()}
            self.assertEqual((first["car"]["mode"], first["walker"]["mode"]), ("manual", "policy"))
            self.assertEqual(first["car"]["action"]["throttle"], 0)
            self.assertEqual(first["car"]["action"]["brake"], 1)
            self.assertEqual({row["source"] for row in first.values()}, {"command"})
            forward_seen = brake_after_forward = peer_command = False
            for frame in frames[1:]:
                for row in frame["applied"].values():
                    if row["source"] != "command":
                        continue
                    if row["role"] == "walker":
                        peer_command = True
                    elif row["mode"] == "manual":
                        forward_seen |= row["action"]["throttle"] > 0
                        brake_after_forward |= forward_seen and row["action"]["brake"] == 1
            self.assertTrue(forward_seen and brake_after_forward and peer_command)
            first_x, last_x = (next(a["x"] for a in frame["actors"] if a["role"] == "car")
                               for frame in (frames[0], frames[-1]))
            self.assertGreater(last_x, first_x)
            verified = invoke("captured-policy-case", "verify", "session/case")
            self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
            self.assertEqual(json.loads(verified.stdout)["plan_sha256"], summary["plan_sha256"])
            self.assertFalse((cwd / invite).exists())
            self.assertFalse((cwd / "opg").exists())


if __name__ == "__main__":
    unittest.main()
