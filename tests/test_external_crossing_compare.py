import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from opg.crossing_policy_run import _expected_obs
from opg.engine import ToyEngine
from opg.external_crossing_arm import _verified_arm
from opg.external_crossing_compare import compare_external_crossing
from opg.external_crossing_plan import make_external_crossing_plan
from opg.receipt import write_receipt
from opg.server import Room, validate
from opg.trial_end import write_termination


def _save(path, data):
    path.write_text(json.dumps(data, sort_keys=True) + "\n")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _get(path):
    return json.loads(path.read_text())


def _bindings(directory, ticks, reason="graceful_stop"):
    trace, receipt, end = (directory / name for name in ("trace.jsonl", "receipt.json", "termination.json"))
    receipt.unlink(missing_ok=True)
    end.unlink(missing_ok=True)
    digest = _sha(trace)
    write_receipt(trace, receipt, trace_sha256=digest, ticks=ticks)
    write_termination(trace, end, trace_sha256=digest, last_tick=ticks, reason=reason)
    return {"trace_sha256": digest, "receipt_sha256": _sha(receipt), "termination_sha256": _sha(end),
            "termination_reason": reason, "recorded_ticks": ticks}


def _arm_fixture(directory, plan, arm):
    """Generate real kinematic Room frames with real receipt objects, without wall delay."""
    directory.mkdir()
    plan_file, config, trace = (directory / name for name in ("plan.json", "live-start.json", "trace.jsonl"))
    case = plan["case"]
    _save(plan_file, plan)
    _save(config, case["live_start"])
    engine = ToyEngine(live_start=case["live_start"])
    journal = {role: {} for role in ("car", "walker")}
    with trace.open("x", encoding="utf-8", newline="\n") as stream:
        room = Room(engine, stream, clock=lambda: 0., paired_start=True,
                    strict_paired_continuity=True, decision_receipts=True)
        ids = {role: room.join(role, "policy")["actor"] for role in journal}
        for tick in range(1, case["horizon_ticks"] + 1):
            for role, ident in ids.items():
                observation = _expected_obs(engine, role, tick - 1)
                if role == plan["counterpart"]["role"]:
                    action = plan["counterpart"]["action"]
                elif role == "car":
                    move = arm == "candidate" and tick >= 10
                    action = {"steer": 0, "throttle": .65 if move else 0, "brake": 0 if move else 1}
                else:
                    move = arm == "candidate" and tick >= 10
                    action = {"dx": 0, "dy": 1, "speed": 1.4 if move else 0}
                journal[role][tick] = observation, validate(role, action)
                if tick == 1:
                    room.ready(ident, {"action": action})
                else:
                    receipt = room.actors[ident]["observation_receipts"].issue(observation)
                    room.command(ident, {"action": action, "tick": tick, "source_observation_tick": tick - 1,
                                         "observation_receipt": receipt})
            room.advance()
    engine.close()
    _bindings(directory, room.tick)
    verified = _verified_arm(directory, plan, (ids, journal))
    _save(directory / "external-crossing-arm.json", {
        "schema": "opg.external-crossing-arm.v1", "status": "verified_local_external_crossing_arm",
        "arm": arm, "declared_label": plan["variants"][arm], "role": plan["role"], "seed": case["seed"],
        "horizon_ticks": case["horizon_ticks"], "plan_sha256": plan["plan_sha256"],
        "plan_file_sha256": _sha(plan_file), "live_start_sha256": case["live_start_sha256"],
        "live_start_file_sha256": _sha(config), "counterpart": plan["counterpart"],
        "wire_schema": plan["wire_schema"], "action_evidence": plan["action_evidence"],
        "controller_identity": "declared_label_not_authenticated",
        "scope": "scripted kinematic simulation; not human or real-world safety evidence", **verified,
    })


