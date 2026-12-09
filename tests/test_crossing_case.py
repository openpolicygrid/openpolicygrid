import copy
import json
import math
from pathlib import Path
import tempfile
import unittest

from opg.crossing_case import HORIZON_TICKS, crossing_case, score_crossing
from opg.engine import ToyEngine
from opg.live_start import live_start_digest, normalize_live_start
from opg.server import Room


class CrossingCaseTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = Path(directory.name)
        self.case = crossing_case(0)

    def record(self, name, *, throttle=1., walker_speed=1.4, ticks=HORIZON_TICKS, tail=0,
               case=None, paired=True):
        case = self.case if case is None else case
        path = self.directory / name
        with path.open("x", encoding="utf-8", newline="\n") as stream:
            room = Room(ToyEngine(live_start=case["live_start"]), stream, clock=lambda: 0.,
                        paired_start=paired, strict_paired_continuity=paired)
            actions = {
                "car": {"steer": 0., "throttle": throttle, "brake": 1. if not throttle else 0.},
                "walker": {"dx": 0., "dy": 1., "speed": walker_speed},
            }
            actors = {role: room.join(role, "policy")["actor"] for role in actions}
            for tick in range(1, ticks + tail + 1):
                for role, action in actions.items():
                    if tick == 1 and paired:
                        room.ready(actors[role], {"action": action})
                    else:
                        room.command(actors[role], {"tick": tick, "action": action})
                room.advance()
            room.engine.close()
        return path

    def mutate(self, path, row_index, field, value):
        rows = path.read_text().splitlines()
        row = json.loads(rows[row_index])
        row[field] = value
        rows[row_index] = json.dumps(row)
        path.write_text("\n".join(rows) + "\n")

    def test_cases_reproducible_bounded_distinct_and_round_trip(self):
        for seed in (0, 1, 42, 2**32 - 1):
            with self.subTest(seed=seed):
                case = crossing_case(seed)
                self.assertEqual(case, json.loads(json.dumps(case)))
                self.assertEqual(case, crossing_case(seed))
                self.assertEqual(case["live_start"], normalize_live_start(case["live_start"]))
                self.assertEqual(case["live_start_sha256"], live_start_digest(case["live_start"]))
                self.assertEqual(case["horizon_ticks"], 90)
                self.assertLess(case["live_start"]["car"]["x"], -9)
                self.assertLess(case["live_start"]["walker"]["y"], -4)
        self.assertNotEqual(crossing_case(0)["live_start_sha256"], crossing_case(1)["live_start_sha256"])
        for seed in (True, -1, 2**32, "seed"):
            with self.subTest(invalid=seed), self.assertRaises(ValueError):
                crossing_case(seed)

    def test_proceed_and_brake_against_same_walker_produce_distinct_measures(self):
        proceed = score_crossing(self.record("proceed"), self.case)
        brake = score_crossing(self.record("brake", throttle=0.), self.case)
        self.assertEqual((proceed["ticks"], brake["ticks"]), (90, 90))
        self.assertGreater(proceed["car_progress_m"], 20.)
        self.assertEqual(brake["car_progress_m"], 0.)
        self.assertAlmostEqual(proceed["walker_progress_m"], 6.3)
        self.assertEqual(proceed["walker_progress_m"], brake["walker_progress_m"])
        self.assertTrue(proceed["car_goal_reached"])
        self.assertFalse(brake["car_goal_reached"])
        self.assertFalse(proceed["walker_goal_reached"])
        self.assertLess(proceed["min_center_distance_m"], brake["min_center_distance_m"])

    def test_fast_walker_can_reach_far_edge_in_fixed_window(self):
        result = score_crossing(self.record("walk", walker_speed=2.25, throttle=0.), self.case)
        self.assertTrue(result["walker_goal_reached"])
        self.assertEqual(result["walker_goal_y_m"], 4.)

    def test_tail_does_not_affect_prefix_and_spawn_is_distance_sample(self):
        forward = score_crossing(self.record("short"), self.case)
        long = score_crossing(self.record("long", tail=20), self.case)
        self.assertEqual(forward, long)
        waiting = score_crossing(self.record("waiting", throttle=0., walker_speed=0.), self.case)
        car, walker = (self.case["live_start"][role] for role in ("car", "walker"))
        self.assertEqual(waiting["min_center_distance_m"], math.hypot(car["x"]-walker["x"], car["y"]-walker["y"]))

    def test_incomplete_discontinuous_and_nonpaired_prefixes_reject(self):
        with self.assertRaisesRegex(ValueError, "Incomplete"):
            score_crossing(self.record("short", ticks=89), self.case)
        path = self.record("gap")
        self.mutate(path, 20, "tick", 21)
        with self.assertRaisesRegex(ValueError, "prefix ticks"):
            score_crossing(path, self.case)
        with self.assertRaisesRegex(ValueError, "paired-room"):
            score_crossing(self.record("not-paired", paired=False), self.case)

    def test_manifest_configuration_and_first_observed_geometry_are_both_checked(self):
        path = self.record("normal")
        with self.assertRaisesRegex(ValueError, "live start"):
            score_crossing(path, crossing_case(1))
        case = copy.deepcopy(self.case)
        case["live_start"]["walker"]["x"] += .1
        case["live_start_sha256"] = live_start_digest(case["live_start"])
        with self.assertRaisesRegex(ValueError, "seeded configuration"):
            score_crossing(path, case)
        self.mutate(path, 0, "live_start", {"config": case["live_start"],
                                           "sha256": self.case["live_start_sha256"]})
        with self.assertRaisesRegex(ValueError, "live start"):
            score_crossing(path, self.case)
        first = self.record("first")
        actors = json.loads(first.read_text().splitlines()[1])["actors"]
        actors[0]["x"] += .05
        self.mutate(first, 1, "actors", actors)
        with self.assertRaisesRegex(ValueError, "configured start"):
            score_crossing(first, self.case)

    def test_prefix_rejects_swap_and_bad_number(self):
        path = self.record("swap")
        actors = json.loads(path.read_text().splitlines()[30])["actors"]
        actors[0]["id"] = "replacement"
        self.mutate(path, 30, "actors", actors)
        with self.assertRaisesRegex(ValueError, "original paired actors"):
            score_crossing(path, self.case)
        actors[0]["x"] = True
        self.mutate(path, 30, "actors", actors)
        with self.assertRaisesRegex(ValueError, "Malformed crossing actor"):
            score_crossing(path, self.case)


if __name__ == "__main__":
    unittest.main()
