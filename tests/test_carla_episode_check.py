from copy import deepcopy
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.carla_episode import run_carla_episode
from opg.carla_episode_check import check_episode, load_result
from opg.server import FALLBACK

from test_carla_episode import FakeEngine, PLAN


class EpisodeCheckTest(unittest.TestCase):
    def setUp(self):
        self.episode = run_carla_episode(
            PLAN, engine_factory=FakeEngine, exclusive_world=True,
            car_policy=lambda _: FALLBACK["car"], walker_policy=lambda _: FALLBACK["walker"],
        )

    def test_actual_runner_result_and_wrapper(self):
        report = check_episode(PLAN, self.episode)
        self.assertEqual(report["status"], "internally_consistent")
        self.assertEqual(report["live_carla_validation"], "not_established")
        self.assertEqual(report["recorded_cleanup_status"], "not_reported")
        episode = deepcopy(self.episode)
        episode["cleanup_status"] = "complete"
        wrapper = dict(
            schema="opg.carla-session-result.v1", status="complete",
            plan_sha256=episode["plan_sha256"], declared_policies={"car": "stop", "walker": "wait"},
            observed_backend={"map": "TestTown", "client_version": "fixture", "server_version": "fixture"},
            elapsed_seconds=0.01, episode=episode,
        )
        self.assertEqual(check_episode(PLAN, wrapper)["recorded_cleanup_status"], "complete")
        wrapper["observed_backend"]["server_version"] = "other"
        with self.assertRaises(ValueError):
            check_episode(PLAN, wrapper)

    def test_legacy_v1_yaw_receipt_still_verifies(self):
        # Fix round 8 (Sol r8 defect 8): a stored v1 plan/result
        # pair bound before yaw canonicalization (verbatim yaw
        # -10.0, legacy digest) must keep verifying.
        from opg.carla_plan import legacy_plan_digest

        stored = deepcopy(PLAN)
        stored["adapter_config"]["car"]["yaw"] = -10.0
        episode = deepcopy(self.episode)
        episode["plan_sha256"] = legacy_plan_digest(stored)
        self.assertNotEqual(episode["plan_sha256"], self.episode["plan_sha256"])
        report = check_episode(stored, episode)
        self.assertEqual(report["status"], "internally_consistent")
        # A digest matching neither binding still fails.
        episode["plan_sha256"] = "b" * 64
        with self.assertRaises(ValueError):
            check_episode(stored, episode)

    def test_legacy_v1_receipt_verifies_through_cli(self):
        # Fix round 9 (Sol r9 defect 1): the CLI loaded the plan
        # through load_plan(), normalizing stored yaw -10.0 to
        # 350.0 before accepted digests were computed, so the
        # same legacy-bound pair the direct API accepts exited
        # 2 from disk.
        from opg.carla_plan import legacy_plan_digest

        stored = deepcopy(PLAN)
        stored["adapter_config"]["car"]["yaw"] = -10.0
        episode = deepcopy(self.episode)
        episode["plan_sha256"] = legacy_plan_digest(stored)
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / "plan.json"
            result = Path(folder) / "result.json"
            plan.write_text(json.dumps(stored), encoding="utf-8")
            result.write_text(json.dumps(episode), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.carla_episode_check",
                   str(plan), str(result)]
            success = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(success.returncode, 0, success.stderr)
            report = json.loads(success.stdout)
            self.assertEqual(report["status"], "internally_consistent")
            self.assertEqual(report["plan_sha256"], episode["plan_sha256"])
            # An unrelated digest still refuses through the CLI.
            episode["plan_sha256"] = "c" * 64
            result.write_text(json.dumps(episode), encoding="utf-8")
            fail = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(fail.returncode, 2)

    def test_mismatches_refused(self):
        mutations = (
            lambda e: e.update(plan_sha256="a" * 64),
            lambda e: e["ticks"][0].update(applied_native_frame=103),
            lambda e: e["ticks"][0]["observations"]["car"].update(tick=True),
            lambda e: e["ticks"][0]["observations"]["car"]["nearby"][0].update(x=100),
            lambda e: e["ticks"][0]["observations"]["walker"]["ego"].update(actor_id=1),
            lambda e: e["ticks"][0]["actions"]["walker"].update(dx=1, dy=1),
            lambda e: e["ticks"][0]["actions"]["car"].update(brake=2),
            lambda e: e["first_goal_ticks"].update(car=2),
            lambda e: e.update(cleanup_status="unknown"),
            lambda e: e.update(live_carla_validation="verified"),
        )
        for mutation in mutations:
            with self.subTest(mutation=mutation):
                result = deepcopy(self.episode)
                mutation(result)
                with self.assertRaises(ValueError):
                    check_episode(PLAN, result)

    def test_bounded_strict_json_and_sanitized_cli(self):
        for data in (b'{"schema":1,"schema":2}', b'{"x":NaN}', b" " * (8 * 1024 * 1024 + 1)):
            with self.assertRaises(ValueError):
                load_result(io.BytesIO(data))
        with tempfile.TemporaryDirectory() as folder:
            plan = Path(folder) / "private-plan.json"
            result = Path(folder) / "private-result.json"
            plan.write_text(json.dumps(PLAN), encoding="utf-8")
            result.write_text(json.dumps(self.episode), encoding="utf-8")
            cmd = [sys.executable, "-m", "opg.carla_episode_check", str(plan), str(result)]
            success = subprocess.run(cmd, capture_output=True, text=True, check=True)
            self.assertNotIn("private", success.stdout)
            self.assertNotIn("native_frame", success.stdout)
            self.assertEqual(json.loads(success.stdout)["status"], "internally_consistent")
            result.write_text('{"schema":"secret-content"}', encoding="utf-8")
            fail = subprocess.run(cmd, capture_output=True, text=True)
            self.assertEqual(fail.returncode, 2)
            self.assertEqual(fail.stdout, "")
            self.assertNotIn("secret-content", fail.stderr)
            self.assertNotIn("private", fail.stderr)
