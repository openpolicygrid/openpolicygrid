import hashlib
import json
import os
from pathlib import Path
import stat
import tempfile
import unittest
from unittest.mock import patch

from opg import crossing_experiment as experiment
from opg.crossing_case import crossing_case


def _json(path):
    return json.loads(path.read_text())


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@unittest.skipUnless(os.name == "posix", "requires POSIX process shutdown")
class CrossingExperimentTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.output = Path(temporary.name) / "recording"
        cls.report = experiment.crossing_experiment(cls.output, seed=13)

    def test_actual_dual_room_comparison_and_exact_evidence_bindings(self):
        root, report = self.output, self.report
        self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
        self.assertEqual(report, _json(root / "crossing-experiment.json"))
        self.assertEqual(report["status"], "matched_local_scripted_comparison")
        self.assertEqual(report["seed"], 13)
        self.assertGreater(report["proceed_minus_brake_car_progress_m"], 10)
        self.assertEqual(report["live_start_file_sha256"], _sha(root / "live-start.json"))
        manifests = {}
        for variant, entry in report["runs"].items():
            run = root / variant
            self.assertEqual(entry["sha256"], _sha(root / entry["path"]))
            manifest = manifests[variant] = _json(root / entry["path"])
            self.assertEqual(manifest["trace_sha256"], _sha(run / "trace.jsonl"))
            self.assertEqual(manifest["receipt_sha256"], _sha(run / "receipt.json"))
            self.assertEqual(manifest["termination_sha256"], _sha(run / "termination.json"))
            self.assertEqual(manifest["live_start_sha256"], report["live_start_sha256"])
            self.assertEqual(manifest["scored_ticks"], report["horizon_ticks"])
            self.assertEqual(manifest["termination_reason"], "graceful_stop")
            self.assertEqual(manifest["controller_identity"], "not_authenticated_by_editable_artifacts")
            with (run / "trace.jsonl").open() as stream:
                next(stream)
                applied = json.loads(next(stream))["applied"]
            self.assertEqual(len(applied), 2)
            self.assertEqual({row["role"] for row in applied.values()}, {"car", "walker"})
            self.assertEqual({row["mode"] for row in applied.values()}, {"policy"})
            self.assertTrue(all(actor not in json.dumps(manifest) for actor in applied))
        brake, proceed = (manifests[name] for name in ("brake", "proceed"))
        self.assertEqual(brake["counterpart"]["trace_sha256"], proceed["trace_sha256"])
        self.assertEqual(proceed["counterpart"]["trace_sha256"], brake["trace_sha256"])
        self.assertEqual(brake["walker"], proceed["walker"])
        self.assertAlmostEqual(brake["metrics"]["walker_progress_m"],
                               proceed["metrics"]["walker_progress_m"], places=9)

    def test_existing_trace_rejects_wrong_seed_and_wrong_named_controller(self):
        run = self.output / "brake"
        with (run / "trace.jsonl").open() as stream:
            next(stream)
            applied = json.loads(next(stream))["applied"]
        actor_ids = {row["role"]: actor for actor, row in applied.items()}
        with self.assertRaisesRegex(ValueError, "starting poses"):
            experiment._verified_run(run, crossing_case(14), "brake", actor_ids)
        with self.assertRaisesRegex(ValueError, "declared controller"):
            experiment._verified_run(run, crossing_case(13), "proceed", actor_ids)

    def test_short_graceful_recording_never_publishes_comparison(self):
        drive = experiment._drive

        def stop_short(url, variant, horizon, room, interrupted):
            return drive(url, variant, 3, room, interrupted)

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "recording"
            with patch.object(experiment, "_drive", side_effect=stop_short):
                with self.assertRaisesRegex(ValueError, "did not reach the experiment horizon"):
                    experiment.crossing_experiment(output)
            end = _json(output / "brake" / "termination.json")
            self.assertEqual(end["reason"], "graceful_stop")
            self.assertLess(end["last_tick"], crossing_case()["horizon_ticks"])
            self.assertFalse((output / "crossing-experiment.json").exists())

    def test_real_early_departure_never_publishes_comparison(self):
        live_client, drive = experiment.LiveClient, experiment._drive

        def leave_after_start(url, variant, horizon, room, interrupted):
            clients = {}

            def connect(role, **kwargs):
                clients[role] = live_client(role, **kwargs)
                return clients[role]

            with patch.object(experiment, "LiveClient", side_effect=connect):
                ids = drive(url, variant, 3, room, interrupted)
            clients["walker"].release()
            return ids

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "recording"
            with patch.object(experiment, "_drive", side_effect=leave_after_start):
                with self.assertRaisesRegex((RuntimeError, ValueError),
                                            "exited before|was interrupted"):
                    experiment.crossing_experiment(output)
            end = _json(output / "brake" / "termination.json")
            self.assertEqual(end["reason"], "actor_left")
            self.assertFalse((output / "crossing-experiment.json").exists())
            self.assertFalse((output / "brake" / "run.json").exists())
            self.assertFalse((output / "proceed").exists())


if __name__ == "__main__":
    unittest.main()
