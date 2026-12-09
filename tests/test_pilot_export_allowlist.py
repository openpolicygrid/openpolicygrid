"""T14 executable specification: pilot consent, export allowlist, retention.

Synthetic fixtures only. No human data, no T03 outcome rollouts. The export
boundary is exercised through the actual production paths
(``make_captured_policy_handoff`` and ``preview_support``) built from a real
short synthetic strict-room trial, so code drift fails this test until the
allowlist in docs/pilot/consent-and-retention.md is deliberately re-reviewed.
The consent/retention fixture is the executable form of that document: both
seats must consent to participate before a trial starts, both must consent
to the same named sharing scope before derived data may be released, and
deletion is verified against inventoried active and backup copies.
"""
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import unittest

from opg.captured_policy_case import make_captured_policy_case
from opg.captured_policy_handoff import (
    _FILES, _LIMITS, make_captured_policy_handoff, verify_captured_policy_handoff,
)
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, build_plan, load_plan, load_scenario, plan_digest
from opg.preview_support import preview_support
from test_captured_policy_case import capture_inputs

RAW_TTL_DAYS = 30
DERIVED_TTL_DAYS = 180
BACKUP_HORIZON_DAYS = 35
SEATS = ("car", "walker")
NEUTRAL_LABELS = {"baseline-a", "candidate-b"}
FAKE_SECRET = "FAKE-SECRET-DO-NOT-EXPORT-7f3a9c"
FAKE_NAME = "Fake Participant Name"
FAKE_LABEL = "Fake-Participant-Name"
FAKE_VOICE = "fake voice transcript words"
FAKE_LOCATION = "Fake Town, Fake Region"
FAKE_ACCOUNT = "fake-account-id-12345"
FAKE_SEAT_TOKEN = "a" * 64
SEEDED_FAKES = (FAKE_SECRET, FAKE_NAME, FAKE_LABEL, FAKE_VOICE, FAKE_LOCATION,
                FAKE_ACCOUNT, FAKE_SEAT_TOKEN)
SESSION_ID = "opg-pilot-0123456789abcdef0123456789abcdef"
SESSION_ID_RE = re.compile(r"opg-pilot-[0-9a-f]{32}\Z")
DOC = Path(__file__).resolve().parent.parent / "docs" / "pilot" / "consent-and-retention.md"

METRIC_PATHS = {
    "approximate_overlap_episodes",
    "conflict_zone_center_cooccupancy_ticks",
    "dual_completion",
    "minimum_signed_point_to_car_box_clearance_m",
    "physics_contact",
    "progress.car.axis_progress_fraction",
    "progress.car.completion_time_s",
    "progress.car.goal_reached",
    "progress.car.timed_out",
    "progress.walker.axis_progress_fraction",
    "progress.walker.completion_time_s",
    "progress.walker.goal_reached",
    "progress.walker.timed_out",
}
DELTA_PATHS = {
    "abstentions",
    "approximate_overlap_episodes",
    "conflict_zone_center_cooccupancy_ticks",
    "dual_completion",
    "minimum_signed_point_to_car_box_clearance_m",
    "progress.car.axis_progress_fraction",
    "progress.car.completion_time_s",
    "progress.car.goal_reached",
    "progress.walker.axis_progress_fraction",
    "progress.walker.completion_time_s",
    "progress.walker.goal_reached",
}
CAPTURE_PATHS = {"frame_sha256", "scenario_sha256", "source_tick", "trace_sha256"}
LIMIT_PATHS = {"controller_identity", "counterpart", "inference", "privacy", "source", "verification"}
SCENARIO_PATHS = {
    "backend", "goals.car_x", "goals.walker_y", "horizon_ticks",
    "initial.car.speed", "initial.car.x", "initial.car.y", "initial.car.yaw",
    "initial.walker.speed", "initial.walker.x", "initial.walker.y", "initial.walker.yaw",
    "road.center_y", "road.crossing_half_width", "road.crossing_x", "road.half_width",
    "schema", "seed", "source.kind", "source.tick", "step_seconds",
}
PLAN_PATHS = {
    "arms.baseline", "arms.candidate", "fixed_opposite_policy", "horizon_ticks",
    "role", "runner", "scenario_sha256", "schema", "seed", "wire_schema",
}
SUMMARY_PATHS = (
    {f"capture.{p}" for p in CAPTURE_PATHS}
    | {f"limits.{p}" for p in LIMIT_PATHS}
    | {f"arms.{arm}.metrics.{p}" for arm in ("baseline", "candidate") for p in METRIC_PATHS}
    | {f"arms.{arm}.{p}" for arm in ("baseline", "candidate")
       for p in ("abstentions", "label", "steps")}
    | {f"candidate_minus_baseline.{p}" for p in DELTA_PATHS}
    | {"arm_file_sha256.baseline", "arm_file_sha256.candidate", "fixed_opposite_policy",
       "horizon_ticks", "plan_sha256", "role", "schema", "seed"}
)
MANIFEST_PATHS = (
    {f"capture.{p}" for p in CAPTURE_PATHS}
    | {f"limits.{p}" for p in LIMIT_PATHS}
    | {"arm_file_sha256.baseline", "arm_file_sha256.candidate",
       "files.comparison-summary.json", "files.plan.json", "files.scenario.json",
       "plan_sha256", "schema"}
)
SUPPORT_PATHS = {"capture", "case", "recorded_ticks", "recording", "schema", "status", "termination"}
HANDOFF_FILES = {"captured-policy-handoff.json", "comparison-summary.json", "plan.json", "scenario.json"}
RECEIPT_PATHS = {"session_id", "scope", "deletion_day", "backup_horizon_day", "status",
                 "verification", "released_copies_not_recalled",
                 "notifications[].recipient", "notifications[].day",
                 "notifications[].scope", "notifications[].method"}


