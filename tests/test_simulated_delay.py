import unittest

from opg.evaluate import LocalPolicy, TimingDelay, run
from opg.scenario import Scenario
from opg.server import FALLBACK


class SimulatedDelayTest(unittest.TestCase):
    def test_zero_delay_preserves_exact_outputs_even_with_capture(self):
        scenario = Scenario.seeded(7, 15)
        self.assertEqual(run(scenario, capture=True),
                         run(scenario, capture=True, delay=TimingDelay("car")))

    def test_candidate_observations_and_action_queue_are_separate(self):
        car_obs, walker_obs = [], []

        def car_factory(_ctx):
            def act(obs):
                car_obs.append(obs.tick)
                return {"throttle": (obs.tick + 1) / 10, "brake": 0, "steer": 0}

            return act

        def walker_factory(_ctx):
            def act(obs):
                walker_obs.append(obs.tick)
                return {"dx": 0, "dy": 1, "speed": .5}

            return act

        result, frames = run(
            Scenario.seeded(2, 6), LocalPolicy("car-test", car_factory),
            LocalPolicy("walker-test", walker_factory), capture=True,
            delay=TimingDelay("car", observation_ticks=2, actuation_ticks=2),
        )
        self.assertEqual(car_obs, [0, 0, 0, 1, 2, 3])
        self.assertEqual(walker_obs, list(range(6)))
        self.assertEqual([f["observed"].tick for f in frames], walker_obs)
        self.assertEqual([f["timing"]["observation_tick"] for f in frames], car_obs)
        self.assertEqual([f["timing"]["applied_generated_tick"] for f in frames],
                         [None, None, 1, 2, 3, 4])
        self.assertEqual([f["actions"]["car"] for f in frames[:2]], [FALLBACK["car"]] * 2)
        self.assertEqual([f["actions"]["car"] for f in frames[2:]],
                         [f["timing"]["generated_action"] for f in frames[:4]])
        self.assertTrue(all(f["actions"]["walker"]["speed"] == .5 for f in frames))
        self.assertEqual(result["timing_delay"]["role"], "car")

    def test_walker_warmup_past_horizon_does_not_delay_car(self):
        scenario = Scenario.seeded(2, 3)
        _, frames = run(scenario, "assertive", "walk", capture=True,
                        delay=TimingDelay("walker", actuation_ticks=20))
        self.assertTrue(all(f["actions"]["walker"] == FALLBACK["walker"] for f in frames))
        self.assertTrue(all(f["actions"]["car"]["throttle"] == .85 for f in frames))

    def test_invalid_config_is_rejected(self):
        for args in [("bogus", 0, 0), ("car", True, 0), ("walker", 0, 21),
                     ("car", -1, 1), ("car", 0, 1.0)]:
            with self.subTest(args=args), self.assertRaises(ValueError):
                TimingDelay(*args)
        with self.assertRaises(ValueError):
            run(Scenario.seeded(0, 3), delay={"role": "car"})
