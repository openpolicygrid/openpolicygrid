import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

from opg.evidence_verify import verify
from opg.receipt import verify_receipt

ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(os.name == "posix", "example requires POSIX evidence verification")
class ReferenceExampleTest(unittest.TestCase):
    def run_example(self, output):
        return subprocess.run(
            [sys.executable, "-m", "examples.generate_reference", str(output)],
            cwd=ROOT, capture_output=True, text=True, timeout=25,
        )

    def test_loopback_trace_to_local_view_and_verified_evidence(self):
        with tempfile.TemporaryDirectory() as name:
            out = Path(name).resolve() / "reference"
            result = self.run_example(out)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("no browser, human input, CARLA, or safety verification", result.stdout)
            local, shared = out / "local", out / "shareable"
            self.assertEqual({p.name for p in out.iterdir()}, {"local", "shareable"})
            self.assertEqual({p.name for p in local.iterdir()},
                             {"trace.jsonl", "stop.json", "walker-comparison.html"})
            self.assertEqual({p.name for p in shared.iterdir()}, {
                "manifest.json", "trace-audit.json", "timing-summary.json",
                "encounter-comparison.json", "clean-stop-verification.json",
            })
            trace = local / "trace.jsonl"
            raw = trace.read_bytes()
            frames = [json.loads(line) for line in raw.splitlines()]
            self.assertEqual(frames[0]["backend"], "kinematic-dev")
            self.assertEqual(verify_receipt(trace, local / "stop.json")["status"],
                             "matches_local_clean_stop")
            self.assertEqual(verify(shared)["status"], "matches_manifest")

            report = json.loads((shared / "encounter-comparison.json").read_bytes())
            manifest = json.loads((shared / "manifest.json").read_bytes())
            digest = hashlib.sha256(raw).hexdigest()
            self.assertEqual(report["source"]["trace_sha256"], digest)
            self.assertEqual(manifest["trace_sha256"], digest)
            self.assertEqual(report["intervention_role"], "walker")
            self.assertEqual(report["source"]["selection"], "explicit_tick")
            tick = report["source"]["tick"]
            source = next(frame for frame in frames[1:] if frame["tick"] == tick)
            self.assertEqual({(a["role"], a["mode"]) for a in source["applied"].values()
                              if a["source"] == "command"}, {("car", "policy"), ("walker", "policy")})

            html = (local / "walker-comparison.html").read_text(encoding="utf-8")
            view = json.loads(re.search(r'<script type="application/json" id="report-data">(.*?)</script>',
                                        html, re.S)[1])
            self.assertEqual(view["scenario"]["source"]["tick"], tick)
            self.assertEqual(view["changed_role"], "walker")
            for arm in ("baseline", "candidate"):
                self.assertEqual(view[arm]["metrics"], report[f"{arm}_metrics"])
            actor_ids = [a["id"] for a in source["actors"]]
            for file in shared.iterdir():
                data = file.read_bytes()
                for ident in actor_ids:
                    self.assertNotIn(ident.encode(), data)
                self.assertNotIn(str(out).encode(), data)
                self.assertNotIn(b'"token"', data)

    def test_existing_directory_is_not_overwritten(self):
        with tempfile.TemporaryDirectory() as name:
            out = Path(name)
            keep = out / "keep"
            keep.write_text("original", encoding="utf-8")
            result = self.run_example(out)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("already exists", result.stderr)
            self.assertEqual(list(out.iterdir()), [keep])
            self.assertEqual(keep.read_text(encoding="utf-8"), "original")
