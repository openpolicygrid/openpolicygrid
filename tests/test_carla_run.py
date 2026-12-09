import contextlib
import io
import json
from pathlib import Path
import tempfile
import unittest

from opg.carla_plan import compile_plan
from opg.carla_run import main
from opg.server import FALLBACK
from test_carla_engine import FakeWorld, fake_carla
from test_carla_preflight import CONFIG, ReadOnlyAPI


class CarlaRunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        self.plan, self.car, self.walker, self.result = (
            root / name for name in ("private-plan", "private-car", "private-walker", "private-result")
        )
        self.plan.write_text(json.dumps(compile_plan(CONFIG, car_goal_x=8, walker_goal_y=6, ticks=2)))
        for role, path in (("car", self.car), ("walker", self.walker)):
            path.write_text(json.dumps({"schema": "opg.rules.v1", "role": role, "rules": [],
                                        "fallback": FALLBACK[role]}))
        self.args = [str(self.plan), "--car-spec", str(self.car), "--walker-spec", str(self.walker)]
        self.execute = ["--execute", "--exclusive-world", "--placement-reviewed",
                        "--result", str(self.result)]

    def invoke(self, flags=(), *, loader=None):
        out, err = io.StringIO(), io.StringIO()
        def forbidden():
            self.fail("Unexpected CARLA import or connection")

        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main(self.args + list(flags), carla_loader=loader or forbidden)
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def fake(self, *, unavailable=False):
        metadata = ReadOnlyAPI()
        if unavailable:
            metadata.polygons = []
        info = metadata.world()
        world = FakeWorld()
        world.get_map = info.get_map
        world.get_blueprint_library = info.get_blueprint_library
        calls, timeouts = [], []
        tick = world.tick

        def bounded_tick(seconds):
            timeouts.append(seconds)
            return tick()

        world.tick = bounded_tick
        module = fake_carla(world, "0.9.16")
        module.LaneType = metadata.module().LaneType
        factory = module.Client

        def connect(host, port):
            calls.append((host, port))
            client = factory(host, port)

            def get_world():
                calls.append("world")
                return world

            client.get_world = get_world
            return client

        module.Client = connect
        return module, world, calls, timeouts

    def test_offline_validates_inputs_without_connecting_or_writing(self):
        code, stdout, stderr = self.invoke()
        self.assertEqual(code, 0, stderr)
        report = json.loads(stdout)
        self.assertEqual(report["status"], "inputs_valid")
        self.assertFalse(report["simulator_contacted"])
        self.assertEqual(set(report["policy_spec_sha256"]), {"car", "walker"})
        self.assertEqual(set(self.plan.parent.iterdir()), {self.plan, self.car, self.walker})
        self.assertNotIn("private-", stdout)
        self.walker.write_bytes(self.car.read_bytes())
        self.assertEqual(self.invoke()[0], 2)

    def test_refusal_precedes_import_for_partial_flags_output_and_port(self):
        self.assertEqual(self.invoke(["--port", "2001"])[0], 2)
        self.assertEqual(self.invoke(self.execute + ["--port", "65536"])[0], 2)
        self.assertEqual(self.invoke(self.execute[1:])[0], 2)
        self.assertEqual(self.invoke([v for v in self.execute if v != "--placement-reviewed"])[0], 2)
        self.result.write_text("preserve")
        self.assertEqual(self.invoke(self.execute)[0], 2)
        self.assertEqual(self.result.read_text(), "preserve")

    def test_explicit_local_run_uses_same_handle_and_checks_before_publish(self):
        module, world, calls, timeouts = self.fake()
        code, out, err = self.invoke(self.execute + ["--port", "2030"], loader=lambda: module)
        self.assertEqual(code, 0, (out, err))
        summary = json.loads(out)
        result = json.loads(self.result.read_text())
        self.assertEqual(summary["status"], "session_recorded")
        self.assertEqual(summary["live_carla_validation"], "not_established")
        self.assertEqual(calls, [("127.0.0.1", 2030), "world"])
        self.assertEqual(timeouts, [3, 3, 3])
        self.assertEqual(result["declared_policies"], summary["policy_spec_sha256"])
        self.assertEqual(result["episode"]["cleanup_status"], "complete")
        self.assertFalse(world.settings.synchronous_mode)
        self.assertFalse(any(a.is_alive for a in world.actors))

    def test_inconclusive_metadata_or_rpc_leave_no_result_or_raw_error(self):
        module, world, calls, _ = self.fake(unavailable=True)
        code, out, _ = self.invoke(self.execute, loader=lambda: module)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "inconclusive")
        self.assertEqual(calls, [("127.0.0.1", 2000), "world"])
        self.assertEqual(world.operations, [])
        self.assertFalse(self.result.exists())
        self.assertFalse(any(self.plan.parent.glob(".opg-carla-*")))

        def lost():
            raise RuntimeError("private-endpoint-details")

        code, out, err = self.invoke(self.execute, loader=lost)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "inconclusive")
        self.assertNotIn("private-endpoint", out + err)
        self.assertFalse(self.result.exists())

    def test_frame_failure_does_not_publish_and_restores_fake_world(self):
        module, world, _, _ = self.fake()
        tick = world.tick
        world.tick = lambda seconds: tick(seconds) + 1
        code, out, _ = self.invoke(self.execute, loader=lambda: module)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "inconclusive")
        self.assertFalse(self.result.exists())
        self.assertFalse(world.settings.synchronous_mode)
        self.assertFalse(any(a.is_alive for a in world.actors))

    def test_existing_destination_created_during_run_is_not_overwritten(self):
        module, world, _, _ = self.fake()

        def racing_loader():
            self.result.write_text("existing")
            return module

        code, out, _ = self.invoke(self.execute, loader=racing_loader)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out)["status"], "inconclusive")
        self.assertEqual(self.result.read_text(), "existing")
        self.assertFalse(world.settings.synchronous_mode)
