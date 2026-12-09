from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch

from opg.client import LiveClient, RoomHTTPError, RoomStopping
from opg.policy_stdio import _require_open_reply_pipe, _stop_files
from opg.policy_wire import PolicyWire, PolicyWireError
from test_captured_policy_case import capture_inputs


_DELAY_SIDECAR_UNLINK = """
import os
from pathlib import Path
import time

from opg.server import main

unlink = os.unlink

def delayed(path, *args, **kwargs):
    if Path(path).name.startswith(".opg-receipt-"):
        # Exclusive sidecar publication links a closed temporary file to its
        # final name before unlinking the temporary name.
        time.sleep(.3)
    return unlink(path, *args, **kwargs)

os.unlink = delayed
main()
"""

_DEFER_ACTION_FOR_REAL_STOP = """
import os
from pathlib import Path
import sys
import time

from opg import server

mode, test_dir = sys.argv[1:3]
del sys.argv[1:3]
directory = Path(test_dir)
original = server.handlers
unlink = os.unlink

def delayed_unlink(path, *args, **kwargs):
    # Keep the room process alive until its in-flight 503 response can flush.
    if Path(path).name.startswith(".opg-receipt-"):
        time.sleep(.15)
    return unlink(path, *args, **kwargs)

def handlers(room):
    base = original(room)

    class Deferred(base):
        def dispatch(self):
            if self.path == "/action" and self.headers.get("Authorization", "").startswith("Bearer "):
                (directory / "action-in-flight").touch()
                if not room.stop.wait(2):
                    raise RuntimeError("Test failed to stop the room during an action")
            return super().dispatch()

        def response(self, code, body, content="application/json"):
            is_stop = self.path == "/action" and code == 503 and body == {"error": "Simulation stopped"}
            if is_stop and mode == "generic":
                body = {"error": "Temporarily unavailable"}
            elif is_stop and mode == "duplicate":
                body = b'{"error":"wrong","error":"Simulation stopped"}'
            super().response(code, body, content)
            if is_stop:
                (directory / "stop-response-sent").touch()

    return Deferred

os.unlink = delayed_unlink
server.handlers = handlers
server.main()
"""

_CONTROLLER = """
import json
from pathlib import Path
import sys
import time

mode, marker = sys.argv[1:]
for raw in sys.stdin:
    obs = json.loads(raw)
    if obs["tick"] > 0:
        Path(marker).touch()
        if mode == "eof":
            break
        if mode == "malformed":
            print("invalid-json", flush=True)
            break
        if mode == "hold":
            resume = Path(marker).with_name("reply-after-close")
            until = time.monotonic() + 3
            while not resume.exists() and time.monotonic() < until:
                time.sleep(.005)
    data = {k: obs[k] for k in ("schema", "request_id", "tick", "role")}
    data.update(type="action", action={"dx": 0, "dy": 1, "speed": 1.4})
    print(json.dumps(data), flush=True)
"""


