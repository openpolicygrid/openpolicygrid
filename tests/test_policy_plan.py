import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from opg.policy_plan import ARM_SCHEMA, build_plan, plan_digest
from opg.scenario import Scenario


@unittest.skipUnless(sys.platform != "win32", "requires POSIX pipes")
class PolicyPlanTest(unittest.TestCase):
    def test_plan_cli_and_complete_arm(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scenario = Scenario.seeded(seed=13, horizon_ticks=3)
            source, plan_path, result = (root / name for name in
                                         ("scenario.json", "plan.json", "result.json"))
            source.write_text(json.dumps(scenario.manifest()))
            plan_cmd = [sys.executable, "-m", "opg.policy_plan", "walker", str(source),
                        "--fixed", "stopped", "--baseline-label", "starter",
                        "--candidate-label", "new-controller"]
            plan = json.loads(subprocess.check_output(plan_cmd, text=True, timeout=5))
            self.assertEqual(plan, build_plan("walker", scenario, fixed="stopped",
                                               baseline_label="starter",
                                               candidate_label="new-controller"))
            plan_path.write_text(json.dumps(plan))
            offline = [sys.executable, "-m", "opg.policy_offline", "walker",
                       str(source), str(result), "--plan", str(plan_path), "--arm", "candidate"]
            with subprocess.Popen(offline, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True) as child:
                for _ in range(3):
                    request = json.loads(child.stdout.readline())
                    reply = {k: request[k] for k in ("schema", "request_id", "tick", "role")}
                    child.stdin.write(json.dumps(dict(reply, type="action", action=None)) + "\n")
                    child.stdin.flush()
                self.assertEqual(child.wait(timeout=5), 0, child.stderr.read())
                self.assertEqual(child.stdout.read(), "")
            arm = json.loads(result.read_text())
            self.assertEqual(arm["schema"], ARM_SCHEMA)
            self.assertEqual(arm["plan_sha256"], plan_digest(plan))
            self.assertEqual(arm["arm"], "candidate")
            self.assertEqual(arm["label"], "new-controller")
            self.assertEqual(arm["steps"], 3)
            self.assertEqual(arm["result"]["external_identity"], "not_verified")
            result.unlink()
            for extra in (["--fixed", "yield"], ["--reply-timeout", ".05"]):
                # Wrong fixed peer fails before any exchange; EOF fails without a receipt.
                stopped = subprocess.run(offline + extra, input="", capture_output=True,
                                         text=True, timeout=5)
                self.assertEqual(stopped.returncode, 2)
                self.assertFalse(result.exists())
                if extra[0] == "--fixed":
                    self.assertEqual(stopped.stdout, "")
            source.write_text(json.dumps(Scenario.seeded(seed=14, horizon_ticks=3).manifest()))
            mismatch = subprocess.run(offline, input="", capture_output=True, text=True, timeout=5)
            self.assertEqual((mismatch.returncode, mismatch.stdout), (2, ""))
            self.assertFalse(result.exists())

    def test_refuses_duplicate_or_unbounded_labels(self):
        scenario = Scenario.seeded()
        for label in ("same", "é", "a" * 49, "with space"):
            with self.subTest(label=label), self.assertRaises(ValueError):
                build_plan("walker", scenario, fixed="yield",
                           baseline_label="same", candidate_label=label)


if __name__ == "__main__":
    unittest.main()
