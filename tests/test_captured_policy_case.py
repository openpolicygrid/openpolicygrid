import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest

from opg.captured_policy_case import make_captured_policy_case, verify_captured_policy_case
from opg.engine import ToyEngine
from opg.policy_plan import load_plan, load_scenario, plan_digest, scenario_digest
from opg.receipt import write_receipt
from opg.server import Room
from opg.trial_end import write_termination


def capture_inputs(root, *, reason="graceful_stop", staged=False):
    root.mkdir()
    trace, ticket, receipt, termination = (
        root / name for name in ("trace.jsonl", "ticket.json", "receipt.json", "termination.json")
    )
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        room = Room(ToyEngine(), stream, clock=lambda: 0., paired_start=True, strict_paired_continuity=True)
        owners = {}
        if not staged:
            actions = {"car": {"steer": 0., "throttle": .65, "brake": 0.},
                       "walker": {"dx": 0., "dy": 1., "speed": 1.4}}
            owners = {role: room.join(role, "manual") for role in actions}
            for role, joined in owners.items():
                room.ready(joined["actor"], {"action": actions[role]})
            room.advance()
            code, body = room.capture_ticket()
            assert code == 200
            ticket.write_text(json.dumps(body))
            for role, joined in owners.items():
                room.command(joined["actor"], {"tick": 2, "action": actions[role]})
            room.advance()
            if reason == "actor_left":
                room.leave(owners["car"]["actor"])
        else:
            ticket.write_text(json.dumps({"schema": "opg.capture-ticket.v1", "tick": 1,
                                          "recording_id": room.recording_id, "frame_sha256": "0" * 64}))
        room.engine.close()
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    write_receipt(trace, receipt, trace_sha256=digest, ticks=room.tick)
    write_termination(trace, termination, trace_sha256=digest, last_tick=room.tick, reason=reason)
    return (trace, ticket, receipt, termination), owners


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private safe-open operations")
class CapturedPolicyCaseTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.directory = Path(temporary.name).resolve()
        self.sources, self.actors = capture_inputs(self.directory / "capture-a")
        self.output = self.directory / "case"

    def build(self, sources=None):
        return make_captured_policy_case(*(self.sources if sources is None else sources), self.output, role="car",
                                         fixed="gap", baseline_label="before", candidate_label="after",
                                         seed=17, ticks=30)

    def test_build_verified_bindings_and_relocate_without_original_sources(self):
        case = self.build()
        self.assertEqual(case["status"], "verified_local_captured_policy_case")
        self.assertEqual(case["capture_tick"], 1)
        self.assertEqual(case["horizon_ticks"], 30)
        self.assertEqual(case["counterpart_scope"], "fresh_bundled_counterpart_not_recorded_operator_replay")
        self.assertEqual(stat.S_IMODE(self.output.stat().st_mode), 0o700)
        self.assertEqual({entry.name for entry in self.output.iterdir()},
                         {"captured-policy-case.json", *case["files"]})
        for name, digest in case["files"].items():
            self.assertEqual(stat.S_IMODE((self.output / name).stat().st_mode), 0o600)
            self.assertEqual(hashlib.sha256((self.output / name).read_bytes()).hexdigest(), digest)
        manifest = (self.output / "captured-policy-case.json").read_text()
        self.assertNotIn(str(self.directory), manifest)
        self.assertNotIn(self.actors["car"]["actor"], manifest)
        self.assertNotIn(self.actors["car"]["token"], manifest)
        self.assertNotIn("recording_id", manifest)
        scenario = load_scenario(self.output / "scenario.json")
        self.assertEqual(scenario.source_tick, 1)
        self.assertEqual(scenario.horizon_ticks, 30)
        self.assertEqual(scenario_digest(scenario), case["scenario_sha256"])
        self.assertEqual(plan_digest(load_plan(self.output / "plan.json")), case["plan_sha256"])
        self.assertEqual(load_plan(self.output / "plan.json")["fixed_opposite_policy"], "gap")
        for source in self.sources:
            source.unlink()
        moved = self.directory / "relocated"
        self.output.rename(moved)
        self.assertEqual(verify_captured_policy_case(moved), case)

    def test_swapped_ticket_receipt_and_termination_fail_closed(self):
        other, _ = capture_inputs(self.directory / "capture-b")
        for index in (1, 2, 3):
            with self.subTest(index=index):
                mutable = list(self.sources)
                mutable[index] = other[index]
                with self.assertRaises(ValueError):
                    self.build(mutable)
                self.assertFalse(self.output.exists())

    def test_interrupted_or_unstarted_source_is_refused(self):
        broken, _ = capture_inputs(self.directory / "interrupted", reason="actor_left")
        with self.assertRaisesRegex(ValueError, "graceful termination"):
            self.build(broken)
        staged, _ = capture_inputs(self.directory / "staging", staged=True)
        with self.assertRaises(ValueError):
            self.build(staged)
        self.assertFalse(self.output.exists())

    def test_recomputed_manifest_file_hash_does_not_override_derived_plan(self):
        self.build()
        target, manifest_path = (self.output / name for name in ("plan.json", "captured-policy-case.json"))
        declared = json.loads(manifest_path.read_text())
        old = json.loads(target.read_text())
        old["arms"]["baseline"] = "changed"
        target.write_text(json.dumps(old))
        with self.assertRaisesRegex(ValueError, "hashes"):
            verify_captured_policy_case(self.output)
        declared["files"][target.name] = hashlib.sha256(target.read_bytes()).hexdigest()
        manifest_path.write_text(json.dumps(declared, sort_keys=True, indent=2) + "\n")
        with self.assertRaisesRegex(ValueError, "rederived"):
            verify_captured_policy_case(self.output)

    def test_read_only_verification_checks_private_regular_exact_files(self):
        self.build()
        self.output.chmod(0o755)
        with self.assertRaisesRegex(ValueError, "owner-private"):
            verify_captured_policy_case(self.output)
        self.output.chmod(0o700)
        extra = self.output / "shared-scratch.json"
        extra.write_text("{}")
        with self.assertRaisesRegex(ValueError, "Unexpected file"):
            verify_captured_policy_case(self.output)
        extra.unlink()
        existing_source = self.output / "source-ticket.json"
        existing_source.unlink()
        existing_source.symlink_to(self.sources[1])
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            verify_captured_policy_case(self.output)

    def test_new_output_cli_and_verify_cli(self):
        command = [sys.executable, "-m", "opg.captured_policy_case", "make",
                   *(str(path) for path in (*self.sources, self.output)), "--role", "walker",
                   "--fixed", "yield", "--baseline-label", "first", "--candidate-label", "second",
                   "--seed", "8", "--ticks", "20"]

        def run(args):
            return subprocess.run(args, text=True, capture_output=True, check=False, timeout=8)

        build = run(command)
        self.assertEqual(build.returncode, 0, build.stdout + build.stderr)
        result = json.loads(build.stdout)
        self.assertEqual(result["role"], "walker")
        self.assertEqual(result["plan"]["fixed_opposite_policy"], "yield")
        self.assertNotIn(str(self.directory), build.stdout)
        repeated = run(command)
        self.assertEqual(repeated.returncode, 1)
        verified = run([sys.executable, "-m", "opg.captured_policy_case", "verify", str(self.output)])
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)
        self.assertEqual(json.loads(verified.stdout), result)


if __name__ == "__main__":
    unittest.main()
