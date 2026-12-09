import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.trace_audit import audit


ROOT = Path(__file__).resolve().parents[1]
ROAD = {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
CAR = {"id": "car-a", "role": "car", "x": -15, "y": -1.8, "yaw": 0, "speed": 0}
WALKER = {"id": "walker-a", "role": "walker", "x": 0, "y": -6, "yaw": 0, "speed": 0}
DRIVE = {"steer": 0, "throttle": .3, "brake": 0}
BRAKE = {"steer": 0, "throttle": 0, "brake": 1}
WALK = {"dx": 0, "dy": 1, "speed": 1}


def header(backend="kinematic-dev", **extra):
    return dict(type="manifest", schema=1, backend=backend, step_seconds=.05, road=ROAD, **extra)


def action(role="car", source="command", **extra):
    return dict(action=DRIVE if role == "car" else WALK, role=role,
                mode="manual" if role == "car" else "policy", source=source, **extra)


def frame(tick, *, actors=None, applied=None, events=None, backend="kinematic-dev", **extra):
    return dict(tick=tick, backend=backend, road=ROAD, actors=[CAR] if actors is None else actors,
                applied={"car-a": action(accepted_after_tick=tick - 1)} if applied is None else applied,
                events=[] if events is None else events, **extra)


def serialize(*rows):
    return b"".join(json.dumps(row, sort_keys=True).encode() + b"\n" for row in rows)


def report(*rows):
    return audit(io.BytesIO(serialize(*rows)))


class TraceAuditTest(unittest.TestCase):
    def test_demo_trace_cli_and_exact_sha(self):
        with tempfile.TemporaryDirectory() as temp:
            out = Path(temp) / "demo"
            subprocess.run([sys.executable, "-m", "opg.local_demo", str(out)], cwd=ROOT,
                           capture_output=True, check=True, timeout=20)
            trace = out / "trace.jsonl"
            raw = trace.read_bytes()
            result = subprocess.run([sys.executable, "-m", "opg.trace_audit", str(trace)],
                                    cwd=ROOT, capture_output=True, check=True, timeout=5)
            doc = json.loads(result.stdout)
            self.assertTrue(doc["structurally_usable"], doc["findings"])
            self.assertEqual(doc["trace_sha256"], hashlib.sha256(raw).hexdigest())
            self.assertEqual(trace.read_bytes(), raw)
            self.assertEqual(doc["command_provenance"], "internally_consistent")
            self.assertEqual(doc["recording_complete"], "unverified")
            self.assertEqual(doc["physical_behavior"], "unverified")
            self.assertEqual(doc["events"]["contact_evidence"], "kinematic_proxy_only")
            self.assertGreater(doc["paired_role_rows"], 1)
            self.assertTrue({("car", "manual"), ("walker", "policy")} <=
                            {(it["role"], it["mode"]) for it in doc["applied_counts"]
                             if it["source"] == "command"})

    def test_older_schema_1_room_replays_without_optional_provenance(self):
        cmd = {"action": DRIVE, "source": "command", "mode": "manual"}
        hold = dict(cmd, source="hold")
        doc = report(header(), frame(1, applied={"car-a": cmd}),
                     frame(2, applied={"car-a": hold}))
        self.assertTrue(doc["structurally_usable"])
        self.assertFalse(doc["timing_schema_1_declared"])
        self.assertEqual(doc["command_provenance"], "partial")
        self.assertEqual(doc["findings"]["unknowns"],
                         {"missing_action_role": 2, "missing_accept_tick": 1})
        self.assertEqual(doc["events"]["reported_counts"], {})

    def test_late_carla_callbacks_associate_with_original_frame(self):
        car_1, car_2 = dict(CAR, carla_actor_id=41), dict(CAR, id="car-b", carla_actor_id=98)
        walker = dict(WALKER, carla_actor_id=43)
        hit = dict(type="carla_collision_sensor", sensor_frame=100, collected_frame=101, late_frames=1,
                   actor="car-a", carla_actor_id=41, other_carla_actor_id=43, impulse_xyz=[1, 0, 0])
        missing = dict(hit, sensor_frame=99, late_frames=2)
        loss = dict(type="carla_sensor_buffer_overflow", collected_frame=101, dropped=3)
        doc = report(header("carla"),
                     frame(1, actors=[car_1, walker], backend="carla", carla_frame=100,
                           applied={"car-a": action(accepted_after_tick=0),
                                    "walker-a": action("walker", accepted_after_tick=0)}),
                     frame(2, actors=[car_2, walker], backend="carla", carla_frame=101,
                           applied={"car-b": action(accepted_after_tick=1),
                                    "walker-a": action("walker", accepted_after_tick=1)},
                           events=[hit, missing, loss],
                           carla_contact_status=dict(pending_callbacks=2, dropped_callbacks=3, invalid_callbacks=0)))
        self.assertTrue(doc["structurally_usable"], doc["findings"])
        events = doc["events"]
        self.assertEqual(events["late_sensor_events"], 2)
        self.assertEqual(events["linked_to_source_carla_frame"], 1)
        self.assertEqual(events["unlinked_from_source_carla_frame"], 1)
        self.assertEqual(events["contact_evidence"], "known_callback_loss")
        self.assertEqual(doc["findings"]["unknowns"]["sensor_frame_not_in_recording"], 1)

    def test_conflicting_carla_links_cannot_use_collection_frame(self):
        c1 = dict(CAR, carla_actor_id=41)
        c2 = dict(CAR, id="car-b", carla_actor_id=98)
        event = dict(type="carla_collision_sensor", sensor_frame=100, collected_frame=101, late_frames=1,
                     actor="car-b", carla_actor_id=98)
        doc = report(header("carla"),
                     frame(1, actors=[c1], backend="carla", carla_frame=100),
                     frame(2, actors=[c2], backend="carla", carla_frame=101,
                           applied={"car-b": action(accepted_after_tick=1)}, events=[event]))
        self.assertFalse(doc["structurally_usable"])
        self.assertEqual(doc["findings"]["errors"], {"sensor_actor_not_in_source_frame": 1})
        self.assertEqual(doc["events"]["linked_to_source_carla_frame"], 0)

    def test_continuous_carla_identity_cannot_change_but_new_room_actor_can(self):
        def carla(tick, ident, carla_id=None):
            actor = dict(CAR, id=ident)
            if carla_id is not None:
                actor["carla_actor_id"] = carla_id
            return frame(tick, actors=[actor], backend="carla", carla_frame=99 + tick,
                         applied={ident: action(accepted_after_tick=tick - 1)})

        self.assertEqual(report(header("carla"), carla(1, "car-a", 41),
                                carla(2, "car-a", 42))["findings"]["errors"],
                         {"carla_actor_id_changed": 1})
        partial = report(header("carla"), carla(1, "car-a", 41), carla(2, "car-a"),
                         carla(3, "car-a", 41), carla(4, "car-b", 42))
        self.assertTrue(partial["structurally_usable"])
        self.assertEqual(partial["findings"]["unknowns"]["missing_carla_actor_id"], 1)

    def test_known_command_requires_hold_before_fallback(self):
        fallback = dict(action(source="fallback"), action=BRAKE)
        hold = action(source="hold")
        self.assertEqual(report(header(), frame(1), frame(2, applied={"car-a": fallback}))
                         ["findings"]["errors"], {"fallback_while_command_hold_required": 1})
        expired = report(header(), frame(1), frame(2, applied={"car-a": hold}),
                         frame(3, applied={"car-a": hold}), frame(4, applied={"car-a": fallback}))
        self.assertTrue(expired["structurally_usable"])
        unfamiliar = frame(1)
        unfamiliar.pop("applied")
        self.assertTrue(report(header(), unfamiliar, frame(2, applied={"car-a": fallback}))
                        ["structurally_usable"])
        replacement = frame(2, actors=[dict(CAR, id="car-b")], applied={"car-b": fallback})
        self.assertTrue(report(header(), frame(1), replacement)["structurally_usable"])

    def test_discontinuity_wrong_actions_and_wrong_backend_events(self):
        doc = report(header(), frame(1),
                     frame(3, actors=[CAR, WALKER],
                           applied={"car-a": dict(action(source="hold"), action=dict(DRIVE, throttle=.1)),
                                    "wrong-id": action("walker")},
                           events=[dict(type="carla_sensor_buffer_overflow", dropped=1)]))
        self.assertFalse(doc["structurally_usable"])
        self.assertEqual(doc["command_provenance"], "invalid_trace")
        self.assertEqual(doc["findings"]["errors"], {
            "nonconsecutive_room_tick": 1, "applied_actor_mismatch": 1,
            "invalid_hold_origin_or_payload": 1, "event_backend_mismatch": 1,
        })

    def test_bad_json_and_private_strings_are_never_echoed(self):
        secret = "Pretend-external-auth-secret"
        raw = serialize(header(), frame(1, events=[{"type": secret}], token=secret))
        raw += b'{"tick":2,"tick":3}\n'
        raw += b'{"tick":NaN}\n'
        raw += secret.encode()
        result = subprocess.run([sys.executable, "-m", "opg.trace_audit", "-"], cwd=ROOT,
                                input=raw, capture_output=True, timeout=5)
        self.assertEqual(result.returncode, 1)
        self.assertNotIn(secret.encode(), result.stdout + result.stderr)
        doc = json.loads(result.stdout)
        self.assertEqual(doc["trace_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertEqual(doc["findings"]["errors"], {"invalid_json_record": 3})
        self.assertEqual(doc["findings"]["unknowns"], {"unrecognized_event_type": 1})
        self.assertEqual(doc["events"]["reported_counts"], {"unrecognized": 1})

    def test_missing_evidence_not_mistaken_for_verified_empty_carla_stream(self):
        doc = report(header("carla"), frame(1, actors=[], applied=[], backend="carla"))
        self.assertFalse(doc["structurally_usable"])
        empty = frame(1, actors=[], applied={}, backend="carla")
        empty.pop("events")
        doc = report(header("carla"), empty)
        self.assertTrue(doc["structurally_usable"])
        self.assertEqual(doc["command_provenance"], "unknown")
        self.assertEqual(doc["events"]["contact_evidence"], "completeness_unverified")
        self.assertEqual(doc["events"]["rows_with_event_lists"], 0)
        self.assertEqual(doc["findings"]["unknowns"], {"missing_carla_frame": 1, "missing_contact_status": 1,
                                                      "missing_events": 1})
        empty["carla_contact_status"] = dict(pending_callbacks=0, dropped_callbacks=1, invalid_callbacks=0)
        doc = report(header("carla"), empty)
        self.assertTrue(doc["structurally_usable"])
        self.assertEqual(doc["events"]["contact_evidence"], "known_callback_loss")
