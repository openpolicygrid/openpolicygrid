import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.encounter import evaluate_encounter
from opg.encounter_catalog import catalog_encounters
from opg.engine import ROAD
from opg.scenario import BACKEND, STEP_SECONDS


def frame(tick, car_x, *, walker_id="secret_walker_alpha", commanded=()):
    actors = [
        {"id": "secret_car_id", "role": "car", "x": car_x, "y": 0, "yaw": 0, "speed": 0},
        {"id": walker_id, "role": "walker", "x": 0, "y": 0, "yaw": 0, "speed": 0},
    ]
    return {
        "tick": tick, "road": ROAD, "backend": BACKEND, "actors": actors,
        "applied": {a["id"]: {
            "role": a["role"], "source": "command" if a["role"] in commanded else "hold",
        } for a in actors},
    }


def trace(*frames, backend=BACKEND):
    header = {"type": "manifest", "schema": 1, "step_seconds": STEP_SECONDS,
              "road": ROAD, "backend": backend}
    return b"".join((json.dumps(row) + "\n").encode() for row in (header, *frames))


class CatalogTest(unittest.TestCase):
    def test_bounded_ranking_ties_hashes_and_explicit_encounter_handoff(self):
        raw = trace(
            frame(1, -6, commanded=("car",)), frame(2, -5, commanded=("walker",)),
            frame(3, -1, commanded=("car", "walker")), frame(4, -1), frame(5, 12),
            frame(6, -2),
        )
        result = catalog_encounters(io.BytesIO(raw), seed=4, ticks=40, limit=2)
        self.assertEqual(result["inspected_frames"], 6)
        self.assertEqual(result["eligible_frames"], 4)
        self.assertEqual([c["tick"] for c in result["candidates"]], [3, 4])
        self.assertEqual(result["trace_sha256"], hashlib.sha256(raw).hexdigest())
        self.assertNotIn("secret_", json.dumps(result))
        first, second = result["candidates"]
        self.assertEqual(first["command_roles_this_tick"], ["car", "walker"])
        self.assertEqual(second["command_roles_this_tick"], [])
        self.assertEqual(first["in_crosswalk_rectangle"], {"car": True, "walker": True})
        self.assertEqual(first["center_distance_m"], 1)
        self.assertEqual(first["first_applied_command_ticks"], {"car": 1, "walker": 2})
        for entry in result["candidates"]:
            explicit = evaluate_encounter(io.BytesIO(raw), tick=entry["tick"], seed=4, ticks=40)
            self.assertEqual(explicit["scenario_sha256"], entry["scenario_sha256"])
            self.assertEqual(explicit["source"]["trace_sha256"], result["trace_sha256"])

    def test_pair_change_and_hold_do_not_count_as_fresh_commands(self):
        raw = trace(
            frame(1, -4, commanded=("car",)),
            frame(2, -1, walker_id="secret_replacement", commanded=("walker",)),
            frame(3, -3, walker_id="secret_replacement"),
            frame(4, -2, walker_id="secret_replacement", commanded=("car",)),
        )
        result = catalog_encounters(io.BytesIO(raw))
        self.assertEqual(result["eligible_frames"], 1)
        self.assertEqual(result["candidates"][0]["first_applied_command_ticks"],
                         {"car": 4, "walker": 2})

    def test_empty_and_invalid_inputs(self):
        no_pair = trace(frame(1, -1, commanded=("car",)))
        self.assertEqual(catalog_encounters(io.BytesIO(no_pair))["candidates"], [])
        for limit in (True, 0, 101):
            with self.subTest(limit=limit), self.assertRaisesRegex(ValueError, "limit"):
                catalog_encounters(io.BytesIO(no_pair), limit=limit)
        with self.assertRaisesRegex(ValueError, "strictly increasing"):
            catalog_encounters(io.BytesIO(trace(frame(1, -1), frame(1, -1))))
        with self.assertRaisesRegex(ValueError, "kinematic"):
            catalog_encounters(io.BytesIO(trace(backend="carla")))
        with self.assertRaisesRegex(ValueError, "Trace line 3"):
            catalog_encounters(io.BytesIO(no_pair + b"broken\n"))

    def test_cli_is_deterministic(self):
        raw = trace(frame(3, -1, commanded=("car", "walker")))
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "trace.jsonl"
            file.write_bytes(raw)
            cmd = [sys.executable, "-m", "opg.encounter_catalog", str(file)]
            first = subprocess.check_output(cmd)
            self.assertEqual(first, subprocess.check_output(cmd))
            self.assertEqual(json.loads(first)["candidates"][0]["tick"], 3)


if __name__ == "__main__":
    unittest.main()
