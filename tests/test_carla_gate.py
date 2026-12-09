import copy
import unittest
from unittest.mock import patch

from opg.carla_gate import make_inspected_factory
from opg.carla_plan import compile_plan
from opg.carla_preflight import inspect_bound_world
from test_carla_preflight import CONFIG, ReadOnlyAPI


class CarlaGateTest(unittest.TestCase):
    def setUp(self):
        self.api = ReadOnlyAPI()
        self.module = self.api.module()
        self.client = self.api.client("fake", 2000)
        self.world = self.api.world()
        self.api.calls.clear()
        self.plan = compile_plan(CONFIG, car_goal_x=8, walker_goal_y=6, ticks=5)

    def factory(self):
        return make_inspected_factory(self.plan, carla_module=self.module, client=self.client,
                                      world=self.world, exclusive_world=True)

    def test_bound_report_uses_only_existing_handles(self):
        with patch("opg.carla_preflight.importlib.import_module") as load:
            report = inspect_bound_world(CONFIG, carla_module=self.module, client=self.client,
                                         world=self.world)
        load.assert_not_called()
        self.assertEqual(report["status"], "live_checks_passed")
        self.assertTrue(any(row["check"] == "walker_ground_support" and row["status"] == "unverified"
                            for row in report["checks"]))
        self.assertFalse({"client", "world", "timeout"} & {call[0] for call in self.api.calls})

    def test_factory_hands_off_same_world_once_after_read_only_checks(self):
        factory = self.factory()
        self.assertEqual(self.api.calls, [])
        with patch("opg.carla_gate.CarlaEngine.from_inspected_world") as bind:
            self.assertIs(factory(self.plan["adapter_config"]), bind.return_value)
            bind.assert_called_once_with(self.plan["adapter_config"], carla_module=self.module,
                                         client=self.client, world=self.world, exclusive_world=True,
                                         tick_timeout=3.0)
            self.assertIn(("crosswalks",), self.api.calls)
            self.assertFalse({"client", "world", "timeout"} & {call[0] for call in self.api.calls})
            with self.assertRaisesRegex(RuntimeError, "already"):
                factory(self.plan["adapter_config"])

    def test_failed_or_needs_review_never_calls_adapter(self):
        for polygons, version, status in (([], "0.9.16", "needs_review"),
                                          ([], "0.9.15", "failed")):
            with self.subTest(status=status):
                self.api.polygons = polygons
                self.api.server_version = version
                with patch("opg.carla_gate.CarlaEngine.from_inspected_world") as bind:
                    with self.assertRaisesRegex(RuntimeError, status):
                        self.factory()(self.plan["adapter_config"])
                    bind.assert_not_called()

    def test_ack_and_configuration_drift_block_without_inspection(self):
        with self.assertRaisesRegex(ValueError, "dedicated"):
            make_inspected_factory(self.plan, carla_module=self.module, client=self.client,
                                   world=self.world)
        factory = self.factory()
        changed = copy.deepcopy(self.plan["adapter_config"])
        changed["car"]["location"]["x"] -= 1
        with self.assertRaisesRegex(ValueError, "does not match"):
            factory(changed)
        self.assertEqual(self.api.calls, [])
