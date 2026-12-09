import hashlib
import io
import json
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from opg.encounter_plan import build_encounter_plan
from opg.engine import ToyEngine
from opg.server import FALLBACK, Room, handlers
from opg.trace_audit import audit
from test_room_status import listener


class CaptureTicketTests(unittest.TestCase):
    def setUp(self):
        self.trace = io.StringIO()
        self.room = Room(ToyEngine(), self.trace, clock=lambda: 1.0)

    def pair(self):
        owners = {}
        for role, mode in (("car", "manual"), ("walker", "policy")):
            owners[role] = self.room.join(role, mode)
            self.room.command(owners[role]["actor"], {
                "tick": 1, "action": FALLBACK[role]})
        return owners

    def test_http_ticket_matches_only_exact_recorded_line(self):
        owners = self.pair()
        with listener(handlers(self.room)) as port:
            url = f"http://127.0.0.1:{port}/capture-ticket"
            with self.assertRaises(HTTPError) as failure:
                urlopen(url)
            with failure.exception as reply:
                self.assertEqual(reply.code, 409)
                self.assertEqual(json.load(reply), {"reason": "awaiting_pair"})
            with self.room.lock:
                self.room.advance()
                leases = {actor: owner["last"] for actor, owner in self.room.actors.items()}
            with urlopen(url) as reply:
                self.assertEqual(reply.headers["Cache-Control"], "no-store")
                ticket = json.load(reply)
            lines = self.trace.getvalue().encode().splitlines(keepends=True)
            self.assertEqual(ticket, {
                "schema": "opg.capture-ticket.v1",
                "recording_id": json.loads(lines[0])["recording_id"],
                "tick": 1,
                "frame_sha256": hashlib.sha256(lines[1]).hexdigest(),
            })
            self.assertRegex(ticket["recording_id"], r"^[0-9a-f]{32}$")
            self.assertNotEqual(ticket["recording_id"], Room(ToyEngine(), io.StringIO()).recording_id)
            for item in owners.values():
                self.assertNotIn(item["token"], json.dumps(ticket))
            self.assertEqual(leases, {actor: owner["last"]
                                      for actor, owner in self.room.actors.items()})
            with self.room.lock:
                self.room.leave(owners["walker"]["actor"])
            with self.assertRaises(HTTPError) as failure:
                urlopen(url)
            with failure.exception as reply:
                self.assertEqual(reply.code, 409)
                self.assertEqual(json.load(reply), {"reason": "awaiting_pair"})
            self.room.fail(RuntimeError("private error"))
            with self.assertRaises(HTTPError) as failure:
                urlopen(url)
            with failure.exception as reply:
                self.assertEqual(reply.code, 503)
                self.assertEqual(json.load(reply), {"reason": "stopped"})

        plan = build_encounter_plan(io.BytesIO(b"".join(lines)), at=[1], role="walker",
                                    baseline="gap", candidate="walk", fixed="yield")
        self.assertEqual(plan["selection"]["ticks"], [1])
        audited = audit(lines)
        self.assertNotIn("unsupported_manifest", json.dumps(audited))
        self.assertNotIn(ticket["recording_id"], json.dumps(audited))

    def test_failed_write_does_not_expose_stale_ticket(self):
        class FailingTrace(io.StringIO):
            fail = False

            def write(self, line):
                return 0 if self.fail else super().write(line)

        out = FailingTrace()
        self.room = Room(ToyEngine(), out, clock=lambda: 1.0)
        self.pair()
        self.room.advance()
        self.assertEqual(self.room.capture_ticket()[0], 200)
        out.fail = True
        with self.assertRaises(OSError):
            self.room.advance()
        self.assertEqual(self.room.capture_ticket(), (409, {"reason": "awaiting_frame"}))
