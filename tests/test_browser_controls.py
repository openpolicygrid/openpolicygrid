"""Exercise the real page controller and room HTTP without requiring a browser."""
import json
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest import TestCase
from urllib.request import urlopen


class BrowserControlHarnessTest(TestCase):
    def test_manual_controller_harness_against_room(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js 18+ is needed for the client event harness")
        if subprocess.run([node, "-e", "process.exit(typeof fetch==='function'?0:1)"]).returncode:
            self.skipTest("Node.js with native fetch is needed for the client event harness")
        with tempfile.TemporaryDirectory() as tmp:
            trace = Path(tmp) / "room.jsonl"
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", 0))
                port = sock.getsockname()[1]
            base = f"http://127.0.0.1:{port}"
            server = subprocess.Popen(
                [sys.executable, "-m", "opg.server", "--port", str(port), "--trace", str(trace), "--decision-receipts"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                for _ in range(100):
                    try:
                        with urlopen(base, timeout=0.2):
                            break
                    except OSError:
                        time.sleep(0.02)
                else:
                    self.fail("Local development room did not start")
                run = subprocess.run(
                    [node, str(Path(__file__).with_name("browser_controls_harness.cjs")), base],
                    capture_output=True, text=True, timeout=15,
                )
                self.assertEqual(run.returncode, 0, run.stderr)
            finally:
                server.terminate()
                server.wait(timeout=5)
            rows = [json.loads(line) for line in trace.read_text().splitlines()]
            manual = [entry for row in rows[1:] for entry in row["applied"].values()
                      if entry["mode"] == "manual" and entry["source"] == "command"]
            self.assertTrue(manual)
            self.assertTrue(all("issued_observation" in x for x in manual))
            self.assertNotIn("observation_receipt", trace.read_text())
            self.assertTrue(any(x["role"] == "car" and x["action"]["throttle"] == 1
                                for x in manual))
            self.assertTrue(any(x["role"] == "walker" and x["action"]["speed"] == 1.8
                                for x in manual))
            self.assertTrue(any(x["role"] == "walker" and x["action"]["speed"] == 0
                                for x in manual))
