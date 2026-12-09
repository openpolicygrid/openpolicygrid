from dataclasses import FrozenInstanceError
import json
import random
import unittest

from opg.evaluate import LocalPolicy, PolicyError, compare, run
from opg.scenario import Scenario


PARK = {"steer": 0.0, "throttle": 0.0, "brake": 1.0}
WAIT = {"dx": 0.0, "dy": 0.0, "speed": 0.0}


class LocalPolicyTest(unittest.TestCase):
    def test_factories_are_fresh_role_seeded_and_reproducible(self):
        contexts, first_ticks = [], []

        def factory(context):
            contexts.append(context)
            rng = random.Random(context.seed)
            count = 0

            def policy(obs):
                nonlocal count
                count += 1
                if count == 1:
                    first_ticks.append((context.role, obs.tick))
                if context.role == "car":
                    return {"steer": 0.0, "brake": 0.0, "throttle": rng.random()}
                return dict(WAIT, dy=1.0, speed=rng.random())

            return policy

        spec = LocalPolicy("adaptive.v1", factory)
        scenario = Scenario.seeded(11, horizon_ticks=7)
        first = run(scenario, spec, spec, capture=True)
        self.assertEqual(first, run(scenario, spec, spec, capture=True))
        self.assertEqual(contexts[:2], contexts[2:])
        self.assertEqual(first_ticks, [("car", 0), ("walker", 0)] * 2)
        self.assertNotEqual(contexts[0].seed, contexts[1].seed)
        self.assertNotEqual(contexts[0].seed,
                            run(Scenario.seeded(12, horizon_ticks=7), spec)["policies"]["car"]["seed"])
        self.assertEqual(first[0]["policies"]["car"],
                         {"kind": "local", "name": "adaptive.v1", "seed": contexts[0].seed})
        json.dumps(first[0], allow_nan=False)

    def test_paired_external_walker_observes_effect_not_other_action(self):
        starts = []

        def reactive(context):
            starts.append(context)

            def decide(obs):
                return dict(WAIT, dy=1.0, speed=1.0 if obs.car.speed > 0.08 else 0.0)

            return decide

        stopped = LocalPolicy("stopped.v1", lambda _: lambda obs: PARK)
        drive = LocalPolicy("drive.v1", lambda _: lambda obs: dict(PARK, brake=0.0, throttle=1.0))
        paired = compare(Scenario.seeded(0, horizon_ticks=5), stopped, drive,
                         LocalPolicy("reactive.v1", reactive))
        self.assertEqual(starts[0], starts[1])
        self.assertEqual(paired["first_car_action_difference_tick"], 1)
        witness = paired["walker_response"]
        self.assertEqual(witness["action_tick"], 2)
        self.assertTrue(witness["after_car_divergence"])
        self.assertTrue(witness["car_observations_differ"])

    def test_observation_and_action_do_not_alias_opponent_or_capture(self):
        action = PARK.copy()
        observed_speeds = []

        def car(obs):
            action["throttle"] = 0.25
            with self.assertRaises(FrozenInstanceError):
                obs.car.speed = 999
            # Bypassing dataclass protection locally must not change the
            # counterpart's snapshot or mutate the recorded frame.
            object.__setattr__(obs.car, "speed", 999)
            return action

        def walker(obs):
            observed_speeds.append(obs.car.speed)
            action["throttle"] = 0.9  # previously supplied car action
            return WAIT

        _, frames = run(Scenario.seeded(horizon_ticks=2),
                        LocalPolicy("car.v1", lambda _: car),
                        LocalPolicy("walker.v1", lambda _: walker), capture=True)
        self.assertEqual(observed_speeds[0], 0.0)
        self.assertTrue(all(frame["actions"]["car"]["throttle"] == 0.25 for frame in frames))
        self.assertEqual(frames[0]["observed"].car.speed, 0.0)
        self.assertIsNot(frames[0]["actions"]["car"], frames[1]["actions"]["car"])

    def test_invalid_actions_and_callback_errors_abort_with_context(self):
        scenario = Scenario.seeded(horizon_ticks=2)
        for invalid in (None, [], {"wrong": 0.0}, dict(PARK, throttle=True),
                        dict(PARK, brake=float("nan")), dict(PARK, brake=1.1)):
            with self.subTest(invalid=invalid), self.assertRaisesRegex(
                    PolicyError, "car policy 'invalid.v1' at observation tick 0 returned an invalid action"):
                run(scenario, LocalPolicy("invalid.v1", lambda _: lambda _obs: invalid))
        with self.assertRaisesRegex(PolicyError, "walker policy 'invalid.v1' failed during initialization"):
            run(scenario, walker_policy=LocalPolicy("invalid.v1", lambda _: None))

        def broken(_):
            raise RuntimeError("user policy failure")

        with self.assertRaisesRegex(PolicyError, "car policy 'broken.v1' at observation tick 0 raised") as raised:
            run(scenario, LocalPolicy("broken.v1", lambda _: broken))
        self.assertIsInstance(raised.exception.__cause__, RuntimeError)


if __name__ == "__main__":
    unittest.main()
