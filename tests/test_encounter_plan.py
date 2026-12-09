import copy
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.encounter import evaluate_encounter
from opg.encounter_plan import build_encounter_plan, resolve_plan_cases, validate_plan
from opg.engine import ROAD
from opg.scenario import BACKEND, STEP_SECONDS


def make_frame(tick, *, walker_id="w", commanded=("car", "walker"), walker_y=-3):
    actors = [
        {"id": "c", "role": "car", "x": -5, "y": -1, "yaw": 0, "speed": 0},
        {"id": walker_id, "role": "walker", "x": 0, "y": walker_y, "yaw": 0, "speed": 0},
    ]
    return {
        "tick": tick, "backend": BACKEND, "road": ROAD, "actors": actors,
        "applied": {a["id"]: {"role": a["role"],
                    "source": "command" if a["role"] in commanded else "hold"} for a in actors},
    }


def make_trace(*frames):
    header = {"type": "manifest", "schema": 1, "step_seconds": STEP_SECONDS,
              "road": ROAD, "backend": BACKEND}
    return b"".join((json.dumps(obj) + "\n").encode() for obj in (header, *frames))


CONFIG = {"role": "walker", "baseline": "gap", "candidate": "walk", "fixed": "yield",
          "seed": 7, "horizon_ticks": 5}


class TestEncounterPlan(unittest.TestCase):
    def test_matches_exact_trace_and_existing_encounter(self):
        data = make_trace(make_frame(2), make_frame(4, walker_y=-2))
        with patch("opg.evaluate.compare_walkers", side_effect=AssertionError("must not run")):
            plan = build_encounter_plan(io.BytesIO(data), at=[2, 4], **CONFIG)
            cases = resolve_plan_cases(io.BytesIO(data), plan)
        self.assertEqual(plan["trace_sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual([case.source_tick for case in cases], [2, 4])
        for case in plan["cases"]:
            check = evaluate_encounter(io.BytesIO(data), tick=case["tick"], role="walker",
                                       seed=7, ticks=5)
            self.assertEqual(case["scenario_sha256"], check["scenario_sha256"])

    def test_rejects_missing_ineligible_or_reset_tick(self):
        data = make_trace(make_frame(1, commanded=("car",)),
                          make_frame(2, commanded=("walker",)),
                          make_frame(4, walker_id="w2", commanded=("walker",)),
                          make_frame(5, walker_id="w2", commanded=("car",), walker_y=12))
        for tick, pattern in [(1, "lacks"), (3, "no selected"), (4, "lacks"), (5, "cannot seed")]:
            with self.subTest(tick=tick), self.assertRaisesRegex(ValueError, pattern):
                build_encounter_plan(io.BytesIO(data), at=[tick], **CONFIG)
        self.assertEqual(build_encounter_plan(io.BytesIO(data), at=[2], **CONFIG)["cases"][0]["tick"], 2)

    def test_rejects_changed_bytes_case_hash_or_strict_shape(self):
        data = make_trace(make_frame(2))
        plan = build_encounter_plan(io.BytesIO(data), at=[2], **CONFIG)
        with self.assertRaisesRegex(ValueError, "Trace SHA-256"):
            resolve_plan_cases(io.BytesIO(data.replace(b"\n", b" \n")), plan)
        edited = copy.deepcopy(plan)
        edited["cases"][0]["scenario_sha256"] = "0" * 64
        with self.assertRaisesRegex(ValueError, "Scenario SHA-256"):
            resolve_plan_cases(io.BytesIO(data), edited)
        for updates in ({"role": "car"}, {"runner_version": "unknown"},
                        {"selection": {"method": "explicit_ticks", "ticks": [True]}},
                        {"selection": {"method": "explicit_ticks", "ticks": [2, 2]}},
                        {"seed": True}, {"unknown": 5}):
            with self.subTest(updates=updates), self.assertRaises(ValueError):
                validate_plan({**plan, **updates})

    def test_module_cli_emits_only_json_and_rejects_reversed_selection(self):
        with tempfile.TemporaryDirectory() as directory:
            file = Path(directory) / "trace.jsonl"
            file.write_bytes(make_trace(make_frame(2), make_frame(4)))
            command = [sys.executable, "-m", "opg.encounter_plan", str(file),
                       "--role", "walker", "--baseline", "gap", "--candidate", "walk",
                       "--fixed", "yield", "--at"]
            output = subprocess.check_output([*command, "2,4"])
            self.assertEqual(json.loads(output)["selection"]["ticks"], [2, 4])
            result = subprocess.run([*command, "4,2"], capture_output=True)
            self.assertEqual(result.returncode, 2)
            self.assertEqual(result.stdout, b"")


if __name__ == "__main__":
    unittest.main()
