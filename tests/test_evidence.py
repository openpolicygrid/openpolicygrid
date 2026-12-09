import hashlib
import io
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from opg.client import LiveClient
from opg.evidence import EvidenceError, _read_again, bundle
from opg.receipt import verify_receipt
from opg.trace_audit import audit


ROOT = Path(__file__).resolve().parents[1]
ROAD = {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
PRIVATE = "private-actor-Bearer-example-never-export"
PRIVATE_PATH = "/home/example/private/codex/auth.json"
WALKER_ID = "different-private-actor"


def make_trace(*, backend="kinematic-dev", timing=True):
    header = dict(type="manifest", schema=1, backend=backend, road=ROAD, step_seconds=.05,
                  stray_path=PRIVATE_PATH, credentials=PRIVATE)
    if timing:
        header["timing_schema"] = 1
    row = dict(
        tick=1, backend=backend, road=ROAD, authorization=PRIVATE,
        actors=[
            dict(role="car", id=PRIVATE, x=-15, y=-1.8, yaw=0, speed=0,
                 irrelevant=PRIVATE_PATH),
            dict(role="walker", id=WALKER_ID, x=0, y=-6, yaw=0, speed=0),
        ],
        applied={
            PRIVATE: dict(role="car", mode="manual", source="command",
                          action={"steer": 0, "throttle": .3, "brake": 0}),
            WALKER_ID: dict(role="walker", mode="policy", source="command",
                            action={"dx": 0, "dy": 1, "speed": 1}),
        },
        events=[{"type": PRIVATE_PATH, "token": PRIVATE}],
    )
    if timing:
        row["timing"] = {"tick_interval_ms": None}
        for applied in row["applied"].values():
            applied.update(accepted_after_tick=0, enqueue_to_apply_ms=50.0)
    return b"".join(json.dumps(it).encode("utf-8") + b"\n" for it in (header, row))


def write_receipt_fixture(path, trace, **override):
    raw = trace.read_bytes()
    record = {
        "receipt_schema": 1,
        "kind": "opg_room_clean_stop",
        "trace_sha256": hashlib.sha256(raw).hexdigest(),
        "ticks": len(raw.splitlines()) - 1,
    }
    path.write_text(json.dumps(record | override, indent=3) + "  \n")


class EvidenceBundleTest(unittest.TestCase):
    def test_demo_and_cli_both_optional_sections(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            demo, output = parent / "demo", parent / "proof"
            subprocess.run([sys.executable, "-m", "opg.local_demo", str(demo)],
                           cwd=ROOT, capture_output=True, check=True, timeout=20)
            trace = demo / "trace.jsonl"
            original = trace.read_bytes()
            run = subprocess.run([
                sys.executable, "-m", "opg.evidence", str(trace), str(output),
                "--timing", "--encounter", "walker",
            ], cwd=ROOT, capture_output=True, check=True, timeout=8)
            index = json.loads(run.stdout)
            self.assertEqual(index, json.loads((output / "manifest.json").read_bytes()))
            self.assertEqual(index["trace_sha256"], hashlib.sha256(original).hexdigest())
            self.assertEqual(index["evidence_gaps"]["browser_input"], "unverified")
            self.assertEqual(index["evidence_gaps"]["physical_behavior"], "unverified")
            self.assertEqual(set(index["sections"].values()), {"included"})
            self.assertEqual({p.name for p in output.iterdir()}, {
                "manifest.json", "trace-audit.json", "timing-summary.json",
                "encounter-comparison.json",
            })
            for name, digest in index["files"].items():
                self.assertEqual(digest, hashlib.sha256((output / name).read_bytes()).hexdigest())
            comparison = json.loads((output / "encounter-comparison.json").read_bytes())
            self.assertEqual(comparison["intervention_role"], "walker")
            self.assertEqual(comparison["source"]["trace_sha256"], index["trace_sha256"])
            self.assertNotIn("scenario", comparison)
            self.assertEqual(trace.read_bytes(), original)

    def test_allowlisted_reports_do_not_copy_ids_paths_or_credentials(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace = parent / "private-filename.log"
            trace.write_bytes(make_trace())
            output = parent / "evidence"
            manifest = bundle(trace, output, include_timing=True, encounter_role="car", tick=1)
            self.assertEqual(set(manifest["sections"].values()), {"included"})
            data = b"\n".join(path.read_bytes() for path in output.iterdir())
            for secret in (PRIVATE, PRIVATE_PATH, WALKER_ID, str(trace), "by_actor"):
                self.assertNotIn(secret.encode(), data)
            self.assertNotIn(b'"baseline_car_observation"', data)
            self.assertNotIn(b'"candidate_walker_action"', data)
            self.assertNotIn(b'"steer"', data)
            self.assertNotIn(b'"yaw"', data)
            self.assertEqual(len(manifest["files"]), 3)

    def test_legacy_omissions_are_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace = parent / "legacy"
            trace.write_bytes(make_trace(timing=False))
            out = parent / "proof"
            manifest = bundle(trace, out, include_timing=True)
            self.assertEqual(manifest["sections"], {
                "timing_summary": "timing_schema_unavailable",
                "kinematic_encounter": "not_requested",
            })
            self.assertEqual({x.name for x in out.iterdir()}, {"manifest.json", "trace-audit.json"})
            self.assertEqual(manifest["command_provenance"], "partial")

    def test_partial_timing_and_carla_encounter_report_omissions(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace = parent / "source"
            header, row = (json.loads(line) for line in make_trace(backend="carla").splitlines())
            row.pop("timing")
            trace.write_text(json.dumps(header) + "\n" + json.dumps(row) + "\n")
            manifest = bundle(trace, parent / "out", include_timing=True, encounter_role="car")
            self.assertEqual(manifest["sections"], {
                "timing_summary": "timing_rows_missing_or_invalid",
                "kinematic_encounter": "kinematic_trace_required",
            })
            self.assertEqual(manifest["contact_evidence"], "completeness_unverified")

    def test_malformed_source_and_existing_output_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, out = parent / "source", parent / "out"
            trace.write_bytes(make_trace() + (PRIVATE + "\n").encode())
            run = subprocess.run([
                sys.executable, "-m", "opg.evidence", str(trace), str(out),
            ], cwd=ROOT, capture_output=True, timeout=5)
            self.assertEqual(run.returncode, 1)
            self.assertNotIn(PRIVATE.encode(), run.stdout + run.stderr)
            self.assertFalse(out.exists())
            trace.write_bytes(make_trace())
            out.mkdir()
            marker = out / "unchanged"
            marker.write_bytes(b"no overwrite")
            with self.assertRaisesRegex(EvidenceError, "Output already exists"):
                bundle(trace, out)
            self.assertEqual(marker.read_bytes(), b"no overwrite")
            self.assertEqual(list(out.iterdir()), [marker])

    def test_optional_pass_cannot_silently_use_changed_input(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, output = parent / "source", parent / "out"
            trace.write_bytes(make_trace())

            def read_then_replace_contents(stream):
                result = audit(stream)
                trace.write_bytes(make_trace(timing=False))
                return result

            with patch("opg.evidence.audit", side_effect=read_then_replace_contents):
                with self.assertRaisesRegex(EvidenceError, "Trace changed"):
                    bundle(trace, output, include_timing=True)
            self.assertFalse(output.exists())
        stream = io.BytesIO(b"first\nsecond\n")
        self.assertEqual(_read_again(stream, hashlib.sha256(stream.getvalue()).hexdigest(),
                                     lambda reader: next(reader)), b"first\n")

    @unittest.skipUnless(os.name == "posix", "graceful SIGTERM requires POSIX")
    def test_server_clean_stop_receipt_into_real_evidence_cli(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, receipt, out = (parent / item for item in ("trace", "receipt", "out"))
            announcement = parent / "server-output"
            with announcement.open("wb") as log, subprocess.Popen([
                sys.executable, "-m", "opg.server", "--port", "0",
                "--trace", str(trace), "--receipt", str(receipt),
            ], cwd=ROOT, stdout=log, stderr=subprocess.PIPE) as room:
                try:
                    deadline = time.monotonic() + 8
                    while time.monotonic() < deadline and room.poll() is None:
                        match = re.search(r"http://127\.0\.0\.1:[0-9]+",
                                          announcement.read_text())
                        if match:
                            break
                        time.sleep(.025)
                    else:
                        self.fail("Room did not announce a loopback URL")
                    with LiveClient("car", mode="manual", url=match.group(0)) as client:
                        while time.monotonic() < deadline:
                            state = client.observe()
                            if state["tick"] >= 2:
                                break
                            time.sleep(.025)
                        else:
                            self.fail("Room did not advance over real loopback")
                    self.assertFalse(receipt.exists())
                    room.send_signal(signal.SIGTERM)
                    _, stderr = room.communicate(timeout=5)
                    self.assertEqual(room.returncode, 0, stderr)
                finally:
                    if room.poll() is None:
                        room.kill()
                        room.wait(timeout=5)
            run = subprocess.run([
                sys.executable, "-m", "opg.evidence", str(trace), str(out),
                "--receipt", str(receipt), "--timing",
            ], cwd=ROOT, capture_output=True, check=True, timeout=8)
            manifest = json.loads(run.stdout)
            self.assertEqual(manifest["sections"]["clean_stop_receipt"], "included")
            proof_raw = (out / "clean-stop-verification.json").read_bytes()
            proof = json.loads(proof_raw)
            self.assertEqual(proof, verify_receipt(trace, receipt))
            self.assertEqual(proof["trace_sha256"], manifest["trace_sha256"])
            self.assertEqual(proof["ticks"], manifest["frame_rows"])
            self.assertEqual(proof["receipt_authenticity"], "unverified_unsigned")
            for key in ("recording_completeness", "sensor_completeness", "physical_behavior"):
                self.assertEqual(proof[key], "unverified")
            self.assertEqual(manifest["evidence_gaps"]["recording_complete"], "unverified")
            self.assertEqual(manifest["files"]["clean-stop-verification.json"],
                             hashlib.sha256(proof_raw).hexdigest())
            self.assertNotEqual(proof_raw, receipt.read_bytes())
            combined = run.stdout + b"".join(p.read_bytes() for p in out.iterdir())
            for private in (trace, receipt, out):
                self.assertNotIn(str(private).encode(), combined)

    def test_invalid_or_mismatched_requested_receipt_rejects_without_output(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, receipt, out = (parent / item for item in ("trace", "receipt", "out"))
            trace.write_bytes(make_trace())
            for draft, message in (
                (None, "Could not read a regular receipt"),
                ({"ticks": 2}, "does not match"),
                ({"trace_sha256": "0" * 64}, "does not match"),
                ({"credential": PRIVATE}, "Could not verify"),
            ):
                with self.subTest(draft=draft):
                    if draft is not None:
                        write_receipt_fixture(receipt, trace, **draft)
                    run = subprocess.run([
                        sys.executable, "-m", "opg.evidence", str(trace), str(out),
                        "--receipt", str(receipt),
                    ], cwd=ROOT, capture_output=True, timeout=5)
                    self.assertEqual(run.returncode, 1)
                    self.assertEqual(run.stdout, b"")
                    self.assertIn(message.encode(), run.stderr)
                    for secret in (PRIVATE, str(trace), str(receipt)):
                        self.assertNotIn(secret.encode(), run.stderr)
                    self.assertFalse(out.exists())

    def test_receipt_and_trace_changes_are_rejected_before_publication(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, receipt, out = (parent / item for item in ("trace", "receipt", "out"))
            for changing in (trace, receipt):
                with self.subTest(changing=changing.name):
                    trace.write_bytes(make_trace())
                    write_receipt_fixture(receipt, trace)

                    def change_after_match(trace_path, receipt_path):
                        match = verify_receipt(trace_path, receipt_path)
                        # Preserve exact bytes, but replace the named file.
                        replacement = parent / "replacement"
                        replacement.write_bytes(changing.read_bytes())
                        replacement.replace(changing)
                        return match

                    with patch("opg.evidence.verify_receipt", side_effect=change_after_match):
                        with self.assertRaisesRegex(EvidenceError,
                                                    changing.name.capitalize() + " changed"):
                            bundle(trace, out, receipt=receipt)
                    self.assertFalse(out.exists())

    def test_receipt_mutation_during_output_rolls_back_bundle(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            trace, receipt, out = (parent / item for item in ("trace", "receipt", "out"))
            trace.write_bytes(make_trace())
            write_receipt_fixture(receipt, trace)
            original_open = Path.open

            def mutate_when_opening_manifest(path, *args, **kwargs):
                if path == out / "manifest.json":
                    write_receipt_fixture(receipt, trace, ticks=2)
                return original_open(path, *args, **kwargs)

            with patch.object(Path, "open", mutate_when_opening_manifest):
                with self.assertRaisesRegex(EvidenceError, "Receipt changed"):
                    bundle(trace, out, receipt=receipt)
            self.assertFalse(out.exists())
