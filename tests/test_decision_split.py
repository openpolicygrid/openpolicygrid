import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from opg.decision_split import build_split
from opg.issued_decision_export import EXCLUSIONS
from opg.scenario import ROAD


def sample(trace, role="car"):
    action = ({"steer": 0, "throttle": 0.25, "brake": 0} if role == "car"
              else {"dx": 0, "dy": 1, "speed": 1})
    return {"schema": "opg.issued-decision-export.v1", "backend": "kinematic-dev",
            "step_seconds": 0.05, "trace_sha256": trace * 64,
            "observation_provenance": "server_issued_scoped", "role_filter": role,
            "rows": [{"role": role, "source_observation_tick": 2, "applied_tick": 4,
                      "observation": {"tick": 2, "ego": {"role": role, "x": -2,
                                      "y": 0, "yaw": 0, "speed": 0},
                                      "nearby": [], "road": ROAD},
                      "action": action}],
            "exclusions": dict.fromkeys(EXCLUSIONS, 0)}


class DecisionSplitTest(unittest.TestCase):
    def setUp(self):
        workspace = TemporaryDirectory()
        self.addCleanup(workspace.cleanup)
        self.root = Path(workspace.name)

    def save(self, filename, payload):
        path = self.root / filename
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_stable_order_and_no_rows_or_paths(self):
        a = self.save("private-a", sample("a"))
        b = self.save("private-b", sample("b"))
        c = self.save("private-c", sample("c"))
        plan = build_split([b, a], [c])
        self.assertEqual(plan, build_split([a, b], [c]))
        self.assertEqual([item["trace_sha256"] for item in plan["partitions"]["train"]],
                         ["a" * 64, "b" * 64])
        self.assertEqual(plan["partitions"]["holdout"][0]["row_count"], 1)
        self.assertNotIn("private-", json.dumps(plan))
        self.assertNotIn('"observation":', json.dumps(plan))

    def test_refuses_duplicate_and_mismatched_role(self):
        distinct = self.save("a", sample("a"))
        copy = self.save("copy", sample("a"))
        walker = self.save("walker", sample("b", "walker"))
        with self.assertRaisesRegex(ValueError, "more than once"):
            build_split([distinct], [copy])
        with self.assertRaisesRegex(ValueError, "same role"):
            build_split([distinct], [walker])

    def test_cli_rejects_malformed_or_clipped_export(self):
        a = self.save("train", sample("a"))
        payload = sample("b")
        b = self.save("holdout", payload)
        cmd = [sys.executable, "-m", "opg.decision_split", "--train", str(a), "--holdout", str(b)]
        self.assertEqual(json.loads(subprocess.check_output(cmd))["profile"]["role"], "car")
        payload["exclusions"]["row_limit"] = 1
        self.save("holdout", payload)
        failed = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertEqual(failed.stdout, "")
        self.assertIn("uncapped", failed.stderr)
        payload["exclusions"]["row_limit"] = 0
        payload["rows"][0]["observation"]["ego"]["id"] = "PRIVATE_ACTOR"
        self.save("holdout", payload)
        failed = subprocess.run(cmd, capture_output=True, text=True)
        self.assertEqual(failed.returncode, 2)
        self.assertNotIn("PRIVATE_ACTOR", (failed.stdout + failed.stderr))


if __name__ == "__main__":
    unittest.main()
