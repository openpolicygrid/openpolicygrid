import io
import json
import threading
import unittest
from contextlib import contextmanager
from http.server import ThreadingHTTPServer
from unittest.mock import patch

from opg.client import RoomProtocolError, RoomTransportError, TickRejected
from opg.engine import ToyEngine
from opg.live_loop import run_live_policy
from opg.server import Room, handlers


CAR = {"steer": 0, "throttle": .25, "brake": 0}
WALKER = {"dx": 0, "dy": 1, "speed": .75}


def observation(tick, appearing=True):
    return {"tick": tick, "ego": {} if appearing else None,
            "road": {}, "nearby": []}


class Clock:
    def __init__(self):
        self.now = 0

    def __call__(self):
        return self.now

    def step(self, span):
        self.now += span


class FakeClient:
    def __init__(self, ticks, *, submit_errors=None):
        self.ticks = iter(ticks)
        self.submitted = []
        self.reported_source_ticks = []
        self.exits = []
        self.joins = 0
        self.submit_errors = submit_errors or {}

    def __enter__(self):
        self.joins += 1
        return self

    def __exit__(self, kind, exc, traceback):
        self.exits.append(kind)

    def observe(self):
        return next(self.ticks)

    def submit(self, action, *, tick, source_observation_tick=None):
        self.reported_source_ticks.append(source_observation_tick)
        self.submitted.append((tick, action))
        if tick in self.submit_errors:
            raise self.submit_errors[tick]
        return tick


@contextmanager
def fake_loop(client):
    clock = Clock()
    with (patch("opg.live_loop.LiveClient", return_value=client),
          patch("opg.live_loop.monotonic", clock),
          patch("opg.live_loop.sleep", clock.step)):
        yield clock


@contextmanager
def running_room():
    trace = io.StringIO()
    engine = ToyEngine()
    room = Room(engine, trace)
    with ThreadingHTTPServer(("127.0.0.1", 0), handlers(room)) as server:
        http = threading.Thread(target=server.serve_forever, args=(.02,))
        ticks = threading.Thread(target=room.run)
        ticks.start()
        http.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}", trace, room
        finally:
            server.shutdown()
            http.join(timeout=2)
            room.stop.set()
            ticks.join(timeout=2)
            engine.close()


