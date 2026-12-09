"""T14 executable specification: pilot consent, export allowlist, retention.

Synthetic fixtures only. No human data, no outcome rollouts. The consent /
retention fixture below is the executable form of
docs/pilot/consent-and-retention.md; the export allowlist is checked against
the real derived-handoff code (opg.captured_policy_handoff) and the real
support summary (opg.preview_support), so code drift fails this test until
the allowlist is deliberately re-reviewed.
"""
import hashlib
import json
import math
import re
import unittest
from pathlib import Path

from opg.captured_policy_handoff import _FILES, _LIMITS, _encode, _manifest, _summary
from opg.policy_plan import build_plan, scenario_digest
from opg.preview_support import _report
from opg.scenario import Pose, Scenario

RAW_TTL_DAYS = 30
BACKUP_HORIZON_DAYS = 35
FAKE_SECRET = "FAKE-SECRET-DO-NOT-EXPORT-7f3a9c"
FAKE_NAME = "Fake Participant Name"
FAKE_VOICE = "fake voice transcript words"
FAKE_LOCATION = "Fake Town, Fake Region"
FAKE_ACCOUNT = "fake-account-id-12345"
FAKE_SEAT_TOKEN = "a" * 64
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


def leaf_paths(obj, prefix=""):
    out = set()
    if isinstance(obj, dict):
        for key in sorted(obj):
            out |= leaf_paths(obj[key], f"{prefix}.{key}" if prefix else key)
    elif isinstance(obj, list):
        for value in obj:
            out |= leaf_paths(value, f"{prefix}[]")
    else:
        out.add(prefix)
    return out


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _metrics(completion_car, clearance):
    return {
        "progress": {
            "car": {"goal_reached": True, "completion_time_s": completion_car,
                    "timed_out": False, "axis_progress_fraction": 1.0},
            "walker": {"goal_reached": True, "completion_time_s": 6.0,
                       "timed_out": False, "axis_progress_fraction": 1.0},
        },
        "dual_completion": True,
        "approximate_overlap_episodes": 0,
        "minimum_signed_point_to_car_box_clearance_m": clearance,
        "conflict_zone_center_cooccupancy_ticks": 0,
        "physics_contact": "unavailable",
    }


def synthetic_bundle():
    """Real derived bundle from synthetic inputs, via the production code."""
    scenario = Scenario(7, Pose(-16.0, -1.8, 0.0, 0.0),
                        Pose(0.0, -6.0, math.pi / 2, 0.0),
                        horizon_ticks=400, source_tick=42)
    plan = build_plan("car", scenario, fixed="walk",
                      baseline_label="baseline-a", candidate_label="candidate-b")
    capture = {"source_tick": 42, "trace_sha256": _digest("synthetic-trace"),
               "frame_sha256": _digest("synthetic-frame"),
               "scenario_sha256": scenario_digest(scenario)}
    arms = {"baseline": {"label": "baseline-a", "steps": 400, "abstentions": 0,
                         "metrics": _metrics(5.0, 1.25)},
            "candidate": {"label": "candidate-b", "steps": 400, "abstentions": 1,
                          "metrics": _metrics(4.5, 1.5)}}
    arm_hashes = {"baseline": _digest("arm-a"), "candidate": _digest("arm-b")}
    summary = _summary(scenario.manifest(), plan, capture, arm_hashes, arms)
    files = {"scenario.json": _encode(scenario.manifest()), "plan.json": _encode(plan),
             "comparison-summary.json": _encode(summary)}
    manifest = _manifest(files, summary)
    files["captured-policy-handoff.json"] = _encode(manifest)
    return scenario.manifest(), plan, summary, manifest, files


def raw_synthetic_session():
    """Raw operator-side session record; identifying fields must never export."""
    return {
        "session_id": SESSION_ID,
        "participant_name": FAKE_NAME,
        "voice_transcript": FAKE_VOICE,
        "location": FAKE_LOCATION,
        "account_id": FAKE_ACCOUNT,
        "seat_invite_token": FAKE_SEAT_TOKEN,
        "operator_notes": f"call them back; token={FAKE_SECRET}",
        "trace": [{"tick": 1, "car": {"x": -15.9}, "walker": {"y": -5.9}}],
    }


