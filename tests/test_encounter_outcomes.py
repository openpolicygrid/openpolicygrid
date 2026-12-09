import unittest

from opg.encounter_outcomes import (
    compare_outcomes, encounter_outcome, summarize_outcomes)

HORIZON = 10


def role(positions, **extra):
    spec = {"start": [0.0, 0.0], "target": [10.0, 0.0],
            "corridor_half_width": 1.0, "positions": positions,
            "action_counts": {"commands": 3, "holds": 2, "fallbacks": 1}}
    spec.update(extra)
    return spec


def walk(steps, stop=10.0):
    return [[min(float(i), stop), 0.0] for i in range(steps)]


def trial(car, ped, **extra):
    spec = {"horizon": HORIZON, "status": "completed",
            "roles": {"car": car, "pedestrian": ped},
            "contact": {"evidence_class": "kinematic_overlap",
                        "available": True, "episodes": 0}}
    spec.update(extra)
    return spec


class GoldenTrials(unittest.TestCase):
    def test_both_wait_never_joint_success(self):
        outcome = encounter_outcome(trial(role(walk(11, 0.0)),
                                          role(walk(11, 0.0))))
        self.assertFalse(outcome["joint_completion"])
        self.assertTrue(outcome["timeout"])
        for role_outcome in outcome["roles"].values():
            self.assertEqual(role_outcome["progress_fraction"], 0.0)
            self.assertIsNone(role_outcome["first_reach_tick"])
            self.assertFalse(role_outcome["reached"])

    def test_stationary_inside_reach_radius_never_reaches(self):
        near = role(walk(11, 0.0), target=[0.4, 0.0])
        outcome = encounter_outcome(trial(near, role(walk(11, 0.0),
                                                     target=[0.4, 0.0])))
        self.assertFalse(outcome["joint_completion"])
        for role_outcome in outcome["roles"].values():
            self.assertFalse(role_outcome["reached"])
            self.assertIsNone(role_outcome["first_reach_tick"])
        moved = role([[0.0, 0.0]] + [[0.4, 0.0]] * 10, target=[0.4, 0.0])
        outcome = encounter_outcome(trial(moved, moved))
        self.assertTrue(outcome["joint_completion"])
        self.assertEqual(outcome["roles"]["car"]["first_reach_tick"], 1)
        jitter = role([[0.0, 0.0]] + [[0.01, 0.0]] * 10, target=[0.4, 0.0])
        outcome = encounter_outcome(trial(jitter, jitter))
        self.assertFalse(outcome["joint_completion"])
        self.assertFalse(outcome["roles"]["car"]["reached"])
        # Start outside the radius (length 0.75 > radius 0.5): ordinary
        # proximity reach at 0.25 along the course must still count.
        short = role([[0.0, 0.0], [0.25, 0.0]] + [[0.75, 0.0]] * 9,
                     target=[0.75, 0.0])
        outcome = encounter_outcome(trial(short, short))
        self.assertTrue(outcome["joint_completion"])
        self.assertEqual(outcome["roles"]["car"]["first_reach_tick"], 1)

    def test_one_finishes_is_not_joint(self):
        outcome = encounter_outcome(trial(role(walk(11)), role(walk(11, 0.0))))
        self.assertFalse(outcome["joint_completion"])
        self.assertEqual(outcome["roles"]["car"]["first_reach_tick"], 10)
        self.assertTrue(outcome["roles"]["car"]["reached"])
        self.assertFalse(outcome["roles"]["pedestrian"]["reached"])

    def test_both_complete_after_reported_contact(self):
        outcome = encounter_outcome(trial(
            role(walk(11)), role(walk(11)),
            contact={"evidence_class": "native_sensor", "available": True,
                     "episodes": 1}))
        self.assertTrue(outcome["joint_completion"])
        self.assertEqual(outcome["contact"]["evidence_class"],
                         "native_sensor")
        self.assertEqual(outcome["contact"]["episodes"], 1)

    def test_unknown_sensor_stays_unknown(self):
        outcome = encounter_outcome(trial(
            role(walk(11)), role(walk(11)),
            contact={"evidence_class": "unknown", "available": True,
                     "episodes": 5}))
        self.assertFalse(outcome["contact"]["available"])
        self.assertIsNone(outcome["contact"]["episodes"])

    def test_opposite_direction_drift(self):
        drift = [[-float(i), 2.0] for i in range(11)]
        outcome = encounter_outcome(trial(role(drift), role(walk(11))))
        car = outcome["roles"]["car"]
        self.assertTrue(car["opposite_direction_drift"])
        self.assertTrue(car["off_corridor"])
        self.assertEqual(car["progress_fraction"], 0.0)
        self.assertFalse(outcome["joint_completion"])

    def test_truncated_run(self):
        outcome = encounter_outcome(trial(role(walk(5)), role(walk(11))))
        self.assertTrue(outcome["truncated"])
        self.assertFalse(outcome["timeout"])
        self.assertIsNone(outcome["roles"]["car"]["first_reach_tick"])
        self.assertAlmostEqual(
            outcome["roles"]["car"]["progress_fraction"], 0.4)

    def test_action_counts_emitted(self):
        outcome = encounter_outcome(trial(role(walk(11)), role(walk(11))))
        self.assertEqual(outcome["roles"]["car"]["action_counts"],
                         {"commands": 3, "holds": 2, "fallbacks": 1})


