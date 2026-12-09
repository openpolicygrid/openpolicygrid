import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.policy_offline import MAX_SCENARIO_BYTES, RESULT_SCHEMA
from opg.scenario import Pose, Scenario


@unittest.skipUnless(sys.platform != "win32", "requires POSIX pipes")
class PolicyOfflineTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)
        self.scenario = self.root / "scenario.json"
        self.result = self.root / "result.json"
        # Start the other role outside the visibility radius. Future settings
        # are deliberately inaccessible to the external process.
        self.scenario.write_text(json.dumps(
            Scenario(7, Pose(-30, -1.8, 0, 0), Pose(0, -6, 0, 0), horizon_ticks=4).manifest()
        ))

    def launch(self, *options):
        return subprocess.Popen(
            [sys.executable, "-m", "opg.policy_offline", "walker",
             str(self.scenario), str(self.result), *options],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )

    def test_real_closed_loop_progress_and_abstain(self):
        with self.launch("--fixed", "stopped", "--reply-timeout", "2") as child:
            ys = []
            for tick in range(4):
                request = json.loads(child.stdout.readline())
                self.assertEqual(set(request), {"schema", "type", "role", "request_id",
                                                "tick", "ego", "nearby", "road"})
                self.assertEqual(request["tick"], tick)
                self.assertEqual(request["nearby"], [])
                self.assertEqual(set(request["ego"]), {"role", "x", "y", "yaw", "speed"})
                ys.append(request["ego"]["y"])
                response = {k: request[k] for k in ("schema", "request_id", "tick", "role")}
                action = None if tick == 1 else {"dx": 0, "dy": 1, "speed": 1}
                child.stdin.write(json.dumps(dict(response, type="action", action=action)) + "\n")
                child.stdin.flush()
            self.assertEqual(child.wait(timeout=5), 0, child.stderr.read())
            self.assertEqual(child.stdout.read(), "")
        self.assertGreater(ys[1], ys[0])
        self.assertEqual(ys[2], ys[1])
        self.assertGreater(ys[3], ys[2])
        report = json.loads(self.result.read_text())
        self.assertEqual(report["schema"], RESULT_SCHEMA)
        self.assertEqual(report["decisions"], 4)
        self.assertEqual(report["abstentions"], 1)
        self.assertEqual(report["external_identity"], "not_verified")

    def test_wrong_tick_and_deadline_never_complete(self):
        for sends_wrong_reply in (False, True):
            with self.subTest(bad_reply=sends_wrong_reply):
                with self.launch("--reply-timeout", ".25") as child:
                    request = json.loads(child.stdout.readline())
                    if sends_wrong_reply:
                        response = {k: request[k] for k in ("schema", "request_id", "role")}
                        child.stdin.write(json.dumps(dict(response, type="action", tick=1,
                                                          action=None)) + "\n")
                        child.stdin.flush()
                    self.assertEqual(child.wait(timeout=5), 2)
                    self.assertIn("no result written", child.stderr.read())
                    self.assertFalse(self.result.exists())

    def test_rejects_large_manifest_and_existing_result_before_exchange(self):
        valid = self.scenario.read_bytes()
        self.scenario.write_bytes(b" " * (MAX_SCENARIO_BYTES + 1))
        with self.launch() as child:
            out, _err = child.communicate(timeout=5)
            self.assertEqual((child.returncode, out), (2, ""))
            self.assertFalse(self.result.exists())
        self.scenario.write_bytes(valid)
        self.result.write_text("keep me")
        with self.launch() as child:
            out, _err = child.communicate(timeout=5)
            self.assertEqual((child.returncode, out), (2, ""))
        self.assertEqual(self.result.read_text(), "keep me")


if __name__ == "__main__":
    unittest.main()
