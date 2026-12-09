import io
import json
import unittest
from urllib.error import HTTPError
from urllib.request import urlopen

from opg.encounter_plan import build_encounter_plan
from opg.engine import ToyEngine
from opg.server import FALLBACK, Room, handlers
from test_room_status import listener


class CaptureStatusTests(unittest.TestCase):
    def payload(self, tick, reason):
        return {
            "schema": 1, "snapshot_tick": tick,
            "eligible_tick": tick if reason == "eligible" else None, "reason": reason,
        }

    def submit(self, room, role, actor, target):
        room.command(actor, {"tick": target, "action": FALLBACK[role]})

    def test_current_pair_requires_both_applied_commands(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace)
        self.assertEqual(room.capture_status(), self.payload(0, "awaiting_pair"))
        car = room.join("car", "manual")["actor"]
        walker = room.join("walker", "policy")["actor"]
        self.submit(room, "car", car, 1)
        self.submit(room, "walker", walker, 2)
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(1, "awaiting_commands"))
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(2, "eligible"))
        plan = build_encounter_plan(io.BytesIO(trace.getvalue().encode()), at=(2,),
                                    role="walker", baseline="gap", candidate="walk", fixed="yield")
        self.assertEqual(plan["selection"]["ticks"], [2])
        room.leave(walker)
        self.assertEqual(room.capture_status(), self.payload(2, "awaiting_pair"))
        replacement = room.join("walker", "policy")["actor"]
        self.submit(room, "walker", replacement, 3)
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(3, "awaiting_commands"))
        self.submit(room, "car", car, 4)
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(4, "eligible"))
        room.engine.actors[car]["x"] = 10.0
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(5, "unsupported_pose"))

    def test_read_only_http_and_stopped(self):
        room = Room(ToyEngine(), io.StringIO())
        car = room.join("car", "manual")["actor"]
        original_lease = room.actors[car]["last"]
        with listener(handlers(room)) as port:
            url = f"http://127.0.0.1:{port}/capture-status"
            with urlopen(url) as reply:
                self.assertEqual(reply.headers["Cache-Control"], "no-store")
                self.assertEqual(json.load(reply), self.payload(0, "awaiting_pair"))
            self.assertEqual(room.actors[car]["last"], original_lease)
            room.fail(RuntimeError("private error"))
            with self.assertRaises(HTTPError) as error:
                urlopen(url)
            with error.exception as reply:
                self.assertEqual(reply.code, 503)
                self.assertEqual(json.load(reply), self.payload(0, "stopped"))

    def test_non_kinematic_is_unsupported_and_writes_required(self):
        class OtherEngine(ToyEngine):
            name = "other"

        room = Room(OtherEngine(), io.StringIO())
        room.advance()
        self.assertEqual(room.capture_status(), self.payload(1, "unsupported_backend"))

        class FailingTrace(io.StringIO):
            fail = False
            def write(self, line):
                if self.fail:
                    raise OSError("failure")
                return super().write(line)

        trace = FailingTrace()
        room = Room(ToyEngine(), trace)
        car = room.join("car", "manual")["actor"]
        walker = room.join("walker", "policy")["actor"]
        self.submit(room, "car", car, 1)
        self.submit(room, "walker", walker, 1)
        trace.fail = True
        with self.assertRaises(OSError):
            room.advance()
        self.assertEqual(room.capture_status(), self.payload(0, "awaiting_pair"))
