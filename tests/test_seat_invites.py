"""Role-specific invite admission over the actual loopback HTTP handler."""
import http.client
import io
import json
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from http.server import ThreadingHTTPServer

from opg.engine import ToyEngine
from opg.seat_invites import HEADER, SCHEMA, SeatInviteError, write_new_invites
from opg.server import Room, handlers


class SeatInviteTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.destination = self.root / "seat.json"
        admission = write_new_invites(self.destination)
        value = json.loads(self.destination.read_bytes())
        self.assertEqual(set(value), {"schema", "invites"})
        self.assertEqual(value["schema"], SCHEMA)
        self.invites = value["invites"]
        self.trace = io.StringIO()
        self.room = Room(ToyEngine(), self.trace, paired_start=True, seat_invites=admission)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), handlers(self.room))
        worker = threading.Thread(target=self.http.serve_forever, kwargs={"poll_interval": .02})
        worker.start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(worker.join, 2)
        self.addCleanup(self.http.shutdown)

    def req(self, path, payload=None, *, headers=(), bearer=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.http.server_port, timeout=2)
        try:
            data = None if payload is None else json.dumps(payload).encode("utf-8")
            conn.putrequest("GET" if data is None else "POST", path)
            if data is not None:
                conn.putheader("Content-Length", str(len(data)))
            for key, value in headers:
                conn.putheader(key, value)
            if bearer is not None:
                conn.putheader("Authorization", "Bearer " + bearer)
            conn.endheaders()
            if data is not None:
                conn.send(data)
            response = conn.getresponse()
            return response.status, json.loads(response.read())
        finally:
            conn.close()

    def join(self, role, *invites, mode="manual"):
        return self.req("/join", {"role": role, "mode": mode},
                        headers=[(HEADER, invite) for invite in invites])

    def test_assigned_roles_can_pair_without_disclosing_invites(self):
        denied = 403, {"error": "Valid seat invite required"}
        for bad in ((), ("invalid",), (self.invites["walker"],),
                    (self.invites["car"], self.invites["car"])):
            self.assertEqual(self.join("car", *bad), denied)
        self.assertEqual(self.join("car", self.invites["car"], mode="invalid")[0], 400)
        joined = {}
        for role, invite in self.invites.items():
            code, actor = self.join(role, invite)
            self.assertEqual(code, 201)
            self.assertNotEqual(actor["token"], invite)
            joined[role] = actor["token"]
            self.assertEqual(self.join(role, invite), denied)
        for role, action in {
            "car": {"steer": 0, "throttle": 1, "brake": 0},
            "walker": {"dx": 0, "dy": 1, "speed": 1},
        }.items():
            self.assertEqual(self.req("/ready", {"action": action}, bearer=joined[role])[0], 200)
        with self.room.lock:
            self.room.advance()
        rows = [json.loads(line) for line in self.trace.getvalue().splitlines()]
        self.assertEqual(rows[1]["tick"], 1)
        self.assertEqual({item["role"]: item["source"] for item in rows[1]["applied"].values()},
                         {"car": "command", "walker": "command"})
        self.assertEqual(self.req("/leave", {}, bearer=joined["car"])[0], 200)
        self.assertEqual(self.join("car", self.invites["car"]), denied)
        status = json.dumps(self.req("/status"))
        for invite in self.invites.values():
            self.assertNotIn(invite, self.trace.getvalue())
            self.assertNotIn(invite, status)

    def test_two_concurrent_claims_consume_only_once(self):
        with ThreadPoolExecutor(max_workers=2) as executor:
            calls = [executor.submit(self.join, "car", self.invites["car"]) for _ in range(2)]
        self.assertEqual(sorted(call.result()[0] for call in calls), [201, 403])

    def test_exclusive_owner_only_file_and_no_symlink_overwrite(self):
        self.assertEqual(stat.S_IMODE(self.destination.stat().st_mode), 0o600)
        self.assertNotEqual(self.invites["car"], self.invites["walker"])
        self.assertTrue(all(len(token) == 64 and int(token, 16) for token in self.invites.values()))
        initial = self.destination.read_bytes()
        alias = self.root / "alias"
        alias.symlink_to(self.destination)
        for path in (self.destination, alias):
            with self.assertRaisesRegex(SeatInviteError, "new private"):
                write_new_invites(path)
        self.assertEqual(initial, self.destination.read_bytes())

    def test_startup_rejects_existing_or_conflicting_destination(self):
        trace = self.root / "trace.jsonl"
        for path in (self.destination, trace):
            result = subprocess.run(
                [sys.executable, "-m", "opg.server", "--seat-invites", str(path),
                 "--trace", str(trace)], capture_output=True, text=True, timeout=5,
            )
            self.assertEqual(result.returncode, 2)
            self.assertFalse(trace.exists())
            for invite in self.invites.values():
                self.assertNotIn(invite, result.stderr + result.stdout)
