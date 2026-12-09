from copy import deepcopy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.carla_compare import compare_sessions
from opg.carla_episode import run_carla_episode
from opg.carla_episode_check import SESSION_SCHEMA
from opg.server import FALLBACK

from test_carla_episode import FakeEngine, PLAN


class CompareTest(unittest.TestCase):
    def setUp(self):
        episode = run_carla_episode(
            PLAN, engine_factory=FakeEngine, exclusive_world=True,
            car_policy=lambda _: FALLBACK["car"], walker_policy=lambda _: FALLBACK["walker"],
        )
        episode["cleanup_status"] = "complete"
        self.left = dict(schema=SESSION_SCHEMA, status="complete", plan_sha256=episode["plan_sha256"],
                         declared_policies={"car": "baseline", "walker": "fixed"},
                         observed_backend={"map": "TestTown", "client_version": "fixture",
                                           "server_version": "fixture"},
                         elapsed_seconds=.01, episode=episode)
        self.right = deepcopy(self.left)
        self.right["declared_policies"]["car"] = "candidate"

    def compare(self, **kwargs):
        args = dict(role="car", position_tolerance=.1, yaw_tolerance=.01, speed_tolerance=0)
        args.update(kwargs)
        return compare_sessions(PLAN, self.left, self.right, **args)

    def test_comparable_different_absolute_frames_and_wrapped_yaw(self):
        episode = self.right["episode"]
        episode["priming_native_frame"] += 500
        for tick in episode["ticks"]:
            tick["observation_native_frame"] += 500
            tick["applied_native_frame"] += 500
            for item in tick["observations"].values():
                item["native_frame"] += 500
        obs = episode["ticks"][0]["observations"]
        obs["car"]["ego"]["yaw"] = math.tau
        obs["walker"]["nearby"][0]["yaw"] = math.tau
        result = self.compare()
        self.assertEqual(result["status"], "comparable")
        self.assertEqual(result["first_2d_threshold_ticks"]["candidate_minus_baseline"],
                         {"car": 0, "walker": None})
        self.assertEqual(result["post_prime_start_differences"]["car"]["yaw_rad"], 0)
        self.assertEqual(result["live_carla_validation"], "not_established")

    def test_saved_threshold_delta_not_assumed_equal_from_matching_start(self):
        episode = self.right["episode"]
        obs = episode["ticks"][1]["observations"]
        obs["car"]["ego"]["x"] = 9.0
        obs["car"]["nearby"] = [deepcopy(obs["walker"]["ego"])]
        obs["walker"]["nearby"] = [deepcopy(obs["car"]["ego"])]
        episode["first_goal_ticks"]["car"] = 2
        result = self.compare()
        self.assertEqual(result["status"], "comparable")
        self.assertEqual(result["first_2d_threshold_ticks"]["candidate_minus_baseline"]["car"], 1)

    def test_reject_drift_peer_and_backend_build_without_deltas(self):
        self.right["declared_policies"]["walker"] = "different"
        self.right["observed_backend"].update(client_version="other", server_version="other")
        obs = self.right["episode"]["ticks"][0]["observations"]
        obs["walker"]["ego"]["y"] -= .5
        obs["car"]["nearby"][0]["y"] -= .5
        result = self.compare()
        self.assertEqual(result["status"], "not_comparable")
        self.assertEqual(result["reasons"], ["backend_build_or_map_mismatch", "counterpart_label_mismatch",
                                             "walker_post_prime_start_mismatch"])
        self.assertNotIn("first_2d_threshold_ticks", result)
        self.assertNotIn("post_prime_start_differences", result)

    def test_refuse_unverified_evidence_and_unbounded_tolerances(self):
        for bad in (float("nan"), float("inf"), True, -1, 1.01):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.compare(position_tolerance=bad)
        self.right["episode"]["cleanup_status"] = "unknown"
        with self.assertRaises(ValueError):
            self.compare()
        self.right = self.right["episode"]
        with self.assertRaises(ValueError):
            self.compare()

    def test_legacy_v1_sessions_compare_through_cli(self):
        # Fix round 10 (Sol r10 residual b): the compare CLI
        # loaded the plan through load_plan(), normalizing
        # stored yaw -10.0 to 350.0 before check_episode
        # computed accepted digests, so legacy-bound sessions
        # the direct API compares exited 2 from disk.
        from opg.carla_plan import legacy_plan_digest

        stored = deepcopy(PLAN)
        stored["adapter_config"]["car"]["yaw"] = -10.0
        legacy = legacy_plan_digest(stored)
        sessions = []
        for session in (self.left, self.right):
            bound = deepcopy(session)
            bound["plan_sha256"] = legacy
            bound["episode"]["plan_sha256"] = legacy
            sessions.append(bound)
        # Direct API accepts the legacy-bound pair.
        result = compare_sessions(stored, *sessions, role="car",
                                  position_tolerance=0, yaw_tolerance=0,
                                  speed_tolerance=0)
        self.assertEqual(result["status"], "comparable")
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("plan", "baseline", "candidate")]
            for path, value in zip(paths, (stored, *sessions)):
                path.write_text(json.dumps(value), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.carla_compare", *(str(p) for p in paths),
                   "--role", "car", "--start-position-tolerance", "0",
                   "--start-yaw-tolerance", "0", "--start-speed-tolerance", "0"]
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(json.loads(process.stdout)["status"], "comparable")
            # An unrelated digest still refuses through the CLI.
            sessions[1]["episode"]["plan_sha256"] = "d" * 64
            paths[2].write_text(json.dumps(sessions[1]), encoding="utf-8")
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertEqual(process.returncode, 2)
            self.assertFalse(process.stdout)

    def test_cli_complete_and_not_comparable(self):
        with tempfile.TemporaryDirectory() as directory:
            paths = [Path(directory) / name for name in ("private-plan", "private-baseline", "private-candidate")]
            for path, value in zip(paths, (PLAN, self.left, self.right)):
                path.write_text(json.dumps(value), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.carla_compare", *(str(p) for p in paths),
                   "--role", "car", "--start-position-tolerance", "0",
                   "--start-yaw-tolerance", "0", "--start-speed-tolerance", "0"]
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(json.loads(process.stdout)["status"], "comparable")
            paths[2].write_text(json.dumps(self.left), encoding="utf-8")
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertEqual(process.returncode, 1, process.stderr)
            self.assertEqual(json.loads(process.stdout)["status"], "not_comparable")
            paths[2].write_text('{"schema": "private-untrusted"}', encoding="utf-8")
            process = subprocess.run(cmd, capture_output=True, text=True, timeout=5)
            self.assertEqual(process.returncode, 2)
            self.assertFalse(process.stdout)
            self.assertNotIn("private", process.stderr)