class ConsentFixture:
    """Executable form of the consent/retention rules in the T14 document."""

    def __init__(self):
        self.day = 0
        self.active = {}    # session_id -> {"raw": bytes, "derived": bytes}
        self.backups = {}   # session_id -> backup expiry day
        self.records = {}   # session_id -> consent record (opaque fields only)

    def record_consent(self, session_id, consent_a, consent_b, scope=None):
        assert SESSION_ID_RE.fullmatch(session_id), "session id must be opaque"
        self.records[session_id] = {
            "session_id": session_id, "consent_a": bool(consent_a),
            "consent_b": bool(consent_b), "scope": scope if consent_b else None,
            "revoked": False, "released": False, "session_day": self.day,
            "raw_deadline_day": self.day + RAW_TTL_DAYS,
        }

    def run_trial(self, session_id):
        record = self.records[session_id]
        if not record["consent_a"]:
            return "declined_no_trial"
        self.active[session_id] = {"raw": b"synthetic-raw-trace", "derived": b"synthetic-derived"}
        return "trial_completed"

    def export_gate(self, session_id):
        record = self.records[session_id]
        if record["revoked"]:
            return "refused_revoked"
        if not record["consent_a"]:
            return "refused_no_participation_consent"
        if not record["consent_b"]:
            return "refused_no_share_consent"
        return "export_allowed"

    def release(self, session_id):
        if self.export_gate(session_id) != "export_allowed":
            return self.export_gate(session_id)
        self.records[session_id]["released"] = True
        return "released"

    def withdraw(self, session_id):
        self.records[session_id]["revoked"] = True
        return self.delete(session_id)

    def delete(self, session_id):
        existed = self.active.pop(session_id, None) is not None
        if existed or session_id in self.backups:
            self.backups[session_id] = self.day + BACKUP_HORIZON_DAYS
        return self.deletion_receipt(session_id)

    def deletion_status(self, session_id):
        if session_id in self.active:
            return "retained"
        if session_id in self.backups and self.day < self.backups[session_id]:
            return "backup_pending"
        return "fully_expired"

    def deletion_receipt(self, session_id):
        horizon = self.backups.get(session_id)
        return {"session_id": session_id, "scope": "raw+derived",
                "deletion_day": self.day, "backup_horizon_day": horizon,
                "status": self.deletion_status(session_id),
                "verification": "inventoried_locations_scanned_for_opaque_id"}

    def advance(self, days):
        self.day += days
        for session_id, record in self.records.items():
            if session_id in self.active and self.day >= record["raw_deadline_day"]:
                self.delete(session_id)
        self.backups = {sid: exp for sid, exp in self.backups.items() if self.day < exp}


class ExportAllowlistTest(unittest.TestCase):
    def test_handoff_file_set_is_exactly_the_allowlist(self):
        self.assertEqual(set(_FILES), HANDOFF_FILES)
        _, _, _, _, files = synthetic_bundle()
        self.assertEqual(set(files), HANDOFF_FILES)

    def test_derived_field_paths_match_allowlist_exactly(self):
        scenario, plan, summary, manifest, _ = synthetic_bundle()
        self.assertEqual(leaf_paths(scenario), SCENARIO_PATHS)
        self.assertEqual(leaf_paths(plan), PLAN_PATHS)
        self.assertEqual(leaf_paths(summary), SUMMARY_PATHS)
        self.assertEqual(leaf_paths(manifest), MANIFEST_PATHS)
        self.assertEqual(set(_LIMITS), LIMIT_PATHS)

    def test_support_summary_fields_match_allowlist_exactly(self):
        report = _report("case_ready", recording="verified_started",
                         termination="graceful_stop", recorded_ticks=42,
                         capture="verified", case="verified")
        self.assertEqual(leaf_paths(report), SUPPORT_PATHS)

    def test_seeded_fake_secret_and_identifiers_never_appear(self):
        raw = raw_synthetic_session()
        _, _, _, _, files = synthetic_bundle()
        report = _report("case_ready", recording="verified_started",
                         termination="graceful_stop", recorded_ticks=42,
                         capture="verified", case="verified")
        forbidden = [FAKE_SECRET, FAKE_NAME, FAKE_VOICE, FAKE_LOCATION,
                     FAKE_ACCOUNT, FAKE_SEAT_TOKEN,
                     "participant_name", "voice_transcript", "account_id",
                     "seat_invite_token", "operator_notes"]
        for name, blob in files.items():
            for needle in forbidden:
                self.assertNotIn(needle, name)
                self.assertNotIn(needle.encode(), blob, f"{needle} leaked into {name}")
        support_bytes = json.dumps(report, sort_keys=True).encode()
        for needle in forbidden:
            self.assertNotIn(needle.encode(), support_bytes)
        # The raw record really contained the seeded values (guard is not vacuous).
        raw_bytes = json.dumps(raw, sort_keys=True).encode()
        for needle in (FAKE_SECRET, FAKE_NAME, FAKE_SEAT_TOKEN):
            self.assertIn(needle.encode(), raw_bytes)

    def test_export_labels_are_neutral_operator_labels(self):
        _, plan, summary, _, _ = synthetic_bundle()
        labels = [plan["arms"]["baseline"], plan["arms"]["candidate"]]
        labels += [summary["arms"][arm]["label"] for arm in ("baseline", "candidate")]
        for label in labels:
            self.assertRegex(label, r"[A-Za-z0-9][A-Za-z0-9_.-]{0,47}\Z")
            self.assertNotIn(FAKE_NAME, label)