class ComparisonRules(unittest.TestCase):
    def test_null_minus_null_stays_null(self):
        stalled = encounter_outcome(trial(role(walk(11, 0.0)),
                                          role(walk(11, 0.0))))
        diff = compare_outcomes(stalled, stalled)
        self.assertIsNone(
            diff["candidate_minus_baseline"]["car"]["first_reach_tick"])
        self.assertEqual(
            diff["candidate_minus_baseline"]["car"]["progress_fraction"], 0.0)

    def test_reach_difference_only_when_both_reach(self):
        baseline = encounter_outcome(trial(role(walk(11, 0.0)),
                                           role(walk(11))))
        candidate = encounter_outcome(trial(role(walk(11)), role(walk(11))))
        diff = compare_outcomes(baseline, candidate)
        self.assertIsNone(
            diff["candidate_minus_baseline"]["car"]["first_reach_tick"])
        self.assertEqual(
            diff["candidate_minus_baseline"]["car"]["progress_fraction"], 1.0)

    def test_interrupted_not_measurable_but_counted(self):
        interrupted = encounter_outcome(trial(
            role(walk(5)), role(walk(5)), status="interrupted"))
        done = encounter_outcome(trial(role(walk(11)), role(walk(11))))
        diff = compare_outcomes(interrupted, done)
        self.assertFalse(diff["measurable"])
        self.assertIsNone(
            diff["candidate_minus_baseline"]["car"]["progress_fraction"])
        summary = summarize_outcomes([interrupted, done])
        self.assertEqual(summary["total_trials"], 2)
        self.assertEqual(summary["interrupted_trials"], 1)
        self.assertEqual(summary["measurable_trials"], 1)
        self.assertEqual(summary["joint_completion_rate"], 1.0)

    def test_contact_difference_needs_same_class(self):
        native = encounter_outcome(trial(
            role(walk(11)), role(walk(11)),
            contact={"evidence_class": "native_sensor", "available": True,
                     "episodes": 2}))
        kinematic = encounter_outcome(trial(role(walk(11)), role(walk(11))))
        self.assertIsNone(compare_outcomes(native, kinematic)
                          ["contact_episodes_difference"])

    def test_mismatched_horizon_refused(self):
        left = encounter_outcome(trial(role(walk(11)), role(walk(11))))
        right = encounter_outcome(trial(role(walk(13)), role(walk(13)),
                                        horizon=12))
        with self.assertRaises(ValueError):
            compare_outcomes(left, right)


if __name__ == "__main__":
    unittest.main()
