"""Exercise the explicitly bound adapter without creating a live connection."""
from types import SimpleNamespace as NS
import unittest

from opg.carla_engine import CarlaEngine
from opg.server import FALLBACK
from test_carla_engine import FakeWorld, fake_carla


def forbidden(*args):
    raise AssertionError("must not construct a client or obtain another world")


class BoundAdapterTest(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        self.api = fake_carla(self.world, "0.9.16")
        self.client = self.api.Client("unused", 2000)
        self.client.get_world = forbidden
        self.api.Client = forbidden
        self.config = {
            "map": "Town01",
            "road": dict(center_y=2, crossing_x=8, half_width=4, crossing_half_width=1.5),
            "car": dict(blueprint="vehicle.test", location=dict(x=1, y=2, z=3)),
            "walker": dict(blueprint="walker.pedestrian.test", location=dict(x=8, y=-3, z=2)),
        }

    def bind(self, **changes):
        return CarlaEngine.from_inspected_world(
            self.config, **dict(dict(carla_module=self.api, client=self.client,
                                     world=self.world, exclusive_world=True,
                                     tick_timeout=.125), **changes))

    def test_explicit_handle_and_bounded_tick(self):
        passed = []
        tick = self.world.tick
        self.world.tick = lambda timeout: (passed.append(timeout), tick())[1]
        engine = self.bind()
        self.config["car"]["location"]["x"] = 666
        self.assertIs(engine.world, self.world)
        engine.spawn("one", "car")
        self.assertEqual(self.world.actors[0].pose.location.x, 1)
        engine.step({"one": FALLBACK["car"]}, .05)
        self.assertEqual(passed, [.125])
        self.assertEqual(engine.frame, 11)
        engine.close()
        self.assertEqual(engine.cleanup_status, "complete")
        self.assertFalse(self.world.settings.synchronous_mode)

    def test_rejections_precede_settings_mutation(self):
        for changes in ({"exclusive_world": 1}, {"tick_timeout": float("nan")}):
            with self.assertRaises(ValueError):
                self.bind(**changes)
        self.world.map_name = "Town02"
        with self.assertRaises(RuntimeError):
            self.bind()
        self.world.map_name = "Town01"
        self.client.get_client_version = lambda: "0.9.15"
        with self.assertRaises(RuntimeError):
            self.bind()
        self.assertEqual(self.world.operations, [])

    def test_does_not_retry_tick_without_timeout(self):
        engine = self.bind()
        try:
            with self.assertRaises(TypeError):
                engine.step({}, .05)  # fake only supports the no-arg legacy call
            self.assertFalse(any(step[0] == "tick" for step in self.world.operations))
        finally:
            engine.close()

    def test_cleanup_unknown_on_failed_restore_or_spawn_reply(self):
        engine = self.bind()
        self.world.fail_next_apply = True
        with self.assertRaisesRegex(RuntimeError, "shutdown incomplete"):
            engine.close()
        self.assertEqual(engine.cleanup_status, "unknown")
        engine.close()
        self.assertEqual(engine.cleanup_status, "complete")

        second = self.bind()
        self.world.try_spawn_actor = lambda *_: (_ for _ in ()).throw(TimeoutError())
        with self.assertRaises(TimeoutError):
            second.spawn("lost-reply", "walker")
        with self.assertRaisesRegex(RuntimeError, "spawn outcome unconfirmed"):
            second.close()
        self.assertEqual(second.cleanup_status, "unknown")

    def test_initialize_rolls_back(self):
        self.world.fail_next_apply = True
        with self.assertRaisesRegex(RuntimeError, "settings rejected"):
            self.bind()
        self.assertFalse(self.world.settings.synchronous_mode)
        self.assertEqual(self.world.operations, [("settings", True), ("settings", False)])
