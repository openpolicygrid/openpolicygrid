"""CARLA preflight contracts using recorded fake API calls; no server required."""
import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from opg.carla_preflight import COLLISION_SENSOR, inspect_bound_world, preflight, validate_config

ROOT = Path(__file__).resolve().parents[1]
CONFIG = {
    "map": "TestTown",
    "road": dict(crossing_x=2, center_y=1, crossing_half_width=1.5, half_width=4),
    "car": dict(blueprint="vehicle.example.car", location=dict(x=-15, y=-0.5, z=0.3)),
    "walker": dict(blueprint="walker.pedestrian.0001", location=dict(x=2.2, y=-6, z=0.2)),
}


def points(z=0):
    return [NS(x=x, y=y, z=z) for x, y in [(0.4, -3), (3.7, -3), (3.7, 5), (0.4, 5), (0.4, -3)]]


class ReadOnlyAPI:
    def __init__(self):
        self.calls = []
        self.client_version = self.server_version = "0.9.16"
        self.map_name = "/Game/Carla/Maps/TestTown"
        self.blueprints = {CONFIG["car"]["blueprint"], CONFIG["walker"]["blueprint"], COLLISION_SENSOR}
        self.lane_yaw = 0
        self.walker_on_road = False
        self.polygons = points()

    def call(self, name, answer, *args):
        self.calls.append((name, *args))
        return answer

    def client(self, host, port):
        return self.call("client", NS(
            set_timeout=lambda seconds: self.call("timeout", None, seconds),
            get_client_version=lambda: self.call("client_version", self.client_version),
            get_server_version=lambda: self.call("server_version", self.server_version),
            get_world=self.world,
        ), host, port)

    def world(self):
        # Mutating methods (tick, spawn_actor, apply_settings, etc.) are absent.
        return self.call("world", NS(
            get_map=lambda: self.call("map", NS(name=self.map_name, get_waypoint=self.waypoint,
                                               get_crosswalks=lambda: self.call("crosswalks", self.polygons))),
            get_blueprint_library=lambda: self.call("blueprints", NS(find=self.find)),
        ))

    def find(self, match):
        if match not in self.blueprints:
            self.call("find_missing", None, match)
            raise RuntimeError("unknown ID")
        return self.call("find", NS(id=match), match)

    def waypoint(self, location, *, project_to_road, lane_type):
        answer = None if location.y < -3 and not self.walker_on_road else NS(transform=NS(
            rotation=NS(yaw=self.lane_yaw), location=NS(z=0)))
        return self.call("waypoint", answer, vars(location), project_to_road, lane_type)

    def module(self):
        return NS(Client=self.client, Location=lambda **loc: NS(**loc), LaneType=NS(Driving="driving"))


def run_fake(api, raw=CONFIG):
    return preflight(raw, host="carla.invalid", port=2010, timeout=1.25, carla_module=api.module())


def by_name(report, name):
    return next(item for item in report["checks"] if item["check"] == name)


