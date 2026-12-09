"""Test policy invite admission with an actual trusted local room."""
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Thread
import unittest

from opg.engine import ToyEngine
from opg.seat_file import SeatFileError, load_seat_invite
from opg.seat_invites import write_new_invites
from opg.server import Room, handlers


@contextmanager
def gated_room(invites, trace):
    room = Room(ToyEngine(), trace, seat_invites=invites)
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as http:
        server = Thread(target=http.serve_forever, kwargs={"poll_interval": .02})
        ticker = Thread(target=room.run)
        server.start()
        ticker.start()
        try:
            yield room, http.server_port
        finally:
            room.stop.set()
            ticker.join(2)
            http.shutdown()
            server.join(2)


class PolicySeatTest(unittest.TestCase):
    def test_role_only_secure_file_and_denials(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "seats.json"
            write_new_invites(path)
            raw = path.read_bytes()
            tokens = json.loads(raw)["invites"]
            self.assertEqual(load_seat_invite(path, "walker"), tokens["walker"])
            link = path.with_name("linked.json")
            link.symlink_to(path)
            with self.assertRaises(SeatFileError):
                load_seat_invite(link, "car")
            path.chmod(0o644)
            with self.assertRaises(SeatFileError):
                load_seat_invite(path, "car")
            path.chmod(0o600)
            path.write_bytes(raw.replace(b'"schema":', b'"schema": "duplicate", "schema":', 1))
            with self.assertRaises(SeatFileError):
                load_seat_invite(path, "car")

    def test_cli_joins_assigned_seat_and_does_not_disclose_invites(self):
        with TemporaryDirectory() as folder:
            path = Path(folder) / "private-seats.json"
            seats = write_new_invites(path)
            invites = json.loads(path.read_bytes())["invites"]
            trace = StringIO()
            with gated_room(seats, trace) as (room, port):
                spec = Path(__file__).resolve().parents[1] / "examples/car_rule_policy.json"
                cmd = [sys.executable, "-m", "opg.live_rule", str(spec), "--port", str(port),
                       "--seconds", ".3", "--seat-invites", str(path)]
                first = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
                second = subprocess.run(cmd, capture_output=True, text=True, timeout=4)
                self.assertEqual(first.returncode, 0, first.stderr)
                self.assertGreater(json.loads(first.stdout)["loop"]["accepted_acknowledgments"], 0)
                self.assertEqual(second.returncode, 2)
                self.assertNotIn(str(path), first.stdout + first.stderr + second.stderr)
                self.assertEqual(room.status()["slots"]["car"]["state"], "unclaimed")
            for token in invites.values():
                self.assertNotIn(token, first.stdout + first.stderr + second.stderr + trace.getvalue())
