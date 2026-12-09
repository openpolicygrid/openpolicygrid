import hashlib
import io
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.request import Request, urlopen

from opg.encounter import evaluate_encounter
from opg.engine import ToyEngine
from opg.server import Room


ROOT = Path(__file__).resolve().parents[1]
CAR_STOP = {"steer": 0, "throttle": 0, "brake": 1}
WALKER_STOP = {"dx": 0, "dy": 0, "speed": 0}


def fixture():
    scratch = io.StringIO()
    room = Room(ToyEngine(), scratch)
    car = room.join("car", "manual")["actor"]
    room.advance()
    walker = room.join("walker", "policy")["actor"]
    room.advance()
    room.command(car, {"tick": 3, "action": CAR_STOP})
    room.command(walker, {"tick": 4, "action": WALKER_STOP})
    room.advance()
    room.advance()
    room.advance()
    return scratch.getvalue().encode("utf-8")


class EncounterTest(unittest.TestCase):
    def test_auto_explicit_and_provenance(self):
        raw = fixture()
        auto = evaluate_encounter(io.BytesIO(raw))
        self.assertEqual(auto["source"], {
            "tick": 4, "selection": "first_paired_command_tick",
            "trace_sha256": hashlib.sha256(raw).hexdigest(),
            "first_applied_command_ticks": {"car": 3, "walker": 4},
        })
        explicit = evaluate_encounter(io.BytesIO(raw), tick=4)
        self.assertEqual(explicit["source"]["selection"], "explicit_tick")
        self.assertEqual(explicit["scenario_sha256"], auto["scenario_sha256"])
        self.assertEqual(explicit["comparison_config_sha256"], auto["comparison_config_sha256"])
        self.assertEqual(explicit["comparison_result_sha256"], auto["comparison_result_sha256"])
        revised = evaluate_encounter(io.BytesIO(raw), candidate="stopped")
        self.assertEqual(revised["scenario_sha256"], auto["scenario_sha256"])
        self.assertNotEqual(revised["comparison_config_sha256"], auto["comparison_config_sha256"])
        self.assertNotEqual(evaluate_encounter(io.BytesIO(raw), tick=2)["scenario_sha256"],
                            auto["scenario_sha256"])

    def test_refuses_invalid_ticks_and_nonkinematic_trace(self):
        raw = fixture()
        for tick, message in ((1, "both roles"), (99, "no frame"), (0, "positive integer")):
            with self.subTest(tick=tick), self.assertRaisesRegex(ValueError, message):
                evaluate_encounter(io.BytesIO(raw), tick=tick)
        with self.assertRaisesRegex(ValueError, "kinematic"):
            evaluate_encounter(io.BytesIO(raw.replace(b"kinematic-dev", b"carla", 1)))
        with self.assertRaisesRegex(ValueError, "Trace line 7"):
            evaluate_encounter(io.BytesIO(raw + b"not a row\n"))
        lines = raw.splitlines(keepends=True)
        with self.assertRaisesRegex(ValueError, "Use --tick"):
            evaluate_encounter(io.BytesIO(b"".join(lines[:4])))
        frame = json.loads(lines[4])
        next(a for a in frame["actors"] if a["role"] == "car")["x"] = 12
        lines[4] = (json.dumps(frame) + "\n").encode()
        # Auto-detection skips a two-role frame that cannot become a start.
        self.assertEqual(evaluate_encounter(io.BytesIO(b"".join(lines)))["source"]["tick"], 5)

    def test_auto_requires_commands_from_the_same_actor_pair(self):
        scratch = io.StringIO()
        room = Room(ToyEngine(), scratch)
        car = room.join("car", "manual")["actor"]
        old = room.join("walker", "policy")["actor"]
        room.command(car, {"tick": 1, "action": CAR_STOP})
        room.advance()
        room.leave(old)
        new = room.join("walker", "policy")["actor"]
        room.command(new, {"tick": 2, "action": WALKER_STOP})
        room.advance()
        with self.assertRaisesRegex(ValueError, "Use --tick"):
            evaluate_encounter(io.BytesIO(scratch.getvalue().encode()))
        room.command(car, {"tick": 3, "action": CAR_STOP})
        room.advance()
        report = evaluate_encounter(io.BytesIO(scratch.getvalue().encode()))
        self.assertEqual(report["source"]["tick"], 3)
        self.assertEqual(report["source"]["first_applied_command_ticks"], {"car": 3, "walker": 2})

    def test_cli_from_live_two_role_trace(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "room.jsonl"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            room = subprocess.Popen(
                [sys.executable, "-m", "opg.server", "--port", str(port), "--trace", str(path)],
                cwd=ROOT, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            def request(route, payload=None, token=None):
                data = None if payload is None else json.dumps(payload).encode()
                headers = {"Authorization": "Bearer " + token} if token else {}
                with urlopen(Request(base + route, data=data, headers=headers), timeout=1) as reply:
                    return json.load(reply)

            try:
                for _ in range(100):
                    try:
                        request("/world")
                        break
                    except OSError:
                        time.sleep(.02)
                else:
                    self.fail("Local room did not start")
                users = [request("/join", {"role": role, "mode": mode})
                         for role, mode in (("car", "manual"), ("walker", "policy"))]
                self.assertTrue(all("token" in user for user in users))
                tick = request("/world")["tick"] + 5
                for user, action in zip(users, (CAR_STOP, WALKER_STOP)):
                    request("/action", {"tick": tick, "action": action}, user["token"])
                for _ in range(100):
                    if request("/world")["tick"] >= tick:
                        break
                    time.sleep(.02)
                else:
                    self.fail("Room did not dispatch the paired actions")
            finally:
                if room.poll() is None:
                    room.send_signal(signal.SIGTERM)
                    self.assertEqual(room.wait(timeout=5), 0)

            cmd = [sys.executable, "-m", "opg.encounter", str(path)]
            got = subprocess.check_output(cmd, cwd=ROOT)
            self.assertEqual(got, subprocess.check_output(cmd, cwd=ROOT))
            report = json.loads(got)
            self.assertEqual(report["source"]["trace_sha256"], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertEqual(report["source"]["tick"], tick)
            self.assertEqual(report["scenario"]["initial"]["car"]["speed"], 0)
            self.assertEqual(report["scenario"]["initial"]["walker"]["speed"], 0)
            self.assertIsNotNone(report["comparison"]["walker_response"])
            for user in users:
                self.assertNotIn(user["token"].encode(), got)
            for arm in ("baseline", "candidate"):
                self.assertEqual(report["comparison"][arm]["scenario"], report["scenario"])
                self.assertEqual(report["comparison"][arm]["metrics"]["physics_contact"], "unavailable")


if __name__ == "__main__":
    unittest.main()
