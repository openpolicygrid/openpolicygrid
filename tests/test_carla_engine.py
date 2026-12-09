"""CARLA API contract fakes: deterministic without a simulator or network."""
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from opg.carla_engine import CarlaEngine
from opg.server import FALLBACK, Room


class FakeActor:
    def __init__(self, world, actor_id, type_id, pose):
        self.world, self.id, self.type_id, self.pose = world, actor_id, type_id, pose
        self.is_alive, self.is_listening = True, False
        self.callback = None
        self.controls = []
        self.destroy_fails = 0

    def listen(self, callback):
        self.callback, self.is_listening = callback, True
        self.world.operations.append(("listen", self.id))
        if self.world.listen_fails:
            raise RuntimeError("listen rejected")

    def stop(self):
        self.is_listening = False
        self.world.operations.append(("stop", self.id))

    def destroy(self):
        self.world.operations.append(("destroy", self.id))
        if self.destroy_fails:
            self.destroy_fails -= 1
            return False
        self.is_alive = False
        return True

    def apply_control(self, command):
        self.controls.append(command)
        self.world.operations.append(("control", self.id))


class FakeSnapshot:
    def __init__(self, frame, actors):
        self.frame = frame
        self.states = {actor.id: NS(get_transform=lambda a=actor: a.pose,
                                    get_velocity=lambda: NS(x=3, y=4))
                       for actor in actors if actor.is_alive}

    def find(self, actor_id):
        return self.states.get(actor_id)


class FakeWorld:
    def __init__(self):
        self.map_name = "/Game/Carla/Maps/Town01"
        self.settings = NS(synchronous_mode=False, fixed_delta_seconds=None, substepping=True)
        self.frame = 10
        self.tick_delta = 1
        self.snapshot_offset = 0
        self.actors = []
        self.operations = []
        self.batch_tick_cues = []
        self.reject_control_for = None
        self.listen_fails = False
        self.fail_next_apply = False
        self.after_tick = lambda: None

    def get_map(self):
        return NS(name=self.map_name)

    def get_settings(self):
        return NS(**vars(self.settings))

    def apply_settings(self, settings):
        self.operations.append(("settings", settings.synchronous_mode))
        self.settings = NS(**vars(settings))
        if self.fail_next_apply:
            self.fail_next_apply = False
            raise RuntimeError("settings rejected")

    def get_blueprint_library(self):
        return NS(find=lambda blueprint: blueprint)

    def try_spawn_actor(self, blueprint, pose):
        actor = FakeActor(self, len(self.actors) + 1, blueprint, pose)
        self.actors.append(actor)
        return actor

    def spawn_actor(self, blueprint, pose, *, attach_to):
        self.operations.append(("attach", attach_to.id, blueprint))
        return self.try_spawn_actor(blueprint, pose)

    def tick(self):
        self.operations.append(("tick", self.frame))
        self.frame += self.tick_delta
        self.after_tick()
        return self.frame

    def get_snapshot(self):
        return FakeSnapshot(self.frame + self.snapshot_offset, self.actors)


def fake_carla(world, client_version):
    def apply_batch(commands, tick_cue):
        world.batch_tick_cues.append(tick_cue)
        responses = []
        for cmd in commands:
            actor = next(a for a in world.actors if a.id == cmd.actor_id)
            if cmd.kind == "destroy":
                error = "" if actor.destroy() else "destroy rejected"
            elif cmd.actor_id == world.reject_control_for:
                error = "control rejected"
            else:
                actor.apply_control(cmd.control)
                error = ""
            responses.append(NS(error=error))
        return responses

    def client(host, port):
        return NS(set_timeout=lambda *_: None, get_server_version=lambda: "0.9.16",
                  get_client_version=lambda: client_version, get_world=lambda: world,
                  apply_batch_sync=apply_batch)

    commands = NS(DestroyActor=lambda actor_id: NS(kind="destroy", actor_id=actor_id),
                  ApplyVehicleControl=lambda actor_id, control: NS(kind="car", actor_id=actor_id, control=control),
                  ApplyWalkerControl=lambda actor_id, control: NS(kind="walker", actor_id=actor_id, control=control))
    return NS(Client=client, Location=NS, Rotation=NS,
              Transform=lambda location=None, rotation=None: NS(location=location, rotation=rotation),
              VehicleControl=NS, WalkerControl=NS, Vector3D=NS, command=commands)