def _type_name(value):
    if type(value) is bool:
        return "bool"
    if type(value) is int:
        return "int"
    if type(value) is float:
        return "float"
    if type(value) is str:
        return "str"
    if type(value) is dict:
        return "dict"
    if type(value) is list:
        return "list"
    if value is None:
        return "null"
    return type(value).__name__


def typed_leaf_paths(obj, prefix=""):
    """Map every leaf path (including empty containers) to its JSON types."""
    if type(obj) is dict:
        if not obj:
            return {prefix: {"dict"}} if prefix else {}
        out = {}
        for key in sorted(obj):
            out.update(typed_leaf_paths(obj[key], f"{prefix}.{key}" if prefix else key))
        return out
    if type(obj) is list:
        if not obj:
            return {prefix: {"list"}}
        out = {}
        for value in obj:
            for path, types in typed_leaf_paths(value, f"{prefix}[]").items():
                out.setdefault(path, set()).update(types)
        return out
    return {prefix: {_type_name(obj)}}


def _allowed_types(path):
    if "sha256" in path or path.startswith("limits.") or path.startswith("files."):
        return {"str"}
    if path in {"schema", "backend", "source.kind", "fixed_opposite_policy", "role",
                "runner", "wire_schema", "arms.baseline", "arms.candidate",
                "arms.baseline.label", "arms.candidate.label", "status", "recording",
                "termination", "capture", "case", "session_id", "scope", "verification",
                "notifications[].recipient", "notifications[].scope", "notifications[].method"}:
        return {"str"}
    if path.endswith("physics_contact"):
        return {"str"}
    if path in {"seed", "horizon_ticks", "source.tick", "capture.source_tick",
                "recorded_ticks", "deletion_day", "backup_horizon_day", "notifications[].day"}:
        return {"int"}
    if path.endswith((".steps", ".abstentions")) or path == "abstentions":
        return {"int"}
    if path.endswith(("approximate_overlap_episodes", "conflict_zone_center_cooccupancy_ticks")):
        return {"int"}
    if path == "notifications":
        return {"list"}
    if path.startswith("candidate_minus_baseline.") and path.endswith(
            ("goal_reached", "dual_completion")):
        return {"int"}  # arithmetic difference of two booleans
    if path.endswith(("goal_reached", "timed_out", "dual_completion")):
        return {"bool"}
    if path == "released_copies_not_recalled":
        return {"bool"}
    if path.endswith("completion_time_s"):
        return {"int", "float", "null"}  # null when the arm timed out
    return {"int", "float"}


