import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.capture_study import run_capture_study
from opg.engine import ToyEngine
from opg.encounter_plan import build_encounter_plan
from opg.encounter_report import load_study, render_report
from opg.encounter_study import run_encounter_study
from opg.server import FALLBACK, Room
from test_encounter_study import make_trace


def actual_study():
    raw = make_trace()
    plan = build_encounter_plan(io.BytesIO(raw), at=(2, 4), role="walker",
                                baseline="gap", candidate="walk", fixed="yield",
                                seed=7, horizon_ticks=30)
    return run_encounter_study(io.BytesIO(raw), plan)


def actual_capture():
    trace = io.StringIO()
    room = Room(ToyEngine(), trace, clock=lambda: 1.0)
    private = []
    for role in ("car", "walker"):
        lease = room.join(role, "policy")
        private.extend((lease["actor"], lease["token"]))
        room.command(lease["actor"], {"tick": 1, "action": FALLBACK[role]})
    room.advance()
    _, ticket = room.capture_ticket()
    return run_capture_study(
        io.BytesIO(trace.getvalue().encode()), ticket, role="walker",
        baseline="gap", candidate="walk", fixed="yield", ticks=60,
    ), private


class EncounterReportTest(unittest.TestCase):
    def test_render_actual_capture_wrapper_via_cli(self):
        capture, private = actual_capture()
        html = render_report(capture)
        self.assertIn("Capture ticket: recorded tick 1.", html)
        self.assertIn("not the original trace or ticket frame bytes", html)
        for value in (*private, capture["ticket"]["recording_id"],
                      capture["ticket"]["frame_sha256"], capture["trace_sha256"]):
            self.assertNotIn(value, html)
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder, "capture.json"), Path(folder, "capture.html")
            source.write_text(json.dumps(capture), encoding="utf-8")
            subprocess.run(
                [sys.executable, "-m", "opg.encounter_report", str(source), str(output)],
                check=True, capture_output=True,
            )
            self.assertEqual(output.read_text(encoding="utf-8"), html)

    def test_reject_capture_mismatches(self):
        for field in ("trace_sha256", "scenario_sha256", "plan_sha256", "tick",
                      "recording_id", "frame_sha256", "extra"):
            with self.subTest(field=field):
                capture, _ = actual_capture()
                if field in ("tick", "recording_id", "frame_sha256"):
                    capture["ticket"][field] = 2 if field == "tick" else "invalid"
                else:
                    capture[field] = "0" * 64
                with self.assertRaises(ValueError):
                    render_report(capture)

    def test_render_real_study_without_raw_fields(self):
        study = actual_study()
        study["ignored"] = '<script src="https://example.test"></script>'
        html = render_report(study)
        for content in ("Recorded tick 2", "Recorded tick 4", "counterpart reaction witness",
                        "correlated", "not physical contact", study["plan_sha256"],
                        "Candidate − baseline", "pedestrian", "gap", "walk", "yield"):
            self.assertIn(content, html)
        for content in ("<script", "https:", "car-private", "walker-private", study["plan"]["trace_sha256"]):
            self.assertNotIn(content, html)
        self.assertEqual(render_report(study), html)

    def test_distinguishes_recorded_start_from_reaction_tick(self):
        study = actual_study()
        pair = study["pairs"][0]
        pair["first_intervention_action_difference_tick"] = 7
        pair["reaction_witness"] = {"action_tick": 8, "after_walker_divergence": True,
                                    "walker_observations_differ": True}
        html = render_report(study)
        self.assertIn("Recorded tick 2", html)
        self.assertIn("Intervention first differed at rerun tick 7", html)
        self.assertIn("Car reaction witnessed at rerun tick 8", html)

    def test_fail_closed_on_different_plan_delta_and_witness(self):
        for bad in ("digest", "delta", "witness", "metric"):
            study = actual_study()
            pair = study["pairs"][0]
            if bad == "digest":
                study["plan_sha256"] = "a" * 64
            elif bad == "delta":
                pair["candidate_minus_baseline"]["dual_completion"] = 7
            elif bad == "witness":
                pair["reaction_witness"] = {"action_tick": 1, "after_walker_divergence": True,
                                            "walker_observations_differ": True}
            else:
                pair["baseline"]["car_axis_progress_fraction"] = float("inf")
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                render_report(study)
        for raw in (b'{"x":false,"x":false}', b'{"x":Infinity}', b" " * (512 * 1024 + 1)):
            with self.assertRaises(ValueError):
                load_study(io.BytesIO(raw))

    def test_cli_refuses_overwrites_and_bad_input_creates_no_output(self):
        with tempfile.TemporaryDirectory() as folder:
            source, output = Path(folder, "report.json"), Path(folder, "report.html")
            source.write_text(json.dumps(actual_study()), encoding="utf-8")
            argv = [sys.executable, "-m", "opg.encounter_report", str(source), str(output)]
            subprocess.run(argv, check=True, capture_output=True)
            first = output.read_bytes()
            self.assertNotEqual(subprocess.run(argv, capture_output=True).returncode, 0)
            self.assertEqual(output.read_bytes(), first)
            source.write_text("{}", encoding="utf-8")
            output.unlink()
            self.assertNotEqual(subprocess.run(argv, capture_output=True).returncode, 0)
            self.assertFalse(output.exists())


if __name__ == "__main__":
    unittest.main()