class CarlaEngineTest(unittest.TestCase):
    def setUp(self):
        self.world = FakeWorld()
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.config = Path(folder.name) / "crosswalk.json"
        self.config.write_text(json.dumps({
            "map": "Town01", "road": {"center_y": 2., "crossing_x": 8.},
            "car": {"blueprint": "vehicle.test", "location": {"x": 1, "y": 2, "z": 3}, "yaw": 90},
            "walker": {"blueprint": "walker.pedestrian.test", "location": {"x": 8, "y": 1, "z": 2}},
        }))

    def make_engine(self, version="0.9.16"):
        with patch.dict("sys.modules", {"carla": fake_carla(self.world, version)}):
            engine = CarlaEngine("localhost", 2000, self.config)
        self.addCleanup(engine.close)
        return engine

    def spawn_both(self, engine):
        engine.spawn("car-test", "car")
        engine.spawn("walker-test", "walker")
        return self.world.actors

    def advance(self, engine):
        engine.step({ident: FALLBACK[role] for ident, (role, _) in engine.actors.items()}, .05)

    def test_controls_precede_tick_and_snapshot_uses_same_frame(self):
        engine = self.make_engine()
        car, sensor, walker = self.spawn_both(engine)
        self.world.operations.clear()
        self.advance(engine)
        self.assertEqual(self.world.operations, [("control", car.id), ("control", walker.id), ("tick", 10)])
        self.assertEqual(self.world.batch_tick_cues, [False])
        self.assertEqual(engine.frame, 11)
        self.assertEqual(car.controls[0].brake, 1)
        self.assertEqual(walker.controls[0].direction.y, 0)
        actors = engine.snapshot()
        self.assertAlmostEqual(actors[0]["yaw"], 1.5707963267948966)
        self.assertEqual((actors[0]["x"], actors[0]["y"], actors[0]["speed"]), (1, 2, 5))
        self.assertEqual(actors[1]["carla_actor_id"], walker.id)
        self.assertEqual(engine.events, [])
        self.assertEqual(engine.contact_status()["completeness"], "unverified")

    def test_on_time_late_and_future_callbacks_keep_source_frame(self):
        engine = self.make_engine()
        car, sensor, walker = self.spawn_both(engine)

        def emit(frame):
            sensor.callback(NS(other_actor=walker, frame=frame, normal_impulse=NS(x=1, y=2, z=3)))

        self.world.after_tick = lambda: emit(11)
        self.advance(engine)
        self.world.after_tick = lambda: None
        self.assertEqual(engine.events[0], {
            "type": "carla_collision_sensor", "actor": "car-test",
            "carla_actor_id": car.id, "other_carla_actor_id": walker.id,
            "other_type_id": "walker.pedestrian.test", "sensor_frame": 11,
            "collected_frame": 11, "late_frames": 0, "impulse_xyz": [1., 2., 3.],
        })
        emit(11)  # second event from frame 11, delivered between ticks
        emit(13)
        self.advance(engine)
        self.assertEqual([(e["sensor_frame"], e["collected_frame"], e["late_frames"])
                          for e in engine.events], [(11, 12, 1)])
        self.assertEqual(engine.contact_status()["pending_callbacks"], 1)
        self.advance(engine)
        self.assertEqual([e["sensor_frame"] for e in engine.events], [13])
        engine.remove("car-test")
        emit(14)
        self.advance(engine)
        self.assertEqual(engine.events, [])

    def test_buffer_loss_and_invalid_payload_do_not_look_like_a_clean_frame(self):
        engine = self.make_engine()
        engine.contact_buffer_size = 1
        _, sensor, walker = self.spawn_both(engine)
        event = NS(other_actor=walker, frame=11, normal_impulse=NS(x=1, y=0, z=0))
        sensor.callback(NS(other_actor=walker, frame=11, normal_impulse=NS(x=float("nan"), y=0, z=0)))
        sensor.callback(event)
        sensor.callback(event)
        self.advance(engine)
        self.assertEqual([e["type"] for e in engine.events], [
            "carla_collision_sensor", "carla_sensor_buffer_overflow", "carla_sensor_invalid_event",
        ])
        self.assertEqual(engine.contact_status(), dict(pending_callbacks=0,
            invalid_callbacks=1, dropped_callbacks=1, completeness="unverified"))
        self.advance(engine)
        self.assertEqual(engine.events, [])

    def test_restore_settings_and_attempt_every_destroy_even_after_failure(self):
        engine = self.make_engine()
        car, sensor, walker = self.spawn_both(engine)
        sensor.destroy_fails = 1
        self.world.operations.clear()
        with self.assertRaisesRegex(RuntimeError, "shutdown incomplete"):
            engine.close()
        self.assertEqual(self.world.operations, [("stop", sensor.id), ("destroy", sensor.id),
            ("destroy", car.id), ("destroy", walker.id), ("settings", False)])
        self.assertEqual(vars(self.world.settings),
                         dict(synchronous_mode=False, fixed_delta_seconds=None, substepping=True))
        engine.close()
        self.assertFalse(sensor.is_alive)
        after = self.world.operations[:]
        engine.close()
        self.assertEqual(after, self.world.operations)

    def test_failed_sensor_setup_rolls_back_car_and_sensor(self):
        engine = self.make_engine()
        self.world.listen_fails = True
        with self.assertRaisesRegex(RuntimeError, "listen rejected"):
            engine.spawn("car-test", "car")
        self.assertEqual(engine.actors, {})
        self.assertTrue(all(not actor.is_alive for actor in self.world.actors))
        self.assertEqual(self.world.batch_tick_cues, [False, False])
        self.assertEqual(self.world.frame, 10)  # cleanup must also work before any actor appears in a tick
        self.world.listen_fails = False
        engine.spawn("second-car", "car")

    def test_rejected_control_is_fatal_before_tick(self):
        engine = self.make_engine()
        _, _, walker = self.spawn_both(engine)
        self.world.reject_control_for = walker.id
        with self.assertRaisesRegex(RuntimeError, "apply controls: control rejected"):
            self.advance(engine)
        self.assertIsNone(engine.frame)
        self.assertEqual(self.world.frame, 10)

    def test_bad_startup_does_not_leave_synchronous_settings_enabled(self):
        with self.assertRaisesRegex(RuntimeError, "version mismatch"):
            self.make_engine("0.9.15")
        self.assertEqual(self.world.operations, [])
        self.world.map_name = "OtherMap"
        with self.assertRaisesRegex(RuntimeError, "Load configured"):
            self.make_engine()
        self.assertEqual(self.world.operations, [])
        self.world.map_name = "Town01"
        self.world.fail_next_apply = True
        with self.assertRaisesRegex(RuntimeError, "settings rejected"):
            self.make_engine()
        self.assertEqual(self.world.operations, [("settings", True), ("settings", False)])
        self.assertFalse(self.world.settings.synchronous_mode)

    def test_engine_accepts_rounded_fixed_delta_from_server(self):
        original_apply = self.world.apply_settings

        def apply_with_float_rounding(settings):
            original_apply(settings)
            if settings.synchronous_mode:
                self.world.settings.fixed_delta_seconds = 0.05000000074505806

        self.world.apply_settings = apply_with_float_rounding
        self.make_engine()
        self.assertTrue(self.world.settings.synchronous_mode)

    def test_frame_discontinuity_or_snapshot_mismatch_is_fatal(self):
        engine = self.make_engine()
        self.world.tick_delta = 2
        with self.assertRaisesRegex(RuntimeError, "check tick ownership"):
            self.advance(engine)
        self.assertIsNone(engine.frame)
        engine.close()
        engine = self.make_engine()
        self.world.tick_delta = 1
        self.world.snapshot_offset = 1
        with self.assertRaisesRegex(RuntimeError, "tick/snapshot mismatch"):
            self.advance(engine)

    def test_contact_event_reaches_room_jsonl_without_rpc(self):
        engine = self.make_engine()
        trace = io.StringIO()
        room = Room(engine, trace)
        room.join("car", "manual")
        room.join("walker", "policy")
        car, sensor, walker = self.world.actors
        self.world.after_tick = lambda: sensor.callback(NS(other_actor=walker, frame=self.world.frame,
                                                           normal_impulse=NS(x=1, y=0, z=0)))
        room.advance()
        manifest, tick = map(json.loads, trace.getvalue().splitlines())
        self.assertEqual(manifest["simulator_version"], "0.9.16")
        self.assertEqual(tick["backend"], "carla")
        self.assertEqual(tick["events"][0]["sensor_frame"], 11)
        self.assertEqual(tick["events"][0]["carla_actor_id"], car.id)


if __name__ == "__main__":
    unittest.main()