def assert_typed_allowlist(test, obj, expected_paths):
    typed = typed_leaf_paths(obj)
    test.assertEqual(set(typed), expected_paths)
    for path, types in typed.items():
        test.assertTrue(types <= _allowed_types(path),
                        f"{path} has types {sorted(types)}, allowed {sorted(_allowed_types(path))}")


def _write_private(path, data):
    path.write_bytes(data)
    path.chmod(0o600)


def _write_json(path, obj):
    _write_private(path, (json.dumps(obj, sort_keys=True, indent=2) + "\n").encode())


class _ConstantWire:
    timeout = 1.

    def __init__(self, throttle):
        self.throttle = throttle

    def decide(self, _observation):
        return {"steer": 0., "throttle": self.throttle, "brake": float(not self.throttle)}


def pilot_label_gate(labels):
    """Pilot exports may use only the fixed neutral label vocabulary."""
    labels = tuple(labels)
    if len(set(labels)) != len(labels) or any(label not in NEUTRAL_LABELS for label in labels):
        raise ValueError("pilot export labels must use the fixed neutral vocabulary")
    return labels


def build_production_artifacts(root, *, baseline_label="baseline-a", candidate_label="candidate-b"):
    """Build actual case/handoff/support artifacts from a synthetic strict trial.

    The source session directory also holds an operator-private record and a
    seat-invite sidecar seeded with fake identifying values, so the export
    scan below is exercised against artifacts that really contain them.
    """
    root.mkdir(parents=True)
    sources, actors = capture_inputs(root / "original-private")
    trace, ticket, receipt, termination = sources
    recording_id = json.loads(ticket.read_text())["recording_id"]
    operator_record = {
        "session_id": SESSION_ID,
        "participant_name": FAKE_NAME,
        "participant_label": FAKE_LABEL,
        "voice_transcript": FAKE_VOICE,
        "location": FAKE_LOCATION,
        "account_id": FAKE_ACCOUNT,
        "seat_invite_token": FAKE_SEAT_TOKEN,
        "operator_notes": f"call them back; token={FAKE_SECRET}",
        "actor_ids": {role: joined["actor"] for role, joined in actors.items()},
        "seat_tokens": {role: joined["token"] for role, joined in actors.items()},
        "recording_id": recording_id,
    }
    _write_json(root / "original-private" / "operator-private-record.json", operator_record)
    _write_json(root / "original-private" / ".seat-invites.json",
                {"schema": "opg.seat-invites.v1",
                 "invites": {"car": FAKE_SEAT_TOKEN, "walker": "b" * 64}})

    case_dir = root / "case"
    case = make_captured_policy_case(*sources, case_dir, role="car", fixed="gap",
                                     baseline_label=baseline_label,
                                     candidate_label=candidate_label, seed=7, ticks=25)
    plan = load_plan(case_dir / "plan.json")
    scenario = load_scenario(case_dir / "scenario.json")
    arm_paths = {}
    for name, throttle in (("baseline", 0.), ("candidate", 1.)):
        path = root / f"{name}.json"
        original = run_policy_offline("car", scenario, _ConstantWire(throttle), fixed="gap")
        _write_json(path, {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan), "arm": name,
                           "label": plan["arms"][name], "steps": original["decisions"],
                           "status": "complete", "result": original})
        arm_paths[name] = path
    handoff_dir = root / "handoff"
    handoff = make_captured_policy_handoff(case_dir, arm_paths["baseline"],
                                           arm_paths["candidate"], handoff_dir)

    session = root / "support-session"
    recording = session / "recording"
    recording.mkdir(parents=True, mode=0o700)
    session.chmod(0o700)
    for source, name in ((trace, "trace.jsonl"), (ticket, "capture-ticket.json"),
                         (receipt, "receipt.json"), (termination, "termination.json")):
        _write_private(recording / name, source.read_bytes())
    _write_private(recording / "operator-private-record.json",
                   (root / "original-private" / "operator-private-record.json").read_bytes())
    _write_private(recording / ".seat-invites.json",
                   (root / "original-private" / ".seat-invites.json").read_bytes())
    digest = hashlib.sha256(trace.read_bytes()).hexdigest()
    recorded_ticks = json.loads(termination.read_text())["last_tick"]
    _write_json(recording / "paired-room.json", {
        "schema": "opg.paired-room.v1", "status": "paired_start_recorded",
        "trace_sha256": digest, "frame_rows": recorded_ticks,
        "receipt_status": "matches_local_clean_stop", "stop_reason": "signal",
        "strict_paired_continuity": True, "termination_reason": "graceful_stop",
        "capture_status": "saved",
    })
    shutil.copytree(case_dir, session / "case")
    _write_json(session / "capture-policy-room.json", {
        "schema": "opg.capture-policy-room.v1", "status": "case_created",
        "recording": "recording", "case": "case",
        "recording_status": "paired_start_recorded", "capture_status": "saved",
        "trace_sha256": digest, "termination_reason": "graceful_stop",
        "capture_tick": case["capture_tick"], "plan_sha256": case["plan_sha256"],
    })
    support = preview_support(session)
    return {"root": root, "sources": sources, "actors": actors, "recording_id": recording_id,
            "case_dir": case_dir, "case": case, "handoff_dir": handoff_dir,
            "handoff": handoff, "session": session, "support": support}


