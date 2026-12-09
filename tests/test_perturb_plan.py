from dataclasses import asdict
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from opg.capture_resolve import resolve_capture
from opg.encounter import _digest
from opg.perturb_plan import build_perturb_plan, load_plan, resolve_perturbations
from test_capture_resolve import encode, fixture


class PerturbPlanTest(unittest.TestCase):
    def test_verified_base_and_independent_one_coordinate_edits(self):
        raw, ticket = encode(fixture())
        with patch("opg.evaluate.run") as run:
            plan = build_perturb_plan(io.BytesIO(raw), ticket, seed=5, ticks=17,
                                      offsets=[("walker.y", 25), ("car.x", -50)])
            base, variants = resolve_perturbations(io.BytesIO(raw), ticket, plan)
            run.assert_not_called()
        self.assertEqual(plan["baseline_scenario_sha256"], resolve_capture(
            io.BytesIO(raw), ticket, seed=5, ticks=17)["scenario_sha256"])
        self.assertEqual(base.source_tick, ticket["tick"])
        for (meta, scenario), role, key in zip(variants, ("walker", "car"), ("y", "x")):
            frames = {r: asdict(getattr(base, r)) for r in ("car", "walker")}
            frames[role][key] += meta["delta_cm"] / 100
            self.assertEqual(scenario.manifest()["initial"], frames)
            self.assertEqual(meta["scenario_sha256"], _digest(scenario.manifest()))
            self.assertEqual(scenario.horizon_ticks, 17)
            self.assertIsNone(scenario.source_tick)
        self.assertNotIn(ticket["recording_id"], json.dumps(plan))

    def test_invalid_and_mismatched_inputs(self):
        raw, ticket = encode(fixture())
        for bad in ([("walker.y", 0)], [("walker.y", True)], [("car.y", 51)],
                    [("car.speed", 1)], [("car.x", -1)] * 2,
                    [("walker.y", x) for x in range(1, 10)]):
            with self.assertRaises(ValueError):
                build_perturb_plan(io.BytesIO(raw), ticket, offsets=bad)
        plan = build_perturb_plan(io.BytesIO(raw), ticket, offsets=[("car.x", -1)])
        with self.assertRaises(ValueError):
            resolve_perturbations(io.BytesIO(raw.replace(b'"tick": 3', b'"tick":  3')), ticket, plan)
        plan["variants"][0]["scenario_sha256"] = "0" * 64
        with self.assertRaises(ValueError):
            resolve_perturbations(io.BytesIO(raw), ticket, plan)
        with self.assertRaises(ValueError):
            load_plan(io.BytesIO(b'{"schema":"x","schema":"x"}'))

    def test_cli_and_geometry_no_clipping(self):
        records = fixture()
        walker = next(a for a in records[2]["actors"] if a["role"] == "walker")
        walker["y"] = 4.9
        raw, ticket = encode(records)
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "trace").write_bytes(raw)
            (root / "ticket").write_text(json.dumps(ticket))
            args = [sys.executable, "-m", "opg.perturb_plan", str(root / "trace"), str(root / "ticket")]
            good = subprocess.check_output(args + ["--offset", "walker.y=-25"])
            self.assertEqual(load_plan(io.BytesIO(good))["source_tick"], 2)
            failed = subprocess.run(args + ["--offset", "walker.y=25"], capture_output=True)
            self.assertNotEqual(failed.returncode, 0)
            self.assertEqual(failed.stdout, b"")
