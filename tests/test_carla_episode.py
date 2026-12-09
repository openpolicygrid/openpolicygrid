"""Conformance tests using a fake engine, never a CARLA connection."""
from copy import deepcopy
import unittest

from opg.carla_episode import EpisodeCleanupError, run_carla_episode
from opg.carla_preflight import validate_config
from opg.server import FALLBACK


CONFIG = validate_config({
    "map": "TestTown",
    "road": dict(crossing_x=2, center_y=1, crossing_half_width=1.5, half_width=4),
    "car": dict(blueprint="vehicle.example.car", location=dict(x=-15, y=-0.5, z=0.3)),
    "walker": dict(blueprint="walker.pedestrian.0001", location=dict(x=2.2, y=-6, z=0.2)),
})
PLAN = dict(schema="opg.carla-episode.v1", adapter_config=CONFIG,
            goals=dict(car_x=10.0, walker_y=9.0), step_seconds=.05,
            horizon_ticks=2, timeout_seconds=2.0)


class FakeEngine:
    name, dt = "carla", .05

    def __init__(self, config):
        self.road = config["road"]
        self.owned, self.controls = [], []
        self.frame = 100
        self.closed = False
        self.jump = self.missing = self.switch_id = self.deny_close = False

    def spawn(self, ident, role):
        assert ident == role
        self.owned.append(role)

    def step(self, actions, dt):
        assert dt == self.dt
        self.controls.append(deepcopy(actions))
        self.frame += 2 if self.jump and len(self.controls) == 2 else 1

    def snapshot(self):
        roles = self.owned[:-1] if self.missing else self.owned
        return [
            dict(id=role, role=role, carla_actor_id=i + (2 if self.switch_id and self.frame > 101 else 0),
                 x=27 if role == "car" and self.frame > 101 else CONFIG[role]["location"]["x"],
                 y=CONFIG[role]["location"]["y"], yaw=0., speed=0.)
            for i, role in enumerate(roles, 1)
        ]

    def close(self):
        self.closed = True
        if self.deny_close:
            raise RuntimeError("test cleanup failed")


class EpisodeTest(unittest.TestCase):
    def setUp(self):
        self.engine = FakeEngine(deepcopy(CONFIG))

    def run_fixture(self, **changes):
        options = dict(engine_factory=lambda _: self.engine,
                       car_policy=lambda _: FALLBACK["car"], walker_policy=lambda _: FALLBACK["walker"],
                       exclusive_world=True)
        options.update(changes)
        return run_carla_episode(PLAN, **options)

    def test_same_frame_and_independent_copies_with_priming(self):
        car_obs, walker_obs = [], []

        def car(obs):
            car_obs.append(deepcopy(obs))
            obs["road"]["half_width"] = 0
            obs["nearby"].clear()
            return {"steer": 0, "brake": 0, "throttle": 0.2}

        def walker(obs):
            walker_obs.append(deepcopy(obs))
            return {"dx": 0, "dy": 1, "speed": 1}

        result = self.run_fixture(car_policy=car, walker_policy=walker)
        self.assertTrue(self.engine.closed)
        self.assertEqual(self.engine.controls[0], FALLBACK)
        self.assertEqual(len(self.engine.controls), 3)
        self.assertEqual(result["priming_native_frame"], 101)
        self.assertEqual([t["applied_native_frame"] for t in result["ticks"]], [102, 103])
        self.assertEqual([o["native_frame"] for o in car_obs], [101, 102])
        self.assertEqual([o["native_frame"] for o in walker_obs], [101, 102])
        self.assertEqual(walker_obs[0]["road"]["half_width"], 4)
        self.assertEqual(walker_obs[0]["nearby"][0]["role"], "car")
        self.assertEqual(walker_obs[1]["nearby"], [])
        self.assertNotIn("carla_actor_id", car_obs[0]["ego"])
        self.assertEqual(result["first_goal_ticks"], {"car": 1, "walker": None})
        self.assertEqual(result["contact_evidence"], "not_assessed")
        self.assertEqual(result["cleanup_status"], "not_reported")
        self.assertEqual(result["final_poses"]["car"]["x"], 27)
        self.assertNotIn("carla_actor_id", result["final_poses"]["car"])

    def test_acknowledgment_required_before_engine_creation(self):
        def forbidden(_):
            self.fail("factory invoked before exclusive ownership acknowledgment")

        with self.assertRaisesRegex(ValueError, "exclusive"):
            self.run_fixture(engine_factory=forbidden, exclusive_world=False)

    def test_native_mismatch_and_cleanup(self):
        for key in ("jump", "missing", "switch_id"):
            with self.subTest(key=key):
                self.engine = FakeEngine(deepcopy(CONFIG))
                setattr(self.engine, key, True)
                with self.assertRaises(RuntimeError):
                    self.run_fixture()
                self.assertTrue(self.engine.closed)

    def test_actions_and_cooperative_deadline(self):
        with self.assertRaises(ValueError):
            self.run_fixture(car_policy=lambda _: {"throttle": 10})
        self.assertEqual(len(self.engine.controls), 1)
        self.assertTrue(self.engine.closed)

        self.engine = FakeEngine(deepcopy(CONFIG))
        now = [0.0]

        def slow(_):
            now[0] = 3.0
            return FALLBACK["car"]

        with self.assertRaises(TimeoutError):
            self.run_fixture(car_policy=slow, clock=lambda: now[0])
        self.assertTrue(self.engine.closed)
        self.assertEqual(len(self.engine.controls), 1)

    def test_cleanup_failure_does_not_return_report(self):
        self.engine.deny_close = True
        with self.assertRaisesRegex(EpisodeCleanupError, "cleanup failed") as caught:
            self.run_fixture()
        self.assertIsNone(caught.exception.episode_error)
        self.assertRegex(str(caught.exception.cleanup_error), "test cleanup failed")

    def test_failure_preserves_both_errors(self):
        self.engine.deny_close = True
        primary = ValueError("controller error")

        def fail(_):
            raise primary

        with self.assertRaises(EpisodeCleanupError) as caught:
            self.run_fixture(car_policy=fail)
        self.assertTrue(self.engine.closed)
        self.assertIs(caught.exception.episode_error, primary)
        self.assertIsInstance(caught.exception.cleanup_error, RuntimeError)
        self.assertNotIn("controller error", str(caught.exception))

    def test_reported_cleanup_must_be_complete(self):
        for status in ("unknown", "pending", None):
            with self.subTest(status=status):
                self.engine = FakeEngine(deepcopy(CONFIG))
                self.engine.cleanup_status = status
                with self.assertRaises(EpisodeCleanupError):
                    self.run_fixture()
                self.assertTrue(self.engine.closed)
        self.engine = FakeEngine(deepcopy(CONFIG))
        self.engine.cleanup_status = "complete"
        self.assertEqual(self.run_fixture()["cleanup_status"], "complete")

    def test_cleanup_deadline_is_counted_after_close(self):
        now = [0.0]
        close = self.engine.close

        def slow_close():
            close()
            now[0] = PLAN["timeout_seconds"]

        self.engine.close = slow_close
        with self.assertRaises(TimeoutError):
            self.run_fixture(clock=lambda: now[0])
        self.assertTrue(self.engine.closed)


if __name__ == "__main__":
    unittest.main()