def make_pilot_handoff(root, *, baseline_label, candidate_label):
    pilot_label_gate((baseline_label, candidate_label))
    return build_production_artifacts(root, baseline_label=baseline_label,
                                      candidate_label=candidate_label)


class ConsentFixture:
    """File-backed executable form of the consent/retention rules."""

    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.day = 0
        self.records = {}
        self.inventory = {}

    # -- consent records -------------------------------------------------
    def create_session(self, session_id):
        assert SESSION_ID_RE.fullmatch(session_id), "session id must be opaque"
        self.records[session_id] = {
            "session_id": session_id,
            "seats": {role: {"consent_a": False, "consent_b": False, "scope": None,
                             "revoked": False} for role in SEATS},
            "completed": False, "released": False, "release_scope": None,
            "recipients": [], "session_day": self.day,
            "raw_deadline_day": self.day + RAW_TTL_DAYS,
            "derived_deadline_day": self.day + DERIVED_TTL_DAYS,
        }
        self.inventory[session_id] = {"raw_active": None, "derived_active": None,
                                      "raw_backup": None, "derived_backup": None,
                                      "deletions": {}, "notifications": []}
        return self.records[session_id]

    def record_consent_a(self, session_id, role, yes):
        self.records[session_id]["seats"][role]["consent_a"] = bool(yes)

    def record_consent_b(self, session_id, role, yes, scope=None):
        if yes and scope is not None and (type(scope) is not str or not scope.strip()):
            raise ValueError("sharing scope must be a non-empty named scope")
        seat = self.records[session_id]["seats"][role]
        seat["consent_b"] = bool(yes)
        seat["scope"] = scope if yes else None

    # -- trial and export ------------------------------------------------
    def start_trial(self, session_id, runner):
        record = self.records[session_id]
        if any(not record["seats"][role]["consent_a"] for role in SEATS):
            return "refused_missing_consent_a"
        inv = self.inventory[session_id]
        raw_active = self.root / session_id / "recording"
        raw_active.parent.mkdir(parents=True, exist_ok=True)
        runner(raw_active)
        backup = self.root / "backups" / session_id / "raw"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(raw_active, backup)
        inv["raw_active"], inv["raw_backup"] = raw_active, backup
        record["completed"] = True
        return "trial_completed"

    def export_gate(self, session_id, requested_scope):
        record = self.records[session_id]
        if not record["completed"]:
            return "refused_trial_not_completed"
        if any(record["seats"][role]["revoked"] for role in SEATS):
            return "refused_revoked"
        if any(not record["seats"][role]["consent_a"] for role in SEATS):
            return "refused_missing_consent_a"
        if type(requested_scope) is not str or not requested_scope.strip():
            return "refused_missing_scope"
        if any(not record["seats"][role]["consent_b"] for role in SEATS):
            return "refused_no_share_consent"
        if any(record["seats"][role]["scope"] is None for role in SEATS):
            return "refused_missing_scope"
        if any(record["seats"][role]["scope"] != requested_scope for role in SEATS):
            return "refused_scope_mismatch"
        return "export_allowed"

    def build_derived(self, session_id, requested_scope, builder):
        gate = self.export_gate(session_id, requested_scope)
        if gate != "export_allowed":
            return gate
        inv = self.inventory[session_id]
        derived_active = self.root / session_id / "derived"
        builder(derived_active)
        backup = self.root / "backups" / session_id / "derived"
        backup.parent.mkdir(parents=True, exist_ok=True)
        if backup.exists():
            shutil.rmtree(backup)
        shutil.copytree(derived_active, backup)
        inv["derived_active"], inv["derived_backup"] = derived_active, backup
        return "derived_built"

    def release(self, session_id, requested_scope, recipients):
        gate = self.export_gate(session_id, requested_scope)
        if gate != "export_allowed":
            return gate
        if self.inventory[session_id]["derived_active"] is None:
            return "refused_no_derived_export"
        record = self.records[session_id]
        record["released"] = True
        record["release_scope"] = requested_scope
        record["recipients"] = list(recipients)
        return "released"

    # -- deletion --------------------------------------------------------
    def _verify_absent(self, path, markers):
        assert path is None or not Path(path).exists(), f"{path} still present"
        session_dir = Path(path).parent if path is not None else None
        if session_dir is not None and session_dir.exists():
            for item in session_dir.rglob("*"):
                assert item.name not in markers, f"{item} survived deletion"

    def delete_scope(self, session_id, scope):
        inv = self.inventory[session_id]
        if scope in inv["deletions"]:
            return self.deletion_receipt(session_id, (scope,))
        active = inv[f"{scope}_active"]
        markers = {"trace.jsonl", "capture-ticket.json"} if scope == "raw" else {
            "captured-policy-handoff.json", "derived-export.json"}
        if active is not None and Path(active).exists():
            shutil.rmtree(active)
        self._verify_absent(active, markers)
        inv["deletions"][scope] = {"deletion_day": self.day,
                                   "backup_horizon_day": self.day + BACKUP_HORIZON_DAYS}
        return self.deletion_receipt(session_id, (scope,))

    def delete(self, session_id, scopes=("raw", "derived")):
        for scope in scopes:
            self.delete_scope(session_id, scope)
        return self.deletion_receipt(session_id, scopes)

    def deletion_status(self, session_id, scopes=("raw", "derived")):
        inv = self.inventory[session_id]
        if any(inv[f"{scope}_active"] is not None and Path(inv[f"{scope}_active"]).exists()
               for scope in scopes):
            return "retained"
        if not any(scope in inv["deletions"] for scope in scopes):
            return "not_created"
        if any(inv[f"{scope}_backup"] is not None and Path(inv[f"{scope}_backup"]).exists()
               for scope in scopes):
            deletion_day = max(inv["deletions"][scope]["deletion_day"] for scope in scopes
                               if scope in inv["deletions"])
            return "active_deleted" if self.day <= deletion_day else "backup_pending"
        return "fully_expired"

    def deletion_receipt(self, session_id, scopes=("raw", "derived")):
        inv = self.inventory[session_id]
        record = self.records[session_id]
        deletions = [inv["deletions"][scope] for scope in scopes if scope in inv["deletions"]]
        receipt = {
            "session_id": session_id,
            "scope": "+".join(scopes),
            "deletion_day": max((d["deletion_day"] for d in deletions), default=self.day),
            "backup_horizon_day": max((d["backup_horizon_day"] for d in deletions), default=None),
            "status": self.deletion_status(session_id, scopes),
            "verification": "inventoried_active_and_backup_locations_scanned",
            "released_copies_not_recalled": bool(record["released"]),
            "notifications": list(inv["notifications"]),
        }
        receipts_dir = self.root / "receipts"
        receipts_dir.mkdir(parents=True, exist_ok=True)
        _write_json(receipts_dir / f"{session_id}-{receipt['scope']}.json", receipt)
        return receipt

    def withdraw(self, session_id, role):
        record = self.records[session_id]
        record["seats"][role]["revoked"] = True
        inv = self.inventory[session_id]
        if record["released"]:
            for recipient in record["recipients"]:
                note = {"recipient": recipient, "day": self.day,
                        "scope": record["release_scope"],
                        "method": "operator_notification_recorded"}
                if note not in inv["notifications"]:
                    inv["notifications"].append(note)
        return self.delete(session_id)

    def advance(self, days):
        self.day += days
        for session_id, record in self.records.items():
            if not record["completed"]:
                continue
            inv = self.inventory[session_id]
            if self.day >= record["raw_deadline_day"] and "raw" not in inv["deletions"]:
                self.delete_scope(session_id, "raw")
            if (self.day >= record["derived_deadline_day"]
                    and inv["derived_active"] is not None and "derived" not in inv["deletions"]):
                self.delete_scope(session_id, "derived")
            for scope, deletion in list(inv["deletions"].items()):
                backup = inv[f"{scope}_backup"]
                if self.day >= deletion["backup_horizon_day"] and backup is not None \
                        and Path(backup).exists():
                    shutil.rmtree(backup)
                    assert not Path(backup).exists()