@unittest.skipUnless(os.name == "posix", "requires POSIX pipes and signal shutdown")
class PolicyStdioVerifiedStopTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()

    @contextmanager
    def room(self, *, delay_sidecar_unlink=False, stop_reply=None):
        records = self.root / "recording"
        records.mkdir()
        trace, receipt, termination = (records / name for name in ("trace.jsonl", "receipt.json", "termination.json"))
        log = self.root / "room.log"
        if stop_reply is not None:
            entry = ["-c", _DEFER_ACTION_FOR_REAL_STOP, stop_reply, str(self.root)]
        else:
            entry = ["-c", _DELAY_SIDECAR_UNLINK] if delay_sidecar_unlink else ["-m", "opg.server"]
        with log.open("wb") as stdout, subprocess.Popen(
            [sys.executable, *entry, "--port", "0", "--paired-start",
             "--strict-paired-continuity", "--trace", str(trace), "--receipt", str(receipt),
             "--termination", str(termination)],
            stdin=subprocess.DEVNULL, stdout=stdout, stderr=subprocess.DEVNULL,
        ) as room:
            try:
                until = time.monotonic() + 5
                while time.monotonic() < until:
                    text = log.read_text()
                    found = re.search(r"http://127\.0\.0\.1:(\d+)/", text)
                    if found:
                        break
                    self.assertIsNone(room.poll(), text)
                    time.sleep(.01)
                else:
                    self.fail("Local room did not announce itself.")
                yield room, int(found[1]), records
            finally:
                if room.poll() is None:
                    room.kill()
                    room.wait(timeout=5)

    @contextmanager
    def pair(self, port, recordings, *, mode="good", ready=True):
        marker = self.root / "positive-tick"
        car = LiveClient("car", mode="manual", url=f"http://127.0.0.1:{port}")
        if ready:
            car.join()
            car.ready({"steer": 0, "throttle": 0.65, "brake": 0})
        with subprocess.Popen(
            [sys.executable, "-m", "opg.policy_stdio", "walker", "--port", str(port),
             "--paired-start", "--seconds", "10", "--reply-timeout", "2" if mode == "hold" else ".25",
             "--verify-room-stop", str(recordings)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=False,
        ) as bridge:
            try:
                with subprocess.Popen([sys.executable, "-u", "-c", _CONTROLLER, mode, str(marker)],
                                      stdin=bridge.stdout, stdout=bridge.stdin,
                                      stderr=subprocess.DEVNULL) as controller:
                    try:
                        bridge.stdin.close()
                        bridge.stdout.close()
                        if ready:
                            until = time.monotonic() + 5
                            while not marker.exists() and bridge.poll() is None and time.monotonic() < until:
                                time.sleep(.012)
                            self.assertTrue(marker.exists(), "Policy did not reach a positive tick")
                        yield car, bridge
                    finally:
                        if bridge.poll() is None:
                            bridge.kill()
                            bridge.wait(timeout=4)
                        if controller.poll() is None:
                            controller.kill()
                        controller.wait(timeout=4)
            finally:
                if bridge.poll() is None:
                    bridge.kill()
                    bridge.wait(timeout=4)

    def graceful_then_reply(self, room, port):
        # The controller is already answering a positive-tick observation.
        # Keep that reply back until the listener has closed, so the resulting
        # action attempt sees a transport loss, not an HTTP 503 refusal.
        room.send_signal(signal.SIGTERM)
        until = time.monotonic() + 1.5
        while time.monotonic() < until:
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=.1):
                    pass
            except ConnectionRefusedError:
                (self.root / "reply-after-close").touch()
                return
            time.sleep(.006)
        self.fail("Room listener did not close")

    def wait_for_in_flight_action(self, bridge):
        marker = self.root / "action-in-flight"
        until = time.monotonic() + 3
        while not marker.exists() and bridge.poll() is None and time.monotonic() < until:
            time.sleep(.008)
        self.assertTrue(marker.exists(), "No action was in flight")

    def finish(self, bridge):
        code = bridge.wait(timeout=6)
        return code, bridge.stderr.read().decode()

    def test_actual_matched_graceful_room_stop_returns_zero_and_hides_ids(self):
        with self.room() as (room, port, records), self.pair(port, records, mode="hold") as (_, bridge):
            self.graceful_then_reply(room, port)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 0, diagnostic)
            outcome = json.loads(diagnostic)
            self.assertEqual(outcome["loop"]["reason"], "verified_graceful_room_stop")
            self.assertTrue(outcome["loop"]["release_observed"])
            trace = [json.loads(line) for line in (records / "trace.jsonl").read_text().splitlines()]
            self.assertNotIn(str(records), diagnostic)
            for actor in trace[1]["actors"]:
                self.assertNotIn(actor["id"], diagnostic)
            end = json.loads((records / "termination.json").read_text())
            self.assertEqual(end["reason"], "graceful_stop")
            self.assertGreaterEqual(end["last_tick"], 1)

    def test_stop_waits_for_both_exclusive_sidecars_to_finish_publication(self):
        with (self.room(delay_sidecar_unlink=True) as (room, port, records),
              self.pair(port, records, mode="hold") as (_, bridge)):
            self.graceful_then_reply(room, port)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 0, diagnostic)
            self.assertEqual(json.loads(diagnostic)["loop"]["reason"], "verified_graceful_room_stop")
            self.assertEqual((records / "receipt.json").stat().st_nlink, 1)
            self.assertEqual((records / "termination.json").stat().st_nlink, 1)

    def test_authenticated_action_gets_actual_known_503_and_checks_graceful_sidecar(self):
        with self.room(stop_reply="exact") as (room, port, records), self.pair(port, records) as (_, bridge):
            self.wait_for_in_flight_action(bridge)
            room.send_signal(signal.SIGTERM)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 0, diagnostic)
            self.assertTrue((self.root / "stop-response-sent").is_file())
            self.assertEqual(json.loads(diagnostic)["loop"]["reason"], "verified_graceful_room_stop")

    def test_generic_and_duplicate_503_stay_errors_even_when_evidence_is_graceful(self):
        for mode in ("generic", "duplicate"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as tmp:
                old = self.root
                self.root = Path(tmp).resolve()
                try:
                    with self.room(stop_reply=mode) as (room, port, records), self.pair(port, records) as (_, bridge):
                        self.wait_for_in_flight_action(bridge)
                        room.send_signal(signal.SIGTERM)
                        code, diagnostic = self.finish(bridge)
                        self.assertEqual(code, 2, diagnostic)
                        self.assertEqual(room.wait(timeout=4), 0)
                        self.assertTrue((self.root / "stop-response-sent").is_file())
                        self.assertNotIn("verified_graceful_room_stop", diagnostic)
                        self.assertEqual(json.loads((records / "termination.json").read_text())["reason"],
                                         "graceful_stop")
                finally:
                    self.root = old

    def test_known_503_does_not_turn_strict_interruption_into_graceful(self):
        with self.room(stop_reply="exact") as (_, port, records), self.pair(port, records) as (car, bridge):
            self.wait_for_in_flight_action(bridge)
            car.release()
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 2, diagnostic)
            self.assertTrue((self.root / "stop-response-sent").is_file())
            self.assertNotIn("verified_graceful_room_stop", diagnostic)
            self.assertEqual(json.loads((records / "termination.json").read_text())["reason"], "actor_left")

    def test_known_503_is_typed_only_for_authenticated_observation_or_action(self):
        for method, path, authorized, status, exact, expected in (
            ("GET", "/observation", True, 503, True, RoomStopping),
            ("POST", "/action", True, 503, True, RoomStopping),
            ("GET", "/observation", False, 503, True, RoomHTTPError),
            ("POST", "/leave", True, 503, True, RoomHTTPError),
            ("GET", "/observation", True, 502, True, RoomHTTPError),
            ("GET", "/observation", True, 503, False, RoomHTTPError),
        ):
            with self.subTest(method=method, path=path, authenticated=authorized, status=status, exact=exact):
                actor = LiveClient("walker")
                actor._token = "fixture-token"
                reply = Mock(status=status)
                reply.read.return_value = (b'{"error":"Simulation stopped"}' if exact else
                                           b'[["error","Simulation stopped"]]')
                with patch("opg.client.http.client.HTTPConnection") as connection:
                    connection.return_value.getresponse.return_value = reply
                    with self.assertRaises(RoomHTTPError) as failure:
                        actor._request(method, path, 200, authenticated=authorized)
                self.assertIs(type(failure.exception), expected)
                self.assertEqual(failure.exception.status, status)

    def test_killed_room_with_no_final_evidence_remains_failure(self):
        with self.room() as (room, port, records), self.pair(port, records) as (_, bridge):
            room.kill()
            room.wait(timeout=3)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 2, diagnostic)
            self.assertIn("verify recording separately", diagnostic)
            self.assertFalse((records / "termination.json").exists())

    def test_graceful_stop_from_unrelated_recording_remains_failure(self):
        other = self.root / "different"
        capture_inputs(other)
        with self.room() as (room, port, _), self.pair(port, other, mode="hold") as (_, bridge):
            self.graceful_then_reply(room, port)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 2, diagnostic)
            self.assertIn("verify recording separately", diagnostic)
            self.assertNotIn("verified_graceful_room_stop", diagnostic)

    def test_explicit_actor_departure_is_not_graceful(self):
        with self.room() as (_, port, records), self.pair(port, records) as (car, bridge):
            car.release()
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 2, diagnostic)
            self.assertNotIn("verified_graceful_room_stop", diagnostic)

    def test_loss_before_started_client_is_not_verified(self):
        with self.room() as (room, port, records), self.pair(port, records, ready=False) as (_, bridge):
            room.send_signal(signal.SIGTERM)
            code, diagnostic = self.finish(bridge)
            self.assertEqual(code, 2, diagnostic)
            self.assertNotIn("verified_graceful_room_stop", diagnostic)

    def test_malformed_and_eof_remain_controller_errors(self):
        for mode in ("malformed", "eof"):
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as temp:
                old = self.root
                self.root = Path(temp).resolve()
                try:
                    with self.room() as (_, port, records), self.pair(port, records, mode=mode) as (_, bridge):
                        code, diagnostic = self.finish(bridge)
                        self.assertEqual(code, 2, diagnostic)
                        self.assertIn("controller pipe or protocol error", diagnostic)
                finally:
                    self.root = old

    def test_persistent_second_sidecar_link_is_not_accepted(self):
        records = self.root / "local"
        capture_inputs(records)
        os.link(records / "receipt.json", self.root / "persistent-link.json")
        with self.assertRaisesRegex(ValueError, "bounded wait"):
            _stop_files(records, time.monotonic() + .12)

    def test_nonblocking_reply_pipe_guard_rejects_already_closed_or_unsolicited(self):
        for closure in (False, True):
            r1, w1 = os.pipe()
            r2, w2 = os.pipe()
            try:
                with PolicyWire("walker", r1, w2) as wire:
                    _require_open_reply_pipe(wire)
                    if closure:
                        os.close(w1)
                        w1 = None
                    else:
                        os.write(w1, b"x")
                    with self.assertRaises(PolicyWireError):
                        _require_open_reply_pipe(wire)
            finally:
                for fd in (r1, w1, r2, w2):
                    if fd is not None:
                        os.close(fd)


if __name__ == "__main__":
    unittest.main()
