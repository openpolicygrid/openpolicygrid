import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


@unittest.skipUnless(sys.platform != "win32", "POSIX clean-stop semantics")
class PairedReferenceTest(unittest.TestCase):
    def test_live_cli_reference_and_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            dest = Path(directory) / "paired"
            command = [sys.executable, "-m", "examples.generate_paired_reference", str(dest)]
            done = subprocess.run(command, capture_output=True, text=True, timeout=30)
            self.assertEqual(done.returncode, 0, done.stderr)
            manifest = json.loads((dest / "manifest.json").read_text())
            files = {"trace.jsonl", "receipt.json", "capture-ticket.json",
                     "trial-audit.json", "capture-study.json"}
            self.assertEqual(set(manifest), {"schema", "files"})
            self.assertEqual(manifest["schema"], "opg.paired-reference.v1")
            self.assertEqual(set(manifest["files"]), files)
            self.assertEqual({p.name for p in dest.iterdir()}, files | {"manifest.json"})
            for name, expected in manifest["files"].items():
                self.assertEqual(hashlib.sha256((dest / name).read_bytes()).hexdigest(),
                                 expected)
            audit = json.loads((dest / "trial-audit.json").read_text())
            ticket = json.loads((dest / "capture-ticket.json").read_text())
            study = json.loads((dest / "capture-study.json").read_text())
            self.assertEqual(audit["first_simulation_tick"], 1)
            self.assertEqual(audit["receipt_status"], "matches_local_clean_stop")
            self.assertEqual(study["ticket"], ticket)
            self.assertEqual(study["study"]["pairs"][0]["tick"], ticket["tick"])
            repeated = subprocess.run(command, capture_output=True, text=True, timeout=10)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertEqual(json.loads((dest / "manifest.json").read_text()), manifest)
