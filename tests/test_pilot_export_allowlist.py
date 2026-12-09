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
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
import threading
import unittest
from unittest import mock

from opg.captured_policy_case import make_captured_policy_case
from opg.captured_policy_handoff import (
    _FILES, _LIMITS, make_captured_policy_handoff, verify_captured_policy_handoff,
)
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, build_plan, load_plan, load_scenario, plan_digest
from opg.preview_support import main as preview_support_main, preview_support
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

# Allowlist paths are structural tuples of key segments, never flattened
# dotted strings: a literal key "source.tick" is the one-segment path
# ("source.tick",) and must not collapse into ("source", "tick").
_LIST = object()  # path segment marking descent into a JSON list


def _t(spec):
    """Build a structural path tuple from a dotted spec (expected keys only)."""
    segments = []
    for part in spec.split("."):
        if part.endswith("[]"):
            segments.extend((part[:-2], _LIST))
        else:
            segments.append(part)
    return tuple(segments)


def _paths(*specs):
    return {_t(spec) for spec in specs}


METRIC_PATHS = _paths(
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
)
DELTA_PATHS = _paths(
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
)
CAPTURE_PATHS = _paths("frame_sha256", "scenario_sha256", "source_tick", "trace_sha256")
LIMIT_PATHS = _paths("controller_identity", "counterpart", "inference", "privacy",
                     "source", "verification")
SCENARIO_PATHS = _paths(
    "backend", "goals.car_x", "goals.walker_y", "horizon_ticks",
    "initial.car.speed", "initial.car.x", "initial.car.y", "initial.car.yaw",
    "initial.walker.speed", "initial.walker.x", "initial.walker.y", "initial.walker.yaw",
    "road.center_y", "road.crossing_half_width", "road.crossing_x", "road.half_width",
    "schema", "seed", "source.kind", "source.tick", "step_seconds",
)
PLAN_PATHS = _paths(
    "arms.baseline", "arms.candidate", "fixed_opposite_policy", "horizon_ticks",
    "role", "runner", "scenario_sha256", "schema", "seed", "wire_schema",
)
SUMMARY_PATHS = (
    {("capture",) + p for p in CAPTURE_PATHS}
    | {("limits",) + p for p in LIMIT_PATHS}
    | {("arms", arm, "metrics") + p for arm in ("baseline", "candidate") for p in METRIC_PATHS}
    | {("arms", arm, p) for arm in ("baseline", "candidate")
       for p in ("abstentions", "label", "steps")}
    | {("candidate_minus_baseline",) + p for p in DELTA_PATHS}
    | _paths("arm_file_sha256.baseline", "arm_file_sha256.candidate", "fixed_opposite_policy",
             "horizon_ticks", "plan_sha256", "role", "schema", "seed")
)
MANIFEST_PATHS = (
    {("capture",) + p for p in CAPTURE_PATHS}
    | {("limits",) + p for p in LIMIT_PATHS}
    # File names are single key segments even though they contain dots.
    | {("files", name) for name in ("comparison-summary.json", "plan.json", "scenario.json")}
    | _paths("arm_file_sha256.baseline", "arm_file_sha256.candidate", "plan_sha256", "schema")
)
SUPPORT_PATHS = _paths("capture", "case", "recorded_ticks", "recording", "schema",
                       "status", "termination")
HANDOFF_FILES = {"captured-policy-handoff.json", "comparison-summary.json", "plan.json", "scenario.json"}
RECEIPT_PATHS = _paths("session_id", "scope", "deletion_day", "backup_horizon_day", "status",
                       "verification", "released_copies_not_recalled",
                       "notifications[].recipient", "notifications[].day",
                       "notifications[].scope", "notifications[].method")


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


def typed_leaf_paths(obj, prefix=()):
    """Map every structural leaf path (including empty containers) to JSON types.

    Paths are tuples of dict-key segments (``_LIST`` marks a list step), so a
    literal dotted key such as ``"source.tick"`` stays distinct from the
    nested path ``source -> tick``.
    """
    if type(obj) is dict:
        if not obj:
            return {prefix: {"dict"}} if prefix else {}
        out = {}
        for key in sorted(obj):
            out.update(typed_leaf_paths(obj[key], prefix + (key,)))
        return out
    if type(obj) is list:
        if not obj:
            return {prefix: {"list"}}
        out = {}
        for value in obj:
            for path, types in typed_leaf_paths(value, prefix + (_LIST,)).items():
                out.setdefault(path, set()).update(types)
        return out
    return {prefix: {_type_name(obj)}}


def _allowed_types(path):
    # Type rules key off a dotted rendering; path identity stays structural,
    # so a literal dotted key already failed the set comparison before here.
    rendered = ""
    for segment in path:
        rendered += "[]" if segment is _LIST else ("." if rendered else "") + segment
    path = rendered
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


def forbidden_values(actors, recording_id, root):
    """Every seeded/private value that must never reach an emitted artifact.

    One shared set for handoff files, support summaries, and deletion
    receipts (filenames and bytes): the seven seeded fakes, the real
    pseudonymous actor IDs and seat tokens, the recording ID, private
    field names, and the operator's local root path.
    """
    values = list(SEEDED_FAKES) + [recording_id, str(root),
                                   "participant_name", "participant_label",
                                   "voice_transcript", "account_id", "seat_invite_token",
                                   "operator_notes", "actor_ids", "seat_tokens",
                                   "recording_id", "issued_observation"]
    for joined in actors.values():
        values += [joined["actor"], joined["token"]]
    return values


@contextlib.contextmanager
def _inventoried_tempdir(work_dir):
    """Route every production TemporaryDirectory into inventoried scratch.

    Production case verification (opg/captured_policy_case.py) copies the
    trace, receipt, and termination record into a ``TemporaryDirectory``
    with no explicit ``dir=``; the paired-pack publisher stages the same
    way. ``tempfile`` resolves those under ``tempfile.tempdir`` (cached
    from ``TMPDIR``), so pointing that cache at ``work_dir/tmp`` for the
    duration of the build keeps every raw verification copy inside the
    session inventory: a process kill leaves inventoried scratch that
    withdrawal and expiry sweep, never a system-temp orphan.
    """
    tmp_dir = Path(work_dir) / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.chmod(0o700)
    previous = tempfile.tempdir
    tempfile.tempdir = str(tmp_dir)
    try:
        yield tmp_dir
    finally:
        tempfile.tempdir = previous


