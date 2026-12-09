"""Full session composition with fake CARLA handles and real OPG components."""
import unittest

from opg.carla_plan import compile_plan, plan_digest
from opg.carla_session import SCHEMA, run_carla_session
from opg.server import FALLBACK
from test_carla_engine import FakeWorld, fake_carla
from test_carla_preflight import CONFIG, ReadOnlyAPI


class CarlaSessionTest(unittest.TestCase):
    def setUp(self):
        self.plan = compile_plan(CONFIG, car_goal_x=8, walker_goal_y=6, ticks=2)
        self.metadata = ReadOnlyAPI()
        metadata_world = self.metadata.world()
        self.world = FakeWorld()
        self.world.get_map = metadata_world.get_map
        self.world.get_blueprint_library = metadata_world.get_blueprint_library
        tick = self.world.tick
        self.timeouts = []

        def bounded_tick(seconds):
            self.timeouts.append(seconds)
            return tick()

        self.world.tick = bounded_tick
        self.module = fake_carla(self.world, "0.9.16")
        self.module.LaneType = self.metadata.module().LaneType
        self.client = self.module.Client("fake", 2000)
        self.module.Client = self.forbidden
        self.client.get_world = self.forbidden
        self.metadata.calls.clear()

    def forbidden(self, *args):
        self.fail("Session reconnected or resolved a new world")

    def run_fixture(self, **overrides):
        kwargs = dict(carla_module=self.module, client=self.client, world=self.world,
                      car_policy=lambda _: FALLBACK["car"], walker_policy=lambda _: FALLBACK["walker"],
                      car_label="test-car", walker_label="test-walker",
                      exclusive_world=True, placement_reviewed=True)
        kwargs.update(overrides)
        return run_carla_session(self.plan, **kwargs)

    def test_composes_gate_native_steps_and_verified_cleanup(self):
        result = self.run_fixture()
        self.assertEqual(result["schema"], SCHEMA)
        self.assertEqual(result["plan_sha256"], plan_digest(self.plan))
        self.assertEqual(result["observed_backend"],
                         {"map": "TestTown", "client_version": "0.9.16",
                          "server_version": "0.9.16"})
        self.assertIn(("crosswalks",), self.metadata.calls)
        self.assertEqual(self.timeouts, [3, 3, 3])
        self.assertEqual(result["episode"]["priming_native_frame"], 11)
        self.assertEqual([t["applied_native_frame"] for t in result["episode"]["ticks"]], [12, 13])
        self.assertEqual(result["episode"]["cleanup_status"], "complete")
        self.assertFalse(self.world.settings.synchronous_mode)
        self.assertFalse(any(actor.is_alive for actor in self.world.actors))

    def test_acknowledgments_before_inspection(self):
        for invalid in ({"exclusive_world": False}, {"placement_reviewed": 1}):
            with self.assertRaisesRegex(ValueError, "Acknowledge"):
                self.run_fixture(**invalid)
        self.assertEqual(self.metadata.calls, [])
        self.assertEqual(self.world.operations, [])

    def test_metadata_gate_failure_has_no_mutation(self):
        self.metadata.polygons = []
        with self.assertRaisesRegex(RuntimeError, "metadata gate refused"):
            self.run_fixture()
        self.assertEqual(self.world.operations, [])
        self.assertEqual(self.world.actors, [])