class ConsentDryRunTest(unittest.TestCase):
    def test_scenario_1_consent_decline_creates_nothing(self):
        fx = ConsentFixture()
        fx.record_consent(SESSION_ID, consent_a=False, consent_b=False)
        self.assertEqual(fx.run_trial(SESSION_ID), "declined_no_trial")
        self.assertNotIn(SESSION_ID, fx.active)
        self.assertEqual(fx.export_gate(SESSION_ID), "refused_no_participation_consent")

    def test_scenario_2_opt_in_without_export_completes_trial(self):
        fx = ConsentFixture()
        fx.record_consent(SESSION_ID, consent_a=True, consent_b=False)
        self.assertEqual(fx.run_trial(SESSION_ID), "trial_completed")
        self.assertIn(SESSION_ID, fx.active)  # local analysis data exists
        self.assertEqual(fx.export_gate(SESSION_ID), "refused_no_share_consent")
        self.assertEqual(fx.release(SESSION_ID), "refused_no_share_consent")
        self.assertFalse(fx.records[SESSION_ID]["released"])

    def test_scenario_3_withdrawal_before_release_blocks_and_deletes(self):
        fx = ConsentFixture()
        fx.record_consent(SESSION_ID, consent_a=True, consent_b=True, scope="named-investigator")
        fx.run_trial(SESSION_ID)
        self.assertEqual(fx.export_gate(SESSION_ID), "export_allowed")
        receipt = fx.withdraw(SESSION_ID)
        self.assertTrue(fx.records[SESSION_ID]["revoked"])
        self.assertEqual(fx.export_gate(SESSION_ID), "refused_revoked")
        self.assertEqual(fx.release(SESSION_ID), "refused_revoked")
        self.assertNotIn(SESSION_ID, fx.active)
        self.assertEqual(receipt["status"], "backup_pending")
        self.assertEqual(receipt["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        receipt_bytes = json.dumps(receipt, sort_keys=True).encode()
        for needle in (FAKE_SECRET, FAKE_NAME, FAKE_ACCOUNT):
            self.assertNotIn(needle.encode(), receipt_bytes)

    def test_scenario_4_ttl_deletion_across_storage_and_backups(self):
        fx = ConsentFixture()
        fx.record_consent(SESSION_ID, consent_a=True, consent_b=True, scope="named-investigator")
        fx.run_trial(SESSION_ID)
        fx.advance(RAW_TTL_DAYS - 1)
        self.assertEqual(fx.deletion_status(SESSION_ID), "retained")
        fx.advance(1)  # raw deadline day: active copy deleted, backup pending
        self.assertNotIn(SESSION_ID, fx.active)
        self.assertEqual(fx.deletion_status(SESSION_ID), "backup_pending")
        fx.advance(BACKUP_HORIZON_DAYS - 1)
        self.assertEqual(fx.deletion_status(SESSION_ID), "backup_pending")
        fx.advance(1)  # horizon passed: no copy remains anywhere inventoried
        self.assertEqual(fx.deletion_status(SESSION_ID), "fully_expired")
        self.assertNotIn(SESSION_ID, fx.backups)

    def test_consent_record_holds_opaque_fields_only(self):
        fx = ConsentFixture()
        fx.record_consent(SESSION_ID, consent_a=True, consent_b=True, scope="named-investigator")
        record = fx.records[SESSION_ID]
        self.assertEqual(set(record), {"session_id", "consent_a", "consent_b", "scope",
                                       "revoked", "released", "session_day", "raw_deadline_day"})
        self.assertEqual(record["raw_deadline_day"], RAW_TTL_DAYS)
        with self.assertRaises(AssertionError):
            fx.record_consent("not-an-opaque-id", consent_a=True, consent_b=False)


class DocumentTieInTest(unittest.TestCase):
    def test_document_states_the_same_ttls_and_gates(self):
        text = DOC.read_text(encoding="utf-8")
        self.assertIn(f"RAW_TTL_DAYS = {RAW_TTL_DAYS}", text)
        self.assertIn(f"BACKUP_HORIZON_DAYS = {BACKUP_HORIZON_DAYS}", text)
        self.assertIn("CONTACT_CHANNEL", text)
        self.assertIn("Consent A", text)
        self.assertIn("Consent B", text)
        self.assertIn("never published by default", text)
        self.assertIn("opg-pilot-", text)
        self.assertIn("No recruitment", text)
        for name in HANDOFF_FILES:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
