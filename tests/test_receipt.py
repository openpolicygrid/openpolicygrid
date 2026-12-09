import contextlib
import hashlib
import json
import os
from pathlib import Path
import queue
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from urllib.request import Request, urlopen

from opg.receipt import ReceiptError, verify_receipt


FAULT_ENTRY = """
import os
from pathlib import Path
import sys
from opg import engine, server

fault = sys.argv.pop(1)

class FaultEngine(engine.ToyEngine):
    def step(self, actions, dt):
        if fault == "tick" and actions:
            raise OSError("injected tick failure")
        return super().step(actions, dt)

    def close(self):
        receipt = Path(os.environ["OPG_TEST_RECEIPT"])
        if receipt.exists():
            raise AssertionError("receipt was already visible during engine cleanup")
        if fault == "engine-close":
            raise OSError("injected engine close failure")
        if fault == "modify-trace":
            trace = Path(os.environ["OPG_TEST_TRACE"])
            trace.write_bytes(trace.read_bytes().replace(b'"overruns": 0', b'"overruns": 1', 1))
        if fault == "occupy-destination":
            receipt.write_text("existing file")

class FaultStream:
    def __init__(self, *args, **kwargs):
        self.stream = open(*args, **kwargs)

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.stream.close()
        raise OSError("injected trace close failure")

    def __getattr__(self, name):
        return getattr(self.stream, name)

if fault == "trace-close":
    server.open = FaultStream
engine.ToyEngine = FaultEngine
server.main()
"""


