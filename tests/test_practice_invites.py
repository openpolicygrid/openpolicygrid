import json
from pathlib import Path
import re
import signal
import stat
import subprocess
import sys
import tempfile
import time
import unittest

from opg.client import LiveClient, RoomHTTPError
from opg.practice import _cleanup_invites
from opg.receipt import verify_receipt


class InvitedPracticeTests(unittest.TestCase):
    def test_cleanup_does_not_remove_a_replaced_sidecar(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".seat-invites.json"
            path.touch(mode=0o600)
            original = path.lstat()
            path.rename(path.with_suffix(".previous"))
            path.touch(mode=0o600)
            self.assertFalse(_cleanup_invites(Path(tmp), (original.st_dev, original.st_ino)))
            self.assertTrue(path.exists())

    def test_operator_uses_assigned_seat_and_secrets_are_not_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "practice"
            command = [
                sys.executable, "-m", "opg.practice", str(root),
                "--human-role", "car", "--peer-spec", "examples/walker_rule_policy.json",
                "--seconds", "5", "--require-invite",
            ]
            process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True)
            try:
                first_line = process.stdout.readline()
                guidance = process.stdout.readline()
                self.assertIn("invites.car", guidance)
                url = re.search(r"http://127\.0\.0\.1:[0-9]+/", first_line)[0]
                self.assertEqual(stat.S_IMODE(root.stat().st_mode), 0o700)
                sidecar = root / ".seat-invites.json"
                self.assertEqual(stat.S_IMODE(sidecar.stat().st_mode), 0o600)
                invites = json.loads(sidecar.read_text())["invites"]
                manual = LiveClient("car", mode="manual", url=url)
                with self.assertRaises(RoomHTTPError) as denied:
                    manual.join()
                self.assertEqual(denied.exception.status, 403)
                with self.assertRaises(RoomHTTPError) as denied:
                    manual.join(invite=invites["walker"])
                self.assertEqual(denied.exception.status, 403)
                manual.join(invite=invites["car"])
                try:
                    manual.ready({"throttle": 0.1, "steer": 0, "brake": 0})
                    deadline = time.monotonic() + 3
                    while manual.trial_status()["phase"] != "running":
                        self.assertLess(time.monotonic(), deadline)
                        manual.observe()
                        time.sleep(.025)
                finally:
                    manual.release()
                process.send_signal(signal.SIGINT)
                stdout, stderr = process.communicate(timeout=8)
                self.assertEqual(process.returncode, 0, stderr)
                self.assertFalse(sidecar.exists())
                self.assertEqual(verify_receipt(root / "trace.jsonl", root / "receipt.json")["status"],
                                 "matches_local_clean_stop")
                record = json.loads((root / "practice.json").read_text())
                self.assertEqual(record["status"], "paired_start_recorded")
                evidence_text = first_line + guidance + stdout + stderr + "".join(
                    item.read_text() for item in root.iterdir() if item.is_file()
                )
                for code in invites.values():
                    self.assertNotIn(code, evidence_text)
            finally:
                if process.poll() is None:
                    process.terminate()
                process.communicate(timeout=8)


if __name__ == "__main__":
    unittest.main()
