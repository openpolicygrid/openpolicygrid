import hashlib
import io
import json
from pathlib import Path
import queue
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.request import Request, urlopen

from opg.engine import ToyEngine
from opg.receipt import verify_receipt
from opg.server import FALLBACK, LEASE, Room, handlers, serve
from opg.trial_end import TrialEndError, write_termination


class StrictTrialTest(unittest.TestCase):
    def setUp(self):
        self.now = 0.
        self.trace = io.StringIO()
        self.room = Room(ToyEngine(), self.trace, clock=lambda: self.now,
                         paired_start=True, strict_paired_continuity=True)
        self.pair = {role: self.room.join(role, "manual") for role in FALLBACK}

    def ready(self, role):
        self.room.ready(self.pair[role]["actor"], {"action": FALLBACK[role]})

    def start(self):
        for role in FALLBACK:
            self.ready(role)
        self.room.advance()
        self.assertEqual(self.room.tick, 1)

    def assert_interrupted(self, reason, last_tick):
        self.assertTrue(self.room.stop.is_set())
        self.assertEqual(self.room.interruption, reason)
        self.assertEqual(self.room.trial_status()["phase"], "stopped")
        self.assertEqual(self.room.capture_ticket()[0], 503)
        self.room.advance()
        self.assertEqual(self.room.tick, last_tick)
        self.assertEqual(len(self.trace.getvalue().splitlines()), last_tick + 1)
        with self.assertRaisesRegex(ValueError, "no longer accepts joins"):
            self.room.join("car", "manual")

    def test_departure_before_start_requires_fresh_ready_for_both(self):
        for role in FALLBACK:
            self.ready(role)
        self.room.leave(self.pair["car"]["actor"])
        self.assertIsNone(self.room.interruption)
        self.assertFalse(self.room.stop.is_set())
        self.assertEqual(self.room.trial_status()["ready"], dict.fromkeys(FALLBACK, False))
        self.pair["car"] = self.room.join("car", "manual")
        self.ready("car")
        self.room.advance()
        self.assertEqual(self.room.tick, 0)
        self.ready("walker")
        self.room.advance()
        self.assertEqual(self.room.tick, 1)

    def test_explicit_leave_after_start_interrupts_before_next_step(self):
        self.start()
        self.room.leave(self.pair["walker"]["actor"])
        self.assert_interrupted("actor_left", 1)

    def test_hold_and_fallback_continue_but_actual_expiry_stops(self):
        self.start()
        self.now = LEASE - 0.01
        for _ in range(3):
            self.room.advance()
        rows = [json.loads(line) for line in self.trace.getvalue().splitlines()]
        self.assertEqual({a["source"] for a in rows[2]["applied"].values()}, {"hold"})
        self.assertEqual({a["source"] for a in rows[-1]["applied"].values()}, {"fallback"})
        self.now = LEASE
        self.room.advance()
        self.assert_interrupted("lease_expired", 4)

    def test_late_observation_does_not_revive_lease_between_ticks(self):
        self.start()
        self.now = LEASE
        handler_type = handlers(self.room)
        handler = handler_type.__new__(handler_type)
        handler.command = "GET"
        handler.headers = {"Authorization": "Bearer " + self.pair["walker"]["token"]}
        with self.room.lock:
            self.assertEqual(handler.route("/observation", {})[0], 503)
        self.assert_interrupted("lease_expired", 1)


