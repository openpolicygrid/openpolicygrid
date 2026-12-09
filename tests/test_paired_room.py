from contextlib import contextmanager
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from opg.capture_resolve import load_ticket, resolve_capture
from opg.client import LiveClient
from opg.paired_room import _announce, paired_room
from opg.seat_invites import HEADER as SEAT_INVITE_HEADER


@unittest.skipUnless(os.name == "posix", "requires POSIX process shutdown")
class PairedRoomTest(unittest.TestCase):
    @contextmanager
    def launch(self, root, seconds, *options):
        output = root / "recording"
        log = root / "launcher.log"
        with log.open("wb") as logging:
            process = subprocess.Popen(
                [sys.executable, "-m", "opg.paired_room", str(output),
                 "--seconds", str(seconds), *options],
                stdout=logging, stderr=subprocess.STDOUT,
            )
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline:
                    details = log.read_text()
                    port = re.search(r"http://127\.0\.0\.1:(\d+)/", details)
                    if port:
                        break
                    if process.poll() is not None:
                        self.fail(details)
                    time.sleep(.01)
                else:
                    self.fail("Room did not announce a local port")
                yield process, output, log, int(port[1])
            finally:
                if process.poll() is None:
                    process.terminate()
                    try:
                        process.wait(timeout=8)
                    except subprocess.TimeoutExpired:
                        process.kill()
                        process.wait(timeout=3)

    def request(self, client, path, body=None, *, token=None, invite=None, expected=200):
        headers = {}
        if token is not None:
            headers["Authorization"] = f"Bearer {token}"
        if invite is not None:
            headers[SEAT_INVITE_HEADER] = invite
        client.request("GET" if body is None else "POST", path,
                       body=None if body is None else json.dumps(body), headers=headers)
        with client.getresponse() as response:
            message = json.loads(response.read())
            self.assertEqual(response.status, expected, message)
            return message

    def test_refuses_existing_directory_and_invalid_deadline(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            marker = root / "marker"
            marker.write_text("unchanged")
            with self.assertRaises(FileExistsError):
                paired_room(root)
            self.assertEqual(list(root.iterdir()), [marker])
            self.assertEqual(marker.read_text(), "unchanged")
            with self.assertRaises(ValueError):
                paired_room(root / "output", seconds=float("nan"))
            self.assertFalse((root / "output").exists())

    def test_two_clients_supply_their_own_tick_one_actions(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 10, "--require-invite") as (process, out, log, port):
                self.assertEqual(stat.S_IMODE(out.stat().st_mode), 0o700)
                sidecar = out / ".seat-invites.json"
                invites = json.loads(sidecar.read_text())["invites"]
                self.assertNotEqual(invites["car"], invites["walker"])
                car = HTTPConnection("127.0.0.1", port, timeout=2)
                walker = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    car_seat = self.request(car, "/join", {"role": "car", "mode": "manual"},
                                            invite=invites["car"], expected=201)
                    walker_seat = self.request(
                        walker, "/join", {"role": "walker", "mode": "policy"},
                        invite=invites["walker"], expected=201,
                    )
                    car_action = {"steer": 0.25, "throttle": 0.5, "brake": 0}
                    walker_action = {"dx": 0, "dy": 1, "speed": 1.1}
                    self.request(car, "/ready", {"action": car_action}, token=car_seat["token"])
                    staged = self.request(car, "/trial-status")
                    self.assertEqual(staged["tick"], 0)
                    self.assertEqual(staged["ready"], {"car": True, "walker": False})
                    self.request(walker, "/ready", {"action": walker_action},
                                 token=walker_seat["token"])
                    until = time.monotonic() + 3
                    while time.monotonic() < until:
                        if self.request(walker, "/trial-status")["tick"] >= 1:
                            break
                        time.sleep(.02)
                    else:
                        self.fail("Paired trial did not tick")
                finally:
                    car.close()
                    walker.close()
                process.send_signal(signal.SIGINT)
                self.assertEqual(process.wait(timeout=8), 0, log.read_text())
                trace = [json.loads(line) for line in (out / "trace.jsonl").read_text().splitlines()]
                frame = trace[1]
                self.assertEqual(frame["tick"], 1)
                self.assertEqual(frame["applied"][car_seat["actor"]]["action"], car_action)
                self.assertEqual(frame["applied"][walker_seat["actor"]]["action"], walker_action)
                self.assertEqual({row["source"] for row in frame["applied"].values()}, {"command"})
                summary = (out / "paired-room.json").read_text()
                self.assertEqual(json.loads(summary)["status"], "paired_start_recorded")
                self.assertEqual(json.loads(summary)["stop_reason"], "signal")
                self.assertFalse(sidecar.exists())
                for secret in (*invites.values(), car_seat["token"], walker_seat["token"]):
                    self.assertNotIn(secret, log.read_text() + summary)

    def strict_start(self, port):
        client = HTTPConnection("127.0.0.1", port, timeout=2)
        try:
            seats = {role: self.request(client, "/join", {"role": role, "mode": "manual"},
                                        expected=201) for role in ("car", "walker")}
            self.request(client, "/ready", {"action": {"steer": 0, "throttle": .5, "brake": 0}},
                         token=seats["car"]["token"])
            self.request(client, "/ready", {"action": {"dx": 0, "dy": 1, "speed": 1}},
                         token=seats["walker"]["token"])
            deadline = time.monotonic() + 3
            while time.monotonic() < deadline:
                if self.request(client, "/trial-status")["tick"] >= 1:
                    break
                time.sleep(.01)
            else:
                self.fail("Strict room did not start")
            return seats
        finally:
            client.close()

    def test_strict_departure_publishes_interruption_instead_of_unexpected_exit(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 10, "--strict-paired-continuity",
                             "--save-first-capture") as (
                process, out, log, port
            ):
                seats = self.strict_start(port)
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    self.request(client, "/capture-ticket")
                    # Leave enough time for the independent launcher poller to
                    # see an eligible frame before the strict interruption.
                    time.sleep(.55)
                    self.request(client, "/leave", {}, token=seats["walker"]["token"])
                finally:
                    client.close()
                self.assertEqual(process.wait(timeout=3), 0, log.read_text())
                self.assertIn("trial was interrupted", log.read_text())
                summary = json.loads((out / "paired-room.json").read_text())
                end = json.loads((out / "termination.json").read_text())
                self.assertEqual(summary["status"], "paired_trial_interrupted")
                self.assertEqual(summary["stop_reason"], "actor_left")
                self.assertEqual(summary["capture_status"], "skipped_interrupted")
                self.assertFalse((out / "capture-ticket.json").exists())
                self.assertEqual(summary["trace_sha256"], end["trace_sha256"])
                self.assertEqual(summary["frame_rows"], end["last_tick"])
                for seat in seats.values():
                    self.assertNotIn(seat["token"], json.dumps(summary) + json.dumps(end))

    def test_strict_inactive_seat_expires_without_a_launcher_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 12, "--strict-paired-continuity") as (
                process, out, log, port
            ):
                seats = self.strict_start(port)
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    deadline = time.monotonic() + 9
                    while process.poll() is None and time.monotonic() < deadline:
                        try:
                            client.request("GET", "/observation", headers={
                                "Authorization": "Bearer " + seats["walker"]["token"],
                            })
                            with client.getresponse() as observation:
                                observation.read()
                                if observation.status == 503:
                                    break
                                self.assertEqual(observation.status, 200)
                        except (ConnectionError, TimeoutError):
                            # The listener may have closed while this request was in flight.
                            break
                        time.sleep(.1)
                finally:
                    client.close()
                self.assertEqual(process.wait(timeout=3), 0, log.read_text())
                summary = json.loads((out / "paired-room.json").read_text())
                self.assertEqual(summary["status"], "paired_trial_interrupted")
                self.assertEqual(summary["stop_reason"], "lease_expired")

    def test_strict_prestart_departure_preserves_staging_only_timeout(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 1, "--strict-paired-continuity",
                             "--save-first-capture") as (
                process, out, log, port
            ):
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    seat = self.request(client, "/join", {"role": "car", "mode": "manual"},
                                        expected=201)
                    self.request(client, "/leave", {}, token=seat["token"])
                    self.assertEqual(self.request(client, "/trial-status")["tick"], 0)
                finally:
                    client.close()
                self.assertEqual(process.wait(timeout=3), 0, log.read_text())
                summary = json.loads((out / "paired-room.json").read_text())
                end = json.loads((out / "termination.json").read_text())
                self.assertEqual(summary["status"], "no_started_trial_recorded")
                self.assertEqual(summary["stop_reason"], "timeout")
                self.assertEqual(summary["termination_reason"], "graceful_stop")
                self.assertEqual(end["stage"], "staging")
                self.assertEqual(end["last_tick"], 0)
                self.assertEqual(summary["capture_status"], "skipped_no_start")
                self.assertFalse((out / "capture-ticket.json").exists())

    def test_clean_capture_is_observed_then_resolved_against_the_exact_trace(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 10, "--strict-paired-continuity",
                             "--save-first-capture") as (process, out, log, port):
                url = f"http://127.0.0.1:{port}/"
                car = LiveClient("car", mode="manual", url=url)
                walker = LiveClient("walker", mode="policy", url=url)
                car.join()
                walker.join()
                car.ready({"steer": 0, "throttle": .2, "brake": 0})
                walker.ready({"dx": 0, "dy": 1, "speed": 1})
                deadline = time.monotonic() + 3
                while walker.trial_status()["tick"] < 1:
                    self.assertLess(time.monotonic(), deadline)
                    time.sleep(.01)
                # Each client stays joined until after the launcher closes the room.
                time.sleep(.65)
                ticket_path = out / "capture-ticket.json"
                self.assertFalse(ticket_path.exists())
                process.send_signal(signal.SIGINT)
                self.assertEqual(process.wait(timeout=5), 0, log.read_text())
                summary = json.loads((out / "paired-room.json").read_text())
                end = json.loads((out / "termination.json").read_text())
                self.assertEqual(summary["capture_status"], "saved")
                self.assertEqual(summary["status"], "paired_start_recorded")
                self.assertEqual(end["reason"], "graceful_stop")
                with ticket_path.open("rb") as stream:
                    ticket = load_ticket(stream)
                with (out / "trace.jsonl").open("rb") as stream:
                    resolved = resolve_capture(stream, ticket)
                self.assertEqual(resolved["trace_sha256"], summary["trace_sha256"])
                self.assertLess(ticket["tick"], summary["frame_rows"])

    def test_strict_after_start_signal_is_a_planned_stop(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 10, "--strict-paired-continuity") as (
                process, out, log, port
            ):
                self.strict_start(port)
                process.send_signal(signal.SIGINT)
                self.assertEqual(process.wait(timeout=3), 0, log.read_text())
                summary = json.loads((out / "paired-room.json").read_text())
                self.assertEqual(summary["status"], "paired_start_recorded")
                self.assertEqual(summary["stop_reason"], "signal")
                self.assertEqual(summary["termination_reason"], "graceful_stop")

    def test_unplanned_graceful_child_exit_does_not_publish_summary(self):
        def stop_child(path, process, interrupted):
            listening = _announce(path, process, interrupted)
            self.assertIsNotNone(listening)
            process.terminate()
            self.assertEqual(process.wait(timeout=3), 0)
            return listening

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "recording"
            with patch("opg.paired_room._announce", side_effect=stop_child):
                with self.assertRaisesRegex(RuntimeError, "stopped unexpectedly"):
                    paired_room(output, strict_paired_continuity=True)
            self.assertTrue((output / "termination.json").is_file())
            self.assertFalse((output / "paired-room.json").exists())

    def test_rejected_termination_does_not_publish_summary(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "recording"
            with patch("opg.termination_verify.verify_termination",
                       side_effect=ValueError("termination did not validate")):
                with self.assertRaisesRegex(ValueError, "termination did not validate"):
                    paired_room(output, seconds=.25, strict_paired_continuity=True)
            self.assertFalse((output / "paired-room.json").exists())

    def test_missing_seat_times_out_with_clean_zero_tick_receipt(self):
        with tempfile.TemporaryDirectory() as temporary:
            with self.launch(Path(temporary), 1) as (process, out, log, port):
                client = HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    seat = self.request(client, "/join", {"role": "car", "mode": "manual"},
                                        expected=201)
                    self.request(client, "/ready", {
                        "action": {"steer": 0, "throttle": 0.5, "brake": 0},
                    }, token=seat["token"])
                finally:
                    client.close()
                self.assertEqual(process.wait(timeout=8), 0, log.read_text())
                self.assertIn("No paired trial started", log.read_text())
                self.assertEqual(len((out / "trace.jsonl").read_text().splitlines()), 1)
                self.assertEqual(json.loads((out / "receipt.json").read_text())["ticks"], 0)
                summary = json.loads((out / "paired-room.json").read_text())
                self.assertEqual(summary["status"], "no_started_trial_recorded")
                self.assertEqual(summary["stop_reason"], "timeout")
                self.assertEqual(summary["receipt_status"], "matches_local_clean_stop")
                self.assertNotIn("capture_status", summary)
                self.assertFalse((out / "capture-ticket.json").exists())


if __name__ == "__main__":
    unittest.main()
