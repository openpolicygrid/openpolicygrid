"""Optional adapter for a dedicated CARLA world. Never a second tick owner."""
from collections import deque
import json
import math
from pathlib import Path
from threading import Lock


class CarlaEngine:
    name = "carla"
    dt = 0.05
    contact_buffer_size = 1024

    def __init__(self, host, port, config):
        try:
            import carla
        except ImportError as exc:
            raise RuntimeError("Install the Python client matching your CARLA server") from exc
        self.carla = carla
        self.config = json.loads(Path(config).read_text(encoding="utf-8"))
        self.road = self.config["road"]
        self.client = carla.Client(host, port)
        self.client.set_timeout(3)
        self.version = self.client.get_server_version()
        self.client_version = self.client.get_client_version()
        if self.version != self.client_version:
            raise RuntimeError(f"CARLA version mismatch: client={self.client_version}, server={self.version}")
        self.world = self.client.get_world()
        self._tick_timeout = None
        self._initialize_world()

    @classmethod
    def from_inspected_world(cls, config, *, carla_module, client, world,
                             exclusive_world=False, tick_timeout=3.0):
        """Bind the supplied world without reconnecting; this starts mutating it.

        The caller must inspect the same handles and secure a dedicated world.
        Neither those handles nor this acknowledgement prove exclusive control.
        The tick timeout is per native tick, not an overall RPC deadline.
        """
        from .carla_preflight import validate_config

        if exclusive_world is not True:
            raise ValueError("Explicit dedicated CARLA world acknowledgement is required")
        if type(tick_timeout) not in (int, float) or not 0 < tick_timeout <= 120:
            raise ValueError("CARLA tick timeout must be in (0, 120] seconds")
        engine = cls.__new__(cls)
        engine.config = validate_config(config)
        engine.road = engine.config["road"]
        engine.carla, engine.client, engine.world = carla_module, client, world
        engine._tick_timeout = float(tick_timeout)
        engine.version = client.get_server_version()
        engine.client_version = client.get_client_version()
        if (not isinstance(engine.version, str) or not engine.version.strip()
                or engine.version != engine.client_version):
            raise RuntimeError("CARLA client and server require exactly matching versions")
        engine._initialize_world()
        return engine

    def _initialize_world(self):
        if self.world.get_map().name.split("/")[-1] != self.config["map"]:
            raise RuntimeError("Load configured CARLA map before starting OPG: " + self.config["map"])
        self.actors = {}
        self._sensors = {}
        self._lock = Lock()
        self._listening = set()
        self._pending = deque()
        self._dropped = 0
        self._invalid = 0
        self._dropped_total = 0
        self._invalid_total = 0
        self.events = []
        self._world_snapshot = None
        self._previous_frame = None
        self.frame = None
        self.closed = False
        self._restored = False
        self.cleanup_status = "pending"
        self._unknown_spawn = False
        self.previous = self.world.get_settings()  # a distinct snapshot, not the object edited below
        opts = self.world.get_settings()
        opts.synchronous_mode = True
        opts.fixed_delta_seconds = self.dt
        try:
            self.world.apply_settings(opts)
            actual = self.world.get_settings()
            if not actual.synchronous_mode or not math.isclose(actual.fixed_delta_seconds or 0, self.dt,
                                                               rel_tol=0., abs_tol=1e-6):
                raise RuntimeError("CARLA did not apply the requested synchronous clock")
            self._previous_frame = self.world.get_snapshot().frame
        except Exception as exc:
            try:
                self._restore_settings()
            except Exception as rollback:
                raise RuntimeError(f"CARLA initialization failed ({exc}); settings restore failed ({rollback}); cleanup unknown") from exc
            raise

    def _restore_settings(self):
        self.world.apply_settings(self.previous)
        if self._tick_timeout is not None:
            actual = self.world.get_settings()
            expected = self.previous.fixed_delta_seconds
            observed = actual.fixed_delta_seconds
            if (actual.synchronous_mode != self.previous.synchronous_mode
                    or (observed is None) != (expected is None)
                    or (expected is not None
                        and not math.isclose(observed, expected, rel_tol=0., abs_tol=1e-6))):
                raise RuntimeError("CARLA did not restore the original clock settings")

    def _on_contact(self, subscription, ident, actor_id, event):
        # No CARLA RPCs in this callback. Never mutate a past trace or a Room lock.
        with self._lock:
            if subscription not in self._listening:
                return
            if len(self._pending) >= self.contact_buffer_size:
                self._dropped += 1
                self._dropped_total += 1
                return
            try:
                other, impulse = event.other_actor, event.normal_impulse
                xyz = [float(v) for v in (impulse.x, impulse.y, impulse.z)]
                if not all(map(math.isfinite, xyz)):
                    raise ValueError("Non-finite impulse")
                self._pending.append(dict(type="carla_collision_sensor", sensor_frame=int(event.frame),
                    actor=ident, carla_actor_id=actor_id,
                    other_carla_actor_id=None if other is None else other.id,
                    other_type_id=None if other is None else other.type_id, impulse_xyz=xyz))
            except Exception:
                # The callback may run outside the tick thread. Mark loss instead
                # of silently terminating its stream or serializing invalid data.
                self._invalid += 1
                self._invalid_total += 1

    def spawn(self, ident, role):
        if self.closed:
            raise RuntimeError("CARLA adapter is closed")
        if (role not in ("car", "walker") or ident in self.actors or ident in self._sensors
                or (role == "car" and self._sensors) or any(r == role for r, _ in self.actors.values())):
            raise ValueError("Expected a unique actor ID and an available car or walker slot")
        c = self.carla
        pose = self.config[role]
        library = self.world.get_blueprint_library()
        bp = library.find(pose["blueprint"])
        transform = c.Transform(c.Location(**pose["location"]), c.Rotation(yaw=pose.get("yaw", 0)))
        try:
            actor = self.world.try_spawn_actor(bp, transform)
        except Exception:
            # A failed reply cannot prove that the deployment did not spawn it.
            self._unknown_spawn = True
            raise
        if actor is None:
            raise ValueError("CARLA spawn occupied or invalid")
        self.actors[ident] = (role, actor)
        if role == "car":
            key = object()
            try:
                sensor_bp = library.find("sensor.other.collision")
                sensor_transform = c.Transform()
                try:
                    sensor = self.world.spawn_actor(sensor_bp, sensor_transform, attach_to=actor)
                except Exception:
                    self._unknown_spawn = True
                    raise
                self._sensors[ident] = (sensor, key)
                with self._lock:
                    self._listening.add(key)
                actor_id = actor.id
                sensor.listen(lambda event: self._on_contact(key, ident, actor_id, event))
            except Exception as exc:
                try:
                    self.remove(ident)
                except Exception as rollback:
                    raise RuntimeError(f"CARLA sensor setup failed ({exc}); cleanup failed ({rollback})") from exc
                raise

    def remove(self, ident):
        # Attempt every cleanup even if one RPC fails. Keep failed destroys retryable.
        errors = []
        tracked_sensor = self._sensors.get(ident)
        if tracked_sensor is not None:
            sensor, key = tracked_sensor
            with self._lock:
                self._listening.discard(key)
            try:
                if sensor.is_listening:
                    sensor.stop()
            except Exception as exc:
                errors.append(exc)
            try:
                self._apply_batch([self.carla.command.DestroyActor(sensor.id)], "destroy sensor")
                del self._sensors[ident]
            except Exception as exc:
                errors.append(exc)
        if ident in self.actors:
            actor = self.actors[ident][1]
            try:
                self._apply_batch([self.carla.command.DestroyActor(actor.id)], "destroy actor")
                del self.actors[ident]
            except Exception as exc:
                errors.append(exc)
        if errors:
            raise RuntimeError(f"CARLA cleanup for {ident}: " + "; ".join(map(str, errors))) from errors[0]

    def _apply_batch(self, commands, operation):
        if not commands:
            return
        responses = self.client.apply_batch_sync(commands, False)
        # A False tick cue keeps exactly one explicit owner of world ticks.
        if len(responses) != len(commands):
            raise RuntimeError(f"CARLA {operation}: missing batch responses")
        errors = [response.error for response in responses if response.error]
        if errors:
            raise RuntimeError(f"CARLA {operation}: " + "; ".join(errors))

    def step(self, actions, dt):
        if self.closed:
            raise RuntimeError("CARLA adapter is closed")
        if dt != self.dt:
            raise ValueError("CARLA timestep must be 0.05 seconds")
        commands = []
        for ident, (role, actor) in self.actors.items():
            u = actions[ident]
            c = self.carla
            if role == "car":
                commands.append(c.command.ApplyVehicleControl(actor.id, c.VehicleControl(**u)))
            else:
                direction = c.Vector3D(x=u["dx"], y=u["dy"])
                commands.append(c.command.ApplyWalkerControl(actor.id,
                    c.WalkerControl(direction=direction, speed=u["speed"])))
        self._apply_batch(commands, "apply controls")
        # Do not fall back to an unbounded tick if the supplied API rejects its timeout.
        frame = (self.world.tick() if self._tick_timeout is None
                 else self.world.tick(self._tick_timeout))
        if frame != self._previous_frame + 1:
            raise RuntimeError(f"CARLA frame discontinuity: {self._previous_frame} -> {frame}; check tick ownership")
        snapshot = self.world.get_snapshot()
        if snapshot.frame != frame:
            raise RuntimeError(f"CARLA tick/snapshot mismatch: {frame} != {snapshot.frame}; check tick ownership")
        self._previous_frame = frame
        self._world_snapshot = snapshot
        self.frame = frame
        self.events = self._collect_contacts(frame)

    def _collect_contacts(self, frame):
        with self._lock:
            ready, waiting = [], deque()
            for event in self._pending:
                if event["sensor_frame"] <= frame:
                    ready.append(dict(event, collected_frame=frame, late_frames=frame-event["sensor_frame"]))
                else:
                    waiting.append(event)
            self._pending = waiting
            if self._dropped:
                ready.append(dict(type="carla_sensor_buffer_overflow", dropped=self._dropped,
                                  collected_frame=frame))
                self._dropped = 0
            if self._invalid:
                ready.append(dict(type="carla_sensor_invalid_event", dropped=self._invalid,
                                  collected_frame=frame))
                self._invalid = 0
            return ready

    def snapshot(self):
        result = []
        for ident, (role, actor) in self.actors.items():
            state = self._world_snapshot.find(actor.id) if self._world_snapshot is not None else None
            if state is None:
                raise RuntimeError(f"CARLA frame {self.frame} has no state for active actor {actor.id}")
            p = state.get_transform()
            v = state.get_velocity()
            result.append(dict(id=ident, role=role, carla_actor_id=actor.id, x=p.location.x, y=p.location.y,
                yaw=math.radians(p.rotation.yaw), speed=math.hypot(v.x, v.y)))
        return result

    def contact_status(self):
        """Diagnostics only: CARLA's event stream has no per-frame completeness watermark."""
        with self._lock:
            return dict(pending_callbacks=len(self._pending), dropped_callbacks=self._dropped_total,
                        invalid_callbacks=self._invalid_total, completeness="unverified")

    def close(self):
        self.closed = True
        errors = []
        for ident in dict.fromkeys((*self.actors, *self._sensors)):
            try:
                self.remove(ident)
            except Exception as exc:
                errors.append(exc)
        if not self._restored:
            try:
                self._restore_settings()
                self._restored = True
            except Exception as exc:
                errors.append(exc)
        if self._unknown_spawn and self._tick_timeout is not None:
            errors.append(RuntimeError("CARLA spawn outcome unconfirmed"))
        self.cleanup_status = "unknown" if errors else "complete"
        if errors:
            raise RuntimeError("CARLA shutdown incomplete: " + "; ".join(map(str, errors))) from errors[0]
