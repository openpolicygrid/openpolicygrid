import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from opg import crossing_policy_run as runner
from opg.crossing_policy_plan import make_crossing_policy_plan
from opg.receipt import write_receipt
from opg.trial_end import write_termination

_BRAKE = {"steer": 0, "throttle": 0, "brake": 1}
_BASELINE = {"schema": "opg.rules.v1", "role": "car", "rules": [], "fallback": _BRAKE}
_CANDIDATE = {
    **_BASELINE,
    "rules": [{"when": [{"field": "walker.y", "op": "lt", "value": -3.6}], "action": _BRAKE}],
    "fallback": {"steer": 0, "throttle": .65, "brake": 0},
}


def _json(path):
    return json.loads(path.read_text())


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@unittest.skipUnless(os.name == "posix", "requires POSIX process shutdown")
class CrossingPolicyRunTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temporary = tempfile.TemporaryDirectory()
        cls.addClassCleanup(temporary.cleanup)
        cls.root = Path(temporary.name)
        cls.plan = make_crossing_policy_plan(13, _BASELINE, _CANDIDATE)
        cls.source = cls.root / "input-plan.json"
        cls.source.write_text(json.dumps(cls.plan))
        cls.output = cls.root / "comparison"
        cls.journals = []
        record = runner._record

        def save(*args):
            value = record(*args)
            cls.journals.append(value)
            return value

        with patch.object(runner, "_record", side_effect=save):
            cls.report = runner.run_crossing_policy(cls.source, cls.output)

    def test_real_nonconstant_car_commands_and_exact_plan_artifacts(self):
        report = self.report
        self.assertEqual(report["status"], "matched_local_rule_comparison")
        self.assertGreater(report["candidate_minus_baseline_car_progress_m"], 4)
        self.assertEqual(_sha(self.output / "plan.json"), report["plan_file_sha256"])
        self.assertEqual(self.plan, _json(self.output / "plan.json"))
        self.assertEqual(report["plan_sha256"], self.plan["plan_sha256"])
        identities = set()
        for arm, journal in zip(("baseline", "candidate"), self.journals):
            directory = self.output / arm
            manifest = _json(directory / "run.json")
            self.assertEqual(manifest["spec_sha256"], self.plan["variants"][arm]["spec_sha256"])
            for key, filename in (("trace_sha256", "trace.jsonl"), ("receipt_sha256", "receipt.json"),
                                  ("termination_sha256", "termination.json")):
                self.assertEqual(manifest[key], _sha(directory / filename))
            self.assertEqual(report["runs"][arm]["sha256"], _sha(directory / "run.json"))
            ids = set(journal[0].values())
            self.assertEqual(len(ids), 2)
            self.assertFalse(ids & identities)
            identities.update(ids)
            coverage = manifest["coverage"]
            self.assertGreaterEqual(coverage["fresh_command_ticks"]["car"], 81)
            self.assertGreaterEqual(coverage["fresh_command_ticks"]["walker"], 81)
            if arm == "candidate":
                self.assertGreaterEqual(coverage["car_command_changes"], 1)
            else:
                self.assertEqual(coverage["car_command_changes"], 0)

    def test_replay_rejects_altered_pose_even_with_refreshed_checksums(self):
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary) / "arm"
            shutil.copytree(self.output / "baseline", directory)
            trace = directory / "trace.jsonl"
            rows = trace.read_text().splitlines()
            row = json.loads(rows[2])
            row["actors"][0]["x"] += .1
            rows[2] = json.dumps(row)
            trace.write_text("\n".join(rows) + "\n")
            receipt, end = directory / "receipt.json", directory / "termination.json"
            receipt.unlink()
            end.unlink()
            ticks = len(rows) - 1
            write_receipt(trace, receipt, trace_sha256=_sha(trace), ticks=ticks)
            write_termination(trace, end, trace_sha256=_sha(trace), last_tick=ticks,
                              reason="graceful_stop")
            with self.assertRaisesRegex(ValueError, "positions do not match replayed"):
                runner._verified_run(directory, self.plan["case"], self.journals[0], _BASELINE)

    def test_real_interruption_has_no_published_comparison(self):
        real_client, drive = runner.LiveClient, runner._drive

        def leave_after_start(url, horizon, policy, room, interrupted):
            clients = {}

            def connect(role, **kwargs):
                clients[role] = real_client(role, **kwargs)
                return clients[role]

            with patch.object(runner, "LiveClient", side_effect=connect):
                journal = drive(url, 3, policy, room, interrupted)
            clients["walker"].release()
            return journal

        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "comparison"
            with patch.object(runner, "_drive", side_effect=leave_after_start):
                with self.assertRaisesRegex((ValueError, RuntimeError), "interrupted|exited before"):
                    runner.run_crossing_policy(self.source, output)
            self.assertEqual(_json(output / "baseline" / "termination.json")["reason"], "actor_left")
            self.assertFalse((output / "crossing-policy-run.json").exists())
            self.assertFalse((output / "baseline" / "run.json").exists())


if __name__ == "__main__":
    unittest.main()