@unittest.skipUnless(os.name == "posix", "POSIX SIGTERM required")
class ReceiptTest(unittest.TestCase):
    @contextlib.contextmanager
    def launch(self, *, fault=None):
        with tempfile.TemporaryDirectory() as temp:
            trace = Path(temp) / "trace-private-path.jsonl"
            receipt = Path(temp) / "receipt-private-path.json"
            command = [sys.executable, "-m", "opg.server"]
            if fault is not None:
                command = [sys.executable, "-c", FAULT_ENTRY, fault]
            with subprocess.Popen(
                command + ["--port", "0", "--trace", str(trace), "--receipt", str(receipt)],
                env=dict(os.environ, OPG_TEST_TRACE=str(trace), OPG_TEST_RECEIPT=str(receipt)),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            ) as proc:
                lines = queue.Queue()
                threading.Thread(target=lambda: lines.put(proc.stdout.readline()), daemon=True).start()
                try:
                    try:
                        announcement = lines.get(timeout=5)
                    except queue.Empty:
                        self.fail("Server did not announce its listening socket")
                    self.assertIn("http://127.0.0.1:", announcement)
                    base = announcement.rstrip().split()[-1].rstrip("/")
                    deadline = time.monotonic() + 3
                    while self.request(base, "/world")["tick"] < 1:
                        if time.monotonic() >= deadline:
                            self.fail("Room never produced its first frame")
                        time.sleep(.01)
                    self.assertFalse(receipt.exists(), "Receipt appeared before shutdown")
                    yield proc, base, trace, receipt
                finally:
                    if proc.poll() is None:
                        proc.kill()
                    proc.wait(timeout=5)

    def request(self, base, route, body=None):
        data = None if body is None else json.dumps(body).encode()
        with urlopen(Request(base + route, data=data), timeout=3) as response:
            return json.load(response)

    def stop(self, proc):
        proc.send_signal(signal.SIGTERM)
        code = proc.wait(timeout=5)
        return code, proc.stderr.read()

    def cli_report(self, trace, receipt):
        proc = subprocess.run(
            [sys.executable, "-m", "opg.receipt", str(trace), str(receipt)],
            capture_output=True, text=True, timeout=5,
        )
        self.assertEqual(proc.stderr, "")
        self.assertNotIn(str(trace), proc.stdout)
        self.assertNotIn(str(receipt), proc.stdout)
        return proc.returncode, json.loads(proc.stdout)

    def test_real_server_graceful_receipt_exact_bytes_and_ticks(self):
        with self.launch() as (proc, base, trace, receipt):
            actor = self.request(base, "/join", {"role": "car", "mode": "manual"})
            code, stderr = self.stop(proc)
            self.assertEqual(code, 0, stderr)
            raw = trace.read_bytes()
            expected = {
                "receipt_schema": 1, "kind": "opg_room_clean_stop",
                "trace_sha256": hashlib.sha256(raw).hexdigest(),
                "ticks": len(raw.splitlines()) - 1,
            }
            self.assertEqual(json.loads(receipt.read_text()), expected)
            self.assertGreater(expected["ticks"], 0)
            for path in (trace, receipt):
                self.assertNotIn(actor["token"].encode(), path.read_bytes())
            code, report = self.cli_report(trace, receipt)
            self.assertEqual(code, 0)
            self.assertEqual(report["status"], "matches_local_clean_stop")
            self.assertEqual(report["recording_completeness"], "unverified")
            self.assertEqual(report["sensor_completeness"], "unverified")
            self.assertEqual(report["receipt_authenticity"], "unverified_unsigned")

    def test_changes_and_count_mismatch_are_detected_independently(self):
        with self.launch() as (proc, _, trace, receipt):
            code, stderr = self.stop(proc)
            self.assertEqual(code, 0, stderr)
            raw = trace.read_bytes()
            modified = raw.replace(b'"overruns": 0', b'"overruns": 1', 1)
            self.assertNotEqual(raw, modified)
            trace.write_bytes(modified)
            code, report = self.cli_report(trace, receipt)
            self.assertEqual(code, 1)
            self.assertFalse(report["sha256_matches"])
            self.assertTrue(report["ticks_match"])
            trace.write_bytes(raw)
            sidecar = json.loads(receipt.read_text())
            sidecar["ticks"] += 1
            receipt.write_text(json.dumps(sidecar))
            code, report = self.cli_report(trace, receipt)
            self.assertEqual(code, 1)
            self.assertTrue(report["sha256_matches"])
            self.assertFalse(report["ticks_match"])

    def test_truncated_and_legacy_without_receipt_are_not_verified(self):
        with self.launch() as (proc, _, trace, receipt):
            code, stderr = self.stop(proc)
            self.assertEqual(code, 0, stderr)
            raw = trace.read_bytes()
            trace.write_bytes(raw[:-1])
            code, report = self.cli_report(trace, receipt)
            self.assertEqual(code, 2)
            self.assertEqual(report["status"], "unavailable")
            self.assertIn("incomplete record", report["error"])
            trace.write_bytes(raw)
            receipt.unlink()
            with self.assertRaisesRegex(ReceiptError, "regular receipt"):
                verify_receipt(trace, receipt)

    def test_fatal_room_never_writes_receipt(self):
        with self.launch(fault="tick") as (proc, base, trace, receipt):
            self.request(base, "/join", {"role": "walker", "mode": "policy"})
            self.assertNotEqual(proc.wait(timeout=5), 0)
            self.assertIn("injected tick failure", proc.stderr.read())
            self.assertTrue(trace.exists())
            self.assertFalse(receipt.exists())

    def test_failed_cleanup_or_tamper_during_cleanup_never_writes_receipt(self):
        for fault, diagnostic in (
            ("engine-close", "injected engine close failure"),
            ("trace-close", "injected trace close failure"),
            ("modify-trace", "Saved trace does not match the completed Room writes"),
        ):
            with self.subTest(fault=fault), self.launch(fault=fault) as (proc, _, trace, receipt):
                code, stderr = self.stop(proc)
                self.assertNotEqual(code, 0)
                self.assertIn(diagnostic, stderr)
                self.assertTrue(trace.exists())
                self.assertFalse(receipt.exists())

    def test_existing_receipt_never_overwritten_even_if_created_during_cleanup(self):
        with self.launch(fault="occupy-destination") as (proc, _, trace, receipt):
            code, stderr = self.stop(proc)
            self.assertNotEqual(code, 0)
            self.assertIn("Receipt destination already exists.", stderr)
            self.assertEqual(receipt.read_text(), "existing file")
            self.assertTrue(trace.exists())
            self.assertFalse(list(trace.parent.glob(".opg-receipt-*")))


if __name__ == "__main__":
    unittest.main()