def _trial_runner(path):
    return capture_inputs(path)


def _derived_builder(path):
    path.mkdir(parents=True)
    _write_private(path / "derived-export.json", b'{"derived": "synthetic"}\n')


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private artifact handling")
class ExportAllowlistTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.artifacts = build_production_artifacts(self.root / "prod")

    def test_actual_handoff_files_and_typed_allowlist(self):
        handoff_dir = self.artifacts["handoff_dir"]
        self.assertEqual(self.artifacts["handoff"]["status"], "derived_handoff_created")
        self.assertEqual(verify_captured_policy_handoff(handoff_dir)["status"],
                         "verified_derived_consistency")
        self.assertEqual(set(_FILES), HANDOFF_FILES)
        self.assertEqual({item.name for item in handoff_dir.iterdir()}, HANDOFF_FILES)
        self.assertEqual(stat.S_IMODE(handoff_dir.stat().st_mode), 0o700)
        for item in handoff_dir.iterdir():
            self.assertEqual(stat.S_IMODE(item.stat().st_mode), 0o600)
        scenario = json.loads((handoff_dir / "scenario.json").read_text())
        plan = json.loads((handoff_dir / "plan.json").read_text())
        summary = json.loads((handoff_dir / "comparison-summary.json").read_text())
        manifest = json.loads((handoff_dir / "captured-policy-handoff.json").read_text())
        assert_typed_allowlist(self, scenario, SCENARIO_PATHS)
        assert_typed_allowlist(self, plan, PLAN_PATHS)
        assert_typed_allowlist(self, summary, SUMMARY_PATHS)
        assert_typed_allowlist(self, manifest, MANIFEST_PATHS)
        self.assertEqual(set(_LIMITS), LIMIT_PATHS)
        labels = {plan["arms"]["baseline"], plan["arms"]["candidate"],
                  summary["arms"]["baseline"]["label"], summary["arms"]["candidate"]["label"]}
        self.assertEqual(labels, NEUTRAL_LABELS)

    def test_actual_support_result_typed_allowlist(self):
        support = self.artifacts["support"]
        self.assertEqual(support, {"schema": "opg.preview-support.v1", "status": "case_ready",
                                   "recording": "verified_started", "termination": "graceful_stop",
                                   "recorded_ticks": 2, "capture": "verified", "case": "verified"})
        assert_typed_allowlist(self, support, SUPPORT_PATHS)

    def test_seeded_identifiers_absent_from_actual_outputs(self):
        forbidden = list(SEEDED_FAKES) + [self.artifacts["recording_id"], str(self.root),
                                          "participant_name", "participant_label",
                                          "voice_transcript", "account_id", "seat_invite_token",
                                          "operator_notes", "actor_ids", "seat_tokens",
                                          "recording_id", "issued_observation"]
        for joined in self.artifacts["actors"].values():
            forbidden += [joined["actor"], joined["token"]]
        for item in self.artifacts["handoff_dir"].iterdir():
            for needle in forbidden:
                self.assertNotIn(needle, item.name)
                self.assertNotIn(needle.encode(), item.read_bytes(),
                                 f"{needle} leaked into {item.name}")
        support_bytes = json.dumps(self.artifacts["support"], sort_keys=True).encode()
        for needle in forbidden:
            self.assertNotIn(needle.encode(), support_bytes)
        # Guards are not vacuous: the source session really held the seeded values.
        operator_bytes = (self.root / "prod" / "original-private"
                          / "operator-private-record.json").read_bytes()
        for needle in SEEDED_FAKES:
            self.assertIn(needle.encode(), operator_bytes)
        trace_bytes = self.artifacts["sources"][0].read_bytes()
        self.assertIn(self.artifacts["actors"]["car"]["actor"].encode(), trace_bytes)
        self.assertIn(self.artifacts["recording_id"].encode(),
                      self.artifacts["sources"][1].read_bytes())

    def test_pilot_gate_rejects_label_that_production_plan_accepts(self):
        scenario = load_scenario(self.artifacts["case_dir"] / "scenario.json")
        plan = build_plan("car", scenario, fixed="gap", baseline_label=FAKE_LABEL,
                          candidate_label="candidate-b")
        self.assertIn(FAKE_LABEL, json.dumps(plan))  # production regex alone is insufficient
        with self.assertRaisesRegex(ValueError, "neutral vocabulary"):
            pilot_label_gate((FAKE_LABEL, "candidate-b"))
        blocked_root = self.root / "blocked"
        with self.assertRaisesRegex(ValueError, "neutral vocabulary"):
            make_pilot_handoff(blocked_root, baseline_label=FAKE_LABEL,
                               candidate_label="candidate-b")
        self.assertFalse((blocked_root / "handoff").exists())

    def test_typed_paths_include_empty_containers(self):
        self.assertEqual(typed_leaf_paths({"a": {}, "b": [], "c": [1, "x"], "d": None}),
                         {"a": {"dict"}, "b": {"list"}, "c[]": {"int", "str"}, "d": {"null"}})


