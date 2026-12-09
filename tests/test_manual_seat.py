from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time
import unittest

from opg.client import LiveClient
from opg.manual_seat import _Lines
from opg.practice import _announce, _stop
from opg.seat_file import load_seat_invite


@unittest.skipUnless(os.name == "posix", "manual seat uses POSIX pipes")
class ManualSeatTest(unittest.TestCase):
    @contextmanager
    def room(self, directory, *, invites=False):
        trace = directory / "trace.jsonl"
        receipt = directory / "receipt.json"
        termination = directory / "termination.json"
        announce = directory / "room.log"
        arguments = [
            sys.executable, "-m", "opg", "server", "--port", "0", "--paired-start",
            "--strict-paired-continuity", "--trace", str(trace), "--receipt", str(receipt),
            "--termination", str(termination),
        ]
        sidecar = directory / "invites.json" if invites else None
        if sidecar is not None:
            arguments.extend(("--seat-invites", str(sidecar)))
        with announce.open("wb") as log:
            process = subprocess.Popen(arguments, stdout=log, stderr=subprocess.DEVNULL,
                                       start_new_session=True)
            try:
                ready = _announce(announce, process, [])
                self.assertIsNotNone(ready)
                yield process, *ready, sidecar
            finally:
                _stop(process, signal.SIGTERM)

    @contextmanager
    def manual(self, directory, role, port, *flags):
        log, err = directory / "seat.log", directory / "seat.err"
        with log.open("wb") as stdout, err.open("wb") as stderr:
            process = subprocess.Popen(
                [sys.executable, "-m", "opg.manual_seat", role, "--port", str(port), *flags],
                stdin=subprocess.PIPE, stdout=stdout, stderr=stderr, start_new_session=True,
            )
            try:
                yield process, log, err
            finally:
                _stop(process, signal.SIGTERM)
                process.stdin.close()

    def wait_for(self, predicate):
        until = time.monotonic() + 3
        while time.monotonic() < until:
            if predicate():
                return
            time.sleep(.01)
        self.fail("A scripted terminal/room condition did not become true")

    @staticmethod
    def send(process, payload):
        process.stdin.write(payload)
        process.stdin.flush()

    def test_independent_pipe_seat_waits_for_peer_and_only_moves_when_commanded(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.room(directory, invites=True) as (room, url, port, invite):
                walker = LiveClient("walker", mode="policy", url=url, timeout=.5)
                walker.join(invite=load_seat_invite(invite, "walker"))
                with self.manual(directory, "car", port, "--seat-invites", str(invite),
                                 "--seconds", "8") as (terminal, log, err):
                    self.wait_for(lambda: "Joined car as manual" in log.read_text())
                    self.wait_for(lambda: "stop the room launcher before either seat quits"
                                  in log.read_text())
                    self.send(terminal, b"status\n")
                    self.wait_for(lambda: "STAGING (you not ready; walker not ready)" in log.read_text())
                    staging_line = next(line for line in log.read_text().splitlines()
                                        if line.startswith("STAGING ("))
                    self.assertIn("sample tick 0", staging_line)
                    self.assertIn("speed 0.0 m/s", staging_line)
                    self.assertIn("last accepted schedule: none for a running tick", staging_line)
                    # Before release, even explicitly typing forward does not move the car.
                    self.send(terminal, b"forward\nprivate-unknown-input\nready\nstatus\n")
                    self.wait_for(lambda: "WAITING (you ready; walker not ready)" in log.read_text())
                    self.assertIn("Neutral ready acknowledged", log.read_text())
                    self.assertIn("Ignored unknown command", log.read_text())
                    self.assertIn("only after the trial starts", log.read_text())
                    self.assertNotIn("private-unknown-input", log.read_text())
                    status = walker.trial_status()
                    self.assertEqual(status["tick"], 0)
                    self.assertEqual(status["ready"], {"car": True, "walker": False})
                    walker.ready({"dx": 0, "dy": 1, "speed": 1})
                    self.wait_for(lambda: "trial is running" in log.read_text())
                    self.send(terminal, b"forward\n")
                    self.wait_for(lambda: "Selected forward" in log.read_text())
                    self.wait_for(lambda: walker.trial_status()["tick"] >= 8)
                    self.assertNotIn("RUNNING | sample tick", log.read_text())
                    self.send(terminal, b"status\n")
                    self.wait_for(lambda: "last accepted schedule: forward for tick" in log.read_text())
                    state_line = next(line for line in log.read_text().splitlines()
                                      if line.startswith("RUNNING |"))
                    self.assertIn("nearby walker: x", state_line)
                    self.assertIn("selected: forward", state_line)
                    self.assertIn("acknowledged, not verified applied", state_line)
                    # Stop the server first. Do not have the manual or policy seat depart.
                    self.assertEqual(_stop(room, signal.SIGTERM), 0)
                    self.assertEqual(terminal.wait(timeout=3), 0, err.read_text())
                    self.assertIn("Check the launcher for the recording outcome.", log.read_text())
            frames = [json.loads(line) for line in
                      (directory / "trace.jsonl").read_text().splitlines()[1:]]
            car_rows = [next(row for row in frame["applied"].values() if row["role"] == "car")
                        for frame in frames]
            self.assertEqual(car_rows[0]["action"], {"steer": 0, "throttle": 0, "brake": 1})
            self.assertEqual({row["mode"] for row in car_rows}, {"manual"})
            self.assertTrue(any(row["source"] == "command" and row["action"]["throttle"] == .4
                                for row in car_rows[1:]))
            self.assertEqual(json.loads((directory / "termination.json").read_text())["reason"],
                             "graceful_stop")
            self.assertNotIn(walker.actor_id, log.read_text() + err.read_text())
            for code in json.loads(invite.read_text())["invites"].values():
                self.assertNotIn(code, log.read_text() + err.read_text())

    def test_existing_role_refused_and_missing_peer_times_out_without_ticks(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.room(directory) as (room, url, port, _):
                occupied = LiveClient("walker", mode="policy", url=url)
                occupied.join()
                with self.manual(directory, "walker", port, "--seconds", ".4") as (terminal, log, err):
                    self.assertEqual(terminal.wait(timeout=3), 2)
                    self.assertIn("refused the session", err.read_text())
                occupied.release()
                with self.manual(directory, "car", port, "--seconds", ".5") as (terminal, log, err):
                    self.wait_for(lambda: "Joined car as manual" in log.read_text())
                    self.send(terminal, b"ready\n")
                    self.assertEqual(terminal.wait(timeout=3), 1, err.read_text())
                    self.assertIn("Timed out waiting for a paired start.", log.read_text())
                self.assertEqual(_stop(room, signal.SIGTERM), 0)
            self.assertEqual(json.loads((directory / "receipt.json").read_text())["ticks"], 0)

    def test_periodic_feedback_is_opt_in_and_bounded(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            with self.room(directory) as (room, _url, port, _):
                with self.manual(directory, "walker", port, "--seconds", "1.3",
                                 "--status-interval", ".5") as (terminal, log, err):
                    self.assertEqual(terminal.wait(timeout=4), 1, err.read_text())
                    samples = [line for line in log.read_text().splitlines()
                               if line.startswith("STAGING (")]
                    self.assertGreaterEqual(len(samples), 1)
                    self.assertLessEqual(len(samples), 2)
                    self.assertTrue(all("sample tick 0" in line for line in samples))
                    self.assertTrue(all("no peer in scoped sample" in line for line in samples))
                self.assertEqual(_stop(room, signal.SIGTERM), 0)

    def test_oversized_line_is_discarded_including_a_valid_looking_suffix(self):
        read, write = os.pipe()
        try:
            source = _Lines(read)
            os.write(write, b"x" * 300 + b"ready\nready\n")
            self.assertEqual(source.poll(.1), [])
            self.assertEqual(source.poll(.1), [None, "ready"])
        finally:
            os.close(read)
            os.close(write)


if __name__ == "__main__":
    unittest.main()
