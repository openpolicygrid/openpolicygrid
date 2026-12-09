import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.decision_export import export_decisions
from opg.engine import ToyEngine
from opg.scenario import BACKEND, ROAD
from opg.server import Room


CAR = {"role": "car", "id": "private-car", "x": -10.0, "y": 0.0, "yaw": 0.0, "speed": 0.0}
WALK = {"role": "walker", "id": "private-walker", "x": 12.0, "y": 0.0, "yaw": 0.0, "speed": 0.0}
CAR_ACTION = {"steer": 0, "throttle": 0, "brake": 1}
WALK_ACTION = {"dx": 0, "dy": 0, "speed": 0}


def cmd(role, source="command", **extra):
    return {"role": role, "source": source, "action": (CAR_ACTION if role == "car" else WALK_ACTION),
            "token": "hidden-token", **extra}


def frame(tick, *, car=CAR, walk=WALK, car_cmd=None, walk_cmd=None):
    return {"tick": tick, "backend": BACKEND, "road": ROAD, "actors": [car, walk],
            "applied": {car["id"]: car_cmd or cmd("car", "fallback"),
                        walk["id"]: walk_cmd or cmd("walker", "fallback")}}


def trace(*frames):
    rows = [{"type": "manifest", "schema": 1, "backend": BACKEND, "step_seconds": 0.05,
             "road": ROAD, "recording_id": "hidden-recording-id"}, *frames]
    return b"".join(json.dumps(row).encode() + b"\n" for row in rows)


class DecisionExportTest(unittest.TestCase):
    def test_reconstructs_source_not_applied_pose_and_strips_ids(self):
        applied = frame(3, car={**CAR, "x": -8}, walk={**WALK, "x": 20},
                        car_cmd=cmd("car", accepted_after_tick=2, source_observation_tick=1))
        report = export_decisions(io.BytesIO(trace(frame(1), frame(2), applied)))
        self.assertEqual(report["source_tick_provenance"], "client_reported")
        self.assertEqual(report["observation_provenance"], "reconstructed_from_trace")
        self.assertEqual(len(report["rows"]), 1)
        row = report["rows"][0]
        self.assertEqual(row["applied_tick"], 3)
        self.assertEqual(row["observation"]["ego"]["x"], -10)
        self.assertEqual(row["observation"]["nearby"][0]["x"], 12)  # Exact 22 m is included.
        self.assertEqual(row["action"], CAR_ACTION)
        for secret in ("private-car", "private-walker", "hidden-token", "hidden-recording-id"):
            self.assertNotIn(secret, json.dumps(report))

    def test_counts_legacy_timing_gap_and_actor_replacement(self):
        other = {**CAR, "id": "replacement"}
        inputs = (
            frame(1, car_cmd=cmd("car", accepted_after_tick=0, source_observation_tick=0)),
            frame(2, car_cmd=cmd("car", "hold")),
            frame(3, car_cmd=cmd("car", accepted_after_tick=2)),
            frame(4, car=other, car_cmd=cmd("car", accepted_after_tick=3, source_observation_tick=1)),
            frame(5, car=other, car_cmd=cmd("car", accepted_after_tick=4, source_observation_tick=True)),
            frame(7, car=other, car_cmd=cmd("car", accepted_after_tick=6, source_observation_tick=5)),
        )
        report = export_decisions(io.BytesIO(trace(*inputs)), role="car")
        self.assertFalse(report["rows"])
        for key, count in {"no_recorded_source": 2, "hold": 1, "unreported_source": 1,
                           "actor_changed": 1, "invalid_source_or_timing": 1,
                           "fallback": 0}.items():
            self.assertEqual(report["exclusions"][key], count)

    def test_export_cap_and_outside_peer(self):
        peer = {**WALK, "x": 13}
        rows = [frame(1, walk=peer)]
        for tick in (2, 3):
            rows.append(frame(tick, walk=peer,
                              car_cmd=cmd("car", accepted_after_tick=tick - 1,
                                          source_observation_tick=1)))
        report = export_decisions(io.BytesIO(trace(*rows)), role="car", limit=1)
        self.assertEqual(report["rows"][0]["observation"]["nearby"], [])
        self.assertEqual(report["exclusions"]["row_limit"], 1)

    def test_actual_room_provenance_roundtrips(self):
        saved = io.StringIO()
        room = Room(ToyEngine(), saved, clock=lambda: 0)
        car = room.join("car", "policy")["actor"]
        room.join("walker", "manual")
        room.advance()
        room.advance()
        room.command(car, {"tick": 3, "action": CAR_ACTION, "source_observation_tick": 1})
        room.advance()
        room.advance()
        result = export_decisions(io.BytesIO(saved.getvalue().encode()), role="car")
        self.assertEqual([(r["source_observation_tick"], r["applied_tick"]) for r in result["rows"]],
                         [(1, 3)])
        self.assertEqual(result["exclusions"]["hold"], 1)

    def test_cli_emits_no_partial_json_on_bad_tail(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory, "private-name.jsonl")
            path.write_bytes(trace(frame(1)) + b'{"tick":')
            completed = subprocess.run([sys.executable, "-m", "opg.decision_export", str(path)],
                                       text=True, capture_output=True)
        self.assertEqual(completed.returncode, 2)
        self.assertEqual(completed.stdout, "")
        self.assertNotIn("private-name", completed.stderr)