class PreflightTest(unittest.TestCase):
    def test_offline_never_imports_carla_and_rejects_bad_geometry(self):
        with patch("opg.carla_preflight.importlib.import_module") as load:
            self.assertEqual(preflight(CONFIG)["status"], "offline_valid")
            for field, value in (("half_width", True), ("center_y", float("inf")), ("crossing_x", 10**1000)):
                config = copy.deepcopy(CONFIG)
                config["road"][field] = value
                self.assertEqual(preflight(config)["status"], "failed")
            config = copy.deepcopy(CONFIG)
            config["walker"]["location"]["y"] = 2
            self.assertIn("negative-y", by_name(preflight(config), "config")["detail"])
            config = copy.deepcopy(CONFIG)
            config["car"]["yaw"] = 175
            self.assertEqual(preflight(config)["status"], "failed")
            config = copy.deepcopy(CONFIG)
            config["car"]["blueprint"] = CONFIG["walker"]["blueprint"]
            self.assertEqual(preflight(config)["status"], "failed")
            load.assert_not_called()

    def test_live_inspects_exact_lanes_and_one_endpoint_without_world_mutation(self):
        api = ReadOnlyAPI()
        api.polygons = points(20) + points()
        report = run_fake(api)
        self.assertEqual(report["status"], "live_checks_passed", report)
        self.assertEqual(api.calls[:2], [("client", "carla.invalid", 2010), ("timeout", 1.25)])
        waypoints = [c for c in api.calls if c[0] == "waypoint"]
        self.assertEqual([c[1]["x"] for c in waypoints], [-15, 2.2, 2])
        self.assertTrue(all(c[2:] == (False, "driving") for c in waypoints))
        self.assertEqual(sum(c[0] == "client" for c in api.calls), 1)
        self.assertIn("not a live simulation", report["limitations"][-1])
        self.assertEqual(by_name(report, "car_spawn_elevation")["status"], "pass")
        self.assertEqual(by_name(report, "walker_ground_support")["status"], "unverified")

    def test_mismatch_fail_fast_and_role_failures(self):
        api = ReadOnlyAPI()
        api.server_version = "0.9.15"
        r = run_fake(api)
        self.assertEqual(r["status"], "failed")
        self.assertNotIn(("world",), api.calls)
        api = ReadOnlyAPI()
        api.map_name = "Different"
        self.assertEqual(by_name(run_fake(api), "loaded_map")["status"], "failed")
        self.assertNotIn(("blueprints",), api.calls)
        api = ReadOnlyAPI()
        api.blueprints.remove(COLLISION_SENSOR)
        api.lane_yaw = 90
        api.walker_on_road = True
        r = run_fake(api)
        for check in ("collision_sensor_blueprint", "car_spawn_lane", "walker_spawn_lane", "crossing_lane"):
            self.assertEqual(by_name(r, check)["status"], "failed")

    def test_implausible_car_spawn_height_needs_review_even_with_exact_lane(self):
        for height in (60, -8):
            with self.subTest(height=height):
                cfg = copy.deepcopy(CONFIG)
                cfg["car"]["location"]["z"] = height
                r = run_fake(ReadOnlyAPI(), cfg)
                self.assertEqual(r["status"], "needs_review", r)
                self.assertEqual(by_name(r, "car_spawn_lane")["status"], "pass")
                self.assertEqual(by_name(r, "car_spawn_elevation")["status"], "needs_review")
                self.assertEqual(by_name(r, "walker_ground_support")["status"], "unverified")

    def test_malformed_missing_or_elevated_crosswalk_is_not_a_pass(self):
        for crosswalk in ([], points()[:-1], points(z=25)):
            api = ReadOnlyAPI()
            api.polygons = crosswalk
            r = run_fake(api)
            self.assertEqual(r["status"], "needs_review", r)
            self.assertEqual(by_name(r, "crosswalk_metadata")["status"], "needs_review")

    def test_bad_endpoint_and_config_do_not_connect(self):
        api = ReadOnlyAPI()
        for host in ("https://carla.invalid", "10.1.0.0/24", "two,hosts", ""):
            self.assertEqual(preflight(CONFIG, host=host, carla_module=api.module())["status"], "failed")
        self.assertEqual(run_fake(api, {})["status"], "failed")
        self.assertEqual(api.calls, [])

    def test_config_rejects_extra_fields_and_dot_map_names(self):
        # Fix round 7 (D-6): preflight must match the plan contract.
        for mutate in (
            lambda c: c.update(unexpected={"x": 1}),
            lambda c: c["road"].update(extra=5),
            lambda c: c["car"].update(extra=True),
            lambda c: c["walker"].update(extra=True),
            lambda c: c.update(map=".."),
            lambda c: c.update(map="."),
            lambda c: c.update(map="M" * 121),
        ):
            config = copy.deepcopy(CONFIG)
            mutate(config)
            with self.subTest(config=config):
                self.assertEqual(preflight(config)["status"], "failed")
        config = copy.deepcopy(CONFIG)
        config["car"]["yaw"] = 360
        self.assertEqual(validate_config(config)["car"]["yaw"], 0.0)

    def test_live_inspection_overflow_is_structured_not_raised(self):
        # Fix round 7 (D-7): huge-int coordinates from a live world
        # must yield a structured report, never an OverflowError.
        api = ReadOnlyAPI()
        api.polygons = [NS(x=10**400, y=0, z=0), NS(x=1, y=0, z=0),
                        NS(x=1, y=1, z=0), NS(x=10**400, y=0, z=0)]
        report = run_fake(api)
        self.assertEqual(by_name(report, "crosswalk_metadata")["status"], "needs_review")

        class HugeZAPI(ReadOnlyAPI):
            def waypoint(self, location, *, project_to_road, lane_type):
                answer = None if location.y < -3 else NS(transform=NS(
                    rotation=NS(yaw=0), location=NS(z=10**400)))
                return self.call("waypoint", answer, vars(location), project_to_road, lane_type)

        report = run_fake(HugeZAPI())
        self.assertIn(report["status"], ("failed", "needs_review"))
        report = inspect_bound_world(
            CONFIG, carla_module=api.module(),
            client=NS(get_client_version=lambda: "0.9.16",
                      get_server_version=lambda: "0.9.16"),
            world=NS(get_map=lambda: NS(
                name="TestTown",
                get_waypoint=lambda loc, project_to_road, lane_type: NS(
                    transform=NS(rotation=NS(yaw=10**400), location=NS(z=0))),
                get_crosswalks=lambda: []),
                get_blueprint_library=lambda: NS(find=lambda key: NS(id=key))))
        self.assertIn(report["status"], ("failed", "needs_review", "live_checks_passed"))

    def test_cli_rejects_duplicate_keys_extra_fields_and_oversize(self):
        # Fix round 7 (D-6): the CLI load is bounded and rejects
        # duplicate keys, matching carla_plan.
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            command = [sys.executable, "-m", "opg.carla_preflight", str(path)]
            body = json.dumps(CONFIG)
            path.write_text('{"map": "Other", ' + body[1:], encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            self.assertEqual(json.loads(done.stdout)["status"], "failed")
            config = copy.deepcopy(CONFIG)
            config["map"] = ".."
            path.write_text(json.dumps(config), encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            config = copy.deepcopy(CONFIG)
            config["unexpected"] = 1
            path.write_text(json.dumps(config), encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            path.write_text('{"map": NaN}', encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)
            path.write_text(body + " " * 40000, encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 2)

    def test_blueprint_length_limit_matches_plan(self):
        # Fix round 8 (Sol r8 defect 10): preflight previously
        # returned offline_valid for a 161-char blueprint the
        # planner rejects.
        config = copy.deepcopy(CONFIG)
        config["car"]["blueprint"] = "vehicle." + "x" * 153
        self.assertEqual(len(config["car"]["blueprint"]), 161)
        self.assertEqual(preflight(config)["status"], "failed")
        config["car"]["blueprint"] = "vehicle." + "x" * 152
        self.assertEqual(preflight(config)["status"], "offline_valid")

    def test_cli_fifo_config_fails_promptly(self):
        # Fix round 8 (Sol r8 defect 11): a FIFO config path
        # must fail structured, not block on open/read.
        import os

        with tempfile.TemporaryDirectory() as td:
            fifo = Path(td) / "config.fifo"
            os.mkfifo(fifo)
            done = subprocess.run(
                [sys.executable, "-m", "opg.carla_preflight", str(fifo)],
                cwd=ROOT, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 2)
            self.assertEqual(json.loads(done.stdout)["status"], "failed")

    def test_cli_offline_with_real_process_and_failure_exit(self):
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "config.json"
            command = [sys.executable, "-m", "opg.carla_preflight", str(path)]
            path.write_text(json.dumps(CONFIG), encoding="utf-8")
            done = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(json.loads(done.stdout)["status"], "offline_valid")
            self.assertNotEqual(subprocess.run(command + ["--port", "2000"], cwd=ROOT,
                                               capture_output=True, text=True).returncode, 0)
            path.write_text("oops", encoding="utf-8")
            bad = subprocess.run(command, cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(bad.returncode, 2)
            self.assertEqual(json.loads(bad.stdout)["status"], "failed")


if __name__ == "__main__":
    unittest.main()
