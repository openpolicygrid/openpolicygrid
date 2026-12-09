import io
import json
import threading
import unittest
from http.server import ThreadingHTTPServer

from opg.client import LiveClient, RoomHTTPError
from opg.engine import ToyEngine
from opg.server import Room, handlers


FIELD = "source_observation_tick"
CAR = {"steer": 0, "throttle": .2, "brake": 0}
WALKER = {"dx": 0, "dy": 1, "speed": 1}


class ObservationSourceTest(unittest.TestCase):
    def test_live_sdk_preserves_field_only_on_its_command(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace)
        with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
            thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": .01})
            thread.start()
            try:
                client = LiveClient("car", url=f"http://127.0.0.1:{server.server_port}")
                with client as actor:
                    with room.lock:
                        room.advance()
                    observed = actor.observe()["tick"]
                    self.assertEqual(observed, 1)
                    with room.lock:
                        room.advance()
                    with self.assertRaises(ValueError):
                        actor.submit(CAR, tick=3, source_observation_tick=True)
                    with self.assertRaises(RoomHTTPError):
                        actor.submit(CAR, tick=4, source_observation_tick=3)
                    actor.submit(CAR, tick=3, source_observation_tick=observed)
                    actor.submit(CAR, tick=5)
                    with room.lock:
                        for _ in range(6):
                            room.advance()
                rows = [json.loads(line) for line in trace.getvalue().splitlines()[1:]]
                applied = {row["tick"]: next(iter(row["applied"].values())) for row in rows}
                self.assertEqual((applied[3]["accepted_after_tick"], applied[3][FIELD]), (2, 1))
                for tick, source in ((4, "hold"), (5, "command"), (8, "fallback")):
                    self.assertEqual(applied[tick]["source"], source)
                    self.assertNotIn(FIELD, applied[tick])
            finally:
                server.shutdown()
                thread.join(timeout=2)

    def test_room_rejects_invalid_and_old_labels_before_admission(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace, clock=lambda: 0)
        actor = room.join("car", "policy")["actor"]
        for _ in range(129):
            room.advance()
        for wrong in (True, -1, 0, 130, None, 1.0, "1"):
            with self.subTest(wrong=wrong), self.assertRaisesRegex(ValueError, "observation tick"):
                room.command(actor, {"tick": 130, "action": CAR, FIELD: wrong})
        room.command(actor, {"tick": 130, "action": CAR, FIELD: 1})
        room.advance()
        last = json.loads(trace.getvalue().splitlines()[-1])
        self.assertEqual(last["applied"][actor][FIELD], 1)

    def test_paired_ready_does_not_imply_source_observation(self):
        trace = io.StringIO()
        room = Room(ToyEngine(), trace, paired_start=True)
        car = room.join("car", "policy")["actor"]
        walker = room.join("walker", "manual")["actor"]
        room.ready(car, {"action": CAR})
        room.ready(walker, {"action": WALKER})
        room.advance()
        row = json.loads(trace.getvalue().splitlines()[-1])
        for applied in row["applied"].values():
            self.assertEqual(applied["source"], "command")
            self.assertNotIn(FIELD, applied)


if __name__ == "__main__":
    unittest.main()