@unittest.skipUnless(os.name == "posix", "requires POSIX safe-open semantics")
class ExternalCrossingCompareTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.directory = Path(temp.name).resolve()
        self.plan_path = self.directory / "input-plan.json"
        self.baseline, self.candidate = self.directory / "baseline", self.directory / "candidate"

    def fixture(self, role="car"):
        plan = make_external_crossing_plan(13, role, "dry", "reactive")
        _save(self.plan_path, plan)
        _arm_fixture(self.baseline, plan, "baseline")
        _arm_fixture(self.candidate, plan, "candidate")
        return plan

    def compare(self):
        return compare_external_crossing(self.plan_path, self.baseline, self.candidate)

    def _edit_candidate(self, tick, change):
        artifact = self.candidate / "external-crossing-arm.json"
        report = _get(artifact)
        trace = self.candidate / "trace.jsonl"
        records = [json.loads(line) for line in trace.read_text().splitlines()]
        change(records[tick])
        trace.write_text("".join(json.dumps(record) + "\n" for record in records))
        _save(artifact, {**report, **_bindings(self.candidate, len(records) - 1)})

    def test_matched_comparison_uses_replayed_metrics_and_cli_is_read_only(self):
        plan = self.fixture()
        files = [path for arm in (self.baseline, self.candidate) for path in arm.iterdir()]
        before = {path: (path.stat().st_mtime_ns, _sha(path)) for path in files}
        result = self.compare()
        self.assertEqual(result["status"], "verified_local_external_crossing_comparison")
        self.assertEqual(result["controller_identity"], "declared_label_not_authenticated")
        self.assertIn("not_independent_runtime_journal", result["evidence_scope"])
        self.assertEqual(result["plan_sha256"], plan["plan_sha256"])
        self.assertGreater(result["candidate_minus_baseline"]["car_progress_m"], 10)
        self.assertLess(result["candidate_minus_baseline"]["min_center_distance_m"], 0)
        self.assertEqual(result["candidate_minus_baseline"]["walker_progress_m"], 0)
        self.assertEqual(result["candidate_minus_baseline"]["external_action_changes"], 1)
        completed = subprocess.run(
            [sys.executable, "-m", "opg.external_crossing_compare", str(self.plan_path),
             str(self.baseline), str(self.candidate)], capture_output=True, check=False, text=True, timeout=5,
        )
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertEqual(json.loads(completed.stdout), result)
        self.assertNotIn(str(self.directory), completed.stdout)
        self.assertEqual({path: (path.stat().st_mtime_ns, _sha(path)) for path in files}, before)

    def test_walker_external_role_is_supported(self):
        self.fixture("walker")
        result = self.compare()
        self.assertGreater(result["candidate_minus_baseline"]["walker_progress_m"], 4)
        self.assertEqual(result["candidate_minus_baseline"]["car_progress_m"], 0)

    def test_bad_plan_swapped_arms_same_directory_and_duplicate_trace_are_refused(self):
        plan = self.fixture()
        _save(self.plan_path, make_external_crossing_plan(14, "car", "dry", "reactive"))
        with self.assertRaisesRegex(ValueError, "frozen plan"):
            self.compare()
        _save(self.plan_path, make_external_crossing_plan(13, "walker", "dry", "reactive"))
        with self.assertRaisesRegex(ValueError, "frozen plan"):
            self.compare()
        _save(self.plan_path, plan)
        with self.assertRaisesRegex(ValueError, "arm report"):
            compare_external_crossing(self.plan_path, self.candidate, self.baseline)
        with self.assertRaisesRegex(ValueError, "distinct arm directories"):
            compare_external_crossing(self.plan_path, self.baseline, self.baseline)
        shutil.rmtree(self.candidate)
        shutil.copytree(self.baseline, self.candidate)
        with self.assertRaisesRegex(ValueError, "distinct trace bytes"):
            self.compare()

    def test_tainted_report_and_artifact_hashes_are_refused(self):
        self.fixture()
        name = self.candidate / "external-crossing-arm.json"
        report = _get(name)
        for patch in ({"metrics": {**report["metrics"], "car_progress_m": 900.}},
                      {"external_action_changes": 10}, {"receipt_sha256": "0" * 64},
                      {"path": "/unopened/path"}, {"seed": 42}, {"role": "walker"}):
            with self.subTest(patch=patch):
                _save(name, {**report, **patch})
                with self.assertRaisesRegex(ValueError, "arm report"):
                    self.compare()

    def test_changing_scoped_observation_even_with_fresh_binding_is_refused(self):
        self.fixture()

        def change(row):
            applied = next(iter(row["applied"].values()))
            applied["issued_observation"]["ego"]["x"] += 1.

        self._edit_candidate(30, change)
        with self.assertRaisesRegex(ValueError, "fresh scoped observation"):
            self.compare()

    def test_holds_and_counterpart_changes_are_refused_even_with_recomputed_hashes(self):
        self.fixture()

        def change(row):
            entry = next(iter(row["applied"].values()))
            entry["source"] = "hold"
            for key in ("accepted_after_tick", "source_observation_tick", "issued_observation", "enqueue_to_apply_ms"):
                entry.pop(key, None)

        self._edit_candidate(30, change)
        with self.assertRaises(ValueError):
            self.compare()
        shutil.rmtree(self.candidate)
        _arm_fixture(self.candidate, _get(self.plan_path), "candidate")

        def wrong_counterpart(row):
            entry = next(value for value in row["applied"].values() if value["role"] == "walker")
            entry["action"]["speed"] = 1.1

        self._edit_candidate(30, wrong_counterpart)
        with self.assertRaisesRegex(ValueError, "Counterpart action"):
            self.compare()

    def test_interruption_and_unsafe_files_are_refused(self):
        self.fixture()
        report = self.candidate / "external-crossing-arm.json"
        _save(report, {**_get(report), **_bindings(self.candidate, 90, reason="actor_left")})
        with self.assertRaisesRegex(ValueError, "interrupted"):
            self.compare()
        path = self.candidate / "trace.jsonl"
        path.unlink()
        path.symlink_to(self.baseline / "trace.jsonl")
        with self.assertRaisesRegex(ValueError, "Unsafe"):
            self.compare()


if __name__ == "__main__":
    unittest.main()