class LiveLoopTest(unittest.TestCase):
    def test_decides_once_per_ready_tick_and_keeps_newer_targets(self):
        client = FakeClient([observation(0, False), observation(1), observation(1),
                             observation(3), observation(4), observation(6)],
                            submit_errors={5: TickRejected(400)})
        called = []

        def policy(obs):
            called.append(obs["tick"])
            obs["tick"] = 999  # Cannot redirect scheduling after the decision.
            return None if called[-1] == 4 else CAR

        with fake_loop(client):
            stats = run_live_policy("car", policy, seconds=6, poll_interval=1)
        self.assertEqual(called, [1, 3, 4, 6])
        self.assertEqual(client.submitted, [(3, CAR), (5, CAR), (8, CAR)])
        self.assertEqual(client.reported_source_ticks, [1, 3, 6])
        self.assertEqual(client.exits, [None])
        self.assertEqual((stats.reason, stats.elapsed_seconds), ("deadline", 6))
        self.assertEqual((stats.observations, stats.absent_observations,
                          stats.duplicate_observations, stats.decisions), (6, 1, 1, 4))
        self.assertEqual((stats.accepted, stats.rejected, stats.withheld, stats.discarded),
                         (2, 1, 1, 0))

    def test_a_ready_observation_can_follow_absent_at_same_tick(self):
        client = FakeClient([observation(1, False), observation(1)])
        with fake_loop(client):
            stats = run_live_policy("walker", lambda _: WALKER,
                                    seconds=2, lead_ticks=6, poll_interval=1)
        self.assertEqual(client.submitted, [(7, WALKER)])
        self.assertEqual(stats.absent_observations, 1)

    def test_cancel_before_join_or_after_callback_never_submits(self):
        stop = threading.Event()
        stop.set()
        client = FakeClient([])
        with fake_loop(client):
            result = run_live_policy("car", lambda _: CAR, stop_event=stop)
        self.assertEqual(result.reason, "stop_requested")
        self.assertEqual(client.joins, 0)

        stop.clear()
        client = FakeClient([observation(1)])

        def policy(_):
            stop.set()
            return CAR

        with fake_loop(client):
            result = run_live_policy("car", policy, stop_event=stop)
        self.assertEqual((result.reason, result.discarded), ("stop_requested", 1))
        self.assertEqual(client.submitted, [])
        self.assertEqual(client.exits, [None])

    def test_deadline_during_callback_drops_its_output(self):
        client = FakeClient([observation(1)])
        with fake_loop(client) as clock:
            def slow(_):
                clock.step(2)
                return CAR
            result = run_live_policy("car", slow, seconds=1)
        self.assertEqual((result.reason, result.decisions, result.discarded), ("deadline", 1, 1))
        self.assertEqual(client.submitted, [])

    def test_uncertain_submission_or_backwards_tick_ends_session(self):
        ambiguous = FakeClient([observation(1)], submit_errors={3: RoomTransportError("down")})
        with fake_loop(ambiguous), self.assertRaises(RoomTransportError):
            run_live_policy("car", lambda _: CAR)
        self.assertEqual(ambiguous.submitted, [(3, CAR)])
        self.assertEqual(ambiguous.exits, [RoomTransportError])

        backwards = FakeClient([observation(8), observation(7)])
        with fake_loop(backwards), self.assertRaisesRegex(RoomProtocolError, "backwards"):
            run_live_policy("car", lambda _: CAR)
        self.assertEqual(backwards.submitted, [(10, CAR)])
        self.assertEqual(backwards.exits, [RoomProtocolError])

    def test_configuration_is_checked_without_http(self):
        for kwargs in ({"seconds": False}, {"seconds": float("inf")}, {"seconds": 3601},
                       {"lead_ticks": True}, {"lead_ticks": 7}, {"poll_interval": 0},
                       {"poll_interval": float("nan")}, {"timeout": 0},
                       {"url": "http://localhost:8765"}, {"stop_event": 1}):
            with self.subTest(kwargs=kwargs), self.assertRaises((ValueError, TypeError)):
                run_live_policy("car", lambda _: CAR, **kwargs)

    def test_real_loopback_policy_actions_apply_and_exception_releases(self):
        with running_room() as (url, trace, room):
            for role, action in (("car", CAR), ("walker", WALKER)):
                stop = threading.Event()
                axis = "x" if role == "car" else "y"
                initial = []

                def move_until_observed(obs):
                    position = obs["ego"][axis]
                    if not initial:
                        initial.append(position)
                    elif position > initial[0]:
                        stop.set()
                        return None
                    return action

                stats = run_live_policy(role, move_until_observed, url=url,
                                        seconds=2, stop_event=stop)
                self.assertEqual(stats.reason, "stop_requested")
                self.assertGreater(stats.accepted, 0)
                with room.lock:
                    self.assertFalse(room.actors)
                    lines = trace.getvalue().splitlines()[1:]
                self.assertTrue(any(
                    a["source"] == "command" and a["role"] == role
                    and a["mode"] == "policy" and a["action"] == action
                    for line in lines for a in json.loads(line)["applied"].values()))

            def faulty(_):
                raise RuntimeError("policy failed")

            with self.assertRaisesRegex(RuntimeError, "policy failed"):
                run_live_policy("car", faulty, url=url, seconds=1)
            with room.lock:
                self.assertFalse(room.actors)

            with self.assertRaisesRegex(ValueError, "Expected exactly"):
                run_live_policy("walker", lambda _: {"wrong": 1}, url=url, seconds=1)
            with room.lock:
                self.assertFalse(room.actors)


if __name__ == "__main__":
    unittest.main()