@unittest.skipUnless(os.name == "posix", "requires POSIX owner-private artifact handling")
class ConsentDryRunTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.fx = ConsentFixture(self.root / "pilot")
        self.fx.create_session(SESSION_ID)

    def consent_both_a(self):
        for role in SEATS:
            self.fx.record_consent_a(SESSION_ID, role, True)

    def consent_both_b(self, scope="named-investigator"):
        for role in SEATS:
            self.fx.record_consent_b(SESSION_ID, role, True, scope=scope)

    def complete_trial(self):
        self.consent_both_a()
        self.assertEqual(self.fx.start_trial(SESSION_ID, _trial_runner), "trial_completed")
        termination = json.loads(
            (self.root / "pilot" / SESSION_ID / "recording" / "termination.json").read_text())
        self.assertEqual(termination["last_tick"], 2)  # real short synthetic trial

    def test_one_seat_decline_means_no_trial_and_no_data(self):
        self.fx.record_consent_a(SESSION_ID, "car", True)
        self.fx.record_consent_a(SESSION_ID, "walker", False)
        self.assertEqual(self.fx.start_trial(SESSION_ID, _trial_runner),
                         "refused_missing_consent_a")
        self.assertFalse((self.root / "pilot" / SESSION_ID).exists())
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_trial_not_completed")

    def test_a_only_real_trial_completes_but_sharing_is_denied(self):
        self.complete_trial()
        built = []
        result = self.fx.build_derived(SESSION_ID, "named-investigator",
                                       lambda path: built.append(path))
        self.assertEqual(result, "refused_no_share_consent")
        self.assertEqual(built, [])
        self.assertFalse((self.root / "pilot" / SESSION_ID / "derived").exists())
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_no_share_consent")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])

    def test_b_after_trial_from_both_seats_allows_build_and_release(self):
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"), "export_allowed")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator", _derived_builder),
                         "derived_built")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "released")
        self.assertTrue(self.fx.records[SESSION_ID]["released"])

    def test_one_seat_b_refusal_blocks_release(self):
        self.complete_trial()
        self.fx.record_consent_b(SESSION_ID, "car", True, scope="named-investigator")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_no_share_consent")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator", _derived_builder),
                         "refused_no_share_consent")

    def test_missing_and_changed_scope_refuse_until_both_reconsent(self):
        self.complete_trial()
        for role in SEATS:
            self.fx.record_consent_b(SESSION_ID, role, True, scope=None)
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_missing_scope")
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "scope-two"), "refused_scope_mismatch")
        self.assertEqual(self.fx.export_gate(SESSION_ID, None), "refused_missing_scope")
        self.consent_both_b("scope-two")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "scope-two"), "export_allowed")

    def test_withdrawal_before_release_deletes_with_stable_horizon(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", _derived_builder)
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"), "refused_revoked")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "recording").exists())
        self.assertFalse((session_dir / "derived").exists())
        self.assertEqual(receipt["status"], "active_deleted")
        self.assertEqual(receipt["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        assert_typed_allowlist(self, receipt, (RECEIPT_PATHS - {
            "notifications[].recipient", "notifications[].day",
            "notifications[].scope", "notifications[].method"}) | {"notifications"})
        self.fx.advance(1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "backup_pending")
        retry = self.fx.withdraw(SESSION_ID, "walker")  # retry must not move the horizon
        self.assertEqual(retry["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        self.assertEqual(retry["deletion_day"], 0)
        self.fx.advance(BACKUP_HORIZON_DAYS - 1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assertFalse((self.root / "pilot" / "backups" / SESSION_ID / "raw").exists())
        self.assertFalse((self.root / "pilot" / "backups" / SESSION_ID / "derived").exists())
        receipt_bytes = (self.root / "pilot" / "receipts"
                         / f"{SESSION_ID}-raw+derived.json").read_bytes()
        for needle in SEEDED_FAKES:
            self.assertNotIn(needle.encode(), receipt_bytes)

    def test_raw_ttl_deletes_raw_only_derived_kept_until_derived_deadline(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", _derived_builder)
        session_dir = self.root / "pilot" / SESSION_ID
        self.fx.advance(RAW_TTL_DAYS - 1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("raw",)), "retained")
        self.fx.advance(1)
        self.assertFalse((session_dir / "recording").exists())
        self.assertTrue((session_dir / "derived").exists())  # Consent B scope retention
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("raw",)), "active_deleted")
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("derived",)), "retained")
        self.fx.advance(DERIVED_TTL_DAYS - RAW_TTL_DAYS)
        self.assertFalse((session_dir / "derived").exists())
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("derived",)), "active_deleted")

    def test_post_release_withdrawal_deletes_operator_copies_and_notifies(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", _derived_builder)
        self.fx.release(SESSION_ID, "named-investigator", ["investigator-1", "investigator-2"])
        receipt = self.fx.withdraw(SESSION_ID, "car")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "recording").exists())
        self.assertFalse((session_dir / "derived").exists())
        self.assertTrue(receipt["released_copies_not_recalled"])
        self.assertEqual([note["recipient"] for note in receipt["notifications"]],
                         ["investigator-1", "investigator-2"])
        assert_typed_allowlist(self, receipt, RECEIPT_PATHS)
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_revoked")

    def test_consent_record_holds_opaque_per_seat_fields_only(self):
        record = self.fx.records[SESSION_ID]
        self.assertEqual(set(record), {"session_id", "seats", "completed", "released",
                                       "release_scope", "recipients", "session_day",
                                       "raw_deadline_day", "derived_deadline_day"})
        self.assertEqual(set(record["seats"]), set(SEATS))
        for seat in record["seats"].values():
            self.assertEqual(set(seat), {"consent_a", "consent_b", "scope", "revoked"})
        self.assertEqual(record["raw_deadline_day"], RAW_TTL_DAYS)
        self.assertEqual(record["derived_deadline_day"], DERIVED_TTL_DAYS)
        with self.assertRaises(AssertionError):
            self.fx.create_session("not-an-opaque-id")


class DocumentTieInTest(unittest.TestCase):
    def test_document_states_the_same_rules_and_gates(self):
        text = DOC.read_text(encoding="utf-8")
        for needle in (f"RAW_TTL_DAYS = {RAW_TTL_DAYS}", f"DERIVED_TTL_DAYS = {DERIVED_TTL_DAYS}",
                       f"BACKUP_HORIZON_DAYS = {BACKUP_HORIZON_DAYS}", "CONTACT_CHANNEL",
                       "Consent A", "Consent B", "both seats", "never published by default",
                       "opg-pilot-", "No recruitment", "/world", "Leave to spectate",
                       "baseline-a", "candidate-b", "Fake-Participant-Name",
                       "active_deleted", "backup_pending", "fully_expired",
                       "umask 077", ".seat-invites.json"):
            self.assertIn(needle, text)
        self.assertNotIn("consent record export view", text)
        for name in HANDOFF_FILES:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