class TerminationFileTest(unittest.TestCase):
    def test_staging_graceful_stop_preserves_receipt_and_trace_shape(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace, term, receipt = (Path(tmp) / name for name in ("trace", "termination", "receipt"))
            stop = threading.Event()
            stop.set()
            serve(ToyEngine(), 0, trace, stop, paired_start=True, strict_paired_continuity=True,
                  termination_path=term, receipt_path=receipt)
            trace_bytes = trace.read_bytes()
            self.assertEqual(len(trace_bytes.splitlines()), 1)
            self.assertEqual(verify_receipt(trace, receipt)["status"], "matches_local_clean_stop")
            self.assertEqual(json.loads(term.read_text()), {
                "termination_schema": 1, "kind": "opg_paired_trial_termination",
                "stage": "staging", "reason": "graceful_stop", "last_tick": 0,
                "trace_sha256": hashlib.sha256(trace_bytes).hexdigest(),
            })
            with self.assertRaisesRegex(TrialEndError, "already exists"):
                serve(ToyEngine(), 0, Path(tmp) / "another", stop, paired_start=True,
                      strict_paired_continuity=True, termination_path=term)

    def test_started_interrupt_binds_exact_trace_and_mismatches_publish_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace, term = (Path(tmp) / name for name in ("trace", "termination"))
            room = None
            with trace.open("x", encoding="utf-8", newline="\n") as stream:
                room = Room(ToyEngine(), stream, paired_start=True, strict_paired_continuity=True)
                for role, action in FALLBACK.items():
                    join = room.join(role, "manual")
                    room.ready(join["actor"], {"action": action})
                room.advance()
                room.leave(join["actor"])
                room.engine.close()
            with self.assertRaisesRegex(TrialEndError, "does not match"):
                write_termination(trace, term, trace_sha256="0" * 64, last_tick=1, reason=room.interruption)
            self.assertFalse(term.exists())
            result = write_termination(trace, term, trace_sha256=hashlib.sha256(trace.read_bytes()).hexdigest(),
                                       last_tick=1, reason=room.interruption)
            self.assertEqual((result["stage"], result["reason"], result["last_tick"]),
                             ("started", "actor_left", 1))
            self.assertEqual(len(trace.read_bytes().splitlines()), 2)
            self.assertNotIn(join["actor"], term.read_text())
            self.assertNotIn(join["token"], term.read_text())

    def test_loopback_cli_leave_stops_process_and_freezes_trace(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace, term = (Path(tmp) / name for name in ("trace", "termination"))
            with subprocess.Popen(
                [sys.executable, "-m", "opg.server", "--port", "0", "--trace", str(trace),
                 "--paired-start", "--strict-paired-continuity", "--termination", str(term)],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as process:
                lines = queue.Queue()
                threading.Thread(target=lambda: lines.put(process.stdout.readline()), daemon=True).start()
                try:
                    announcement = lines.get(timeout=5)
                    self.assertIn("http://127.0.0.1:", announcement)
                    base = announcement.split()[-1].rstrip("/")

                    def call(path, body=None, token=None):
                        data = None if body is None else json.dumps(body).encode()
                        headers = {"Authorization": "Bearer " + token} if token else {}
                        with urlopen(Request(base + path, data=data, headers=headers), timeout=2) as response:
                            return json.load(response)

                    joins = {role: call("/join", {"role": role, "mode": "manual"}) for role in FALLBACK}
                    for role, action in FALLBACK.items():
                        call("/ready", {"action": action}, joins[role]["token"])
                    deadline = time.monotonic() + 2
                    while not (tick := call("/trial-status")["tick"]):
                        self.assertLess(time.monotonic(), deadline)
                        time.sleep(.01)
                    call("/leave", {}, joins["car"]["token"])
                    stdout, stderr = process.communicate(timeout=5)
                    self.assertEqual(process.returncode, 0, stderr)
                    result = json.loads(term.read_text())
                    rows = [json.loads(line) for line in trace.read_text().splitlines()]
                    self.assertGreaterEqual(result["last_tick"], tick)
                    self.assertEqual(result["last_tick"], len(rows) - 1)
                    self.assertEqual(result["reason"], "actor_left")
                    self.assertEqual(result["trace_sha256"], hashlib.sha256(trace.read_bytes()).hexdigest())
                    for row in rows[1:]:
                        self.assertEqual(set(row["applied"]), {item["actor"] for item in joins.values()})
                    for item in joins.values():
                        self.assertNotIn(item["actor"], stdout)
                        self.assertNotIn(item["token"], stdout)
                finally:
                    if process.poll() is None:
                        process.kill()

    def test_failed_cleanup_publishes_no_termination(self):
        with tempfile.TemporaryDirectory() as tmp:
            trace, term = (Path(tmp) / name for name in ("trace", "termination"))
            stop = threading.Event()
            stop.set()
            engine = ToyEngine()
            with patch.object(engine, "close", side_effect=RuntimeError("fixture failure")):
                with self.assertRaisesRegex(RuntimeError, "fixture failure"):
                    serve(engine, 0, trace, stop, paired_start=True, strict_paired_continuity=True,
                          termination_path=term)
            self.assertFalse(term.exists())


if __name__ == "__main__":
    unittest.main()
