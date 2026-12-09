"""Golden Room schedules with manually ordered arrivals and tick boundaries."""

import io
from itertools import product
import json
import unittest
from unittest.mock import call, patch

from opg.engine import ToyEngine
from opg.server import Room
from opg.trial_audit import audit_trial


CAR_GO = {"steer": 0.0, "throttle": 1.0, "brake": 0.0}
CAR_TURN = {"steer": 0.25, "throttle": 0.5, "brake": 0.0}
CAR_BRAKE = {"steer": 0.0, "throttle": 0.0, "brake": 1.0}
WALK = {"dx": 0.0, "dy": 1.0, "speed": 1.5}
WALK_BACK = {"dx": 0.0, "dy": -1.0, "speed": 1.0}
WALK_IDLE = {"dx": 0.0, "dy": 0.0, "speed": 0.0}


class ScheduleContractMatrixTest(unittest.TestCase):
    def open_room(self, **options):
        self.now_ms = 0
        self.trace = io.StringIO()
        self.engine = ToyEngine()
        self.room = Room(self.engine, self.trace, clock=lambda: self.now_ms / 1000, **options)

    def advance_at(self, milliseconds):
        self.now_ms = milliseconds
        with self.room.lock:
            self.room.advance()

    def frames(self):
        return [json.loads(line) for line in self.trace.getvalue().splitlines()[1:]]

    def test_window_boundaries_and_golden_timeline_for_every_mode_pair(self):
        for car_mode, walker_mode in product(("manual", "policy"), repeat=2):
            with self.subTest(car_mode=car_mode, walker_mode=walker_mode):
                self.check_schedule(car_mode, walker_mode)

    def check_schedule(self, car_mode, walker_mode):
        self.open_room()
        car = self.room.join("car", car_mode)["actor"]
        walker = self.room.join("walker", walker_mode)["actor"]
        with patch.object(self.engine, "step", wraps=self.engine.step) as step:
            self.now_ms = 49
            for target in (0, 7):
                with self.assertRaisesRegex(ValueError, "within the next six ticks"):
                    self.room.command(car, {"tick": target, "action": CAR_BRAKE})
            self.room.command(car, {"tick": 1, "action": CAR_GO})
            self.room.command(car, {"tick": 6, "action": CAR_TURN})
            with self.assertRaisesRegex(ValueError, "Duplicate action"):
                self.room.command(car, {"tick": 1, "action": CAR_BRAKE})
            self.assertEqual(self.room.tick, 0)
            self.assertEqual(self.frames(), [])
            step.assert_not_called()

            self.advance_at(50)
            observed_tick = self.room.snapshot["tick"]
            self.assertEqual(observed_tick, 1)
            written = self.trace.getvalue()
            self.now_ms = 51
            with self.assertRaisesRegex(ValueError, "within the next six ticks"):
                self.room.command(car, {"tick": 1, "action": CAR_BRAKE})
            self.assertEqual(self.trace.getvalue(), written)

            self.advance_at(100)
            walking_command = {"tick": 3, "action": WALK,
                               "source_observation_tick": observed_tick}
            self.now_ms = 149
            self.room.command(walker, walking_command)
            self.now_ms = 150
            self.room.command(walker, {"tick": 4, "action": WALK_BACK})
            self.advance_at(150)
            written = self.trace.getvalue()
            # At the same clock reading, tick 3 has now been dispatched.
            with self.assertRaisesRegex(ValueError, "within the next six ticks"):
                self.room.command(walker, {**walking_command, "action": WALK_IDLE})
            self.assertEqual(self.trace.getvalue(), written)

            for when in range(200, 451, 50):
                self.advance_at(when)
            self.assertTrue(self.trace.getvalue().startswith(written))

            # Each row specifies both actors' sources and actions at one applied tick.
            timeline = (
                ("command", CAR_GO, "fallback", WALK_IDLE),
                ("hold", CAR_GO, "fallback", WALK_IDLE),
                ("hold", CAR_GO, "command", WALK),
                ("fallback", CAR_BRAKE, "command", WALK_BACK),
                ("fallback", CAR_BRAKE, "hold", WALK_BACK),
                ("command", CAR_TURN, "hold", WALK_BACK),
                ("hold", CAR_TURN, "fallback", WALK_IDLE),
                ("hold", CAR_TURN, "fallback", WALK_IDLE),
                ("fallback", CAR_BRAKE, "fallback", WALK_IDLE),
            )
            self.assertEqual(step.call_args_list, [
                call({car: car_action, walker: walker_action}, 0.05)
                for _, car_action, _, walker_action in timeline
            ])

        frames = self.frames()
        self.assertEqual([frame["tick"] for frame in frames], list(range(1, 10)))
        command_timing = {
            (1, car): (0, 1), (3, walker): (2, 1), (4, walker): (2, 50), (6, car): (0, 251),
        }
        for frame, (car_source, car_action, walker_source, walker_action) in zip(frames, timeline):
            with self.subTest(tick=frame["tick"]):
                applied = frame["applied"]
                self.assertEqual(applied.keys(), {car, walker})
                expected = {
                    car: dict(role="car", mode=car_mode, source=car_source, action=car_action),
                    walker: dict(role="walker", mode=walker_mode, source=walker_source,
                                 action=walker_action),
                }
                for ident, entry in applied.items():
                    actual = dict(entry)
                    timing = command_timing.get((frame["tick"], ident))
                    if timing is not None:
                        accepted_after, delay_ms = timing
                        expected[ident]["accepted_after_tick"] = accepted_after
                        self.assertAlmostEqual(actual.pop("enqueue_to_apply_ms"), delay_ms)
                    if (frame["tick"], ident) == (3, walker):
                        expected[ident]["source_observation_tick"] = 1
                    self.assertEqual(actual, expected[ident])

    def test_strict_barrier_stages_replacement_then_dispatches_both_at_tick_one(self):
        self.open_room(paired_start=True, strict_paired_continuity=True)
        car = self.room.join("car", "policy")["actor"]
        walker = self.room.join("walker", "manual")["actor"]
        start_poses = self.engine.snapshot()
        with patch.object(self.engine, "step", wraps=self.engine.step) as step:
            self.advance_at(50)
            self.now_ms = 60
            self.room.ready(car, {"action": CAR_BRAKE})
            self.advance_at(100)
            self.assertEqual(self.room.trial_status()["ready"], {"car": True, "walker": False})
            with self.assertRaisesRegex(ValueError, "staging"):
                self.room.command(walker, {"tick": 1, "action": WALK})
            self.now_ms = 110
            self.room.ready(car, {"action": CAR_GO})
            self.now_ms = 120
            self.room.ready(walker, {"action": WALK})
            self.assertEqual(self.room.trial_status()["ready"], {"car": True, "walker": True})
            self.assertEqual(self.room.trial_status()["phase"], "staging")
            self.assertEqual(self.room.tick, 0)
            self.assertEqual(self.room.snapshot["tick"], 0)
            self.assertEqual(self.engine.snapshot(), start_poses)
            self.assertEqual(self.frames(), [])
            step.assert_not_called()

            self.advance_at(150)
            step.assert_called_once_with({car: CAR_GO, walker: WALK}, 0.05)

        first, = self.frames()
        self.assertEqual(first["tick"], 1)
        self.assertIsNone(first["timing"]["tick_interval_ms"])
        self.assertEqual(first["applied"].keys(), {car, walker})
        for ident, role, mode, action, delay_ms in (
            (car, "car", "policy", CAR_GO, 40), (walker, "walker", "manual", WALK, 30),
        ):
            applied = first["applied"][ident]
            self.assertAlmostEqual(applied["enqueue_to_apply_ms"], delay_ms)
            self.assertEqual({key: value for key, value in applied.items()
                              if key != "enqueue_to_apply_ms"},
                             dict(action=action, source="command", role=role, mode=mode,
                                  accepted_after_tick=0))
        report = audit_trial(io.BytesIO(self.trace.getvalue().encode("utf-8")))
        self.assertEqual(report["status"], "paired_start_recorded")
        self.assertEqual(report["first_simulation_tick"], 1)


if __name__ == "__main__":
    unittest.main()