def _build_case_and_handoff(sources, work_dir, handoff_dir, *, baseline_label, candidate_label):
    """Build the production case + handoff from given capture sources.

    ``sources`` are the (trace, ticket, receipt, termination) paths of one
    already-recorded trial; this helper never captures a new trial. Case
    and arm scratch files live under ``work_dir``; the handoff is written
    directly to ``handoff_dir`` (no copy from an outside scratch tree).
    All production temporary directories are routed into ``work_dir/tmp``
    (see ``_inventoried_tempdir``) so raw verification copies stay inside
    the inventory even if the process dies mid-build.
    """
    work_dir.mkdir(parents=True, exist_ok=True)
    case_dir = work_dir / "case"
    with _inventoried_tempdir(work_dir):
        case = make_captured_policy_case(*sources, case_dir, role="car", fixed="gap",
                                         baseline_label=baseline_label,
                                         candidate_label=candidate_label, seed=7, ticks=25)
        plan = load_plan(case_dir / "plan.json")
        scenario = load_scenario(case_dir / "scenario.json")
        arm_paths = {}
        for name, throttle in (("baseline", 0.), ("candidate", 1.)):
            path = work_dir / f"{name}.json"
            original = run_policy_offline("car", scenario, _ConstantWire(throttle), fixed="gap")
            _write_json(path, {"schema": ARM_SCHEMA, "plan_sha256": plan_digest(plan), "arm": name,
                               "label": plan["arms"][name], "steps": original["decisions"],
                               "status": "complete", "result": original})
            arm_paths[name] = path
        handoff = make_captured_policy_handoff(case_dir, arm_paths["baseline"],
                                               arm_paths["candidate"], handoff_dir)
    return case_dir, case, handoff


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

    case_dir, case, handoff = _build_case_and_handoff(
        sources, root, root / "handoff", baseline_label=baseline_label,
        candidate_label=candidate_label)
    handoff_dir = root / "handoff"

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
    with _inventoried_tempdir(root):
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
        # One lock serializes publication commit against withdrawal and
        # deletion; builders run outside it and consent is rechecked
        # under it at commit time.
        self._lock = threading.RLock()
        # Every receipt emission is recorded with its exact bytes, so the
        # identifier scan is tied to emission, not to a directory layout.
        self.emitted_receipts = []

    # -- consent records -------------------------------------------------
    def create_session(self, session_id):
        assert SESSION_ID_RE.fullmatch(session_id), "session id must be opaque"
        assert session_id not in self.records, "session id already exists; never recycle an ID"
        self.records[session_id] = {
            "session_id": session_id,
            "seats": {role: {"consent_a": False, "consent_b": False, "scope": None,
                             "revoked": False} for role in SEATS},
            "started": False, "completed": False, "released": False, "release_scope": None,
            "recipients": [], "releases": [], "session_day": self.day,
            "raw_deadline_day": self.day + RAW_TTL_DAYS,
            "derived_deadline_day": self.day + DERIVED_TTL_DAYS,
        }
        self.inventory[session_id] = {"raw_active": None, "derived_active": None,
                                      "raw_backup": None, "derived_backup": None,
                                      "derived_scope": None, "derived_files": None,
                                      "derived_digests": None, "derived_labels": None,
                                      "derived_trace_sha256": None,
                                      "capture_sources": None, "trace_sha256": None,
                                      "recording_id": None, "actors": {},
                                      "staging": None, "scratch": None,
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
        if any(record["seats"][role]["revoked"] for role in SEATS):
            return "refused_revoked"
        if record["started"]:
            return "refused_already_started"
        if any(not record["seats"][role]["consent_a"] for role in SEATS):
            return "refused_missing_consent_a"
        record["started"] = True
        inv = self.inventory[session_id]
        raw_active = self.root / session_id / "recording"
        raw_active.parent.mkdir(parents=True, exist_ok=True)
        result = runner(raw_active)
        # Bind the session to the recording this trial actually produced:
        # derived builds consume these exact sources, never a second capture.
        if isinstance(result, tuple) and len(result) == 2:
            sources, actors = result
            sources = tuple(Path(source) for source in sources)
            if len(sources) != 4 or not all(source.is_file() for source in sources):
                sources = None
        else:
            actors = {}
            sources = tuple(raw_active / name for name in
                            ("trace.jsonl", "ticket.json", "receipt.json", "termination.json"))
            if not all(source.is_file() for source in sources):
                sources = None
        inv["capture_sources"] = sources
        inv["actors"] = actors
        if sources is not None:
            inv["trace_sha256"] = hashlib.sha256(sources[0].read_bytes()).hexdigest()
            inv["recording_id"] = json.loads(sources[1].read_text())["recording_id"]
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
        if self.day >= record["derived_deadline_day"]:
            return "refused_derived_expired"
        return "export_allowed"

    @staticmethod
    def _remove_tree(path):
        if path is not None and Path(path).exists():
            shutil.rmtree(path)

    @staticmethod
    def _artifact_files(path):
        """Flat regular-file map of an artifact dir, or None if not clean.

        Returns ``{name: sha256}`` for a directory whose every entry is a
        regular file (no subdirectories, no symlinks); an empty directory
        yields ``{}``. Anything else yields ``None``.
        """
        path = Path(path)
        if not path.is_dir() or path.is_symlink():
            return None
        files = {}
        for entry in path.iterdir():
            if entry.is_symlink() or not entry.is_file():
                return None
            files[entry.name] = hashlib.sha256(entry.read_bytes()).hexdigest()
        return files

    def _verify_staged_artifact(self, stage, labels, expected_trace_sha256):
        """Verify a staged build before it may be published or released.

        The pilot release path accepts exactly one artifact shape: the
        production handoff. The staged output must be a flat set of
        regular files containing exactly the four handoff files, pass
        production verification, carry the validated labels, and bind to
        the consented recording (``trace_sha256`` equals the consented
        trial's trace digest). There is no generic-export fallback: a
        nonempty directory without ``captured-policy-handoff.json``, a
        three-file placeholder set, or ``{}`` contents all refuse.
        Returns ``(file_digests, trace_sha256)``; raises ValueError on
        any mismatch.
        """
        files = self._artifact_files(stage)
        if not files:
            raise ValueError("staged artifact has no regular files")
        if set(files) != HANDOFF_FILES:
            raise ValueError("staged artifact is not the exact four-file production handoff")
        if verify_captured_policy_handoff(stage)["status"] != "verified_derived_consistency":
            raise ValueError("staged handoff failed production verification")
        manifest = json.loads((stage / "captured-policy-handoff.json").read_text())
        summary = json.loads((stage / "comparison-summary.json").read_text())
        plan = json.loads((stage / "plan.json").read_text())
        if (plan["arms"]["baseline"], plan["arms"]["candidate"]) != tuple(labels):
            raise ValueError("staged handoff labels differ from the validated labels")
        digests = {manifest["capture"]["trace_sha256"], summary["capture"]["trace_sha256"]}
        if digests != {expected_trace_sha256}:
            raise ValueError("staged handoff trace digest differs from the consented recording")
        return files, expected_trace_sha256

    # -- publish journal: artifact, backup, and binding commit together --
    def _journal_path(self, session_id):
        return self.root / session_id / "derived.publish.json"

    def _write_journal(self, session_id, payload):
        path = self._journal_path(session_id)
        staging = path.with_name("derived.publish.tmp")
        _write_json(staging, payload)
        os.replace(staging, path)

    def _read_journal(self, session_id):
        path = self._journal_path(session_id)
        if not path.is_file():
            return None
        try:
            return json.loads(path.read_text())
        except (ValueError, OSError):
            return {"state": "unreadable"}

    def _publish_leftovers(self, session_id):
        session_dir = self.root / session_id
        backup = self.root / "backups" / session_id / "derived"
        return (session_dir / "derived.old", backup.with_name("derived.old"),
                session_dir / "derived.scratch")

    def _cleanup_publish_leftovers(self, session_id):
        """Best-effort removal of superseded copies; True when all gone.

        Cleanup runs only after the commit is recorded, so a cleanup
        failure can never split the active artifact from its binding:
        the leftovers stay inventoried and the next operation retries.
        """
        clean = True
        for leftover in self._publish_leftovers(session_id):
            try:
                self._remove_tree(leftover)
            except Exception:
                clean = False
            if leftover.exists():
                clean = False
        return clean

    def _apply_binding(self, session_id, journal):
        inv = self.inventory[session_id]
        session_dir = self.root / session_id
        inv["derived_active"] = session_dir / "derived"
        inv["derived_backup"] = self.root / "backups" / session_id / "derived"
        inv["derived_scope"] = journal["scope"]
        inv["derived_files"] = tuple(sorted(journal["digests"]))
        inv["derived_digests"] = dict(journal["digests"])
        inv["derived_labels"] = tuple(journal["labels"])
        inv["derived_trace_sha256"] = journal["trace_sha256"]

    def _recover_publish(self, session_id):
        """Commit or roll back an interrupted publish, never split it.

        A committed journal re-applies its binding and retries cleanup
        of the superseded copies. A prepared (uncommitted) journal
        either completes the commit when both swaps already landed
        (active and backup digests equal the journal) or rolls back to
        the superseded artifact and backup, leaving the old binding in
        force. Runs at the start of build, release, and deletion.
        """
        journal = self._read_journal(session_id)
        if journal is None:
            return
        session_dir = self.root / session_id
        derived_active = session_dir / "derived"
        backup = self.root / "backups" / session_id / "derived"
        old, backup_old, _scratch = self._publish_leftovers(session_id)
        if journal.get("state") == "prepared":
            landed = (self._artifact_files(derived_active) == journal.get("digests")
                      and self._artifact_files(backup) == journal.get("digests"))
            if not landed:
                if self._artifact_files(derived_active) == journal.get("digests"):
                    self._remove_tree(derived_active)
                if old.exists() and not derived_active.exists():
                    old.rename(derived_active)
                if self._artifact_files(backup) == journal.get("digests"):
                    self._remove_tree(backup)
                if backup_old.exists() and not backup.exists():
                    backup_old.rename(backup)
                for leftover in (session_dir / "derived.stage",
                                 backup.with_name("derived.stage")):
                    self._remove_tree(leftover)
                self._journal_path(session_id).unlink(missing_ok=True)
                return
            journal = {**journal, "state": "committed"}
            self._write_journal(session_id, journal)
        if journal.get("state") == "committed":
            self._apply_binding(session_id, journal)
            if self._cleanup_publish_leftovers(session_id):
                self._journal_path(session_id).unlink(missing_ok=True)
                inv = self.inventory[session_id]
                inv["staging"] = inv["scratch"] = None

    def build_derived(self, session_id, requested_scope, builder,
                      *, baseline_label="baseline-a", candidate_label="candidate-b"):
        """One consent-and-label gate governs every derived build.

        The consent gate runs first, then the fixed neutral label
        vocabulary. Only then may ``builder`` run, and it receives a
        single validated context: the consented session's own capture
        sources and the labels that just passed the gate. Builders take
        no independent label or source parameters, so what was checked
        is exactly what gets built.

        Builds are staged inside the session inventory. The builder
        runs outside the publish lock; the commit runs under it and
        rechecks consent there, so a withdrawal that lands while the
        builder runs aborts the publish instead of racing it. The
        commit is journaled: the replacement artifact, its backup, and
        the scope binding commit or roll back together, and cleanup of
        the superseded copies happens only after the commit record, so
        a cleanup failure leaves inventoried leftovers for recovery,
        never new bytes under the old binding. A failed build removes
        staging and scratch and leaves the prior complete artifact
        intact and still bound to its scope.
        """
        gate = self.export_gate(session_id, requested_scope)
        if gate != "export_allowed":
            return gate
        try:
            labels = pilot_label_gate((baseline_label, candidate_label))
        except ValueError:
            return "refused_label_vocabulary"
        inv = self.inventory[session_id]
        sources = inv["capture_sources"]
        if getattr(builder, "needs_sources", False) and (
                not sources or any(not Path(source).is_file() for source in sources)):
            return "refused_source_unavailable"
        session_dir = self.root / session_id
        session_dir.mkdir(parents=True, exist_ok=True)
        stage = session_dir / "derived.stage"
        scratch = session_dir / "derived.scratch"
        old = session_dir / "derived.old"
        backup = self.root / "backups" / session_id / "derived"
        backup_stage = backup.with_name("derived.stage")
        backup_old = backup.with_name("derived.old")
        with self._lock:
            self._recover_publish(session_id)
            for leftover in (stage, scratch, old, backup_stage, backup_old):
                self._remove_tree(leftover)
        inv["staging"], inv["scratch"] = stage, scratch
        context = {"session_id": session_id, "sources": sources,
                   "trace_sha256": inv["trace_sha256"],
                   "recording_id": inv["recording_id"],
                   "baseline_label": labels[0], "candidate_label": labels[1],
                   "scratch_dir": scratch}
        try:
            builder(stage, context)
        except Exception:
            for leftover in (stage, scratch, backup_stage):
                self._remove_tree(leftover)
            inv["staging"] = inv["scratch"] = None
            return "refused_build_failed"
        with self._lock:
            # Consent is rechecked at commit, serialized against
            # withdrawal: a revocation during the build aborts here.
            gate = self.export_gate(session_id, requested_scope)
            if gate != "export_allowed":
                for leftover in (stage, scratch, backup_stage):
                    self._remove_tree(leftover)
                inv["staging"] = inv["scratch"] = None
                return gate
            try:
                file_digests, trace_digest = self._verify_staged_artifact(
                    stage, labels, inv["trace_sha256"])
                backup.parent.mkdir(parents=True, exist_ok=True)
                shutil.copytree(stage, backup_stage)
                if self._artifact_files(backup_stage) != self._artifact_files(stage):
                    raise ValueError("staged backup copy differs from the staged artifact")
            except Exception:
                for leftover in (stage, scratch, backup_stage):
                    self._remove_tree(leftover)
                inv["staging"] = inv["scratch"] = None
                return "refused_build_failed"
            journal = {"state": "prepared", "scope": requested_scope,
                       "digests": file_digests, "labels": list(labels),
                       "trace_sha256": trace_digest}
            try:
                self._write_journal(session_id, journal)
            except Exception:
                for leftover in (stage, scratch, backup_stage):
                    self._remove_tree(leftover)
                inv["staging"] = inv["scratch"] = None
                return "refused_build_failed"
            derived_active = session_dir / "derived"
            swapped_derived = swapped_backup = False
            try:
                if derived_active.exists():
                    derived_active.rename(old)
                stage.rename(derived_active)
                swapped_derived = True
                if backup.exists():
                    backup.rename(backup_old)
                backup_stage.rename(backup)
                swapped_backup = True
            except Exception:
                if swapped_backup:
                    self._remove_tree(backup)
                if backup_old.exists():
                    backup_old.rename(backup)
                if swapped_derived:
                    self._remove_tree(derived_active)
                if old.exists():
                    old.rename(derived_active)
                for leftover in (stage, scratch, backup_stage):
                    self._remove_tree(leftover)
                self._journal_path(session_id).unlink(missing_ok=True)
                inv["staging"] = inv["scratch"] = None
                return "refused_build_failed"
            # Commit point: record the commit and bind scope/digests to
            # the new bytes before any destructive cleanup.
            journal = {**journal, "state": "committed"}
            try:
                self._write_journal(session_id, journal)
            except Exception:
                # The prepared journal plus landed swaps still recover
                # as a commit on the next operation; bind now so the
                # active bytes never sit under the old binding.
                pass
            self._apply_binding(session_id, journal)
            inv["staging"] = None
            if self._cleanup_publish_leftovers(session_id):
                self._journal_path(session_id).unlink(missing_ok=True)
                inv["scratch"] = None
            else:
                # Committed, with superseded copies still inventoried;
                # the next build/release/deletion recovers the cleanup.
                inv["scratch"] = scratch if scratch.exists() else None
            return "derived_built"

    def release(self, session_id, requested_scope, recipients):
        with self._lock:
            self._recover_publish(session_id)
            gate = self.export_gate(session_id, requested_scope)
            if gate != "export_allowed":
                return gate
            inv = self.inventory[session_id]
            derived_active = inv["derived_active"]
            files = self._artifact_files(derived_active) if derived_active is not None else None
            if not files:
                return "refused_no_derived_export"
            if files != inv["derived_digests"]:
                return "refused_incomplete_derived_export"
            backup = inv["derived_backup"]
            if backup is not None and Path(backup).exists() \
                    and self._artifact_files(backup) != inv["derived_digests"]:
                return "refused_incomplete_derived_export"
            # Release always production-verifies the exact four-file
            # handoff and its trace/label binding; no generic artifact
            # is releasable on the pilot path.
            try:
                self._verify_staged_artifact(Path(derived_active), inv["derived_labels"],
                                             inv["derived_trace_sha256"])
            except Exception:
                return "refused_incomplete_derived_export"
            if inv["derived_scope"] != requested_scope:
                return "refused_artifact_scope_mismatch"
            record = self.records[session_id]
            record["released"] = True
            record["release_scope"] = requested_scope
            record["releases"].append({"scope": requested_scope,
                                       "recipients": list(recipients), "day": self.day})
            for recipient in recipients:
                if recipient not in record["recipients"]:
                    record["recipients"].append(recipient)
            return "released"

    # -- deletion --------------------------------------------------------
    def _verify_absent(self, path, markers):
        assert path is None or not Path(path).exists(), f"{path} still present"
        session_dir = Path(path).parent if path is not None else None
        if session_dir is not None and session_dir.exists():
            for item in session_dir.rglob("*"):
                assert item.name not in markers, f"{item} survived deletion"

    def delete_scope(self, session_id, scope):
        """Delete one scope; retries re-sweep and keep the first horizon.

        A repeated deletion never returns early: it removes any copy
        that (re)appeared after the first deletion — a late publish, a
        staging leftover, a publish journal — while the backup horizon
        stays fixed by the first deletion. Serialized with publication
        under the same lock, after publish recovery.
        """
        with self._lock:
            self._recover_publish(session_id)
            inv = self.inventory[session_id]
            active = inv[f"{scope}_active"]
            if active is not None and Path(active).exists():
                shutil.rmtree(active)
            if scope == "derived":
                session_dir = self.root / session_id
                backup = self.root / "backups" / session_id / "derived"
                for leftover in (inv["staging"], inv["scratch"],
                                 session_dir / "derived.stage", session_dir / "derived.scratch",
                                 session_dir / "derived.old",
                                 session_dir / "derived.publish.json",
                                 session_dir / "derived.publish.tmp",
                                 backup.with_name("derived.stage"),
                                 backup.with_name("derived.old")):
                    self._remove_tree(leftover)
                inv["staging"] = inv["scratch"] = None
            self._verify_absent(active, self._SCOPE_MARKERS[scope])
            if scope not in inv["deletions"]:
                inv["deletions"][scope] = {"deletion_day": self.day,
                                           "backup_horizon_day": self.day + BACKUP_HORIZON_DAYS}
            return self.deletion_receipt(session_id, (scope,))

    def delete(self, session_id, scopes=("raw", "derived")):
        for scope in scopes:
            self.delete_scope(session_id, scope)
        return self.deletion_receipt(session_id, scopes)

    _SCOPE_MARKERS = {"raw": {"trace.jsonl", "ticket.json", "capture-ticket.json"},
                      "derived": HANDOFF_FILES | {"derived-export.json"}}

    def _scope_absent(self, session_id, scope):
        """Verified absence: inventoried paths gone, no marker files left.

        Scans the session directory and its backup directory, and for the
        derived scope also requires staging/scratch/swap leftovers gone,
        so no scratch copy can survive a reported expiry.
        """
        inv = self.inventory[session_id]
        for key in (f"{scope}_active", f"{scope}_backup"):
            if inv[key] is not None and Path(inv[key]).exists():
                return False
        if scope == "derived":
            session_dir = self.root / session_id
            backup = self.root / "backups" / session_id / "derived"
            for leftover in (inv["staging"], inv["scratch"],
                             session_dir / "derived.stage", session_dir / "derived.scratch",
                             session_dir / "derived.old",
                             session_dir / "derived.publish.json",
                             session_dir / "derived.publish.tmp",
                             backup.with_name("derived.stage"),
                             backup.with_name("derived.old")):
                if leftover is not None and Path(leftover).exists():
                    return False
        markers = self._SCOPE_MARKERS[scope]
        for base in (self.root / session_id, self.root / "backups" / session_id):
            if base.exists() and any(item.name in markers for item in base.rglob("*")):
                return False
        return True

    def deletion_status(self, session_id, scopes=("raw", "derived")):
        inv = self.inventory[session_id]
        if any(inv[f"{scope}_active"] is not None and Path(inv[f"{scope}_active"]).exists()
               for scope in scopes):
            return "retained"
        deleted = [scope for scope in scopes if scope in inv["deletions"]]
        if not deleted:
            return "not_created"
        # fully_expired needs every scope's horizon reached AND absence
        # verified; an empty backup inventory before the horizon is not
        # expiry.
        if (len(deleted) == len(scopes)
                and all(self.day >= inv["deletions"][scope]["backup_horizon_day"]
                        for scope in scopes)
                and all(self._scope_absent(session_id, scope) for scope in scopes)):
            return "fully_expired"
        deletion_day = max(inv["deletions"][scope]["deletion_day"] for scope in deleted)
        return "active_deleted" if self.day <= deletion_day else "backup_pending"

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
        path = receipts_dir / f"{session_id}-{receipt['scope']}.json"
        _write_json(path, receipt)
        # Tie the scan to emission: record the exact emitted bytes so
        # every receipt ever emitted is scanned, wherever it lives.
        self.emitted_receipts.append((path, path.read_bytes()))
        return receipt

    def receipt_paths(self):
        """Every receipt file this fixture has emitted, enumerated.

        Emission records are the source of truth (placement-independent);
        the receipts directory is also swept so a receipt file present
        on disk is never missed because its emission predates tracking.
        """
        paths = {path for path, _raw in self.emitted_receipts if path.is_file()}
        receipts_dir = self.root / "receipts"
        if receipts_dir.is_dir():
            paths.update(item for item in receipts_dir.rglob("*") if item.is_file())
        return sorted(paths)

    def withdraw(self, session_id, role):
        with self._lock:
            return self._withdraw_locked(session_id, role)

    def _withdraw_locked(self, session_id, role):
        record = self.records[session_id]
        record["seats"][role]["revoked"] = True
        inv = self.inventory[session_id]
        # Notify every recipient of every release, under that release's
        # scope; earlier releases are never overwritten by later ones.
        notified = {(note["recipient"], note["scope"]) for note in inv["notifications"]}
        for release in record["releases"]:
            for recipient in release["recipients"]:
                if (recipient, release["scope"]) in notified:
                    continue
                inv["notifications"].append(
                    {"recipient": recipient, "day": self.day,
                     "scope": release["scope"],
                     "method": "operator_notification_recorded"})
                notified.add((recipient, release["scope"]))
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
                if scope == "derived" and self.day >= deletion["backup_horizon_day"]:
                    # Horizon expiry re-sweeps: no staging, scratch,
                    # superseded, or journal copy may survive it.
                    self.delete_scope(session_id, "derived")


def _trial_runner(path):
    return capture_inputs(path)


def _placeholder_builder(path, context=None):
    """Synthetic placeholder export; must never pass the pilot gate."""
    path.mkdir(parents=True)
    _write_private(path / "derived-export.json", b'{"derived": "synthetic"}\n')


def real_handoff_builder():
    """Builder that runs the actual production handoff into the stage slot.

    Takes no label or source parameters of its own: the consented
    session's capture sources and the gate-validated labels arrive only
    through the build context, so checked labels cannot diverge from
    built labels. Case/arm scratch stays inside the inventoried
    ``scratch_dir`` and the handoff is written directly to the stage
    path; no copy is made from outside the session inventory.
    """
    def build(stage_path, context):
        case_dir, case, handoff = _build_case_and_handoff(
            context["sources"], context["scratch_dir"], stage_path,
            baseline_label=context["baseline_label"],
            candidate_label=context["candidate_label"])
        summary = json.loads((stage_path / "comparison-summary.json").read_text())
        assert summary["capture"]["trace_sha256"] == context["trace_sha256"], \
            "handoff trace digest must match the consented recording"
        build.case = case
        build.handoff = handoff
    build.case = None
    build.handoff = None
    build.needs_sources = True
    return build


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
        self.assertEqual(set(_LIMITS), {path[0] for path in LIMIT_PATHS})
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
        forbidden = forbidden_values(self.artifacts["actors"],
                                     self.artifacts["recording_id"], self.root)
        for item in self.artifacts["handoff_dir"].iterdir():
            for needle in forbidden:
                self.assertNotIn(needle, item.name)
                self.assertNotIn(needle.encode(), item.read_bytes(),
                                 f"{needle} leaked into {item.name}")
        support_bytes = json.dumps(self.artifacts["support"], sort_keys=True).encode()
        for needle in forbidden:
            self.assertNotIn(needle.encode(), support_bytes)
        # Support emits JSON to stdout (no filename); scan those bytes too.
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            self.assertEqual(preview_support_main([str(self.artifacts["session"])]), 0)
        for needle in forbidden:
            self.assertNotIn(needle.encode(), stdout.getvalue().encode(),
                             f"{needle} leaked into support stdout")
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
                         {("a",): {"dict"}, ("b",): {"list"},
                          ("c", _LIST): {"int", "str"}, ("d",): {"null"}})

    def test_literal_dotted_key_does_not_collapse_into_nested_path(self):
        scenario = json.loads((self.artifacts["handoff_dir"] / "scenario.json").read_text())
        mutated = dict(scenario)
        mutated["source.tick"] = scenario["source"]["tick"]  # literal dotted key
        self.assertIn(("source.tick",), typed_leaf_paths(mutated))
        self.assertIn(("source", "tick"), typed_leaf_paths(mutated))
        with self.assertRaises(AssertionError):
            assert_typed_allowlist(self, mutated, SCENARIO_PATHS)
        # Replacing the nested object with the dotted key fails too.
        replaced = {key: value for key, value in scenario.items() if key != "source"}
        replaced["source.tick"] = scenario["source"]["tick"]
        replaced["source.kind"] = scenario["source"]["kind"]
        with self.assertRaises(AssertionError):
            assert_typed_allowlist(self, replaced, SCENARIO_PATHS)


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

    def assert_all_receipts_clean(self):
        """Scan every emitted receipt and notification output, any placement.

        Coverage is tied to emission, not to the receipts directory:
        (1) the exact bytes recorded at each receipt emission, (2) every
        emitted receipt file still on disk, and (3) every other file in
        the pilot tree outside the raw recording and its raw backup, so
        a sibling receipt placed outside ``receipts/`` is scanned too.
        Filenames (relative to the pilot root) and bytes are both
        checked against the shared forbidden set.
        """
        forbidden = forbidden_values(self.trial_actors, self.trial_recording_id, self.root)
        emitted = self.fx.emitted_receipts
        self.assertTrue(emitted, "expected at least one emitted receipt")
        for path, raw in emitted:
            for needle in forbidden:
                self.assertNotIn(needle, path.name,
                                 f"{needle} leaked into emitted receipt filename {path.name}")
                self.assertNotIn(needle.encode(), raw,
                                 f"{needle} leaked into emitted receipt {path.name}")
        pilot_root = self.root / "pilot"
        raw_dirs = (pilot_root / SESSION_ID / "recording",
                    pilot_root / "backups" / SESSION_ID / "raw")
        scanned = []
        for item in sorted(pilot_root.rglob("*")):
            if not item.is_file():
                continue
            if any(item == raw_dir or raw_dir in item.parents for raw_dir in raw_dirs):
                continue  # raw recording legitimately holds its own IDs
            relative = str(item.relative_to(pilot_root))
            scanned.append(item)
            for needle in forbidden:
                self.assertNotIn(needle, relative,
                                 f"{needle} leaked into filename {relative}")
                self.assertNotIn(needle.encode(), item.read_bytes(),
                                 f"{needle} leaked into {relative}")
        self.assertTrue(scanned, "expected files to scan in the pilot tree")
        return self.fx.receipt_paths()

    def assert_receipt_object_clean(self, receipt):
        """Scan a notification-bearing receipt object as emitted bytes."""
        forbidden = forbidden_values(self.trial_actors, self.trial_recording_id, self.root)
        raw = json.dumps(receipt, sort_keys=True).encode()
        for needle in forbidden:
            self.assertNotIn(needle.encode(), raw,
                             f"{needle} leaked into receipt object")
        for note in receipt["notifications"]:
            note_raw = json.dumps(note, sort_keys=True).encode()
            for needle in forbidden:
                self.assertNotIn(needle.encode(), note_raw,
                                 f"{needle} leaked into notification {note}")

    def complete_trial(self):
        self.consent_both_a()
        captured = {}

        def runner(path):
            sources, actors = capture_inputs(path)
            captured["actors"] = actors
            captured["recording_id"] = json.loads(sources[1].read_text())["recording_id"]
            return sources

        self.assertEqual(self.fx.start_trial(SESSION_ID, runner), "trial_completed")
        self.trial_actors = captured["actors"]
        self.trial_recording_id = captured["recording_id"]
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
                                       lambda path, context=None: built.append(path))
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
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder()),
                         "derived_built")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "released")
        self.assertTrue(self.fx.records[SESSION_ID]["released"])

    def test_one_seat_b_refusal_blocks_release(self):
        self.complete_trial()
        self.fx.record_consent_b(SESSION_ID, "car", True, scope="named-investigator")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_no_share_consent")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder()),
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
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"), "refused_revoked")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "recording").exists())
        self.assertFalse((session_dir / "derived").exists())
        self.assertEqual(receipt["status"], "active_deleted")
        self.assertEqual(receipt["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        assert_typed_allowlist(self, receipt, (RECEIPT_PATHS - _paths(
            "notifications[].recipient", "notifications[].day",
            "notifications[].scope", "notifications[].method")) | {("notifications",)})
        self.fx.advance(1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "backup_pending")
        retry = self.fx.withdraw(SESSION_ID, "walker")  # retry must not move the horizon
        self.assertEqual(retry["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        self.assertEqual(retry["deletion_day"], 0)
        self.fx.advance(BACKUP_HORIZON_DAYS - 1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assertFalse((self.root / "pilot" / "backups" / SESSION_ID / "raw").exists())
        self.assertFalse((self.root / "pilot" / "backups" / SESSION_ID / "derived").exists())
        # Every emitted receipt is enumerated and scanned (filename and
        # bytes) against the same forbidden set as handoff/support.
        paths = self.assert_all_receipts_clean()
        self.assertIn(f"{SESSION_ID}-raw+derived.json", {path.name for path in paths})

    def test_raw_ttl_deletes_raw_only_derived_kept_until_derived_deadline(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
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
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
        self.fx.release(SESSION_ID, "named-investigator", ["investigator-1", "investigator-2"])
        receipt = self.fx.withdraw(SESSION_ID, "car")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "recording").exists())
        self.assertFalse((session_dir / "derived").exists())
        self.assertTrue(receipt["released_copies_not_recalled"])
        self.assertEqual([note["recipient"] for note in receipt["notifications"]],
                         ["investigator-1", "investigator-2"])
        assert_typed_allowlist(self, receipt, RECEIPT_PATHS)
        self.assert_receipt_object_clean(receipt)
        self.assert_all_receipts_clean()
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_revoked")

    def test_start_trial_refuses_revoked_and_already_started_ids(self):
        calls = []
        self.fx.withdraw(SESSION_ID, "walker")  # revoke before any start
        self.consent_both_a()
        self.assertEqual(self.fx.start_trial(SESSION_ID, lambda path: calls.append(path)),
                         "refused_revoked")
        self.assertEqual(calls, [])
        self.assertFalse(self.fx.records[SESSION_ID]["started"])

        other = "opg-pilot-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        self.assertEqual(self.fx.start_trial(other, _trial_runner), "trial_completed")
        calls.clear()
        self.assertEqual(self.fx.start_trial(other, lambda path: calls.append(path)),
                         "refused_already_started")
        self.assertEqual(calls, [])

    def test_release_binds_artifact_to_approved_scope(self):
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one", real_handoff_builder()),
                         "derived_built")
        # Explicit one-seat refusal blocks release.
        self.fx.record_consent_b(SESSION_ID, "walker", False)
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one", ["investigator-1"]),
                         "refused_no_share_consent")
        # One-seat re-consent to a new scope still blocks release.
        self.fx.record_consent_b(SESSION_ID, "walker", True, scope="scope-two")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "refused_scope_mismatch")
        # Both seats re-consent, but the artifact was built for scope-one.
        self.fx.record_consent_b(SESSION_ID, "car", True, scope="scope-two")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "refused_artifact_scope_mismatch")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])
        # Rebuilding under the new scope rebinds the artifact; release allowed.
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two", real_handoff_builder()),
                         "derived_built")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "released")

    def test_real_handoff_runs_through_consent_and_label_gate(self):
        self.complete_trial()
        session_dir = self.root / "pilot" / SESSION_ID
        # Consent denied: the real builder never runs, no handoff exists.
        denied_builder = real_handoff_builder()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               denied_builder),
                         "refused_no_share_consent")
        self.assertIsNone(denied_builder.handoff)
        self.assertFalse((session_dir / "derived").exists())
        # Label denied: consent passes but the vocabulary gate stops the build.
        self.consent_both_b()
        labelled_builder = real_handoff_builder()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               labelled_builder, baseline_label=FAKE_LABEL),
                         "refused_label_vocabulary")
        self.assertIsNone(labelled_builder.handoff)
        self.assertFalse((session_dir / "derived").exists())
        # Approved: the actual production handoff is built from the
        # consented recording itself and lands in the derived slot.
        seen_contexts = []
        inner_builder = real_handoff_builder()

        def spy_builder(stage_path, context):
            seen_contexts.append(context)
            inner_builder(stage_path, context)

        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               spy_builder),
                         "derived_built")
        self.assertEqual(len(seen_contexts), 1)
        context = seen_contexts[0]
        self.assertEqual((context["baseline_label"], context["candidate_label"]),
                         ("baseline-a", "candidate-b"))
        self.assertEqual({source.parent for source in context["sources"]},
                         {session_dir / "recording"})
        consented_trace = (session_dir / "recording" / "trace.jsonl").read_bytes()
        self.assertEqual(context["trace_sha256"],
                         hashlib.sha256(consented_trace).hexdigest())
        derived_dir = session_dir / "derived"
        self.assertEqual({item.name for item in derived_dir.iterdir()}, HANDOFF_FILES)
        self.assertEqual(verify_captured_policy_handoff(derived_dir)["status"],
                         "verified_derived_consistency")
        summary = json.loads((derived_dir / "comparison-summary.json").read_text())
        self.assertEqual(summary["capture"]["trace_sha256"],
                         hashlib.sha256(consented_trace).hexdigest())
        plan = json.loads((derived_dir / "plan.json").read_text())
        assert_typed_allowlist(self, plan, PLAN_PATHS)
        self.assertEqual({plan["arms"]["baseline"], plan["arms"]["candidate"]},
                         NEUTRAL_LABELS)
        for item in derived_dir.iterdir():
            for needle in forbidden_values(self.trial_actors, self.trial_recording_id,
                                           self.root):
                self.assertNotIn(needle, item.name)
                self.assertNotIn(needle.encode(), item.read_bytes(),
                                 f"{needle} leaked into gated handoff {item.name}")
        # No staging or scratch copy survives the publish.
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "released")
        # Withdrawal through the real build path: at the horizon nothing
        # derived survives anywhere in the inventory, scratch included.
        self.fx.withdraw(SESSION_ID, "walker")
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        for base in (session_dir, self.root / "pilot" / "backups" / SESSION_ID):
            survivors = [item for item in base.rglob("*") if item.name in HANDOFF_FILES]
            self.assertEqual(survivors, [], f"handoff copy survived expiry: {survivors}")
        self.assert_all_receipts_clean()

    def test_divergent_builder_labels_are_refused_before_publish(self):
        # A builder that ignores the validated context and builds with a
        # participant-like label must be caught by staged verification:
        # checked labels and built labels can never diverge into release.
        self.complete_trial()
        self.consent_both_b()

        def divergent_builder(stage_path, context):
            _build_case_and_handoff(context["sources"], context["scratch_dir"], stage_path,
                                    baseline_label=FAKE_LABEL, candidate_label="candidate-b")

        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               divergent_builder),
                         "refused_build_failed")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_no_derived_export")

    def test_second_capture_handoff_is_refused_by_trace_binding(self):
        # A builder that captures a fresh trial and builds from it (the
        # old wrapper's behavior) produces a valid handoff for the wrong
        # recording; staged trace binding must refuse it.
        self.complete_trial()
        self.consent_both_b()

        def second_capture_builder(stage_path, context):
            other_sources, _ = capture_inputs(context["scratch_dir"] / "second-trial")
            _build_case_and_handoff(other_sources, context["scratch_dir"] / "work",
                                    stage_path, baseline_label=context["baseline_label"],
                                    candidate_label=context["candidate_label"])

        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               second_capture_builder),
                         "refused_build_failed")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())

    def test_withdrawal_removes_staging_leftovers_before_expiry(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
        session_dir = self.root / "pilot" / SESSION_ID
        leftover = session_dir / "derived.stage"
        leftover.mkdir()
        _write_private(leftover / "captured-policy-handoff.json", b"{}\n")
        self.fx.withdraw(SESSION_ID, "car")
        self.assertFalse(leftover.exists())
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        survivors = [item for item in session_dir.rglob("*")
                     if item.name in HANDOFF_FILES | {"derived-export.json"}]
        self.assertEqual(survivors, [])

    def test_failed_rebuild_leaves_prior_artifact_intact_and_bound(self):
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one", real_handoff_builder()),
                         "derived_built")
        derived_dir = self.root / "pilot" / SESSION_ID / "derived"
        prior_bytes = {item.name: item.read_bytes() for item in derived_dir.iterdir()}
        self.consent_both_b("scope-two")

        def partial_builder(stage_path, context=None):
            _placeholder_builder(stage_path, context)
            raise RuntimeError("simulated partial build")

        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two", partial_builder),
                         "refused_build_failed")
        # Prior complete artifact is untouched, still bound to scope-one,
        # and no staging/scratch partial output remains.
        self.assertEqual({item.name: item.read_bytes() for item in derived_dir.iterdir()},
                         prior_bytes)
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_scope"], "scope-one")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "refused_artifact_scope_mismatch")
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one", ["investigator-1"]),
                         "released")

    def test_release_refuses_empty_and_incomplete_derived_dirs(self):
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        derived_dir = self.root / "pilot" / SESSION_ID / "derived"
        # Directory holding only an empty subdirectory: no handoff files.
        shutil.rmtree(derived_dir)
        (derived_dir / "empty-subdirectory").mkdir(parents=True)
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_no_derived_export")
        # Rebuild, then remove one handoff file: incomplete artifact.
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        (derived_dir / "plan.json").unlink()
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_incomplete_derived_export")
        # Rebuild, then tamper with a file's bytes: digests no longer match.
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        plan_path = derived_dir / "plan.json"
        plan_path.write_bytes(plan_path.read_bytes().replace(b"baseline-a", b"candidate-b"))
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_incomplete_derived_export")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])

    def test_planted_recording_id_in_receipt_filename_is_caught(self):
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
        self.fx.withdraw(SESSION_ID, "walker")
        self.assert_all_receipts_clean()  # clean before planting
        receipts_dir = self.root / "pilot" / "receipts"
        planted = receipts_dir / f"{self.trial_recording_id}-extra.json"
        _write_json(planted, {"session_id": SESSION_ID})
        with self.assertRaises(AssertionError):
            self.assert_all_receipts_clean()
        planted.unlink()
        bytes_planted = receipts_dir / "extra-bytes.json"
        _write_json(bytes_planted, {"note": self.trial_recording_id})
        with self.assertRaises(AssertionError):
            self.assert_all_receipts_clean()
        bytes_planted.unlink()
        # Placement must not matter: a sibling receipt outside receipts/
        # carrying the recording ID is caught by the same scan.
        sibling = self.root / "pilot" / "sibling-receipt.json"
        _write_json(sibling, {"session_id": SESSION_ID, "note": self.trial_recording_id})
        with self.assertRaises(AssertionError):
            self.assert_all_receipts_clean()
        sibling.unlink()
        sibling_named = self.root / "pilot" / f"{self.trial_recording_id}-receipt.json"
        _write_json(sibling_named, {"session_id": SESSION_ID})
        with self.assertRaises(AssertionError):
            self.assert_all_receipts_clean()

    def test_build_refused_when_consented_sources_are_gone(self):
        # The handoff binds to the consented recording: once raw sources
        # are deleted at the raw deadline, no fresh capture may stand in.
        self.complete_trial()
        self.consent_both_b()
        self.fx.advance(RAW_TTL_DAYS)
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "refused_source_unavailable")
        self.assertFalse((self.root / "pilot" / SESSION_ID / "derived").exists())

    def test_empty_inventory_is_not_fully_expired_before_horizon(self):
        receipt = self.fx.withdraw(SESSION_ID, "car")  # no trial, nothing inventoried
        self.assertEqual(receipt["status"], "active_deleted")
        self.assertEqual(receipt["deletion_day"], 0)
        self.assertEqual(receipt["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        self.fx.advance(1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "backup_pending")
        self.fx.advance(BACKUP_HORIZON_DAYS - 2)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "backup_pending")
        self.fx.advance(1)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")

    def test_derived_build_and_release_refused_after_derived_deadline(self):
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        # Stale inventory pointer: artifact gone, release must refuse.
        shutil.rmtree(self.root / "pilot" / SESSION_ID / "derived")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_no_derived_export")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        self.fx.advance(DERIVED_TTL_DAYS + 1)
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "refused_derived_expired")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator", ["investigator-1"]),
                         "refused_derived_expired")

    def test_double_release_retains_every_recipient_and_scope(self):
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.fx.build_derived(SESSION_ID, "scope-one", real_handoff_builder())
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one", ["investigator-1"]),
                         "released")
        self.consent_both_b("scope-two")
        self.fx.build_derived(SESSION_ID, "scope-two", real_handoff_builder())
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-2"]),
                         "released")
        record = self.fx.records[SESSION_ID]
        self.assertEqual(record["recipients"], ["investigator-1", "investigator-2"])
        self.assertEqual([(r["scope"], r["recipients"]) for r in record["releases"]],
                         [("scope-one", ["investigator-1"]), ("scope-two", ["investigator-2"])])
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual({(n["recipient"], n["scope"]) for n in receipt["notifications"]},
                         {("investigator-1", "scope-one"), ("investigator-2", "scope-two")})
        assert_typed_allowlist(self, receipt, RECEIPT_PATHS)
        # The multiple-release receipt is scanned as emitted bytes and
        # as a notification-bearing object, not only shape-checked.
        self.assert_receipt_object_clean(receipt)
        self.assert_all_receipts_clean()

    def test_placeholder_and_partial_handoffs_are_refused(self):
        # The pilot release path has no generic-export fallback: a
        # three-file placeholder set, four {} files, and a synthetic
        # placeholder export all refuse before publish.
        self.complete_trial()
        self.consent_both_b()
        session_dir = self.root / "pilot" / SESSION_ID

        def three_file_builder(stage_path, context):
            stage_path.mkdir(parents=True)
            for name in ("scenario.json", "plan.json", "comparison-summary.json"):
                _write_private(stage_path / name, b"{}\n")

        def four_empty_builder(stage_path, context):
            stage_path.mkdir(parents=True)
            for name in HANDOFF_FILES:
                _write_private(stage_path / name, b"{}\n")

        for builder in (three_file_builder, four_empty_builder, _placeholder_builder):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                                   builder),
                             "refused_build_failed")
            self.assertFalse((session_dir / "derived").exists())
            self.assertFalse((session_dir / "derived.stage").exists())
            self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                             ["investigator-1"]),
                             "refused_no_derived_export")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])

    def test_publish_cleanup_failure_commits_consistently(self):
        # A cleanup failure on derived.old after the swaps must not
        # leave new bytes under the old binding: the commit is recorded
        # first, the superseded copy stays inventoried, and recovery
        # finishes the cleanup on the next operation.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()),
                         "derived_built")
        self.consent_both_b("scope-two")
        real_remove = ConsentFixture._remove_tree
        raised = []

        def flaky_remove(path):
            if (path is not None and Path(path).name == "derived.old"
                    and Path(path).exists() and not raised):
                raised.append(path)
                raise OSError("injected cleanup failure")
            return real_remove(path)

        with mock.patch.object(ConsentFixture, "_remove_tree",
                               staticmethod(flaky_remove)):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue(raised, "cleanup failure was not injected")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_scope"], "scope-two")
        self.assertTrue((session_dir / "derived.old").exists())  # inventoried leftover
        # Release works under the new binding and recovers the cleanup.
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "released")
        self.assertFalse((session_dir / "derived.old").exists())
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def test_withdrawal_during_build_aborts_publish(self):
        # Withdrawal serialized against publication: a revocation that
        # lands while the builder runs is rechecked at commit, the
        # publish aborts, and no active copy survives retry or horizon.
        self.complete_trial()
        self.consent_both_b()
        inner = real_handoff_builder()
        outcomes = {}

        def withdrawing_builder(stage_path, context):
            inner(stage_path, context)
            outcomes["receipt"] = self.fx.withdraw(SESSION_ID, "walker")

        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               withdrawing_builder),
                         "refused_revoked")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())
        self.assertEqual(outcomes["receipt"]["status"], "active_deleted")
        retry = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual(retry["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        self.assertFalse((session_dir / "derived").exists())
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        for base in (session_dir, self.root / "pilot" / "backups" / SESSION_ID):
            survivors = [item for item in base.rglob("*") if item.name in HANDOFF_FILES]
            self.assertEqual(survivors, [], f"handoff copy survived: {survivors}")
        self.assert_all_receipts_clean()

    def test_deletion_retry_sweeps_reappeared_copy(self):
        # A copy that reappears after the first deletion (late publish,
        # restored leftover) is removed by the retry, horizon unmoved.
        self.complete_trial()
        self.consent_both_b()
        self.fx.build_derived(SESSION_ID, "named-investigator", real_handoff_builder())
        self.fx.withdraw(SESSION_ID, "car")
        session_dir = self.root / "pilot" / SESSION_ID
        reappeared = session_dir / "derived"
        reappeared.mkdir()
        _write_private(reappeared / "captured-policy-handoff.json", b"{}\n")
        retry = self.fx.withdraw(SESSION_ID, "car")
        self.assertFalse(reappeared.exists())
        self.assertEqual(retry["deletion_day"], 0)
        self.assertEqual(retry["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")

    def test_production_temp_scratch_stays_inventoried(self):
        # Production verification copies (trace/receipt/termination)
        # land in inventoried scratch, never system temp; a simulated
        # kill leftover there is swept by withdrawal.
        self.complete_trial()
        self.consent_both_b()
        session_dir = self.root / "pilot" / SESSION_ID
        scratch = session_dir / "derived.scratch"
        recorded = []
        real_tempdir_class = tempfile.TemporaryDirectory

        class RecordingTemporaryDirectory(real_tempdir_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                recorded.append(Path(self.name))

        with mock.patch("tempfile.TemporaryDirectory", RecordingTemporaryDirectory), \
                mock.patch("opg.paired_pack.TemporaryDirectory", RecordingTemporaryDirectory):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue(recorded, "production build created no temporary directories")
        for created in recorded:
            self.assertTrue(created == scratch or scratch in created.parents,
                            f"production temp dir escaped inventory: {created}")
        # Simulate a process kill mid-verification: raw copies left in
        # the inventoried temp area are removed by withdrawal.
        leftover = scratch / "tmp" / "opg-captured-policy-verify-killed"
        leftover.mkdir(parents=True)
        _write_private(leftover / "source-trace.jsonl",
                       (session_dir / "recording" / "trace.jsonl").read_bytes())
        self.fx.withdraw(SESSION_ID, "walker")
        self.assertFalse(leftover.exists())
        self.assertFalse(scratch.exists())
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")

    def test_consent_record_holds_opaque_per_seat_fields_only(self):
        record = self.fx.records[SESSION_ID]
        self.assertEqual(set(record), {"session_id", "seats", "started", "completed",
                                       "released", "release_scope", "recipients", "releases",
                                       "session_day", "raw_deadline_day",
                                       "derived_deadline_day"})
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
                       "umask 077", ".seat-invites.json", "503", "Simulation stopped",
                       "bound to its approved scope", "artifact scope",
                       "already started", "revoked session ID",
                       "stale inventory pointer", "every release",
                       "literal", '"source.tick"',
                       "consented recording", "trace_sha256",
                       "staging", "failed rebuild", "every emitted",
                       "stdout", "second capture", "partial output",
                       "four-file", "no generic-export fallback",
                       "tempfile.tempdir", "system-temp orphan",
                       "journaled commit", "rechecks consent at commit",
                       "commit or recover together", "cleanup failure",
                       "re-sweeps", "sibling receipt",
                       "every receipt emission", "notification-bearing"):
            self.assertIn(needle, text)
        self.assertNotIn("consent record export view", text)
        for name in HANDOFF_FILES:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
