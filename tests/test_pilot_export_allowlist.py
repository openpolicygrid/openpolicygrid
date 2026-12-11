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
import contextvars
import ctypes
import errno
import fcntl
import hashlib
import io
import itertools
import json
import os
from pathlib import Path
import platform
import re
import resource
import select
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
import weakref

from opg.captured_policy_case import make_captured_policy_case
from opg.captured_policy_handoff import (
    _FILES, _LIMITS, make_captured_policy_handoff, verify_captured_policy_handoff,
)
from opg.policy_offline import run_policy_offline
from opg.policy_plan import ARM_SCHEMA, build_plan, load_plan, load_scenario, plan_digest
from opg.capture_study import run_capture_study
from opg.paired_pack import pack_paired_reference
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
    with open(path, "wb") as handle:
        handle.write(data)
        handle.flush()
        os.fsync(handle.fileno())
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


# Scratch isolation contract (round 6): ``tempfile.tempdir`` and the
# ``TMPDIR`` environment variable are process-global, so the pilot
# build path never mutates them. Instead, every temporary-directory
# entry point on the exercised production path
# (``tempfile.TemporaryDirectory`` / ``mkdtemp`` /
# ``NamedTemporaryFile``, plus the ``TemporaryDirectory`` names that
# production modules imported directly) is wrapped so that a call
# made inside an inventoried section receives an explicit ``dir=``
# pointing at that section's inventoried scratch. The routing target
# is thread-scoped: a thread inside a section routes only its own
# calls, concurrent sections on other threads route to their own
# scratch, and an unrelated thread observes the untouched system
# defaults — it can never read another session's scratch through
# ``tempfile`` or ``TMPDIR``. Raw verification copies therefore occur
# only inside the serialized build (ConsentFixture holds the build
# lock, then the consent flock at commit; see the lock ordering
# below), and a process kill leaves inventoried scratch that
# withdrawal and expiry sweep, never a system-temp orphan. Contract
# boundary: routing covers in-process production calls, which is
# where every raw copy on the exercised path is made; a child process
# spawned by production code receives no raw copies on this path, and
# unrelated temp use outside a section is out of contract and
# unaffected.
#
# Lock ordering (single global order, no inversion): build lock
# (``.pilot-build.lock``) -> consent flock (``.pilot.lock``) ->
# routing-install lock. The install lock is a leaf: it is held only
# while wrappers are installed or removed, never while acquiring
# either file lock, so a thread holding the consent flock can never
# deadlock against a thread installing routing.
#
# Fork safety (rounds 7-9): a child forked from inside a routing
# section must not inherit the parent's scratch as its default, and
# a child forked while another thread holds the install lock must
# not block on a lock owned by a thread that does not exist in the
# child. An ``os.register_at_fork`` handler therefore runs in every
# child: it replaces the install lock with a fresh one, clears the
# inherited routing target, restores any wrappers the parent had
# installed (the saved list is published before the first swap, so
# even a fork mid-install restores exactly what was swapped), and
# resets the refcount. The child starts from system-default
# routing and installs its own wrappers on its first section.
# Round 8: clearing the target alone is not enough — exiting an
# inherited nested section would restore the parent's saved target
# from the section's own frame. Each section therefore pushes a
# token on a thread-local stack and captures the fork generation;
# the at-fork handler clears the stack and bumps the generation,
# so exiting any inherited section in the child finds no token
# (and a stale generation) and is a no-op: it never restores the
# parent's target and never touches the child's install refcount.
# The same handler resets every live fixture's consent-lock state
# (see ``_reset_fixtures_after_fork``) so a child can never enter
# ``_locked()`` at inherited depth and persist lock-free.
# Round 9: fork safety must not depend on hook ordering. An
# earlier-registered at-fork child hook can run before this
# module's handler and observe the parent's scratch, and build-lock
# entry in that interval could reach the inherited registry mutex
# before any pid check. Every public entry point (temp routing,
# build lock, consent lock, state load) therefore checks the pid
# FIRST via ``_ensure_fork_fresh`` and self-resets if the process
# forked since state was initialized; the at-fork handler is only
# a second line of defense and is idempotent per pid (a lazy
# reset already done for this pid is not repeated, so a section
# an earlier hook legitimately started in the child survives).
_ROUTE = threading.local()
_ROUTE_INSTALL_LOCK = threading.Lock()
_ROUTE_STATE = {"count": 0, "saved": [], "pid": None, "installed": False,
                "fork_gen": 0}
_FORK_PID = os.getpid()
# Round 11 fork safety: every lock fd is registered here the
# instant it is opened — before ``flock`` and before the inode
# checks — on both acquisition paths (build and consent, via
# ``_acquire_flock``) and in ``_preload``. Registration transfers
# to the build registry / fixture consent fd only after
# acquisition succeeds. A fork anywhere inside the acquisition
# window therefore inherits a TRACKED duplicate, which the fork
# reset closes in the child; no untracked locked duplicate can
# strand the lock after the parent dies.
_INFLIGHT_FLOCK_FDS = set()
# Round 12 fork safety: registration after ``os.open`` still
# leaves the open->register window — the kernel has opened the
# fd, but Python has not yet added it to _INFLIGHT_FLOCK_FDS —
# and a fork inside that window (another thread, or a hook
# interposed in ``os.open``) inherits an UNTRACKED duplicate.
# The window is closed by recording the pending lock open
# BEFORE ``os.open``: _PENDING_LOCK_OPENS maps each lock path
# whose open is in flight to the inode(s) it named when the
# open began. The fork reset sweeps the child's fd table and
# closes every fd referencing a pending lock inode (stored
# inode or the path's current inode), so a duplicate opened
# but not yet registered is closed exactly like a registered
# one. The pending record is cleared only after the fd is
# registered, so the two coverages overlap with no gap.
_PENDING_LOCK_OPENS = {}


def _record_pending_lock_open(path):
    """Record a lock open about to happen; returns the pending key."""
    key = str(path)
    entry = _PENDING_LOCK_OPENS.get(key)
    if entry is None:
        entry = {"count": 0, "inodes": set()}
        _PENDING_LOCK_OPENS[key] = entry
    entry["count"] += 1
    try:
        info = os.stat(path)
        entry["inodes"].add((info.st_dev, info.st_ino))
    except OSError:
        pass
    return key


def _clear_pending_lock_open(key):
    entry = _PENDING_LOCK_OPENS.get(key)
    if entry is None:
        return
    entry["count"] -= 1
    if entry["count"] <= 0:
        del _PENDING_LOCK_OPENS[key]


def _iter_open_fds():
    """Fd numbers currently open in this process (best effort).

    Round 13: the fallback range starts at 0, not 3. With
    stdin (or stdout/stderr) closed, a lock open can return
    fd 0, 1, or 2, and the pending sweep must see those
    numbers too. Round 14: the fallback covers every
    descriptor number the process can hold — up to the
    RLIMIT_NOFILE hard limit (capped at 2**22), not 1024 —
    so a duplicate dup'ed to fd 1024 or above is swept too.
    """
    try:
        return [int(name) for name in os.listdir("/proc/self/fd")]
    except (OSError, ValueError):
        try:
            soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
        except (OSError, ValueError):
            return range(0, 65536)
        upper = hard if hard != resource.RLIM_INFINITY else soft
        if upper == resource.RLIM_INFINITY:
            upper = 65536
        upper = max(min(int(upper), 1 << 22), 1024)
        return range(0, upper)


def _sweep_pending_lock_fds(closed_fds):
    """Close child fds referencing lock opens pending at fork.

    Round 12: covers the open->register window. Any fd whose
    (st_dev, st_ino) matches a pending lock path's recorded
    inode or its current inode is a duplicate of a lock open
    that was in flight when the fork copied the fd table; the
    child closes it so it can never strand the lock after the
    parent dies. Fds the child opens after the reset are
    unaffected (the pending records are cleared by the reset).
    Round 13: matching descriptors are closed at EVERY
    number, including 0-2 — with stdin closed the lock open
    returns fd 0, and skipping the standard descriptors
    stranded the lock exactly like an untracked duplicate.
    Round 14: without /proc/self/fd the fallback probes up
    to the RLIMIT_NOFILE hard limit, so descriptors at 1024
    and above are covered too.
    Only fds whose inode matches a pending lock inode are
    closed, so a genuine stdin/stdout/stderr (never a lock
    directory inode) is untouched.
    """
    if not _PENDING_LOCK_OPENS:
        return
    targets = set()
    for path, entry in list(_PENDING_LOCK_OPENS.items()):
        targets.update(entry["inodes"])
        try:
            info = os.stat(path)
            targets.add((info.st_dev, info.st_ino))
        except OSError:
            pass
    if not targets:
        return
    for fd in _iter_open_fds():
        if fd in closed_fds:
            continue
        try:
            info = os.fstat(fd)
        except OSError:
            continue
        if (info.st_dev, info.st_ino) in targets:
            closed_fds.add(fd)
            _close_inherited_flock_fd(fd)


def _close_inherited_flock_fd(fd):
    """Close a fork-inherited flock duplicate in the child (round 10).

    ``flock`` locks ride the open file description, which fork
    shares between parent and child. Closing the child's duplicate
    fd therefore does NOT release a live parent's hold (the parent's
    fd still references the description), but it stops the child
    from keeping the lock alive after the parent dies — a child
    that merely drops the reference would block forever on its own
    acquisition. Only ``os.close`` is used, never ``LOCK_UN``:
    an explicit unlock through any fd of the shared description
    would release the parent's hold.
    """
    if type(fd) is int and fd >= 0:
        try:
            os.close(fd)
        except OSError:
            pass


def _do_fork_reset():
    """Reset routing/build/fixture state in a forked child."""
    global _ROUTE_INSTALL_LOCK, _FORK_PID
    # Round 14: the revocation commit guard is thread-local
    # state the child inherits from the forking thread. The
    # child never inherits the parent's commit section — a
    # fork inside the guard must not make the child's first
    # fresh marker write look reentrant.
    if "_REVOCATION_COMMIT_LOCAL" in globals():
        globals()["_REVOCATION_COMMIT_LOCAL"].active = False
    # Round 67: a forked child never inherits the parent's
    # operation-scoped recovery ledger (its fd-root map names
    # parent descriptors); the child starts with no ledger.
    if "_OP_LEDGER" in globals():
        globals()["_OP_LEDGER"].set(None)
    # Close in-flight lock duplicates FIRST (round 11): an fd
    # opened but not yet flocked/registered at fork time is
    # tracked in _INFLIGHT_FLOCK_FDS, so the child closes its
    # duplicate before anything can reuse the fd number. The
    # closed set is threaded through the registry/fixture closes
    # below so no fd number is closed twice in one reset.
    # Round 12: sweep pending lock opens FIRST — an fd the
    # kernel opened before Python registered it is untracked,
    # but its lock path was recorded pending before the open,
    # so the sweep closes the duplicate by inode.
    closed_fds = set()
    _sweep_pending_lock_fds(closed_fds)
    _PENDING_LOCK_OPENS.clear()
    for fd in list(_INFLIGHT_FLOCK_FDS):
        if fd not in closed_fds:
            closed_fds.add(fd)
            _close_inherited_flock_fd(fd)
    _INFLIGHT_FLOCK_FDS.clear()
    # The revocation-lock registry (round 12) has the same fork
    # hazard: the child never inherits a marker-write hold.
    if "_REVOCATION_LOCK_REGISTRY" in globals():
        for entry in list(globals().get("_REVOCATION_LOCK_REGISTRY", {}).values()):
            if type(entry) is dict and entry.get("fd") not in closed_fds:
                _close_inherited_flock_fd(entry.get("fd"))
        globals()["_REVOCATION_LOCK_REGISTRY_LOCK"] = threading.Lock()
        globals()["_REVOCATION_LOCK_REGISTRY"] = {}
    _ROUTE_INSTALL_LOCK = threading.Lock()
    _ROUTE_STATE["fork_gen"] = _ROUTE_STATE.get("fork_gen", 0) + 1
    try:
        del _ROUTE.dir
    except AttributeError:
        pass
    # Inherited section nesting is void in the child: clearing the
    # stack makes every inherited section's exit a no-op.
    _ROUTE.stack = []
    for owner, name, original in reversed(_ROUTE_STATE.get("saved") or []):
        try:
            setattr(owner, name, original)
        except Exception:
            pass
    _ROUTE_STATE["saved"] = []
    _ROUTE_STATE["installed"] = False
    _ROUTE_STATE["count"] = 0
    _ROUTE_STATE["pid"] = os.getpid()
    _FORK_PID = os.getpid()
    # The build-lock registry lock has the same fork hazard: a child
    # must never wait on a registry lock held by a dead parent
    # thread, and it never inherits the parent's build-lock hold.
    # Round 10: inherited build flock duplicates are CLOSED in the
    # child (see ``_close_inherited_flock_fd``), not merely dropped.
    if "_BUILD_REGISTRY_LOCK" in globals():
        for entry in list(globals().get("_BUILD_REGISTRY", {}).values()):
            if type(entry) is dict and entry.get("fd") not in closed_fds:
                _close_inherited_flock_fd(entry.get("fd"))
        globals()["_BUILD_REGISTRY_LOCK"] = threading.Lock()
        globals()["_BUILD_REGISTRY"] = {}
    # Consent-lock state has the same hazard per fixture instance:
    # reset depth/fd/lock on every live fixture so the child always
    # acquires its own flock before persisting.
    if "_reset_fixtures_after_fork" in globals():
        globals()["_reset_fixtures_after_fork"](closed_fds)


def _ensure_fork_fresh():
    """Self-reset if this process forked since state was initialized.

    Called FIRST at every public entry point — before touching the
    routing install lock, the build-lock registry mutex, any
    fixture lock, or loaded state — so fork safety never depends
    on at-fork hook ordering: an earlier-registered child hook
    that enters routing or a lock before this module's handler
    runs still observes system-default routing and fresh locks.
    The reset replaces lock objects without acquiring them, so it
    cannot block on a lock held by a thread that does not exist
    in the child.
    """
    if os.getpid() != _FORK_PID:
        _do_fork_reset()


def _reset_routing_after_fork():
    """At-fork handler: reset unless a lazy entry already did."""
    _ensure_fork_fresh()


if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_routing_after_fork)


def _routed_dir():
    _ensure_fork_fresh()
    return getattr(_ROUTE, "dir", None)


def _with_explicit_dir(args, kwargs, positional_dir_index):
    """Return (args, kwargs) with the routed dir forced when dir is unset."""
    routed = _routed_dir()
    if routed is None:
        return args, kwargs
    args = list(args)
    kwargs = dict(kwargs)
    if "dir" in kwargs:
        if kwargs["dir"] is None:
            kwargs["dir"] = routed
        return tuple(args), kwargs
    if len(args) > positional_dir_index:
        if args[positional_dir_index] is None:
            args[positional_dir_index] = routed
        return tuple(args), kwargs
    kwargs["dir"] = routed
    return tuple(args), kwargs


def _make_routed_tempdir_class(original):
    class _RoutedTemporaryDirectory(original):
        def __init__(self, *args, **kwargs):
            # TemporaryDirectory(suffix, prefix, dir, ...)
            args, kwargs = _with_explicit_dir(args, kwargs, 2)
            super().__init__(*args, **kwargs)

    return _RoutedTemporaryDirectory


def _make_routed_mkdtemp(original):
    def _routed_mkdtemp(*args, **kwargs):
        # mkdtemp(suffix, prefix, dir)
        args, kwargs = _with_explicit_dir(args, kwargs, 2)
        return original(*args, **kwargs)

    return _routed_mkdtemp


def _make_routed_named_tempfile(original):
    def _routed_named_tempfile(*args, **kwargs):
        # NamedTemporaryFile(mode, buffering, encoding, newline,
        # suffix, prefix, dir, ...)
        args, kwargs = _with_explicit_dir(args, kwargs, 6)
        return original(*args, **kwargs)

    return _routed_named_tempfile


def _install_temp_routing():
    """Install explicit-dir wrappers; refcounted, leaf-lock guarded."""
    _ensure_fork_fresh()
    with _ROUTE_INSTALL_LOCK:
        if _ROUTE_STATE["installed"]:
            _ROUTE_STATE["count"] += 1
            return
        saved = []
        # Publish the restore list before the first swap: a fork
        # mid-install leaves the child a list covering exactly the
        # attributes already swapped (each entry is appended before
        # its setattr, and restoring an unswapped entry is a no-op).
        _ROUTE_STATE["saved"] = saved
        _ROUTE_STATE["installed"] = True
        _ROUTE_STATE["pid"] = os.getpid()
        _ROUTE_STATE["count"] = 1

        def swap(owner, name, wrapper):
            saved.append((owner, name, getattr(owner, name)))
            setattr(owner, name, wrapper)

        swap(tempfile, "TemporaryDirectory",
             _make_routed_tempdir_class(tempfile.TemporaryDirectory))
        swap(tempfile, "mkdtemp", _make_routed_mkdtemp(tempfile.mkdtemp))
        swap(tempfile, "NamedTemporaryFile",
             _make_routed_named_tempfile(tempfile.NamedTemporaryFile))
        # Production modules that did ``from tempfile import
        # TemporaryDirectory`` hold their own name; wrap each one so
        # the exercised path is covered wherever it was imported.
        for module in list(sys.modules.values()):
            if module is None or not getattr(module, "__name__", "").startswith("opg."):
                continue
            current = getattr(module, "TemporaryDirectory", None)
            if current is not None and isinstance(current, type):
                swap(module, "TemporaryDirectory", _make_routed_tempdir_class(current))


def _uninstall_temp_routing():
    _ensure_fork_fresh()
    with _ROUTE_INSTALL_LOCK:
        if not _ROUTE_STATE["installed"]:
            _ROUTE_STATE["count"] = 0
            return
        _ROUTE_STATE["count"] -= 1
        if _ROUTE_STATE["count"] > 0:
            return
        for owner, name, original in reversed(_ROUTE_STATE["saved"]):
            setattr(owner, name, original)
        _ROUTE_STATE["saved"] = []
        _ROUTE_STATE["installed"] = False


@contextlib.contextmanager
def _inventoried_tempdir(work_dir):
    """Route production temp directories into inventoried scratch.

    Production case verification (opg/captured_policy_case.py) copies
    the trace, receipt, and termination record into a
    ``TemporaryDirectory`` with no explicit ``dir=``; the paired-pack
    publisher and preview support stage the same way. Inside this
    section those calls receive ``dir=work_dir/tmp`` explicitly (see
    the routing contract above), so every raw verification copy lands
    inside the session inventory while ``tempfile.tempdir`` and
    ``TMPDIR`` stay untouched for every other thread. Sections nest
    (the innermost directory wins) and run concurrently on different
    threads without observing each other's scratch.
    """
    _ensure_fork_fresh()
    tmp_dir = Path(work_dir) / "tmp"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp_dir.chmod(0o700)
    _install_temp_routing()
    previous = getattr(_ROUTE, "dir", None)
    _ROUTE.dir = str(tmp_dir)
    # Capture the section token only once this process owns the
    # section (after install): a fork during install resumes here
    # in the child with the child's generation and a cleared
    # ``previous``, while a fork during the yield leaves a stale
    # token whose exit must be a no-op.
    token = object()
    stack = getattr(_ROUTE, "stack", None)
    if stack is None:
        stack = _ROUTE.stack = []
    stack.append(token)
    entry_gen = _ROUTE_STATE.get("fork_gen", 0)
    entry_pid = os.getpid()
    try:
        yield tmp_dir
    finally:
        stack = getattr(_ROUTE, "stack", None) or []
        if token not in stack or entry_gen != _ROUTE_STATE.get("fork_gen", 0) \
                or entry_pid != os.getpid():
            # Inherited section in a forked child: routing was
            # already reset at fork. Never restore the parent's
            # saved target and never adjust the child's refcount.
            pass
        else:
            stack.remove(token)
            if previous is None:
                try:
                    del _ROUTE.dir
                except AttributeError:
                    pass
            else:
                _ROUTE.dir = previous
            _uninstall_temp_routing()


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


# Build-lock registry, keyed by pilot root: one reentrant in-process
# hold per root, backed by the cross-process .pilot-build.lock flock.
_BUILD_REGISTRY = {}
_BUILD_REGISTRY_LOCK = threading.Lock()

# Revocation-lock registry (round 12), keyed by pilot root: one
# reentrant in-process hold per root, backed by the cross-process
# state-directory flock. Marker decision+write serializes under
# this flock so overlapping cooperating retries can never
# truncate evidence another writer just made durable; the
# consent flock is deliberately not taken here, so a marker
# still lands while a publisher holds the consent flock.
_REVOCATION_LOCK_REGISTRY = {}
_REVOCATION_LOCK_REGISTRY_LOCK = threading.Lock()

# Round 13 reentrancy exclusion: the revocation flock is
# reentrant per thread (registry RLock), so a same-thread
# nested retry could complete between an outer retry's final
# validation and its truncating open, and the outer truncation
# then downgraded the nested writer's durable evidence. The
# truncation/rename commit section therefore runs under this
# thread-local guard: final re-validation and the destructive
# step are one guarded section, and a reentrant marker write
# arriving inside it is refused (fail closed) instead of
# completing evidence the outer writer would tear. A nested
# retry that completes BEFORE the guarded section is caught
# by the guarded re-validation (durable -> re-sync only; a
# different evidence day -> the decision restarts), so no
# truncation ever proceeds on a validation that predates
# another completed retry.
_REVOCATION_COMMIT_LOCAL = threading.local()


@contextlib.contextmanager
def _revocation_commit_guard():
    """Exclude same-thread reentrant marker writes during commit."""
    if getattr(_REVOCATION_COMMIT_LOCAL, "active", False):
        raise RuntimeError(
            "reentrant revocation write during marker commit")
    _REVOCATION_COMMIT_LOCAL.active = True
    try:
        yield
    finally:
        _REVOCATION_COMMIT_LOCAL.active = False


def _revocation_commit_active():
    return bool(getattr(_REVOCATION_COMMIT_LOCAL, "active", False))


# Unique receipt temp names (round 13): a nested writer in
# the same thread must never share the outer writer's temp
# path, so each receipt publication takes a fresh suffix.
_RECEIPT_TEMP_COUNTER = itertools.count()

# Live-fixture registry for fork reset: a child forked inside
# ``_locked()`` inherits the parent's depth, RLock count, and flock
# fd (an open file description shared with the parent). The
# at-fork handler resets every live fixture so the child starts
# with depth 0, a fresh RLock, and no fd — it must acquire its own
# consent flock before persisting. Round 10: the inherited flock
# duplicate is CLOSED in the child (``_close_inherited_flock_fd``):
# closing the duplicate preserves a live parent's hold (the lock
# rides the shared open file description, still referenced by the
# parent) while ensuring the child cannot keep the lock alive —
# and block on its own acquisition — after the parent dies. An
# explicit ``LOCK_UN`` is never used on the duplicate: unlocking
# through the shared description would release the parent's hold.
_FIXTURE_REGISTRY = weakref.WeakSet()


def _reset_fixtures_after_fork(_already_closed=()):
    """Reset consent-lock state on every live fixture (at-fork)."""
    pid = os.getpid()
    for fixture in list(_FIXTURE_REGISTRY):
        try:
            if getattr(fixture, "_consent_lock_fd", None) not in _already_closed:
                _close_inherited_flock_fd(
                    getattr(fixture, "_consent_lock_fd", None))
            fixture._lock = threading.RLock()
            fixture._depth = 0
            fixture._consent_lock_fd = None
            fixture._lock_pid = pid
        except Exception:
            pass

# Recipients and sharing scopes are opaque IDs only. Anything
# path-like, token-shaped (64 hex, the seat-token shape), or equal to
# a session/recording/actor identifier is refused before it can reach
# disk state, a receipt filename, or a notification.
_OPAQUE_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_TOKEN_SHAPE_RE = re.compile(r"[0-9a-f]{64}\Z")
DELETION_SCOPES = ("raw", "derived")


class _RevokedDuringCommit(Exception):
    """A revocation marker landed during publish commit phases."""



class _RecoveryLedger:
    """Operation-scoped recovery ledger (round 67, Sol r56).

    One ledger is created fresh per discard operation, owned
    by the fixture, and reached only through the operation's
    own call chain via a context variable — never stored on
    the class, never passed as an argument through wrapped
    callables, and never reachable from an exception payload.
    Locations enter only as exact ``str`` values computed by
    fixture code from fixture-known path components at the
    moment the fixture establishes the location on disk;
    caller objects are never stored and no caller callback
    runs at record or render time. The ledger dies with the
    operation: no process-lifetime registry retains signals,
    causes, or tracebacks.

    Entry kinds: ``abs`` (a self-contained fixture-built
    string), ``rel`` (a tree-relative rename-claim path),
    ``claimabs`` (an absolute rename-claim path), ``staged``
    (``rel`` + newline + staged path, for a preserved staged
    entry), ``dir`` (an established staging-directory path),
    and ``diru`` (a staging-directory path whose verification
    failed). Fixture code discards an entry when the location
    is provably gone; a frozen snapshot renders the
    diagnostic.
    """

    __slots__ = ("_entries", "_seq", "_frozen", "_fd_roots",
                 "_roots", "established_root")

    def __init__(self):
        self._entries = []
        self._seq = 0
        self._frozen = False
        self._fd_roots = {}
        # Fixture-registered roots bounding absolute
        # entries: an absolute location outside every
        # registered root is never recorded, so even a
        # caller that somehow holds the ledger cannot
        # inject an arbitrary absolute location.
        self._roots = set()
        # Exact-str quarantine root, set only when a root
        # restore establishes that the tree remains there.
        self.established_root = None

    def register_root(self, text):
        if type(text) is str and text:
            self._roots.add(text)

    def _under_root(self, text):
        if not self._roots:
            return True
        for root in self._roots:
            prefix = root if root.endswith("/") else root + "/"
            if text == root or text.startswith(prefix):
                return True
        return False

    def record(self, kind, text):
        if self._frozen:
            return
        if type(text) is not str or kind not in (
                "rel", "claimabs", "staged", "dir", "diru"):
            return
        if kind == "rel":
            if not text or text.startswith("/") or ".." in (
                    text.split("/")):
                return
            # A tree-relative claim is established only
            # inside a directory the fixture holds open:
            # its parent must be a registered relative
            # descriptor root.
            rel_roots = {
                root_text for root_kind, root_text
                in self._fd_roots.values() if root_kind == "rel"}
            if rel_roots:
                parent = text.rpartition("/")[0] or "."
                if parent not in rel_roots:
                    return
        elif kind == "staged":
            _rel, sep, staged_path = text.partition("\n")
            if not sep or not self._under_root(staged_path):
                return
        elif not self._under_root(text):
            return
        for entry in self._entries:
            if entry[1] == kind and entry[2] == text:
                return
        self._seq += 1
        self._entries.append([self._seq, kind, text])

    def discard(self, kind, text):
        self._entries = [
            entry for entry in self._entries
            if not (entry[1] == kind and entry[2] == text)]

    def mark(self):
        return self._seq

    def since(self, mark):
        return tuple((kind, text) for seq, kind, text
                     in self._entries if seq > mark)

    def entries(self):
        return tuple((kind, text) for _seq, kind, text
                     in self._entries)

    def snapshot(self):
        self._frozen = True
        return self.entries()

    def register_fd(self, fd, kind, root_text):
        if type(fd) is int and type(root_text) is str:
            self._fd_roots[fd] = (kind, root_text)

    def unregister_fd(self, fd):
        self._fd_roots.pop(fd, None)

    def claim_entry(self, fd, name):
        """Ledger entry for a claim ``name`` inside ``fd``.

        ``name`` is a single path component computed by
        fixture code (a destination name or a token cleanup
        name); the root comes from the fixture's own
        registration of the held directory descriptor, so an
        absolute or escaping name can never override the
        established root. An unregistered descriptor (a
        direct helper call outside an operation) yields the
        bare name for the signal message only.
        """
        if type(name) is not str or not name or "/" in name \
                or name in (".", ".."):
            return None
        root = self._fd_roots.get(fd)
        if root is None:
            return ("claimabs", name)
        kind, root_text = root
        if kind == "rel":
            rel = name if root_text in ("", ".") \
                else root_text + "/" + name
            return ("rel", rel)
        return ("claimabs", root_text + "/" + name)

    def record_claim(self, fd, name):
        entry = self.claim_entry(fd, name)
        if entry is not None:
            self.record(*entry)
        return entry

    def discard_claim(self, fd, name):
        entry = self.claim_entry(fd, name)
        if entry is not None:
            self.discard(*entry)
        return entry


_OP_LEDGER = contextvars.ContextVar(
    "opg_recovery_ledger", default=None)


class ConsentFixture:
    """Disk-backed executable form of the consent/retention rules.

    Consent, binding, deletion, and clock state live on disk in the
    pilot tree (``state/<session>.json``, receipt-safe: opaque IDs,
    scopes, digests, and dates only — never recording IDs, actor IDs,
    seat tokens, or local paths; forbidden identifiers persist only
    as digests so recipient validation survives raw deletion).
    Locking follows one global order — build lock (a dedicated
    lock directory), then consent flock (the pilot root
    directory itself), then the temp-routing install leaf lock —
    with directory-fd flock acquisition that lock-file
    replacement cannot split. Consent state is re-read from disk whenever
    the consent flock is acquired and written back before it is
    released; revocations and deletion records persist write-ahead,
    before any file is deleted, so a withdrawal in another process
    preempts an in-flight build at its commit-time consent recheck,
    and a fresh fixture on the same root recovers bindings and
    journals from disk alone.
    """

    # Round 63 (Sol r52 Part B defect 2): the
    # unraisable-hook guard state lives on this
    def __init__(self, root):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.day = 0
        self.records = {}
        self.inventory = {}
        # Lock ordering is global and acyclic: build lock first, then
        # the consent flock, then the temp-routing install leaf lock.
        # The revocation flock (round 12) is a leaf held only during
        # marker decision+write, never while acquiring consent/build.
        # The build lock serializes builder runs and every operation
        # that sweeps build leftovers; the consent flock guards disk
        # consent state and is held only for short critical sections
        # (gate checks, commit, deletion, withdrawal write-ahead), so
        # a withdrawal can persist its revocation while a builder is
        # still running and the publisher's commit re-read refuses.
        self._lock = threading.RLock()
        self._depth = 0
        self._consent_lock_fd = None
        self._lock_pid = os.getpid()
        _FIXTURE_REGISTRY.add(self)
        # Every receipt emission is recorded with its exact bytes, so the
        # identifier scan is tied to emission, not to a directory layout.
        self.emitted_receipts = []
        self._preload()

    def _preload(self):
        """Best-effort load of on-disk state; never blocks construction.

        Every operation reloads state under the flock anyway, so a
        contended preload is skipped rather than queued: a fresh
        withdrawal process must be able to record its revocation
        marker (see ``withdraw``) while a publisher holds the flock,
        instead of blocking in construction before the marker lands.
        """
        _ensure_fork_fresh()
        lock_path = self.root / ".pilot.lock"
        # Round 12: record the pending open BEFORE os.open so a
        # fork in the open->register window inherits a duplicate
        # the child's pending sweep closes by inode.
        pending = _record_pending_lock_open(self.root)
        pid_before = os.getpid()
        try:
            fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY)
        except OSError:
            _clear_pending_lock_open(pending)
            return
        if os.getpid() != pid_before:
            # Forked during the open: the child's reset already
            # closed the duplicate; never flock the stale number.
            _ensure_fork_fresh()
            return
        # Round 11: register before flock/inode checks so a fork
        # in this window inherits a tracked duplicate the child's
        # fork reset closes (see _INFLIGHT_FLOCK_FDS).
        _INFLIGHT_FLOCK_FDS.add(fd)
        _clear_pending_lock_open(pending)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return
            try:
                if self._lock_still_current(fd, lock_path):
                    self._load_all()
            finally:
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)
            _INFLIGHT_FLOCK_FDS.discard(fd)

    # -- cross-process locks + disk state -------------------------------
    # Round 9 lock invariant: the flock rides a DIRECTORY fd, never
    # a lock file. The consent flock is the pilot root directory
    # itself; the build flock is a dedicated lock directory
    # (``.pilot-build.lock.d``) holding a ``lock`` file so the
    # directory cannot be rmdir'd while in use. External
    # unlink+recreate of a lock FILE therefore cannot split the
    # lock: a second holder queues on the same directory flock
    # while the first holder mutates, so canonical state is never
    # written by two holders concurrently — there is no
    # check-then-act syscall gap for lock-file replacement.
    # Canonical replaces/renames additionally run relative to
    # pinned directory fds (``dir_fd``), so path-component
    # replacement cannot redirect them. Holders still verify the
    # lock directory's inode (held fd vs path) at section entry
    # and before mutations, failing closed if the lock directory
    # itself was renamed/replaced. Honest bound: renaming or
    # replacing the pilot root directory (or recursively deleting
    # a lock directory) is an operator-level tree replacement
    # outside the modeled external action (lock-file
    # unlink/recreate); inode verification detects it at entry
    # and before mutations, and a root rename at the exact
    # syscall instant of a pinned mutation remains possible for a
    # non-cooperating actor with write access to the parent —
    # cooperating holders can never split among themselves.
    @staticmethod
    def _lock_still_current(fd, lock_path):
        """True while the held directory fd is still the path's inode."""
        try:
            held = os.fstat(fd)
            current = os.stat(Path(lock_path).parent)
        except OSError:
            return False
        return (held.st_dev, held.st_ino) == (current.st_dev, current.st_ino)

    @staticmethod
    def _acquire_flock(lock_path):
        """Flock the directory containing ``lock_path``.

        The lock file is created for observability only; mutual
        exclusion rides the directory fd, so replacing the lock
        file can never admit a second holder. The fd is
        registered in ``_INFLIGHT_FLOCK_FDS`` immediately after
        ``os.open`` — before ``flock`` and the inode checks — so
        a fork inside the acquisition window inherits a tracked
        duplicate the child's fork reset closes (round 11);
        registration transfers to the caller's registry on
        success. After the flock
        lands, the held directory inode (``fstat``) must still be
        the inode the directory path names (``stat``), verified
        with two consecutive stats; a directory replacement inside
        the check window releases and retries onto the current
        directory. An unlink gap at ``stat`` is likewise retried,
        never raised to the caller.
        """
        lock_path = Path(lock_path)
        lock_dir = lock_path.parent
        lock_dir.mkdir(parents=True, exist_ok=True)
        pending_file = _record_pending_lock_open(lock_path)
        try:
            os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
        except OSError:
            pass
        finally:
            _clear_pending_lock_open(pending_file)
        for _attempt in range(50):
            # Round 12: record the pending open BEFORE os.open.
            # A fork after the kernel opens the fd but before
            # Python registers it inherits a duplicate the
            # child's pending sweep closes by inode, closing
            # the open->register window round 11 left open.
            pending = _record_pending_lock_open(lock_dir)
            pid_before = os.getpid()
            try:
                fd = os.open(lock_dir, os.O_RDONLY | os.O_DIRECTORY)
            except FileNotFoundError:
                _clear_pending_lock_open(pending)
                continue
            if os.getpid() != pid_before:
                # Forked during the open and this process is the
                # child resuming acquisition: the fork reset
                # already closed the duplicate (and cleared the
                # pending record), so re-open fresh instead of
                # flocking a stale fd number.
                _ensure_fork_fresh()
                continue
            # Round 11: register the fd BEFORE flock and the inode
            # checks. A fork anywhere in this window inherits a
            # tracked duplicate; the child's fork reset closes it,
            # so the child can never strand an untracked locked
            # duplicate and self-block after the parent dies.
            # Registration transfers to the caller's registry
            # (build entry / consent fd) on success.
            _INFLIGHT_FLOCK_FDS.add(fd)
            _clear_pending_lock_open(pending)
            try:
                fcntl.flock(fd, fcntl.LOCK_EX)
                held = os.fstat(fd)
                current_inode = None
                for _check in range(2):
                    try:
                        current = os.stat(lock_dir)
                    except FileNotFoundError:
                        current_inode = None
                        break
                    current_inode = (current.st_dev, current.st_ino)
                    if (held.st_dev, held.st_ino) != current_inode:
                        break
                if current_inode is not None and (held.st_dev, held.st_ino) == current_inode:
                    return fd
                fcntl.flock(fd, fcntl.LOCK_UN)
            except BaseException:
                # Close BEFORE discarding the registration: a
                # fork between discard and close would inherit
                # an untracked duplicate.
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                raise
            os.close(fd)
            _INFLIGHT_FLOCK_FDS.discard(fd)
        raise OSError(f"lock directory {lock_dir} repeatedly replaced")

    @contextlib.contextmanager
    def _build_locked(self):
        """Hold the build lock (always before the consent flock).

        Serializes builder runs and leftover sweeps across threads,
        fixture instances, and processes. Reentrant within one
        process (a builder may itself withdraw); a forked child never
        inherits the parent's hold — its registry entry is pid-keyed
        and starts fresh, so it queues on the real flock.
        """
        # Pid check FIRST, before the registry mutex: a child
        # entering here from an earlier at-fork hook must never
        # block on a registry lock held by a dead parent thread.
        _ensure_fork_fresh()
        root_key = str(self.root)
        with _BUILD_REGISTRY_LOCK:
            entry = _BUILD_REGISTRY.get(root_key)
            if entry is None or entry["pid"] != os.getpid():
                # Defensive (the fork reset normally cleared the
                # registry): close any inherited flock duplicate —
                # closing it preserves a live parent's hold and
                # stops this child keeping the lock alive after
                # the parent dies (round 10).
                if entry is not None:
                    _close_inherited_flock_fd(entry.get("fd"))
                entry = {"pid": os.getpid(), "rlock": threading.RLock(),
                         "depth": 0, "fd": None}
                _BUILD_REGISTRY[root_key] = entry
        entry_pid = os.getpid()
        with entry["rlock"]:
            if entry["depth"] > 0:
                entry["depth"] += 1
                try:
                    yield
                finally:
                    if os.getpid() == entry_pid:
                        entry["depth"] -= 1
                    # else: inherited section exiting in a forked
                    # child; the registry was reset at fork.
                return
            lock_path = self.root / ".pilot-build.lock.d" / "lock"
            fd = self._acquire_flock(lock_path)
            # Re-verify at section entry: a replacement landing
            # after acquisition must not let this section run under
            # a dead inode while another holder locks the current
            # one; release and re-acquire (queueing) instead.
            for _attempt in range(50):
                if self._lock_still_current(fd, lock_path):
                    break
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                fd = self._acquire_flock(lock_path)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                raise OSError(f"lock file {lock_path} repeatedly replaced")
            entry["fd"] = fd
            # Registration transfers from the in-flight set to the
            # build registry (round 11); the fork reset closes it
            # from the registry from here on.
            _INFLIGHT_FLOCK_FDS.discard(fd)
            entry["depth"] = 1
            try:
                yield
            finally:
                if os.getpid() == entry_pid:
                    entry["depth"] = 0
                    entry["fd"] = None
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)
                # else: inherited section exiting in a forked
                # child — the fork reset already closed the
                # child's duplicate; the local fd number may
                # have been reused since, so never unlock or
                # close it again here.

    def _reset_lock_state_if_forked(self):
        """Reset inherited consent-lock state after fork (defense in depth).

        The at-fork handler already resets every live fixture; this
        pid check covers any fixture the handler could not see. The
        inherited flock duplicate is closed (round 10): closing it
        preserves a live parent's hold while preventing this child
        from keeping the lock alive after the parent dies.
        """
        _ensure_fork_fresh()
        if getattr(self, "_lock_pid", None) != os.getpid():
            _close_inherited_flock_fd(
                getattr(self, "_consent_lock_fd", None))
            self._lock = threading.RLock()
            self._depth = 0
            self._consent_lock_fd = None
            self._lock_pid = os.getpid()

    def _verify_locks_current(self, what):
        """Fail closed unless every held lock directory is still current.

        Called immediately before every state-mutating operation
        (state replace, journal write/replace, artifact rename or
        removal, journal unlink). The flock rides directory fds,
        so lock-file replacement cannot split the lock; this check
        covers the stronger external action of renaming/replacing
        a lock directory itself. Locks this fixture does not
        currently hold are skipped.
        """
        _ensure_fork_fresh()
        consent_fd = getattr(self, "_consent_lock_fd", None)
        if consent_fd is not None and not self._lock_still_current(
                consent_fd, self.root / ".pilot.lock"):
            raise OSError(
                f"consent lock directory replaced during critical section; "
                f"refusing {what} under a stale lock")
        entry = _BUILD_REGISTRY.get(str(self.root))
        if (entry is not None and entry.get("pid") == os.getpid()
                and entry.get("fd") is not None
                and not self._lock_still_current(
                    entry["fd"], self.root / ".pilot-build.lock.d" / "lock")):
            raise OSError(
                f"build lock directory replaced during critical section; "
                f"refusing {what} under a stale lock")

    def _rename_checked(self, source, target):
        """Rename relative to pinned directory fds, locks verified.

        The rename runs with ``dir_fd`` pinned to the source and
        target parent directories (opened and inode-verified
        inside the critical section), so replacing a path
        component cannot redirect the mutation; combined with the
        directory flock, no second holder can mutate concurrently.
        """
        self._verify_locks_current(f"rename {source} -> {target}")
        source, target = Path(source), Path(target)
        src_fd = os.open(source.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            dst_fd = os.open(target.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                self._verify_locks_current(f"rename {source} -> {target}")
                for fd, parent in ((src_fd, source.parent),
                                   (dst_fd, target.parent)):
                    held = os.fstat(fd)
                    current = os.stat(parent)
                    if (held.st_dev, held.st_ino) != (current.st_dev,
                                                      current.st_ino):
                        raise OSError(
                            f"rename parent {parent} replaced during "
                            f"critical section; refusing rename")
                os.rename(source.name, target.name,
                          src_dir_fd=src_fd, dst_dir_fd=dst_fd)
            finally:
                os.close(dst_fd)
        finally:
            os.close(src_fd)

    def _remove_tree_checked(self, path):
        """Remove only while the held lock inodes are still current."""
        self._verify_locks_current(f"removal of {path}")
        self._remove_tree(path)

    @contextlib.contextmanager
    def _locked(self):
        """Hold the consent flock; reload state on entry, persist on exit.

        Fork safety (rounds 8-10): a child forked inside this
        section inherits depth, RLock count, and the flock fd. The
        at-fork reset (plus the pid check here) zeroes that state
        and closes the child's inherited flock duplicate — closing
        the duplicate preserves a live parent's hold (the lock
        rides the shared open file description) while ensuring the
        child cannot keep the lock alive after the parent dies —
        so the child's first ``_locked()`` acquires its own flock,
        blocking while the parent holds it, instead of persisting
        lock-free at inherited depth. Exiting an inherited section
        in the child is a no-op: it neither persists nor unlocks,
        and it does not close the local fd number again (the reset
        already closed the duplicate; the number may be reused).
        """
        self._reset_lock_state_if_forked()
        entry_pid = os.getpid()
        with self._lock:
            if self._depth > 0:
                self._depth += 1
                try:
                    yield
                finally:
                    if os.getpid() == entry_pid:
                        # Persist at every nesting level: the flock
                        # is held throughout, so a reentrant
                        # withdrawal is durable (and visible to the
                        # commit-time disk re-read) before the outer
                        # operation continues.
                        self._persist_all()
                        self._depth -= 1
                    # else: inherited section exiting in a forked
                    # child — lock state was reset at fork; do not
                    # persist under the parent's hold.
                return
            lock_path = self.root / ".pilot.lock"
            fd = self._acquire_flock(lock_path)
            # Re-verify at section entry (see _build_locked): a
            # lock-file replacement after acquisition releases and
            # re-acquires onto the current inode before any state
            # is loaded or mutated.
            for _attempt in range(50):
                if self._lock_still_current(fd, lock_path):
                    break
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                fd = self._acquire_flock(lock_path)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                raise OSError(f"lock file {lock_path} repeatedly replaced")
            # Load under the verified lock, then verify once more:
            # a replacement landing during the load releases and
            # re-acquires (reloading) instead of entering the
            # section on a dead inode.
            for _attempt in range(50):
                self._consent_lock_fd = fd
                # Registration transfers from the in-flight set to
                # the fixture consent fd (round 11).
                _INFLIGHT_FLOCK_FDS.discard(fd)
                self._depth = 1
                try:
                    self._load_all()
                except BaseException:
                    self._depth = 0
                    self._consent_lock_fd = None
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)
                    raise
                if self._lock_still_current(fd, lock_path):
                    break
                self._depth = 0
                self._consent_lock_fd = None
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                fd = self._acquire_flock(lock_path)
            else:
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)
                _INFLIGHT_FLOCK_FDS.discard(fd)
                raise OSError(f"lock file {lock_path} repeatedly replaced")
            try:
                try:
                    yield
                finally:
                    if os.getpid() == entry_pid:
                        self._depth = 0
                        try:
                            # Fail-closed: mutations already made (a
                            # revocation, a binding) persist even if
                            # the operation raised.
                            self._persist_all()
                        finally:
                            fcntl.flock(fd, fcntl.LOCK_UN)
                    # else: inherited outermost section exiting in
                    # a forked child — never persist or unlock, and
                    # do not close the local fd number again (the
                    # fork reset already closed the duplicate;
                    # closing it preserved the parent's hold).
            finally:
                self._consent_lock_fd = None
                if os.getpid() == entry_pid:
                    os.close(fd)

    def _state_dir(self):
        return self.root / "state"

    def _state_path(self, session_id):
        return self._state_dir() / f"{session_id}.json"

    # -- durable revocation markers (withdrawal write-ahead) ------------
    def _revocation_marker_path(self, session_id, role):
        return self._state_dir() / f"{session_id}.revoked-{role}"

    @staticmethod
    def _fsync_dir(path):
        """Fsync a directory, raising on any failure (fail closed).

        Directory-entry durability is part of every write-ahead
        guarantee here (revocation markers, state replacement,
        journal replacement): a swallowed fsync failure would let
        a storage crash lose the directory entry while the caller
        believed the write durable. Failures therefore propagate;
        the guarantee itself is bounded by storage honoring fsync.
        """
        # Round 28 (Sol r27 defect 3, audit):
        # O_DIRECTORY makes a non-directory
        # substituted at the path fail closed
        # instead of blocking the open (a
        # writerless FIFO at the path would hang
        # a plain read-only open).
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)

    @staticmethod
    def _marker_checksum(session_id, role, day):
        return hashlib.sha256(
            f"{session_id}|{role}|{day}".encode()).hexdigest()

    @classmethod
    def _marker_payload_bytes(cls, session_id, role, day):
        """The canonical marker record bytes for one revocation."""
        return (json.dumps(
            {"session_id": session_id, "role": role, "day": day,
             "complete": True,
             "checksum": cls._marker_checksum(session_id, role, day)},
            sort_keys=True) + "\n").encode()

    @staticmethod
    def _witness_checksum(session_id, role, day, marker_sha256):
        return hashlib.sha256(
            f"{session_id}|{role}|{day}|{marker_sha256}".encode()).hexdigest()

    @classmethod
    def _witness_payload_bytes(cls, session_id, role, day):
        """Witness record bytes binding the exact marker content.

        Round 10: the witness carries the full revocation record
        (session, role, day) plus ``marker_sha256``, the SHA-256
        of the canonical marker bytes it attests, and a checksum
        over all of them. A reader can therefore validate the
        witness standalone — its checksum binds the marker
        content it claims was fsynced — and can require a present
        marker's actual bytes to hash to the attested digest.
        """
        marker_sha256 = hashlib.sha256(
            cls._marker_payload_bytes(session_id, role, day)).hexdigest()
        return (json.dumps(
            {"session_id": session_id, "role": role, "day": day,
             "complete": True, "marker_sha256": marker_sha256,
             "checksum": cls._witness_checksum(
                 session_id, role, day, marker_sha256)},
            sort_keys=True) + "\n").encode()

    @staticmethod
    def _receipt_checksum(session_id, role, day, witness_sha256):
        return hashlib.sha256(
            f"{session_id}|{role}|{day}|{witness_sha256}".encode()).hexdigest()

    @classmethod
    def _receipt_payload_bytes(cls, session_id, role, day):
        """Sync-receipt record bytes binding the exact witness content.

        Round 12: the receipt is written only after the witness
        file fsync and directory fsync have both succeeded, and
        it binds the SHA-256 of the canonical witness bytes. A
        reader therefore has explicit evidence the witness sync
        completed: a complete witness whose fsync failed has no
        receipt and stays pending, and a retry must re-sync
        before any destructive action may rely on durability.
        Round 13: the receipt reaches its path only by rename
        after its own content fsync succeeded, so a receipt
        whose sync failed is never visible to any reader.
        """
        witness_sha256 = hashlib.sha256(
            cls._witness_payload_bytes(session_id, role, day)).hexdigest()
        return (json.dumps(
            {"session_id": session_id, "role": role, "day": day,
             "complete": True, "witness_sha256": witness_sha256,
             "checksum": cls._receipt_checksum(
                 session_id, role, day, witness_sha256)},
            sort_keys=True) + "\n").encode()

    def _revocation_receipt_path(self, session_id, role):
        path = self._revocation_marker_path(session_id, role)
        return path.with_name(path.name + ".durable.synced")

    @contextlib.contextmanager
    def _revocation_locked(self):
        """Hold the revocation flock (state-directory flock).

        Round 12: marker decision+write serializes under this
        flock so overlapping cooperating retries cannot
        interleave a stale truncation decision with another
        writer's completed durable evidence. The consent flock
        is never taken here and this flock is never held while
        acquiring the consent or build locks, so a marker still
        lands while a publisher holds the consent flock and no
        lock inversion is introduced. Reentrant within one
        process via the registry (a nested same-thread call
        re-validates before truncating instead of deadlocking),
        except inside a marker commit section (round 13): a
        reentrant call arriving while the outer writer is
        between its final re-validation and its truncation or
        receipt rename is refused, so the outer truncation can
        never tear evidence a nested retry just completed.
        """
        _ensure_fork_fresh()
        root_key = str(self.root)
        with _REVOCATION_LOCK_REGISTRY_LOCK:
            entry = _REVOCATION_LOCK_REGISTRY.get(root_key)
            if entry is None or entry["pid"] != os.getpid():
                if entry is not None:
                    _close_inherited_flock_fd(entry.get("fd"))
                entry = {"pid": os.getpid(), "rlock": threading.RLock(),
                         "depth": 0, "fd": None}
                _REVOCATION_LOCK_REGISTRY[root_key] = entry
        entry_pid = os.getpid()
        with entry["rlock"]:
            if entry["depth"] > 0:
                if _revocation_commit_active():
                    # Round 13: reentrancy is excluded from the
                    # truncation path. The outer writer is in
                    # its guarded commit section; a nested
                    # retry completing here would be torn by
                    # the outer truncation, downgrading durable
                    # evidence. Refuse (fail closed) — the
                    # outer writer finishes the evidence and
                    # the nested caller may retry.
                    raise RuntimeError(
                        "reentrant revocation write during "
                        "marker commit")
                entry["depth"] += 1
                try:
                    yield
                finally:
                    if os.getpid() == entry_pid:
                        entry["depth"] -= 1
                return
            state_dir = self._state_dir()
            created_dir = not state_dir.is_dir()
            fd = self._acquire_flock(state_dir / ".revocation.lock")
            entry["fd"] = fd
            entry["depth"] = 1
            try:
                if created_dir:
                    # The state directory's own entry must be
                    # durable too.
                    self._fsync_dir(state_dir.parent)
                yield
            finally:
                if os.getpid() == entry_pid:
                    entry["depth"] = 0
                    entry["fd"] = None
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    os.close(fd)
                    _INFLIGHT_FLOCK_FDS.discard(fd)

    @staticmethod
    def _fsync_file_in_place(path):
        """Fsync one file in place; return the synced identity.

        The returned ``(st_dev, st_ino)`` comes from ``fstat``
        on the descriptor that was fsynced, so a caller can
        later verify the inode it synced is still the inode
        in place (round 16 identity binding).
        """
        fd = os.open(path, os.O_RDWR, 0o600)
        try:
            os.fsync(fd)
            stat = os.fstat(fd)
            return (stat.st_dev, stat.st_ino)
        finally:
            os.close(fd)

    @staticmethod
    def _write_file_fsync(fd, payload):
        view = memoryview(payload)
        while view:
            view = view[os.write(fd, view):]
        os.fsync(fd)

    def _evidence_paths(self, session_id, role):
        path = self._revocation_marker_path(session_id, role)
        return (path, path.with_name(path.name + ".durable"),
                self._revocation_receipt_path(session_id, role))

    def _sync_revocation_evidence(self, session_id, role):
        """Fsync marker, witness, and receipt in place (no rewrite).

        Writer-side re-sync used by marker recording: fsyncs
        every evidence file present, then the state
        directory, and returns ``{path: (st_dev, st_ino)}``
        for the descriptors fsynced. Reader-side
        confirmation (``_role_revocation_durable_confirmed``)
        does not rely on this return value: round 17 holds
        each synced descriptor open across the whole
        confirmation and compares held-descriptor signatures
        against the paths in place, so an evidence file
        replaced after its fsync — even byte-identically —
        cannot inherit another inode's durability.
        """
        identities = {}
        for evidence in self._evidence_paths(session_id, role):
            if evidence.is_file():
                identities[evidence] = self._fsync_file_in_place(evidence)
        self._fsync_dir(self._state_dir())
        return identities

    def _record_revocation_marker(self, session_id, role):
        """Durably record withdrawal intent before any state write.

        Ordering (rounds 8-9): the role is validated before any
        file is created (an invalid role never creates a marker);
        then a complete marker record (session, role, day, and a
        checksum over them) is created and written, the marker
        file is fsynced, and its directory is fsynced. Only after
        that directory fsync succeeds — the marker entry is now
        durable — is a durability witness (``<marker>.durable``)
        written, file-fsynced, and directory-fsynced, and only
        after the witness sync succeeds is a sync receipt
        (``<marker>.durable.synced``, round 12) written to a
        temporary file, fsynced, and renamed into place only
        after its content sync succeeded (round 13), followed
        by a directory fsync for the rename. A fsync failure
        at any step raises
        and the withdrawal fails closed (the operator retries;
        the retry re-syncs). Recorded as the very first step of
        withdrawal — before the consent flock is taken and before
        any state temp write — so a process kill at any later cut
        leaves a marker every later gate refuses on. Markers,
        witnesses, and receipts are never removed, and session
        IDs are never recycled. The guarantee is bounded by
        storage honoring fsync.

        Repeat withdrawal is crash-monotonic (rounds 11-13): a
        retry never downgrades durable evidence, including
        under overlapping cooperating retries. The whole
        decision+write serializes under the revocation flock
        (``_revocation_locked``) and re-validates the evidence
        state after acquiring it, before any truncation, so a
        retry never truncates evidence another writer just
        made durable. Each truncation (and the receipt
        rename) runs in a guarded commit section whose
        re-validation immediately precedes the destructive
        step and which refuses same-thread reentrant retries
        (round 13): a nested retry completing before the
        section is caught by its re-validation (durable
        evidence is only re-synced; a drifted evidence day
        restarts the decision), and one arriving inside the
        section fails closed instead of completing evidence
        the outer writer would tear — no truncation proceeds
        on a validation that predates another completed
        retry. If the existing evidence already validates as
        durable, the retry only re-syncs it in place.
        Otherwise the retry preserves the validated
        receipt's day (or witness's, or a complete marker's)
        instead of stamping a new day, and rewrites only bytes
        that actually differ — a byte-identical file is fsynced
        in place, never truncated — so a crash anywhere in the
        retry leaves evidence at least as strong as it found
        it: durable stays durable, and pending stays pending
        until the witness fsync and its renamed receipt land.
        """
        if role not in SEATS:
            raise ValueError(f"withdrawal role must be one of {SEATS}")
        with self._revocation_locked():
            try:
                self._record_revocation_marker_locked(session_id, role)
            except BaseException:
                # Best-effort monotonic repair: a step that
                # raised after landing a truncation re-validates
                # and restores the strongest evidence (e.g. the
                # witness's day) before propagating. A real
                # process kill runs no repair, but flock
                # serialization ensures a kill alone cannot
                # downgrade: the killed writer held the flock,
                # so no other writer had made the evidence
                # durable ahead of its truncation.
                try:
                    self._record_revocation_marker_locked(session_id, role)
                except BaseException:
                    pass
                raise

    def _evidence_day(self, session_id, role):
        """The day the current validated evidence records imply.

        The validated receipt's day wins, then the witness's,
        then a complete marker's (round 11 day preservation);
        None when no record validates.
        """
        receipt_record = self._read_receipt_record(
            session_id, role,
            self._revocation_receipt_path(session_id, role))
        if receipt_record is not None:
            return receipt_record["day"]
        path = self._revocation_marker_path(session_id, role)
        witness_record = self._read_witness_record(
            session_id, role, path.with_name(path.name + ".durable"))
        if witness_record is not None:
            return witness_record["day"]
        marker_record = self._read_marker_record(session_id, role, path)
        if marker_record is not None:
            return marker_record["day"]
        return None

    def _write_evidence_file(self, session_id, role, path, payload, day):
        """Write one marker/witness file monotonically.

        Returns ``"durable"`` when guarded re-validation finds
        the evidence already durable (the caller re-syncs and
        stops), ``"restart"`` when the evidence day drifted
        under this writer (another retry completed first; the
        caller restarts its decision), else ``"written"``.

        A byte-identical file is fsynced in place, never
        truncated (round 11). Otherwise the final
        re-validation and the truncating open run as one
        guarded commit section (round 13): reentrant
        same-thread retries are refused inside it, and a
        retry that completed before it is caught by the
        re-validation — durable evidence is never truncated,
        and a drifted day restarts the decision instead of
        tearing the other writer's records. No truncation
        proceeds on a validation that predates another
        completed retry.
        """
        try:
            existing = path.read_bytes()
        except OSError:
            existing = None
        if existing == payload:
            self._fsync_file_in_place(path)
            return "written"
        with _revocation_commit_guard():
            if self._role_revocation_durable(session_id, role):
                return "durable"
            implied = self._evidence_day(session_id, role)
            if implied is not None and implied != day:
                return "restart"
            fd = os.open(path, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
            try:
                self._write_file_fsync(fd, payload)
            finally:
                os.close(fd)
        return "written"

    def _write_receipt_file(self, session_id, role, receipt, payload, day):
        """Publish the sync receipt atomically with its sync.

        Round 13: the receipt is written to a temporary file,
        fsynced, and renamed into place only after its
        content sync (and a directory fsync) succeeded, then
        the directory is fsynced again for the rename. A
        receipt whose content sync failed therefore never
        becomes visible at the receipt path. Round 14: the
        rename's own directory sync runs inside the guarded
        commit section, and its failure never unlinks the
        renamed receipt — visibility precedes directory-sync
        durability, so unlinking would race readers and could
        undo a nested retry that already synced the evidence.
        Instead the writer re-validates the receipt and
        retries the directory sync once; if it still fails,
        the receipt stays in place as unconfirmed evidence
        and the writer fails closed. Destructive readers
        confirm durability with their own syncs before acting
        (``_role_revocation_durable_confirmed``), so a sync
        failure leaves copies intact. Returns ``"durable"`` /
        ``"restart"`` / ``"written"`` like
        ``_write_evidence_file``. A byte-identical receipt
        already in place is fsynced in place (its rename
        already happened after a successful content sync).
        """
        try:
            existing = receipt.read_bytes()
        except OSError:
            existing = None
        if existing == payload:
            self._fsync_file_in_place(receipt)
            self._fsync_dir(self._state_dir())
            return "written"
        state_dir = self._state_dir()
        # Sweep stale receipt temps from dead writers (this
        # writer holds the revocation flock, so no live
        # cooperating writer owns them); temps from this
        # process may be an outer writer's in-progress file
        # and are left alone.
        own_prefix = f".{receipt.name}.tmp-{os.getpid()}-"
        try:
            for stale in state_dir.glob(f".{receipt.name}.tmp-*"):
                if not stale.name.startswith(own_prefix):
                    try:
                        stale.unlink()
                    except OSError:
                        pass
        except OSError:
            pass
        temp = state_dir / (
            f".{receipt.name}.tmp-{os.getpid()}-"
            f"{threading.get_ident()}-{next(_RECEIPT_TEMP_COUNTER)}")
        fd = os.open(temp, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
        try:
            self._write_file_fsync(fd, payload)
        finally:
            os.close(fd)
        # Content sync completed above; make the temp entry
        # durable, then rename into visibility.
        self._fsync_dir(state_dir)
        with _revocation_commit_guard():
            if self._role_revocation_durable(session_id, role):
                try:
                    temp.unlink()
                except OSError:
                    pass
                return "durable"
            implied = self._evidence_day(session_id, role)
            if implied is not None and implied != day:
                try:
                    temp.unlink()
                except OSError:
                    pass
                return "restart"
            os.replace(temp, receipt)
            try:
                self._fsync_dir(state_dir)
            except OSError:
                # Round 14: the rename is visible but its
                # directory entry is not yet durable. Never
                # unlink the receipt: a reader may already
                # have confirmed it durable with its own
                # syncs, and a nested retry may have synced
                # the entry — unlinking would downgrade
                # durable evidence. Re-validate and retry
                # the directory sync once; a still-failing
                # sync leaves the receipt in place as
                # unconfirmed evidence and fails closed.
                if not self._role_revocation_durable(session_id, role):
                    raise
                self._fsync_dir(state_dir)
        return "written"

    def _record_revocation_marker_locked(self, session_id, role):
        """Marker decision+write; caller holds the revocation flock."""
        state_dir = self._state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        path = self._revocation_marker_path(session_id, role)
        witness = path.with_name(path.name + ".durable")
        receipt = self._revocation_receipt_path(session_id, role)
        # The decision restarts whenever a guarded write
        # reports the evidence day drifted (round 13): a
        # retry that completed first is adopted, never torn.
        for _attempt in range(5):
            # Re-validate after acquiring the flock, before
            # any truncation (round 12): evidence another
            # writer just made durable is only re-synced,
            # never rewritten.
            if self._role_revocation_durable(session_id, role):
                self._sync_revocation_evidence(session_id, role)
                return
            implied = self._evidence_day(session_id, role)
            day = implied if implied is not None else self.day
            result = self._write_evidence_file(
                session_id, role, path,
                self._marker_payload_bytes(session_id, role, day), day)
            if result == "durable":
                self._sync_revocation_evidence(session_id, role)
                return
            if result == "restart":
                continue
            # Marker entry durable only after this succeeds.
            self._fsync_dir(state_dir)
            # Durability witness: created strictly after the
            # marker's directory fsync completed, so a
            # validated witness proves the marker entry
            # already survived to durable storage. The
            # witness record binds the exact marker bytes
            # (round 10, ``_witness_payload_bytes``); readers
            # validate it — an empty, torn, or mismatched
            # witness proves nothing.
            result = self._write_evidence_file(
                session_id, role, witness,
                self._witness_payload_bytes(session_id, role, day), day)
            if result == "durable":
                self._sync_revocation_evidence(session_id, role)
                return
            if result == "restart":
                continue
            self._fsync_dir(state_dir)
            # Sync receipt (rounds 12-13): published only
            # after the witness file fsync and directory
            # fsync above both succeeded, via rename after
            # its own content sync, so its validated
            # presence is explicit evidence both syncs
            # completed. A witness whose fsync failed has no
            # receipt and stays pending; a receipt whose
            # content sync failed never becomes visible, and
            # one whose rename directory sync failed stays
            # visible but unconfirmed until a reader's syncs
            # succeed (round 14).
            result = self._write_receipt_file(
                session_id, role, receipt,
                self._receipt_payload_bytes(session_id, role, day), day)
            if result == "durable":
                self._sync_revocation_evidence(session_id, role)
                return
            if result == "restart":
                continue
            return
        if self._role_revocation_durable(session_id, role):
            self._sync_revocation_evidence(session_id, role)
            return
        raise OSError(
            "revocation evidence kept changing under retry; "
            "withdrawal fails closed")

    def _read_marker_record(self, session_id, role, path=None):
        """The validated marker record at ``path``, or None.

        A record is valid only as a complete checksummed record
        for exactly this session and role; anything else (empty,
        torn, mismatched) is not a marker record at all.
        """
        if path is None:
            path = self._revocation_marker_path(session_id, role)
        try:
            payload = json.loads(path.read_text())
        except (ValueError, OSError, RecursionError):
            return None
        if (type(payload) is dict
                and payload.get("session_id") == session_id
                and payload.get("role") == role
                and type(payload.get("day")) is int
                and payload.get("complete") is True
                and payload.get("checksum") == self._marker_checksum(
                    session_id, role, payload["day"])):
            return payload
        return None

    def _marker_complete(self, session_id, role, path=None):
        """True only for a file holding a complete, checksummed record."""
        return self._read_marker_record(session_id, role, path) is not None

    def _read_witness_record(self, session_id, role, path):
        """The validated witness record at ``path``, or None.

        Round 10 witness validation: the witness must itself be a
        complete record for this session and role whose
        ``marker_sha256`` equals the SHA-256 of the canonical
        marker bytes for its own (session, role, day) and whose
        checksum covers that digest. An empty or torn witness,
        or one whose checksum does not bind the marker content
        it attests, validates to None and proves nothing. The
        checksum is public corruption detection, not
        authentication: a correctly checksummed witness
        fabricated on its own — without the marker fsync
        sequence ever running — also validates, so fabrication
        of the witness alone is outside the crash/tear bound
        (see ``_role_revocation_durable``).
        """
        try:
            payload = json.loads(path.read_text())
        except (ValueError, OSError, RecursionError):
            return None
        if not (type(payload) is dict
                and payload.get("session_id") == session_id
                and payload.get("role") == role
                and type(payload.get("day")) is int
                and payload.get("complete") is True
                and type(payload.get("marker_sha256")) is str):
            return None
        expected_marker_sha256 = hashlib.sha256(
            self._marker_payload_bytes(
                session_id, role, payload["day"])).hexdigest()
        if payload["marker_sha256"] != expected_marker_sha256:
            return None
        if payload.get("checksum") != self._witness_checksum(
                session_id, role, payload["day"], expected_marker_sha256):
            return None
        return payload

    def _read_receipt_record(self, session_id, role, path):
        """The validated sync-receipt record at ``path``, or None.

        Round 12: the receipt must itself be a complete record
        for this session and role whose ``witness_sha256``
        equals the SHA-256 of the canonical witness bytes for
        its own (session, role, day) and whose checksum covers
        that digest. The receipt is written only after the
        witness fsync succeeds, so a validated receipt is
        explicit evidence the witness sync completed; a witness
        whose fsync failed has no receipt and proves nothing.
        Like the witness checksum, this is public corruption
        detection, not authentication (see
        ``_role_revocation_durable``).
        """
        try:
            payload = json.loads(path.read_text())
        except (ValueError, OSError, RecursionError):
            return None
        if not (type(payload) is dict
                and payload.get("session_id") == session_id
                and payload.get("role") == role
                and type(payload.get("day")) is int
                and payload.get("complete") is True
                and type(payload.get("witness_sha256")) is str):
            return None
        expected_witness_sha256 = hashlib.sha256(
            self._witness_payload_bytes(
                session_id, role, payload["day"])).hexdigest()
        if payload["witness_sha256"] != expected_witness_sha256:
            return None
        if payload.get("checksum") != self._receipt_checksum(
                session_id, role, payload["day"], expected_witness_sha256):
            return None
        return payload

    def _role_revocation_durable(self, session_id, role):
        """True when one seat's revocation durability is established.

        Durable requires a *validated* witness (round 10) AND
        a validated sync receipt (round 12): the witness
        record's checksum must bind the marker content it
        attests, and the receipt — published by rename only
        after the witness fsync and its own content fsync
        succeeded (round 13) — must bind the witness's
        actual bytes. A complete witness whose fsync failed
        has no receipt and is pending, never durable, and a
        receipt whose content sync failed never became
        visible. This is the visibility classification: a
        receipt renamed into place whose directory sync then
        failed also validates here, so destructive actions
        additionally require sync confirmation by the acting
        reader (``_role_revocation_durable_confirmed``,
        round 14). When
        the marker file is present, its record must be
        complete and its actual bytes must hash to the
        witness's attested ``marker_sha256`` — an empty, torn,
        or mismatched witness or receipt, or a marker that
        does not match the witness, is at most pending. A
        validated witness+receipt alone (marker file absent)
        is durable: the witness carries the full record and is
        created only after the marker entry is durable, so
        deleting the marker afterwards cannot un-revoke the
        seat. Threat-model bound, stated honestly (rounds
        11-12): the public checksums detect corruption and
        tearing; they are not MACs and cannot authenticate the
        writer. Correctly checksummed witness+receipt records
        fabricated on their own validate as durable even if
        the fsync sequence never ran, and a writer fabricating
        all files consistently is likewise undetectable. The
        evidence therefore proves the fsync sequence completed
        only against crash/tear failures among cooperating
        processes; fabrication of the witness or receipt alone
        (or of all files) is excluded from the bound — that is
        the modeled threat.
        """
        path = self._revocation_marker_path(session_id, role)
        witness = path.with_name(path.name + ".durable")
        witness_record = self._read_witness_record(session_id, role, witness)
        if witness_record is None:
            return False
        receipt_record = self._read_receipt_record(
            session_id, role, self._revocation_receipt_path(session_id, role))
        if receipt_record is None:
            return False
        if receipt_record["day"] != witness_record["day"]:
            return False
        try:
            witness_bytes = witness.read_bytes()
        except OSError:
            return False
        if (hashlib.sha256(witness_bytes).hexdigest()
                != receipt_record["witness_sha256"]):
            return False
        if path.is_file():
            marker_record = self._read_marker_record(session_id, role, path)
            if marker_record is None:
                return False
            if marker_record["day"] != witness_record["day"]:
                return False
            try:
                marker_bytes = path.read_bytes()
            except OSError:
                return False
            return (hashlib.sha256(marker_bytes).hexdigest()
                    == witness_record["marker_sha256"])
        return True

    @staticmethod
    def _fsync_held_evidence(path, fd):
        """Fsync one held evidence descriptor (round 17 seam).

        Confirmation fsyncs through the descriptor it holds
        open for identity comparison, never through a fresh
        open: the synced descriptor is the held descriptor.
        ``path`` names the evidence file for fault-injection
        seams in tests.
        """
        os.fsync(fd)

    @staticmethod
    def _evidence_signature(stat_result):
        """Identity signature binding an evidence inode and its entry.

        ``(st_dev, st_ino)`` names the inode; ``st_nlink``
        and ``st_ctime_ns`` change on every link or unlink,
        and ``st_size``/``st_mtime_ns`` change on every
        content write — so a signature taken before the
        directory fsync and compared after it detects a
        name removed and restored (even by hardlink to the
        same inode) inside the sync window: the restored
        entry was created after the fsync covered the
        directory and its durability was never established.
        """
        return (stat_result.st_dev, stat_result.st_ino, stat_result.st_nlink,
                stat_result.st_size, stat_result.st_mtime_ns,
                stat_result.st_ctime_ns)

    @staticmethod
    def _evidence_entry_signature(path):
        """lstat signature binding the directory entry itself.

        Round 18: comparing the path's followed stat
        against the held descriptor binds the *target*
        inode, so replacing a symlink entry with a new
        symlink to the same inode left every compared
        field unchanged and confirmation inherited a sync
        that never covered the replacement entry. The
        entry signature therefore comes from ``lstat`` —
        the entry's own device, inode, mode, link count,
        size, and times, plus its link target when it is
        a symlink — so any entry replacement changes the
        signature. Returns ``None`` when the name is
        absent; other errors propagate (fail closed).
        """
        try:
            entry = os.lstat(path)
        except FileNotFoundError:
            return None
        target = os.readlink(path) if stat.S_ISLNK(entry.st_mode) else None
        return (entry.st_dev, entry.st_ino, entry.st_mode,
                entry.st_nlink, entry.st_size, entry.st_mtime_ns,
                entry.st_ctime_ns, target)

    def _role_revocation_durable_confirmed(self, session_id, role):
        """Visibility-durable AND sync-confirmed by this reader.

        Round 14: a renamed receipt is visible before its
        directory entry is durable, so visibility alone cannot
        authorize destructive action — a storage crash could
        still lose the entry after copies were destroyed. The
        acting reader therefore establishes durability itself
        and only a successful confirmation returns True; any
        sync failure is pending — refuse, destroy nothing.

        Round 17 confirmation order (Sol r16): verify
        presence, identity, and content; fsync the evidence
        files; fsync the directory; re-verify presence,
        identity, and content. Every synced descriptor is
        held open across the whole confirmation and the
        path's stat is compared against the held
        descriptor's fstat signature, so a deleted evidence
        file's inode cannot be reused by a recreated file
        while confirmation runs, and a name removed and
        restored by hardlink inside the directory-sync
        window changes the signature (link count and change
        time) even though the inode is the same — the
        restored entry was never covered by the sync. A
        required evidence name (witness, receipt, and the
        marker when present at first verification) absent
        at any stage fails confirmation; missing evidence
        is never skipped. An evidence file that appears
        only after the first verification likewise fails
        until a fresh confirmation covers it. Confirmation
        binds identity at confirmation time; a replacement
        landing after a successful confirmation but before
        the destructive act is outside the check-then-act
        window and is contract-acceptable for cooperating
        writers that preserve confirmed evidence (Sol r16
        bound ruling) — the false confirmations this order
        excludes all occur before confirmation returns.

        Round 18 (Sol r17): the first verification is the
        presence snapshot itself. Confirmation opens and
        holds every evidence file present at that moment —
        the marker included — and records the presence
        set with each entry's lstat signature before any
        content validation runs, so a marker removed
        immediately after a content validation is still
        held and its disappearance fails confirmation; any
        presence change (appearance or disappearance) by
        the final verification fails. Evidence paths must
        be regular files by lstat: a symlink at an
        evidence path fails confirmation as pending, and
        the held comparison binds the directory entry
        itself (lstat signature, link target included),
        so replacing an entry — even with a symlink to
        the same inode — changes the signature and fails.

        Round 19 (Sol r18): a single ordered presence scan
        has a scan-order window — a marker restored while
        the scan checks the witness, after the marker's
        own check already passed, confirmed with the
        marker present and unheld. Presence verification
        therefore closes with two consecutive identical
        presence scans (the second in reverse order, so
        the first-checked name is re-checked last) and a
        closing directory listing as the literal last
        observation: an appearance or disappearance at
        any point during the closing verification —
        including mid-scan — breaks the identical scans
        or the listing and fails confirmation.

        Round 20 (Sol r19): the round-19 listing verified
        names only, so an evidence inode substituted
        after the reverse scan checked it — while that
        scan checked the witness — left both scans and
        the listing in agreement and confirmed an inode
        that was never synced. The closing verification
        therefore re-verifies full identity, not just
        presence: two consecutive full identity scans
        (every entry signature plus each held
        descriptor's identity cross-checked against the
        path) must agree, and the closing directory
        listing is identity-bearing — it binds each
        evidence name to the inode number the directory
        itself reports — as the literal last observation.
        A substitution at any point during closing
        changes an entry signature, a held-identity
        cross-check, or a listed inode and fails
        confirmation.

        Round 21 (Sol r20B): inode zero means unknown
        and never matches — a listing fallback and a
        held identity both reporting zero confirmed an
        unverified inode — and identity is re-verified
        after the listing as the literal last
        observation, because a buffered listing can
        supply the old inode while the receipt is
        replaced before enumeration finishes.

        Round 22 (Sol r21): the round-21 scan read all
        path signatures before the held checks, so a
        witness replaced after its final fstat, while
        the receipt was still being checked, confirmed
        against stale signatures. Verification is now
        interleaved per file (entry signature, held
        fstat cross-check, entry re-read as that
        file's last observation) across three agreeing
        scans, and the whole closing verification is
        bracketed by the state directory's identity
        signature: any entry creation, removal, or
        rename during the bracket changes the
        directory signature and fails confirmation, so
        a replacement landing after its file's unit in
        the last scan is still caught. An fstat error
        fails closed.

        Round 23 (Sol r22 defect 4): the bracket does
        not observe an in-place rewrite, which changes
        a file's signature without changing the
        directory's. The post-listing verification
        therefore runs three rotations, each ending
        with a different file's unit, all required to
        agree; a rewrite landing during any rotation
        is observed by a later rotation's unit for
        that file.

        Round 24 (Sol r23 defect 3): a file's cutoff
        is its unit in the final rotation, and that
        per-file observation cutoff is not the
        post-confirmation bound. A rewrite landing
        after that unit — while the remaining units
        and the directory bracket check still run —
        can escape detection while confirmation is
        still running; the bracket observes entry
        changes, not in-place rewrites. The
        post-confirmation bound governs only after
        confirmation succeeds. Restoring the original
        bytes between rotations (an ABA rewrite) is
        caught whenever the signature's change or
        modification time moved; if both writes leave
        all sampled metadata equal, rotation agreement
        cannot detect it.
        """
        marker, witness, receipt = self._evidence_paths(session_id, role)
        held = {}
        try:
            # Stage 1 (first verification): snapshot the
            # presence set from lstat, then open and hold
            # every present evidence file. A name removed
            # between the snapshot and its open fails the
            # open; a name present in the snapshot is held
            # for the whole confirmation.
            presence = {}
            for path in (marker, witness, receipt):
                signature = self._evidence_entry_signature(path)
                if signature is not None:
                    presence[path] = signature
            if witness not in presence or receipt not in presence:
                return False
            for path, signature in presence.items():
                if not stat.S_ISREG(signature[2]):
                    return False
            for path, signature in presence.items():
                fd = os.open(path, os.O_RDWR | os.O_NOFOLLOW, 0o600)
                held[path] = fd
                opened = os.fstat(fd)
                if (opened.st_dev, opened.st_ino) != signature[:2]:
                    return False
            fd_signatures = {path: self._evidence_signature(os.fstat(fd))
                             for path, fd in held.items()}

            def presence_unchanged():
                # The presence set and every entry and held
                # descriptor signature must match stage 1:
                # a name that appeared, disappeared, or was
                # replaced — by hardlink, recreation, or
                # symlink — fails confirmation. Round 19:
                # one ordered scan is not enough — a marker
                # restored while the scan checks the
                # witness lands after the marker's own
                # check and slips through. Verification
                # therefore requires two consecutive
                # identical presence scans, the second in
                # reverse order so the first-checked name
                # is re-checked last, and closes with a
                # directory listing as the literal last
                # observation: any appearance or
                # disappearance during the closing
                # verification breaks the identical scans
                # or the listing and fails confirmation.
                # Round 20: names alone cannot close the
                # verification — a receipt inode substituted
                # after the reverse scan checked it, while
                # that scan checked the witness, left both
                # scans and the name listing in agreement.
                # Each scan is therefore a full identity
                # scan: entry signatures plus every held
                # descriptor's fstat signature and its
                # identity cross-checked against the path's
                # entry. The closing listing binds each
                # evidence name to the inode number the
                # directory reports for it, so a
                # substitution at any point during closing
                # changes a signature, a cross-check, or a
                # listed inode and fails confirmation.
                # Round 21: inode zero is unknown and never
                # matches, and identity is re-verified
                # after the listing as the literal last
                # observation, so a replacement landing
                # while a buffered listing enumerates
                # still fails.
                def scan(order):
                    # Round 22 (Sol r21 defect 3): the
                    # round-21 scan read every path
                    # signature before checking any held
                    # descriptor, so a witness replaced
                    # after its held check — while the
                    # receipt descriptor was still being
                    # checked — left every comparison
                    # equal against the stale signatures
                    # and confirmed an unsynced inode.
                    # Each file is therefore verified
                    # interleaved as one unit: its entry
                    # signature, its held descriptor's
                    # fstat signature and identity
                    # cross-check, then its entry
                    # signature again — the per-file
                    # re-read is that file's last
                    # observation in the scan, and a
                    # replacement landing anywhere inside
                    # the unit changes one of the three
                    # observations. An fstat error (EIO
                    # included) propagates and fails
                    # confirmation closed.
                    signatures = {}
                    for path in order:
                        entry = self._evidence_entry_signature(path)
                        if path in held:
                            held_stat = os.fstat(held[path])
                            if (self._evidence_signature(held_stat)
                                    != fd_signatures[path]):
                                return None
                            if entry is None or entry[:2] != (
                                    held_stat.st_dev,
                                    held_stat.st_ino):
                                return None
                            if held_stat.st_ino == 0:
                                return None
                            if (self._evidence_entry_signature(path)
                                    != entry):
                                return None
                        signatures[path] = entry
                    return signatures

                def matches(signatures):
                    return signatures is not None and all(
                        signatures[path] == presence.get(path)
                        for path in (marker, witness, receipt))

                # Round 22: interleaving alone still
                # leaves the window after a file's unit
                # in the final scan, while a later file
                # is checked. The closing verification
                # is therefore bracketed by the state
                # directory's own identity signature
                # (device, inode, mtime, ctime): any
                # entry creation, removal, or rename
                # inside the directory during the
                # bracket — including a replacement
                # landing after its file's unit in the
                # last scan — changes the directory
                # signature and fails confirmation. An
                # in-place rewrite keeps the entry but
                # changes the file's own signature,
                # which the interleaved units and the
                # agreeing scans compare. The bracket
                # read after the closing scan is the
                # literal last observation.
                def directory_signature():
                    entry = os.stat(self._state_dir())
                    return (entry.st_dev, entry.st_ino,
                            entry.st_mtime_ns, entry.st_ctime_ns)

                bracket_start = directory_signature()
                first = scan((marker, witness, receipt))
                if not matches(first):
                    return False
                second = scan((receipt, witness, marker))
                if second != first or not matches(second):
                    return False
                listed = {}
                with os.scandir(self._state_dir()) as entries:
                    for entry in entries:
                        inode = entry.inode()
                        if inode == 0:
                            inode = entry.stat(
                                follow_symlinks=False).st_ino
                        listed[entry.name] = inode
                for path in (marker, witness, receipt):
                    if (path.name in listed) != (path in presence):
                        return False
                    if path in presence:
                        # Round 21 (Sol r20B defect 3): inode
                        # zero means unknown, never a match —
                        # a listing entry and a held identity
                        # both reporting zero confirmed an
                        # inode nobody verified. Unknown fails
                        # closed.
                        if listed[path.name] == 0 or presence[path][1] == 0:
                            return False
                        if listed[path.name] != presence[path][1]:
                            return False
                # Round 21: the listing is not the last word.
                # A buffered listing can supply the old inode
                # while the receipt is replaced before
                # enumeration finishes, so identity is
                # re-verified after the listing as the
                # literal last observation: a replacement
                # during enumeration changes an entry
                # signature or a held-identity cross-check
                # and fails confirmation.
                #
                # Round 23 (Sol r22 defect 4): a replacement
                # is an entry change the directory bracket
                # catches, but an in-place rewrite is not —
                # rewriting the receipt in place after its
                # unit in the (receipt, witness, marker)
                # closing scan, while the witness is being
                # checked, changes the receipt's signature
                # without changing the directory's, and no
                # later observation re-read it. The
                # post-listing verification therefore runs
                # three rotations, each ending with a
                # different file as its last unit, and
                # requires all three to agree with the
                # earlier scans: a rewrite landing during
                # any rotation is observed by that file's
                # unit in a later rotation (or in its own
                # unit, where the re-read follows the held
                # check). Per-file cutoff, stated honestly
                # (round 24, Sol r23 defect 3): a file's
                # final observation is its unit in the
                # last rotation, and that per-file
                # observation cutoff is not the
                # post-confirmation bound. An in-place
                # rewrite landing after that unit, during
                # the remaining units of the last
                # rotation and the directory bracket
                # check, can escape detection while
                # confirmation is still running — the
                # bracket observes entry changes, not
                # in-place rewrites. The
                # post-confirmation bound governs only
                # after confirmation succeeds. The normal
                # retry writer in any case guards against
                # truncating already-durable evidence. An
                # ABA rewrite restoring the original
                # bytes between rotations is caught
                # whenever the signature's change or
                # modification time moved; if both writes
                # leave all sampled metadata equal,
                # rotation agreement cannot detect it.
                closing = scan((receipt, witness, marker))
                if closing != second or not matches(closing):
                    return False
                for rotation in ((witness, marker, receipt),
                                 (marker, receipt, witness)):
                    rotated = scan(rotation)
                    if rotated != closing or not matches(rotated):
                        return False
                # Round 22: close the bracket. The
                # directory signature must be identical
                # to the one taken before the first
                # scan, so no entry was created,
                # removed, or renamed at any point
                # during the closing verification —
                # including after a file's interleaved
                # unit in the closing scan.
                if directory_signature() != bracket_start:
                    return False
                return True

            if not presence_unchanged():
                return False
            if not self._role_revocation_durable(session_id, role):
                return False
            # Stage 2: fsync the evidence files through the
            # held descriptors.
            for path, fd in held.items():
                self._fsync_held_evidence(path, fd)
            # Stage 3: the presence set must be unchanged
            # immediately before the directory fsync, so
            # the sync covers the entries confirmation
            # will rely on.
            if not presence_unchanged():
                return False
            # Stage 4: fsync the directory.
            self._fsync_dir(self._state_dir())
            # Stage 5: re-verify content, then presence and
            # identity as the final word. A presence or
            # identity change here — including a name
            # removed after the content re-validation, a
            # marker appearing mid-scan, or an evidence
            # inode replaced during the closing
            # verification — fails confirmation.
            if not self._role_revocation_durable(session_id, role):
                return False
            if not presence_unchanged():
                return False
            return True
        except OSError:
            return False
        finally:
            for fd in held.values():
                os.close(fd)

    def _revocation_state(self, session_id):
        """Reader contract for revocation markers: none/pending/durable.

        Rounds 9-10: pathname visibility alone is not durability.
        A visible marker whose writer's directory fsync is still
        pending (or failed) is *pending*: readers must refuse new
        releases and publishes (the safe direction) but must not
        take destructive or irreversible actions on it — no
        undo destroying copies, no deletion, no persisted
        revocation, no notifications — because a storage crash
        can still lose the marker entry. *Durable* requires a
        validated durability witness plus its sync receipt: a
        complete witness record whose checksum binds the exact
        marker bytes it attests, created only after the
        marker's directory fsync completed, with a present
        marker's bytes hashing to the attested digest, and a
        validated receipt binding the witness's actual bytes,
        renamed into place only after the witness fsync and
        the receipt's own content fsync succeeded
        (``_role_revocation_durable``). An empty, torn, or
        mismatched witness or receipt — including a complete
        witness whose fsync failed, which has no receipt, and
        a receipt whose content sync failed, which never became
        visible — is pending at most, never durable. This state
        is the visibility contract gates refuse on; destructive
        actions additionally sync-confirm durability themselves
        (``_revocation_durable``, round 14), because a renamed
        receipt is visible before its directory entry is
        durable. Destructive actions
        re-read the evidence under the consent flock before
        acting, and withdrawal additionally publishes
        durability under the flock (see ``withdraw``), which is
        what orders revocation against release confirmation. A
        torn or incomplete marker is pending (refuse, never
        destroy).
        """
        pending = False
        for role in SEATS:
            if self._role_revocation_durable(session_id, role):
                return "durable"
            path = self._revocation_marker_path(session_id, role)
            witness = path.with_name(path.name + ".durable")
            receipt = self._revocation_receipt_path(session_id, role)
            if path.is_file() or witness.is_file() or receipt.is_file():
                pending = True
        return "pending" if pending else "none"

    def _revocation_recorded(self, session_id):
        """True while any revocation marker is visible (pending or durable).

        This is the refusal predicate: gates, commit rechecks,
        and release refuse on pending and durable alike.
        Destructive actions must use ``_revocation_durable``.
        """
        return self._revocation_state(session_id) != "none"

    def _revocation_durable(self, session_id):
        """True only when revocation durability is confirmed.

        Destructive/irreversible actions (publish undo destroying
        copies, deletion, persisted revocation, notifications)
        require this, re-read under the consent flock. Round 14:
        confirmation is sync-based, not visibility-based — the
        reader fsyncs the evidence and its directory itself
        (``_role_revocation_durable_confirmed``), so a receipt
        whose writer's directory sync failed authorizes nothing
        until some reader's syncs succeed.
        """
        return any(
            self._role_revocation_durable_confirmed(session_id, role)
            for role in SEATS)

    @staticmethod
    def _trace_actor_digests(trace_path):
        """Digests of actor IDs named in a trace's frames.

        Actor IDs key the applied map and actor entries of every
        frame; deriving their digests from the trace keeps recipient
        validation effective even when the trial runner did not hand
        the fixture the join records.
        """
        digests = set()
        try:
            lines = Path(trace_path).read_text().splitlines()
        except OSError:
            return digests
        for line in lines:
            try:
                frame = json.loads(line)
            except (ValueError, RecursionError):
                continue
            if type(frame) is not dict:
                continue
            actor_ids = set()
            applied = frame.get("applied")
            if type(applied) is dict:
                actor_ids.update(applied)
            actors = frame.get("actors")
            if type(actors) is dict:
                actor_ids.update(actors)
            elif type(actors) is list:
                for entry in actors:
                    if type(entry) is dict:
                        actor_ids.update(entry.get(key) for key in ("actor", "id"))
                    elif type(entry) is str:
                        actor_ids.add(entry)
            for actor_id in actor_ids:
                if type(actor_id) is str and actor_id:
                    digests.add(hashlib.sha256(actor_id.encode()).hexdigest())
                    digests.add(hashlib.sha256(actor_id.lower().encode()).hexdigest())
        return digests

    # -- opaque-ID validation (recipients, scopes) ----------------------
    def _is_opaque_id(self, session_id, value):
        """True only for a receipt-safe opaque recipient/scope ID.

        Refuses non-strings, path-like values, seat-token-shaped
        values (64 hex), and anything equal to the session ID, the
        recording ID, an actor ID, or a seat token — none of those
        may ever be copied into state, receipts, or notifications.
        Identifier-shape checks are case-insensitive: an uppercase
        64-hex token or an uppercase session ID refuses exactly
        like its lowercase form (known identifiers are compared
        case-folded, and their digests are stored case-folded too),
        while a legitimate 64-character non-hex opaque ID remains
        acceptable.
        """
        if type(value) is not str or not _OPAQUE_ID_RE.fullmatch(value):
            return False
        lowered = value.lower()
        if ".." in value or _TOKEN_SHAPE_RE.fullmatch(lowered):
            return False
        if lowered == session_id.lower() or SESSION_ID_RE.fullmatch(lowered):
            return False
        inv = self.inventory.get(session_id) or {}
        forbidden = {inv.get("recording_id")}
        for joined in (inv.get("actors") or {}).values():
            forbidden.update((joined.get("actor"), joined.get("token")))
        if lowered in {item.lower() for item in forbidden if type(item) is str}:
            return False
        # Digests survive raw deletion and fixture restarts, when the
        # raw ticket/actors are no longer readable. Both the exact
        # and case-folded digests are checked (and stored), so an
        # uppercase variant of a known identifier still refuses
        # after the raw recording is gone.
        digests = inv.get("forbidden_digests") or set()
        return (hashlib.sha256(value.encode()).hexdigest() not in digests
                and hashlib.sha256(lowered.encode()).hexdigest() not in digests)

    def _validate_recipients(self, session_id, recipients):
        if type(recipients) not in (list, tuple) or not recipients:
            return False
        return all(self._is_opaque_id(session_id, recipient)
                   for recipient in recipients)

    @staticmethod
    def _validate_deletion_scopes(scopes):
        scopes = tuple(scopes)
        if (not scopes or len(set(scopes)) != len(scopes)
                or any(scope not in DELETION_SCOPES for scope in scopes)):
            raise ValueError(f"deletion scopes must be drawn from {DELETION_SCOPES}")
        return scopes

    def _persist(self, session_id):
        # The lock file may have been replaced mid-section: another
        # holder may own the current inode, so persisting this
        # section's in-memory state could overwrite theirs. Verify
        # at entry and again immediately before the state replace
        # (below), failing closed instead of writing under a dead
        # lock.
        self._verify_locks_current("state persist")
        record = self.records[session_id]
        inv = self.inventory[session_id]
        # Defense in depth: entry points validate first, but disk
        # state must never carry a poisoned recipient or scope even
        # if a future caller forgets.
        if not all(self._is_opaque_id(session_id, recipient)
                   for recipient in record["recipients"]):
            raise ValueError("refusing to persist a non-opaque recipient")
        for release in record["releases"]:
            if not self._is_opaque_id(session_id, release["scope"]):
                raise ValueError("refusing to persist a non-opaque release scope")
            if not all(self._is_opaque_id(session_id, recipient)
                       for recipient in release["recipients"]):
                raise ValueError("refusing to persist a non-opaque recipient")
        for seat in record["seats"].values():
            if seat["scope"] is not None and not self._is_opaque_id(session_id, seat["scope"]):
                raise ValueError("refusing to persist a non-opaque sharing scope")
        binding = None
        if inv["derived_digests"] is not None:
            binding = {"scope": inv["derived_scope"],
                       "digests": dict(inv["derived_digests"]),
                       "labels": list(inv["derived_labels"]),
                       "trace_sha256": inv["derived_trace_sha256"]}
        payload = {
            "session_id": session_id, "day": self.day,
            "seats": record["seats"], "started": record["started"],
            "completed": record["completed"], "released": record["released"],
            "release_scope": record["release_scope"],
            "recipients": record["recipients"], "releases": record["releases"],
            "session_day": record["session_day"],
            "raw_deadline_day": record["raw_deadline_day"],
            "derived_deadline_day": record["derived_deadline_day"],
            "trace_sha256": inv["trace_sha256"], "binding": binding,
            "raw_bound": inv["raw_active"] is not None,
            "deletions": inv["deletions"], "notifications": inv["notifications"],
            # Commit-order sequence (round 9): a monotonic counter
            # incremented only under the consent flock. Release
            # entries carry the sequence of their commit, a
            # confirmation flag, and (round 11) a finalization
            # flag persisted only after post-confirmation copy
            # re-verification passes; revocation carries its own
            # sequence. An unconfirmed or unfinalized release
            # (killed before its confirmation or finalize
            # persist) is voided on load, and voided releases are
            # retained so withdrawal notifications can report
            # preemption instead of release.
            "seq": inv.get("seq", 0),
            "revocation_seq": inv.get("revocation_seq"),
            "voided_releases": inv.get("voided_releases", []),
            # Digests only: lets recipient/scope validation keep
            # refusing the recording ID, actor IDs, and seat tokens
            # after the raw recording (their sole plaintext home) is
            # deleted, without persisting the values themselves.
            "forbidden_digests": sorted(inv.get("forbidden_digests") or ()),
        }
        state_dir = self._state_dir()
        state_dir.mkdir(parents=True, exist_ok=True)
        staging = state_dir / f"{session_id}.tmp"
        _write_json(staging, payload)
        # Replace relative to a pinned state-directory fd, locks
        # re-verified inside the same critical section: path
        # replacement cannot redirect the canonical replace, and
        # the directory flock admits no second holder.
        self._verify_locks_current("state replace")
        state_fd = os.open(state_dir, os.O_RDONLY | os.O_DIRECTORY)
        try:
            self._verify_locks_current("state replace")
            held = os.fstat(state_fd)
            current = os.stat(state_dir)
            if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                raise OSError("state directory replaced during critical "
                              "section; refusing state replace")
            os.replace(staging.name, self._state_path(session_id).name,
                       src_dir_fd=state_fd, dst_dir_fd=state_fd)
            os.fsync(state_fd)
        finally:
            os.close(state_fd)

    def _persist_all(self):
        for session_id in list(self.records):
            self._persist(session_id)

    def _load_all(self):
        _ensure_fork_fresh()
        state_dir = self._state_dir()
        if not state_dir.is_dir():
            return
        for path in sorted(state_dir.glob("opg-pilot-*.json")):
            self._load(path.stem)

    def _load(self, session_id):
        _ensure_fork_fresh()
        path = self._state_path(session_id)
        if not path.is_file():
            return
        payload = json.loads(path.read_text())
        self.day = max(self.day, payload["day"])
        # Release commit ordering (rounds 9-11): a release
        # commits at its confirmation persist and is FINALIZED
        # by a second persist after the post-confirmation copy
        # re-verification passes, before "released" returns. An
        # entry persisted but never confirmed (the releaser was
        # killed before its confirmation recheck) is void, and
        # so is a confirmed-but-unfinalized entry (round 11):
        # the releaser died after confirmation but before
        # finalization — including after detecting a copy swap
        # but before the void replacement persisted — so it
        # never returned "released" and voiding on load is the
        # safe repair: the entry moves to voided_releases
        # (withdrawal reports preemption for it, never a
        # committed-release notification) and
        # released/recipients are recomputed from finalized
        # releases only. A missing ``finalized`` field counts
        # as unfinalized (round 12): a legacy record persisted
        # after confirmation but before the finalization flag
        # existed never proved its post-confirmation copy
        # re-verification passed, so it voids on load like any
        # confirmed-but-unfinalized entry instead of issuing a
        # committed-release notification. No legacy exception
        # is honored; no real pilot data predates the flag.
        releases = []
        voided = list(payload.get("voided_releases") or [])
        for entry in payload["releases"]:
            if entry.get("confirmed", True) and entry.get("finalized") is True:
                releases.append(entry)
            else:
                voided.append(entry)
        recipients = []
        for entry in releases:
            for recipient in entry["recipients"]:
                if recipient not in recipients:
                    recipients.append(recipient)
        self.records[session_id] = {
            "session_id": session_id, "seats": payload["seats"],
            "started": payload["started"], "completed": payload["completed"],
            "released": bool(releases),
            "release_scope": releases[-1]["scope"] if releases else None,
            "recipients": recipients, "releases": releases,
            "session_day": payload["session_day"],
            "raw_deadline_day": payload["raw_deadline_day"],
            "derived_deadline_day": payload["derived_deadline_day"],
        }
        # Only a DURABLE revocation marker outranks the state file
        # (round 9 reader contract): a withdrawal killed after its
        # marker+witness landed but before its state replacement
        # still revokes the seat on every load. A pending marker
        # (visible, witness absent) refuses gates via
        # ``_revocation_state`` but is never persisted as a
        # revocation by an independent reader. Round 15: the
        # derivation is per seat and sync-confirmed — each
        # seat's revoked flag is set only when THAT seat's own
        # evidence confirms (``_role_revocation_durable_confirmed``).
        # A session-level ``any`` gate must never authorize
        # marking another seat revoked from visibility alone: a
        # seat whose receipt is visible but whose confirmation
        # syncs fail loads as not revoked (pending), even when
        # the other seat confirms.
        for role in SEATS:
            if self._role_revocation_durable_confirmed(session_id, role):
                self.records[session_id]["seats"][role]["revoked"] = True
        recording = self._recording_dir(session_id)
        sources = tuple(recording / name for name in
                        ("trace.jsonl", "ticket.json", "receipt.json", "termination.json"))
        capture_sources = sources if all(source.is_file() for source in sources) else None
        recording_id = None
        if capture_sources is not None:
            # Kept in memory only; the ticket inside the raw recording
            # is its sole on-disk home, never the state file.
            recording_id = json.loads(sources[1].read_text())["recording_id"]
        binding = payload["binding"]
        self.inventory[session_id] = {
            "raw_active": recording if payload["raw_bound"] else None,
            "derived_active": self._derived_dir(session_id) if binding else None,
            "raw_backup": self._raw_backup_dir(session_id) if payload["raw_bound"] else None,
            "derived_backup": self._derived_backup_dir(session_id) if binding else None,
            "derived_scope": binding["scope"] if binding else None,
            "derived_files": tuple(sorted(binding["digests"])) if binding else None,
            "derived_digests": dict(binding["digests"]) if binding else None,
            "derived_labels": tuple(binding["labels"]) if binding else None,
            "derived_trace_sha256": binding["trace_sha256"] if binding else None,
            "capture_sources": capture_sources,
            "trace_sha256": payload["trace_sha256"],
            "recording_id": recording_id, "actors": {},
            "forbidden_digests": (set(payload.get("forbidden_digests") or ())
                                  | (self._trace_actor_digests(sources[0])
                                     if capture_sources is not None else set())),
            "staging": None, "scratch": None,
            "deletions": payload["deletions"],
            "notifications": payload["notifications"],
            "seq": payload.get("seq", 0),
            "revocation_seq": payload.get("revocation_seq"),
            "voided_releases": voided,
        }

    # -- canonical paths (sweeps never depend on inventory pointers) ---
    def _recording_dir(self, session_id):
        return self.root / session_id / "recording"

    def _derived_dir(self, session_id):
        return self.root / session_id / "derived"

    def _raw_backup_dir(self, session_id):
        return self.root / "backups" / session_id / "raw"

    # Round 19 positive backup-ownership proof (Sol r18
    # defect 1): a start attempt creates the raw backup
    # destination exclusively and records this owner marker
    # inside it. Abort discard may remove the backup only
    # while the marker still proves this attempt created
    # the destination; a destination another writer
    # created — or substituted afterwards — carries no
    # matching marker and is preserved.
    #
    # Round 20 identity-bound ownership (Sol r19 defect
    # 2): the token alone proved too little — a
    # destination substituted after exclusive creation
    # but before the marker write received this attempt's
    # valid token, and a substitution after the token
    # read but before pathname removal deleted the
    # foreign tree. Ownership therefore binds the
    # created directory's identity: the attempt records
    # ``(st_dev, st_ino)`` from the directory descriptor
    # opened at creation, writes the marker through that
    # descriptor, and treats the destination as its own
    # only while the path still names the recorded
    # identity and the token matches. Removal re-verifies
    # identity and token immediately before deleting and
    # removes through a rename quarantine: the tree is
    # renamed to an attempt-unique trash name, its
    # identity is verified again, and it is deleted only
    # on a match — a mismatch restores the tree to the
    # canonical path and preserves it.
    #
    # Round 21 entry-scoped deletion (Sol r20B defect
    # 1): identity alone cannot distinguish an adopted
    # empty shell from this attempt's own destination,
    # and a foreign entry added to that shell after the
    # emptiness check was deleted with the tree. The
    # proof therefore also records the entries this
    # attempt creates (the marker plus the copied
    # source entries), and discard removes only those
    # entries: foreign entries are preserved in place
    # and reported, whenever they were added.
    _BACKUP_OWNER_MARKER = ".opg-attempt-owner"

    def _write_backup_owner_marker(self, backup_fd, token):
        fd = os.open(self._BACKUP_OWNER_MARKER,
                     os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600,
                     dir_fd=backup_fd)
        try:
            os.write(fd, token.encode())
        finally:
            os.close(fd)

    @staticmethod
    def _backup_path_identity(backup):
        """``(st_dev, st_ino)`` of the directory at a path, or None."""
        try:
            entry = os.lstat(backup)
        except OSError:
            return None
        if not stat.S_ISDIR(entry.st_mode):
            return None
        return (entry.st_dev, entry.st_ino)

    def _backup_owned_by_attempt(self, backup, proof):
        """Identity-bound ownership: recorded identity plus token.

        ``proof`` is ``(identity, token, marker_removed,
        created_entries)``: the destination identity
        recorded at creation, the attempt's owner token,
        whether this attempt itself already removed the
        marker (round 20: the completion gate runs after
        marker removal, so an abort from that gate
        discards on identity alone — the quarantine
        removal re-verifies the identity before deleting
        either way), and the identity map of entries
        this attempt created inside the destination
        (round 21: the owner marker plus every entry
        the copy creates from the source tree; round
        23: each entry bound to the identity recorded
        at its creation, updated live as entries are
        created; round 24: the identity is a
        ``(signature, digest)`` pair — the full entry
        signature, never the inode number alone, plus
        the content digest for files), which scopes
        deletion to attempt-created entries only and
        identity-verifies every removal. A substituted
        destination names a different inode and is never
        owned, whatever token it carries.
        """
        if proof is None:
            return False
        identity, token, marker_removed, _created_entries = proof
        if self._backup_path_identity(backup) != identity:
            return False
        if marker_removed:
            return True
        try:
            return ((backup / self._BACKUP_OWNER_MARKER).read_bytes()
                    == token.encode())
        except OSError:
            return False

    # renameat2 syscall numbers by machine; RENAME_NOREPLACE
    # makes the rename itself atomic against a concurrent
    # creator of the destination name.
    _RENAMEAT2_SYSCALL = {"x86_64": 316, "amd64": 316,
                          "aarch64": 276, "arm64": 276,
                          "i386": 353, "i686": 353, "armv7l": 382}

    class _RenamePlaceholderRemains(OSError):
        """A no-replace rename claim placeholder may remain.

        Round 67 (Sol r56): the signal is a bare control-flow
        marker. It carries no provenance: locations are
        recorded by the fixture's rename helpers into the
        operation-scoped recovery ledger at the moment they
        establish a stranded claim, and handlers consult only
        the ledger entries established during their own call.
        A signal raised by anyone else — a replayed genuine
        signal, a bare construction, a subclass with hostile
        payload callbacks — establishes nothing and takes the
        ordinary-failure route. The ``placeholder_location``
        and ``stranded_locations`` attributes are written by
        the fixture at raise time from ledger texts for direct
        callers of the rename helpers; no recovery route reads
        them.
        """

        placeholder_location = None
        stranded_locations = ()

    class _RemovalStagingReport(OSError):
        """Entry removal failed with staging locations established.

        Round 67 (Sol r56): the established locations travel
        only through the operation-scoped recovery ledger the
        staging helper writes at establishment time — never
        through this signal's payload. The signal's message
        names the established locations for direct callers of
        the staging helper; the pending removal error is
        chained, never formatted.
        """

        staging_locations = ()

    @staticmethod
    def _exact_text(value):
        """Exact-``str`` text for a fixture path, normalized once.

        Round 67 (Sol r56 defect A2): normalization runs once
        at establishment from the fixture's own path
        components and only the resulting exact ``str`` is
        retained — the original object is never stored, so no
        caller callback can run again at render time. A
        ``str`` subclass is exact-ified by joining its
        characters (no ``__str__`` dispatch) and a ``bytes``
        subclass by a buffer copy plus ``os.fsdecode``.
        """
        if type(value) is str:
            return value
        raw = os.fspath(value)
        if type(raw) is str:
            return raw
        if type(raw) is bytes:
            return os.fsdecode(raw)
        if bytes in type(raw).__mro__:
            return os.fsdecode(bytes(raw))
        return "".join(raw)

    @staticmethod
    @contextlib.contextmanager
    def _ledger_scope():
        """Yield the operation ledger, creating it if absent.

        The discard entry point opens the scope for the whole
        operation; helpers called directly (outside an
        operation) open a scope for their own call so their
        establishment recording and signal messages behave
        identically. The ledger is never passed as an
        argument through wrapped callables.
        """
        existing = _OP_LEDGER.get()
        if existing is not None:
            yield existing
            return
        ledger = _RecoveryLedger()
        token = _OP_LEDGER.set(ledger)
        try:
            yield ledger
        finally:
            _OP_LEDGER.reset(token)

    @classmethod
    def _placeholder_signal(cls, texts):
        """Build the placeholder signal from ledger texts.

        ``texts`` are exact strings the fixture's own cleanup
        established during this call. The message names them
        for direct callers; handlers never parse the message
        or the attributes.
        """
        clean = tuple(text for text in texts
                      if type(text) is str)
        signal = cls._RenamePlaceholderRemains(
            "no-replace rename claim placeholder remains at "
            + ", ".join(clean) if clean else
            "no-replace rename claim placeholder remains")
        signal.placeholder_location = clean[0] if clean else None
        signal.stranded_locations = clean
        return signal

    @staticmethod
    def _remove_claim_at(dir_fd, name, identity):
        """Unlink a claim file only while it names ``identity``.

        Returns True when the name is provably gone (the
        identity-verified entry was unlinked, or the name
        was already absent — file-not-found is the only
        absence proof). A name holding a different entry,
        an unobservable name, or a failed unlink returns
        False and removes nothing. Round 67 (Sol r56): only
        ``Exception`` is classified here; a ``BaseException``
        interrupt propagates naturally instead of being
        classified through ``isinstance`` (which consults a
        spoofable ``__class__``) or swallowed as an ordinary
        removal failure.
        """
        try:
            current = os.stat(name, dir_fd=dir_fd,
                              follow_symlinks=False)
        except FileNotFoundError:
            return True
        except Exception:
            return False
        if identity is None or (
                (current.st_dev, current.st_ino) != identity):
            return False
        try:
            os.unlink(name, dir_fd=dir_fd)
        except FileNotFoundError:
            return True
        except Exception:
            return False
        return True

    @staticmethod
    def _remove_claim_dir(path, identity):
        """Remove a claim directory only while it names ``identity``.

        The directory counterpart of ``_remove_claim_at``:
        True only when the path is provably gone (the
        identity-verified empty directory was removed, or
        the path was already absent). Interrupts propagate
        naturally (round 67); the caller has already
        recorded the established location, so an interrupted
        removal strands nothing unnamed.
        """
        try:
            current = os.lstat(path)
        except FileNotFoundError:
            return True
        except Exception:
            return False
        if identity is None or not stat.S_ISDIR(current.st_mode) \
                or (current.st_dev, current.st_ino) != identity:
            return False
        try:
            os.rmdir(path)
        except FileNotFoundError:
            return True
        except Exception:
            return False
        return True

    @classmethod
    def _rename_noreplace(cls, source, destination):
        """Rename without ever replacing an existing destination.

        Atomic no-replace: ``renameat2`` with
        ``RENAME_NOREPLACE`` where the kernel offers it
        (destination present → ``FileExistsError``, nothing
        moved); capability-detection failure falls through
        to the exclusive ``mkdir`` claim exactly like an
        ENOSYS result. The claim's identity is sampled from
        a held descriptor, and a failed rename discards the
        claim only through identity-verified cleanup.

        Round 67 (Sol r56): the claim location is recorded
        in the operation ledger the moment the exclusive
        claim is established and discarded when the claim
        is provably gone or consumed by a successful
        rename, so every stranded location is recorded at
        establishment — including when cleanup is
        interrupted. Handlers are structured as
        ``except Exception`` for ordinary handling with
        ``BaseException`` propagating naturally; a cleanup
        running while an interrupt propagates suppresses
        its own failures and the original interrupt is
        re-raised bare. A descriptor close that raises the
        first interrupt propagates it; only a close running
        while an interrupt already propagates suppresses.
        """
        with cls._ledger_scope() as ledger:
            cls._rename_noreplace_ledger(
                ledger, source, destination)

    @classmethod
    def _rename_noreplace_ledger(cls, ledger, source, destination):
        source = cls._exact_text(source)
        destination = cls._exact_text(destination)
        syscall_number = cls._RENAMEAT2_SYSCALL.get(platform.machine())
        syscall_function = None
        if syscall_number is not None:
            try:
                libc = ctypes.CDLL(None, use_errno=True)
                syscall_function = libc.syscall
            except (OSError, AttributeError):
                syscall_function = None
        if syscall_function is not None:
            result = syscall_function(
                syscall_number, -100, os.fsencode(source),
                -100, os.fsencode(destination), 1)
            if result == 0:
                return
            error_number = ctypes.get_errno()
            if error_number not in (errno.ENOSYS, errno.EINVAL,
                                    errno.EPERM):
                raise OSError(error_number,
                              os.strerror(error_number),
                              destination)
            # renameat2 unavailable: fall through to the
            # atomic-claim rename below.
        try:
            os.mkdir(destination, 0o700)
        except FileExistsError:
            raise
        except OSError as error:
            raise OSError(
                f"no-replace rename unavailable for {destination}"
            ) from error
        # The exclusive claim now sits at the destination:
        # record its established location before any further
        # step can be interrupted.
        ledger.record("claimabs", destination)
        claim_fd = None
        claim_identity = None
        try:
            claim_fd = os.open(
                destination,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            claim_stat = os.fstat(claim_fd)
            claim_identity = (claim_stat.st_dev, claim_stat.st_ino)
        except Exception:
            claim_identity = None
        except BaseException:
            # An interrupt during claim sampling (including
            # the claim open itself) is not an ordinary
            # sampling failure: attempt the safe claim
            # cleanup, which cannot mask it, then propagate
            # the same interrupt instance bare. The claim
            # location is already recorded.
            try:
                cls._discard_rename_claim_ledger(
                    ledger, destination, claim_fd, None,
                    OSError("rename claim sampling interrupted"))
            except BaseException:
                pass
            if claim_fd is not None:
                try:
                    os.close(claim_fd)
                except BaseException:
                    pass
            raise
        try:
            os.rename(source, destination)
        except Exception as error:
            try:
                cls._discard_rename_claim_ledger(
                    ledger, destination, claim_fd,
                    claim_identity, error)
            except BaseException:
                # Cleanup raised the placeholder signal or
                # its own interrupt: it wins over the
                # ordinary rename failure.
                if claim_fd is not None:
                    try:
                        os.close(claim_fd)
                    except BaseException:
                        pass
                raise
            if claim_fd is not None:
                try:
                    os.close(claim_fd)
                except Exception:
                    pass
                # A first interrupt from the close
                # propagates over the ordinary failure.
            raise error
        except BaseException:
            # The rename itself was interrupted: cleanup
            # cannot mask the interrupt, and a cleanup
            # interrupt is suppressed while the original
            # propagates.
            try:
                cls._discard_rename_claim_ledger(
                    ledger, destination, claim_fd,
                    claim_identity,
                    OSError("rename interrupted"))
            except BaseException:
                pass
            if claim_fd is not None:
                try:
                    os.close(claim_fd)
                except BaseException:
                    pass
            raise
        # The rename consumed the claim: the destination
        # now holds the source tree, not a stranded claim.
        ledger.discard("claimabs", destination)
        if claim_fd is not None:
            try:
                os.close(claim_fd)
            except Exception:
                pass
            # A close raising the first interrupt after a
            # successful rename propagates it.

    @classmethod
    def _discard_rename_claim(cls, destination, claim_fd,
                              claim_identity, error):
        """Remove a path-based rename claim, or signal where it sits."""
        with cls._ledger_scope() as ledger:
            cls._discard_rename_claim_ledger(
                ledger, destination, claim_fd, claim_identity,
                error)

    @classmethod
    def _discard_rename_claim_ledger(cls, ledger, destination,
                                     claim_fd, claim_identity,
                                     error):
        """Identity-verified claim removal with ledger recording.

        Returns only when the claim directory is provably
        gone. The claim is moved to an attempt-unique
        cleanup name and removed only while it still names
        the sampled identity, so a substituted directory is
        renamed back and preserved. Round 67: every
        established location (the destination claim, the
        cleanup claim at its creation, the moved claim at
        move time, the fresh rename-back claim) is recorded
        in the ledger when established and discarded when
        provably gone, so an interrupt at any step strands
        nothing unrecorded; ordinary failures raise the
        placeholder signal naming the stranded locations
        recorded by this call.
        """
        destination = cls._exact_text(destination)
        stranded = []

        def note(text):
            if text not in stranded:
                stranded.append(text)
            ledger.record("claimabs", text)

        def unnote(text):
            if text in stranded:
                stranded.remove(text)
            ledger.discard("claimabs", text)

        def signal():
            return cls._placeholder_signal(tuple(stranded))

        note(destination)
        if claim_identity is None and claim_fd is not None:
            try:
                claim_stat = os.fstat(claim_fd)
                claim_identity = (
                    claim_stat.st_dev, claim_stat.st_ino)
            except Exception:
                claim_identity = None
        try:
            current = os.lstat(destination)
        except FileNotFoundError:
            unnote(destination)
            return
        except Exception:
            raise signal() from error
        if claim_identity is None \
                or not stat.S_ISDIR(current.st_mode) \
                or (current.st_dev, current.st_ino) \
                != claim_identity:
            raise signal() from error
        # The cleanup name carries a per-attempt token for
        # every caller, so it is never predictable from the
        # destination alone; a token-draw failure after the
        # claim's existence is verified signals the
        # destination like any other cleanup failure.
        try:
            cleanup_token = os.urandom(8).hex()
        except Exception:
            raise signal() from error
        cleanup = None
        cleanup_identity = None
        for suffix in ("", *(f"-{n}" for n in range(1, 33))):
            candidate = (
                f"{destination}.opg-claim-cleanup-"
                f"{cleanup_token}{suffix}")
            try:
                os.mkdir(candidate, 0o700)
            except FileExistsError:
                continue
            except Exception:
                raise signal() from error
            cleanup = candidate
            note(cleanup)
            break
        if cleanup is None:
            raise signal() from error
        cleanup_fd = None
        try:
            cleanup_fd = os.open(
                cleanup,
                os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            cleanup_stat = os.fstat(cleanup_fd)
            cleanup_identity = (
                cleanup_stat.st_dev, cleanup_stat.st_ino)
        except Exception:
            cleanup_identity = None
        except BaseException:
            if cleanup_fd is not None:
                try:
                    os.close(cleanup_fd)
                except BaseException:
                    pass
            raise
        if cleanup_fd is not None:
            try:
                os.close(cleanup_fd)
            except Exception:
                pass
            # A first interrupt from this close propagates;
            # both locations are already recorded.
        try:
            os.rename(destination, cleanup)
        except FileNotFoundError:
            unnote(destination)
            if cls._remove_claim_dir(cleanup, cleanup_identity):
                unnote(cleanup)
                return
            raise signal() from error
        except Exception:
            if cls._remove_claim_dir(cleanup, cleanup_identity):
                unnote(cleanup)
                raise signal() from error
            # The move failed and the cleanup claim could
            # not be removed: both locations are stranded.
            raise signal() from error
        # The move landed: the claim now sits at the
        # cleanup name (recorded at establishment above),
        # so an interrupted removal strands it recorded.
        unnote(destination)
        if cls._remove_claim_dir(cleanup, claim_identity):
            unnote(cleanup)
            return
        # The moved entry is not the claim (or its removal
        # failed): rename it back onto a fresh exclusive
        # claim of the destination name so it is preserved
        # where it was found.
        try:
            os.mkdir(destination, 0o700)
        except Exception:
            raise signal() from error
        note(destination)
        back_identity = cls._backup_path_identity(destination)
        try:
            os.rename(cleanup, destination)
        except Exception:
            if cls._remove_claim_dir(destination, back_identity):
                unnote(destination)
                raise signal() from error
            # The rename-back failed and the fresh claim
            # could not be removed: both locations stranded.
            raise signal() from error
        unnote(cleanup)
        raise signal() from error

    @classmethod
    def _rename_noreplace_at(cls, source_dir_fd, source_name,
                             destination_dir_fd, destination_name):
        """Rename between held directories without replacing.

        Atomic no-replace (``renameat2`` with
        ``RENAME_NOREPLACE``): an occupied destination name
        raises ``FileExistsError`` and moves nothing. Where
        renameat2 is unavailable the destination name is
        claimed exclusively inside the destination
        directory and the entry is renamed onto the
        attempt's own claim; a failed rename removes the
        claim again through identity-verified cleanup.

        Round 67: the claim is recorded in the operation
        ledger against the destination descriptor's
        fixture-registered root before the exclusive open
        is attempted, discarded when the open proves the
        name was never claimed by this call, and discarded
        when the claim is provably gone or consumed by a
        successful rename. Interrupts propagate naturally;
        cleanup during interrupt propagation cannot mask
        the original interrupt.
        """
        with cls._ledger_scope() as ledger:
            cls._rename_noreplace_at_ledger(
                ledger, source_dir_fd, source_name,
                destination_dir_fd, destination_name)

    @classmethod
    def _rename_noreplace_at_ledger(cls, ledger, source_dir_fd,
                                    source_name,
                                    destination_dir_fd,
                                    destination_name):
        syscall_number = cls._RENAMEAT2_SYSCALL.get(platform.machine())
        syscall_function = None
        if syscall_number is not None:
            try:
                libc = ctypes.CDLL(None, use_errno=True)
                syscall_function = libc.syscall
            except (OSError, AttributeError):
                syscall_function = None
        if syscall_function is not None:
            result = syscall_function(
                syscall_number, source_dir_fd,
                os.fsencode(source_name), destination_dir_fd,
                os.fsencode(destination_name), 1)
            if result == 0:
                return
            error_number = ctypes.get_errno()
            if error_number not in (errno.ENOSYS, errno.EINVAL,
                                    errno.EPERM):
                raise OSError(error_number,
                              os.strerror(error_number),
                              destination_name)
            # renameat2 unavailable: fall through to the
            # atomic-claim rename below.
        # Record the claim location before the exclusive
        # open: an interrupt after the kernel creates the
        # claim but before the open returns must not leave
        # the created destination unrecorded. The record is
        # discarded when the open proves this call created
        # nothing (an occupied name, or an absent name
        # after an ordinary failure).
        claim_entry = ledger.claim_entry(
            destination_dir_fd, destination_name)
        claim_preexisting = (
            claim_entry is not None
            and claim_entry in ledger.entries())
        ledger.record_claim(destination_dir_fd, destination_name)
        try:
            claim_fd = os.open(
                destination_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600, dir_fd=destination_dir_fd)
        except FileExistsError:
            # The name was already occupied: this call
            # established nothing, and a claim recorded
            # by an earlier call in this operation stands.
            if not claim_preexisting:
                ledger.discard_claim(
                    destination_dir_fd, destination_name)
            raise
        except OSError as error:
            try:
                os.stat(destination_name,
                        dir_fd=destination_dir_fd,
                        follow_symlinks=False)
            except FileNotFoundError:
                if not claim_preexisting:
                    ledger.discard_claim(
                        destination_dir_fd, destination_name)
            except Exception:
                pass
            raise OSError(
                "no-replace rename unavailable for "
                f"{destination_name}") from error
        claim_identity = None
        try:
            claim_stat = os.fstat(claim_fd)
            claim_identity = (claim_stat.st_dev, claim_stat.st_ino)
            os.close(claim_fd)
            claim_fd = None
            os.rename(source_name, destination_name,
                      src_dir_fd=source_dir_fd,
                      dst_dir_fd=destination_dir_fd)
        except Exception as error:
            cls._discard_rename_claim_at_ledger(
                ledger, destination_dir_fd, destination_name,
                claim_fd, claim_identity, error)
            raise error
        except BaseException:
            try:
                cls._discard_rename_claim_at_ledger(
                    ledger, destination_dir_fd, destination_name,
                    claim_fd, claim_identity,
                    OSError("rename interrupted"))
            except BaseException:
                pass
            raise
        ledger.discard_claim(destination_dir_fd, destination_name)

    @classmethod
    def _discard_rename_claim_at(cls, dir_fd, name, claim_fd,
                                 claim_identity, error):
        """Remove a descriptor-relative claim, or signal its location."""
        with cls._ledger_scope() as ledger:
            cls._discard_rename_claim_at_ledger(
                ledger, dir_fd, name, claim_fd, claim_identity,
                error)

    @classmethod
    def _discard_rename_claim_at_ledger(cls, ledger, dir_fd, name,
                                        claim_fd, claim_identity,
                                        error):
        """Identity-verified claim removal with ledger recording.

        Returns only when the placeholder is provably gone.
        The placeholder is moved to an attempt-unique
        cleanup name inside the held directory and unlinked
        only while it still names the sampled claim
        identity, so a substituted entry is renamed back
        and preserved. Round 67: established locations are
        recorded against the descriptor's fixture-registered
        root at establishment and discarded when provably
        gone; interrupts propagate naturally with the
        locations already recorded.
        """
        stranded = []

        def note(entry):
            if entry is not None and entry not in stranded:
                stranded.append(entry)
                ledger.record(*entry)

        def unnote(entry):
            if entry in stranded:
                stranded.remove(entry)
            if entry is not None:
                ledger.discard(*entry)

        def signal():
            return cls._placeholder_signal(
                tuple(text for _kind, text in stranded))

        name_entry = ledger.claim_entry(dir_fd, name)
        note(name_entry)
        if claim_identity is None and claim_fd is not None:
            try:
                claim_stat = os.fstat(claim_fd)
                claim_identity = (
                    claim_stat.st_dev, claim_stat.st_ino)
            except Exception:
                claim_identity = None
        if claim_fd is not None:
            try:
                os.close(claim_fd)
            except Exception:
                pass
            # A first interrupt from this close propagates;
            # the claim location is already recorded.
        try:
            current = os.stat(name, dir_fd=dir_fd,
                              follow_symlinks=False)
        except FileNotFoundError:
            unnote(name_entry)
            return
        except Exception:
            raise signal() from error
        if claim_identity is None or (
                (current.st_dev, current.st_ino)
                != claim_identity):
            raise signal() from error
        # Per-attempt token cleanup name, guarded like any
        # other cleanup failure after existence is verified.
        try:
            cleanup_token = os.urandom(8).hex()
        except Exception:
            raise signal() from error
        cleanup_name = None
        cleanup_entry = None
        cleanup_identity = None
        for suffix in ("", *(f"-{n}" for n in range(1, 33))):
            candidate = (
                f"{name}.opg-claim-cleanup-"
                f"{cleanup_token}{suffix}")
            try:
                cleanup_fd = os.open(
                    candidate,
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600, dir_fd=dir_fd)
            except FileExistsError:
                continue
            except Exception:
                raise signal() from error
            cleanup_name = candidate
            cleanup_entry = ledger.claim_entry(dir_fd, candidate)
            note(cleanup_entry)
            try:
                cleanup_stat = os.fstat(cleanup_fd)
                cleanup_identity = (
                    cleanup_stat.st_dev, cleanup_stat.st_ino)
            except Exception:
                cleanup_identity = None
            except BaseException:
                try:
                    os.close(cleanup_fd)
                except BaseException:
                    pass
                raise
            try:
                os.close(cleanup_fd)
            except Exception:
                pass
            break
        if cleanup_name is None:
            raise signal() from error
        try:
            os.rename(name, cleanup_name,
                      src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except FileNotFoundError:
            unnote(name_entry)
            if cls._remove_claim_at(
                    dir_fd, cleanup_name, cleanup_identity):
                unnote(cleanup_entry)
                return
            raise signal() from error
        except Exception:
            if cls._remove_claim_at(
                    dir_fd, cleanup_name, cleanup_identity):
                unnote(cleanup_entry)
                raise signal() from error
            # The move failed and the cleanup claim could
            # not be removed: both locations are stranded.
            raise signal() from error
        # The move landed: the entry now sits at the
        # cleanup name, recorded at establishment above.
        unnote(name_entry)
        if cls._remove_claim_at(dir_fd, cleanup_name,
                                claim_identity):
            unnote(cleanup_entry)
            return
        # The moved entry is not the placeholder (or its
        # unlink failed): rename it back onto a fresh
        # exclusive claim of the destination name.
        try:
            back_fd = os.open(
                name, os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                0o600, dir_fd=dir_fd)
        except Exception:
            raise signal() from error
        note(name_entry)
        back_identity = None
        try:
            back_stat = os.fstat(back_fd)
            back_identity = (back_stat.st_dev, back_stat.st_ino)
        except Exception:
            back_identity = None
        except BaseException:
            try:
                os.close(back_fd)
            except BaseException:
                pass
            raise
        try:
            os.close(back_fd)
        except Exception:
            pass
        try:
            os.rename(cleanup_name, name,
                      src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
        except Exception:
            if cls._remove_claim_at(dir_fd, name, back_identity):
                unnote(name_entry)
                raise signal() from error
            # The rename-back failed and removing the fresh
            # claim also failed: both locations stranded.
            raise signal() from error
        unnote(cleanup_entry)
        raise signal() from error

    @staticmethod
    def _quarantine_candidates(backup, token):
        """Attempt-unique trash names, in preference order.

        Round 22: absence is no longer pre-verified by
        ``lstat`` — that check raced the rename. Each
        candidate is instead claimed by the atomic
        no-replace rename itself: a candidate a
        concurrent creator already took raises
        ``FileExistsError`` and the next candidate is
        tried; when every candidate is taken the
        discard fails closed without renaming.
        """
        base = f".opg-discard-{token[:16]}"
        for suffix in ("", *(f"-{n}" for n in range(1, 33))):
            yield backup.with_name(base + suffix)

    @classmethod
    def _restore_quarantine(cls, trash, backup, cause=None):
        """Rename a quarantined tree back, surfacing failure.

        The restore rename is atomic no-replace, so a
        canonical path a concurrent creator takes is never
        overwritten. A failure names the tree's location
        only where the fixture established it: an occupied
        canonical path, or a rename claim the fixture's own
        cleanup stranded during this call, leaves the tree
        at its quarantine name. Every other failure —
        including a placeholder signal this call did not
        establish, which the ledger proves by holding no
        entries from the call — raises the fixed
        uncertainty diagnostic. Round 67: established
        locations are recorded in the operation ledger (the
        quarantine root as ``established_root``, stranded
        claims as entries) so the outer discard diagnostic
        names them with a usable base; the pending error is
        never formatted and the triggering failure is
        explicitly chained.
        """
        with cls._ledger_scope() as ledger:
            trash_text = cls._exact_text(trash)
            ledger.register_root(cls._exact_text(trash.parent))
            ledger.register_root(cls._exact_text(backup))
            mark = ledger.mark()
            try:
                cls._rename_noreplace(trash, backup)
            except FileExistsError as error:
                ledger.established_root = trash_text
                raise OSError(
                    f"quarantine restore blocked; canonical path "
                    f"occupied; tree remains at {trash_text}") from (
                        cause if cause is not None else error)
            except cls._RenamePlaceholderRemains as error:
                established = [
                    text for _kind, text in ledger.since(mark)]
                if established:
                    ledger.established_root = trash_text
                    raise OSError(
                        f"quarantine restore failed; tree remains "
                        f"at {trash_text}; rename claim "
                        f"placeholder remains at "
                        f"{', '.join(established)}") from (
                            cause if cause is not None else error)
                raise OSError(
                    "quarantine restore failed; tree location is "
                    "uncertain") from (
                        cause if cause is not None else error)
            except OSError as error:
                raise OSError(
                    "quarantine restore failed; tree location is "
                    "uncertain") from (
                        cause if cause is not None else error)
            except Exception as error:
                # A non-OSError failure inside the rename (a
                # missing syscall symbol surfacing as
                # AttributeError, say) must not bypass the
                # diagnostic.
                raise OSError(
                    "quarantine restore failed; tree location is "
                    "uncertain") from (
                        cause if cause is not None else error)

    @staticmethod
    def _entry_signature(entry_stat):
        """Full identity signature of a directory entry.

        Round 24 (Sol r23 defect 1): an inode number
        alone is not an identity — a deleted file's
        inode can be recycled by a recreated foreign
        file at the same path. Identity is therefore
        the full signature ``(st_dev, st_ino, st_nlink,
        st_size, st_mtime_ns, st_ctime_ns)``: a
        recreated entry carries its own creation time,
        so its change time (and almost surely its size
        or content digest) differs from the recorded
        signature even when the inode number is reused.
        Access time is excluded, so reading an entry
        never changes its signature.
        """
        return (entry_stat.st_dev, entry_stat.st_ino,
                entry_stat.st_nlink, entry_stat.st_size,
                entry_stat.st_mtime_ns, entry_stat.st_ctime_ns)

    @staticmethod
    def _descriptor_digest(fd):
        """SHA-256 of a held descriptor's bytes, from offset 0."""
        digest = hashlib.sha256()
        offset = 0
        while True:
            chunk = os.pread(fd, 1024 * 1024, offset)
            if not chunk:
                break
            digest.update(chunk)
            offset += len(chunk)
        return digest.hexdigest()

    @classmethod
    def _remove_attempt_entries(cls, trash, created_entries):
        """Remove only attempt-created entries; return foreign ones.

        Round 67 (Sol r56): established staging locations
        are recorded in the operation-scoped recovery
        ledger at establishment time — never passed through
        a caller-retainable list, never read from exception
        payloads, and never copied from directory scans.
        Scanned foreign names under staging roots are not
        diagnostic locations; only locations the fixture
        established (the staging directory itself, preserved
        staged entries, stranded rename claims) are named,
        on every outcome route.
        """
        with cls._ledger_scope() as ledger:
            return cls._remove_attempt_entries_ledger(
                ledger, trash, created_entries)

    @classmethod
    def _remove_attempt_entries_ledger(cls, ledger, trash,
                                       created_entries):
        """Remove only attempt-created entries; return foreign ones.

        Round 21 (Sol r20B defect 1): deleting the whole
        quarantined tree deleted a foreign sentinel
        added to an adopted empty shell after the
        emptiness check. Deletion is therefore
        entry-scoped: entries this attempt created (the
        owner marker and the copied source entries) are
        removed deepest-first, created directories only
        once empty, and every other entry is foreign —
        preserved in place and returned for reporting.

        Round 23 (Sol r22 defect 1): ``created_entries``
        maps each attempt-created relative path to the
        identity recorded at its creation, and removal
        verifies that identity by ``lstat`` immediately
        before removing, so an entry replaced after its
        creation is foreign: preserved in place and
        reported, never deleted on the strength of its
        path alone.

        Round 24 (Sol r23 defect 1): the recorded
        identity is a ``(signature, digest)`` pair —
        the full entry signature (device, inode, link
        count, size, modification and change times;
        see ``_entry_signature``) plus, for files, the
        SHA-256 of the bytes this attempt wrote
        (directories record ``None``). Verification
        runs in two phases. First, every recorded
        entry still on disk is verified before
        anything is removed: signature equality, and
        for files a digest re-read through a
        no-follow descriptor whose own signature must
        also match — a recreated foreign file that
        recycled the attempt file's inode number
        differs in change time and digest and is
        foreign. Directories are verified in this
        phase too, while their recorded signature
        still describes the tree as the copy left it
        (removing children would change a parent
        directory's signature). Second, verified
        files are removed deepest-first with the
        signature-and-digest check repeated
        immediately before each removal, and verified
        directories are removed deepest-first,
        re-checking device, inode, and directory type
        before ``rmdir`` — a created directory still
        holding foreign entries is preserved with
        them. An entry whose identity could not be
        sampled at creation (recorded signature
        ``None``) is never removed: it is preserved
        and reported as foreign.

        Round 25 (Sol r24 defect 3): an entry that
        fails its second-phase re-verification is
        preserved AND reported — it leaves the owned
        set, so the foreign report names it instead
        of the caller surfacing a bare ``ENOTEMPTY``
        from the quarantine root. Verified
        directories are also held open from the first
        phase: the held descriptor pins the verified
        inode against recycling while children are
        removed, and ``rmdir`` re-verifies the full
        signature — the path's signature must equal
        the held descriptor's signature at that
        moment — immediately before removing, so a
        directory swapped in during the between-phase
        window, even one reporting the same device
        and inode, is preserved and reported rather
        than removed.

        Round 26 (Sol r25 defects 1-2): removal
        consumes ownership. A successfully removed
        entry leaves the owned set, so a foreign
        entry recreated at the just-removed path is
        named in the final report instead of being
        skipped as owned (which surfaced as a bare
        ``ENOTEMPTY`` from the quarantine root when
        it was the only leftover). A verified file
        is removed by a nonrecursive unlink —
        through the held parent directory descriptor
        when the parent is held — never by a
        pathname dispatch that re-checks the type
        after verification: a directory substituted
        for the verified file fails the unlink
        closed and is preserved with its subtree,
        instead of being recursively deleted on the
        strength of the earlier verification. A
        genuine deletion failure (for example a
        permission refusal) still propagates, so the
        caller restores the tree and surfaces the
        original error.

        Round 27 (Sol r26 defect 1): file removal is
        identity-bound through removal staging. The
        round-26 unlink by name deleted a different
        regular file substituted between the
        second-phase verification and removal,
        violating §3's abort-cleanup promise to
        remove only attempt-created entries and
        preserve replacements. A verified file is
        now renamed no-replace from its held parent
        directory into an attempt-owned staging
        directory (claimed exclusively, mode 0o700,
        held by descriptor, written only by this
        cleanup), re-verified there against its
        recorded identity and content digest, and
        unlinked only on a match; a mismatch is
        renamed back and preserved, and an entry
        whose restore is blocked is preserved in
        staging with its location named in the
        report. Second-phase verification and the
        rename address the entry through the same
        held parent descriptor. The staged
        verify-to-unlink window is closed within
        the cooperating-writer model: cooperating
        writers never mutate staging entries.

        Round 28 (Sol r27 defects 1-3): staging
        bookkeeping records the intent before the
        forward rename, so an interruption after
        the rename completes still finds the entry
        mid-staging; recovery renames it back or
        names its staging location, and preserved
        entries and staging leftovers are named on
        every exception exit path, not only in
        the normal-path report. Teardown removes
        the staging directory only while its
        pathname still names the claimed
        directory identity recorded at claim
        verification; a substitute pathname is
        preserved and reported. Staged identity
        checks type-check by stat and open
        nonblocking, so a FIFO substituted for a
        verified file takes the restore path
        instead of hanging cleanup on a
        writerless open; verification opens of
        recorded entries are nonblocking for the
        same reason.

        Round 29 (Sol r28 defects 1-3): recovery
        clears the staging intent only after the
        rename-back outcome is determined, and
        only ``FileNotFoundError`` proves the
        staged name absent — a recovery stat
        failing any other way, including an
        interruption of the stat itself, names
        the staging location instead of treating
        the entry as restored; the leftover scan
        runs even when recovery is itself
        interrupted. The staging candidate is
        recorded before its open attempt, so a
        failed claim open still names leftovers
        by a pathname scan of the candidate.
        Teardown claims the staging directory
        entry by a no-replace rename to a
        teardown-unique name, verifies the
        renamed directory against the claimed
        identity (pinned by the held
        descriptor), and removes only the
        renamed, verified directory; a mismatch
        renames the entry back and preserves
        it, and after a removal the parent is
        scanned for the claimed identity so a
        claimed directory that survived
        elsewhere, or a staging pathname
        reoccupied after the claim rename, is
        named in the report.

        Round 30 (Sol r29 defects 1-4):
        exception-path reporting runs after
        teardown, so a staging pathname teardown
        itself preserves — a failed parent open,
        exhausted teardown names, or an entry
        arriving after recovery — is named in
        the raised diagnostic instead of being
        preserved silently behind an exception
        that was already pending. Teardown
        records its candidate name before the
        claim rename, so an interruption during
        identity verification still names the
        teardown location, and every descriptor
        close is attempted even when teardown is
        interrupted. After a removal, both a
        surviving claimed directory and a
        reoccupied staging pathname are probed
        and named; a survivor gets one second
        identity-verified removal attempt and
        is preserved and reported when it
        cannot be removed empty.
        """
        trash = Path(cls._exact_text(trash))
        ledger.register_root(cls._exact_text(trash.parent))
        ledger.register_root(cls._exact_text(trash))

        def verified(entry, parent_fd=None):
            rel = entry.relative_to(trash).as_posix()
            recorded = created_entries.get(rel)
            if recorded is None:
                return None
            signature, digest = recorded
            if signature is None:
                return None
            try:
                if parent_fd is not None:
                    entry_stat = os.stat(
                        entry.name, dir_fd=parent_fd,
                        follow_symlinks=False)
                else:
                    entry_stat = os.lstat(entry)
            except OSError:
                return None
            if cls._entry_signature(entry_stat) != signature:
                return None
            if digest is None:
                if not stat.S_ISDIR(entry_stat.st_mode):
                    return None
                return entry_stat
            if not stat.S_ISREG(entry_stat.st_mode):
                return None
            try:
                # Round 28 (Sol r27 defect 3, audit):
                # the open is nonblocking. The stat
                # above saw a regular file, but a
                # FIFO substituted in the
                # stat-to-open window would block a
                # plain read-only open forever; the
                # descriptor signature check below
                # refuses the entry instead.
                if parent_fd is not None:
                    fd = os.open(entry.name,
                                 os.O_RDONLY | os.O_NOFOLLOW
                                 | os.O_NONBLOCK,
                                 dir_fd=parent_fd)
                else:
                    fd = os.open(entry, os.O_RDONLY | os.O_NOFOLLOW
                                 | os.O_NONBLOCK)
            except OSError:
                return None
            try:
                if cls._entry_signature(os.fstat(fd)) != signature:
                    return None
                if cls._descriptor_digest(fd) != digest:
                    return None
            except OSError:
                return None
            finally:
                os.close(fd)
            return entry_stat

        entries = []
        for root, dirs, files in os.walk(trash):
            for name in dirs + files:
                entries.append(Path(root) / name)
        entries.sort(
            key=lambda entry: len(entry.relative_to(trash).parts),
            reverse=True)
        owned = {}
        held_dirs = {}
        # Round 27 (Sol r26 defect 1): removal staging.
        # A verified file is renamed no-replace from
        # its held parent directory into an
        # attempt-owned staging directory beside the
        # quarantine tree, re-verified there, and
        # unlinked only on an identity match, so a
        # regular file substituted between the
        # second-phase verification and removal is
        # preserved instead of deleted by name. The
        # staging directory is claimed exclusively
        # (mode 0o700), held by descriptor, and
        # written only by this cleanup; cooperating
        # writers never mutate its entries, so the
        # staged verify-to-unlink window is closed
        # within the cooperating-writer model (a
        # same-uid writer that ignores staging
        # ownership is outside that model, exactly
        # like a writer that substitutes confirmed
        # evidence after a §5 confirmation).
        staging = {"path": None, "fd": None, "counter": 0,
                   "preserved": [], "current": None,
                   "identity": None, "candidate": None,
                   "teardown_intent": None,
                   "teardown_error": None, "survivor": None}

        def note_staging_dir(path):
            # Round 67: the staging directory the fixture
            # established is recorded in the ledger at
            # establishment; foreign names inside it are
            # never recorded.
            if path is not None:
                ledger.record("dir", cls._exact_text(path))

        def note_preserved(rel, staged_path):
            if (rel, staged_path) not in staging["preserved"]:
                staging["preserved"].append((rel, staged_path))
            ledger.record(
                "staged",
                rel + "\n" + cls._exact_text(staged_path))

        def claim_staging():
            if staging["fd"] is not None:
                return
            base = trash.name + ".stage"
            for suffix in ("", *(f"-{n}" for n in range(1, 33))):
                candidate = trash.with_name(base + suffix)
                try:
                    os.mkdir(candidate, 0o700)
                except FileExistsError:
                    continue
                except OSError as error:
                    raise OSError(
                        "removal staging unavailable") from error
                # Round 67: record the staging
                # directory this cleanup just created in
                # the ledger BEFORE sampling or opening
                # it, so a failed claim open still names
                # the surviving directory itself (never
                # foreign names inside it).
                staging["candidate"] = candidate
                note_staging_dir(candidate)
                try:
                    sampled = os.lstat(candidate)
                    staging_fd = os.open(
                        candidate,
                        os.O_RDONLY | os.O_DIRECTORY
                        | os.O_NOFOLLOW)
                except OSError as error:
                    raise OSError(
                        "removal staging unavailable") from error
                # Register before verification so no
                # failure leaks the descriptor.
                staging["fd"] = staging_fd
                staging["path"] = candidate
                ledger.register_fd(
                    staging_fd, "abs", cls._exact_text(candidate))
                try:
                    held_stat = os.fstat(staging_fd)
                except OSError:
                    held_stat = None
                if held_stat is None or (
                        held_stat.st_dev, held_stat.st_ino) != (
                            sampled.st_dev, sampled.st_ino):
                    raise OSError(
                        "removal staging replaced during "
                        f"claim at {candidate}; failing closed")
                # Round 28 (Sol r27 defect 2): record
                # the claimed directory's identity
                # only after verification. Teardown
                # removes the staging pathname only
                # while it still names this identity;
                # a claim whose identity never
                # verified is never removed by
                # pathname.
                staging["identity"] = (
                    held_stat.st_dev, held_stat.st_ino)
                return
            raise OSError(
                "no free removal staging name; failing closed")

        def staged_matches(staged_name, signature, digest):
            # Round 28 (Sol r27 defect 3): type-check
            # by stat before opening, and open
            # nonblocking. A FIFO substituted at the
            # source is renamed into staging whole;
            # a plain read-only open of a writerless
            # FIFO blocks forever, hanging cleanup
            # before it can restore or report the
            # substitution. A non-regular staged
            # entry is a mismatch and takes the
            # restore path.
            try:
                staged_stat = os.stat(
                    staged_name, dir_fd=staging["fd"],
                    follow_symlinks=False)
            except OSError:
                return False
            if not stat.S_ISREG(staged_stat.st_mode):
                return False
            try:
                fd = os.open(staged_name,
                             os.O_RDONLY | os.O_NOFOLLOW
                             | os.O_NONBLOCK,
                             dir_fd=staging["fd"])
            except OSError:
                return False
            try:
                held_stat = os.fstat(fd)
                if not stat.S_ISREG(held_stat.st_mode):
                    return False
                # The rename itself updates ctime, so
                # staged identity compares device,
                # inode, link count, size, and mtime
                # plus the content digest; the full
                # signature including ctime was already
                # verified through the held parent
                # descriptor immediately before the
                # rename.
                if (held_stat.st_dev, held_stat.st_ino,
                        held_stat.st_nlink, held_stat.st_size,
                        held_stat.st_mtime_ns) != (
                            signature[0], signature[1],
                            signature[2], signature[3],
                            signature[4]):
                    return False
                return cls._descriptor_digest(fd) == digest
            except OSError:
                return False
            finally:
                os.close(fd)

        pending_error = None
        try:
            try:
                held_dirs["."] = os.open(
                    trash,
                    os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
                ledger.register_fd(held_dirs["."], "rel", ".")
            except OSError:
                pass
            for entry in entries:
                entry_stat = verified(entry)
                if entry_stat is None:
                    continue
                rel = entry.relative_to(trash).as_posix()
                if stat.S_ISDIR(entry_stat.st_mode):
                    # Round 25: hold the verified
                    # directory open from phase one. The
                    # descriptor's own signature must
                    # match the record, and holding it
                    # pins the inode against recycling
                    # while phase two removes children.
                    try:
                        dir_fd = os.open(
                            entry,
                            os.O_RDONLY | os.O_DIRECTORY
                            | os.O_NOFOLLOW)
                    except OSError:
                        continue
                    # Round 26 (Sol r25 observation):
                    # register the descriptor for
                    # cleanup in the same step as its
                    # open, before verification, so an
                    # unexpected failure during
                    # verification cannot leak it past
                    # the finally that closes held_dirs.
                    held_dirs[rel] = dir_fd
                    ledger.register_fd(dir_fd, "rel", rel)
                    try:
                        if cls._entry_signature(
                                os.fstat(dir_fd)) != (
                                    created_entries[rel][0]):
                            del held_dirs[rel]
                            ledger.unregister_fd(dir_fd)
                            os.close(dir_fd)
                            continue
                    except OSError:
                        del held_dirs[rel]
                        ledger.unregister_fd(dir_fd)
                        os.close(dir_fd)
                        continue
                owned[rel] = entry_stat
            removed = set()
            for entry in entries:
                rel = entry.relative_to(trash).as_posix()
                if rel not in owned:
                    continue
                if stat.S_ISDIR(owned[rel].st_mode):
                    continue
                signature, digest = created_entries[rel]
                parent_rel = entry.parent.relative_to(
                    trash).as_posix()
                parent_fd = held_dirs.get(parent_rel)
                temp_parent_fd = None
                if parent_fd is None:
                    # The parent directory is not held
                    # (a foreign directory holding
                    # attempt files): open it now so
                    # verification and the staging
                    # rename address the same directory
                    # by descriptor.
                    try:
                        temp_parent_fd = os.open(
                            entry.parent,
                            os.O_RDONLY | os.O_DIRECTORY
                            | os.O_NOFOLLOW)
                        parent_fd = temp_parent_fd
                        ledger.register_fd(
                            temp_parent_fd, "rel", parent_rel)
                    except OSError:
                        owned.pop(rel, None)
                        continue
                try:
                    if verified(entry, parent_fd) is None:
                        # Round 25: a second-phase
                        # replacement is preserved and
                        # reported, never silently
                        # dropped from the foreign
                        # report.
                        owned.pop(rel, None)
                        continue
                    # Round 27 (Sol r26 defect 1):
                    # identity-bound removal. The
                    # round-26 unlink by name deleted
                    # a different regular file
                    # substituted between verification
                    # and removal. The verified entry
                    # is instead renamed no-replace
                    # into removal staging, re-verified
                    # there against its recorded
                    # identity and digest, and unlinked
                    # only on a match; a mismatch —
                    # including a directory substituted
                    # for the file, which the rename
                    # moves whole — is renamed back
                    # and preserved, never deleted. A
                    # genuine deletion failure restores
                    # the entry to its path and then
                    # propagates, so the caller
                    # restores the tree and surfaces
                    # the original error.
                    claim_staging()
                    staged_name = f"e{staging['counter']}"
                    staging["counter"] += 1
                    # Round 28 (Sol r27 defect 1):
                    # record the staging intent
                    # BEFORE the forward rename. An
                    # interruption landing after the
                    # rename completes but before
                    # bookkeeping previously stranded
                    # the entry in staging with the
                    # recovery handler seeing no
                    # pending entry; with the intent
                    # recorded first, recovery always
                    # knows the entry is mid-staging
                    # and renames it back or names
                    # its location. The intent is
                    # cleared only when the rename
                    # provably moved nothing
                    # (vanished source, occupied
                    # staging name) or after the
                    # entry is unlinked or restored.
                    staging["current"] = (
                        staged_name, parent_fd, entry.name, rel)
                    forward_mark = ledger.mark()
                    try:
                        cls._rename_noreplace_at(
                            parent_fd, entry.name,
                            staging["fd"], staged_name)
                    except FileNotFoundError:
                        # The verified entry vanished
                        # before the rename: nothing
                        # attempt-owned remains here.
                        staging["current"] = None
                        owned.pop(rel, None)
                        continue
                    except FileExistsError:
                        # The staging name is occupied:
                        # nothing moved, so the entry
                        # stays at its path, preserved
                        # and reported.
                        staging["current"] = None
                        owned.pop(rel, None)
                        continue
                    except cls._RenamePlaceholderRemains:
                        # Round 67: the staging name holds
                        # an unverified entry only when this
                        # call established a claim (the
                        # ledger holds entries from the
                        # call); clear the staging intent
                        # so recovery does not rename that
                        # entry back over this one. A signal
                        # this call did not establish is an
                        # ordinary failure: the intent
                        # stands and recovery proves the
                        # staged name absent.
                        if ledger.since(forward_mark):
                            staging["current"] = None
                        raise
                    staged_path = staging["path"] / staged_name
                    if not staged_matches(
                            staged_name, signature, digest):
                        try:
                            cls._rename_noreplace_at(
                                staging["fd"], staged_name,
                                parent_fd, entry.name)
                        except cls._RenamePlaceholderRemains:
                            # Round 67: a claim stranded by
                            # this rename-back is already
                            # recorded in the ledger by the
                            # rename helper; a signal the
                            # call did not establish records
                            # nothing. Either way the staged
                            # entry is preserved in staging.
                            note_preserved(rel, staged_path)
                        except OSError:
                            # The original name is
                            # occupied or the restore
                            # failed: the entry is
                            # preserved in staging and
                            # the report names its
                            # staging location.
                            note_preserved(rel, staged_path)
                        staging["current"] = None
                        owned.pop(rel, None)
                        continue
                    try:
                        os.unlink(staged_name,
                                  dir_fd=staging["fd"])
                    except FileNotFoundError:
                        # The verified entry vanished
                        # from staging: nothing remains
                        # to preserve.
                        pass
                    except OSError as error:
                        rename_back_mark = ledger.mark()
                        try:
                            cls._rename_noreplace_at(
                                staging["fd"], staged_name,
                                parent_fd, entry.name)
                        except cls._RenamePlaceholderRemains as restore_error:
                            # Round 67: name only claims
                            # this call established (ledger
                            # entries since the mark), by
                            # tree-relative path; a signal
                            # the call did not establish
                            # substitutes no destination.
                            note_preserved(rel, staged_path)
                            claim_texts = [
                                text for kind, text
                                in ledger.since(rename_back_mark)
                                if kind in ("rel", "claimabs")]
                            if claim_texts:
                                raise OSError(
                                    "removal staging entry "
                                    f"preserved at {staged_path}; "
                                    "rename claim placeholder "
                                    "preserved at "
                                    f"{', '.join(claim_texts)} "
                                    "(within the restored "
                                    "tree)") from restore_error
                            raise OSError(
                                "removal staging entry "
                                f"preserved at {staged_path}"
                            ) from restore_error
                        except OSError as restore_error:
                            note_preserved(rel, staged_path)
                            raise OSError(
                                "removal staging entry "
                                f"preserved at {staged_path}"
                            ) from restore_error
                        staging["current"] = None
                        raise
                    staging["current"] = None
                    removed.add(rel)
                    # Round 26 (Sol r25 defect 1):
                    # removal consumes ownership, so a
                    # foreign entry recreated at this
                    # path is named by the final walk
                    # instead of skipped as owned.
                    owned.pop(rel, None)
                finally:
                    if temp_parent_fd is not None:
                        if staging["current"] is not None and (
                                staging["current"][1]
                                == temp_parent_fd):
                            # An interruption caught the
                            # entry mid-staging: the
                            # outer handler renames it
                            # back through this
                            # descriptor, so ownership
                            # transfers there.
                            staging["temp_parent_fd"] = (
                                temp_parent_fd)
                        else:
                            ledger.unregister_fd(temp_parent_fd)
                            try:
                                os.close(temp_parent_fd)
                            except OSError:
                                pass
            for entry in entries:
                rel = entry.relative_to(trash).as_posix()
                if rel not in owned or rel in removed:
                    continue
                if not stat.S_ISDIR(owned[rel].st_mode):
                    continue
                dir_fd = held_dirs.get(rel)
                preserved = True
                if dir_fd is not None:
                    # Round 27: the re-verification and
                    # the rmdir address the directory
                    # through the same held parent
                    # descriptor, so a substituted
                    # parent pathname cannot redirect
                    # either operation.
                    parent_rel = entry.parent.relative_to(
                        trash).as_posix()
                    parent_fd = held_dirs.get(parent_rel)
                    try:
                        held_stat = os.fstat(dir_fd)
                        if parent_fd is not None:
                            entry_stat = os.stat(
                                entry.name, dir_fd=parent_fd,
                                follow_symlinks=False)
                        else:
                            entry_stat = os.lstat(entry)
                    except OSError:
                        entry_stat = None
                    # Round 25: full-signature
                    # re-verification immediately
                    # before rmdir — the path must
                    # still name the held inode with
                    # the held descriptor's exact
                    # signature (removing children
                    # legitimately changed the held
                    # directory's times, so the
                    # comparison is path against held
                    # descriptor, whose identity was
                    # bound to the record in phase
                    # one and whose inode cannot be
                    # recycled while held).
                    if entry_stat is not None and stat.S_ISDIR(
                            entry_stat.st_mode) and (
                                cls._entry_signature(entry_stat)
                                == cls._entry_signature(held_stat)):
                        try:
                            if parent_fd is not None:
                                os.rmdir(entry.name,
                                         dir_fd=parent_fd)
                            else:
                                entry.rmdir()
                            removed.add(rel)
                            # Round 26 (Sol r25 defect
                            # 1): removal consumes
                            # ownership for directories
                            # too, so a directory
                            # recreated at this path is
                            # named by the final walk.
                            owned.pop(rel, None)
                            preserved = False
                        except OSError:
                            # A created directory still
                            # holding foreign entries is
                            # preserved with them; the
                            # foreign report below names
                            # what remains.
                            pass
                if preserved:
                    owned.pop(rel, None)
        except BaseException as error:
            # Round 30 (Sol r29 defects 1-2): the
            # pending error is recorded and the
            # mid-staging entry is recovered here,
            # but reporting is deferred until
            # after teardown. Teardown can itself
            # preserve the staging pathname (a
            # failed parent open, exhausted
            # teardown names) or an entry can
            # arrive after this recovery; naming
            # only what a pre-teardown scan saw
            # preserved those silently behind the
            # already-pending exception. The
            # post-teardown scan below names every
            # preserved path before the diagnostic
            # is raised.
            pending_error = error
            # An entry caught mid-staging by an
            # interruption is renamed back to its
            # path before the failure propagates; if
            # the restore itself fails, the error
            # names the staging location where the
            # entry is preserved.
            #
            # Round 28 (Sol r27 defect 1): the
            # staging intent is recorded before the
            # forward rename, so this handler sees
            # every mid-staging entry, including
            # one whose forward rename completed
            # before an interruption. The restore
            # is guarded against interruptions of
            # its own: a rename-back that raises
            # anything leaves the entry stranded
            # only if it still sits in staging —
            # if the staged name is gone, the
            # restore landed (or the forward rename
            # never did) and nothing is stranded.
            # Preserved entries and unexpected
            # staging leftovers are named on every
            # exception exit path, not only in the
            # normal-path report.
            #
            # Round 29 (Sol r28 defects 1-2): the
            # intent is cleared only after the
            # rename-back outcome is determined.
            # Absence of the staged name is proven
            # by FileNotFoundError alone — any
            # other stat failure, including an
            # interruption of the stat itself,
            # leaves the entry's state unknown and
            # the staging location is named. The
            # leftover scan runs even when the
            # recovery steps are themselves
            # interrupted, and when no staging
            # descriptor was ever held (a failed
            # claim open) it falls back to a
            # pathname scan of the candidate
            # recorded before the open attempt.
            notes = []
            current = staging["current"]
            try:
                if current is not None:
                    staged_name, parent_fd, name, _rel = current
                    restored = False
                    try:
                        cls._rename_noreplace_at(
                            staging["fd"], staged_name,
                            parent_fd, name)
                        restored = True
                    except cls._RenamePlaceholderRemains:
                        # Round 67: a claim stranded by
                        # this rename-back is already
                        # recorded in the ledger by the
                        # rename helper; a signal the call
                        # did not establish substitutes no
                        # destination. The staged entry's
                        # outcome is determined by the
                        # stat below either way.
                        try:
                            os.stat(staged_name,
                                    dir_fd=staging["fd"],
                                    follow_symlinks=False)
                        except FileNotFoundError:
                            restored = True
                        except BaseException:
                            restored = False
                    except BaseException:
                        try:
                            os.stat(staged_name,
                                    dir_fd=staging["fd"],
                                    follow_symlinks=False)
                        except FileNotFoundError:
                            # The staged name is gone:
                            # the restore landed, or
                            # the forward rename never
                            # did. Nothing is stranded.
                            restored = True
                        except BaseException:
                            # The entry's state is
                            # unknown: it may still
                            # sit in staging, so its
                            # location is named below.
                            restored = False
                    if restored:
                        staging["current"] = None
                    else:
                        note_preserved(
                            _rel,
                            staging["path"] / staged_name)
            except BaseException:
                # A failure inside the recovery
                # accounting itself must not lose the
                # staged location: record it and
                # continue to teardown and reporting.
                if current is not None:
                    note_preserved(
                        current[3],
                        staging["path"] / current[0])
            # Round 30 (Sol r29 defects 1-2): no
            # scan and no raise here. The
            # post-teardown reporting below scans
            # every staging location teardown left
            # behind and raises the diagnostic
            # naming them, so paths preserved by
            # teardown itself are never stranded
            # behind this pending error.
        finally:
            # Round 28 (Sol r27 defect 2): an
            # emptied staging directory is removed
            # only while its pathname still names
            # the claimed directory; a pathname
            # naming a substitute — or a claim
            # whose identity never verified — is
            # preserved and reported, never
            # removed. A staging directory holding
            # preserved entries (or an entry caught
            # mid-staging) likewise stays for the
            # report to name.
            #
            # Round 29 (Sol r28 defect 3): sampling
            # the pathname and then removing it by
            # name left a window in which a
            # substitute installed after the sample
            # was removed instead. Teardown now
            # claims the directory entry atomically:
            # the staging pathname is renamed
            # no-replace to a teardown-unique name,
            # the renamed directory's identity is
            # verified against the claim (the held
            # descriptor pins the claimed inode, so
            # the comparison cannot be fooled by
            # recycling), and only the renamed,
            # verified directory is removed. An
            # identity mismatch renames the entry
            # back and preserves it; after a
            # removal, the parent directory is
            # scanned for the claimed identity so
            # a claimed directory that survived
            # elsewhere is named instead of
            # silently lost, and a staging
            # pathname reoccupied after the claim
            # rename is likewise preserved and
            # reported.
            #
            # Round 30 (Sol r29 defects 1-4):
            # every path teardown preserves is
            # recorded in ``report_paths`` —
            # including when the parent open fails
            # or every teardown name is occupied —
            # so both the normal report and the
            # post-teardown exception diagnostic
            # name it. The teardown candidate name
            # is recorded before the claim rename,
            # so an interruption during identity
            # verification still names the teardown
            # location; teardown failures are
            # captured instead of escaping the
            # ``finally`` unnamed, and every
            # descriptor close is attempted even
            # when teardown or an earlier close is
            # interrupted. After a removal, the
            # survivor scan and the reoccupation
            # probe both run unconditionally, and
            # a survivor gets one second
            # identity-verified removal attempt.
            def record_report_path(path):
                # Round 67: teardown-preserved locations
                # are recorded in the ledger at
                # establishment (staging directories as
                # ``dir`` entries, stranded claims as
                # claim entries recorded by the rename
                # helpers).
                note_staging_dir(path)

            def close_quietly(fd):
                ledger.unregister_fd(fd)
                try:
                    os.close(fd)
                except BaseException as close_error:
                    if staging["teardown_error"] is None:
                        staging["teardown_error"] = close_error

            try:
                if staging["path"] is not None \
                        and staging["current"] is None \
                        and not staging["preserved"] \
                        and staging["identity"] is not None \
                        and staging["fd"] is not None:
                    staging_path = staging["path"]
                    parent_fd = None
                    try:
                        try:
                            parent_fd = os.open(
                                staging_path.parent,
                                os.O_RDONLY | os.O_DIRECTORY
                                | os.O_NOFOLLOW)
                            ledger.register_fd(
                                parent_fd, "abs",
                                cls._exact_text(
                                    staging_path.parent))
                        except OSError:
                            # The staging pathname
                            # cannot be claimed for
                            # removal: preserve it and
                            # record it so every exit
                            # path names it.
                            record_report_path(staging_path)
                            parent_fd = None
                        if parent_fd is not None:
                            try:
                                held_stat = os.fstat(
                                    staging["fd"])
                            except OSError:
                                held_stat = None
                            if held_stat is None or (
                                    held_stat.st_dev,
                                    held_stat.st_ino) != (
                                        staging["identity"]):
                                record_report_path(staging_path)
                            else:
                                teardown_name = None
                                for n in range(33):
                                    candidate_name = (
                                        staging_path.name
                                        + f".teardown-{n}")
                                    # Record the
                                    # candidate before
                                    # the rename: an
                                    # interruption after
                                    # the rename takes
                                    # effect still finds
                                    # the teardown
                                    # location recorded.
                                    # A rename that
                                    # provably moved
                                    # nothing (occupied
                                    # name, or a failure
                                    # whose claim
                                    # placeholder was
                                    # removed again)
                                    # clears it; a
                                    # placeholder that
                                    # may remain keeps
                                    # the candidate
                                    # recorded below.
                                    staging["teardown_intent"] = (
                                        staging_path.parent
                                        / candidate_name)
                                    claim_mark = ledger.mark()
                                    try:
                                        cls._rename_noreplace_at(
                                            parent_fd,
                                            staging_path.name,
                                            parent_fd,
                                            candidate_name)
                                    except FileExistsError:
                                        staging[
                                            "teardown_intent"
                                        ] = None
                                        continue
                                    except cls._RenamePlaceholderRemains:
                                        # Round 67: the claim
                                        # placeholder may
                                        # remain at the
                                        # candidate only when
                                        # this call
                                        # established it
                                        # (ledger entries
                                        # since the mark,
                                        # recorded by the
                                        # rename helper
                                        # against the parent
                                        # descriptor's root).
                                        # A signal the call
                                        # did not establish
                                        # clears the intent
                                        # like an ordinary
                                        # failure.
                                        if ledger.since(claim_mark):
                                            record_report_path(
                                                staging[
                                                    "teardown_intent"])
                                        else:
                                            staging[
                                                "teardown_intent"
                                            ] = None
                                        break
                                    except OSError:
                                        staging[
                                            "teardown_intent"
                                        ] = None
                                        break
                                    teardown_name = candidate_name
                                    break
                                if teardown_name is None:
                                    # Every teardown
                                    # name is occupied
                                    # or the claim
                                    # rename failed: the
                                    # staging pathname
                                    # stays and is named
                                    # on every exit.
                                    record_report_path(
                                        staging_path)
                                else:
                                    teardown_path = (
                                        staging["teardown_intent"])
                                    staging["path"] = teardown_path
                                    ledger.discard(
                                        "dir",
                                        cls._exact_text(
                                            staging_path))
                                    note_staging_dir(teardown_path)
                                    try:
                                        renamed_stat = os.stat(
                                            teardown_name,
                                            dir_fd=parent_fd,
                                            follow_symlinks=False)
                                        identity_ok = (
                                            (renamed_stat.st_dev,
                                             renamed_stat.st_ino)
                                            == staging["identity"]
                                            and stat.S_ISDIR(
                                                renamed_stat.st_mode))
                                    except OSError:
                                        identity_ok = False
                                    if identity_ok:
                                        try:
                                            os.rmdir(
                                                teardown_name,
                                                dir_fd=parent_fd)
                                        except OSError:
                                            identity_ok = False
                                    if identity_ok:
                                        # The removal
                                        # landed; confirm
                                        # the claimed
                                        # directory is
                                        # actually gone.
                                        # The held
                                        # descriptor pins
                                        # its inode, so
                                        # finding the
                                        # claimed identity
                                        # in the parent
                                        # proves the
                                        # claimed directory
                                        # survived
                                        # elsewhere. Both
                                        # probes run
                                        # unconditionally:
                                        # a survivor and a
                                        # reoccupied
                                        # staging pathname
                                        # are each named.
                                        survivor = None
                                        try:
                                            for sibling in (
                                                    os.listdir(
                                                        parent_fd)):
                                                try:
                                                    sibling_stat = (
                                                        os.stat(
                                                            sibling,
                                                            dir_fd=(
                                                                parent_fd),
                                                            follow_symlinks=False))
                                                except OSError:
                                                    continue
                                                if (sibling_stat.st_dev,
                                                        sibling_stat.st_ino) \
                                                        == staging["identity"]:
                                                    survivor = sibling
                                                    break
                                        except OSError:
                                            survivor = None
                                        reoccupied = False
                                        try:
                                            os.lstat(staging_path)
                                        except OSError:
                                            reoccupied = False
                                        else:
                                            reoccupied = True
                                        if survivor is not None:
                                            # Round 67: record
                                            # the identified
                                            # survivor in the
                                            # ledger at
                                            # identification
                                            # time, before the
                                            # second removal
                                            # attempt, so an
                                            # interrupted
                                            # attempt still
                                            # names it. The
                                            # scan verified the
                                            # claimed identity,
                                            # and rmdir removes
                                            # only an empty
                                            # directory, so a
                                            # survivor still
                                            # holding entries
                                            # is preserved and
                                            # reported.
                                            survivor_path = (
                                                staging_path.parent
                                                / survivor)
                                            staging["survivor"] = (
                                                survivor_path)
                                            ledger.discard(
                                                "dir",
                                                cls._exact_text(
                                                    teardown_path))
                                            note_staging_dir(
                                                survivor_path)
                                            try:
                                                os.rmdir(
                                                    survivor,
                                                    dir_fd=parent_fd)
                                            except OSError:
                                                pass
                                            else:
                                                ledger.discard(
                                                    "dir",
                                                    cls._exact_text(
                                                        survivor_path))
                                                staging["survivor"] = None
                                                survivor = None
                                        if reoccupied:
                                            record_report_path(
                                                staging_path)
                                        staging["path"] = (
                                            staging_path.parent
                                            / survivor
                                            if survivor is not None
                                            else staging_path
                                            if reoccupied
                                            else None)
                                        if staging["path"] is None:
                                            ledger.discard(
                                                "dir",
                                                cls._exact_text(
                                                    teardown_path))
                                    else:
                                        # The renamed
                                        # entry is not
                                        # the claimed
                                        # directory (or
                                        # its removal
                                        # failed): rename
                                        # it back and
                                        # preserve it.
                                        try:
                                            cls._rename_noreplace_at(
                                                parent_fd,
                                                teardown_name,
                                                parent_fd,
                                                staging_path.name)
                                        except cls._RenamePlaceholderRemains:
                                            # Round 67: the
                                            # entry stays at
                                            # the teardown
                                            # name (its dir
                                            # entry stands)
                                            # and any claim
                                            # this call
                                            # established is
                                            # already recorded
                                            # in the ledger by
                                            # the rename
                                            # helper.
                                            record_report_path(
                                                teardown_path)
                                            record_report_path(
                                                staging_path)
                                        except OSError:
                                            record_report_path(
                                                teardown_path)
                                        else:
                                            staging["path"] = (
                                                staging_path)
                                            record_report_path(
                                                staging_path)
                    finally:
                        if parent_fd is not None:
                            close_quietly(parent_fd)
            except BaseException as teardown_error:
                # An interruption or failure inside
                # teardown must not escape unnamed
                # or skip the descriptor closes
                # below: capture it, record the
                # location teardown was working on,
                # and let the post-teardown
                # reporting name it.
                if staging["teardown_error"] is None:
                    staging["teardown_error"] = teardown_error
                if staging["survivor"] is not None:
                    # Round 67: a teardown-identified
                    # survivor was recorded at
                    # identification time; an interrupted
                    # second removal must not replace it
                    # with the old teardown intent.
                    record_report_path(staging["survivor"])
                    staging["path"] = staging["survivor"]
                elif staging["teardown_intent"] is not None:
                    record_report_path(
                        staging["teardown_intent"])
                    if staging["path"] is not None:
                        record_report_path(staging["path"])
                    staging["path"] = (
                        staging["teardown_intent"])
                elif staging["path"] is not None:
                    record_report_path(staging["path"])
            for dir_fd in held_dirs.values():
                close_quietly(dir_fd)
            if staging["fd"] is not None:
                close_quietly(staging["fd"])
                staging["fd"] = None
            temp_parent_fd = staging.get("temp_parent_fd")
            if temp_parent_fd is not None:
                close_quietly(temp_parent_fd)
        def verify_ledger_entries():
            """Prune ledger entries proven absent; mark unverified.

            Round 67: reporting names locations from the
            ledger record, never from directory scans.
            Verification only prunes: a recorded location
            whose ``lstat`` proves absence
            (``FileNotFoundError``) is discarded; a location
            whose verification fails any other way —
            including an interruption of the check itself —
            is named from its record as recorded but
            unverified instead of being dropped. Foreign
            names discovered by scanning are never recorded.
            """
            for kind, text in list(ledger.entries()):
                if kind == "dir":
                    path = text
                elif kind == "claimabs":
                    path = text
                elif kind == "rel":
                    path = cls._exact_text(trash) + "/" + text
                else:
                    continue
                try:
                    os.lstat(path)
                except FileNotFoundError:
                    ledger.discard(kind, text)
                except BaseException:
                    if kind == "dir":
                        ledger.discard("dir", text)
                        ledger.record("diru", text)

        def render_ledger_notes():
            notes = []
            for kind, text in ledger.entries():
                if kind == "rel":
                    notes.append(
                        f"{text} (rename claim placeholder "
                        "preserved)")
                elif kind == "claimabs":
                    notes.append(
                        f"rename claim placeholder preserved "
                        f"at {text}")
                elif kind == "staged":
                    rel, _sep, staged_path = text.partition("\n")
                    notes.append(
                        f"{rel} preserved in removal staging "
                        f"at {staged_path}")
                elif kind == "dir":
                    notes.append(
                        f"removal staging directory preserved "
                        f"at {text}")
                elif kind == "diru":
                    notes.append(
                        "removal staging directory could not "
                        f"be verified; recorded at {text}")
            return notes

        if pending_error is not None or (
                staging["teardown_error"] is not None):
            # Reporting runs after teardown and names every
            # location the ledger established — preserved
            # staged entries, stranded claims, and staging
            # directories teardown preserved — so nothing
            # established is stranded behind the pending
            # error. An entry caught mid-staging whose
            # recovery outcome is still undetermined is
            # recorded here before rendering.
            primary_error = pending_error
            if primary_error is None:
                primary_error = staging["teardown_error"]
            current = staging["current"]
            if current is not None:
                current_root = (
                    staging["path"] or staging["candidate"])
                if current_root is not None:
                    note_preserved(
                        current[3], current_root / current[0])
            verify_ledger_entries()
            notes = render_ledger_notes()
            if notes:
                report = cls._RemovalStagingReport(
                    "; ".join(notes) + ": entry removal failed")
                report.staging_locations = tuple(notes)
                raise report from primary_error
            raise primary_error
        foreign = []
        for root, dirs, files in os.walk(trash):
            for name in dirs + files:
                entry = Path(root) / name
                rel = entry.relative_to(trash).as_posix()
                if rel not in owned:
                    foreign.append(rel)
        # Round 67: the normal report names every location
        # the ledger established — preserved staged entries,
        # stranded in-tree and absolute claims, and staging
        # directories that survived teardown — alongside
        # the foreign tree entries above. Scanned foreign
        # names under staging roots are never named.
        verify_ledger_entries()
        for kind, text in ledger.entries():
            if kind == "rel":
                foreign.append(
                    f"{text} (rename claim placeholder "
                    "preserved)")
            elif kind == "claimabs":
                foreign.append(
                    f"rename claim placeholder preserved "
                    f"at {text}")
            elif kind == "staged":
                rel, _sep, staged_path = text.partition("\n")
                foreign.append(
                    f"{rel} (preserved in removal staging "
                    f"at {staged_path})")
            elif kind == "dir":
                foreign.append(
                    f"removal staging directory preserved "
                    f"at {text}")
            elif kind == "diru":
                foreign.append(
                    "removal staging directory could not be "
                    f"verified; recorded at {text}")
        return foreign

    @classmethod
    def _restored_discard_error(cls, recovery_state):
        """Render the bounded recovery outcome captured by the fixture.

        The record is ``(outcome, backup, entries, root)``:
        ``outcome`` is ``"restored"`` or ``"uncertain"``;
        ``backup`` is the canonical path the fixture
        established on a successful restore (``None`` when
        indeterminate); ``entries`` is the frozen ledger
        snapshot of ``(kind, text)`` pairs the operation
        established; ``root`` is the quarantine root a
        failed root restore established (``None`` when the
        tree location is indeterminate). Round 67: every
        established location renders on either outcome —
        tree-relative claims resolve against the restored
        tree on success and against the established
        quarantine root on failure, so no established
        location is dropped or left baseless. Anything
        outside that shape renders the fixed uncertainty
        diagnostic.
        """
        uncertain = OSError(
            "raw backup discard failed; restored location is uncertain")
        if (type(recovery_state) is not tuple
                or len(recovery_state) != 4):
            return uncertain
        outcome, backup, entries, root = recovery_state
        if type(entries) is not tuple:
            return uncertain
        if root is not None and type(root) is not str:
            return uncertain
        rendered = []
        for entry in entries:
            if type(entry) is not tuple or len(entry) != 2:
                return uncertain
            kind, text = entry
            if type(kind) is not str or type(text) is not str:
                return uncertain
            if kind == "rel":
                if outcome == "uncertain" and root is not None:
                    rendered.append(
                        f"{text} (rename claim placeholder "
                        f"preserved at {root}/{text})")
                else:
                    rendered.append(
                        f"{text} (rename claim placeholder "
                        "preserved)")
            elif kind == "claimabs":
                rendered.append(
                    f"rename claim placeholder preserved "
                    f"at {text}")
            elif kind == "staged":
                rel, sep, staged_path = text.partition("\n")
                if not sep:
                    return uncertain
                rendered.append(
                    f"{rel} preserved in removal staging "
                    f"at {staged_path}")
            elif kind == "dir":
                rendered.append(
                    f"removal staging directory preserved "
                    f"at {text}")
            elif kind == "diru":
                rendered.append(
                    "removal staging directory could not be "
                    f"verified; recorded at {text}")
            else:
                return uncertain
        suffix = (
            "; " + "; ".join(rendered) if rendered else "")
        if outcome == "restored" and type(backup) is type(Path()):
            return OSError(
                "raw backup discard failed; tree restored at "
                f"{backup}{suffix}")
        if outcome == "uncertain" and backup is None:
            root_text = (
                f"; tree remains at {root}"
                if root is not None else "")
            return OSError(
                "raw backup discard failed; restored location "
                f"is uncertain{root_text}{suffix}")
        return uncertain

    def _discard_attempt_backup(self, backup, proof):
        """Remove an attempt-owned backup via rename quarantine.

        Removal re-verifies identity and token immediately
        before deleting, renames the tree to an
        attempt-unique trash name in the same parent,
        verifies the quarantined tree's identity again,
        and deletes only attempt-created entries on a
        match. A mismatch renames the tree back and
        preserves it; a deletion failure likewise restores
        the canonical path before the failure is reported.
        The quarantine move and the restore are atomic
        no-replace renames per candidate.

        Round 67 (Sol r56): one operation-scoped recovery
        ledger is created here and carried through the
        operation's own call chain. Every location the
        fixture establishes — quarantine claims, staging
        directories and preserved entries, stranded rename
        claims, and a root restore's established quarantine
        root — is recorded in the ledger at establishment
        and rendered from its frozen snapshot, so no
        established location is dropped on any outcome
        route and no caller payload, replayed signal, or
        scanned foreign name can supply one. The pending
        exception is excluded from rendering; interrupts
        propagate unchanged.
        """
        if not self._backup_owned_by_attempt(backup, proof):
            return
        backup = Path(self._exact_text(backup))
        _identity, token, _marker_removed, created_entries = proof
        with self._ledger_scope() as ledger:
            ledger.register_root(
                self._exact_text(backup.parent))
            ledger.register_root(self._exact_text(backup))
            trash = None
            for candidate in self._quarantine_candidates(
                    backup, token):
                mark = ledger.mark()
                try:
                    self._rename_noreplace(backup, candidate)
                except FileExistsError:
                    continue
                except self._RenamePlaceholderRemains as error:
                    # A claim remains only when this call
                    # established one (ledger entries since
                    # the mark); a signal the call did not
                    # establish asserts no placeholder.
                    # The tree is still at the canonical
                    # path either way.
                    established = [
                        text for _kind, text
                        in ledger.since(mark)]
                    if established:
                        raise OSError(
                            f"quarantine claim placeholder "
                            f"remains at "
                            f"{', '.join(established)} for "
                            f"raw backup discard candidate "
                            f"{candidate}") from error
                    raise OSError(
                        f"quarantine rename failed for "
                        f"raw backup discard candidate "
                        f"{candidate}") from error
                trash = candidate
                break
            if trash is None:
                raise OSError(
                    "no free quarantine name for raw backup discard")
            try:
                if not self._backup_owned_by_attempt(trash, proof):
                    self._restore_quarantine(trash, backup)
                    return
                foreign = self._remove_attempt_entries(
                    trash, created_entries)
                if not foreign:
                    try:
                        trash.rmdir()
                        return
                    except OSError:
                        # An entry recreated after the
                        # final walk must still be named,
                        # never surfaced as a bare
                        # ENOTEMPTY from the quarantine
                        # root. Re-walk and report what
                        # remains through the same
                        # preserved-entries error.
                        foreign = sorted(
                            entry.relative_to(trash).as_posix()
                            for root, dirs, files in os.walk(trash)
                            for entry in [Path(root) / name
                                          for name in dirs + files])
                        if not foreign:
                            raise
            except OSError as error:
                try:
                    self._restore_quarantine(
                        trash, backup, cause=error)
                except (KeyboardInterrupt, SystemExit):
                    # Interrupts propagate unchanged; only
                    # ordinary failures take the
                    # fixed-diagnostic route.
                    raise
                except Exception:
                    restored_error = self._restored_discard_error(
                        ("uncertain", None, ledger.snapshot(),
                         ledger.established_root))
                else:
                    restored_error = self._restored_discard_error(
                        ("restored", backup, ledger.snapshot(),
                         None))
            else:
                restored_error = None
            if restored_error is not None:
                raise restored_error from None
            # The foreign-entries restore runs through the
            # same fixed-diagnostic handoff: an
            # indeterminate restore renders the uncertainty
            # diagnostic naming every established location;
            # interrupts propagate unchanged.
            try:
                self._restore_quarantine(trash, backup)
            except (KeyboardInterrupt, SystemExit):
                raise
            except Exception:
                raise self._restored_discard_error(
                    ("uncertain", None, ledger.snapshot(),
                     ledger.established_root)) from None
            raise OSError(
                f"foreign entries preserved in raw backup at "
                f"{backup}: {sorted(foreign)}")

    def _derived_backup_dir(self, session_id):
        return self.root / "backups" / session_id / "derived"

    def _derived_leftovers(self, session_id):
        """Every canonical derived-scope leftover path, pointer-free."""
        session_dir = self.root / session_id
        backup = self._derived_backup_dir(session_id)
        return (session_dir / "derived.stage", session_dir / "derived.scratch",
                session_dir / "derived.old", session_dir / "derived.publish.json",
                session_dir / "derived.publish.tmp",
                backup.with_name("derived.stage"), backup.with_name("derived.old"))

    # -- consent records -------------------------------------------------
    def create_session(self, session_id):
        assert SESSION_ID_RE.fullmatch(session_id), "session id must be opaque"
        with self._locked():
            assert session_id not in self.records, "session id already exists; never recycle an ID"
            # Round 16 audit: an ID carrying revocation
            # evidence (pending or durable) was already used
            # and revoked; it is never recycled for a new
            # session, even when no consent state file for it
            # survived to load.
            assert not self._revocation_recorded(session_id), \
                "session id already has revocation evidence; never recycle an ID"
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
                                          "forbidden_digests": set(),
                                          "staging": None, "scratch": None,
                                          "deletions": {}, "notifications": [],
                                          "seq": 0, "revocation_seq": None,
                                          "voided_releases": []}
            return self.records[session_id]

    def record_consent_a(self, session_id, role, yes):
        with self._locked():
            self.records[session_id]["seats"][role]["consent_a"] = bool(yes)

    def record_consent_b(self, session_id, role, yes, scope=None):
        if yes and scope is not None and (type(scope) is not str or not scope.strip()):
            raise ValueError("sharing scope must be a non-empty named scope")
        with self._locked():
            if yes and scope is not None and not self._is_opaque_id(session_id, scope):
                raise ValueError("sharing scope must be an opaque ID, never a "
                                 "recording ID, token, or local path")
            seat = self.records[session_id]["seats"][role]
            seat["consent_b"] = bool(yes)
            seat["scope"] = scope if yes else None

    def _revoked_for_trial(self, record, session_id):
        """Revocation present for trial gates: flags or evidence.

        Round 16: the start gate re-reads the revocation
        evidence itself, exactly like the export gate. The
        persisted per-seat flags alone are not the contract: a
        visible-but-unconfirmed (pending) withdrawal loads
        with both flags false (round 15) yet must refuse the
        start — no trial runs and no session data is created
        on a pending or durable revocation for either seat.
        """
        return (any(record["seats"][role]["revoked"] for role in SEATS)
                or self._revocation_recorded(session_id))

    def _discard_uncommitted_capture(self, session_id, raw_active,
                                     attempt_backup=None):
        """Discard only this start attempt's uncommitted capture.

        Round 17 scoped abort-discard exception (contract §3
        and §5): aborting a trial whose revocation evidence
        landed before completion may remove the in-progress
        capture created by the current start attempt — its
        recording tree, plus the raw backup copy that same
        attempt just made when it created one — because that
        capture was never consented into retention and
        discarding it honors the withdrawal signal. The
        removal is provably scoped: every target must be the
        canonical recording (or raw-backup) directory of
        this session, and the backup target is removed only
        when the caller proves this attempt created it
        (``attempt_backup``) — round 19: positive proof via
        exclusive destination creation plus a matching
        owner marker, never an ``exists()`` pre-check;
        round 20: the proof binds the created directory's
        identity and removal re-verifies it through a
        rename quarantine immediately before deleting, so
        a destination substituted at any point before
        removal is preserved. Backups of completed
        sessions, completed recordings, and other
        sessions' data are retained data under §5's
        pending-evidence deletion ban and are never
        touched here.
        """
        assert Path(raw_active) == self._recording_dir(session_id), \
            "abort discard target is not this session's recording tree"
        backup_path = None
        backup_proof = None
        if attempt_backup is not None:
            backup_path, backup_proof = attempt_backup
            assert Path(backup_path) == self._raw_backup_dir(session_id), \
                "abort discard target is not this session's raw backup"
        # Round 18: attempt every scoped removal even when
        # an earlier one fails, so one failed removal never
        # strands the other tree; the first failure is
        # reported after all removals were attempted.
        errors = []
        try:
            self._remove_tree(raw_active)
        except OSError as error:
            errors.append(error)
        if backup_path is not None:
            try:
                self._discard_attempt_backup(backup_path, backup_proof)
            except OSError as error:
                errors.append(error)
        if errors:
            raise errors[0]

    def _abort_attempt_capture(self, session_id, inv, raw_active,
                               attempt_backup):
        """Abort one start attempt: discard, then clear bindings.

        Round 18 (Sol r17): the attempt's bindings are
        cleared in a finally-style path independent of
        cleanup success. Cleanup runs before the bindings
        are cleared in the naive order, and the consent
        lock persists state on exit even when the
        operation raises — so a cleanup error (recording
        removed, backup removal refused) left raw pointers
        persisted against a removed tree. Here the
        bindings clear whether or not the discard
        succeeds, the failed removal still raises after
        the clear (reported, never swallowed), and the
        persisted state therefore never retains pointers
        to removed trees or half-cleared bindings.
        """
        try:
            self._discard_uncommitted_capture(
                session_id, raw_active, attempt_backup)
        finally:
            inv["capture_sources"] = None
            inv["actors"] = {}
            inv["trace_sha256"] = None
            inv["recording_id"] = None
            inv["forbidden_digests"] = set()
            inv["raw_active"] = inv["raw_backup"] = None

    # -- trial and export ------------------------------------------------
    def start_trial(self, session_id, runner):
        with self._locked():
            record = self.records[session_id]
            if self._revoked_for_trial(record, session_id):
                return "refused_revoked"
            if record["started"]:
                return "refused_already_started"
            if any(not record["seats"][role]["consent_a"] for role in SEATS):
                return "refused_missing_consent_a"
            inv = self.inventory[session_id]
            raw_active = self._recording_dir(session_id)
            raw_active.parent.mkdir(parents=True, exist_ok=True)
            # Round 17 runner-boundary gate: setup above is
            # not the gate. A withdrawal marker needs no
            # consent flock, so it can land after the first
            # gate read — during setup, for example inside
            # the parent mkdir. Re-read the evidence after
            # all setup, immediately before the runner is
            # invoked, and mark the session started only
            # after that check passes: evidence present at
            # this boundary refuses with zero runner calls
            # and ``started`` still false, so no capture ever
            # runs on a pending or durable revocation.
            if self._revoked_for_trial(record, session_id):
                return "refused_revoked"
            record["started"] = True
            result = runner(raw_active)
            # A marker can also land while the trial runs.
            # Re-read the evidence before binding or
            # completing: a marker landing mid-trial discards
            # the uncommitted capture instead of completing
            # the session (the ID stays started and
            # single-use; no capture is bound).
            if self._revoked_for_trial(record, session_id):
                self._abort_attempt_capture(session_id, inv, raw_active, None)
                return "refused_revoked"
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
                secrets = [inv["recording_id"]]
                for joined in actors.values():
                    secrets.extend((joined.get("actor"), joined.get("token")))
                inv["forbidden_digests"] = {
                    hashlib.sha256(form.encode()).hexdigest()
                    for value in secrets if type(value) is str and value
                    for form in (value, value.lower())}
                inv["forbidden_digests"].update(self._trace_actor_digests(sources[0]))
            backup = self._raw_backup_dir(session_id)
            backup.parent.mkdir(parents=True, exist_ok=True)
            self._verify_locks_current("raw backup copy")
            # Round 18: the evidence gate runs before the
            # backup copy is attempted, not only after it.
            # A pre-existing backup destination makes the
            # copy raise before a post-copy gate could run,
            # which bypassed the completion gate entirely
            # (Sol r17): the capture and its bindings
            # survived a pending revocation. Evidence
            # present here aborts before any copy is
            # attempted, and the prior backup — retained
            # data — is never touched.
            if self._revoked_for_trial(record, session_id):
                self._abort_attempt_capture(session_id, inv, raw_active, None)
                return "refused_revoked"

            def fail_backup(copy_error, discard_backup):
                # Round 18 abort routing, shared by every
                # backup failure below: current capture
                # discarded, bindings cleared. Evidence
                # present at the failure refuses as revoked;
                # without evidence the failure itself is
                # reported and completion fails closed —
                # ``completed`` is never marked on a failed
                # backup.
                revoked = self._revoked_for_trial(record, session_id)
                cleanup_error = None
                try:
                    self._abort_attempt_capture(
                        session_id, inv, raw_active, discard_backup)
                except OSError as error:
                    cleanup_error = error
                if revoked and cleanup_error is None:
                    return "refused_revoked"
                if cleanup_error is not None:
                    if revoked:
                        raise cleanup_error from copy_error
                    raise copy_error from cleanup_error
                raise copy_error

            # Round 19 positive ownership proof (Sol r18
            # defect 1): only a backup destination this
            # attempt provably created is part of its
            # uncommitted capture. The round-18
            # ``exists()`` pre-check proved nothing: another
            # writer could create the destination after the
            # check, and a copy failure before destination
            # creation (a source-scan PermissionError) then
            # discarded that writer's backup. The attempt
            # therefore creates the destination exclusively
            # — ``mkdir`` fails when the destination exists,
            # whoever created it and whenever — and records
            # an owner marker inside it. Abort discard
            # removes the backup only while that marker
            # still proves this attempt's creation; a
            # destination created by another writer, or
            # substituted for this attempt's afterwards,
            # carries no matching marker and is preserved
            # whatever the copy failure. A partial copy
            # inside an attempt-created destination may be
            # discarded; round 21 scopes that discard to
            # the entries this attempt created, so files
            # another writer writes inside the destination
            # are preserved and reported, never deleted
            # with the attempt's entries. Round 20:
            # the proof also binds the created directory's
            # identity (recorded at creation, marker
            # written through the held descriptor), and
            # removal re-verifies identity through a
            # rename quarantine immediately before
            # deleting — a substitute that received this
            # attempt's token, or one swapped in during
            # abort cleanup, names a different inode and
            # is preserved.
            # Round 20 identity-bound ownership (Sol r19
            # defect 2): the token alone authorized
            # deletion of a substitute that received this
            # attempt's marker after a substitution between
            # creation and the marker write. The attempt
            # therefore records the created directory's
            # identity immediately at creation — path
            # identity and held-descriptor identity must
            # agree — writes the marker through the held
            # descriptor, and requires identity plus token
            # for ownership at every later step. A
            # destination whose identity differs, or that
            # was not empty at creation, is another
            # writer's tree and is preserved. Bound: a
            # content-free empty shell swapped inside the
            # creation-to-identity-record window is
            # indistinguishable from this attempt's own
            # empty destination — but round 21 makes that
            # bound safe: deletion is entry-scoped to
            # the entries this attempt created, so a
            # foreign entry added to such a shell after
            # the emptiness check is preserved and
            # reported, never deleted with the attempt's
            # entries.
            owner_token = None
            backup_fd = None
            proof = None
            try:
                backup.mkdir(parents=False, exist_ok=False)
            except OSError as copy_error:
                return fail_backup(copy_error, None)
            # Round 21 (Sol r20B defect 5): the held
            # directory descriptor is closed by a finally
            # spanning every exit path from its
            # acquisition — the early copy-failure returns
            # previously bypassed the close, which sat in
            # a finally starting only at the completion
            # block.
            try:
                try:
                    identity = self._backup_path_identity(backup)
                    if identity is None:
                        raise OSError(
                            "raw backup destination vanished at creation")
                    backup_fd = os.open(backup, os.O_RDONLY | os.O_DIRECTORY)
                    created = os.fstat(backup_fd)
                    if (created.st_dev, created.st_ino) != identity:
                        raise OSError(
                            "raw backup destination substituted at creation")
                    owner_token = hashlib.sha256(
                        f"{session_id}|{os.getpid()}|{time.time_ns()}|{id(self)}"
                        .encode()).hexdigest()
                    # Round 23 (Sol r22 defects 1-2):
                    # ``created_entries`` maps each
                    # attempt-created entry to the
                    # identity recorded at its creation,
                    # and the proof holds the live
                    # mapping — updated the moment each
                    # entry is created — so a failure
                    # partway through precreation discards
                    # exactly the entries created so far
                    # instead of treating them as foreign
                    # (round 22 snapshotted the set into
                    # the proof only after the whole walk
                    # succeeded). Cleanup verifies each
                    # entry's recorded identity before
                    # removing it, so an entry replaced
                    # after creation is preserved as
                    # foreign, never deleted by path.
                    #
                    # Round 24 (Sol r23 defect 1): the
                    # recorded identity is a
                    # ``(signature, digest)`` pair — the
                    # full entry signature (device,
                    # inode, link count, size,
                    # modification and change times),
                    # never the inode number alone, plus
                    # the SHA-256 of the bytes this
                    # attempt wrote for files. A foreign
                    # file recreated at an attempt path
                    # with a recycled inode number
                    # differs in change time and digest,
                    # so the sweep and cleanup reject
                    # it. File records start as the
                    # empty placeholder's signature and
                    # the empty digest, and are updated
                    # to the filled signature and
                    # content digest when the fill
                    # completes (or to the partial
                    # signature and prefix digest when a
                    # fill fails partway). Directory
                    # records are refreshed after each
                    # child creation inside them and at
                    # the post-copy sweep, since creating
                    # a child changes the parent
                    # directory's own signature.
                    created_entries = {}
                    proof = (backup, (identity, owner_token, False,
                                      created_entries))
                    # Emptiness is verified through the held
                    # descriptor immediately before the
                    # marker write (round 21): a destination
                    # carrying foreign content at that point
                    # is never adopted.
                    if os.listdir(backup_fd):
                        raise OSError(
                            "raw backup destination not empty at creation")
                    self._write_backup_owner_marker(backup_fd, owner_token)
                    marker_stat = os.stat(
                        self._BACKUP_OWNER_MARKER, dir_fd=backup_fd,
                        follow_symlinks=False)
                    created_entries[self._BACKUP_OWNER_MARKER] = (
                        self._entry_signature(marker_stat),
                        hashlib.sha256(owner_token.encode()).hexdigest())
                    if not self._backup_owned_by_attempt(backup, proof[1]):
                        raise OSError(
                            "raw backup ownership lost before copy")
                    # Round 21 entry-scoped ownership (Sol
                    # r20B defect 1): record every entry the
                    # copy creates from the source tree, so
                    # abort discard removes only
                    # attempt-created entries and preserves
                    # foreign ones — including an entry
                    # added to an adopted empty shell after
                    # the emptiness check.
                    #
                    # Round 22 creation-derived ownership
                    # (Sol r21 defect 1): the round-21
                    # record was source-derived — every
                    # source entry was recorded as
                    # attempt-created before the copy ran.
                    # A foreign ``nested/`` directory added
                    # after the emptiness check was reused
                    # by ``copytree(dirs_exist_ok=True)``,
                    # recorded as attempt-created, and
                    # removed by abort cleanup once its
                    # copied children were gone. Ownership
                    # is therefore derived from creation,
                    # not from the source listing: before
                    # the copy, the attempt creates every
                    # destination entry itself —
                    # directories with ``exist_ok=False``
                    # and files as exclusive placeholders
                    # the copy then fills — and records an
                    # entry
                    # only when its own creation succeeds.
                    # A destination entry that already
                    # exists at its creation moment is
                    # foreign: a foreign directory is
                    # copied into but never recorded (so
                    # abort cleanup preserves it even when
                    # it holds only attempt files at
                    # cleanup time), and a foreign file or
                    # symlink at a source entry's path
                    # fails the copy closed instead of
                    # being overwritten. Creation is
                    # atomic per entry, so a foreign entry
                    # landing at any point before its
                    # creation moment is detected, never
                    # adopted.
                    #
                    # Round 23 descriptor-bound fill (Sol
                    # r22 defect 1): round 22 closed each
                    # placeholder descriptor and let the
                    # copy reopen the path, so a foreign
                    # file renamed over the placeholder
                    # between close and fill was
                    # overwritten by the copy and then
                    # deleted by abort cleanup on the
                    # strength of its recorded path. The
                    # placeholder descriptors now stay
                    # open and the copy fills through them
                    # (``copy_function``), so the bytes
                    # land in the inode this attempt
                    # exclusively created whatever the
                    # path names by fill time; the fill
                    # verifies the path still names that
                    # inode, and a post-copy sweep
                    # re-verifies every recorded entry's
                    # identity, failing closed on any
                    # replacement during the copy. Each
                    # entry's identity is recorded at
                    # creation in the live proof mapping
                    # (defect 2), so cleanup
                    # identity-verifies every removal.
                    #
                    # Round 24 (Sol r23 defects 1-2): the
                    # fill no longer closes its descriptor
                    # — filled descriptors and created
                    # directory descriptors stay open
                    # through the post-copy sweep, so no
                    # recorded inode can be recycled
                    # while the sweep compares it, and
                    # the sweep verifies the full
                    # signature plus the content digest
                    # recorded at fill completion. Every
                    # descriptor is registered for
                    # cleanup in the same step as its
                    # exclusive open, before any
                    # ``fstat``: round 23 sampled the
                    # identity before registering, so an
                    # ``fstat`` failure leaked the
                    # descriptor and left the placeholder
                    # untracked. Identity sampling falls
                    # back to ``lstat`` of the path when
                    # ``fstat`` fails; only when both
                    # fail is the entry recorded with an
                    # unsampled (``None``) signature,
                    # which cleanup preserves and
                    # reports rather than removes.
                    placeholders = {}
                    filled = {}
                    created_dirs = {}
                    copy_verified = False

                    def sampled_signature(fd, path):
                        try:
                            return self._entry_signature(os.fstat(fd))
                        except OSError:
                            try:
                                return self._entry_signature(
                                    os.lstat(path))
                            except OSError:
                                return None

                    def refresh_parent_signature(rel):
                        parent_rel, separator, _name = rel.rpartition("/")
                        if not separator or parent_rel not in created_entries:
                            return
                        if created_entries[parent_rel][1] is not None:
                            return
                        # Round 25 (Sol r24 defect 1):
                        # sample through the held parent
                        # descriptor, never the path
                        # alone. A pathname sample trusts
                        # whichever directory the path
                        # names at refresh time, so a
                        # parent replaced before the
                        # refresh was recorded as
                        # attempt-owned and cleanup could
                        # delete it. The path must still
                        # name the held inode (itself
                        # verified against the mkdir
                        # sample at creation); on any
                        # mismatch the prior record stands
                        # and cleanup preserves the
                        # replacement as foreign.
                        dir_fd = created_dirs.get(parent_rel)
                        if dir_fd is None:
                            return
                        recorded = created_entries[parent_rel][0]
                        try:
                            held_stat = os.fstat(dir_fd)
                            placed_stat = os.lstat(
                                backup / parent_rel)
                        except OSError:
                            return
                        if (placed_stat.st_dev,
                                placed_stat.st_ino) != (
                                    held_stat.st_dev,
                                    held_stat.st_ino):
                            return
                        if recorded is not None and (
                                recorded[0], recorded[1]) != (
                                    held_stat.st_dev,
                                    held_stat.st_ino):
                            return
                        created_entries[parent_rel] = (
                            self._entry_signature(held_stat), None)

                    try:
                        for root, dirs, files in os.walk(raw_active):
                            root = Path(root)
                            kept_dirs = []
                            for name in dirs:
                                source_entry = root / name
                                rel = source_entry.relative_to(
                                    raw_active).as_posix()
                                destination = backup / rel
                                if source_entry.is_symlink():
                                    # Recording trees hold regular
                                    # files and directories only; a
                                    # symlink source entry is
                                    # outside the recording
                                    # contract and fails closed
                                    # rather than being copied
                                    # through.
                                    raise OSError(
                                        "raw backup source entry is a "
                                        f"symlink: {rel}")
                                else:
                                    kept_dirs.append(name)
                                    try:
                                        destination.mkdir(exist_ok=False)
                                    except FileExistsError:
                                        entry_stat = os.lstat(destination)
                                        if not stat.S_ISDIR(
                                                entry_stat.st_mode):
                                            raise OSError(
                                                "raw backup destination "
                                                "entry is not a directory: "
                                                f"{rel}")
                                        # Foreign directory: the copy
                                        # may fill it, but it is
                                        # never recorded as
                                        # attempt-created.
                                    else:
                                        sample_error = None
                                        try:
                                            dir_signature = (
                                                self._entry_signature(
                                                    os.lstat(destination)))
                                        except OSError as error:
                                            # Round 26 (Sol r25
                                            # observation): keep
                                            # the sampling
                                            # failure so the
                                            # fail-closed error
                                            # below names it
                                            # instead of
                                            # reporting a
                                            # replacement that
                                            # may never have
                                            # happened.
                                            dir_signature = None
                                            sample_error = error
                                        if sample_error is not None:
                                            # Round 27 (Sol
                                            # r26 defect 2):
                                            # a sampling
                                            # failure takes
                                            # the fail-closed
                                            # path before
                                            # any open. The
                                            # round-26 code
                                            # attempted the
                                            # holding open
                                            # anyway, so an
                                            # open failure
                                            # masked the
                                            # chained sampling
                                            # diagnostic.
                                            raise OSError(
                                                "raw backup entry "
                                                "could not be "
                                                "sampled after "
                                                "creation: "
                                                f"{rel}: "
                                                f"{sample_error}"
                                            ) from sample_error
                                        created_entries[rel] = (
                                            dir_signature, None)
                                        dir_fd = os.open(
                                            destination,
                                            os.O_RDONLY | os.O_DIRECTORY
                                            | os.O_NOFOLLOW)
                                        # Round 25 (Sol r24
                                        # defect 1): the opened
                                        # directory must be
                                        # the one sampled
                                        # right after mkdir.
                                        # Round 24 overwrote
                                        # the mkdir sample
                                        # with whichever
                                        # directory open
                                        # found, so a
                                        # replacement in
                                        # between became the
                                        # held, attempt-owned
                                        # directory. A
                                        # mismatch is
                                        # foreign: never
                                        # held, never
                                        # recorded, and the
                                        # copy fails closed
                                        # (a sampling failure
                                        # already failed
                                        # closed above,
                                        # before this open).
                                        try:
                                            held_stat = os.fstat(
                                                dir_fd)
                                        except OSError as error:
                                            held_stat = None
                                            fstat_error = error
                                        else:
                                            fstat_error = None
                                        if held_stat is None \
                                                or (held_stat.st_dev,
                                                    held_stat.st_ino) \
                                                != (dir_signature[0],
                                                    dir_signature[1]):
                                            os.close(dir_fd)
                                            del created_entries[rel]
                                            raise OSError(
                                                "raw backup entry "
                                                "replaced during "
                                                f"copy: {rel}"
                                            ) from fstat_error
                                        created_dirs[rel] = dir_fd
                                        created_entries[rel] = (
                                            self._entry_signature(
                                                held_stat),
                                            None)
                                        refresh_parent_signature(rel)
                            dirs[:] = kept_dirs
                            for name in files:
                                source_entry = root / name
                                rel = source_entry.relative_to(
                                    raw_active).as_posix()
                                destination = backup / rel
                                if source_entry.is_symlink():
                                    raise OSError(
                                        "raw backup source entry is a "
                                        f"symlink: {rel}")
                                try:
                                    placeholder = os.open(
                                        destination,
                                        os.O_RDWR | os.O_CREAT
                                        | os.O_EXCL, 0o600)
                                except FileExistsError:
                                    raise OSError(
                                        "raw backup destination entry "
                                        f"already exists: {rel}")
                                placeholders[rel] = placeholder
                                created_entries[rel] = (
                                    sampled_signature(
                                        placeholder, destination),
                                    hashlib.sha256(b"").hexdigest())
                                refresh_parent_signature(rel)

                        def fill_via_descriptor(source_entry,
                                                destination_entry):
                            rel = Path(destination_entry).relative_to(
                                backup).as_posix()
                            fd = placeholders.pop(rel, None)
                            if fd is None:
                                # A source entry that appeared
                                # after the precreation walk is
                                # still created exclusively and
                                # recorded at creation; a path
                                # already occupied is foreign
                                # and fails the copy closed.
                                try:
                                    fd = os.open(
                                        destination_entry,
                                        os.O_RDWR | os.O_CREAT
                                        | os.O_EXCL, 0o600)
                                except FileExistsError:
                                    raise OSError(
                                        "raw backup destination entry "
                                        f"already exists: {rel}")
                                placeholders[rel] = fd
                                created_entries[rel] = (
                                    sampled_signature(
                                        fd, destination_entry),
                                    hashlib.sha256(b"").hexdigest())
                                refresh_parent_signature(rel)
                                placeholders.pop(rel, None)
                            digest = hashlib.sha256()
                            try:
                                source_stat = os.lstat(source_entry)
                                if not stat.S_ISREG(
                                        source_stat.st_mode):
                                    raise OSError(
                                        "raw backup source entry is "
                                        f"not a regular file: {rel}")
                                with open(source_entry,
                                          "rb") as source_stream:
                                    while True:
                                        chunk = source_stream.read(
                                            1024 * 1024)
                                        if not chunk:
                                            break
                                        view = memoryview(chunk)
                                        while view:
                                            written = os.write(fd, view)
                                            digest.update(
                                                view[:written])
                                            view = view[written:]
                                os.fchmod(fd, stat.S_IMODE(
                                    source_stat.st_mode))
                                os.utime(fd, ns=(
                                    source_stat.st_atime_ns,
                                    source_stat.st_mtime_ns))
                                held_stat = os.fstat(fd)
                                placed_stat = os.lstat(
                                    destination_entry)
                                if (placed_stat.st_dev,
                                        placed_stat.st_ino) != (
                                            held_stat.st_dev,
                                            held_stat.st_ino):
                                    raise OSError(
                                        "raw backup entry replaced "
                                        f"during copy: {rel}")
                            except BaseException:
                                # Record the partial state
                                # actually on disk so abort
                                # cleanup can still recognize
                                # (and remove) this attempt's
                                # own partial fill; if the
                                # signature cannot be sampled,
                                # the creation record stands
                                # and cleanup preserves the
                                # entry instead.
                                partial_signature = sampled_signature(
                                    fd, destination_entry)
                                if partial_signature is not None:
                                    created_entries[rel] = (
                                        partial_signature,
                                        digest.hexdigest())
                                os.close(fd)
                                raise
                            created_entries[rel] = (
                                self._entry_signature(held_stat),
                                digest.hexdigest())
                            filled[rel] = fd
                            return destination_entry

                        shutil.copytree(
                            raw_active, backup, dirs_exist_ok=True,
                            copy_function=fill_via_descriptor)
                        if placeholders:
                            raise OSError(
                                "raw backup source entry vanished "
                                "during copy: "
                                f"{sorted(placeholders)}")
                        for rel, recorded in list(
                                created_entries.items()):
                            signature, digest = recorded
                            try:
                                placed_stat = os.lstat(backup / rel)
                            except OSError:
                                raise OSError(
                                    "raw backup entry replaced "
                                    f"during copy: {rel}")
                            if digest is None:
                                dir_fd = created_dirs.get(rel)
                                if dir_fd is None or signature is None:
                                    raise OSError(
                                        "raw backup entry replaced "
                                        f"during copy: {rel}")
                                held_stat = os.fstat(dir_fd)
                                if (placed_stat.st_dev,
                                        placed_stat.st_ino) != (
                                            held_stat.st_dev,
                                            held_stat.st_ino):
                                    raise OSError(
                                        "raw backup entry replaced "
                                        f"during copy: {rel}")
                                created_entries[rel] = (
                                    self._entry_signature(held_stat),
                                    None)
                                continue
                            if signature is None or (
                                    self._entry_signature(placed_stat)
                                    != signature):
                                raise OSError(
                                    "raw backup entry replaced "
                                    f"during copy: {rel}")
                            held_fd = filled.get(rel)
                            if held_fd is not None:
                                placed_digest = (
                                    self._descriptor_digest(held_fd))
                            else:
                                # Round 28 (Sol r27 defect
                                # 3, audit): nonblocking
                                # open plus a type check,
                                # so a FIFO substituted
                                # after the placed-stat
                                # check fails closed as a
                                # replacement instead of
                                # hanging the sweep.
                                read_fd = os.open(
                                    backup / rel,
                                    os.O_RDONLY | os.O_NOFOLLOW
                                    | os.O_NONBLOCK)
                                try:
                                    if not stat.S_ISREG(
                                            os.fstat(
                                                read_fd).st_mode):
                                        raise OSError(
                                            "raw backup entry "
                                            "replaced during "
                                            f"copy: {rel}")
                                    placed_digest = (
                                        self._descriptor_digest(read_fd))
                                finally:
                                    os.close(read_fd)
                            if placed_digest != digest:
                                raise OSError(
                                    "raw backup entry replaced "
                                    f"during copy: {rel}")
                        copy_verified = True
                    finally:
                        # Round 24: on a copy failure, refresh
                        # each still-held entry's record from
                        # its held descriptor before closing
                        # it. The descriptor pins the inode
                        # this attempt exclusively created,
                        # so the signature and digest read
                        # through it describe the attempt's
                        # own partial state (a partial fill,
                        # or bytes written into the
                        # placeholder inode before the
                        # failure) and abort cleanup can
                        # recognize and discard it. A path
                        # that no longer names the held
                        # inode is a replacement: its record
                        # is left untouched, so cleanup
                        # preserves it as foreign. A
                        # verified copy skips the refresh:
                        # its records already describe the
                        # swept state.
                        #
                        # Round 25 (Sol r24 defect 2): the
                        # refresh covers created directories
                        # too. copytree collects a child
                        # fill's OSError and still runs
                        # copystat on the destination
                        # directory before raising, changing
                        # its recorded times; refreshing
                        # only files left the directory's
                        # stale signature failing cleanup's
                        # first phase, so the attempt's own
                        # directory survived as foreign.
                        # Directory records refresh from
                        # their held descriptors under the
                        # same path-names-held-inode check,
                        # and only when the held inode is
                        # the recorded one.
                        for rel, held_fd in (
                                [] if copy_verified else
                                list(placeholders.items())
                                + list(filled.items())):
                            try:
                                held_stat = os.fstat(held_fd)
                                placed_stat = os.lstat(backup / rel)
                            except OSError:
                                continue
                            if (placed_stat.st_dev,
                                    placed_stat.st_ino) != (
                                        held_stat.st_dev,
                                        held_stat.st_ino):
                                continue
                            try:
                                created_entries[rel] = (
                                    self._entry_signature(held_stat),
                                    self._descriptor_digest(held_fd))
                            except OSError:
                                continue
                        for rel, dir_fd in (
                                [] if copy_verified else
                                list(created_dirs.items())):
                            recorded = created_entries.get(rel)
                            if recorded is None or recorded[0] is None:
                                continue
                            try:
                                held_stat = os.fstat(dir_fd)
                                placed_stat = os.lstat(backup / rel)
                            except OSError:
                                continue
                            if (placed_stat.st_dev,
                                    placed_stat.st_ino) != (
                                        held_stat.st_dev,
                                        held_stat.st_ino):
                                continue
                            if (recorded[0][0], recorded[0][1]) != (
                                    held_stat.st_dev,
                                    held_stat.st_ino):
                                continue
                            created_entries[rel] = (
                                self._entry_signature(held_stat),
                                None)
                        for held_fd in (
                                list(placeholders.values())
                                + list(filled.values())
                                + list(created_dirs.values())):
                            try:
                                os.close(held_fd)
                            except OSError:
                                pass
                    if not self._backup_owned_by_attempt(backup, proof[1]):
                        raise OSError(
                            "raw backup ownership lost during copy")
                except (OSError, shutil.Error) as copy_error:
                    discard_backup = (
                        proof if proof is not None
                        and self._backup_owned_by_attempt(backup, proof[1])
                        else None)
                    return fail_backup(copy_error, discard_backup)
                inv["raw_active"], inv["raw_backup"] = raw_active, backup
                # Round 17 completion gate: a marker can land
                # after the post-runner check — at backup-copy
                # entry, during the copy, or while binding.
                # Re-read the evidence after the backup copies,
                # immediately before the session is marked
                # completed. Evidence present here aborts the
                # uncommitted capture: the scoped discard
                # removes only this attempt's recording tree
                # and the backup copy it just made, every
                # binding this attempt set is cleared, and
                # ``completed`` stays false — no completion
                # side effects survive.
                if self._revoked_for_trial(record, session_id):
                    self._abort_attempt_capture(
                        session_id, inv, raw_active, proof)
                    return "refused_revoked"
                # The owner marker is attempt scaffolding, not
                # capture data: remove it before completion so
                # the retained backup is exactly the recording
                # copy. Ownership lost at this point — the
                # destination was substituted after the copy —
                # fails closed through the same abort routing,
                # preserving the substitute. Round 20: marker
                # removal is setup, not the completion gate —
                # a withdrawal can become visible at the
                # unlink itself, after any earlier check, so
                # the gate below re-reads the evidence after
                # removal.
                try:
                    if not self._backup_owned_by_attempt(backup, proof[1]):
                        raise OSError(
                            "raw backup ownership lost before completion")
                    os.unlink(self._BACKUP_OWNER_MARKER, dir_fd=backup_fd)
                    proof = (backup, (identity, owner_token, True,
                                      created_entries))
                    if self._backup_path_identity(backup) != identity:
                        raise OSError(
                            "raw backup substituted during marker removal")
                except OSError as copy_error:
                    discard_backup = (
                        proof if self._backup_owned_by_attempt(
                            backup, proof[1]) else None)
                    return fail_backup(copy_error, discard_backup)
                # Round 20 completion gate after marker
                # removal (Sol r19 defect 1): the evidence
                # re-read runs after the marker unlink.
                # Evidence present here — a withdrawal that
                # became visible at or after the unlink —
                # aborts the uncommitted capture through
                # the scoped discard (the identity-bound
                # proof still authorizes the backup discard
                # with the marker gone) and ``completed``
                # stays false.
                #
                # Round 21 final gate ordering (Sol r20B
                # defect 4): the destination identity is
                # re-verified after the evidence re-read,
                # as the literal last check before
                # ``completed`` is recorded. The round-20
                # order compared identity before the
                # evidence read, so a backup substituted
                # inside that read — after the last
                # identity comparison — completed with a
                # foreign backup bound. Now a substitution
                # landing during or after the evidence
                # read fails the identity re-verification
                # and fails closed, preserving the
                # substitute. Round 22 cutoffs (Sol r21
                # defect 4, contract §3 states the same
                # bounds): the withdrawal cutoff is this
                # final evidence read — a withdrawal
                # landing after it does not abort the
                # trial and is instead a post-completion
                # withdrawal governed by §7 deletion of
                # retained data; the substitution cutoff
                # is the identity sample immediately
                # below — a substitution landing after
                # that sample is outside the
                # cooperating-writer model.
                if self._revoked_for_trial(record, session_id):
                    self._abort_attempt_capture(
                        session_id, inv, raw_active, proof)
                    return "refused_revoked"
                if self._backup_path_identity(backup) != identity:
                    discard_backup = (
                        proof if self._backup_owned_by_attempt(
                            backup, proof[1]) else None)
                    return fail_backup(
                        OSError("raw backup substituted before completion"),
                        discard_backup)
                record["completed"] = True
                return "trial_completed"
            finally:
                if backup_fd is not None:
                    os.close(backup_fd)

    def export_gate(self, session_id, requested_scope):
        with self._locked():
            return self._export_gate_locked(session_id, requested_scope)

    def _export_gate_locked(self, session_id, requested_scope):
        record = self.records[session_id]
        if not record["completed"]:
            return "refused_trial_not_completed"
        if (any(record["seats"][role]["revoked"] for role in SEATS)
                or self._revocation_recorded(session_id)):
            return "refused_revoked"
        if any(not record["seats"][role]["consent_a"] for role in SEATS):
            return "refused_missing_consent_a"
        if type(requested_scope) is not str or not requested_scope.strip():
            return "refused_missing_scope"
        if not self._is_opaque_id(session_id, requested_scope):
            return "refused_invalid_scope"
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
        """Remove a file, symlink, or directory tree; absent is fine."""
        if path is None:
            return
        path = Path(path)
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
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

    # -- publish journal: explicit swap-phase markers --------------------
    def _journal_path(self, session_id):
        return self.root / session_id / "derived.publish.json"

    def _write_journal(self, session_id, payload):
        # Journal writes are state mutations: verify lock currency
        # before the staging write and replace relative to a
        # pinned session-directory fd, so path replacement cannot
        # redirect the journal and no second holder can journal
        # concurrently (directory flock).
        self._verify_locks_current("journal write")
        path = self._journal_path(session_id)
        staging = path.with_name("derived.publish.tmp")
        _write_json(staging, payload)
        self._verify_locks_current("journal replace")
        dir_fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            self._verify_locks_current("journal replace")
            held = os.fstat(dir_fd)
            current = os.stat(path.parent)
            if (held.st_dev, held.st_ino) != (current.st_dev, current.st_ino):
                raise OSError("session directory replaced during critical "
                              "section; refusing journal replace")
            os.replace(staging.name, path.name,
                       src_dir_fd=dir_fd, dst_dir_fd=dir_fd)
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)

    def _journal_binding_valid(self, session_id, journal):
        """True only for a journal whose binding fields are well-formed.

        Labels must be exactly the fixed neutral vocabulary,
        digests must cover exactly the four handoff files with
        SHA-256 hex values, the trace digest must be SHA-256 hex,
        and the scope must be an opaque ID. Validation runs before
        any binding is persisted or applied, so a malformed
        ``committed`` journal (an actor ID as a label, a local path
        as a digest) can never overwrite the prior binding.
        """
        if type(journal) is not dict:
            return False
        digests = journal.get("digests")
        labels = journal.get("labels")
        trace = journal.get("trace_sha256")
        # Type-check every field before any set()/comparison: a
        # list-valued label (or any non-string label/digest) is
        # malformed, never a TypeError that stops recovery.
        if not (
            self._is_opaque_id(session_id, journal.get("scope"))
            and type(digests) is dict
            and all(type(name) is str for name in digests)
            and set(digests) == HANDOFF_FILES
            and all(type(digest) is str and _TOKEN_SHAPE_RE.fullmatch(digest)
                    for digest in digests.values())
            and type(labels) is list
            and all(type(label) is str for label in labels)
            and len(labels) == len(NEUTRAL_LABELS)
            and set(labels) == NEUTRAL_LABELS
            and type(trace) is str and bool(_TOKEN_SHAPE_RE.fullmatch(trace))):
            return False
        # The recorded prior binding (round 9, used by recovery
        # undo) must itself be well-formed when present: None, or
        # a binding-shaped record validated the same way.
        prior = journal.get("prior_binding")
        if prior is None:
            return True
        if type(prior) is not dict:
            return False
        p_digests = prior.get("digests")
        p_labels = prior.get("labels")
        p_trace = prior.get("trace_sha256")
        return (
            self._is_opaque_id(session_id, prior.get("scope"))
            and type(p_digests) is dict
            and all(type(name) is str for name in p_digests)
            and set(p_digests) == HANDOFF_FILES
            and all(type(d) is str and _TOKEN_SHAPE_RE.fullmatch(d)
                    for d in p_digests.values())
            and type(p_labels) is list
            and all(type(label) is str for label in p_labels)
            and len(p_labels) == len(NEUTRAL_LABELS)
            and set(p_labels) == NEUTRAL_LABELS
            and type(p_trace) is str and bool(_TOKEN_SHAPE_RE.fullmatch(p_trace)))

    def _read_journal(self, session_id):
        """Read and shape-validate the publish journal.

        A malformed journal — unparseable bytes, a JSON array, a
        committed record missing its binding fields, binding
        fields with invalid shapes, or JSON nested deeply enough
        to exhaust the decoder (a 10,000-level array raises
        ``RecursionError``) — is recoverable, never a crash: it
        normalizes to ``{"phase": "unreadable"}`` and recovery
        sweeps the unjournaled leftovers under the prior binding
        instead of raising before the deletion paths can run.
        """
        path = self._journal_path(session_id)
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text())
        except (ValueError, OSError, RecursionError):
            return {"phase": "unreadable"}
        if type(payload) is not dict:
            return {"phase": "unreadable"}
        phase = payload.get("phase") or (
            "committed" if payload.get("state") == "committed" else "prepared")
        if type(phase) is not str or phase not in (
                "prepared", "derived_swapped", "backup_swapped", "committed"):
            return {"phase": "unreadable"}
        try:
            binding_valid = self._journal_binding_valid(session_id, payload)
        except (TypeError, ValueError, RecursionError):
            binding_valid = False
        if not binding_valid:
            return {"phase": "unreadable"}
        for flag in ("had_prior_derived", "had_prior_backup", "undo_started",
                     "undo_restoring_derived", "undo_restoring_backup"):
            if flag in payload and type(payload[flag]) is not bool:
                return {"phase": "unreadable"}
        return {**payload, "phase": phase}

    def _publish_leftovers(self, session_id):
        session_dir = self.root / session_id
        backup = self._derived_backup_dir(session_id)
        return (session_dir / "derived.old", backup.with_name("derived.old"),
                session_dir / "derived.scratch")

    def _cleanup_publish_leftovers(self, session_id):
        """Best-effort removal of superseded copies; True when all gone.

        Cleanup runs only after the commit is recorded, so a cleanup
        failure can never split the active artifact from its binding:
        the leftovers stay inventoried and the next operation retries.
        """
        # Lock-currency failures are not cleanup failures: they
        # propagate (fail closed) instead of being folded into
        # ``clean = False`` and letting a stale holder proceed.
        self._verify_locks_current("publish cleanup")
        clean = True
        for leftover in self._publish_leftovers(session_id):
            self._verify_locks_current("publish cleanup")
            try:
                self._remove_tree(leftover)
            except Exception:
                clean = False
            if leftover.exists():
                clean = False
        return clean

    @staticmethod
    def _pinned_copy_snapshot(copy_dir):
        """Identity+digest snapshot of an artifact copy via pinned fds.

        Opens the copy directory once (``O_NOFOLLOW``) and reads
        every entry relative to that fd, recording the directory
        inode and each file's inode and SHA-256 of the bytes read
        through its pinned fd. Returns ``None`` for anything but
        a flat set of regular files. Two snapshots are equal only
        if the same directory still holds the same file inodes
        with the same bytes — a copy swapped mid-verification
        (rename, replace, or in-place rewrite changing the digest)
        yields a different snapshot.
        """
        try:
            dir_fd = os.open(copy_dir,
                             os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        except OSError:
            return None
        try:
            dir_ino = os.fstat(dir_fd).st_ino
            entries = []
            for name in sorted(os.listdir(dir_fd)):
                try:
                    # Round 28 (Sol r27 defect 3,
                    # audit): nonblocking open; the
                    # fstat type check below refuses
                    # a FIFO instead of hanging on
                    # its writerless open.
                    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW
                                 | os.O_NONBLOCK,
                                 dir_fd=dir_fd)
                except OSError:
                    return None
                try:
                    info = os.fstat(fd)
                    if not stat.S_ISREG(info.st_mode):
                        return None
                    digest = hashlib.sha256()
                    while True:
                        chunk = os.read(fd, 65536)
                        if not chunk:
                            break
                        digest.update(chunk)
                    entries.append((name, info.st_ino, digest.hexdigest()))
                finally:
                    os.close(fd)
            return (dir_ino, tuple(entries))
        except OSError:
            return None
        finally:
            os.close(dir_fd)

    def _copies_snapshot(self, session_id, digests, labels, trace):
        """Verify both copies are exactly the bytes a binding commits.

        Round 9: verification must cover the same copies the
        binding commits. Each copy is snapshotted through pinned
        fds (identity + digest), production-verified, then
        re-snapshotted; the binding proceeds only if both
        snapshots are identical and match the claimed digests.
        Returns the snapshot token, or ``None`` on any mismatch —
        including a copy replaced during verification of the
        other copy.
        """
        token = {}
        for key, copy_dir in (("active", self._derived_dir(session_id)),
                              ("backup", self._derived_backup_dir(session_id))):
            snap = self._pinned_copy_snapshot(copy_dir)
            if snap is None:
                return None
            if {name: d for name, _ino, d in snap[1]} != digests:
                return None
            try:
                self._verify_staged_artifact(copy_dir, labels, trace)
            except Exception:
                return None
            again = self._pinned_copy_snapshot(copy_dir)
            if again != snap:
                return None
            token[key] = snap
        return token

    def _copies_snapshot_current(self, session_id, token):
        """True while both copies still equal a verified snapshot token."""
        if token is None:
            return False
        return (self._pinned_copy_snapshot(self._derived_dir(session_id))
                == token["active"]
                and self._pinned_copy_snapshot(
                    self._derived_backup_dir(session_id)) == token["backup"])

    def _journal_matches_copies(self, session_id, journal):
        """True only if a journal binding matches both copies and the session.

        Shape validation alone cannot catch well-formed but wrong
        digests. Recovery (and binding application) therefore
        verify: the journal's trace digest equals the session's
        recorded trace digest (anchored in consent state at trial
        completion, never the journal's own claim), and both the
        active artifact and its backup copy hash — from actual
        file content read through pinned fds — to exactly the
        journal's digests, with production verification and
        label/trace binding intact on both copies, and with each
        copy's identity re-verified after verification so a copy
        swapped mid-verification never matches.
        """
        inv = self.inventory.get(session_id) or {}
        session_trace = inv.get("trace_sha256")
        if not session_trace or journal.get("trace_sha256") != session_trace:
            return False
        return self._copies_snapshot(session_id, journal.get("digests"),
                                     journal["labels"],
                                     session_trace) is not None

    def _prior_binding_verified(self, session_id, prior):
        """True only if restored copies verify against a prior binding.

        Round 11 recovery integrity: a prior binding may be
        persisted over restored copies only after the copies
        themselves verify — both copies hash (through pinned
        fds, with production verification and label/trace
        binding) to the prior binding's digests, and the prior
        binding's trace digest equals the session's anchored
        trace digest. Shape validity alone never suffices.
        """
        inv = self.inventory.get(session_id) or {}
        session_trace = inv.get("trace_sha256")
        if not session_trace or prior.get("trace_sha256") != session_trace:
            return False
        return self._copies_snapshot(session_id, prior.get("digests"),
                                     prior["labels"],
                                     session_trace) is not None

    def _apply_binding(self, session_id, journal):
        # Defense in depth: never persist or apply a binding whose
        # fields fail shape validation, whose trace digest differs
        # from the session's recorded digest, or whose digests do
        # not match both copies' pinned content. The copies are
        # re-verified against the snapshot token immediately
        # before the persist and again after it (all under the
        # flock, so no live reader can observe an intermediate
        # state); a copy swapped in either window restores the
        # prior binding and refuses. A kill between persist and
        # re-verification is repaired by recovery, which
        # re-verifies the committed journal against the copies
        # before committing it.
        if not self._journal_binding_valid(session_id, journal):
            raise ValueError("refusing to apply a malformed journal binding")
        inv = self.inventory[session_id]
        session_trace = inv.get("trace_sha256")
        if not session_trace or journal.get("trace_sha256") != session_trace:
            raise ValueError("refusing to apply a journal binding that does "
                             "not match both copies and the session trace")
        token = self._copies_snapshot(session_id, journal["digests"],
                                      journal["labels"], session_trace)
        if token is None:
            raise ValueError("refusing to apply a journal binding that does "
                             "not match both copies and the session trace")
        prior = {key: inv[key] for key in (
            "derived_active", "derived_backup", "derived_scope",
            "derived_files", "derived_digests", "derived_labels",
            "derived_trace_sha256")}
        if not self._copies_snapshot_current(session_id, token):
            raise ValueError("copies changed during binding verification; "
                             "refusing to persist a mismatched binding")
        inv["derived_active"] = self._derived_dir(session_id)
        inv["derived_backup"] = self._derived_backup_dir(session_id)
        inv["derived_scope"] = journal["scope"]
        inv["derived_files"] = tuple(sorted(journal["digests"]))
        inv["derived_digests"] = dict(journal["digests"])
        inv["derived_labels"] = tuple(journal["labels"])
        inv["derived_trace_sha256"] = journal["trace_sha256"]
        # The binding is durable before the journal may be unlinked:
        # it must survive in disk state alone, not only in memory.
        self._persist(session_id)
        if not self._copies_snapshot_current(session_id, token):
            inv.update(prior)
            self._persist(session_id)
            raise ValueError("copies changed during binding persist; "
                             "prior binding restored")

    def _rollback_publish(self, session_id, journal, *,
                          restore_prior_binding=False, unlink_journal=True,
                          on_copy_restore_start=None):
        """Restore the superseded artifact/backup; never infer from digests.

        The journal's explicit swap-phase markers and ``had_prior_*``
        flags — not byte equality — decide what landed. A byte-identical
        rebuild therefore rolls back exactly like a changed one: an
        untouched backup is never deleted for matching the replacement
        digests. Round 10 ordering: restore copies first, then (when
        ``restore_prior_binding``) restore the journal's recorded
        prior binding and persist it, and only then unlink the
        journal — the journal unlink is the last step, so a crash
        mid-rollback never strands restored copies under a stale
        persisted binding with the journal (the only record of the
        prior binding) already gone. Recovery of a binding that
        was persisted before a kill (binding application killed
        after its persist, copies then mismatched) depends on
        this: copies and prior binding are repaired together
        before the journal may disappear. Round 11: the prior
        binding is persisted only after the restored copies
        verify against it and the session's anchored trace
        (``_prior_binding_verified``); unverified restored
        copies are removed and the binding cleared instead.
        """
        session_dir = self.root / session_id
        derived_active = self._derived_dir(session_id)
        backup = self._derived_backup_dir(session_id)
        stage = session_dir / "derived.stage"
        backup_stage = backup.with_name("derived.stage")
        old, backup_old, scratch = self._publish_leftovers(session_id)
        had_prior_derived = journal.get("had_prior_derived", old.exists() or derived_active.exists())
        had_prior_backup = journal.get("had_prior_backup", backup_old.exists() or backup.exists())
        if old.exists():
            if on_copy_restore_start is not None:
                # Round 12: let undo durably record this copy's
                # restore BEFORE the canonical copy is removed,
                # so replay can distinguish a copy this undo
                # restored from a coincidentally identical
                # replacement cleanup left behind.
                on_copy_restore_start("derived")
            self._remove_tree_checked(derived_active)
            self._rename_checked(old, derived_active)
        elif not had_prior_derived and derived_active.exists() and not stage.exists():
            self._remove_tree_checked(derived_active)  # stage was moved into place
        if backup_old.exists():
            if on_copy_restore_start is not None:
                on_copy_restore_start("backup")
            self._remove_tree_checked(backup)
            self._rename_checked(backup_old, backup)
        elif not had_prior_backup and backup.exists() and not backup_stage.exists():
            self._remove_tree_checked(backup)
        for leftover in (stage, backup_stage, scratch):
            self._remove_tree_checked(leftover)
        inv = self.inventory[session_id]
        inv["staging"] = inv["scratch"] = None
        if restore_prior_binding and "prior_binding" in journal:
            # Copies restored: now restore the prior binding the
            # journal recorded (None = no prior publication, so
            # the binding clears) and persist it BEFORE the
            # journal unlink (round 10). A journal with no
            # prior-binding record at all never had its binding
            # applied over the state binding, so the state
            # binding — the prior binding — stands untouched.
            # Round 11: a non-None prior binding is persisted
            # only after the restored copies verify against it
            # and the session's anchored trace
            # (``_prior_binding_verified``). Shape validity
            # alone never suffices: if the restored copies do
            # not verify (a tampered ``.old``, a trace the
            # session never anchored), the copies are removed
            # and the binding cleared instead of persisting a
            # binding over unverified bytes.
            prior = journal.get("prior_binding")
            if prior is not None and not self._prior_binding_verified(
                    session_id, prior):
                self._remove_tree_checked(derived_active)
                self._remove_tree_checked(backup)
                for leftover in (old, backup_old, stage, backup_stage,
                                 scratch):
                    self._remove_tree_checked(leftover)
                inv.update(self._binding_to_inv(session_id, None, self))
            else:
                inv.update(self._binding_to_inv(session_id, prior, self))
            self._persist(session_id)
        if unlink_journal:
            self._unlink_journal(session_id)

    def _unlink_journal(self, session_id):
        """Unlink the publish journal + staging tmp (always last).

        Every recovery/undo path persists its repaired binding
        before calling this: the journal is the only on-disk
        record of the prior binding, so it must outlive every
        repair it enables.
        """
        self._verify_locks_current("journal unlink")
        self._journal_path(session_id).unlink(missing_ok=True)
        self._journal_path(session_id).with_name(
            "derived.publish.tmp").unlink(missing_ok=True)

    @staticmethod
    def _binding_to_inv(session_id, binding, fixture):
        """Convert a journal/state binding record to inventory fields."""
        if not binding:
            return {"derived_active": None, "derived_backup": None,
                    "derived_scope": None, "derived_files": None,
                    "derived_digests": None, "derived_labels": None,
                    "derived_trace_sha256": None}
        return {"derived_active": fixture._derived_dir(session_id),
                "derived_backup": fixture._derived_backup_dir(session_id),
                "derived_scope": binding["scope"],
                "derived_files": tuple(sorted(binding["digests"])),
                "derived_digests": dict(binding["digests"]),
                "derived_labels": tuple(binding["labels"]),
                "derived_trace_sha256": binding["trace_sha256"]}

    def _undo_committed_publish(self, session_id, journal, prior_binding):
        """Undo a publish whose commit point a durable revocation preempted.

        Destructive: callers invoke this only when revocation
        durability is established (``_revocation_durable``,
        re-read under the flock); a pending marker never reaches
        here. Undo is all-or-nothing with respect to the binding
        (round 9): the prior binding is restored only if BOTH
        superseded copies that had priors are restored intact
        (verified against the prior binding's digests) and every
        copy without a prior is absent. If cleanup already
        destroyed either superseded copy — including exactly one
        of them — the prior binding is NOT reapplied over mixed
        copies: the publication is removed outright and the
        binding cleared, so nothing from the preempted publish
        remains releasable and no binding ever spans one prior
        copy and one replacement copy.

        Undo is replay-safe (rounds 11-12): before restoring
        anything, the journal is durably marked
        ``undo_started``, and before each copy's restore the
        journal is durably marked ``undo_restoring_<copy>``
        (round 12). A kill mid-restore, after the binding
        persist, or at the journal unlink therefore replays
        into an undo that knows exactly which copies a
        previous attempt began restoring: a ``.old`` copy that
        is gone counts as already restored only when that
        copy's ``undo_restoring_<copy>`` marker was already
        durable AND the canonical copy verifies against the
        prior binding — byte equality alone never proves
        restoration, because cleanup destroying a superseded
        copy in a byte-identical rebuild leaves the same
        absence beside a replacement whose bytes coincide
        with the prior digests. A stop after ``undo_started``
        but before any copy's restoring marker therefore
        clears the binding when cleanup destroyed a superseded
        copy, exactly as the first attempt would have. Replay
        of a completed undo preserves the restored copies and
        the persisted prior binding and only finishes the
        journal unlink; it never deletes the restored copies
        or clears the binding the first undo persisted.
        """
        inv = self.inventory[session_id]
        if prior_binding and "derived_digests" in prior_binding:
            prior_inv = dict(prior_binding)
            prior_digests = prior_binding.get("derived_digests")
            prior_record = None
            if prior_digests is not None:
                prior_record = {
                    "scope": prior_binding.get("derived_scope"),
                    "digests": prior_digests,
                    "labels": list(prior_binding.get("derived_labels") or ()),
                    "trace_sha256": prior_binding.get(
                        "derived_trace_sha256")}
        else:
            prior_inv = self._binding_to_inv(session_id, prior_binding, self)
            prior_digests = (prior_binding or {}).get("digests")
            prior_record = prior_binding
        old, backup_old, _scratch = self._publish_leftovers(session_id)
        had_derived = journal.get("had_prior_derived", old.exists())
        had_backup = journal.get("had_prior_backup", backup_old.exists())
        # Journal the undo attempt durably BEFORE any restore.
        undo_started_before = bool(journal.get("undo_started"))
        if not undo_started_before:
            journal = {**journal, "undo_started": True}
            self._write_journal(session_id, journal)
        # Per-copy restore markers (round 12): a copy counts as
        # already restored only when THIS copy's restoring
        # marker was durable before the replay began. The
        # global undo_started marker alone cannot distinguish
        # "undo renamed this copy" from "cleanup destroyed it
        # before undo began" when the replacement bytes
        # coincide with the prior digests.
        restoring_before = {
            "derived": journal.get("undo_restoring_derived") is True,
            "backup": journal.get("undo_restoring_backup") is True,
        }

        def copy_restorable(had, old_path, canonical, copy_name):
            if not had:
                return True
            if old_path.exists():
                return True
            return (restoring_before[copy_name]
                    and prior_digests is not None
                    and self._artifact_files(canonical) == prior_digests)

        can_restore = (
            copy_restorable(had_derived, old, self._derived_dir(session_id),
                            "derived")
            and copy_restorable(had_backup, backup_old,
                                self._derived_backup_dir(session_id),
                                "backup")
            and (prior_digests is not None
                 or not (had_derived or had_backup)))
        if can_restore:
            # Restore copies WITHOUT unlinking the journal: the
            # repaired binding must be persisted before the
            # journal (the prior binding's only record) may go
            # (round 10). A crash at the unlink then leaves the
            # binding already repaired, never stale. Copies an
            # earlier undo attempt already restored are left
            # untouched by the rollback (their ``.old`` paths
            # are gone and they had priors). Before each copy's
            # restore, its restoring marker is journaled
            # durably (round 12) so a kill after the rename
            # replays as restored, while a copy cleanup
            # destroyed before undo began has no marker and
            # clears the binding instead.
            journal_holder = [journal]

            def mark_restoring(copy_name):
                journal_holder[0] = {
                    **journal_holder[0],
                    f"undo_restoring_{copy_name}": True}
                self._write_journal(session_id, journal_holder[0])

            self._rollback_publish(
                session_id, journal, unlink_journal=False,
                on_copy_restore_start=mark_restoring)
            journal = journal_holder[0]
            if prior_digests is not None:
                restored = self._prior_binding_verified(
                    session_id, prior_record)
            else:
                restored = (not self._derived_dir(session_id).exists()
                            and not self._derived_backup_dir(
                                session_id).exists())
            if restored:
                inv.update(prior_inv)
                self._persist(session_id)
                self._unlink_journal(session_id)
                return
        self._remove_tree_checked(self._derived_dir(session_id))
        self._remove_tree_checked(self._derived_backup_dir(session_id))
        for leftover in self._publish_leftovers(session_id):
            self._remove_tree_checked(leftover)
        inv.update({"derived_active": None, "derived_backup": None,
                    "derived_scope": None, "derived_files": None,
                    "derived_digests": None, "derived_labels": None,
                    "derived_trace_sha256": None,
                    "staging": None, "scratch": None})
        # Persist the cleared binding BEFORE unlinking the
        # journal (round 10): journal unlink is the last step.
        self._persist(session_id)
        self._unlink_journal(session_id)

    def _sweep_unjournaled_leftovers(self, session_id):
        """Clean build leftovers when no usable journal exists.

        A kill before the first journal replacement leaves both stage
        directories, scratch, and ``derived.publish.tmp`` with no
        journal at all; a malformed journal is no better. Recovery
        must still clean them: stage/scratch/tmp are swept, a
        ``derived.old`` stranded beside a missing canonical copy is
        restored (the swap moved it aside), and one stranded beside
        a present canonical copy is a superseded leftover and is
        removed. The canonical artifact, its backup, and the disk
        binding are otherwise untouched.
        """
        session_dir = self.root / session_id
        backup = self._derived_backup_dir(session_id)
        derived_active = self._derived_dir(session_id)
        old = session_dir / "derived.old"
        backup_old = backup.with_name("derived.old")
        if old.exists() and not derived_active.exists():
            self._rename_checked(old, derived_active)
        if backup_old.exists() and not backup.exists():
            self._rename_checked(backup_old, backup)
        for leftover in (session_dir / "derived.stage", session_dir / "derived.scratch",
                         old, session_dir / "derived.publish.tmp",
                         backup.with_name("derived.stage"), backup_old):
            self._remove_tree_checked(leftover)
        inv = self.inventory[session_id]
        inv["staging"] = inv["scratch"] = None

    def _recover_publish(self, session_id):
        """Commit or roll back an interrupted publish, never split it.

        Only the explicit ``committed`` phase commits: it re-applies
        its binding (persisting it to disk state) and retries cleanup
        of the superseded copies. Every earlier phase — ``prepared``
        (no swaps), ``derived_swapped``, ``backup_swapped`` — rolls
        back to the superseded artifact and backup under the prior
        binding, however identical the bytes. With no journal, or a
        malformed one, the unjournaled leftovers are swept so a kill
        before the first journal replacement cannot strand stage
        copies. Runs at the start of build, release, and deletion,
        under the build lock and the consent flock.
        """
        journal = self._read_journal(session_id)
        if journal is None:
            self._sweep_unjournaled_leftovers(session_id)
            return
        if journal["phase"] == "unreadable":
            self._sweep_unjournaled_leftovers(session_id)
            self._verify_locks_current("journal unlink")
            self._journal_path(session_id).unlink(missing_ok=True)
            return
        if journal["phase"] == "committed":
            # Revocation ordering (round 9): a durable marker
            # preempts the publish commit point, so recovery
            # undoes the committed publish (all-or-nothing)
            # instead of applying it — a publisher killed after
            # the binding persist but before its final gate never
            # leaves a releasable publication behind. A pending
            # marker defers recovery entirely: no destructive
            # cleanup and no binding change until durability is
            # established or the marker vanishes.
            state = self._revocation_state(session_id)
            if state == "durable" and self._revocation_durable(session_id):
                self._undo_committed_publish(
                    session_id, journal, journal.get("prior_binding"))
                return
            if state != "none":
                # Pending, or visible-durable but not yet
                # sync-confirmed (round 14): defer recovery —
                # destroy nothing until durability is confirmed.
                return
            # A committed journal commits only if its binding
            # verifies against both copies' pinned content and
            # the session's recorded trace digest. Well-formed
            # but wrong digests (or a trace digest differing from
            # the session's) roll back under the prior binding —
            # the recovered binding never overwrites it. Round
            # 10: the rollback restores the copies AND the
            # journal's recorded prior binding (persisted)
            # before unlinking the journal, covering a binding
            # application killed after its persist with the
            # copies then mismatched.
            if not self._journal_matches_copies(session_id, journal):
                self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
                return
            self._apply_binding(session_id, journal)
            if self._cleanup_publish_leftovers(session_id):
                self._verify_locks_current("journal unlink")
                self._journal_path(session_id).unlink(missing_ok=True)
                inv = self.inventory[session_id]
                inv["staging"] = inv["scratch"] = None
            if self._revocation_durable(session_id):
                self._undo_committed_publish(
                    session_id, journal, journal.get("prior_binding"))
        else:
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)

    def build_derived(self, session_id, requested_scope, builder,
                      *, baseline_label="baseline-a", candidate_label="candidate-b"):
        """One consent-and-label gate governs every derived build.

        The consent gate runs first, then the fixed neutral label
        vocabulary. Only then may ``builder`` run, and it receives a
        single validated context: the consented session's own capture
        sources and the labels that just passed the gate. Builders take
        no independent label or source parameters, so what was checked
        is exactly what gets built.

        Locking follows the global order (build lock, then consent
        flock). The build lock is held for the whole build, so builds
        and leftover sweeps never interleave; the consent flock is
        held only for the gate/prepare phase and again for commit.
        The builder itself runs outside the consent flock, so a
        withdrawal in any process can persist its revocation
        (write-ahead, before any deletion) while the builder is still
        running; the commit then re-reads consent from disk under
        the flock and the in-flight publish aborts
        (``refused_revoked``) instead of racing the withdrawal to
        commit. The commit is journaled with explicit swap-phase
        markers: the replacement artifact, its backup, and the scope
        binding commit or roll back together, and cleanup of the
        superseded copies happens only after the commit record, so a
        cleanup failure leaves inventoried leftovers for recovery,
        never new bytes under the old binding. A failed build removes
        staging and scratch and leaves the prior complete artifact
        intact and still bound to its scope.
        """
        with self._build_locked():
            return self._build_derived_locked(session_id, requested_scope, builder,
                                              baseline_label=baseline_label,
                                              candidate_label=candidate_label)

    def _build_derived_locked(self, session_id, requested_scope, builder,
                              *, baseline_label, candidate_label):
        # Phase 1 (consent flock): recover, gate, prepare staging.
        with self._locked():
            self._recover_publish(session_id)
            gate = self._export_gate_locked(session_id, requested_scope)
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
            backup = self._derived_backup_dir(session_id)
            backup_stage = backup.with_name("derived.stage")
            backup_old = backup.with_name("derived.old")
            for leftover in (stage, scratch, old, backup_stage, backup_old):
                self._remove_tree_checked(leftover)
            inv["staging"], inv["scratch"] = stage, scratch
            context = {"session_id": session_id, "sources": sources,
                       "trace_sha256": inv["trace_sha256"],
                       "recording_id": inv["recording_id"],
                       "baseline_label": labels[0], "candidate_label": labels[1],
                       "scratch_dir": scratch}
        # Phase 2 (build lock only): the builder runs outside the
        # consent flock, so withdrawal write-ahead is never blocked
        # behind a long build.
        try:
            builder(stage, context)
        except Exception:
            with self._locked():
                inv = self.inventory[session_id]
                gate = self._export_gate_locked(session_id, requested_scope)
                for leftover in (stage, scratch, backup_stage):
                    self._remove_tree_checked(leftover)
                inv["staging"] = inv["scratch"] = None
                # A builder that failed because withdrawal swept its
                # staging reports the revocation, not a build error.
                return gate if gate != "export_allowed" else "refused_build_failed"
        # Phase 3 (consent flock): consent is re-read from disk and
        # rechecked at commit; a revocation persisted during phase 2
        # aborts the publish here.
        with self._locked():
            return self._commit_build_locked(session_id, requested_scope, labels,
                                             stage, scratch, backup_stage)

    def _commit_build_locked(self, session_id, requested_scope, labels,
                             stage, scratch, backup_stage):
        self._load(session_id)
        inv = self.inventory[session_id]
        gate = self._export_gate_locked(session_id, requested_scope)
        if gate != "export_allowed":
            for leftover in (stage, scratch, backup_stage):
                self._remove_tree_checked(leftover)
            inv["staging"] = inv["scratch"] = None
            return gate
        session_dir = self.root / session_id
        old = session_dir / "derived.old"
        backup = self._derived_backup_dir(session_id)
        backup_old = backup.with_name("derived.old")
        def check_not_revoked():
            # The revocation marker is written without the consent
            # flock, so it can land at any commit phase even while
            # this commit holds the flock; recheck it at every
            # phase boundary, not only at commit entry.
            if self._revocation_recorded(session_id):
                raise _RevokedDuringCommit

        try:
            file_digests, trace_digest = self._verify_staged_artifact(
                stage, labels, inv["trace_sha256"])
            check_not_revoked()  # withdrawal during verification aborts
            backup.parent.mkdir(parents=True, exist_ok=True)
            self._verify_locks_current("backup staging copy")
            shutil.copytree(stage, backup_stage)
            if self._artifact_files(backup_stage) != self._artifact_files(stage):
                raise ValueError("staged backup copy differs from the staged artifact")
        except _RevokedDuringCommit:
            for leftover in (stage, scratch, backup_stage):
                self._remove_tree_checked(leftover)
            inv["staging"] = inv["scratch"] = None
            return "refused_revoked"
        except Exception:
            for leftover in (stage, scratch, backup_stage):
                self._remove_tree_checked(leftover)
            inv["staging"] = inv["scratch"] = None
            return "refused_build_failed"
        derived_active = self._derived_dir(session_id)
        # The prior binding rides the journal (round 9) so
        # recovery can undo a committed publish whose publisher
        # was killed before its final gate, restoring or clearing
        # the binding all-or-nothing from disk alone.
        prior_binding_record = None
        if inv["derived_digests"] is not None:
            prior_binding_record = {
                "scope": inv["derived_scope"],
                "digests": dict(inv["derived_digests"]),
                "labels": list(inv["derived_labels"]),
                "trace_sha256": inv["derived_trace_sha256"]}
        journal = {"phase": "prepared", "scope": requested_scope,
                   "digests": file_digests, "labels": list(labels),
                   "trace_sha256": trace_digest,
                   "prior_binding": prior_binding_record,
                   "had_prior_derived": derived_active.exists(),
                   "had_prior_backup": backup.exists()}
        try:
            self._write_journal(session_id, journal)
            check_not_revoked()
            if derived_active.exists():
                self._rename_checked(derived_active, old)
            self._rename_checked(stage, derived_active)
            journal = {**journal, "phase": "derived_swapped"}
            self._write_journal(session_id, journal)
            check_not_revoked()
            if backup.exists():
                self._rename_checked(backup, backup_old)
            self._rename_checked(backup_stage, backup)
            journal = {**journal, "phase": "backup_swapped"}
            self._write_journal(session_id, journal)
            check_not_revoked()
        except _RevokedDuringCommit:
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
            return "refused_revoked"
        except Exception:
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
            return "refused_build_failed"
        # Commit point: record the commit and bind scope/digests to
        # the new bytes (persisted to disk state) before any
        # destructive cleanup.
        journal = {**journal, "phase": "committed"}
        try:
            self._write_journal(session_id, journal)
        except Exception:
            # Without a durable commit record the publish has not
            # committed: roll back now rather than binding in memory
            # over a journal that recovery would roll back later.
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
            return "refused_build_failed"
        # Final preemption gate: a marker landing at the committed
        # journal write still aborts (rollback restores the prior
        # artifact, backup, and binding) instead of derived_built.
        # Pre-binding rollback is safe on a pending marker too: it
        # destroys only this build's uncommitted copies and
        # restores the prior publication intact.
        prior_binding = {key: inv[key] for key in (
            "derived_active", "derived_backup", "derived_scope",
            "derived_files", "derived_digests", "derived_labels",
            "derived_trace_sha256")}
        if self._revocation_recorded(session_id):
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
            return "refused_revoked"
        try:
            self._apply_binding(session_id, journal)
        except Exception:
            # Binding verification failed against the swapped
            # copies/session trace: roll back rather than publish.
            self._rollback_publish(session_id, journal,
                                       restore_prior_binding=True)
            return "refused_build_failed"
        # Post-binding marker handling (round 9 reader contract):
        # a DURABLE marker undoes the publish destructively; a
        # PENDING marker refuses without destroying anything —
        # the binding and copies stand consistent, release
        # refuses while pending, and recovery undoes the publish
        # if durability is established (or the publication stands
        # if the marker vanishes in a crash).
        state = self._revocation_state(session_id)
        if state == "durable" and self._revocation_durable(session_id):
            self._undo_committed_publish(session_id, journal, prior_binding)
            return "refused_revoked"
        if state != "none":
            # Pending or unconfirmed-durable: refuse without
            # destroying anything (round 14).
            return "refused_revoked"
        inv["staging"] = None
        clean = self._cleanup_publish_leftovers(session_id)
        # Commit point: publication commits only if no revocation
        # marker exists at this final instant — after cleanup, as
        # the last step before returning derived_built. A marker
        # durable before this instant wins and the publish is
        # undone (all-or-nothing); a pending marker refuses
        # without destruction; a marker durable after this
        # instant applies to subsequent releases and triggers
        # deletion.
        state = self._revocation_state(session_id)
        if state == "durable" and self._revocation_durable(session_id):
            self._undo_committed_publish(session_id, journal, prior_binding)
            return "refused_revoked"
        if state != "none":
            return "refused_revoked"
        if clean:
            self._verify_locks_current("journal unlink")
            self._journal_path(session_id).unlink(missing_ok=True)
            inv["scratch"] = None
        else:
            # Cleanup incomplete, superseded copies still
            # inventoried; the next build/release/deletion
            # recovers the cleanup if the commit point passes.
            inv["scratch"] = scratch if scratch.exists() else None
        return "derived_built"

    def _allocate_seq(self, session_id):
        """Allocate the next commit-order sequence, durable before use.

        Round 10: the incremented counter is persisted (under the
        consent flock, fsynced state replacement) before the
        number is assigned to any entry, so a crash after
        allocation can burn a number but can never reuse a
        published one. Gaps are harmless; reuse would break the
        release/revocation commit ordering.
        """
        inv = self.inventory[session_id]
        inv["seq"] = inv.get("seq", 0) + 1
        self._persist(session_id)
        return inv["seq"]

    def _void_release(self, session_id, entry):
        """Void a release entry and persist the repaired state.

        The entry leaves ``releases`` for ``voided_releases``
        (withdrawal reports preemption for it, never release
        notifications), and released/release_scope/recipients are
        recomputed from the remaining confirmed releases only —
        a voided release never qualifies for recipient
        notifications.
        """
        record = self.records[session_id]
        inv = self.inventory[session_id]
        entry["confirmed"] = False
        entry["finalized"] = False
        if entry in record["releases"]:
            record["releases"].remove(entry)
        inv.setdefault("voided_releases", []).append(entry)
        confirmed = [e for e in record["releases"]
                     if e.get("confirmed", True) and e.get("finalized") is True]
        record["released"] = bool(confirmed)
        record["release_scope"] = confirmed[-1]["scope"] if confirmed else None
        recipients = []
        for confirmed_entry in confirmed:
            for recipient in confirmed_entry["recipients"]:
                if recipient not in recipients:
                    recipients.append(recipient)
        record["recipients"] = recipients
        self._persist(session_id)

    def release(self, session_id, requested_scope, recipients):
        # Build lock first (global order): release never sweeps or
        # recovers build leftovers while a builder is running, and
        # consent is re-read from disk under the flock, so a
        # write-ahead revocation persisted during a build refuses
        # release even if the withdrawal's deletions are unfinished.
        with self._build_locked(), self._locked():
            self._recover_publish(session_id)
            gate = self._export_gate_locked(session_id, requested_scope)
            if gate != "export_allowed":
                return gate
            if not self._validate_recipients(session_id, recipients):
                return "refused_invalid_recipient"
            inv = self.inventory[session_id]
            if inv["derived_digests"] is None:
                return "refused_no_derived_export"
            derived_active = self._derived_dir(session_id)
            files = self._artifact_files(derived_active)
            if not files:
                return "refused_no_derived_export"
            if files != inv["derived_digests"]:
                return "refused_incomplete_derived_export"
            # A bound backup must exist and match: a missing backup
            # refuses release instead of being silently skipped.
            backup = self._derived_backup_dir(session_id)
            if not backup.exists() or self._artifact_files(backup) != inv["derived_digests"]:
                return "refused_incomplete_derived_export"
            # Release always production-verifies the exact four-file
            # handoff and its trace/label binding against the
            # session's recorded trace digest (anchored at trial
            # completion), never merely the binding's own claim: a
            # binding whose trace digest differs from the session's
            # refuses. No generic artifact is releasable here.
            # Verification covers the same copies the release
            # commits: both copies are snapshotted through pinned
            # fds and re-verified at the commit point below.
            if inv["derived_trace_sha256"] != inv["trace_sha256"]:
                return "refused_incomplete_derived_export"
            token = self._copies_snapshot(session_id, inv["derived_digests"],
                                          inv["derived_labels"],
                                          inv["trace_sha256"])
            if token is None:
                return "refused_incomplete_derived_export"
            if inv["derived_scope"] != requested_scope:
                return "refused_artifact_scope_mismatch"
            # A revocation marker can land during verification
            # (it needs no flock); recheck before recording release.
            # Pending and durable alike refuse (safe direction).
            if self._revocation_recorded(session_id):
                return "refused_revoked"
            record = self.records[session_id]
            # Commit protocol (rounds 9-10): the release commit
            # point is its CONFIRMATION persist, ordered against
            # withdrawal's flock-held durability publication by
            # the consent flock itself. The sequence is allocated
            # durably before use (``_allocate_seq`` persists the
            # counter first, so a crash can burn but never reuse
            # a published number). The entry is persisted
            # unconfirmed; the copy snapshot and revocation state
            # are rechecked; and as the LAST step immediately
            # before the confirmation persist the revocation
            # state (marker + validated witness; pending counts
            # as preemption) is re-read under the flock — a
            # marker or witness landing anywhere before that
            # read voids the release. The one remaining gap
            # (witness file landing between that read and the
            # persist) is ordered by the flock: withdrawal
            # publishes durability only under the flock (see
            # ``withdraw``), which this release holds throughout,
            # so a confirmation persist that lands first commits
            # strictly before durable revocation — the release
            # stands and withdrawal notifies it as a release that
            # committed before the revocation. A process killed
            # before confirmation leaves an unconfirmed entry the
            # next load voids, and withdrawal records preemption
            # for it, never release notifications.
            entry = {"scope": requested_scope,
                     "recipients": list(recipients), "day": self.day,
                     "seq": self._allocate_seq(session_id),
                     "confirmed": False, "finalized": False}
            record["releases"].append(entry)
            self._persist(session_id)
            if not self._copies_snapshot_current(session_id, token):
                self._void_release(session_id, entry)
                return "refused_incomplete_derived_export"
            # Final rechecks immediately before the confirmation
            # persist: copies first, then the revocation state
            # re-read as the last step (pending or durable alike
            # preempt at confirmation time).
            if self._revocation_state(session_id) != "none":
                self._void_release(session_id, entry)
                return "refused_revoked"
            entry["confirmed"] = True
            record["released"] = True
            record["release_scope"] = requested_scope
            for recipient in recipients:
                if recipient not in record["recipients"]:
                    record["recipients"].append(recipient)
            self._persist(session_id)
            # Post-confirmation copy verification (rounds 10-11):
            # a writer bypassing the advisory flock could swap a
            # canonical copy after the last pre-confirmation
            # snapshot. Re-verify the snapshot token after the
            # confirmation persist, before returning released —
            # a mismatch voids the release (un-confirms, restores
            # prior released/recipients state, persists) so the
            # swapped bytes never qualify for notifications. The
            # void is crash-safe (round 11): only after this
            # re-verification passes is the entry persisted
            # FINALIZED, and load voids any
            # confirmed-but-unfinalized entry — so a releaser
            # killed after detecting the swap but before the
            # void replacement lands still leaves an entry the
            # next load voids, and withdrawal records preemption
            # instead of a committed-release notification. A
            # non-cooperating writer is outside the advisory-lock
            # model; a swap landing between this re-verification
            # and the finalize persist is post-commit tampering
            # caught at the next verification like any later
            # change.
            if not self._copies_snapshot_current(session_id, token):
                self._void_release(session_id, entry)
                return "refused_incomplete_derived_export"
            entry["finalized"] = True
            self._persist(session_id)
            return "released"

    # -- deletion --------------------------------------------------------
    def _verify_absent(self, session_id, scope):
        """Assert the scope's canonical active copy and markers are gone."""
        canonical = (self._recording_dir(session_id) if scope == "raw"
                     else self._derived_dir(session_id))
        assert not canonical.exists(), f"{canonical} still present"
        session_dir = self.root / session_id
        if session_dir.exists():
            markers = self._SCOPE_MARKERS[scope]
            for item in session_dir.rglob("*"):
                assert item.name not in markers, f"{item} survived deletion"

    def delete_scope(self, session_id, scope):
        """Delete one scope; retries re-sweep and keep the first horizon.

        A repeated deletion never returns early: it always sweeps the
        canonical derived/backup/scratch/journal paths (never only
        inventory pointers, which are ``None`` before the first
        binding), removing any copy that (re)appeared after the first
        deletion, while the backup horizon stays fixed by the first
        deletion. The deletion record (and its horizon) is persisted
        write-ahead, before any file is removed, so a crash mid-
        deletion cannot lose the horizon or leave releasable state
        behind. Serialized with publication under the build lock and
        consent flock, after publish recovery. Deletion handles
        files and directories alike, and ``active_deleted`` is
        reported only when the canonical active paths are actually
        gone. Only the fixed scopes ``raw``/``derived`` are accepted:
        an arbitrary scope string can never reach a receipt filename
        or payload.
        """
        (scope,) = self._validate_deletion_scopes((scope,))
        with self._build_locked(), self._locked():
            return self._delete_scope_locked(session_id, scope)

    def _delete_scope_locked(self, session_id, scope):
        self._recover_publish(session_id)
        inv = self.inventory[session_id]
        if scope not in inv["deletions"]:
            inv["deletions"][scope] = {"deletion_day": self.day,
                                       "backup_horizon_day": self.day + BACKUP_HORIZON_DAYS}
            self._persist(session_id)  # write-ahead: horizon durable first
        if scope == "raw":
            self._remove_tree_checked(self._recording_dir(session_id))
        else:
            self._remove_tree_checked(self._derived_dir(session_id))
            for leftover in self._derived_leftovers(session_id):
                self._remove_tree_checked(leftover)
            inv["staging"] = inv["scratch"] = None
        self._verify_absent(session_id, scope)
        return self._deletion_receipt_locked(session_id, (scope,))

    def delete(self, session_id, scopes=("raw", "derived")):
        scopes = self._validate_deletion_scopes(scopes)
        with self._build_locked(), self._locked():
            return self._delete_locked(session_id, scopes)

    def _delete_locked(self, session_id, scopes):
        for scope in scopes:
            self._delete_scope_locked(session_id, scope)
        return self._deletion_receipt_locked(session_id, scopes)

    _SCOPE_MARKERS = {"raw": {"trace.jsonl", "ticket.json", "capture-ticket.json"},
                      "derived": HANDOFF_FILES | {"derived-export.json"}}

    def _scope_absent(self, session_id, scope):
        """Verified absence at canonical paths, pointer-free.

        The canonical active and backup paths must be gone, derived
        staging/scratch/swap/journal leftovers must be gone, and no
        scope marker file may remain in the session or backup tree.
        """
        canonical_active = (self._recording_dir(session_id) if scope == "raw"
                            else self._derived_dir(session_id))
        canonical_backup = (self._raw_backup_dir(session_id) if scope == "raw"
                            else self._derived_backup_dir(session_id))
        if canonical_active.exists() or canonical_backup.exists():
            return False
        if scope == "derived" and any(leftover.exists()
                                      for leftover in self._derived_leftovers(session_id)):
            return False
        markers = self._SCOPE_MARKERS[scope]
        for base in (self.root / session_id, self.root / "backups" / session_id):
            if base.exists() and any(item.name in markers for item in base.rglob("*")):
                return False
        return True

    def _scope_active_present(self, session_id, scope):
        """True while any active-side copy of the scope survives.

        Canonical active path, derived stage/scratch/swap/journal
        leftovers, and scope marker files anywhere in the session
        tree all count: a lone ``derived.scratch`` holding a raw
        verification copy is retained data, not a deletion.
        """
        canonical = (self._recording_dir(session_id) if scope == "raw"
                     else self._derived_dir(session_id))
        if canonical.exists():
            return True
        if scope == "derived" and any(leftover.exists()
                                      for leftover in self._derived_leftovers(session_id)):
            return True
        session_dir = self.root / session_id
        markers = self._SCOPE_MARKERS[scope]
        return (session_dir.exists()
                and any(item.name in markers for item in session_dir.rglob("*")))

    def _derived_scope_present(self, session_id):
        """True while any derived-scope copy exists, active or backup."""
        if self._scope_active_present(session_id, "derived"):
            return True
        backup = self._derived_backup_dir(session_id)
        return (backup.exists() or backup.with_name("derived.stage").exists()
                or backup.with_name("derived.old").exists())

    def deletion_status(self, session_id, scopes=("raw", "derived")):
        scopes = self._validate_deletion_scopes(scopes)
        with self._locked():
            return self._deletion_status_locked(session_id, scopes)

    def _deletion_status_locked(self, session_id, scopes):
        inv = self.inventory[session_id]
        # Honest status is canonical: any surviving active-side copy
        # (canonical path, stage/scratch leftover, marker file) means
        # retained, whatever the inventory pointers say.
        for scope in scopes:
            if self._scope_active_present(session_id, scope):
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
        scopes = self._validate_deletion_scopes(scopes)
        with self._locked():
            return self._deletion_receipt_locked(session_id, scopes)

    def _deletion_receipt_locked(self, session_id, scopes):
        inv = self.inventory[session_id]
        record = self.records[session_id]
        deletions = [inv["deletions"][scope] for scope in scopes if scope in inv["deletions"]]
        receipt = {
            "session_id": session_id,
            "scope": "+".join(scopes),
            "deletion_day": max((d["deletion_day"] for d in deletions), default=self.day),
            "backup_horizon_day": max((d["backup_horizon_day"] for d in deletions), default=None),
            "status": self._deletion_status_locked(session_id, scopes),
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
        """Revoke write-ahead, then delete; withdrawal preempts builds.

        Phase 0 validates the role, then records the durable
        revocation marker (complete record created and written,
        file fsynced, directory fsynced, then the durability
        witness written and fsynced and its sync receipt
        written and fsynced — durable only after the witness
        sync succeeds; a fsync failure raises and the
        withdrawal fails closed without deleting anything)
        under the revocation flock, BEFORE the consent or build
        lock is taken and before any state temp write, so
        withdrawal intent is durable even while a
        publisher holds the consent flock and even if this
        process is killed before the state temp write, after it
        but before ``os.replace``, or after replacement: every
        later gate, commit recheck, and release re-reads the
        marker and refuses, while destructive actions require
        the durable (witnessed) marker. Commit-point ordering:
        a withdrawal whose marker is durable before a publication
        or release commit point wins (the operation refuses; an
        unconfirmed release is voided and reported as preempted);
        a withdrawal durable after the commit point applies to
        subsequent releases and triggers deletion and
        notification of the committed release's recipients. Phase 1 takes only the
        consent flock (free while a builder runs, since the builder
        holds just the build lock) and persists the revocation and
        notifications to disk state BEFORE any file is deleted.
        Phase 2 takes the build lock (waiting out any in-flight
        builder, whose commit rechecks the marker at every journal
        phase and aborts) and then the consent flock, in global
        order, and sweeps every copy.
        """
        if role not in SEATS:
            raise ValueError(f"withdrawal role must be one of {SEATS}")
        if (session_id not in self.records
                and not self._state_path(session_id).is_file()):
            raise KeyError(session_id)
        self._record_revocation_marker(session_id, role)
        with self._locked():
            record = self.records[session_id]
            inv = self.inventory[session_id]
            # Durability publication (round 10): the witness file
            # write above is lock-free, so it cannot by itself
            # order against a release confirmation. This
            # flock-held persist is the publication step that
            # does: under the consent flock, re-validate the
            # marker+witness, allocate the revocation sequence
            # durably before use, and persist revocation_seq +
            # the revoked seat. Release confirmation persists
            # under the same flock, so the two order strictly:
            # if durability publishes first, the release's final
            # revocation re-read voids it; if a release confirms
            # first, it committed before durable revocation and
            # is notified below as a release (lower sequence),
            # while unconfirmed releases were already voided on
            # load and are reported as preempted.
            if not self._role_revocation_durable_confirmed(session_id, role):
                raise OSError(
                    "revocation witness did not validate under the "
                    "consent flock; withdrawal fails closed")
            if inv.get("revocation_seq") is None:
                inv["revocation_seq"] = self._allocate_seq(session_id)
            record["seats"][role]["revoked"] = True
            self._persist(session_id)  # publication: durable revocation first
            # Notify every recipient of every confirmed release,
            # under that release's scope; earlier releases are
            # never overwritten by later ones. Voided (preempted)
            # releases get preemption notices instead.
            notified = {(note["recipient"], note["scope"], note["method"])
                        for note in inv["notifications"]}
            for release in record["releases"]:
                for recipient in release["recipients"]:
                    key = (recipient, release["scope"],
                           "operator_notification_recorded")
                    if key in notified:
                        continue
                    inv["notifications"].append(
                        {"recipient": recipient, "day": self.day,
                         "scope": release["scope"],
                         "method": "operator_notification_recorded"})
                    notified.add(key)
            for release in inv.get("voided_releases", []):
                for recipient in release["recipients"]:
                    key = (recipient, release["scope"],
                           "release_preempted_by_revocation")
                    if key in notified:
                        continue
                    inv["notifications"].append(
                        {"recipient": recipient, "day": self.day,
                         "scope": release["scope"],
                         "method": "release_preempted_by_revocation"})
                    notified.add(key)
            self._persist(session_id)
        with self._build_locked(), self._locked():
            return self._delete_locked(session_id, ("raw", "derived"))

    def advance(self, days):
        with self._build_locked(), self._locked():
            self.day += days
            for session_id, record in list(self.records.items()):
                if not record["completed"]:
                    continue
                inv = self.inventory[session_id]
                if self.day >= record["raw_deadline_day"] and "raw" not in inv["deletions"]:
                    self._delete_scope_locked(session_id, "raw")
                # Derived expiry runs at the deadline unconditionally:
                # the deletion sweeps any surviving derived copy —
                # binding, canonical artifact, backup, or a lone
                # stage/scratch leftover from an interrupted first
                # build — and records the horizon even when an earlier
                # recovery already swept the leftovers.
                if (self.day >= record["derived_deadline_day"]
                        and "derived" not in inv["deletions"]):
                    self._delete_scope_locked(session_id, "derived")
                for scope, deletion in list(inv["deletions"].items()):
                    if self.day < deletion["backup_horizon_day"]:
                        continue
                    # Horizon expiry removes the canonical backup and
                    # re-sweeps the canonical active/leftover paths,
                    # regardless of inventory pointers.
                    backup = (self._raw_backup_dir(session_id) if scope == "raw"
                              else self._derived_backup_dir(session_id))
                    self._remove_tree_checked(backup)
                    self._delete_scope_locked(session_id, scope)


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
            return sources, actors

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

    def test_temp_routing_isolates_threads_without_touching_globals(self):
        # Routing is explicit-dir and thread-scoped: concurrent
        # sections each land their temp directories in their own
        # scratch, an unrelated thread keeps the system defaults, and
        # tempfile.tempdir/TMPDIR are never mutated (the round-5
        # global redirect leaked the active session's scratch to
        # unrelated threads).
        original_tempdir = tempfile.tempdir
        original_tmpdir = os.environ.get("TMPDIR")
        original_gettempdir = tempfile.gettempdir()
        created = {}
        observed = {}
        barrier = threading.Barrier(3)

        def section(name):
            with _inventoried_tempdir(self.root / name):
                barrier.wait(timeout=30)  # both sections live at once
                with tempfile.TemporaryDirectory(prefix="probe-") as made:
                    created[name] = Path(made)
                created[f"{name}-mkdtemp"] = Path(tempfile.mkdtemp(prefix="probe-"))
                observed[name] = (tempfile.tempdir, os.environ.get("TMPDIR"))

        def unrelated():
            barrier.wait(timeout=30)
            with tempfile.TemporaryDirectory(prefix="probe-") as made:
                created["unrelated"] = Path(made)
            observed["unrelated"] = (tempfile.tempdir, os.environ.get("TMPDIR"),
                                     tempfile.gettempdir())

        threads = [threading.Thread(target=section, args=(name,)) for name in ("a", "b")]
        threads.append(threading.Thread(target=unrelated))
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
            self.assertFalse(thread.is_alive(), "temp routing deadlocked")
        for name in ("a", "b"):
            scratch_tmp = self.root / name / "tmp"
            self.assertEqual(created[name].parent, scratch_tmp)
            self.assertEqual(created[f"{name}-mkdtemp"].parent, scratch_tmp)
            shutil.rmtree(created[f"{name}-mkdtemp"])
            self.assertEqual(observed[name], (original_tempdir, original_tmpdir))
        self.assertNotIn(created["unrelated"].parent,
                         (self.root / "a" / "tmp", self.root / "b" / "tmp"))
        self.assertEqual(observed["unrelated"],
                         (original_tempdir, original_tmpdir, original_gettempdir))
        self.assertEqual(tempfile.tempdir, original_tempdir)
        self.assertEqual(os.environ.get("TMPDIR"), original_tmpdir)

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_inside_routing_section_gets_system_default(self):
        # A child forked from inside a routing section must not
        # inherit the parent's scratch as its default: the at-fork
        # handler clears the routing target, so the child's plain
        # temp directories land in the system default, while its
        # own section still routes to its own scratch.
        system_default = Path(tempfile.gettempdir()).resolve()
        read_fd, write_fd = os.pipe()
        with _inventoried_tempdir(self.root / "parent-section"):
            child = os.fork()
            if child == 0:
                try:
                    os.close(read_fd)
                    with tempfile.TemporaryDirectory(prefix="child-") as made:
                        default_parent = str(Path(made).parent)
                    with _inventoried_tempdir(self.root / "child-section"):
                        with tempfile.TemporaryDirectory(prefix="child-") as made:
                            own_parent = str(Path(made).parent)
                    os.write(write_fd, f"{default_parent}\n{own_parent}".encode())
                finally:
                    os._exit(0)
            os.close(write_fd)
            data = os.read(read_fd, 4096).decode()
            os.close(read_fd)
            os.waitpid(child, 0)
        default_parent, own_parent = data.splitlines()
        self.assertEqual(Path(default_parent).resolve(), system_default)
        self.assertNotEqual(Path(default_parent), self.root / "parent-section" / "tmp")
        self.assertEqual(Path(own_parent), self.root / "child-section" / "tmp")

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_while_routing_install_lock_held_does_not_hang(self):
        # A child forked while another thread holds the routing
        # install lock must not block on that lock (its owner does
        # not exist in the child): the at-fork handler replaces the
        # lock, and the child's first routing section completes.
        lock_held = threading.Event()
        release_lock = threading.Event()

        def hold_lock():
            _ROUTE_INSTALL_LOCK.acquire()
            lock_held.set()
            release_lock.wait(timeout=30)
            _ROUTE_INSTALL_LOCK.release()

        holder = threading.Thread(target=hold_lock)
        holder.start()
        self.assertTrue(lock_held.wait(timeout=10))
        read_fd, write_fd = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(read_fd)
                with _inventoried_tempdir(self.root / "child-lock-section"):
                    with tempfile.TemporaryDirectory(prefix="child-") as made:
                        os.write(write_fd, str(Path(made).parent).encode())
            finally:
                os._exit(0)
        os.close(write_fd)
        try:
            ready, _, _ = select.select([read_fd], [], [], 15)
            if not ready:
                os.kill(child, 9)
                os.waitpid(child, 0)
                self.fail("child hung on the routing install lock after fork")
            data = os.read(read_fd, 4096).decode()
            os.waitpid(child, 0)
        finally:
            os.close(read_fd)
            release_lock.set()
            holder.join(timeout=10)
        self.assertEqual(Path(data), self.root / "child-lock-section" / "tmp")

    def test_routing_and_fixture_locks_do_not_invert(self):
        # Sol's round-5 inversion: one thread held the pilot flock
        # waiting for the temp lock while another held the temp lock
        # and entered a same-root fixture operation. Routing install
        # is now a leaf lock and builds order build->consent, so a
        # routing section that calls back into the fixture while a
        # build is in flight completes without deadlock.
        self.complete_trial()
        self.consent_both_b()
        builder_entered = threading.Event()
        release_builder = threading.Event()
        results = {}
        inner = real_handoff_builder()

        def slow_builder(stage_path, context):
            builder_entered.set()
            release_builder.wait(timeout=30)
            inner(stage_path, context)

        def run_build():
            results["build"] = self.fx.build_derived(
                SESSION_ID, "named-investigator", slow_builder)

        def run_routed_fixture_op():
            self.assertTrue(builder_entered.wait(timeout=30))
            with _inventoried_tempdir(self.root / "routed-op"):
                with tempfile.TemporaryDirectory(prefix="probe-") as made:
                    results["routed"] = Path(made)
                results["gate"] = self.fx.export_gate(SESSION_ID, "named-investigator")
            release_builder.set()

        threads = [threading.Thread(target=run_build),
                   threading.Thread(target=run_routed_fixture_op)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)
            self.assertFalse(thread.is_alive(), "lock inversion deadlocked")
        self.assertEqual(results["build"], "derived_built")
        self.assertEqual(results["gate"], "export_allowed")
        self.assertEqual(results["routed"].parent, self.root / "routed-op" / "tmp")

    def test_unrelated_thread_cannot_observe_build_scratch(self):
        # During a real production build, an unrelated thread reads
        # only system defaults and its own temp directory lands
        # outside the session scratch.
        self.complete_trial()
        self.consent_both_b()
        inner = real_handoff_builder()
        observed = {}

        def probing_builder(stage_path, context):
            def probe():
                with tempfile.TemporaryDirectory(prefix="probe-") as made:
                    observed["made"] = Path(made)
                observed["gettempdir"] = tempfile.gettempdir()
                observed["tmpdir_env"] = os.environ.get("TMPDIR")

            thread = threading.Thread(target=probe)
            thread.start()
            thread.join(timeout=30)
            inner(stage_path, context)

        system_default = tempfile.gettempdir()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               probing_builder), "derived_built")
        scratch = self.root / "pilot" / SESSION_ID / "derived.scratch"
        self.assertNotIn(scratch, observed["made"].parents)
        self.assertEqual(observed["gettempdir"], system_default)

    def test_concurrent_builds_keep_scratch_isolated(self):
        # Two fixtures on one root building at once: the cross-process
        # lock serializes production builds, so every production temp
        # directory lands in its own session's inventoried scratch.
        self.complete_trial()
        self.consent_both_b()
        other_id = "opg-pilot-" + "1" * 32
        other = ConsentFixture(self.root / "pilot")
        other.create_session(other_id)
        for role in SEATS:
            other.record_consent_a(other_id, role, True)
        self.assertEqual(other.start_trial(other_id, _trial_runner), "trial_completed")
        for role in SEATS:
            other.record_consent_b(other_id, role, True, scope="named-investigator")
        recorded = []
        real_tempdir_class = tempfile.TemporaryDirectory

        class RecordingTemporaryDirectory(real_tempdir_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                recorded.append(Path(self.name))

        results = {}

        def run(fixture, session_id):
            results[session_id] = fixture.build_derived(
                session_id, "named-investigator", real_handoff_builder())

        with mock.patch("tempfile.TemporaryDirectory", RecordingTemporaryDirectory):
            threads = [threading.Thread(target=run, args=(self.fx, SESSION_ID)),
                       threading.Thread(target=run, args=(other, other_id))]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=60)
        self.assertEqual(results, {SESSION_ID: "derived_built", other_id: "derived_built"})
        scratches = [self.root / "pilot" / sid / "derived.scratch"
                     for sid in (SESSION_ID, other_id)]
        self.assertTrue(recorded)
        for created in recorded:
            self.assertTrue(any(scratch in created.parents for scratch in scratches),
                            f"production temp dir escaped inventory: {created}")

    def test_paired_pack_staging_lands_in_inventoried_scratch(self):
        # pack_paired_reference creates its own temp staging outside
        # the case/handoff call path; exercised directly under the
        # inventoried redirect, its staging lands in scratch too.
        self.complete_trial()
        recording = self.root / "pilot" / SESSION_ID / "recording"
        trace_bytes = (recording / "trace.jsonl").read_bytes()
        ticket = json.loads((recording / "ticket.json").read_text())
        study = self.root / "capture-study.json"
        _write_json(study, run_capture_study(
            io.BytesIO(trace_bytes), ticket, role="walker", baseline="gap",
            candidate="walk", fixed="yield", ticks=10))
        scratch = self.root / "pilot" / SESSION_ID / "derived.scratch"
        recorded = []
        real_tempdir_class = tempfile.TemporaryDirectory

        class RecordingTemporaryDirectory(real_tempdir_class):
            def __init__(self, *args, **kwargs):
                super().__init__(*args, **kwargs)
                recorded.append(Path(self.name))

        with mock.patch("opg.paired_pack.TemporaryDirectory", RecordingTemporaryDirectory), \
                _inventoried_tempdir(scratch):
            result = pack_paired_reference(
                recording / "trace.jsonl", recording / "receipt.json",
                recording / "ticket.json", study, self.root / "bundle")
        self.assertEqual(result["status"], "packed")
        self.assertTrue(recorded, "paired-pack created no staging directory")
        for created in recorded:
            self.assertTrue(scratch in created.parents,
                            f"paired-pack staging escaped inventory: {created}")

    def _simulate_byte_identical_crash(self, *, move_derived):
        """Leave a prepared journal for a byte-identical scope-two rebuild."""
        session_dir = self.root / "pilot" / SESSION_ID
        derived = session_dir / "derived"
        backup = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        digests = ConsentFixture._artifact_files(derived)
        shutil.copytree(derived, session_dir / "derived.stage")
        shutil.copytree(derived, backup.with_name("derived.stage"))
        journal = {"phase": "prepared", "scope": "scope-two", "digests": digests,
                   "labels": ["baseline-a", "candidate-b"],
                   "trace_sha256": self.fx.inventory[SESSION_ID]["derived_trace_sha256"],
                   "had_prior_derived": True, "had_prior_backup": True}
        self.fx._write_journal(SESSION_ID, journal)
        if move_derived:
            derived.rename(session_dir / "derived.old")
        return digests

    def test_byte_identical_crash_before_swaps_keeps_prior_binding(self):
        # Prepared journal, no swaps yet, replacement bytes identical:
        # recovery must not mistake the existing copies for landed
        # replacements or apply the new scope prematurely.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        digests = self._simulate_byte_identical_crash(move_derived=False)
        self.consent_both_b("scope-two")
        session_dir = self.root / "pilot" / SESSION_ID
        backup = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "refused_artifact_scope_mismatch")
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_scope"], "scope-one")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"), digests)
        self.assertEqual(ConsentFixture._artifact_files(backup), digests)
        self.assertFalse((session_dir / "derived.publish.json").exists())
        self.assertFalse((session_dir / "derived.stage").exists())

    def test_byte_identical_crash_after_derived_move_keeps_backup(self):
        # Crash just after derived -> derived.old: recovery restores
        # the active copy and must not delete the untouched backup
        # whose bytes equal the replacement digests.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        digests = self._simulate_byte_identical_crash(move_derived=True)
        self.consent_both_b("scope-two")
        session_dir = self.root / "pilot" / SESSION_ID
        backup = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two", ["investigator-1"]),
                         "refused_artifact_scope_mismatch")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"), digests)
        self.assertEqual(ConsentFixture._artifact_files(backup), digests)
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_scope"], "scope-one")
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one", ["investigator-1"]),
                         "released")

    def test_release_refuses_missing_bound_backup(self):
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        backup = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        shutil.rmtree(backup)
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]),
                         "refused_incomplete_derived_export")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_forked_withdrawal_is_visible_to_publisher(self):
        # Consent state is on disk under a cross-process lock: a
        # forked worker's withdrawal binds the publisher process.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        read_fd, write_fd = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(read_fd)
                worker = ConsentFixture(self.root / "pilot")
                worker.withdraw(SESSION_ID, "car")
                os.write(write_fd, worker.export_gate(
                    SESSION_ID, "named-investigator").encode())
            finally:
                os._exit(0)
        os.close(write_fd)
        child_gate = os.read(read_fd, 1024).decode()
        os.close(read_fd)
        os.waitpid(child, 0)
        self.assertEqual(child_gate, "refused_revoked")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_revoked")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "refused_revoked")
        self.assertFalse((self.root / "pilot" / SESSION_ID / "derived").exists())

    def test_fresh_fixture_recovers_binding_and_journal_from_disk(self):
        # A fresh fixture on the same root recovers from disk state
        # alone: the committed binding after journal unlink, and a
        # committed journal with superseded leftovers.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived.publish.json").exists())
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.release(SESSION_ID, "named-investigator",
                                       ["investigator-1"]), "released")
        # Committed journal + leftover: fresh recovery finishes cleanup.
        shutil.copytree(session_dir / "derived", session_dir / "derived.old")
        inv = self.fx.inventory[SESSION_ID]
        self.fx._write_journal(SESSION_ID, {
            "phase": "committed", "scope": "named-investigator",
            "digests": inv["derived_digests"], "labels": list(inv["derived_labels"]),
            "trace_sha256": inv["derived_trace_sha256"],
            "had_prior_derived": True, "had_prior_backup": True})
        fresher = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresher.release(SESSION_ID, "named-investigator",
                                         ["investigator-2"]), "released")
        self.assertFalse((session_dir / "derived.old").exists())
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def test_withdrawal_before_binding_sweeps_canonical_copies(self):
        # Withdrawal before any binding: inventory pointers are None,
        # yet retry and horizon sweeps remove canonical copies and
        # file leftovers, and status stays honest while a copy exists.
        self.complete_trial()
        self.consent_both_b()
        receipt = self.fx.withdraw(SESSION_ID, "car")
        self.assertEqual(receipt["status"], "active_deleted")
        session_dir = self.root / "pilot" / SESSION_ID
        late = session_dir / "derived"
        late.mkdir()
        _write_private(late / "captured-policy-handoff.json", b"{}\n")
        _write_private(session_dir / "derived.publish.tmp", b"{}\n")
        _write_private(session_dir / "derived.publish.json", b"{}\n")
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "retained")
        retry = self.fx.withdraw(SESSION_ID, "car")
        self.assertFalse(late.exists())
        self.assertFalse((session_dir / "derived.publish.tmp").exists())
        self.assertFalse((session_dir / "derived.publish.json").exists())
        self.assertEqual(retry["status"], "active_deleted")
        self.assertEqual(retry["backup_horizon_day"], BACKUP_HORIZON_DAYS)
        # A copy planted again after the retry is swept at the horizon.
        late.mkdir()
        _write_private(late / "captured-policy-handoff.json", b"{}\n")
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertFalse(late.exists())
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assert_all_receipts_clean()

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_forked_withdrawal_preempts_inflight_build(self):
        # A forked withdrawal started while the builder runs persists
        # its revocation immediately (the builder holds only the
        # build lock); the publisher's commit re-reads disk consent
        # and aborts instead of committing first.
        self.complete_trial()
        self.consent_both_b()
        inner = real_handoff_builder()
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        child_holder = {}

        def forking_builder(stage_path, context):
            child = os.fork()
            if child == 0:
                try:
                    ConsentFixture(self.root / "pilot").withdraw(SESSION_ID, "walker")
                finally:
                    os._exit(0)
            child_holder["pid"] = child
            # Wait until the child's write-ahead revocation is durable
            # on disk, then finish building: commit must still abort.
            deadline = threading.Event()
            for _ in range(300):
                seats = json.loads(state_path.read_text())["seats"]
                if seats["walker"]["revoked"]:
                    break
                deadline.wait(0.05)
            else:
                raise AssertionError("forked revocation never persisted")
            inner(stage_path, context)

        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               forking_builder), "refused_revoked")
        os.waitpid(child_holder["pid"], 0)
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse((session_dir / "derived.scratch").exists())
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_revoked")
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assert_all_receipts_clean()

    def _setup_built_session(self, session_id):
        self.fx.create_session(session_id)
        for role in SEATS:
            self.fx.record_consent_a(session_id, role, True)
        self.assertEqual(self.fx.start_trial(session_id, _trial_runner), "trial_completed")
        for role in SEATS:
            self.fx.record_consent_b(session_id, role, True, scope="named-investigator")
        self.assertEqual(self.fx.build_derived(session_id, "named-investigator",
                                               real_handoff_builder()), "derived_built")

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_withdrawal_killed_at_state_persist_cuts_never_releases(self):
        # The revocation marker is durable before the state temp
        # write, so killing withdrawal at every state-persist cut
        # (before the temp write, after it but before os.replace,
        # after replacement) still leaves a fresh fixture refusing
        # release; the retry then completes the deletion.
        real_write_json = _write_json
        real_replace = os.replace
        for index, cut in enumerate(("before_tmp", "after_tmp", "after_replace")):
            session_id = "opg-pilot-" + str(index + 5) * 32
            self._setup_built_session(session_id)
            child = os.fork()
            if child == 0:
                try:
                    if cut == "before_tmp":
                        def killed_write_json(path, obj):
                            if Path(path).name == f"{session_id}.tmp":
                                os._exit(77)
                            return real_write_json(path, obj)
                        patches = [mock.patch(f"{__name__}._write_json", killed_write_json)]
                    elif cut == "after_tmp":
                        def killed_replace(src, dst, **kwargs):
                            if Path(dst).name == f"{session_id}.json":
                                os._exit(77)
                            return real_replace(src, dst, **kwargs)
                        patches = [mock.patch("os.replace", killed_replace)]
                    else:
                        def killed_after_replace(src, dst, **kwargs):
                            result = real_replace(src, dst, **kwargs)
                            if Path(dst).name == f"{session_id}.json":
                                os._exit(77)
                            return result
                        patches = [mock.patch("os.replace", killed_after_replace)]
                    with contextlib.ExitStack() as stack:
                        for patch in patches:
                            stack.enter_context(patch)
                        ConsentFixture(self.root / "pilot").withdraw(session_id, "car")
                finally:
                    os._exit(99)
            exitcode = os.waitstatus_to_exitcode(os.waitpid(child, 0)[1])
            self.assertEqual(exitcode, 77, f"withdrawal child did not die at {cut}")
            marker = (self.root / "pilot" / "state"
                      / f"{session_id}.revoked-car")
            self.assertTrue(marker.is_file(), f"no revocation marker after {cut}")
            fresh = ConsentFixture(self.root / "pilot")
            self.assertEqual(fresh.export_gate(session_id, "named-investigator"),
                             "refused_revoked", f"gate allowed after {cut}")
            self.assertEqual(fresh.release(session_id, "named-investigator",
                                           ["investigator-1"]),
                             "refused_revoked", f"release allowed after {cut}")
            session_dir = self.root / "pilot" / session_id
            self.assertTrue((session_dir / "derived").exists(),
                            f"deletion ran before revocation durable at {cut}")
            self.assertEqual(fresh.withdraw(session_id, "car")["status"], "active_deleted")
            self.assertFalse((session_dir / "derived").exists())

    def test_withdrawal_during_commit_phases_aborts_publish(self):
        # Withdrawal arriving at any commit phase — verification or
        # any journal phase (prepared, derived_swapped,
        # backup_swapped, committed) — records its marker without
        # the flock, and the publisher aborts with refused_revoked
        # instead of returning derived_built; the withdrawal then
        # completes and no derived copy survives.
        real_verify = ConsentFixture._verify_staged_artifact
        real_write_journal = ConsentFixture._write_journal
        for index, phase in enumerate(("verification", "prepared", "derived_swapped",
                                       "backup_swapped", "committed")):
            session_id = "opg-pilot-" + "abcdef"[index] * 32
            self.fx.create_session(session_id)
            for role in SEATS:
                self.fx.record_consent_a(session_id, role, True)
            self.assertEqual(self.fx.start_trial(session_id, _trial_runner),
                             "trial_completed")
            for role in SEATS:
                self.fx.record_consent_b(session_id, role, True,
                                         scope="named-investigator")
            withdrawer = ConsentFixture(self.root / "pilot")
            triggered = []
            outcome = {}

            def launch_withdrawal():
                if triggered:
                    return
                triggered.append(True)

                def run_withdrawal():
                    outcome["withdraw"] = withdrawer.withdraw(session_id, "car")["status"]

                thread = threading.Thread(target=run_withdrawal)
                outcome["thread"] = thread
                thread.start()
                marker = (self.root / "pilot" / "state"
                          / f"{session_id}.revoked-car")
                waiter = threading.Event()
                for _ in range(200):
                    if marker.is_file():
                        break
                    waiter.wait(0.05)
                else:
                    raise AssertionError(f"revocation marker never landed at {phase}")

            def verifying(self_, stage, labels, expected):
                result = real_verify(self_, stage, labels, expected)
                if phase == "verification":
                    launch_withdrawal()
                return result

            def journaling(self_, sid, payload):
                if payload.get("phase") == phase:
                    launch_withdrawal()
                return real_write_journal(self_, sid, payload)

            with mock.patch.object(ConsentFixture, "_verify_staged_artifact", verifying), \
                    mock.patch.object(ConsentFixture, "_write_journal", journaling):
                result = self.fx.build_derived(session_id, "named-investigator",
                                               real_handoff_builder())
            self.assertEqual(result, "refused_revoked",
                             f"publisher returned {result} for withdrawal at {phase}")
            outcome["thread"].join(timeout=30)
            self.assertFalse(outcome["thread"].is_alive())
            self.assertEqual(outcome["withdraw"], "active_deleted")
            session_dir = self.root / "pilot" / session_id
            self.assertFalse((session_dir / "derived").exists())
            self.assertFalse((session_dir / "derived.stage").exists())
            self.assertFalse((session_dir / "derived.scratch").exists())
            self.assertEqual(self.fx.export_gate(session_id, "named-investigator"),
                             "refused_revoked")
            self.assertEqual(self.fx.release(session_id, "named-investigator",
                                             ["investigator-1"]), "refused_revoked")

    def test_withdrawal_crash_windows_never_leave_releasable_consent(self):
        # Crash after the write-ahead revocation but during deletion:
        # raw may be gone, yet fresh consent state still refuses
        # release. Crash during the revocation state persist itself:
        # the marker recorded before that persist already refuses
        # release, nothing is deleted yet, and the retry completes.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        real_remove = ConsentFixture._remove_tree
        crashed = []

        def crashing_remove(path):
            if not crashed and path is not None and Path(path).name == "recording":
                crashed.append(path)
                raise RuntimeError("simulated crash during deletion")
            return real_remove(path)

        with mock.patch.object(ConsentFixture, "_remove_tree",
                               staticmethod(crashing_remove)):
            with self.assertRaises(RuntimeError):
                self.fx.withdraw(SESSION_ID, "car")
        self.assertTrue(crashed)
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.export_gate(SESSION_ID, "named-investigator"),
                         "refused_revoked")
        self.assertEqual(fresh.release(SESSION_ID, "named-investigator",
                                       ["investigator-1"]), "refused_revoked")
        receipt = fresh.withdraw(SESSION_ID, "car")  # retry completes
        self.assertEqual(receipt["status"], "active_deleted")

        # Second session: crash inside the revocation persist.
        other = "opg-pilot-" + "2" * 32
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        self.assertEqual(self.fx.start_trial(other, _trial_runner), "trial_completed")
        for role in SEATS:
            self.fx.record_consent_b(other, role, True, scope="named-investigator")
        self.assertEqual(self.fx.build_derived(other, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        real_replace = os.replace
        persist_crashed = []

        def crashing_replace(src, dst, **kwargs):
            # Every state replacement fails: a real crash runs no
            # fail-closed exit persist either. The revocation
            # marker, recorded before the state persist, is already
            # durable, so consent is no longer releasable.
            if str(dst).endswith(f"{other}.json"):
                persist_crashed.append(dst)
                raise RuntimeError("simulated crash during revocation persist")
            return real_replace(src, dst, **kwargs)

        with mock.patch("os.replace", crashing_replace):
            with self.assertRaises(RuntimeError):
                self.fx.withdraw(other, "walker")
        self.assertTrue(persist_crashed)
        other_dir = self.root / "pilot" / other
        # Nothing was deleted yet, but the marker-first revocation
        # already refuses gate and release from a fresh fixture.
        self.assertTrue((other_dir / "recording").exists())
        self.assertTrue((other_dir / "derived").exists())
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.export_gate(other, "named-investigator"), "refused_revoked")
        self.assertEqual(fresh.release(other, "named-investigator",
                                       ["investigator-1"]), "refused_revoked")
        self.assertEqual(fresh.withdraw(other, "walker")["status"], "active_deleted")
        self.assertFalse((other_dir / "derived").exists())

    def test_release_refuses_poisoned_recipients_and_scopes(self):
        # Recording ID, seat token, actor ID, session ID, token-shaped
        # and path-like recipients refuse before any state mutation;
        # poisoned deletion scopes raise before reaching a receipt.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        poisoned = [self.trial_recording_id, self.trial_actors["car"]["token"],
                    self.trial_actors["car"]["actor"], SESSION_ID, FAKE_SEAT_TOKEN,
                    "/tmp/local-path", "../escape", "has space", "", 42]
        for recipient in poisoned:
            self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                             [recipient]),
                             "refused_invalid_recipient", f"accepted {recipient!r}")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])
        self.assertEqual(self.fx.records[SESSION_ID]["recipients"], [])
        with self.assertRaises(ValueError):
            self.fx.record_consent_b(SESSION_ID, "car", True, scope="/tmp/local-path")
        with self.assertRaises(ValueError):
            self.fx.record_consent_b(SESSION_ID, "car", True, scope=self.trial_recording_id)
        self.assertEqual(self.fx.export_gate(SESSION_ID, self.trial_recording_id),
                         "refused_invalid_scope")
        with self.assertRaises(ValueError):
            self.fx.delete_scope(SESSION_ID, FAKE_SEAT_TOKEN)
        with self.assertRaises(ValueError):
            self.fx.deletion_receipt(SESSION_ID, scopes=("raw", FAKE_SEAT_TOKEN))
        with self.assertRaises(ValueError):
            self.fx.deletion_status(SESSION_ID, scopes=("../escape",))
        # A clean release + withdrawal still works, and the shared
        # scan (state file, receipts, notifications included) is clean.
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "released")
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual([note["recipient"] for note in receipt["notifications"]],
                         ["investigator-1"])
        self.assert_receipt_object_clean(receipt)
        self.assert_all_receipts_clean()

    def test_opaque_id_validation_is_case_insensitive(self):
        # Uppercase variants of known identifier shapes refuse
        # exactly like their lowercase forms: a 64-hex token in
        # uppercase, the session ID uppercased, the real seat token
        # and recording ID uppercased. A legitimate 64-character
        # non-hex opaque ID remains acceptable.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        poisoned = ["AB" * 32, SESSION_ID.upper(), "opg-pilot-" + "A" * 32,
                    self.trial_actors["car"]["token"].upper(),
                    self.trial_recording_id.upper()]
        for recipient in poisoned:
            self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                             [recipient]),
                             "refused_invalid_recipient", f"accepted {recipient!r}")
        self.assertFalse(self.fx.records[SESSION_ID]["released"])
        with self.assertRaises(ValueError):
            self.fx.record_consent_b(SESSION_ID, "car", True, scope=SESSION_ID.upper())
        self.assertEqual(self.fx.export_gate(SESSION_ID, "AB" * 32),
                         "refused_invalid_scope")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["g" * 64]), "released")
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual([note["recipient"] for note in receipt["notifications"]],
                         ["g" * 64])
        self.assert_receipt_object_clean(receipt)
        self.assert_all_receipts_clean()

    def test_lock_file_replacement_cannot_split_directory_flock(self):
        # Round 9: the flock rides the pilot root directory, so
        # an external unlink+recreate of .pilot.lock cannot split
        # the lock. Acquisition queues on the directory holder
        # regardless of lock-file replacement, and the held fd
        # is the root directory inode.
        lock_path = self.root / "pilot" / ".pilot.lock"
        root_dir = self.root / "pilot"
        holder = os.open(root_dir, os.O_RDONLY | os.O_DIRECTORY)
        fcntl.flock(holder, fcntl.LOCK_EX)
        lock_path.unlink(missing_ok=True)
        os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
        acquired = {}
        done = threading.Event()

        def acquire():
            acquired["fd"] = ConsentFixture._acquire_flock(lock_path)
            done.set()

        thread = threading.Thread(target=acquire)
        thread.start()
        self.assertFalse(done.wait(timeout=1.0),
                         "acquisition did not queue on the directory flock")
        fcntl.flock(holder, fcntl.LOCK_UN)
        os.close(holder)
        self.assertTrue(done.wait(timeout=10))
        thread.join(timeout=10)
        held = os.fstat(acquired["fd"])
        current = os.stat(root_dir)
        self.assertEqual((held.st_dev, held.st_ino), (current.st_dev, current.st_ino))
        fcntl.flock(acquired["fd"], fcntl.LOCK_UN)
        os.close(acquired["fd"])
        # Pilot operations never sweep the lock files/directories.
        self.fx.withdraw(SESSION_ID, "car")
        self.assertTrue(lock_path.exists())
        self.assertTrue((self.root / "pilot" / ".pilot-build.lock.d" / "lock").exists())

    def test_lock_unlink_gap_at_stat_retries(self):
        # An unlink gap at stat (the lock directory path
        # momentarily names nothing between open/flock and the
        # inode check) retries onto the current directory instead
        # of raising FileNotFoundError to the caller.
        lock_path = self.root / "pilot" / ".pilot.lock"
        root_dir = self.root / "pilot"
        real_stat = os.stat
        gaps = []

        stat_calls = []

        def gappy_stat(path, *args, **kwargs):
            # First matching stat is mkdir's exist_ok probe; the
            # gap strikes the post-flock verification stat.
            if Path(path) == root_dir and kwargs.get("dir_fd") is None:
                stat_calls.append(path)
                if len(stat_calls) == 2 and not gaps:
                    gaps.append(path)
                    raise FileNotFoundError("simulated unlink gap")
            return real_stat(path, *args, **kwargs)

        with mock.patch("os.stat", gappy_stat):
            fd = ConsentFixture._acquire_flock(lock_path)
        self.assertTrue(gaps)
        held = os.fstat(fd)
        current = os.stat(root_dir)
        self.assertEqual((held.st_dev, held.st_ino), (current.st_dev, current.st_ino))
        fcntl.flock(fd, fcntl.LOCK_UN)
        os.close(fd)

    def test_lock_file_replaced_while_held_second_holder_queues(self):
        # Round 9: replacing the lock file after the holder's
        # final check admits no second holder. The stale holder
        # completes its mutation under the directory flock; the
        # second holder queues, then loads the first holder's
        # persisted state — exactly one holder mutates at a time.
        self.complete_trial()
        self.consent_both_b()
        lock_path = self.root / "pilot" / ".pilot.lock"
        results = {}
        second_started = threading.Event()

        def second_holder():
            second_started.set()
            results["gate"] = ConsentFixture(
                self.root / "pilot").export_gate(SESSION_ID, "scope-two")

        with self.fx._locked():
            lock_path.unlink()
            os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
            thread = threading.Thread(target=second_holder)
            thread.start()
            self.assertTrue(second_started.wait(timeout=5))
            thread.join(timeout=1.0)
            self.assertTrue(thread.is_alive(),
                            "second holder ran concurrently after lock-file replacement")
            self.fx.records[SESSION_ID]["seats"]["car"]["scope"] = "scope-two"
            self.fx.records[SESSION_ID]["seats"]["walker"]["scope"] = "scope-two"
        thread.join(timeout=15)
        self.assertFalse(thread.is_alive())
        self.assertEqual(results["gate"], "export_allowed")

    def test_no_journal_recovery_sweeps_stage_dirs_and_tmp(self):
        # Kill before the first journal replacement: both stage
        # directories, scratch, and derived.publish.tmp survive with
        # no journal; release recovery cleans them, and a first-build
        # kill leaves nothing releasable behind.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        backup_stage = self.root / "pilot" / "backups" / SESSION_ID / "derived.stage"
        for stage_dir in (session_dir / "derived.stage", backup_stage):
            stage_dir.mkdir(parents=True)
            _write_private(stage_dir / "plan.json", b"{}\n")
        scratch = session_dir / "derived.scratch"
        scratch.mkdir()
        _write_private(scratch / "source-trace.jsonl",
                       (session_dir / "recording" / "trace.jsonl").read_bytes())
        _write_private(session_dir / "derived.publish.tmp", b"{}\n")
        self.assertFalse((session_dir / "derived.publish.json").exists())
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "released")
        self.assertFalse((session_dir / "derived.stage").exists())
        self.assertFalse(backup_stage.exists())
        self.assertFalse(scratch.exists())
        self.assertFalse((session_dir / "derived.publish.tmp").exists())

        other = "opg-pilot-" + "3" * 32
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        self.assertEqual(self.fx.start_trial(other, _trial_runner), "trial_completed")
        for role in SEATS:
            self.fx.record_consent_b(other, role, True, scope="named-investigator")
        other_dir = self.root / "pilot" / other
        (other_dir / "derived.stage").mkdir()
        _write_private(other_dir / "derived.stage" / "plan.json", b"{}\n")
        _write_private(other_dir / "derived.publish.tmp", b"{}\n")
        self.assertEqual(self.fx.release(other, "named-investigator",
                                         ["investigator-1"]),
                         "refused_no_derived_export")
        self.assertFalse((other_dir / "derived.stage").exists())
        self.assertFalse((other_dir / "derived.publish.tmp").exists())

    def test_scratch_only_copies_expire_and_report_retained(self):
        # An interrupted first build leaving only derived.scratch:
        # status reports retained, TTL expiry deletes it, and a
        # replanted scratch after withdrawal is never active_deleted.
        self.complete_trial()
        self.consent_both_b()
        session_dir = self.root / "pilot" / SESSION_ID
        scratch = session_dir / "derived.scratch"
        scratch.mkdir()
        _write_private(scratch / "source-trace.jsonl",
                       (session_dir / "recording" / "trace.jsonl").read_bytes())
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("derived",)), "retained")
        # One jump past deadline + horizon: the scratch is deleted
        # (its horizon runs from that deletion), never stranded.
        self.fx.advance(DERIVED_TTL_DAYS + BACKUP_HORIZON_DAYS)
        self.assertFalse(scratch.exists())
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("derived",)), "active_deleted")
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID, ("derived",)), "fully_expired")

        other = "opg-pilot-" + "4" * 32
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        self.assertEqual(self.fx.start_trial(other, _trial_runner), "trial_completed")
        self.fx.withdraw(other, "car")
        other_scratch = self.root / "pilot" / other / "derived.scratch"
        other_scratch.mkdir()
        _write_private(other_scratch / "source-trace.jsonl", b"raw copy\n")
        self.assertEqual(self.fx.deletion_status(other), "retained")
        retry = self.fx.withdraw(other, "car")
        self.assertFalse(other_scratch.exists())
        self.assertEqual(retry["status"], "active_deleted")

    def test_malformed_journal_recovers_without_crashing(self):
        # A derived.publish.json containing [], {}, or an incomplete
        # committed record must not raise in recovery: leftovers are
        # swept, the prior binding stands, and deletion proceeds.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        for payload in ("[]", "{}", '{"phase": "committed"}', '"text"', "123",
                        '{"phase": "prepared", "digests": []}'):
            _write_private(journal_path, (payload + "\n").encode())
            stage = session_dir / "derived.stage"
            stage.mkdir()
            _write_private(stage / "plan.json", b"{}\n")
            scratch = session_dir / "derived.scratch"
            scratch.mkdir()
            _write_private(scratch / "source-trace.jsonl", b"raw copy\n")
            self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                             ["investigator-1"]), "released",
                             f"malformed journal {payload} broke release")
            self.assertFalse(journal_path.exists())
            self.assertFalse(stage.exists())
            self.assertFalse(scratch.exists())
            self.assertTrue((session_dir / "derived").exists())
        _write_private(journal_path, b"[]\n")
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual(receipt["status"], "active_deleted")
        self.assertFalse(journal_path.exists())
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assert_all_receipts_clean()

    def test_deep_nested_journal_recovers_without_crashing(self):
        # A 10,000-level nested array journal exhausts the JSON
        # decoder (RecursionError): recovery treats it as malformed,
        # sweeps leftovers under the prior binding, and deletion
        # proceeds instead of crashing before cleanup.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        _write_private(journal_path, ("[" * 10000 + "0" + "]" * 10000).encode())
        stage = session_dir / "derived.stage"
        stage.mkdir()
        _write_private(stage / "plan.json", b"{}\n")
        scratch = session_dir / "derived.scratch"
        scratch.mkdir()
        _write_private(scratch / "source-trace.jsonl", b"raw copy\n")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "released")
        self.assertFalse(journal_path.exists())
        self.assertFalse(stage.exists())
        self.assertFalse(scratch.exists())
        self.assertTrue((session_dir / "derived").exists())
        _write_private(journal_path, ("[" * 10000 + "0" + "]" * 10000).encode())
        receipt = self.fx.withdraw(SESSION_ID, "walker")
        self.assertEqual(receipt["status"], "active_deleted")
        self.assertFalse(journal_path.exists())
        self.fx.advance(BACKUP_HORIZON_DAYS)
        self.assertEqual(self.fx.deletion_status(SESSION_ID), "fully_expired")
        self.assert_all_receipts_clean()

    def test_malformed_committed_journal_leaves_prior_binding_untouched(self):
        # A committed journal with an actor ID as a label and a
        # local path as a digest fails binding-shape validation
        # before anything is persisted: recovery quarantines it,
        # the prior binding (scope, digests, labels, trace digest)
        # stands in disk state, and release under the prior scope
        # still succeeds.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        prior_binding = json.loads(state_path.read_text())["binding"]
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        _write_json(journal_path, {
            "phase": "committed", "scope": "scope-one",
            "digests": {"plan.json": "/local/path"},
            "labels": ["actor-AbC"], "trace_sha256": "a",
            "had_prior_derived": True, "had_prior_backup": True})
        stage = session_dir / "derived.stage"
        stage.mkdir()
        _write_private(stage / "plan.json", b"{}\n")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one",
                                         ["investigator-1"]), "released")
        self.assertEqual(json.loads(state_path.read_text())["binding"], prior_binding)
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_scope"], "scope-one")
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_digests"],
                         prior_binding["digests"])
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_labels"],
                         tuple(prior_binding["labels"]))
        self.assertFalse(journal_path.exists())
        self.assertFalse(stage.exists())
        self.assertTrue((session_dir / "derived").exists())

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_inside_nested_routing_sections_exit_stays_system_default(self):
        # Round 8: exiting inherited nested sections in the child
        # must be a no-op — it never restores the parent's scratch
        # target. The child's own section still routes to its own
        # scratch.
        system_default = Path(tempfile.gettempdir()).resolve()
        read_fd, write_fd = os.pipe()
        with _inventoried_tempdir(self.root / "outer-section"):
            with _inventoried_tempdir(self.root / "inner-section"):
                child = os.fork()
                if child == 0:
                    try:
                        os.close(read_fd)
                        os.write(write_fd, f"initial={_routed_dir()!r}\n".encode())
                    except BaseException:
                        os._exit(1)
            if child == 0:
                try:
                    os.write(write_fd, f"after_inner={_routed_dir()!r}\n".encode())
                    with tempfile.TemporaryDirectory(prefix="child-") as made:
                        os.write(write_fd,
                                 f"default_parent={Path(made).parent}\n".encode())
                except BaseException:
                    os._exit(1)
        if child == 0:
            try:
                os.write(write_fd, f"after_outer={_routed_dir()!r}\n".encode())
                with _inventoried_tempdir(self.root / "child-own-section"):
                    with tempfile.TemporaryDirectory(prefix="child-") as made:
                        os.write(write_fd,
                                 f"own_parent={Path(made).parent}\n".encode())
            finally:
                os._exit(0)
        os.close(write_fd)
        chunks = []
        while True:
            chunk = os.read(read_fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
        os.close(read_fd)
        data = b"".join(chunks).decode()
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        observed = dict(line.split("=", 1) for line in data.splitlines())
        self.assertEqual(observed["initial"], "None")
        self.assertEqual(observed["after_inner"], "None")
        self.assertEqual(Path(observed["default_parent"]).resolve(), system_default)
        self.assertEqual(observed["after_outer"], "None")
        self.assertEqual(Path(observed["own_parent"]),
                         self.root / "child-own-section" / "tmp")

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_inside_consent_lock_child_acquires_own_flock(self):
        # Round 8: a child forked inside _locked() must not persist
        # at inherited depth. Exiting the inherited section in the
        # child does not unlock the parent, and the child's own
        # _locked() blocks until the parent releases the flock.
        self.complete_trial()
        lock_path = self.root / "pilot" / ".pilot.lock"
        read_fd, write_fd = os.pipe()
        received = b""

        def read_until(marker, timeout):
            nonlocal received
            deadline = time.monotonic() + timeout
            while marker not in received:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                ready, _, _ = select.select([read_fd], [], [], remaining)
                if not ready:
                    return False
                chunk = os.read(read_fd, 4096)
                if not chunk:
                    return False
                received += chunk
            return True

        with self.fx._locked():
            child = os.fork()
            if child == 0:
                os.close(read_fd)
                os.write(write_fd, b"inherited\n")
            if child == 0:
                try:
                    os.write(write_fd, b"exited\n")
                    with self.fx._locked():
                        os.write(write_fd, b"acquired\n")
                finally:
                    os._exit(0)
            os.close(write_fd)
            self.assertTrue(read_until(b"exited\n", 15),
                            "child never exited the inherited section")
            # The child's inherited-section exit did not release
            # the parent's flock (the consent flock rides the
            # pilot root directory fd).
            probe_fd = os.open(lock_path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                with self.assertRaises(BlockingIOError):
                    fcntl.flock(probe_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            finally:
                os.close(probe_fd)
            self.assertFalse(read_until(b"acquired\n", 1.5),
                             "child persisted without acquiring its own flock")
        self.assertTrue(read_until(b"acquired\n", 15),
                        "child never acquired the flock after parent release")
        os.close(read_fd)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)

    def test_withdrawal_directory_fsync_failure_fails_closed(self):
        # Round 8: a directory fsync failure during marker
        # recording fails the withdrawal closed — it raises, claims
        # no durability, and deletes nothing. The retry (fsync
        # healthy) completes.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        real_fsync = os.fsync

        def failing_dir_fsync(fd):
            if stat.S_ISDIR(os.fstat(fd).st_mode):
                raise OSError("injected directory fsync failure")
            return real_fsync(fd)

        with mock.patch("os.fsync", failing_dir_fsync):
            with self.assertRaises(OSError):
                self.fx.withdraw(SESSION_ID, "car")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertTrue((session_dir / "derived").exists(),
                        "deletion proceeded despite failed directory fsync")
        self.assertTrue((session_dir / "recording").exists())
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")

    def test_withdrawal_invalid_role_creates_no_marker(self):
        # Round 8: the role is validated before any marker file is
        # created; an invalid role leaves no marker and no
        # revocation behind.
        self.complete_trial()
        self.consent_both_b()
        with self.assertRaises(ValueError):
            self.fx.withdraw(SESSION_ID, "bogus-role")
        state_dir = self.root / "pilot" / "state"
        self.assertFalse((state_dir / f"{SESSION_ID}.revoked-bogus-role").exists())
        self.assertEqual(list(state_dir.glob(f"{SESSION_ID}.revoked-*")), [])
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "export_allowed")

    def test_marker_during_post_binding_cleanup_aborts_publish(self):
        # Round 8 commit point: a marker landing during
        # post-binding cleanup still preempts — the publish is
        # undone and refused_revoked returned, never derived_built.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        self.consent_both_b("scope-two")
        withdrawer = ConsentFixture(self.root / "pilot")
        real_cleanup = ConsentFixture._cleanup_publish_leftovers

        def marker_cleanup(self_, sid):
            withdrawer._record_revocation_marker(sid, "car")
            return real_cleanup(self_, sid)

        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               marker_cleanup):
            result = self.fx.build_derived(SESSION_ID, "scope-two",
                                           real_handoff_builder())
        self.assertEqual(result, "refused_revoked")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "derived").exists(),
                         "preempted publish left a derived artifact")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.export_gate(SESSION_ID, "scope-two"),
                         "refused_revoked")
        self.assertEqual(fresh.release(SESSION_ID, "scope-two",
                                       ["investigator-1"]), "refused_revoked")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")

    def test_marker_between_release_check_and_persist_refuses(self):
        # Round 8 commit point: a marker landing between release's
        # check and its committing persist refuses the release and
        # leaves no released state on disk.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        real_persist = ConsentFixture._persist
        injected = []

        def marker_persist(self_, sid):
            if not injected:
                injected.append(True)
                withdrawer._record_revocation_marker(sid, "car")
            return real_persist(self_, sid)

        with mock.patch.object(ConsentFixture, "_persist", marker_persist):
            result = self.fx.release(SESSION_ID, "named-investigator",
                                     ["investigator-1"])
        self.assertEqual(result, "refused_revoked")
        self.assertTrue(injected)
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        self.assertEqual(fresh.records[SESSION_ID]["recipients"], [])

    def test_lock_file_replaced_before_journal_write_cannot_split(self):
        # Round 9: replacing the consent lock FILE after the
        # persist check, before the journal write, cannot split
        # the directory flock. The holder journals and publishes
        # serially; canonical state ends consistent under the new
        # binding, and no second holder mutated concurrently.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        self.consent_both_b("scope-two")
        lock_path = self.root / "pilot" / ".pilot.lock"
        real_write_journal = ConsentFixture._write_journal
        replaced = []

        def replacing_journal(self_, sid, payload):
            if payload.get("phase") == "prepared" and not replaced:
                replaced.append(True)
                lock_path.unlink()
                os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
            return real_write_journal(self_, sid, payload)

        with mock.patch.object(ConsentFixture, "_write_journal",
                               replacing_journal):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue(replaced)
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        binding = json.loads(state_path.read_text())["binding"]
        self.assertEqual(binding["scope"], "scope-two")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         binding["digests"])
        self.assertEqual(ConsentFixture._artifact_files(
            self.root / "pilot" / "backups" / SESSION_ID / "derived"),
            binding["digests"])
        self.assertEqual(self.fx.release(SESSION_ID, "scope-two",
                                         ["investigator-1"]), "released")

    def test_lock_file_replaced_before_artifact_rename_cannot_split(self):
        # Round 9: replacing the lock file after the prepared
        # journal write, before the artifact rename, cannot admit
        # a second holder. The rename runs relative to pinned
        # directory fds under the directory flock and the publish
        # completes consistently.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        self.consent_both_b("scope-two")
        lock_path = self.root / "pilot" / ".pilot.lock"
        real_write_journal = ConsentFixture._write_journal
        replaced = []

        def replacing_journal(self_, sid, payload):
            result = real_write_journal(self_, sid, payload)
            if payload.get("phase") == "prepared" and not replaced:
                replaced.append(True)
                lock_path.unlink()
                os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
            return result

        with mock.patch.object(ConsentFixture, "_write_journal",
                               replacing_journal):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue(replaced)
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        binding = json.loads(state_path.read_text())["binding"]
        self.assertEqual(binding["scope"], "scope-two")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         binding["digests"])
        self.assertFalse((session_dir / "derived.old").exists())

    def test_lock_file_replaced_during_persist_serializes_second_holder(self):
        # Round 9: a lock-file replacement landing during the
        # state staging write (after _persist's entry check)
        # cannot let a second holder replace canonical state
        # concurrently. The first holder's pinned replace lands;
        # the second holder queues on the directory flock and
        # then applies its change serially on top.
        self.complete_trial()
        self.consent_both_b("scope-one")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        lock_path = self.root / "pilot" / ".pilot.lock"
        real_write_json = _write_json
        replaced = []
        second_results = {}

        def replacing_write_json(path, obj):
            result = real_write_json(path, obj)
            if Path(path).name == f"{SESSION_ID}.tmp" and not replaced:
                replaced.append(True)
                lock_path.unlink()
                os.close(os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600))
                def second_holder():
                    ConsentFixture(self.root / "pilot").record_consent_b(
                        SESSION_ID, "car", True, scope="scope-three")
                    second_results["done"] = True
                thread = threading.Thread(target=second_holder)
                thread.start()
                replaced.append(thread)
                thread.join(timeout=1.0)
                second_results["blocked"] = thread.is_alive()
            return result

        with mock.patch(f"{__name__}._write_json", replacing_write_json):
            self.fx.record_consent_b(SESSION_ID, "car", True, scope="scope-two")
        self.assertTrue(replaced)
        self.assertTrue(second_results["blocked"],
                        "second holder mutated concurrently with the first")
        replaced[1].join(timeout=15)
        self.assertTrue(second_results["done"])
        seats = json.loads(state_path.read_text())["seats"]
        self.assertEqual(seats["car"]["scope"], "scope-three")

    def test_list_valued_label_journal_recovers_without_typeerror(self):
        # Round 8: a list-valued label is malformed, never a
        # TypeError that stops recovery; leftovers sweep under the
        # prior binding and release proceeds.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        prior_binding = json.loads(state_path.read_text())["binding"]
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        _write_json(journal_path, {
            "phase": "committed", "scope": "scope-one",
            "digests": prior_binding["digests"],
            "labels": [["baseline-a"], "candidate-b"],
            "trace_sha256": prior_binding["trace_sha256"],
            "had_prior_derived": True, "had_prior_backup": True})
        stage = session_dir / "derived.stage"
        stage.mkdir()
        _write_private(stage / "plan.json", b"{}\n")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one",
                                         ["investigator-1"]), "released")
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding)
        self.assertFalse(journal_path.exists())
        self.assertFalse(stage.exists())

    def test_committed_journal_wrong_digests_keeps_prior_binding(self):
        # Round 8: well-formed but wrong digests never overwrite
        # the binding — recovery verifies both copies against
        # actual content and the prior binding stands.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        prior_binding = json.loads(state_path.read_text())["binding"]
        wrong_digests = {name: hashlib.sha256(f"wrong-{name}".encode()).hexdigest()
                         for name in HANDOFF_FILES}
        journal = {"phase": "committed", "scope": "scope-one",
                   "digests": wrong_digests,
                   "labels": list(prior_binding["labels"]),
                   "trace_sha256": prior_binding["trace_sha256"],
                   "had_prior_derived": True, "had_prior_backup": True}
        self.assertFalse(self.fx._journal_matches_copies(SESSION_ID, journal))
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        _write_json(journal_path, journal)
        stage = session_dir / "derived.stage"
        stage.mkdir()
        _write_private(stage / "plan.json", b"{}\n")
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one",
                                         ["investigator-1"]), "released")
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding)
        self.assertEqual(self.fx.inventory[SESSION_ID]["derived_digests"],
                         prior_binding["digests"])
        self.assertFalse(journal_path.exists())
        self.assertFalse(stage.exists())
        self.assertTrue((session_dir / "derived").exists())

    def test_committed_journal_wrong_trace_digest_refused(self):
        # Round 8: a journal trace digest differing from the
        # session's recorded digest is refused even when its file
        # digests match the copies; the prior binding stands and
        # release verifies against the session-anchored digest.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        prior_binding = json.loads(state_path.read_text())["binding"]
        session_trace = self.fx.inventory[SESSION_ID]["trace_sha256"]
        wrong_trace = hashlib.sha256(b"wrong-trace").hexdigest()
        self.assertNotEqual(wrong_trace, session_trace)
        journal = {"phase": "committed", "scope": "scope-one",
                   "digests": prior_binding["digests"],
                   "labels": list(prior_binding["labels"]),
                   "trace_sha256": wrong_trace,
                   "had_prior_derived": True, "had_prior_backup": True}
        self.assertFalse(self.fx._journal_matches_copies(SESSION_ID, journal))
        session_dir = self.root / "pilot" / SESSION_ID
        journal_path = session_dir / "derived.publish.json"
        _write_json(journal_path, journal)
        self.assertEqual(self.fx.release(SESSION_ID, "scope-one",
                                         ["investigator-1"]), "released")
        binding = json.loads(state_path.read_text())["binding"]
        self.assertEqual(binding, prior_binding)
        self.assertEqual(binding["trace_sha256"], session_trace)
        self.assertFalse(journal_path.exists())

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_entry_points_self_reset_before_at_fork_hook(self):
        # Round 9: fork safety does not depend on hook ordering.
        # Simulate an earlier-registered child hook running before
        # this module's reset (stale pid, parent scratch routed, a
        # locked inherited registry mutex, inherited consent-lock
        # depth): every entry point self-resets on its pid check
        # first — routing sees the system default, the build lock
        # acquires a fresh mutex, the consent lock acquires its
        # own flock, and state load resets fixture lock state.
        self.complete_trial()
        parent_pid = os.getpid()
        read_fd, write_fd = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(read_fd)
                globals()["_FORK_PID"] = parent_pid
                _ROUTE.dir = "/parent-scratch"
                inherited_lock = threading.Lock()
                inherited_lock.acquire()
                globals()["_BUILD_REGISTRY_LOCK"] = inherited_lock
                globals()["_BUILD_REGISTRY"] = {}
                self.fx._lock_pid = parent_pid
                self.fx._depth = 1
                os.write(write_fd, f"route={_routed_dir()!r}\n".encode())
                with self.fx._build_locked():
                    os.write(write_fd, b"build-ok\n")
                with self.fx._locked():
                    os.write(write_fd, f"consent-depth={self.fx._depth}\n".encode())
                globals()["_FORK_PID"] = parent_pid
                self.fx._lock_pid = parent_pid
                self.fx._depth = 5
                self.fx._load_all()
                os.write(write_fd, f"load-depth={self.fx._depth}\n".encode())
                os.write(write_fd,
                         f"load-pid-ok={self.fx._lock_pid == os.getpid()}\n".encode())
            except BaseException:
                os._exit(1)
            os._exit(0)
        os.close(write_fd)
        chunks = []
        while True:
            chunk = os.read(read_fd, 8192)
            if not chunk:
                break
            chunks.append(chunk)
        os.close(read_fd)
        data = b"".join(chunks).decode()
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0, data)
        observed = dict(line.split("=", 1) for line in data.splitlines()
                        if "=" in line)
        self.assertEqual(observed["route"], "None")
        self.assertIn("build-ok", data)
        self.assertEqual(observed["consent-depth"], "1")
        self.assertEqual(observed["load-depth"], "0")
        self.assertEqual(observed["load-pid-ok"], "True")

    def test_pending_marker_refuses_without_destruction(self):
        # Round 9 reader contract: a visible marker whose writer
        # fsync is still pending (complete record, no durability
        # witness) refuses gates/releases/publishes but triggers
        # no destructive action and is never persisted as a
        # revocation by an independent reader. Once durability is
        # established (withdrawal completes the witness), the
        # destructive path proceeds.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        self.consent_both_b("scope-two")
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        session_dir = self.root / "pilot" / SESSION_ID
        real_cleanup = ConsentFixture._cleanup_publish_leftovers

        def pending_cleanup(self_, sid):
            payload = {"session_id": sid, "role": "car", "day": self_.day,
                       "complete": True,
                       "checksum": ConsentFixture._marker_checksum(
                           sid, "car", self_.day)}
            _write_json(marker, payload)
            return real_cleanup(self_, sid)

        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               pending_cleanup):
            result = self.fx.build_derived(SESSION_ID, "scope-two",
                                           real_handoff_builder())
        self.assertEqual(result, "refused_revoked")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        # No destruction: the scope-two publication and binding
        # stand consistent; release refuses while pending.
        state = json.loads((state_dir / f"{SESSION_ID}.json").read_text())
        self.assertEqual(state["binding"]["scope"], "scope-two")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         state["binding"]["digests"])
        self.assertFalse(state["seats"]["car"]["revoked"],
                         "pending marker was persisted as a revocation")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.release(SESSION_ID, "scope-two",
                                       ["investigator-1"]), "refused_revoked")
        self.assertTrue((session_dir / "derived").exists())
        # Durability established: withdrawal now deletes.
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")
        self.assertFalse((session_dir / "derived").exists())

    def test_release_killed_before_confirmation_voided_preempted(self):
        # Round 9 commit ordering: a durable marker lands after
        # the release's unconfirmed persist and the releaser is
        # killed before its confirmation persist. The next load
        # voids the unconfirmed release, and withdrawal records
        # preemption — never release notifications — for it.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        real_persist = ConsentFixture._persist
        killed = []
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"

        def kill_persist(self_, sid):
            result = real_persist(self_, sid)
            # Kill after the unconfirmed ENTRY persist (the
            # sequence-allocation persist before it carries no
            # entry): the entry is on disk, unconfirmed.
            if not killed and json.loads(state_path.read_text())["releases"]:
                killed.append(True)
                raise RuntimeError("simulated kill before release confirmation")
            return result

        with mock.patch.object(ConsentFixture, "_persist", kill_persist):
            with self.assertRaises(RuntimeError):
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"])
        self.assertTrue(killed)
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        on_disk = json.loads(state_path.read_text())["releases"]
        self.assertEqual(len(on_disk), 1)
        self.assertFalse(on_disk[0]["confirmed"])
        receipt = self.fx.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "release_preempted_by_revocation"), methods)
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)
        self.assertFalse(receipt["released_copies_not_recalled"])
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        self.assertEqual(fresh.records[SESSION_ID]["recipients"], [])

    def test_publish_undo_partial_cleanup_clears_binding(self):
        # Round 9: cleanup killed after destroying exactly one
        # superseded copy, then a durable marker preempts. Undo
        # must not reapply the prior binding over mixed copies:
        # it removes the publication and clears the binding.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        self.consent_both_b("scope-two")
        withdrawer = ConsentFixture(self.root / "pilot")
        session_dir = self.root / "pilot" / SESSION_ID

        def partial_cleanup(self_, sid):
            self_._remove_tree(session_dir / "derived.old")
            withdrawer._record_revocation_marker(sid, "car")
            return False

        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               partial_cleanup):
            result = self.fx.build_derived(SESSION_ID, "scope-two",
                                           real_handoff_builder())
        self.assertEqual(result, "refused_revoked")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        self.assertIsNone(json.loads(state_path.read_text())["binding"],
                          "prior binding reapplied over mixed copies")
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse((self.root / "pilot" / "backups" / SESSION_ID
                          / "derived").exists())
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.export_gate(SESSION_ID, "scope-two"),
                         "refused_revoked")

    def test_journal_copy_swapped_during_verification_refused(self):
        # Round 9: replacing the active copy during backup
        # verification must not reach binding persistence with
        # mismatched active bytes. The pinned snapshot re-check
        # refuses the binding and the prior publication stands.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        prior_binding = json.loads(state_path.read_text())["binding"]
        self.consent_both_b("scope-two")
        session_dir = self.root / "pilot" / SESSION_ID
        backup_dir = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        real_verify = ConsentFixture._verify_staged_artifact
        swapped = []

        def swapping_verify(self_, stage, labels, expected):
            result = real_verify(self_, stage, labels, expected)
            if Path(stage) == backup_dir and not swapped:
                swapped.append(True)
                plan = session_dir / "derived" / "plan.json"
                plan.write_bytes(plan.read_bytes() + b" ")
            return result

        with mock.patch.object(ConsentFixture, "_verify_staged_artifact",
                               swapping_verify):
            result = self.fx.build_derived(SESSION_ID, "scope-two",
                                           real_handoff_builder())
        self.assertTrue(swapped)
        self.assertEqual(result, "refused_build_failed")
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding)
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"])
        self.assertEqual(ConsentFixture._artifact_files(backup_dir),
                         prior_binding["digests"])

    def test_fork_child_closes_inherited_flock_parent_death_releases(self):
        # Round 10 fork safety: a parent holding the consent flock
        # forks; the grandchild's inherited flock duplicate is
        # closed at fork, so when the parent dies holding the
        # lock the grandchild acquires its own flock instead of
        # keeping the lock alive and blocking on itself. (The
        # live-parent half — closing the duplicate preserves the
        # parent's hold and the child blocks until release — is
        # test_fork_inside_consent_lock_child_acquires_own_flock.)
        self.complete_trial()
        ready_r, ready_w = os.pipe()
        status_r, status_w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(status_r)
                with self.fx._locked():
                    grandchild = os.fork()
                    if grandchild == 0:
                        try:
                            os.close(ready_r)
                            os.write(ready_w, b"ready\n")
                            with self.fx._locked():
                                os.write(status_w, b"acquired\n")
                        finally:
                            os._exit(0)
                    os.close(ready_w)
                    os.read(ready_r, 6)
                    os._exit(0)  # die holding the flock
            finally:
                os._exit(1)
        os.close(status_w)
        os.close(ready_r)
        os.close(ready_w)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        ready, _, _ = select.select([status_r], [], [], 15)
        self.assertTrue(
            ready,
            "grandchild blocked on an inherited flock duplicate "
            "after the parent died holding the lock")
        self.assertEqual(os.read(status_r, 64), b"acquired\n")
        os.close(status_r)

    def test_empty_witness_is_pending_not_durable(self):
        # Round 10 witness validation: a complete marker plus an
        # EMPTY .durable witness is pending, never durable — the
        # witness is read and validated, not merely stat'ed.
        # Pending refuses release without destruction or a
        # persisted revocation; a valid witness (withdrawal
        # retry) then deletes.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        state_dir = self.root / "pilot" / "state"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        witness.write_bytes(b"")
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "refused_revoked")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertTrue((session_dir / "derived").exists(),
                        "pending (empty-witness) marker destroyed copies")
        state = json.loads((state_dir / f"{SESSION_ID}.json").read_text())
        self.assertFalse(state["seats"]["car"]["revoked"],
                         "empty witness was persisted as a revocation")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")

    def test_fabricated_or_mismatched_witness_not_durable(self):
        # Round 10: a fabricated standalone witness (old-style
        # record with no marker binding), a witness whose
        # checksum was tampered with, and a well-formed witness
        # attesting a different marker record (different day)
        # are all pending at most — none proves the marker was
        # fsynced.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        fabricated = {"session_id": SESSION_ID, "role": "car", "day": 7,
                      "complete": True,
                      "checksum": ConsentFixture._marker_checksum(
                          SESSION_ID, "car", 7)}
        _write_json(witness, fabricated)
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"),
                         "fabricated standalone witness classified durable")
        tampered = json.loads(ConsentFixture._witness_payload_bytes(
            SESSION_ID, "car", 0))
        tampered["checksum"] = "0" * 64
        _write_json(witness, tampered)
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"),
                         "wrong-checksum witness classified durable")
        witness.write_bytes(ConsentFixture._witness_payload_bytes(
            SESSION_ID, "car", 7))
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"),
                         "witness attesting a different marker record "
                         "classified durable")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        self.assertEqual(self.fx.release(SESSION_ID, "named-investigator",
                                         ["investigator-1"]), "refused_revoked")
        self.assertTrue((self.root / "pilot" / SESSION_ID / "derived").exists())

    def test_witness_alone_valid_record_is_durable(self):
        # Round 10: a validated witness alone (marker file
        # deleted afterwards) is durable — the witness carries
        # the full record and its checksum binds the marker
        # content it attests, so marker deletion cannot
        # un-revoke the seat.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        state_dir = self.root / "pilot" / "state"
        (state_dir / f"{SESSION_ID}.revoked-car").unlink()
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "durable")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertTrue(fresh.records[SESSION_ID]["seats"]["car"]["revoked"])
        self.assertEqual(fresh.release(SESSION_ID, "named-investigator",
                                       ["investigator-1"]), "refused_revoked")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")

    def test_marker_landing_before_release_confirmation_voids(self):
        # Round 10 release ordering: marker+witness land after
        # the release's unconfirmed persist, during its snapshot
        # recheck. The final revocation re-read immediately
        # before the confirmation persist must catch it: the
        # release is voided and never qualifies for recipient
        # notifications — withdrawal records preemption.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        real_snapshot_current = ConsentFixture._copies_snapshot_current
        injected = []

        def landing_snapshot(self_, sid, token):
            result = real_snapshot_current(self_, sid, token)
            if not injected and json.loads(state_path.read_text())["releases"]:
                injected.append(True)
                withdrawer._record_revocation_marker(sid, "car")
            return result

        with mock.patch.object(ConsentFixture, "_copies_snapshot_current",
                               landing_snapshot):
            result = self.fx.release(SESSION_ID, "named-investigator",
                                     ["investigator-1"])
        self.assertTrue(injected)
        self.assertEqual(result, "refused_revoked")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        receipt = self.fx.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "release_preempted_by_revocation"),
                      methods)
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)

    def test_witness_after_release_confirmation_release_stands(self):
        # Round 10 commit-point semantics: the witness lands
        # after the confirmation persist. The release committed
        # strictly before withdrawal's flock-held durability
        # publication, so it stands; withdrawal notifies the
        # recipient of the committed release.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        real_persist = ConsentFixture._persist
        injected = []

        def confirming_persist(self_, sid):
            result = real_persist(self_, sid)
            releases = json.loads(state_path.read_text())["releases"]
            if not injected and releases and releases[0]["confirmed"]:
                injected.append(True)
                withdrawer._record_revocation_marker(sid, "car")
            return result

        with mock.patch.object(ConsentFixture, "_persist", confirming_persist):
            result = self.fx.release(SESSION_ID, "named-investigator",
                                     ["investigator-1"])
        self.assertTrue(injected)
        self.assertEqual(result, "released")
        receipt = self.fx.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "operator_notification_recorded"),
                      methods)
        self.assertTrue(receipt["released_copies_not_recalled"])

    def test_release_seq_allocation_no_reuse_after_crash(self):
        # Round 10: the sequence counter is persisted before the
        # number is used. A crash at the entry persist burns the
        # allocated sequence; the next release gets the following
        # number, never a reuse of the published one.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        real_persist = ConsentFixture._persist
        calls = []

        def crashing_persist(self_, sid):
            calls.append(True)
            if len(calls) == 2:  # entry persist (1st = allocation)
                raise KeyboardInterrupt("simulated crash at entry persist")
            return real_persist(self_, sid)

        with mock.patch.object(ConsentFixture, "_persist", crashing_persist):
            with self.assertRaises(KeyboardInterrupt):
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"])
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        self.assertEqual(json.loads(state_path.read_text())["seq"], 1,
                         "allocation was not durable before use")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(
            [e["seq"] for e in fresh.inventory[SESSION_ID]["voided_releases"]],
            [1])
        self.assertEqual(fresh.release(SESSION_ID, "named-investigator",
                                       ["investigator-1"]), "released")
        releases = json.loads(state_path.read_text())["releases"]
        self.assertEqual([e["seq"] for e in releases], [2],
                         "published sequence was reused after crash")

    def test_copy_swap_after_release_confirmation_voids(self):
        # Round 10 copy binding: a writer bypassing the advisory
        # flock swaps a canonical copy after the confirmation
        # persist. The post-confirmation snapshot re-verification
        # voids the release before it is reported — the swapped
        # bytes never qualify for recipient notifications.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        real_persist = ConsentFixture._persist
        swapped = []

        def swapping_persist(self_, sid):
            result = real_persist(self_, sid)
            releases = json.loads(state_path.read_text())["releases"]
            if not swapped and releases and releases[0]["confirmed"]:
                swapped.append(True)
                plan = session_dir / "derived" / "plan.json"
                plan.write_bytes(plan.read_bytes() + b" ")
            return result

        with mock.patch.object(ConsentFixture, "_persist", swapping_persist):
            result = self.fx.release(SESSION_ID, "named-investigator",
                                     ["investigator-1"])
        self.assertTrue(swapped)
        self.assertEqual(result, "refused_incomplete_derived_export")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        self.assertEqual(fresh.records[SESSION_ID]["recipients"], [])
        receipt = self.fx.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)

    def test_binding_kill_after_persist_mismatch_restores_prior_binding(self):
        # Round 10 recovery: binding application is killed after
        # its persist and a copy is then mismatched. Recovery
        # must restore the superseded copies AND the journal's
        # recorded prior binding (persisted) before unlinking
        # the journal — not restore copies under the stale
        # persisted scope-two binding.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        prior_binding = json.loads(state_path.read_text())["binding"]
        self.consent_both_b("scope-two")
        real_persist = ConsentFixture._persist
        killed = []

        def kill_persist(self_, sid):
            result = real_persist(self_, sid)
            binding = json.loads(state_path.read_text())["binding"]
            if not killed and binding and binding["scope"] == "scope-two":
                killed.append(True)
                plan = session_dir / "derived" / "plan.json"
                plan.write_bytes(plan.read_bytes() + b" ")
                raise KeyboardInterrupt("simulated kill after binding persist")
            return result

        with mock.patch.object(ConsentFixture, "_persist", kill_persist):
            with self.assertRaises(KeyboardInterrupt):
                self.fx.build_derived(SESSION_ID, "scope-two",
                                      real_handoff_builder())
        self.assertTrue(killed)
        self.assertTrue((session_dir / "derived.publish.json").exists())
        self.consent_both_b("scope-one")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.release(SESSION_ID, "scope-one",
                                       ["investigator-1"]), "released")
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding,
                         "recovery restored copies under a stale binding")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"])
        self.assertEqual(ConsentFixture._artifact_files(
            self.root / "pilot" / "backups" / SESSION_ID / "derived"),
            prior_binding["digests"])
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def test_undo_crash_at_journal_unlink_binding_already_repaired(self):
        # Round 10 undo ordering: durable-marker undo persists
        # the repaired binding BEFORE unlinking the journal. A
        # crash at the unlink leaves the binding already
        # repaired (never stale) with the journal still present
        # for the next recovery to finish.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        prior_binding = json.loads(state_path.read_text())["binding"]
        self.consent_both_b("scope-two")
        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               lambda self_, sid: False):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue((session_dir / "derived.publish.json").exists())
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        fresh = ConsentFixture(self.root / "pilot")
        with mock.patch.object(ConsentFixture, "_unlink_journal",
                               side_effect=OSError("simulated crash at unlink")):
            with self.assertRaises(OSError):
                fresh.release(SESSION_ID, "scope-two", ["investigator-1"])
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding,
                         "crash at journal unlink stranded a stale binding")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"])
        self.assertTrue((session_dir / "derived.publish.json").exists(),
                        "journal vanished before the binding repair")
        # Next recovery finishes the undo (round 11 replay): the
        # restored copies and the persisted prior binding are
        # PRESERVED — replay must not delete the restored copies
        # or clear the binding the first undo persisted — and
        # only the journal unlink completes.
        self.assertEqual(fresh.release(SESSION_ID, "scope-two",
                                       ["investigator-1"]), "refused_revoked")
        self.assertFalse((session_dir / "derived.publish.json").exists())
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding,
                         "undo replay cleared the repaired binding")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"],
                         "undo replay deleted the restored copy")
        self.assertEqual(ConsentFixture._artifact_files(
            self.root / "pilot" / "backups" / SESSION_ID / "derived"),
            prior_binding["digests"],
            "undo replay deleted the restored backup")

    def _fork_in_flock_window(self, mode):
        # Round 11 fork-in-window harness: the child forks a
        # grandchild from inside fcntl.flock during lock
        # acquisition (after os.open, before registration
        # transfers), then dies holding the flock. The
        # grandchild must acquire its own flock: its inherited
        # duplicate was registered in-flight before flock, so
        # the fork reset closed it instead of stranding an
        # untracked locked duplicate.
        self.complete_trial()
        ready_r, ready_w = os.pipe()
        locked_r, locked_w = os.pipe()
        status_r, status_w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                fx2 = ConsentFixture(self.root / "pilot") \
                    if mode == "preload" else None
                real_flock = fcntl.flock
                owner_pid = os.getpid()
                state = {"forked": False}

                def forking_flock(fd, operation):
                    if not state["forked"] and operation & fcntl.LOCK_EX:
                        state["forked"] = True
                        grandchild = os.fork()
                        if grandchild == 0:
                            try:
                                os.close(ready_r)
                                os.close(locked_w)
                                os.close(status_r)
                                os.write(ready_w, b"ready\n")
                                os.read(locked_r, 7)
                                if mode == "build":
                                    with self.fx._build_locked():
                                        os.write(status_w, b"acquired\n")
                                elif mode == "preload":
                                    with fx2._locked():
                                        os.write(status_w, b"acquired\n")
                                else:
                                    with self.fx._locked():
                                        os.write(status_w, b"acquired\n")
                            finally:
                                os._exit(0)
                        os.close(ready_w)
                        os.close(locked_r)
                        os.close(status_w)
                        os.close(status_r)
                    result = real_flock(fd, operation)
                    if (mode == "preload" and state["forked"]
                            and os.getpid() == owner_pid):
                        # Die holding the preload flock, before the
                        # unlock/close: the grandchild's duplicate
                        # must not keep the lock alive.
                        os.read(ready_r, 6)
                        os.write(locked_w, b"locked\n")
                        os._exit(0)
                    return result

                with mock.patch.object(fcntl, "flock", forking_flock):
                    if mode == "build":
                        with self.fx._build_locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the build flock
                    elif mode == "preload":
                        fx2._preload()
                        os._exit(1)  # preload returned: window missed
                    else:
                        with self.fx._locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the consent flock
            finally:
                os._exit(1)
        for fd in (ready_r, ready_w, locked_r, locked_w, status_w):
            os.close(fd)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        ready, _, _ = select.select([status_r], [], [], 15)
        self.assertTrue(
            ready,
            f"grandchild blocked on an untracked flock duplicate "
            f"forked inside the {mode} acquisition window")
        self.assertEqual(os.read(status_r, 64), b"acquired\n")
        os.close(status_r)

    def test_fork_inside_consent_acquisition_window(self):
        self._fork_in_flock_window("consent")

    def test_fork_inside_build_acquisition_window(self):
        self._fork_in_flock_window("build")

    def test_fork_inside_preload_window(self):
        self._fork_in_flock_window("preload")

    def test_repeat_withdrawal_retry_preserves_durable_evidence(self):
        # Round 11 crash monotonicity: a cooperating retry on a
        # later day must not truncate the marker and downgrade
        # durable evidence to pending in the window before the
        # witness rewrite. Durable evidence is preserved
        # untouched; a crash injected at the witness step
        # leaves the original marker+witness intact.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        marker_bytes = marker.read_bytes()
        witness_bytes = witness.read_bytes()
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        withdrawer.day = 5  # retry on a different day
        with mock.patch.object(ConsentFixture, "_witness_payload_bytes",
                               side_effect=RuntimeError("crash before witness rewrite")):
            try:
                withdrawer._record_revocation_marker(SESSION_ID, "car")
            except RuntimeError:
                pass
        self.assertEqual(marker.read_bytes(), marker_bytes,
                         "retry truncated durable marker evidence")
        self.assertEqual(witness.read_bytes(), witness_bytes)
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"),
                        "retry downgraded durable evidence to pending")
        self.assertEqual(self.fx._read_marker_record(SESSION_ID, "car")["day"], 0)

    def test_marker_retry_repairs_torn_marker_preserving_witness_day(self):
        # Round 11: with a validated witness and a torn marker
        # (pending), a retry rewrites the marker for the
        # WITNESS's day, restoring durability monotonically
        # instead of stamping a new day that mismatches.
        self.complete_trial()
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        marker.write_bytes(b"{torn")
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        withdrawer.day = 3
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._read_marker_record(SESSION_ID, "car")["day"], 0)

    def test_marker_retry_preserves_complete_marker_day(self):
        # Round 11: complete marker + empty witness (pending);
        # a later-day retry fsyncs the marker in place and
        # writes the witness for the marker's original day.
        self.complete_trial()
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        marker_bytes = marker.read_bytes()
        witness.write_bytes(b"")
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"))
        withdrawer.day = 4
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        self.assertEqual(marker.read_bytes(), marker_bytes)
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._read_witness_record(
            SESSION_ID, "car", witness)["day"], 0)

    def test_kill_after_swap_detection_before_void_persist(self):
        # Round 11 post-confirmation void crash recovery: the
        # releaser detects the swap, then dies before the void
        # replacement persists. The on-disk entry stays
        # confirmed-but-unfinalized, so the next load voids it
        # and withdrawal records preemption — never a
        # committed-release notification.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        real_persist = ConsentFixture._persist
        swapped = []

        def swapping_persist(self_, sid):
            result = real_persist(self_, sid)
            releases = json.loads(state_path.read_text())["releases"]
            if not swapped and releases and releases[0]["confirmed"]:
                swapped.append(True)
                plan = session_dir / "derived" / "plan.json"
                plan.write_bytes(plan.read_bytes() + b" ")
            return result

        with mock.patch.object(ConsentFixture, "_persist", swapping_persist), \
                mock.patch.object(ConsentFixture, "_void_release",
                                  side_effect=KeyboardInterrupt(
                                      "killed after detection, before void persist")):
            with self.assertRaises(KeyboardInterrupt):
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"])
        self.assertTrue(swapped)
        on_disk = json.loads(state_path.read_text())["releases"]
        self.assertTrue(on_disk[0]["confirmed"])
        self.assertFalse(on_disk[0]["finalized"])
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        self.assertEqual(len(fresh.inventory[SESSION_ID]["voided_releases"]), 1)
        receipt = fresh.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "release_preempted_by_revocation"),
                      methods)
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)

    def test_kill_after_confirmation_before_finalize_voids_on_load(self):
        # Round 11: a releaser killed after the confirmation
        # persist but before finalization never returned
        # "released"; the next load voids the unfinalized entry
        # even though the copies are intact.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        real_persist = ConsentFixture._persist
        killed = []

        def killing_persist(self_, sid):
            result = real_persist(self_, sid)
            releases = json.loads(state_path.read_text())["releases"]
            if not killed and releases and releases[0]["confirmed"]:
                killed.append(True)
                raise KeyboardInterrupt("killed after confirmation persist")
            return result

        with mock.patch.object(ConsentFixture, "_persist", killing_persist):
            with self.assertRaises(KeyboardInterrupt):
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"])
        self.assertTrue(killed)
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"])
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        receipt = fresh.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "release_preempted_by_revocation"),
                      methods)
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)

    def test_undo_replay_after_mid_restore_kill_completes(self):
        # Round 11 undo replay: a kill after the first copy
        # restore (derived renamed, backup not yet) replays
        # into an undo that treats the restored copy as
        # restored (undo_started durable + verified), restores
        # the second copy, and persists the prior binding.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        backup_dir = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        prior_binding = json.loads(state_path.read_text())["binding"]
        self.consent_both_b("scope-two")
        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               lambda self_, sid: False):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        fresh = ConsentFixture(self.root / "pilot")
        real_rename = ConsentFixture._rename_checked
        renames = []

        def killing_rename(self_, source, target):
            result = real_rename(self_, source, target)
            renames.append((str(source), str(target)))
            if len(renames) == 1:
                raise KeyboardInterrupt("killed mid-undo-restore")
            return result

        with mock.patch.object(ConsentFixture, "_rename_checked",
                               killing_rename):
            with self.assertRaises(KeyboardInterrupt):
                fresh.release(SESSION_ID, "scope-two", ["investigator-1"])
        self.assertTrue((session_dir / "derived.publish.json").exists())
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"],
                         "first undo attempt did not restore the derived copy")
        # Replay completes the undo without destroying the
        # already-restored copy.
        self.assertEqual(fresh.release(SESSION_ID, "scope-two",
                                       ["investigator-1"]), "refused_revoked")
        self.assertEqual(json.loads(state_path.read_text())["binding"],
                         prior_binding)
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"])
        self.assertEqual(ConsentFixture._artifact_files(backup_dir),
                         prior_binding["digests"])
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def test_mismatch_rollback_verifies_restored_copies_before_binding(self):
        # Round 11 recovery integrity: mismatch rollback must
        # verify the restored copies and the anchored trace
        # before persisting the prior binding. With the
        # superseded copy itself tampered, recovery removes
        # the copies and clears the binding instead of
        # persisting a shape-valid binding over bad bytes.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        backup_dir = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        self.consent_both_b("scope-two")
        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               lambda self_, sid: False):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertTrue((session_dir / "derived.publish.json").exists())
        # Mismatch the committed copies (journal no longer
        # matches) and tamper the superseded copy rollback
        # would restore.
        plan = session_dir / "derived" / "plan.json"
        plan.write_bytes(plan.read_bytes() + b" ")
        old_plan = session_dir / "derived.old" / "plan.json"
        old_plan.write_bytes(old_plan.read_bytes() + b" ")
        self.consent_both_b("scope-one")
        fresh = ConsentFixture(self.root / "pilot")
        self.assertEqual(fresh.release(SESSION_ID, "scope-one",
                                       ["investigator-1"]),
                         "refused_no_derived_export")
        self.assertIsNone(json.loads(state_path.read_text())["binding"],
                          "rollback persisted an unverified prior binding")
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse(backup_dir.exists())
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def _fork_in_open_window(self, mode):
        # Round 12 fork-in-open-window harness: the child forks
        # a grandchild from inside os.open, after the kernel
        # opens the lock fd but before Python registers it,
        # then dies holding the flock. The pending-open record
        # taken before os.open lets the grandchild's fork reset
        # sweep the untracked duplicate by inode, so the
        # grandchild acquires its own flock instead of blocking
        # on the duplicate it inherited.
        self.complete_trial()
        lock_dir = (self.root / "pilot" / ".pilot-build.lock.d"
                    if mode == "build" else self.root / "pilot")
        ready_r, ready_w = os.pipe()
        locked_r, locked_w = os.pipe()
        status_r, status_w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                fx2 = ConsentFixture(self.root / "pilot") \
                    if mode == "preload" else None
                real_open = os.open
                state = {"forked": False}

                def forking_open(path, flags, *args, **kwargs):
                    fd = real_open(path, flags, *args, **kwargs)
                    if (not state["forked"] and flags & os.O_DIRECTORY
                            and Path(path) == lock_dir):
                        state["forked"] = True
                        grandchild = os.fork()
                        if grandchild == 0:
                            try:
                                os.close(ready_r)
                                os.close(locked_w)
                                os.close(status_r)
                                os.write(ready_w, b"ready\n")
                                os.read(locked_r, 7)
                                if mode == "build":
                                    with self.fx._build_locked():
                                        os.write(status_w, b"acquired\n")
                                elif mode == "preload":
                                    with fx2._locked():
                                        os.write(status_w, b"acquired\n")
                                else:
                                    with self.fx._locked():
                                        os.write(status_w, b"acquired\n")
                            finally:
                                os._exit(0)
                        os.close(ready_w)
                        os.close(locked_r)
                        os.close(status_w)
                        os.close(status_r)
                    return fd

                owner_pid = os.getpid()
                real_load_all = ConsentFixture._load_all

                def dying_load(self_):
                    if os.getpid() != owner_pid:
                        # The grandchild inherits this patch; its
                        # own _locked() load must run for real.
                        return real_load_all(self_)
                    os.read(ready_r, 6)
                    os.write(locked_w, b"locked\n")
                    os._exit(0)  # die holding the preload flock

                with mock.patch.object(os, "open", forking_open):
                    if mode == "build":
                        with self.fx._build_locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the build flock
                    elif mode == "preload":
                        with mock.patch.object(ConsentFixture, "_load_all",
                                               dying_load):
                            fx2._preload()
                        os._exit(1)  # preload returned: window missed
                    else:
                        with self.fx._locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the consent flock
            finally:
                os._exit(1)
        for fd in (ready_r, ready_w, locked_r, locked_w, status_w):
            os.close(fd)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        ready, _, _ = select.select([status_r], [], [], 15)
        self.assertTrue(
            ready,
            f"grandchild blocked on an untracked flock duplicate "
            f"forked between open and registration ({mode})")
        self.assertEqual(os.read(status_r, 64), b"acquired\n")
        os.close(status_r)

    def test_fork_between_open_and_registration_consent(self):
        self._fork_in_open_window("consent")

    def test_fork_between_open_and_registration_build(self):
        self._fork_in_open_window("build")

    def test_fork_between_open_and_registration_preload(self):
        self._fork_in_open_window("preload")

    def _fork_in_open_window_fd0(self, mode):
        # Round 13 fork-with-low-fd harness: like
        # _fork_in_open_window, but the owner closes stdin
        # first so the lock open returns fd 0. The
        # grandchild's pending sweep must close the matching
        # duplicate at descriptor 0 (not skip 0-2), or its
        # acquisition stays blocked after the owner dies
        # holding the lock. Modes: consent, build, preload,
        # withdrawal (the revocation flock).
        self.complete_trial()
        if mode == "build":
            lock_dir = self.root / "pilot" / ".pilot-build.lock.d"
        elif mode == "withdrawal":
            lock_dir = self.root / "pilot" / "state"
        else:
            lock_dir = self.root / "pilot"
        ready_r, ready_w = os.pipe()
        locked_r, locked_w = os.pipe()
        status_r, status_w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                fx2 = ConsentFixture(self.root / "pilot") \
                    if mode == "preload" else None
                # Stdin closed: the next lock open returns
                # fd 0, the case the round-12 sweep skipped.
                os.close(0)
                real_open = os.open
                state = {"forked": False}

                def forking_open(path, flags, *args, **kwargs):
                    fd = real_open(path, flags, *args, **kwargs)
                    if (not state["forked"] and flags & os.O_DIRECTORY
                            and Path(path) == lock_dir):
                        if fd != 0:
                            os._exit(3)  # fd-0 window not reached
                        state["forked"] = True
                        grandchild = os.fork()
                        if grandchild == 0:
                            try:
                                os.close(ready_r)
                                os.close(locked_w)
                                os.close(status_r)
                                os.write(ready_w, b"ready\n")
                                os.read(locked_r, 7)
                                if mode == "build":
                                    with self.fx._build_locked():
                                        os.write(status_w, b"acquired\n")
                                elif mode == "withdrawal":
                                    with self.fx._revocation_locked():
                                        os.write(status_w, b"acquired\n")
                                elif mode == "preload":
                                    with fx2._locked():
                                        os.write(status_w, b"acquired\n")
                                else:
                                    with self.fx._locked():
                                        os.write(status_w, b"acquired\n")
                            finally:
                                os._exit(0)
                        os.close(ready_w)
                        os.close(locked_r)
                        os.close(status_w)
                        os.close(status_r)
                    return fd

                owner_pid = os.getpid()
                real_load_all = ConsentFixture._load_all

                def dying_load(self_):
                    if os.getpid() != owner_pid:
                        return real_load_all(self_)
                    os.read(ready_r, 6)
                    os.write(locked_w, b"locked\n")
                    os._exit(0)  # die holding the preload flock

                with mock.patch.object(os, "open", forking_open):
                    if mode == "build":
                        with self.fx._build_locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the build flock
                    elif mode == "withdrawal":
                        with self.fx._revocation_locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the revocation flock
                    elif mode == "preload":
                        with mock.patch.object(ConsentFixture, "_load_all",
                                               dying_load):
                            fx2._preload()
                        os._exit(1)  # preload returned: window missed
                    else:
                        with self.fx._locked():
                            os.read(ready_r, 6)
                            os.write(locked_w, b"locked\n")
                            os._exit(0)  # die holding the consent flock
            finally:
                os._exit(1)
        for fd in (ready_r, ready_w, locked_r, locked_w, status_w):
            os.close(fd)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0,
                         f"fd-0 fork owner failed ({mode})")
        ready, _, _ = select.select([status_r], [], [], 15)
        self.assertTrue(
            ready,
            f"grandchild blocked on the fd-0 flock duplicate "
            f"forked between open and registration ({mode})")
        self.assertEqual(os.read(status_r, 64), b"acquired\n")
        os.close(status_r)

    def test_fork_fd0_between_open_and_registration_consent(self):
        self._fork_in_open_window_fd0("consent")

    def test_fork_fd0_between_open_and_registration_build(self):
        self._fork_in_open_window_fd0("build")

    def test_fork_fd0_between_open_and_registration_preload(self):
        self._fork_in_open_window_fd0("preload")

    def test_fork_fd0_between_open_and_registration_withdrawal(self):
        self._fork_in_open_window_fd0("withdrawal")

    def test_overlapping_withdrawal_retry_revalidates_under_flock(self):
        # Round 12: overlapping cooperating retries serialize
        # under the revocation flock. Writer A pauses at its
        # marker truncation; writer B must block on the flock
        # instead of completing durable evidence A would then
        # truncate on a stale decision. After A completes, B
        # re-validates durable evidence and truncates nothing.
        self.complete_trial()
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")  # torn pending evidence
        writer_a = ConsentFixture(self.root / "pilot")
        writer_a.day = 1
        writer_b = ConsentFixture(self.root / "pilot")
        writer_b.day = 2
        real_open = os.open
        paused = threading.Event()
        release = threading.Event()
        trunc_opens = []
        a_ident = {}
        errors = {}

        def pausing_open(path, flags, *args, **kwargs):
            if Path(path) == marker and flags & os.O_TRUNC:
                trunc_opens.append(threading.get_ident())
                if threading.get_ident() == a_ident.get("id") \
                        and not paused.is_set():
                    paused.set()
                    release.wait(10)
            return real_open(path, flags, *args, **kwargs)

        def run_a():
            a_ident["id"] = threading.get_ident()
            try:
                writer_a._record_revocation_marker(SESSION_ID, "car")
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors["a"] = exc

        def run_b():
            try:
                writer_b._record_revocation_marker(SESSION_ID, "car")
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors["b"] = exc

        with mock.patch.object(os, "open", pausing_open):
            thread_a = threading.Thread(target=run_a)
            thread_a.start()
            self.assertTrue(paused.wait(10), "writer A never reached truncation")
            thread_b = threading.Thread(target=run_b)
            thread_b.start()
            thread_b.join(0.5)
            self.assertTrue(
                thread_b.is_alive(),
                "overlapping retry did not serialize under the flock")
            self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
            release.set()
            thread_a.join(10)
            thread_b.join(10)
        self.assertFalse(thread_a.is_alive())
        self.assertFalse(thread_b.is_alive())
        self.assertEqual(errors, {})
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._read_marker_record(SESSION_ID, "car")["day"], 1,
                         "second writer overwrote the first writer's day")
        self.assertEqual(len(trunc_opens), 1,
                         "second writer truncated durable evidence")

    def test_overlapping_withdrawal_stop_after_truncation_no_downgrade(self):
        # Round 12: writer A stops immediately after truncating
        # a torn marker; writer B, serialized behind the flock,
        # then completes the evidence. The evidence ends
        # durable and never passes through a durable->pending
        # downgrade (B had not completed before A's truncation).
        self.complete_trial()
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")
        writer_a = ConsentFixture(self.root / "pilot")
        writer_a.day = 1
        writer_b = ConsentFixture(self.root / "pilot")
        writer_b.day = 2
        real_open = os.open
        paused = threading.Event()
        release = threading.Event()
        a_ident = {}
        errors = {}

        def stopping_open(path, flags, *args, **kwargs):
            if (Path(path) == marker and flags & os.O_TRUNC
                    and threading.get_ident() == a_ident.get("id")
                    and not paused.is_set()):
                paused.set()
                release.wait(10)
                os.close(real_open(path, flags, *args, **kwargs))
                raise RuntimeError("stop after truncation")
            return real_open(path, flags, *args, **kwargs)

        def run_a():
            a_ident["id"] = threading.get_ident()
            try:
                writer_a._record_revocation_marker(SESSION_ID, "car")
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors["a"] = exc

        def run_b():
            try:
                writer_b._record_revocation_marker(SESSION_ID, "car")
            except BaseException as exc:  # noqa: BLE001 - reported below
                errors["b"] = exc

        with mock.patch.object(os, "open", stopping_open):
            thread_a = threading.Thread(target=run_a)
            thread_a.start()
            self.assertTrue(paused.wait(10), "writer A never reached truncation")
            thread_b = threading.Thread(target=run_b)
            thread_b.start()
            thread_b.join(0.5)
            self.assertTrue(thread_b.is_alive(),
                            "overlapping retry did not serialize under the flock")
            release.set()
            thread_a.join(10)
            thread_b.join(10)
        self.assertFalse(thread_a.is_alive())
        self.assertFalse(thread_b.is_alive())
        self.assertIsInstance(errors.get("a"), RuntimeError)
        self.assertNotIn("b", errors)
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"),
                        "stop after truncation left evidence downgraded")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "durable")

    def test_witness_fsync_failure_stays_pending_until_resync(self):
        # Round 12: a complete witness whose file fsync failed
        # is pending, never durable — sync success is tracked
        # explicitly by the receipt, which is written only
        # after the witness sync succeeds. The retry re-syncs
        # (and fails closed while fsync keeps failing) instead
        # of skipping the sync and deleting copies.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_dir = self.root / "pilot" / "state"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        real_fsync = os.fsync

        def fail_witness_sync(fd):
            if os.readlink(f"/proc/self/fd/{fd}") == str(witness):
                raise OSError("injected witness file fsync failure")
            return real_fsync(fd)

        session_dir = self.root / "pilot" / SESSION_ID
        with mock.patch.object(os, "fsync", fail_witness_sync):
            with self.assertRaises(OSError):
                self.fx.withdraw(SESSION_ID, "car")
            self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"),
                             "witness with failed fsync classified durable")
            self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
            self.assertFalse(receipt.exists(),
                             "sync receipt written despite failed witness fsync")
            self.assertTrue((session_dir / "derived").exists())
            with self.assertRaises(OSError):
                self.fx.withdraw(SESSION_ID, "car")
            self.assertTrue((session_dir / "derived").exists(),
                            "retry deleted copies on an unsynced witness")
            self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertTrue(receipt.exists())

    def test_reentrant_retry_inside_commit_refused_no_downgrade(self):
        # Round 13: a same-thread nested retry arriving
        # between the outer writer's final validation and
        # its truncating open must not complete durable
        # evidence the outer truncation then tears. The
        # nested retry is refused inside the guarded commit
        # section; the outer writer is stopped immediately
        # after its truncation (forked child, no repair) and
        # the evidence is still pending — it never passed
        # through durable, so nothing was downgraded — and a
        # healthy retry then lands durability.
        self.complete_trial()
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")  # torn pending evidence
        outer = ConsentFixture(self.root / "pilot")
        outer.day = 1
        nested = ConsentFixture(self.root / "pilot")
        nested.day = 2
        status_r, status_w = os.pipe()
        child = os.fork()
        if child == 0:
            try:
                os.close(status_r)
                real_open = os.open
                state = {"intercepted": False}

                def reenter_before_truncate(path, flags, *args, **kwargs):
                    if (Path(path) == marker and flags & os.O_TRUNC
                            and not state["intercepted"]):
                        state["intercepted"] = True
                        try:
                            nested._record_revocation_marker(
                                SESSION_ID, "car")
                            os.write(status_w, b"completed\n")
                        except RuntimeError:
                            os.write(status_w, b"refused\n")
                        fd = real_open(path, flags, *args, **kwargs)
                        os.close(fd)
                        os._exit(0)  # stopped after truncation
                    return real_open(path, flags, *args, **kwargs)

                with mock.patch.object(os, "open", reenter_before_truncate):
                    outer._record_revocation_marker(SESSION_ID, "car")
            finally:
                os._exit(1)
        os.close(status_w)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        self.assertEqual(os.read(status_r, 64), b"refused\n",
                         "nested retry completed inside the commit section")
        os.close(status_r)
        self.assertEqual(marker.read_bytes(), b"")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending",
                         "stopped outer writer downgraded durable evidence")
        self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"))
        outer._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._read_marker_record(SESSION_ID, "car")["day"], 1)

    def test_reentrant_retry_before_commit_is_revalidated(self):
        # Round 13: a nested retry that completes BEFORE the
        # outer writer's commit section is caught by the
        # guarded re-validation: the outer writer adopts the
        # nested writer's day and truncates nothing, so the
        # durable evidence the nested retry landed survives
        # the outer writer untouched.
        self.complete_trial()
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"")
        outer = ConsentFixture(self.root / "pilot")
        outer.day = 1
        nested = ConsentFixture(self.root / "pilot")
        nested.day = 2
        real_open = os.open
        trunc_opens = []
        nested_truncs = []
        done = []

        def counting_open(path, flags, *args, **kwargs):
            if Path(path) == marker and flags & os.O_TRUNC:
                trunc_opens.append(True)
            return real_open(path, flags, *args, **kwargs)

        real_evidence_day = ConsentFixture._evidence_day

        def hooking_evidence_day(self_, sid, role):
            if not done:
                done.append(True)
                nested._record_revocation_marker(sid, role)
                nested_truncs.append(len(trunc_opens))
                self.assertTrue(
                    self.fx._role_revocation_durable(sid, role),
                    "nested retry did not land durable evidence")
            return real_evidence_day(self_, sid, role)

        with mock.patch.object(os, "open", counting_open), \
                mock.patch.object(ConsentFixture, "_evidence_day",
                                  hooking_evidence_day):
            outer._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(done, "nested retry never ran")
        self.assertEqual(len(trunc_opens), nested_truncs[0],
                         "outer writer truncated evidence after the "
                         "nested retry made it durable")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertEqual(self.fx._read_marker_record(SESSION_ID, "car")["day"], 2,
                         "outer writer overwrote the nested writer's day")

    def test_receipt_sync_failure_never_visible_to_readers(self):
        # Round 13: receipt bytes whose sync fails must not
        # authorize destructive recovery. The receipt is
        # renamed into place only after its content sync
        # succeeds, so a failed receipt sync leaves no
        # receipt at the receipt path: an independent reader
        # classifies the evidence pending, destroys nothing,
        # and only a healthy retry's renamed receipt makes
        # it durable.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        session_dir = self.root / "pilot" / SESSION_ID
        real_fsync = os.fsync

        def fail_receipt_sync(fd):
            if ".durable.synced" in os.readlink(f"/proc/self/fd/{fd}"):
                raise OSError("injected receipt sync failure")
            return real_fsync(fd)

        with mock.patch.object(os, "fsync", fail_receipt_sync):
            with self.assertRaises(OSError):
                self.fx.withdraw(SESSION_ID, "car")
            self.assertFalse(receipt.exists(),
                             "unsynced receipt became visible at its path")
            self.assertTrue(
                list(state_dir.glob(f".{receipt.name}.tmp-*")),
                "receipt temp missing; sync failure not exercised")
            self.assertFalse(self.fx._role_revocation_durable(SESSION_ID, "car"),
                             "receipt with failed sync classified durable")
            self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
            reader = ConsentFixture(self.root / "pilot")
            self.assertEqual(reader.release(SESSION_ID, "named-investigator",
                                            ["investigator-1"]),
                             "refused_revoked")
            self.assertTrue((session_dir / "derived").exists(),
                            "reader destroyed copies on an unsynced receipt")
            self.assertEqual(reader._revocation_state(SESSION_ID), "pending",
                             "reader classified unsynced receipt durable")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        self.assertTrue(receipt.exists())

    def test_receipt_dir_sync_failure_defers_destruction_until_confirmed(self):
        # Round 14: the receipt rename is visible before its
        # directory entry is durable. When the post-rename
        # directory sync fails, the writer must not unlink the
        # receipt (a reader may already have confirmed it), and
        # no destructive action may run on visibility alone:
        # durability is confirmed by the acting reader's own
        # syncs, so while syncs fail copies stay intact, and
        # only a healthy retry makes the evidence durable.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        session_dir = self.root / "pilot" / SESSION_ID
        real_fsync_dir = ConsentFixture._fsync_dir

        def fail_dir_sync(path):
            # Fail only the post-rename evidence directory
            # syncs: the marker/witness syncs before the
            # receipt exists must succeed so the rename is
            # reached, and unrelated state persists (direct
            # os.fsync) are not evidence syncs.
            if receipt.exists() and Path(path) == state_dir:
                raise OSError("injected directory sync failure")
            return real_fsync_dir(path)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(fail_dir_sync)):
            with self.assertRaises(OSError):
                self.fx.withdraw(SESSION_ID, "car")
            self.assertTrue(receipt.exists(),
                            "writer unlinked the renamed receipt on "
                            "directory sync failure")
            self.assertEqual(self.fx._revocation_state(SESSION_ID), "durable",
                             "renamed receipt not visible-durable")
            self.assertFalse(self.fx._revocation_durable(SESSION_ID),
                             "unconfirmed receipt authorized destruction")
            reader = ConsentFixture(self.root / "pilot")
            self.assertEqual(reader.release(SESSION_ID, "named-investigator",
                                            ["investigator-1"]),
                             "refused_revoked")
            self.assertTrue((session_dir / "derived").exists(),
                            "reader destroyed copies on unconfirmed receipt")
            self.assertTrue(receipt.exists(),
                            "receipt vanished during failed-sync window")
        self.assertEqual(self.fx.withdraw(SESSION_ID, "car")["status"],
                         "active_deleted")
        self.assertTrue(self.fx._revocation_durable(SESSION_ID))

    def test_nested_retry_survives_outer_dir_sync_failure(self):
        # Round 14: a same-thread retry arriving after the
        # outer writer's rename, inside its commit section, is
        # refused (round 13 guard, now covering the rename's
        # directory sync) instead of completing evidence the
        # outer writer could then undo; the outer writer's
        # directory-sync failure re-validates and retries its
        # sync rather than unlinking the receipt, so the
        # evidence ends durable, never downgraded to pending.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        real_fsync_dir = ConsentFixture._fsync_dir
        injected = {"done": False, "nested_error": None}

        def fail_once_after_nested(path):
            if receipt.exists() and not injected["done"]:
                injected["done"] = True
                try:
                    ConsentFixture(self.root / "pilot") \
                        ._record_revocation_marker(SESSION_ID, "car")
                except Exception as err:  # noqa: BLE001 - asserted below
                    injected["nested_error"] = err
                raise OSError("injected outer directory sync failure")
            return real_fsync_dir(path)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(fail_once_after_nested)):
            receipt_result = self.fx.withdraw(SESSION_ID, "car")
        self.assertTrue(injected["done"],
                        "outer directory sync failure not exercised")
        self.assertIsInstance(injected["nested_error"], RuntimeError,
                              "nested retry not refused inside commit")
        self.assertEqual(receipt_result["status"], "active_deleted")
        self.assertTrue(receipt.exists(),
                        "outer failure unlinked the receipt")
        self.assertTrue(self.fx._revocation_durable(SESSION_ID),
                        "evidence downgraded to pending")

    def test_sweep_fallback_covers_fd_1024_and_above(self):
        # Round 14: without /proc/self/fd, the pending-open
        # sweep fallback must probe descriptor numbers at 1024
        # and above (up to the RLIMIT_NOFILE hard limit), not
        # stop at 1023.
        lock_path = self.root / "sweep-fallback.lock"
        lock_path.write_bytes(b"")
        fd = os.open(lock_path, os.O_RDWR)
        high = 1024
        try:
            os.dup2(fd, high)
        except OSError:
            os.close(fd)
            self.skipTest("fd 1024 unavailable in this environment")
        key = _record_pending_lock_open(lock_path)
        try:
            with mock.patch.object(os, "listdir",
                                   side_effect=OSError("no /proc")):
                closed = set()
                _sweep_pending_lock_fds(closed)
            self.assertIn(high, closed,
                          "fallback sweep missed fd 1024")
            with self.assertRaises(OSError):
                os.fstat(high)
        finally:
            _clear_pending_lock_open(key)
            # The sweep closes every fd referencing the lock
            # inode, including the original; tolerate that.
            for candidate in (fd, high):
                try:
                    os.close(candidate)
                except OSError:
                    pass

    @unittest.skipUnless(hasattr(os, "fork"), "requires fork")
    def test_fork_inside_commit_guard_child_writes_fresh(self):
        # Round 14: a child forked while the parent is inside
        # the revocation commit guard must not inherit the
        # guard — its first fresh marker write succeeds
        # instead of raising as a reentrant writer.
        self.complete_trial()
        read_fd, write_fd = os.pipe()
        with _revocation_commit_guard():
            child = os.fork()
            if child == 0:
                os.close(read_fd)
                try:
                    self.fx._record_revocation_marker(SESSION_ID, "car")
                    message = b"ok"
                except Exception as err:  # noqa: BLE001 - reported to parent
                    message = f"{type(err).__name__}: {err}".encode()
                os.write(write_fd, message)
                os._exit(0)
            os.close(write_fd)
            ready, _, _ = select.select([read_fd], [], [], 15)
            self.assertTrue(ready, "forked child did not report")
            report = os.read(read_fd, 4096)
            os.close(read_fd)
            self.assertEqual(
                os.waitstatus_to_exitcode(os.waitpid(child, 0)[1]), 0)
        self.assertEqual(report, b"ok",
                         f"child inherited the commit guard: {report!r}")
        self.assertTrue(self.fx._revocation_durable(SESSION_ID))

    def test_two_seat_load_confirms_revocation_per_role(self):
        # Round 15: load derives each seat's revoked flag from
        # THAT seat's sync-confirmed evidence only. A session
        # whose car evidence confirms while its walker evidence
        # is visible-durable but unconfirmable (confirmation
        # syncs failing) must load car revoked and walker NOT
        # revoked (pending: gates refuse, nothing persisted as
        # a walker revocation), with confirmation consulted for
        # both roles — never a session-level ``any`` gate plus
        # a visibility-only per-seat marking.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        # Land validated evidence for both seats without the
        # flock-held publication (withdrawal killed after its
        # evidence landed, before its state replacement).
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.fx._record_revocation_marker(SESSION_ID, "walker")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        persisted = json.loads(state_path.read_text())
        self.assertFalse(persisted["seats"]["car"]["revoked"])
        self.assertFalse(persisted["seats"]["walker"]["revoked"])
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "walker"),
                        "walker evidence not visible-durable")
        real_fsync_held = ConsentFixture._fsync_held_evidence
        real_confirmed = ConsentFixture._role_revocation_durable_confirmed
        consulted = []

        def spy_confirmed(fixture, session_id, role):
            consulted.append(role)
            return real_confirmed(fixture, session_id, role)

        def fail_walker_sync(path, fd):
            # Round 17: confirmation fsyncs through held
            # descriptors; the injection seam moved with it.
            if "revoked-walker" in Path(path).name:
                raise OSError("injected walker evidence sync failure")
            return real_fsync_held(path, fd)

        with mock.patch.object(ConsentFixture, "_fsync_held_evidence",
                               staticmethod(fail_walker_sync)), \
                mock.patch.object(ConsentFixture,
                                  "_role_revocation_durable_confirmed",
                                  spy_confirmed):
            fresh = ConsentFixture(self.root / "pilot")
            seats = fresh.records[SESSION_ID]["seats"]
            self.assertTrue(seats["car"]["revoked"],
                            "confirmed car evidence did not load revoked")
            self.assertFalse(
                seats["walker"]["revoked"],
                "walker loaded revoked from visible-but-unconfirmed "
                "evidence")
            self.assertIn("car", consulted,
                          "load never consulted car confirmation")
            self.assertIn("walker", consulted,
                          "load never consulted walker confirmation")
            # Pending walker evidence still refuses gates, and a
            # persist under the failing syncs records no walker
            # revocation.
            self.assertEqual(fresh.release(SESSION_ID, "named-investigator",
                                           ["investigator-1"]),
                             "refused_revoked")
            fresh._persist_all()
            persisted = json.loads(state_path.read_text())
            self.assertFalse(
                persisted["seats"]["walker"]["revoked"],
                "unconfirmed walker revocation persisted on load")
        # Once the syncs heal, the same evidence confirms and
        # the seat loads revoked.
        healed = ConsentFixture(self.root / "pilot")
        self.assertTrue(healed.records[SESSION_ID]["seats"]["walker"]["revoked"],
                        "healed walker evidence did not load revoked")

    def _plant_pending_marker(self, session_id, role):
        """Land a complete withdrawal marker with no witness.

        The evidence is pending: every gate must refuse on it,
        but no reader may destroy anything or persist a
        revocation from it.
        """
        state_dir = self.root / "pilot" / "state"
        state_dir.mkdir(parents=True, exist_ok=True)
        marker = state_dir / f"{session_id}.revoked-{role}"
        payload = {"session_id": session_id, "role": role,
                   "day": self.fx.day, "complete": True,
                   "checksum": ConsentFixture._marker_checksum(
                       session_id, role, self.fx.day)}
        _write_json(marker, payload)
        return marker

    def test_pending_marker_refuses_trial_start(self):
        # Round 16 (Sol r15 defect 1): a pending withdrawal —
        # complete marker, no validated witness or receipt —
        # loads with both persisted revoked flags false (round
        # 15), but the start gate re-reads the evidence like
        # the export gate and refuses before any trial runs:
        # zero runner calls, no session data created, for a
        # pending marker on either seat.
        self.consent_both_a()
        self._plant_pending_marker(SESSION_ID, "car")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        self.assertFalse(
            any(self.fx.records[SESSION_ID]["seats"][role]["revoked"]
                for role in SEATS),
            "pending marker persisted as a revocation")
        calls = []

        def spy_runner(path):
            calls.append(path)
            Path(path).mkdir(parents=True, exist_ok=True)

        self.assertEqual(self.fx.start_trial(SESSION_ID, spy_runner),
                         "refused_revoked")
        self.assertEqual(calls, [], "pending car marker let the trial run")
        self.assertFalse(self.fx.records[SESSION_ID]["started"])
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "refused start created session data")
        other = "opg-pilot-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        self._plant_pending_marker(other, "walker")
        self.assertEqual(self.fx._revocation_state(other), "pending")
        calls.clear()
        self.assertEqual(self.fx.start_trial(other, spy_runner),
                         "refused_revoked")
        self.assertEqual(calls, [], "pending walker marker let the trial run")
        self.assertFalse(self.fx.records[other]["started"])

    def test_marker_landing_after_load_and_during_trial_refuses_start(self):
        # Round 16: the start gate consults the evidence at
        # start time, never load-time flags alone. A marker
        # landing after the session loaded (both flags still
        # false) refuses the start, and a marker landing while
        # the trial runs discards the recording instead of
        # completing the session.
        self.consent_both_a()
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(
            any(fresh.records[SESSION_ID]["seats"][role]["revoked"]
                for role in SEATS))
        self._plant_pending_marker(SESSION_ID, "walker")
        calls = []

        def spy_runner(path):
            calls.append(path)
            Path(path).mkdir(parents=True, exist_ok=True)

        self.assertEqual(fresh.start_trial(SESSION_ID, spy_runner),
                         "refused_revoked")
        self.assertEqual(calls, [], "post-load marker let the trial run")
        self.assertFalse(fresh.records[SESSION_ID]["started"])
        other = "opg-pilot-cccccccccccccccccccccccccccccccc"
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)

        def runner(path):
            self._plant_pending_marker(other, "car")
            return capture_inputs(path)

        self.assertEqual(self.fx.start_trial(other, runner),
                         "refused_revoked")
        self.assertTrue(self.fx.records[other]["started"])
        self.assertFalse(self.fx.records[other]["completed"],
                         "mid-trial withdrawal still completed the session")
        self.assertFalse(
            (self.root / "pilot" / other / "recording").exists(),
            "mid-trial withdrawal left a recording behind")
        self.assertEqual(self.fx.export_gate(other, "named-investigator"),
                         "refused_trial_not_completed")

    def test_evidence_replacement_after_sync_fails_confirmation(self):
        # Round 16 (Sol r15 defect 2): sync-confirmation binds
        # the identity of each inode it fsynced. Replacing any
        # evidence file byte-identically after its fsync (here
        # inside the directory sync, so content re-validation
        # still passes) must fail confirmation as pending,
        # while a fresh confirmation that syncs the
        # replacement inode and its directory entry succeeds.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        evidence = {
            "marker": state_dir / f"{SESSION_ID}.revoked-car",
            "witness": state_dir / f"{SESSION_ID}.revoked-car.durable",
            "receipt": state_dir / f"{SESSION_ID}.revoked-car.durable.synced",
        }
        real_fsync_dir = ConsentFixture._fsync_dir
        for name, target in evidence.items():
            def swap_after_dir_sync(path, target=target):
                real_fsync_dir(path)
                if Path(path) == state_dir and target.exists():
                    replacement = target.with_name(
                        target.name + ".replacement")
                    _write_private(replacement, target.read_bytes())
                    os.replace(replacement, target)

            with mock.patch.object(ConsentFixture, "_fsync_dir",
                                   staticmethod(swap_after_dir_sync)):
                self.assertFalse(
                    self.fx._role_revocation_durable_confirmed(
                        SESSION_ID, "car"),
                    f"byte-identical {name} replacement inherited "
                    "another inode's sync")
                self.assertFalse(
                    self.fx._revocation_durable(SESSION_ID),
                    f"replaced {name} authorized destruction")
            self.assertTrue(
                self.fx._role_revocation_durable_confirmed(
                    SESSION_ID, "car"),
                f"fresh sync of replacement {name} did not confirm")

    def test_receipt_replacement_after_dir_sync_defers_publish_undo(self):
        # Round 16 (Sol r15 defect 2, recovery path): committed-
        # publish recovery must not destructively undo on a
        # receipt replaced byte-identically after its directory
        # fsync. Recovery defers — publication and binding
        # stand, undo never runs — until a fresh confirmation
        # syncs the replacement receipt.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        digests = ConsentFixture._artifact_files(session_dir / "derived")
        # Publisher killed after the committed journal write,
        # before the journal unlink.
        journal = {"phase": "committed", "scope": "named-investigator",
                   "digests": digests,
                   "labels": ["baseline-a", "candidate-b"],
                   "trace_sha256":
                       self.fx.inventory[SESSION_ID]["derived_trace_sha256"],
                   "prior_binding": None,
                   "had_prior_derived": False, "had_prior_backup": False}
        self.fx._write_journal(SESSION_ID, journal)
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "durable")
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        real_fsync_dir = ConsentFixture._fsync_dir
        real_undo = ConsentFixture._undo_committed_publish
        undo_calls = []

        def counting_undo(fixture, session_id, journal_, prior):
            undo_calls.append(session_id)
            return real_undo(fixture, session_id, journal_, prior)

        def swap_receipt(path):
            real_fsync_dir(path)
            if Path(path) == state_dir and receipt.exists():
                replacement = receipt.with_name(receipt.name + ".replacement")
                _write_private(replacement, receipt.read_bytes())
                os.replace(replacement, receipt)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(swap_receipt)), \
                mock.patch.object(ConsentFixture, "_undo_committed_publish",
                                  counting_undo):
            self.assertEqual(
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"]),
                "refused_revoked")
            self.assertEqual(undo_calls, [],
                             "replaced receipt authorized destructive undo")
            self.assertEqual(
                ConsentFixture._artifact_files(session_dir / "derived"),
                digests, "deferred recovery destroyed the publication")
            self.assertEqual(
                self.fx.inventory[SESSION_ID]["derived_scope"],
                "named-investigator")
        # A fresh confirmation syncs the replacement receipt;
        # the next recovery undoes the preempted publish.
        with mock.patch.object(ConsentFixture, "_undo_committed_publish",
                               counting_undo):
            self.assertEqual(
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"]),
                "refused_revoked")
        self.assertEqual(len(undo_calls), 1,
                         "confirmed revocation did not undo the publish")
        self.assertFalse((session_dir / "derived").exists(),
                         "undo left the preempted publication in place")

    def test_marker_landing_during_start_setup_refuses_before_runner(self):
        # Round 17 (Sol r16 defect 1): a marker landing after
        # the start gate read but before the runner is invoked
        # — here inside the parent-directory mkdir — must
        # refuse at the runner-boundary gate: zero runner
        # calls and the session never marked started.
        self.consent_both_a()
        session_dir = self.root / "pilot" / SESSION_ID
        real_mkdir = Path.mkdir
        planted = []

        def mkdir_with_marker(path, *args, **kwargs):
            if Path(path) == session_dir and not planted:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "car")
            return real_mkdir(path, *args, **kwargs)

        calls = []

        def spy_runner(path):
            calls.append(path)
            return capture_inputs(path)

        with mock.patch.object(Path, "mkdir", mkdir_with_marker):
            self.assertEqual(self.fx.start_trial(SESSION_ID, spy_runner),
                             "refused_revoked")
        self.assertTrue(planted, "setup marker injection not exercised")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "pending")
        self.assertEqual(calls, [],
                         "marker landing during setup still ran the trial")
        self.assertFalse(self.fx.records[SESSION_ID]["started"],
                         "pre-runner refusal marked the session started")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self.assertFalse((session_dir / "recording").exists(),
                         "pre-runner refusal created a recording")

    def test_marker_landing_at_backup_copy_refuses_completion(self):
        # Round 17 (Sol r16 defect 2): a marker landing after
        # the post-runner check — here at raw backup-copy
        # entry — must refuse at the completion gate:
        # refused_revoked, completed stays false, and no
        # completion side effects survive (the uncommitted
        # capture and the backup copy this attempt made are
        # discarded, bindings cleared).
        self.consent_both_a()
        real_copytree = shutil.copytree
        planted = []

        def copytree_with_marker(src, dst, *args, **kwargs):
            if not planted:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "walker")
            return real_copytree(src, dst, *args, **kwargs)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(shutil, "copytree", copytree_with_marker):
            self.assertEqual(self.fx.start_trial(SESSION_ID, runner),
                             "refused_revoked")
        self.assertTrue(planted, "backup-entry marker injection not exercised")
        self.assertTrue(self.fx.records[SESSION_ID]["started"])
        self.assertFalse(self.fx.records[SESSION_ID]["completed"],
                         "marker at backup copy still completed the session")
        session_dir = self.root / "pilot" / SESSION_ID
        self.assertFalse((session_dir / "recording").exists(),
                         "aborted capture left its recording behind")
        self.assertFalse(
            (self.root / "pilot" / "backups" / SESSION_ID / "raw").exists(),
            "aborted capture left its attempt-made backup behind")
        inv = self.fx.inventory[SESSION_ID]
        self.assertIsNone(inv["capture_sources"])
        self.assertIsNone(inv["raw_active"])
        self.assertIsNone(inv["raw_backup"])
        self.assertIsNone(inv["trace_sha256"])
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_trial_not_completed")

    def test_abort_discard_scoped_to_current_attempt(self):
        # Round 17 (Sol r16 defect 3): the abort-discard
        # exception removes only the in-progress capture
        # created by the current start attempt. A completed
        # sibling session's recording and raw backup —
        # retained data under §5's pending-evidence deletion
        # ban — are untouched by another session's abort.
        self.complete_trial()
        sibling_recording = (self.root / "pilot" / SESSION_ID
                             / "recording" / "trace.jsonl")
        sibling_backup = (self.root / "pilot" / "backups" / SESSION_ID
                          / "raw" / "trace.jsonl")
        sibling_bytes = (sibling_recording.read_bytes(),
                         sibling_backup.read_bytes())
        other = "opg-pilot-dddddddddddddddddddddddddddddddd"
        self.fx.create_session(other)
        for role in SEATS:
            self.fx.record_consent_a(other, role, True)
        real_copytree = shutil.copytree
        planted = []

        def copytree_with_marker(src, dst, *args, **kwargs):
            # Marker lands at the other session's backup-copy
            # entry, so its abort must discard both the
            # recording tree and the backup copy that attempt
            # just made — and nothing of the sibling's.
            if Path(dst) == (self.root / "pilot" / "backups" / other
                             / "raw") and not planted:
                planted.append(True)
                self._plant_pending_marker(other, "car")
            return real_copytree(src, dst, *args, **kwargs)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(shutil, "copytree", copytree_with_marker):
            self.assertEqual(self.fx.start_trial(other, runner),
                             "refused_revoked")
        self.assertTrue(planted, "scope marker injection not exercised")
        self.assertFalse((self.root / "pilot" / other / "recording").exists(),
                         "aborted capture was not discarded")
        self.assertFalse(
            (self.root / "pilot" / "backups" / other / "raw").exists(),
            "abort left the attempt-made backup behind")
        self.assertEqual(sibling_recording.read_bytes(), sibling_bytes[0],
                         "abort discard touched a completed recording")
        self.assertEqual(sibling_backup.read_bytes(), sibling_bytes[1],
                         "abort discard touched a completed backup")
        self.assertTrue(self.fx.records[SESSION_ID]["completed"])
        self.consent_both_b()
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "export_allowed",
                         "sibling session damaged by another abort")

    def _assert_attempt_bindings_cleared(self, session_id=SESSION_ID):
        inv = self.fx.inventory[session_id]
        self.assertIsNone(inv["capture_sources"])
        self.assertEqual(inv["actors"], {})
        self.assertIsNone(inv["trace_sha256"])
        self.assertIsNone(inv["recording_id"])
        self.assertEqual(inv["forbidden_digests"], set())
        self.assertIsNone(inv["raw_active"])
        self.assertIsNone(inv["raw_backup"])

    def _plant_prior_backup(self, session_id=SESSION_ID):
        """A pre-existing raw backup tree with sentinel bytes."""
        backup = self.root / "pilot" / "backups" / session_id / "raw"
        backup.mkdir(parents=True)
        sentinel = backup / "trace.jsonl"
        sentinel.write_bytes(b"prior-backup-bytes")
        return backup, sentinel

    def test_preexisting_backup_with_marker_at_copy_refuses_completion(self):
        # Round 18 (Sol r17 defect 1): a pending marker
        # injected at backup-copy entry with a pre-existing
        # backup destination made the real copytree raise
        # FileExistsError before the completion gate ran —
        # the capture and five populated bindings survived.
        # The copy failure must route through the scoped
        # abort: refused_revoked, current capture removed,
        # bindings cleared, prior backup preserved.
        # Round 19: the attempt creates the destination
        # exclusively, so the marker now lands at the
        # exclusive-creation entry, where the pre-existing
        # destination refuses creation.
        self.consent_both_a()
        backup, sentinel = self._plant_prior_backup()
        prior_bytes = sentinel.read_bytes()
        real_mkdir = Path.mkdir
        planted = []

        def mkdir_with_marker(path_self, *args, **kwargs):
            if path_self == backup and not planted:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "car")
            return real_mkdir(path_self, *args, **kwargs)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(Path, "mkdir", mkdir_with_marker):
            self.assertEqual(self.fx.start_trial(SESSION_ID, runner),
                             "refused_revoked")
        self.assertTrue(planted, "copy-entry marker injection not exercised")
        self.assertTrue(self.fx.records[SESSION_ID]["started"])
        self.assertFalse(self.fx.records[SESSION_ID]["completed"],
                         "pre-existing backup bypassed the completion gate")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertEqual(sentinel.read_bytes(), prior_bytes,
                         "abort overwrote or removed the prior backup")
        self._assert_attempt_bindings_cleared()
        self.assertEqual(self.fx.export_gate(SESSION_ID, "named-investigator"),
                         "refused_trial_not_completed")

    def test_preexisting_backup_without_marker_fails_closed(self):
        # Round 18 (Sol r17 defect 1, no-evidence arm): with
        # no revocation evidence, a pre-existing backup
        # destination must fail closed — the copy failure
        # is reported, the session is not marked completed,
        # the prior backup is never overwritten, and the
        # attempt's bindings are cleared.
        self.consent_both_a()
        _backup, sentinel = self._plant_prior_backup()
        prior_bytes = sentinel.read_bytes()

        def runner(path):
            return capture_inputs(path)

        with self.assertRaises(FileExistsError):
            self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(self.fx.records[SESSION_ID]["started"])
        self.assertFalse(self.fx.records[SESSION_ID]["completed"],
                         "failed backup copy still completed the session")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "failed backup copy left its capture behind")
        self.assertEqual(sentinel.read_bytes(), prior_bytes,
                         "failed backup copy overwrote the prior backup")
        self._assert_attempt_bindings_cleared()

    def test_abort_cleanup_error_clears_bindings_and_reports(self):
        # Round 18 (Sol r17 defect 2): recording removal
        # succeeds, backup removal raises PermissionError.
        # Cleanup ran before the bindings were cleared and
        # the lock exit persisted state even on raise, so
        # raw pointers survived against a removed tree.
        # Bindings must clear in a finally-style path, the
        # failed removal must be reported, and persisted
        # state must stay consistent.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_copytree = shutil.copytree
        real_unlink = os.unlink
        planted = []
        refused = []

        def copytree_with_marker(src, dst, *args, **kwargs):
            if not planted:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "walker")
            return real_copytree(src, dst, *args, **kwargs)

        def unlink_refusing_backup(path, *args, **kwargs):
            # Round 20: backup removal deletes through a
            # rename quarantine, so the refusal lands on
            # the quarantined tree's deletion; the
            # canonical path is restored before the
            # failure is reported. Round 21: deletion is
            # entry-scoped, so the refusal lands on an
            # entry inside the quarantined tree. Round
            # 26: a verified entry is removed by a
            # nonrecursive unlink, so the refusal lands
            # on os.unlink (resolved through dir_fd when
            # the held parent descriptor is used).
            target = Path(path)
            dir_fd = kwargs.get("dir_fd")
            if dir_fd is not None and not target.is_absolute():
                target = Path(os.readlink(
                    f"/proc/self/fd/{dir_fd}")) / target
            if target == backup or any(
                    part.startswith(".opg-discard-")
                    for part in target.parts):
                refused.append(True)
                raise PermissionError("backup removal refused")
            return real_unlink(path, *args, **kwargs)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(shutil, "copytree", copytree_with_marker), \
                mock.patch.object(os, "unlink",
                                  unlink_refusing_backup):
            with self.assertRaises(OSError) as raised:
                self.fx.start_trial(SESSION_ID, runner)
        self.assertIn("tree restored at", str(raised.exception))
        self.assertTrue(planted, "copy-entry marker injection not exercised")
        self.assertTrue(refused, "backup removal refusal not exercised")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "recording removal did not run before the refusal")
        self.assertTrue(backup.exists(),
                        "refused backup removal was reported as removed")
        self._assert_attempt_bindings_cleared()
        persisted = json.loads(
            (self.root / "pilot" / "state" / f"{SESSION_ID}.json").read_text())
        self.assertFalse(persisted["completed"])
        self.assertFalse(persisted["raw_bound"],
                         "persisted state retained a raw pointer")
        self.assertIsNone(persisted["trace_sha256"])
        self.assertEqual(persisted["forbidden_digests"], [])
        reloaded = ConsentFixture(self.root / "pilot")
        self.assertFalse(reloaded.records[SESSION_ID]["completed"])
        self.assertIsNone(reloaded.inventory[SESSION_ID]["raw_active"])

    def test_source_scan_failure_preserves_other_writers_backup(self):
        # Round 19 (Sol r18 defect 1): another writer
        # creates the backup destination (sentinel bytes)
        # after the attempt's ownership check, and the copy
        # then fails in its source scan, before destination
        # creation. This attempt never created the backup,
        # so the sentinel must survive on both paths:
        # evidence present refuses as revoked, no evidence
        # raises the copy failure — neither discards the
        # other writer's backup.
        for with_marker in (False, True):
            session_id = ("opg-pilot-" + ("a" if with_marker else "b") * 32)
            self.fx.create_session(session_id)
            for role in SEATS:
                self.fx.record_consent_a(session_id, role, True)
            backup = self.root / "pilot" / "backups" / session_id / "raw"
            sentinel = backup / "trace.jsonl"
            real_mkdir = Path.mkdir
            planted = []

            def create_other_writers_backup():
                os.makedirs(backup, exist_ok=True)
                if not sentinel.exists():
                    sentinel.write_bytes(b"other-writer-bytes")
                if with_marker and not planted:
                    planted.append(True)
                    self._plant_pending_marker(session_id, "car")

            def mkdir_other_writer_wins(path_self, *args, **kwargs):
                if path_self == backup:
                    create_other_writers_backup()
                return real_mkdir(path_self, *args, **kwargs)

            def copytree_source_scan_fails(src, dst, *args, **kwargs):
                create_other_writers_backup()
                raise PermissionError("source scan refused")

            def runner(path):
                return capture_inputs(path)

            with mock.patch.object(Path, "mkdir",
                                   mkdir_other_writer_wins), \
                    mock.patch.object(shutil, "copytree",
                                      copytree_source_scan_fails):
                if with_marker:
                    self.assertEqual(
                        self.fx.start_trial(session_id, runner),
                        "refused_revoked")
                else:
                    with self.assertRaises((FileExistsError,
                                            PermissionError)):
                        self.fx.start_trial(session_id, runner)
            self.assertEqual(
                sentinel.read_bytes(), b"other-writer-bytes",
                "source-scan failure discarded another "
                "writer's backup")
            self.assertFalse(
                (self.root / "pilot" / session_id / "recording").exists(),
                "aborted capture left its recording behind")
            self.assertFalse(self.fx.records[session_id]["completed"])
            self._assert_attempt_bindings_cleared(session_id)

    def test_replaced_backup_destination_preserved_on_copy_failure(self):
        # Round 19 (Sol r18 defect 1, substitution arm):
        # the destination this attempt created is removed
        # and replaced by another writer's tree during the
        # copy, which then fails. The replacement carries
        # no owner marker for this attempt, so abort
        # discard preserves it and removes only the
        # current capture.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        sentinel = backup / "trace.jsonl"

        def copytree_replacing_destination(src, dst, *args, **kwargs):
            if Path(dst).exists():
                shutil.rmtree(dst)
            os.makedirs(dst)
            sentinel.write_bytes(b"replacement-bytes")
            raise PermissionError("copy refused after replacement")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(shutil, "copytree",
                               copytree_replacing_destination):
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertEqual(sentinel.read_bytes(), b"replacement-bytes",
                         "abort discarded a substituted backup "
                         "destination")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_attempt_created_backup_partial_discarded_on_copy_failure(self):
        # Round 19 variant, round 21 contract: the
        # attempt's exclusive creation succeeded, so the
        # partial copy's own entries inside its
        # destination are discarded on copy failure.
        # Round 21 entry-scoped deletion supersedes the
        # round-19 trust-boundary treatment of a file
        # another writer wrote into the destination
        # during the copy: that foreign entry is
        # preserved in place and reported, never deleted
        # with the attempt's entries (Sol r20B defect 1).
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            os.makedirs(dst, exist_ok=True)
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            (Path(dst) / "other-writer.txt").write_bytes(b"foreign")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(shutil, "copytree",
                               copytree_partial_then_fails):
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertFalse((backup / "trace.jsonl").exists(),
                         "attempt-created partial copy survived "
                         "its own abort")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived its abort")
        self.assertEqual((backup / "other-writer.txt").read_bytes(),
                         b"foreign",
                         "foreign entry inside the attempt-created "
                         "destination was deleted")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_marker_appearing_during_final_scan_fails_confirmation(self):
        # Round 19 (Sol r18 defect 2): valid witness and
        # receipt, marker absent. After the directory
        # sync, the final presence scan checks the marker
        # first; the canonical marker bytes are restored
        # while the scan checks the witness. The marker
        # appeared before verification finished, so
        # confirmation must fail — the closing scans and
        # directory listing catch the appearance.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        day = json.loads(witness.read_text())["day"]
        marker.unlink()
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"),
                        "witness and receipt alone should be durable")
        real_fsync_dir = ConsentFixture._fsync_dir
        real_signature = ConsentFixture._evidence_entry_signature
        armed = []
        restored = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def restore_marker_during_witness_check(path):
            signature = real_signature(path)
            if armed and Path(path) == witness and not restored:
                restored.append(True)
                _write_private(
                    marker,
                    ConsentFixture._marker_payload_bytes(
                        SESSION_ID, "car", day))
            return signature

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(
                    ConsentFixture, "_evidence_entry_signature",
                    staticmethod(restore_marker_during_witness_check)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "marker appearing during the final presence "
                "scan still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(restored, "marker restoration not exercised")
        self.assertTrue(marker.exists())
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation covering the marker did not confirm")

    def test_witness_removed_during_final_scan_fails_confirmation(self):
        # Round 19 (Sol r18 defect 2, disappearance arm):
        # the witness is removed during the final
        # verification, after the entry scan and the
        # witness's own held-descriptor check have passed
        # (injected at the receipt's descriptor check, the
        # last check of the old single-scan order).
        # Confirmation must fail — the closing presence
        # scans and directory listing observe the
        # disappearance.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        receipt_ino = receipt.stat().st_ino
        real_fsync_dir = ConsentFixture._fsync_dir
        real_signature = ConsentFixture._evidence_signature
        armed = []
        removed = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def remove_witness_at_receipt_fd_check(stat_result):
            signature = real_signature(stat_result)
            if armed and stat_result.st_ino == receipt_ino \
                    and not removed:
                removed.append(True)
                witness.unlink()
            return signature

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(
                    ConsentFixture, "_evidence_signature",
                    staticmethod(remove_witness_at_receipt_fd_check)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "witness removed during the final presence "
                "scan still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(removed, "witness removal not exercised")
        self.assertFalse(witness.exists())
        self.assertFalse(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "confirmation without the witness confirmed")

    def test_withdrawal_at_marker_unlink_refuses_completion(self):
        # Round 20 (Sol r19 defect 1): a pending withdrawal
        # becomes visible exactly at the owner-marker
        # unlink, after the last revocation check of the
        # round-19 order. Marker removal is setup, not
        # completion: the completion gate re-reads the
        # evidence after the marker is removed, as the
        # literal last step before completion is marked,
        # so evidence landing at or after the unlink
        # aborts the uncommitted capture instead of
        # completing the trial.
        self.consent_both_a()
        planted = []
        real_os_unlink = os.unlink
        real_path_unlink = Path.unlink

        def plant_marker():
            if not planted:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "car")

        def os_unlink_with_marker(path, *args, **kwargs):
            if Path(path).name == ".opg-attempt-owner":
                plant_marker()
            return real_os_unlink(path, *args, **kwargs)

        def path_unlink_with_marker(path_self, *args, **kwargs):
            if path_self.name == ".opg-attempt-owner":
                plant_marker()
            return real_path_unlink(path_self, *args, **kwargs)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(os, "unlink", os_unlink_with_marker), \
                mock.patch.object(Path, "unlink", path_unlink_with_marker):
            self.assertEqual(self.fx.start_trial(SESSION_ID, runner),
                             "refused_revoked")
        self.assertTrue(planted, "marker-unlink injection not exercised")
        self.assertTrue(self.fx.records[SESSION_ID]["started"])
        self.assertFalse(self.fx.records[SESSION_ID]["completed"],
                         "withdrawal at marker unlink still completed")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(
            (self.root / "pilot" / "backups" / SESSION_ID / "raw").exists(),
            "aborted capture left its attempt-made backup behind")
        self._assert_attempt_bindings_cleared()

    def test_destination_substituted_before_marker_write_preserved(self):
        # Round 20 (Sol r19 defect 2, substitution before
        # marker creation): the destination this attempt
        # created exclusively is replaced by another
        # writer's tree (sentinel bytes) between creation
        # and the owner-marker write. Ownership is bound
        # to the created directory's identity, so the
        # substitute — a different inode — is never this
        # attempt's backup: the attempt fails closed and
        # the substitute survives, whatever the copy
        # failure.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        sentinel = backup / "trace.jsonl"
        real_write_marker = ConsentFixture._write_backup_owner_marker
        substituted = []

        def substitute_then_write(*args):
            if not substituted:
                substituted.append(True)
                shutil.rmtree(backup)
                os.makedirs(backup)
                sentinel.write_bytes(b"substitute-bytes")
            return real_write_marker(*args)

        def copytree_fails(src, dst, *args, **kwargs):
            raise PermissionError("copy refused")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(ConsentFixture, "_write_backup_owner_marker",
                               substitute_then_write), \
                mock.patch.object(shutil, "copytree", copytree_fails):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(substituted, "substitution injection not exercised")
        self.assertEqual(sentinel.read_bytes(), b"substitute-bytes",
                         "abort discarded a destination substituted "
                         "before the marker write")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_backup_substituted_during_abort_cleanup_preserved(self):
        # Round 20 (Sol r19 defect 2, substitution during
        # abort cleanup): the backup is substituted after
        # the ownership token read, while abort cleanup
        # removes the recording and before it removes the
        # backup. Removal re-verifies the destination
        # identity immediately before deleting and removes
        # through a rename quarantine, so the foreign tree
        # is preserved and only the current capture is
        # discarded.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        sentinel = backup / "trace.jsonl"
        recording = self.root / "pilot" / SESSION_ID / "recording"
        real_remove_tree = ConsentFixture._remove_tree
        substituted = []

        def remove_then_substitute(path):
            result = real_remove_tree(path)
            if Path(path) == recording and not substituted:
                substituted.append(True)
                shutil.rmtree(backup)
                os.makedirs(backup)
                sentinel.write_bytes(b"foreign-bytes")
            return result

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(ConsentFixture, "_remove_tree",
                               staticmethod(remove_then_substitute)), \
                mock.patch.object(shutil, "copytree",
                                  copytree_partial_then_fails):
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(substituted, "substitution injection not exercised")
        self.assertEqual(sentinel.read_bytes(), b"foreign-bytes",
                         "abort cleanup deleted a backup substituted "
                         "during cleanup")
        self.assertFalse(recording.exists(),
                         "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_receipt_replaced_during_closing_scan_fails_confirmation(self):
        # Round 20 (Sol r19 defect 3): the receipt inode is
        # substituted (byte-identical replacement) after
        # the reverse closing scan checked the receipt and
        # while that scan checks the witness. Both scan
        # results match and the name listing is unchanged,
        # but the replacement inode was never synced: the
        # closing verification re-verifies full identity
        # and ends with an identity-bearing directory
        # listing (names and inode numbers), so the
        # substitution fails confirmation.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        receipt_bytes = receipt.read_bytes()
        old_ino = receipt.stat().st_ino
        real_fsync_dir = ConsentFixture._fsync_dir
        real_signature = ConsentFixture._evidence_entry_signature
        armed = []
        calls = []
        replaced = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def replace_receipt_during_reverse_scan(path):
            signature = real_signature(path)
            if armed:
                calls.append(Path(path))
                # Closing scans after the directory sync:
                # forward scan checks marker, witness,
                # receipt (calls 1-3); the reverse scan
                # checks receipt (call 4), then witness
                # (call 5) — substitute the receipt there,
                # after its own reverse check passed.
                if len(calls) == 5 and not replaced:
                    replaced.append(True)
                    staging = receipt.with_name(receipt.name + ".replacement")
                    _write_private(staging, receipt_bytes)
                    os.rename(staging, receipt)
            return signature

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(
                    ConsentFixture, "_evidence_entry_signature",
                    staticmethod(replace_receipt_during_reverse_scan)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "receipt replaced during the closing scan "
                "still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(replaced, "receipt replacement not exercised")
        self.assertNotEqual(receipt.stat().st_ino, old_ino)
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation covering the replacement did not confirm")

    def test_adopted_shell_foreign_entry_preserved_on_copy_failure(self):
        # Round 21 (Sol r20B defect 1): a content-free
        # shell is substituted for the attempt's
        # destination before the identity is recorded
        # (indistinguishable from the attempt's own empty
        # destination), a foreign sentinel is added after
        # the emptiness check and before the marker
        # creation, and the copy then fails. Deletion is
        # entry-scoped to the entries this attempt
        # created: the sentinel survives in place, the
        # attempt's marker and partial copy are removed,
        # and the failure is reported.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        sentinel = backup / "foreign-sentinel.txt"
        real_mkdir = Path.mkdir
        real_write_marker = ConsentFixture._write_backup_owner_marker
        swapped = []
        planted = []

        def mkdir_then_swap_shell(path_self, *args, **kwargs):
            result = real_mkdir(path_self, *args, **kwargs)
            if path_self == backup and not swapped:
                swapped.append(True)
                shutil.rmtree(backup)
                os.makedirs(backup)
            return result

        def sentinel_then_write_marker(*args):
            if not planted:
                planted.append(True)
                sentinel.write_bytes(b"foreign-bytes")
            return real_write_marker(*args)

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(Path, "mkdir", mkdir_then_swap_shell), \
                mock.patch.object(ConsentFixture,
                                  "_write_backup_owner_marker",
                                  sentinel_then_write_marker), \
                mock.patch.object(shutil, "copytree",
                                  copytree_partial_then_fails):
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(swapped, "shell substitution not exercised")
        self.assertTrue(planted, "sentinel injection not exercised")
        self.assertEqual(sentinel.read_bytes(), b"foreign-bytes",
                         "abort deleted a foreign entry from an "
                         "adopted shell")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse((backup / "trace.jsonl").exists(),
                         "attempt partial copy survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_quarantine_name_never_overwrites_existing_directory(self):
        # Round 21 (Sol r20B defect 2): a pre-existing
        # empty quarantine directory at the trash name
        # was silently replaced by the quarantine rename.
        # The trash name is verified absent immediately
        # before the rename: a name already present is
        # never overwritten — another name is chosen and
        # the pre-existing directory survives untouched
        # while the attempt's backup is still discarded.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        trash = backup.with_name(".opg-discard-" + "b" * 16)
        real_sha256 = hashlib.sha256

        class FixedDigest:
            def hexdigest(self):
                return "b" * 64

        def fixed_token_digest(data=b"", *args, **kwargs):
            if isinstance(data, (bytes, bytearray)) and \
                    bytes(data).startswith(SESSION_ID.encode()) and \
                    bytes(data).count(b"|") == 3:
                return FixedDigest()
            return real_sha256(data, *args, **kwargs)

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        trash.parent.mkdir(parents=True, exist_ok=True)
        trash.mkdir()
        trash_identity = (trash.stat().st_dev, trash.stat().st_ino)
        with mock.patch.object(hashlib, "sha256", fixed_token_digest), \
                mock.patch.object(shutil, "copytree",
                                  copytree_partial_then_fails):
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(trash.is_dir(),
                        "quarantine rename overwrote the "
                        "pre-existing trash directory")
        self.assertEqual((trash.stat().st_dev, trash.stat().st_ino),
                         trash_identity,
                         "pre-existing trash directory was replaced")
        self.assertFalse(backup.exists(),
                         "attempt backup survived its discard")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_quarantine_restore_failure_surfaces_location(self):
        # Round 21 (Sol r20B defect 2): when the
        # quarantined tree's deletion and its rename-back
        # both failed, only the deletion error surfaced
        # and the tree's quarantine location was hidden.
        # A failed restore now surfaces its own error
        # naming the tree's actual location, chained
        # from the deletion failure.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_unlink = os.unlink
        real_rename_noreplace = ConsentFixture._rename_noreplace
        refused = []

        def unlink_refusing_quarantine(path, *args, **kwargs):
            # Round 26: entry deletion is a nonrecursive
            # unlink, so the refusal lands on os.unlink
            # (resolved through dir_fd when the held
            # parent descriptor is used).
            target = Path(path)
            dir_fd = kwargs.get("dir_fd")
            if dir_fd is not None and not target.is_absolute():
                target = Path(os.readlink(
                    f"/proc/self/fd/{dir_fd}")) / target
            if any(part.startswith(".opg-discard-")
                   for part in target.parts):
                refused.append(True)
                raise PermissionError("deletion refused")
            return real_unlink(path, *args, **kwargs)

        def rename_refusing_restore(src, dst):
            # Round 22: the restore move is the atomic
            # no-replace rename; refuse that primitive.
            if Path(src).name.startswith(".opg-discard-") and \
                    Path(dst) == backup:
                raise PermissionError("restore refused")
            return real_rename_noreplace(src, dst)

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(os, "unlink",
                               unlink_refusing_quarantine), \
                mock.patch.object(ConsentFixture, "_rename_noreplace",
                                  classmethod(
                                      lambda cls, src, dst:
                                      rename_refusing_restore(src, dst))), \
                mock.patch.object(shutil, "copytree",
                                  copytree_partial_then_fails):
            with self.assertRaises(PermissionError) as caught:
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(refused, "deletion refusal not exercised")
        chain = []
        seen = set()
        error = caught.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(
            any("restored location is uncertain" in message
                for message in chain),
            f"restore failure did not use the fixed diagnostic: {chain}")
        self.assertFalse(backup.exists())
        quarantined = [path for path in backup.parent.iterdir()
                       if path.name.startswith(".opg-discard-")]
        self.assertEqual(len(quarantined), 1)
        self.assertEqual((quarantined[0] / "trace.jsonl").read_bytes(),
                         b"partial-bytes")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_closing_listing_unknown_inode_fails_confirmation(self):
        # Round 21 (Sol r20B defect 3): the closing
        # listing's inode-zero fallback matched a held
        # identity also reporting zero, confirming an
        # inode nobody verified. Inode zero means
        # unknown and never matches: confirmation fails
        # closed until a fresh confirmation verifies a
        # real inode.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        real_signature = ConsentFixture._evidence_entry_signature
        real_open = os.open
        real_fstat = os.fstat
        real_scandir = os.scandir
        receipt_fds = set()

        def zeroed_signature(path):
            signature = real_signature(path)
            if signature is not None and Path(path) == receipt:
                signature = (signature[0], 0) + signature[2:]
            return signature

        def recording_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if Path(path) == receipt:
                receipt_fds.add(fd)
            return fd

        def zeroed_fstat(fd):
            result = real_fstat(fd)
            if fd in receipt_fds:
                return os.stat_result(
                    (result.st_mode, 0, result.st_dev, result.st_nlink,
                     result.st_uid, result.st_gid, result.st_size,
                     result.st_atime, result.st_mtime, result.st_ctime))
            return result

        class ZeroedEntry:
            def __init__(self, entry):
                self._entry = entry
                self.name = entry.name

            def inode(self):
                return 0 if self.name == receipt.name \
                    else self._entry.inode()

            def stat(self, follow_symlinks=True):
                result = self._entry.stat(follow_symlinks=follow_symlinks)
                if self.name == receipt.name:
                    return os.stat_result(
                        (result.st_mode, 0, result.st_dev, result.st_nlink,
                         result.st_uid, result.st_gid, result.st_size,
                         result.st_atime, result.st_mtime, result.st_ctime))
                return result

        def zeroed_scandir(path):
            with real_scandir(path) as entries:
                materialized = [ZeroedEntry(entry) for entry in entries]
            return contextlib.nullcontext(iter(materialized))

        with mock.patch.object(ConsentFixture, "_evidence_entry_signature",
                               staticmethod(zeroed_signature)), \
                mock.patch.object(os, "open", recording_open), \
                mock.patch.object(os, "fstat", zeroed_fstat), \
                mock.patch.object(os, "scandir", zeroed_scandir):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "unknown (zero) inode still confirmed")
        self.assertTrue(receipt_fds, "receipt descriptor not exercised")
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation with a real inode did not confirm")

    def test_receipt_replaced_during_closing_listing_fails_confirmation(self):
        # Round 21 (Sol r20B defect 3): a buffered
        # closing listing supplied the old receipt inode
        # while the receipt was replaced before
        # enumeration finished, and confirmation
        # returned True. Identity is re-verified after
        # the listing as the literal last observation,
        # so the replacement fails confirmation.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        receipt_bytes = receipt.read_bytes()
        old_ino = receipt.stat().st_ino
        real_fsync_dir = ConsentFixture._fsync_dir
        real_scandir = os.scandir
        armed = []
        replaced = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def replacing_scandir(path):
            with real_scandir(path) as entries:
                materialized = list(entries)

            def generate():
                for entry in materialized:
                    yield entry
                    if armed and entry.name == receipt.name \
                            and not replaced:
                        replaced.append(True)
                        staging = receipt.with_name(
                            receipt.name + ".replacement")
                        _write_private(staging, receipt_bytes)
                        os.rename(staging, receipt)

            return contextlib.nullcontext(generate())

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(os, "scandir", replacing_scandir):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "receipt replaced during the closing listing "
                "still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(replaced, "receipt replacement not exercised")
        self.assertNotEqual(receipt.stat().st_ino, old_ino)
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation covering the replacement did not confirm")

    def test_backup_substituted_during_final_evidence_read_refuses(self):
        # Round 21 (Sol r20B defect 4): the backup is
        # substituted inside the final evidence read,
        # after the round-20 identity comparison and
        # before completion is marked. The identity is
        # re-verified after the evidence re-read as the
        # literal last check, so the substitution fails
        # closed instead of completing with a foreign
        # backup bound.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        sentinel = backup / "trace.jsonl"
        real_revoked = ConsentFixture._revoked_for_trial
        substituted = []

        def substitute_during_final_read(fixture, record, session_id):
            # The owner marker is gone only at the final
            # gate (marker removal is setup before it), so
            # its absence identifies the final evidence
            # read.
            if not substituted and backup.is_dir() and not (
                    backup / ".opg-attempt-owner").exists():
                substituted.append(True)
                shutil.rmtree(backup)
                os.makedirs(backup)
                sentinel.write_bytes(b"foreign-bytes")
            return real_revoked(fixture, record, session_id)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(ConsentFixture, "_revoked_for_trial",
                               substitute_during_final_read):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(substituted, "substitution injection not exercised")
        self.assertEqual(sentinel.read_bytes(), b"foreign-bytes",
                         "foreign backup was bound or discarded")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"],
                         "substitution during the final evidence "
                         "read still completed")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self._assert_attempt_bindings_cleared()

    def test_backup_descriptor_closed_on_early_backup_failures(self):
        # Round 21 (Sol r20B defect 5): the held backup
        # directory descriptor leaked on the early
        # failure paths (pre-marker substitution and copy
        # failure), whose returns bypassed the close in
        # the completion block's finally. The descriptor
        # is now closed by a finally spanning every exit
        # path from its acquisition.
        real_write_marker = ConsentFixture._write_backup_owner_marker
        real_open = os.open
        real_close = os.close

        def runner(path):
            return capture_inputs(path)

        for suffix, mode in (("c", "substitute"), ("d", "copyfail")):
            session_id = "opg-pilot-" + suffix * 32
            self.fx.create_session(session_id)
            for role in SEATS:
                self.fx.record_consent_a(session_id, role, True)
            backup = self.root / "pilot" / "backups" / session_id / "raw"
            opened = []
            closed = []

            def recording_open(path, *args, **kwargs):
                fd = real_open(path, *args, **kwargs)
                if Path(path) == backup:
                    opened.append(fd)
                return fd

            def recording_close(fd):
                closed.append(fd)
                return real_close(fd)

            def substitute_then_write(*args):
                shutil.rmtree(backup)
                os.makedirs(backup)
                return real_write_marker(*args)

            def copytree_fails(src, dst, *args, **kwargs):
                raise PermissionError("copy refused")

            patches = [mock.patch.object(os, "open", recording_open),
                       mock.patch.object(os, "close", recording_close)]
            if mode == "substitute":
                patches.append(mock.patch.object(
                    ConsentFixture, "_write_backup_owner_marker",
                    substitute_then_write))
            else:
                patches.append(mock.patch.object(
                    shutil, "copytree", copytree_fails))
            with contextlib.ExitStack() as stack:
                for patcher in patches:
                    stack.enter_context(patcher)
                with self.assertRaises(OSError):
                    self.fx.start_trial(session_id, runner)
            self.assertTrue(opened,
                            f"{mode}: backup descriptor not exercised")
            self.assertTrue(
                all(fd in closed for fd in opened),
                f"{mode}: backup descriptor leaked on early failure")
            self.assertFalse(self.fx.records[session_id]["completed"])
            self._assert_attempt_bindings_cleared(session_id)

    def test_foreign_nested_directory_preserved_on_abort(self):
        # Round 22 (Sol r21 defect 1): a foreign nested/
        # directory lands in the backup destination after
        # the emptiness check, and the source also has
        # nested/. Ownership is creation-derived: the
        # attempt's exclusive creation of nested/ fails
        # against the foreign directory, so nested/ is
        # never recorded as attempt-created. Abort
        # cleanup removes the copied children but
        # preserves the foreign directory itself, even
        # though it holds only attempt files at cleanup
        # time. (Round 21 recorded nested/ from the
        # source listing and rmdir'd the foreign
        # directory once its children were removed.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        nested = backup / "nested"
        real_write_marker = ConsentFixture._write_backup_owner_marker
        real_copytree = shutil.copytree
        planted = []

        def plant_foreign_nested(fixture, backup_fd, token):
            result = real_write_marker(fixture, backup_fd, token)
            nested.mkdir()
            planted.append((nested.stat().st_dev, nested.stat().st_ino))
            return result

        def copytree_then_marker(src, dst, *args, **kwargs):
            result = real_copytree(src, dst, *args, **kwargs)
            self._plant_pending_marker(SESSION_ID, "car")
            raise PermissionError("copy refused after nested copy")

        def runner(path):
            sources = capture_inputs(path)
            extra_dir = Path(path) / "nested"
            extra_dir.mkdir()
            (extra_dir / "extra.txt").write_bytes(b"nested-bytes")
            return sources

        with mock.patch.object(ConsentFixture,
                               "_write_backup_owner_marker",
                               plant_foreign_nested), \
                mock.patch.object(shutil, "copytree",
                                  copytree_then_marker):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(planted, "foreign nested directory not planted")
        self.assertTrue(nested.is_dir(),
                        "abort cleanup removed the foreign "
                        "nested directory")
        self.assertEqual((nested.stat().st_dev, nested.stat().st_ino),
                         planted[0],
                         "foreign nested directory was replaced")
        self.assertFalse((nested / "extra.txt").exists(),
                         "attempt-created nested file survived abort")
        self.assertFalse((backup / "trace.jsonl").exists(),
                         "attempt-created partial copy survived abort")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_quarantine_rename_never_replaces_concurrent_creator(self):
        # Round 22 (Sol r21 defect 2): a concurrent
        # creator's empty directory lands at the
        # quarantine candidate name at the last moment
        # before the quarantine rename. The rename is
        # atomic no-replace: the taken candidate moves
        # nothing, the next candidate carries the
        # discard, and the creator's directory survives
        # with its identity intact. (Round 21 verified
        # the name absent by lstat and then renamed,
        # overwriting a creator landing in between.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_sha256 = hashlib.sha256
        real_lstat = os.lstat
        planted = []

        class FixedDigest:
            def hexdigest(self):
                return "b" * 64

        def fixed_token_digest(data=b"", *args, **kwargs):
            if isinstance(data, (bytes, bytearray)) and \
                    bytes(data).startswith(SESSION_ID.encode()) and \
                    bytes(data).count(b"|") == 3:
                return FixedDigest()
            return real_sha256(data, *args, **kwargs)

        def plant_creator(candidate):
            if not planted:
                candidate.mkdir()
                planted.append(
                    (candidate.stat().st_dev, candidate.stat().st_ino))

        def lstat_racing_creator(path, *args, **kwargs):
            try:
                return real_lstat(path, *args, **kwargs)
            except FileNotFoundError:
                if Path(path).name.startswith(".opg-discard-"):
                    # The creator lands after the absence
                    # observation, before the rename.
                    plant_creator(Path(path))
                raise

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        patches = [mock.patch.object(hashlib, "sha256",
                                     fixed_token_digest),
                   mock.patch.object(os, "lstat", lstat_racing_creator),
                   mock.patch.object(shutil, "copytree",
                                     copytree_partial_then_fails)]
        real_rename_noreplace = getattr(
            ConsentFixture, "_rename_noreplace", None)
        if real_rename_noreplace is not None:
            def rename_racing_creator(cls, src, dst):
                if Path(dst).name.startswith(".opg-discard-"):
                    plant_creator(Path(dst))
                return real_rename_noreplace(src, dst)
            patches.append(mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(rename_racing_creator)))
        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            with self.assertRaises(PermissionError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(planted, "concurrent creator not planted")
        creator_dir = backup.with_name(".opg-discard-" + "b" * 16)
        self.assertTrue(creator_dir.is_dir(),
                        "quarantine rename overwrote the "
                        "concurrent creator's directory")
        self.assertEqual(
            (creator_dir.stat().st_dev, creator_dir.stat().st_ino),
            planted[0],
            "concurrent creator's directory was replaced")
        self.assertFalse(backup.exists(),
                         "attempt backup survived its discard")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_restore_rename_never_replaces_concurrent_creator(self):
        # Round 22 (Sol r21 defect 2, restore arm): a
        # concurrent creator takes the canonical path at
        # the last moment before the quarantine restore
        # rename. The restore is atomic no-replace: the
        # creator's directory is preserved, the restore
        # reports blocked with the tree's quarantine
        # location, and the quarantined tree survives.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_unlink = os.unlink
        real_lstat = os.lstat
        refused = []
        planted = []

        def unlink_refusing_quarantine(path, *args, **kwargs):
            # Round 26: entry deletion is a nonrecursive
            # unlink, so the refusal lands on os.unlink
            # (resolved through dir_fd when the held
            # parent descriptor is used).
            target = Path(path)
            dir_fd = kwargs.get("dir_fd")
            if dir_fd is not None and not target.is_absolute():
                target = Path(os.readlink(
                    f"/proc/self/fd/{dir_fd}")) / target
            if any(part.startswith(".opg-discard-")
                   for part in target.parts):
                refused.append(True)
                raise PermissionError("deletion refused")
            return real_unlink(path, *args, **kwargs)

        def plant_creator():
            if not planted:
                backup.mkdir()
                planted.append(
                    (backup.stat().st_dev, backup.stat().st_ino))

        def lstat_racing_creator(path, *args, **kwargs):
            try:
                return real_lstat(path, *args, **kwargs)
            except FileNotFoundError:
                if refused and Path(path) == backup:
                    plant_creator()
                raise

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        patches = [mock.patch.object(
                       os, "unlink", unlink_refusing_quarantine),
                   mock.patch.object(os, "lstat", lstat_racing_creator),
                   mock.patch.object(shutil, "copytree",
                                     copytree_partial_then_fails)]
        real_rename_noreplace = getattr(
            ConsentFixture, "_rename_noreplace", None)
        if real_rename_noreplace is not None:
            def rename_racing_creator(cls, src, dst):
                if Path(src).name.startswith(".opg-discard-") and \
                        Path(dst) == backup:
                    plant_creator()
                return real_rename_noreplace(src, dst)
            patches.append(mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(rename_racing_creator)))
        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            with self.assertRaises(PermissionError) as caught:
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(refused, "deletion refusal not exercised")
        self.assertTrue(planted, "concurrent creator not planted")
        self.assertTrue(backup.is_dir(),
                        "restore rename overwrote the concurrent "
                        "creator's directory")
        self.assertEqual((backup.stat().st_dev, backup.stat().st_ino),
                         planted[0],
                         "concurrent creator's directory was replaced")
        chain = []
        seen = set()
        error = caught.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(
            any("restored location is uncertain" in message
                for message in chain),
            f"blocked restore did not use the fixed diagnostic: {chain}")
        quarantined = [path for path in backup.parent.iterdir()
                       if path.name.startswith(".opg-discard-")]
        self.assertEqual(len(quarantined), 1)
        self.assertEqual((quarantined[0] / "trace.jsonl").read_bytes(),
                         b"partial-bytes")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_witness_replaced_after_final_fstat_fails_confirmation(self):
        # Round 22 (Sol r21 defect 3): a byte-identical
        # witness replacement lands after the witness's
        # held check in the closing scan, while the
        # receipt descriptor is still being checked.
        # Interleaved per-file verification plus the
        # directory-signature bracket catch it: the
        # replacement inode was never synced, so
        # confirmation fails. (Round 21 read every path
        # signature before the held checks, so the
        # replacement confirmed against stale
        # signatures.)
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        witness = state_dir / f"{SESSION_ID}.revoked-car.durable"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        witness_bytes = witness.read_bytes()
        old_ino = witness.stat().st_ino
        staging = witness.with_name(witness.name + ".replacement")
        _write_private(staging, witness_bytes)
        real_fsync_dir = ConsentFixture._fsync_dir
        real_open = os.open
        real_fstat = os.fstat
        receipt_fds = set()
        armed = []
        receipt_fstats = []
        replaced = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def recording_open(path, *args, **kwargs):
            fd = real_open(path, *args, **kwargs)
            if Path(path) == receipt:
                receipt_fds.add(fd)
            return fd

        def replacing_fstat(fd):
            if armed and fd in receipt_fds:
                receipt_fstats.append(True)
                # Closing verification after the directory
                # sync runs three scans; the receipt's
                # third fstat is the closing scan's,
                # after the witness's held check there.
                if len(receipt_fstats) == 3 and not replaced:
                    replaced.append(True)
                    os.rename(staging, witness)
            return real_fstat(fd)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(os, "open", recording_open), \
                mock.patch.object(os, "fstat", replacing_fstat):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "witness replaced after its final fstat "
                "still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(replaced, "witness replacement not exercised")
        self.assertNotEqual(witness.stat().st_ino, old_ino)
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation covering the replacement did not confirm")

    def test_withdrawal_after_final_evidence_read_is_post_completion(self):
        # Round 22 (Sol r21 defect 4): §3's withdrawal
        # cutoff is the completion gate's final evidence
        # read. A withdrawal landing after that read —
        # injected at the identity sample that follows
        # it — does not abort the trial: completion is
        # marked on the evidence as read, and the
        # withdrawal is a post-completion withdrawal
        # governed by §7 deletion (the marker is
        # recorded and refuses later export).
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_identity = ConsentFixture._backup_path_identity
        real_revoked = ConsentFixture._revoked_for_trial
        planted = []
        past_cutoff = []

        def revoked_arming_cutoff(fixture, record, session_id):
            # The final evidence read is the first gate
            # read with the owner marker already removed;
            # once it returns, the withdrawal cutoff has
            # passed.
            result = real_revoked(fixture, record, session_id)
            if backup.is_dir() and not (
                    backup / ".opg-attempt-owner").exists():
                past_cutoff.append(True)
            return result

        def identity_planting_marker(path):
            # Plant the withdrawal at the identity sample
            # that follows the final evidence read — past
            # the withdrawal cutoff.
            if past_cutoff and not planted and Path(path) == backup:
                planted.append(True)
                self._plant_pending_marker(SESSION_ID, "car")
            return real_identity(path)

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(ConsentFixture, "_revoked_for_trial",
                               revoked_arming_cutoff), \
                mock.patch.object(ConsentFixture,
                                  "_backup_path_identity",
                                  staticmethod(identity_planting_marker)):
            self.assertEqual(self.fx.start_trial(SESSION_ID, runner),
                             "trial_completed")
        self.assertTrue(planted, "post-cutoff withdrawal not planted")
        self.assertTrue(self.fx.records[SESSION_ID]["completed"])
        self.assertTrue(self.fx._revocation_recorded(SESSION_ID),
                        "post-completion withdrawal was not recorded")
        self.assertEqual(self.fx.export_gate(SESSION_ID, "scope-x"),
                         "refused_revoked")

    def test_marker_removed_after_first_validation_fails_confirmation(self):
        # Round 18 (Sol r17 defect 3): the marker is
        # removed immediately after the first successful
        # content validation, witness and receipt intact.
        # The marker was present at first verification, so
        # confirmation must fail — the presence set is
        # recorded when the files are first held, and any
        # presence change by final verification fails.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        marker = state_dir / f"{SESSION_ID}.revoked-car"
        real_durable = ConsentFixture._role_revocation_durable
        removed = []

        def remove_marker_after_first_validation(fixture, session_id, role):
            result = real_durable(fixture, session_id, role)
            if result and not removed and marker.exists():
                removed.append(True)
                marker.unlink()
            return result

        with mock.patch.object(ConsentFixture, "_role_revocation_durable",
                               remove_marker_after_first_validation):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "marker seen at first verification was lost silently")
        self.assertTrue(removed, "marker removal injection not exercised")
        self.assertFalse(marker.exists())
        # A fresh confirmation records a presence set
        # without the marker and confirms on the intact
        # witness and receipt: the failure above was the
        # presence change, not the marker's absence.
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation without the marker did not confirm")

    def test_symlink_receipt_entry_replaced_after_sync_fails_confirmation(self):
        # Round 18 (Sol r17 defect 4): the receipt entry is
        # a symlink to the synced inode and is replaced
        # after the directory sync with a new symlink to
        # the same inode. The sync never covered the
        # replacement entry, so confirmation must fail.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        hold = receipt.with_name(receipt.name + ".hold")
        os.link(receipt, hold)
        receipt.unlink()
        os.symlink(hold.name, receipt)
        real_fsync_dir = ConsentFixture._fsync_dir
        replaced = []

        def replace_symlink_after_dir_sync(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir and receipt.is_symlink():
                replaced.append(True)
                receipt.unlink()
                os.symlink(hold.name, receipt)
            return result

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(replace_symlink_after_dir_sync)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "replacement symlink entry inherited a sync "
                "that never covered it")
            self.assertFalse(
                self.fx._revocation_durable(SESSION_ID),
                "unsynced symlink entry authorized destruction")
        self.assertTrue(receipt.is_symlink())
        receipt.unlink()
        os.link(hold, receipt)
        hold.unlink()
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "restored regular receipt did not confirm on a fresh sync")

    def test_symlink_at_evidence_path_fails_confirmation(self):
        # Round 18 (Sol r17 defect 4): an evidence path
        # that is a symlink at first verification fails
        # confirmation as pending — evidence paths must be
        # regular files by lstat — even when the symlink
        # target's content validates.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        hold = receipt.with_name(receipt.name + ".hold")
        os.link(receipt, hold)
        receipt.unlink()
        os.symlink(hold.name, receipt)
        self.assertTrue(
            self.fx._role_revocation_durable(SESSION_ID, "car"),
            "symlink target content should still validate")
        self.assertFalse(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "symlink at an evidence path confirmed")
        self.assertFalse(
            self.fx._revocation_durable(SESSION_ID),
            "symlink evidence authorized destruction")
        receipt.unlink()
        os.link(hold, receipt)
        hold.unlink()
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "restored regular receipt did not confirm on a fresh sync")

    def test_receipt_entry_replaced_by_symlink_after_sync_fails(self):
        # Round 18 (Sol r17 defect 4, entry binding): a
        # regular receipt entry replaced after the
        # directory sync by a symlink to the same inode
        # changes the lstat entry signature, so
        # confirmation fails — the sync covered the
        # regular entry, never the symlink.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        hold = receipt.with_name(receipt.name + ".hold")
        real_fsync_dir = ConsentFixture._fsync_dir
        replaced = []

        def replace_entry_after_dir_sync(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir and receipt.is_file() \
                    and not receipt.is_symlink():
                replaced.append(True)
                os.link(receipt, hold)
                receipt.unlink()
                os.symlink(hold.name, receipt)
            return result

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(replace_entry_after_dir_sync)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "symlink replacement entry inherited a sync "
                "that covered the regular entry")
        self.assertTrue(replaced, "entry replacement injection not exercised")
        self.assertTrue(receipt.is_symlink())
        receipt.unlink()
        os.link(hold, receipt)
        hold.unlink()
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "restored regular receipt did not confirm on a fresh sync")

    def test_hardlink_restored_receipt_name_fails_confirmation(self):
        # Round 17 (Sol r16 defect 4a): the directory sync
        # covers a state with the receipt name absent; the
        # name is then restored by hardlink to the synced
        # inode. The restored entry was created after the
        # sync, so confirmation must fail as pending and
        # authorize nothing, until a fresh confirmation
        # syncs the entry in place.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        hold = receipt.with_name(receipt.name + ".hold")
        real_fsync_dir = ConsentFixture._fsync_dir
        injected = []

        def restore_after_dir_sync(path):
            if Path(path) == state_dir and receipt.exists():
                injected.append(True)
                os.link(receipt, hold)
                receipt.unlink()
                real_fsync_dir(path)
                os.link(hold, receipt)
                hold.unlink()
                return
            return real_fsync_dir(path)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(restore_after_dir_sync)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "hardlink-restored receipt entry inherited a sync "
                "that never covered it")
            self.assertFalse(
                self.fx._revocation_durable(SESSION_ID),
                "unsynced receipt entry authorized destruction")
        self.assertTrue(injected, "hardlink injection not exercised")
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh sync of the restored entry did not confirm")

    def test_recreated_receipt_fails_confirmation(self):
        # Round 17 (Sol r16 defect 4b): the receipt is
        # deleted and recreated byte-identically inside the
        # directory-sync window. Confirmation holds the
        # synced descriptor open, so the original inode
        # stays allocated and the recreated file necessarily
        # has a different identity; confirmation fails as
        # pending until a fresh sync covers the replacement.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        original_ino = receipt.stat().st_ino
        real_fsync_dir = ConsentFixture._fsync_dir
        injected = []
        held_observed = []

        def recreate_after_dir_sync(path):
            if Path(path) == state_dir and receipt.exists():
                injected.append(True)
                payload = receipt.read_bytes()
                receipt.unlink()
                # The synced descriptor must still be held
                # open here: an open descriptor to the deleted
                # receipt inode is what makes inode reuse by
                # the recreated file impossible.
                try:
                    held_observed.append(any(
                        os.readlink(f"/proc/self/fd/{fd}").startswith(
                            str(receipt))
                        for fd in os.listdir("/proc/self/fd")))
                except OSError:
                    held_observed.append(None)
                _write_private(receipt, payload)
            return real_fsync_dir(path)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(recreate_after_dir_sync)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "recreated receipt inherited the synced inode's "
                "durability")
            self.assertFalse(
                self.fx._revocation_durable(SESSION_ID),
                "recreated receipt authorized destruction")
        self.assertTrue(injected, "recreate injection not exercised")
        self.assertTrue(
            held_observed and all(held_observed),
            "synced descriptor was not held open across confirmation")
        self.assertNotEqual(receipt.stat().st_ino, original_ino,
                            "held descriptor did not keep the synced "
                            "inode allocated")
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh sync of the recreated receipt did not confirm")

    def test_receipt_removed_after_revalidation_fails_confirmation(self):
        # Round 17 (Sol r16 defect 4c): the receipt is
        # removed after content re-validation. Missing
        # required evidence at the final presence and
        # identity check fails confirmation — it is never
        # skipped.
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        receipt_bytes = receipt.read_bytes()
        real_durable = ConsentFixture._role_revocation_durable
        validations = []

        def remove_after_second_validation(fixture, session_id, role):
            result = real_durable(fixture, session_id, role)
            if result:
                validations.append(True)
                if len(validations) == 2 and receipt.exists():
                    receipt.unlink()
            return result

        with mock.patch.object(ConsentFixture, "_role_revocation_durable",
                               remove_after_second_validation):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "receipt removed after revalidation still confirmed")
        self.assertTrue(validations, "revalidation injection not exercised")
        self.assertFalse(receipt.exists())
        _write_private(receipt, receipt_bytes)
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "restored receipt did not confirm on a fresh sync")

    def test_hardlink_restored_receipt_defers_publish_undo(self):
        # Round 17 (Sol r16 defect 4, recovery path):
        # committed-publish recovery must not destructively
        # undo on a receipt whose directory entry was
        # restored by hardlink after the directory sync.
        # Recovery defers — publication and binding stand,
        # undo never runs — until a fresh confirmation syncs
        # the entry in place.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()),
                         "derived_built")
        session_dir = self.root / "pilot" / SESSION_ID
        digests = ConsentFixture._artifact_files(session_dir / "derived")
        journal = {"phase": "committed", "scope": "named-investigator",
                   "digests": digests,
                   "labels": ["baseline-a", "candidate-b"],
                   "trace_sha256":
                       self.fx.inventory[SESSION_ID]["derived_trace_sha256"],
                   "prior_binding": None,
                   "had_prior_derived": False, "had_prior_backup": False}
        self.fx._write_journal(SESSION_ID, journal)
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertEqual(self.fx._revocation_state(SESSION_ID), "durable")
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        hold = receipt.with_name(receipt.name + ".hold")
        real_fsync_dir = ConsentFixture._fsync_dir
        real_undo = ConsentFixture._undo_committed_publish
        undo_calls = []
        injected = []

        def counting_undo(fixture, session_id, journal_, prior):
            undo_calls.append(session_id)
            return real_undo(fixture, session_id, journal_, prior)

        def restore_after_dir_sync(path):
            if Path(path) == state_dir and receipt.exists():
                injected.append(True)
                os.link(receipt, hold)
                receipt.unlink()
                real_fsync_dir(path)
                os.link(hold, receipt)
                hold.unlink()
                return
            return real_fsync_dir(path)

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(restore_after_dir_sync)), \
                mock.patch.object(ConsentFixture, "_undo_committed_publish",
                                  counting_undo):
            self.assertEqual(
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"]),
                "refused_revoked")
            self.assertEqual(undo_calls, [],
                             "unsynced receipt entry authorized "
                             "destructive undo")
            self.assertEqual(
                ConsentFixture._artifact_files(session_dir / "derived"),
                digests, "deferred recovery destroyed the publication")
            self.assertEqual(
                self.fx.inventory[SESSION_ID]["derived_scope"],
                "named-investigator")
        self.assertTrue(injected, "hardlink injection not exercised")
        with mock.patch.object(ConsentFixture, "_undo_committed_publish",
                               counting_undo):
            self.assertEqual(
                self.fx.release(SESSION_ID, "named-investigator",
                                ["investigator-1"]),
                "refused_revoked")
        self.assertEqual(len(undo_calls), 1,
                         "confirmed revocation did not undo the publish")
        self.assertFalse((session_dir / "derived").exists(),
                         "undo left the preempted publication in place")

    def test_legacy_confirmed_without_finalized_voids_on_load(self):
        # Round 12: a legacy release record with confirmed:true
        # and no finalized field never proved its
        # post-confirmation copy re-verification passed, so the
        # loader treats the missing field as unfinalized and
        # voids it — withdrawal records preemption, never a
        # committed-release notification.
        self.complete_trial()
        self.consent_both_b()
        self.assertEqual(self.fx.build_derived(SESSION_ID, "named-investigator",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        state = json.loads(state_path.read_text())
        state.update(
            releases=[{"scope": "named-investigator",
                       "recipients": ["investigator-1"], "day": 0,
                       "seq": 1, "confirmed": True}],
            seq=1, released=True, release_scope="named-investigator",
            recipients=["investigator-1"])
        state_path.write_text(json.dumps(state))
        fresh = ConsentFixture(self.root / "pilot")
        self.assertFalse(fresh.records[SESSION_ID]["released"],
                         "legacy confirmed-only record loaded as released")
        self.assertEqual(fresh.records[SESSION_ID]["releases"], [])
        self.assertEqual(len(fresh.inventory[SESSION_ID]["voided_releases"]), 1)
        receipt = fresh.withdraw(SESSION_ID, "car")
        methods = {(n["recipient"], n["method"]) for n in receipt["notifications"]}
        self.assertIn(("investigator-1", "release_preempted_by_revocation"),
                      methods)
        self.assertNotIn(("investigator-1", "operator_notification_recorded"),
                         methods)
        self.assertFalse(receipt["released_copies_not_recalled"])

    def test_undo_replay_after_undo_started_stop_clears_binding(self):
        # Round 12: cleanup destroys one superseded copy in a
        # byte-identical rebuild, then undo stops immediately
        # after undo_started persists, before either copy's
        # restoring marker. Replay must clear the binding —
        # the byte-identical replacement is not an
        # already-restored copy without its per-copy marker.
        self.complete_trial()
        self.consent_both_b("scope-one")
        self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-one",
                                               real_handoff_builder()), "derived_built")
        state_path = self.root / "pilot" / "state" / f"{SESSION_ID}.json"
        session_dir = self.root / "pilot" / SESSION_ID
        backup_dir = self.root / "pilot" / "backups" / SESSION_ID / "derived"
        prior_binding = json.loads(state_path.read_text())["binding"]
        self.consent_both_b("scope-two")
        with mock.patch.object(ConsentFixture, "_cleanup_publish_leftovers",
                               lambda self_, sid: False):
            self.assertEqual(self.fx.build_derived(SESSION_ID, "scope-two",
                                                   real_handoff_builder()),
                             "derived_built")
        self.assertEqual(ConsentFixture._artifact_files(session_dir / "derived"),
                         prior_binding["digests"],
                         "rebuild was not byte-identical to the prior publish")
        ConsentFixture._remove_tree(session_dir / "derived.old")
        withdrawer = ConsentFixture(self.root / "pilot")
        withdrawer._record_revocation_marker(SESSION_ID, "car")
        fresh = ConsentFixture(self.root / "pilot")
        real_write_journal = ConsentFixture._write_journal

        def stop_after_undo_started(self_, sid, payload):
            real_write_journal(self_, sid, payload)
            if payload.get("undo_started"):
                raise KeyboardInterrupt("stopped after undo_started")

        with mock.patch.object(ConsentFixture, "_write_journal",
                               stop_after_undo_started):
            with self.assertRaises(KeyboardInterrupt):
                fresh.release(SESSION_ID, "scope-two", ["investigator-1"])
        journal = json.loads((session_dir / "derived.publish.json").read_text())
        self.assertTrue(journal["undo_started"])
        self.assertNotIn("undo_restoring_derived", journal)
        self.assertEqual(fresh.release(SESSION_ID, "scope-two",
                                       ["investigator-1"]), "refused_revoked")
        self.assertIsNone(json.loads(state_path.read_text())["binding"],
                          "undo replay reapplied prior binding over a "
                          "byte-identical replacement cleanup left behind")
        self.assertFalse((session_dir / "derived").exists())
        self.assertFalse(backup_dir.exists())
        self.assertFalse((session_dir / "derived.publish.json").exists())

    def test_placeholder_replacement_never_overwritten_or_deleted(self):
        # Round 23 (Sol r22 defect 1): a foreign file is
        # renamed over the attempt's trace.jsonl
        # placeholder after its exclusive creation, and
        # a withdrawal lands at the same moment. The
        # copy fills through the exclusively created
        # descriptor, so the foreign inode is never
        # overwritten; the fill's identity check fails
        # the copy closed; and abort cleanup verifies
        # each entry's recorded identity, so the
        # replacement is preserved as foreign instead
        # of deleted on the strength of its path.
        # (Round 22 closed the placeholder, let the
        # copy reopen the path — overwriting the
        # foreign file — and deleted it on abort
        # because its path was recorded.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        trace = backup / "trace.jsonl"
        real_open = os.open
        replaced = []

        def open_then_replace(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if (flags & os.O_EXCL) and Path(path).name == "trace.jsonl" \
                    and not replaced:
                replaced.append(True)
                staging = trace.with_name("foreign-staging")
                staging.write_bytes(b"foreign-bytes")
                os.rename(staging, trace)
                self._plant_pending_marker(SESSION_ID, "car")
            return fd

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(os, "open", open_then_replace):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(replaced, "placeholder replacement not exercised")
        self.assertEqual(trace.read_bytes(), b"foreign-bytes",
                         "copy overwrote or abort deleted the "
                         "foreign replacement")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_partial_precreation_failure_discards_created_entries(self):
        # Round 23 (Sol r22 defect 2): precreation
        # creates a_dir/f_a.txt and z_dir, then meets a
        # foreign z_dir/f_z.txt and fails. The proof
        # holds the live identity map, updated at each
        # creation, so abort cleanup discards the
        # entries created before the failure and
        # preserves only the foreign file. (Round 22
        # snapshotted the created set into the proof
        # only after the whole walk succeeded, so the
        # failure handler treated the attempt's own
        # partial entries as foreign and left them.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_walk = os.walk
        real_open = os.open
        planted = []

        def sorted_walk(top, *args, **kwargs):
            for root, dirs, files in real_walk(top, *args, **kwargs):
                dirs.sort()
                files.sort()
                yield root, dirs, files

        def open_then_plant(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if (flags & os.O_EXCL) and Path(path).name == "f_a.txt" \
                    and not planted:
                planted.append(True)
                (backup / "z_dir" / "f_z.txt").write_bytes(
                    b"foreign-bytes")
            return fd

        def runner(path):
            sources = capture_inputs(path)
            for name in ("a_dir", "z_dir"):
                extra_dir = Path(path) / name
                extra_dir.mkdir()
                (extra_dir / f"f_{name[0]}.txt").write_bytes(
                    b"nested-bytes")
            return sources

        with mock.patch.object(os, "walk", sorted_walk), \
                mock.patch.object(os, "open", open_then_plant):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(planted, "foreign entry not planted")
        self.assertFalse((backup / "a_dir").exists(),
                         "partial precreation entries leaked")
        self.assertEqual(
            (backup / "z_dir" / "f_z.txt").read_bytes(),
            b"foreign-bytes",
            "abort deleted the foreign entry")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_rename_noreplace_falls_back_when_detection_fails(self):
        # Round 23 (Sol r22 defect 3): renameat2
        # capability detection fails before any errno
        # exists — the loader raises OSError, or the
        # syscall symbol is missing (AttributeError).
        # Detection failure means renameat2 is
        # unavailable: the rename falls through to the
        # exclusive mkdir claim, and a restore under
        # the same failure still surfaces the
        # diagnostic naming the quarantined tree.
        # (Round 22 let both failures escape before the
        # errno dispatch; AttributeError also bypassed
        # the restore diagnostics.)
        source = self.root / "rename-source"
        destination = self.root / "rename-destination"
        source.mkdir()
        (source / "entry.txt").write_bytes(b"payload")
        with mock.patch.object(ctypes, "CDLL",
                               side_effect=OSError("loader failed")):
            ConsentFixture._rename_noreplace(source, destination)
        self.assertEqual((destination / "entry.txt").read_bytes(),
                         b"payload")
        self.assertFalse(source.exists())

        class NoSyscall:
            def __getattr__(self, name):
                raise AttributeError(name)

        source2 = self.root / "rename-source-2"
        destination2 = self.root / "rename-destination-2"
        source2.mkdir()
        (source2 / "entry.txt").write_bytes(b"payload-2")
        with mock.patch.object(ctypes, "CDLL", return_value=NoSyscall()):
            ConsentFixture._rename_noreplace(source2, destination2)
        self.assertEqual((destination2 / "entry.txt").read_bytes(),
                         b"payload-2")
        self.assertFalse(source2.exists())

        trash = self.root / "quarantined-tree"
        trash.mkdir()
        (trash / "entry.txt").write_bytes(b"payload-3")
        occupied = self.root / "occupied-backup"
        occupied.mkdir()
        (occupied / "foreign.txt").write_bytes(b"foreign")
        with mock.patch.object(ctypes, "CDLL", return_value=NoSyscall()):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._restore_quarantine(trash, occupied)
        self.assertIn(str(trash), str(raised.exception),
                      "restore failure lost the tree location")
        self.assertEqual((trash / "entry.txt").read_bytes(),
                         b"payload-3")
        self.assertEqual((occupied / "foreign.txt").read_bytes(),
                         b"foreign")

    def test_receipt_rewritten_in_place_during_closing_fails(self):
        # Round 23 (Sol r22 defect 4): the receipt is
        # rewritten in place — same inode, same length
        # — after its unit in the first post-listing
        # scan, while the witness is being checked.
        # The directory bracket cannot observe an
        # in-place rewrite, so the closing
        # verification runs three rotations, each
        # ending with a different file's unit: a later
        # rotation re-reads the receipt, observes the
        # changed signature, and fails confirmation.
        # (Round 22's single closing scan returned
        # True without re-observing the receipt.)
        self.complete_trial()
        self.fx._record_revocation_marker(SESSION_ID, "car")
        self.assertTrue(self.fx._role_revocation_durable(SESSION_ID, "car"))
        state_dir = self.root / "pilot" / "state"
        receipt = state_dir / f"{SESSION_ID}.revoked-car.durable.synced"
        receipt_bytes = receipt.read_bytes()
        receipt_ino = receipt.stat().st_ino
        real_fsync_dir = ConsentFixture._fsync_dir
        real_signature = ConsentFixture._evidence_entry_signature
        armed = []
        witness_reads = []
        rewritten = []

        def arming_fsync_dir(path):
            result = real_fsync_dir(path)
            if Path(path) == state_dir:
                armed.append(True)
            return result

        def rewrite_receipt_during_closing(path):
            signature = real_signature(path)
            if armed and Path(path).name.endswith(".durable"):
                witness_reads.append(True)
                # Post-sync scans: forward (witness reads
                # 1-2), reverse (3-4), then the first
                # post-listing scan checks receipt, then
                # witness (read 5) — rewrite the receipt
                # in place there, after its own unit in
                # that scan already passed.
                if len(witness_reads) == 5 and not rewritten:
                    rewritten.append(True)
                    mutated = bytearray(receipt_bytes)
                    mutated[len(mutated) // 2] ^= 0x01
                    with open(receipt, "r+b") as stream:
                        stream.write(bytes(mutated))
                    bumped = receipt.stat().st_mtime_ns + 1_000_000_000
                    os.utime(receipt, ns=(bumped, bumped))
            return signature

        with mock.patch.object(ConsentFixture, "_fsync_dir",
                               staticmethod(arming_fsync_dir)), \
                mock.patch.object(
                    ConsentFixture, "_evidence_entry_signature",
                    staticmethod(rewrite_receipt_during_closing)):
            self.assertFalse(
                self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
                "receipt rewritten in place during closing "
                "still confirmed")
        self.assertTrue(armed, "directory sync arming not exercised")
        self.assertTrue(rewritten, "in-place rewrite not exercised")
        self.assertEqual(receipt.stat().st_ino, receipt_ino,
                         "rewrite replaced the inode; not in place")
        with open(receipt, "r+b") as stream:
            stream.write(receipt_bytes)
        self.assertTrue(
            self.fx._role_revocation_durable_confirmed(SESSION_ID, "car"),
            "fresh confirmation over restored evidence did not confirm")

    def test_reused_inode_replacement_preserved_by_signature(self):
        # Round 24 (Sol r23 defect 1): after the fill
        # writes trace.jsonl, a writer unlinks it and
        # recreates a foreign file at the same path.
        # Inode reuse is simulated by reporting the
        # attempt file's original (st_dev, st_ino) for
        # the recreated path while keeping its real
        # size and times: the inode number matches the
        # record, but the full signature and content
        # digest do not. The sweep must fail the copy
        # closed and abort cleanup must preserve the
        # foreign file. (Round 23 compared only
        # (st_dev, st_ino) in the sweep and cleanup, so
        # the recycled inode passed both and cleanup
        # deleted the foreign file.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        trace = backup / "trace.jsonl"
        real_open = os.open
        real_utime = os.utime
        real_lstat = os.lstat
        trace_fd = []
        original_identity = []
        replaced = []

        def open_recording_trace(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if (flags & os.O_EXCL) and Path(path).name == "trace.jsonl" \
                    and not trace_fd:
                trace_fd.append(fd)
                held = os.fstat(fd)
                original_identity.append((held.st_dev, held.st_ino))
            return fd

        def utime_then_replace(path, *args, **kwargs):
            result = real_utime(path, *args, **kwargs)
            if trace_fd and path == trace_fd[0] and not replaced:
                replaced.append(True)
                os.unlink(trace)
                trace.write_bytes(b"foreign-recreated-bytes")
                self._plant_pending_marker(SESSION_ID, "car")
            return result

        def lstat_with_reused_inode(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            # The recreated entry keeps the recycled
            # inode at the canonical path and under the
            # abort quarantine rename alike.
            if replaced and Path(path).name == "trace.jsonl" \
                    and str(backup.parent) in str(path):
                fake = types.SimpleNamespace(**{
                    field: getattr(result, field)
                    for field in dir(result)
                    if field.startswith("st_")})
                fake.st_dev, fake.st_ino = original_identity[0]
                return fake
            return result

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(os, "open", open_recording_trace), \
                mock.patch.object(os, "utime", utime_then_replace), \
                mock.patch.object(os, "lstat", lstat_with_reused_inode):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(replaced, "inode-reuse replacement not exercised")
        self.assertEqual(trace.read_bytes(), b"foreign-recreated-bytes",
                         "sweep accepted or abort deleted the "
                         "recreated foreign file")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_fstat_failure_at_placeholder_creation_discards_cleanly(self):
        # Round 24 (Sol r23 defect 2): os.fstat fails
        # on the trace.jsonl placeholder descriptor at
        # precreation. The descriptor is registered
        # for cleanup in the same step as its
        # exclusive open and the identity falls back
        # to lstat, so the copy proceeds, the
        # withdrawal abort discards the whole backup,
        # and no descriptor leaks. (Round 23 sampled
        # fstat before registering the descriptor: the
        # failure leaked the fd and left the
        # placeholder untracked, so cleanup preserved
        # it as foreign.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_open = os.open
        real_fstat = os.fstat
        trace_fd = []
        failed = []

        def open_recording_trace(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if (flags & os.O_EXCL) and Path(path).name == "trace.jsonl" \
                    and not trace_fd:
                trace_fd.append(fd)
                self._plant_pending_marker(SESSION_ID, "car")
            return fd

        def fstat_failing_once(fd):
            if trace_fd and fd == trace_fd[0] and not failed:
                failed.append(True)
                raise OSError("fstat failed")
            return real_fstat(fd)

        def runner(path):
            return capture_inputs(path)

        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(os, "open", open_recording_trace), \
                mock.patch.object(os, "fstat", fstat_failing_once):
            result = self.fx.start_trial(SESSION_ID, runner)
        fds_after = len(os.listdir("/proc/self/fd"))
        self.assertTrue(failed, "fstat failure not exercised")
        self.assertEqual(result, "refused_revoked")
        self.assertEqual(fds_after, fds_before,
                         "placeholder descriptor leaked")
        self.assertFalse(backup.exists(),
                         "fstat-failure placeholder survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_fstat_failure_at_late_source_creation_discards_cleanly(self):
        # Round 24 (Sol r23 defect 2): a source entry
        # appears after the precreation walk, so the
        # copy callback creates it exclusively in its
        # late-source branch — and os.fstat fails on
        # that descriptor. Registration precedes
        # sampling there too, so the copy proceeds
        # and the withdrawal abort discards the whole
        # backup with no descriptor leak. (Round 23
        # fstat'd before the try/finally that closes
        # the descriptor: the failure leaked the fd
        # and left the placeholder untracked.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        recording = self.root / "pilot" / SESSION_ID / "recording"
        real_open = os.open
        real_fstat = os.fstat
        real_scandir = os.scandir
        recording_scans = []
        late_fd = []
        failed = []

        def scandir_adding_late_source(path="."):
            if str(path) == str(recording):
                recording_scans.append(True)
                if len(recording_scans) == 2:
                    (recording / "late.txt").write_bytes(b"late-bytes")
            return real_scandir(path)

        def open_recording_late(path, flags, mode=0o777, *, dir_fd=None):
            fd = real_open(path, flags, mode, dir_fd=dir_fd)
            if (flags & os.O_EXCL) and Path(path).name == "late.txt" \
                    and not late_fd:
                late_fd.append(fd)
                self._plant_pending_marker(SESSION_ID, "car")
            return fd

        def fstat_failing_once(fd):
            if late_fd and fd == late_fd[0] and not failed:
                failed.append(True)
                raise OSError("fstat failed")
            return real_fstat(fd)

        def runner(path):
            return capture_inputs(path)

        fds_before = len(os.listdir("/proc/self/fd"))
        with mock.patch.object(os, "scandir", scandir_adding_late_source), \
                mock.patch.object(os, "open", open_recording_late), \
                mock.patch.object(os, "fstat", fstat_failing_once):
            result = self.fx.start_trial(SESSION_ID, runner)
        fds_after = len(os.listdir("/proc/self/fd"))
        self.assertTrue(failed, "late-source fstat failure not exercised")
        self.assertEqual(result, "refused_revoked")
        self.assertEqual(fds_after, fds_before,
                         "late-source descriptor leaked")
        self.assertFalse(backup.exists(),
                         "late-source placeholder survived abort")
        self.assertFalse(recording.exists(),
                         "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_replacement_directory_between_mkdir_and_open_never_adopted(self):
        # Round 25 (Sol r24 defect 1): the attempt
        # mkdirs nested/, samples it, and a foreign
        # directory replaces it before the holding
        # open. The opened directory must be verified
        # against the mkdir sample: the replacement is
        # foreign, never held or recorded, the copy
        # fails closed, and abort cleanup preserves
        # the replacement with its foreign content.
        # (Round 24 overwrote the mkdir sample with
        # the opened directory's signature, adopting
        # the replacement as attempt-owned; the sweep
        # accepted it and the trial completed.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        nested = backup / "nested"
        real_open = os.open
        replaced = []
        replacement_identity = []

        def open_replacing_directory(path, flags, mode=0o777, *,
                                     dir_fd=None):
            if (flags & os.O_DIRECTORY) and Path(path) == nested \
                    and not replaced:
                replaced.append(True)
                os.rmdir(nested)
                os.mkdir(nested)
                (nested / "foreign.txt").write_bytes(b"foreign-bytes")
                replacement_identity.append(
                    (nested.stat().st_dev, nested.stat().st_ino))
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def runner(path):
            sources = capture_inputs(path)
            extra_dir = Path(path) / "nested"
            extra_dir.mkdir()
            (extra_dir / "extra.txt").write_bytes(b"nested-bytes")
            return sources

        with mock.patch.object(os, "open", open_replacing_directory):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(replaced, "directory replacement not exercised")
        self.assertTrue(nested.is_dir(),
                        "abort cleanup removed the replacement "
                        "directory")
        self.assertEqual((nested.stat().st_dev, nested.stat().st_ino),
                         replacement_identity[0],
                         "replacement directory was substituted")
        self.assertEqual((nested / "foreign.txt").read_bytes(),
                         b"foreign-bytes",
                         "abort deleted foreign content in the "
                         "replacement directory")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_parent_replaced_before_refresh_never_recorded_owned(self):
        # Round 25 (Sol r24 defect 1): nested/ is
        # replaced after its subdir is created, before
        # the parent-signature refresh that follows.
        # The refresh samples through the held parent
        # descriptor and requires the path to still
        # name the held inode, so the replacement is
        # never recorded as attempt-owned; the copy
        # then fails in precreation and abort cleanup
        # preserves the replacement directory while
        # discarding the attempt's own entries.
        # (Round 24 refreshed from a pathname sample,
        # recording the replacement's signature as
        # owned; cleanup verified it and rmdir'd the
        # foreign directory once empty.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        nested = backup / "nested"
        moved = self.root / "moved-nested"
        real_lstat = os.lstat
        nested_lstats = []
        replaced = []
        replacement_identity = []

        def lstat_replacing_parent(path, *args, **kwargs):
            if Path(path) == nested:
                nested_lstats.append(True)
                # First lstat: the mkdir sample. Second:
                # the parent refresh after subdir
                # creation — replace the parent there.
                if len(nested_lstats) == 2 and not replaced:
                    replaced.append(True)
                    os.rename(nested, moved)
                    os.mkdir(nested)
                    replacement_identity.append(
                        (nested.stat().st_dev, nested.stat().st_ino))
            return real_lstat(path, *args, **kwargs)

        def runner(path):
            sources = capture_inputs(path)
            sub_dir = Path(path) / "nested" / "subdir"
            sub_dir.mkdir(parents=True)
            (Path(path) / "nested" / "extra.txt").write_bytes(
                b"nested-bytes")
            (sub_dir / "zzz.txt").write_bytes(b"deep-bytes")
            return sources

        with mock.patch.object(os, "lstat", lstat_replacing_parent):
            with self.assertRaises(OSError):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(replaced, "parent replacement not exercised")
        self.assertTrue(nested.is_dir(),
                        "abort cleanup removed the replacement "
                        "parent directory")
        self.assertEqual((nested.stat().st_dev, nested.stat().st_ino),
                         replacement_identity[0],
                         "replacement parent was substituted")
        self.assertFalse((nested / "extra.txt").exists(),
                         "attempt placeholder survived abort")
        self.assertFalse((backup / ".opg-attempt-owner").exists(),
                         "attempt owner marker survived abort")
        self.assertFalse(
            (self.root / "pilot" / SESSION_ID / "recording").exists(),
            "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_failed_copy_copystat_directory_still_discarded(self):
        # Round 25 (Sol r24 defect 2): a child fill
        # raises OSError; copytree collects it and
        # still runs copystat on nested/, changing its
        # recorded times before raising. The failure
        # path refreshes created-directory records
        # from their held descriptors, so abort
        # cleanup still recognizes nested/ as the
        # attempt's own and discards the whole backup.
        # (Round 24 refreshed only files: the stale
        # directory signature failed cleanup's first
        # phase and the attempt's own directory
        # survived as foreign.)
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        recording = self.root / "pilot" / SESSION_ID / "recording"
        real_lstat = os.lstat
        failed = []

        def lstat_failing_source(path, *args, **kwargs):
            if Path(path) == recording / "nested" / "extra.txt" \
                    and not failed:
                failed.append(True)
                raise OSError("source entry vanished")
            return real_lstat(path, *args, **kwargs)

        def runner(path):
            sources = capture_inputs(path)
            extra_dir = Path(path) / "nested"
            extra_dir.mkdir()
            (extra_dir / "extra.txt").write_bytes(b"nested-bytes")
            (extra_dir / "other.txt").write_bytes(b"other-bytes")
            old = 1_600_000_000_000_000_000
            os.utime(extra_dir, ns=(old, old))
            return sources

        with mock.patch.object(os, "lstat", lstat_failing_source):
            with self.assertRaises(shutil.Error):
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(failed, "child fill failure not exercised")
        self.assertFalse(backup.exists(),
                         "attempt-created directory survived "
                         "abort as foreign")
        self.assertFalse(recording.exists(),
                         "aborted capture left its recording behind")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_phase_two_file_replacement_reported_as_foreign(self):
        # Round 25 (Sol r24 defect 3): trace.jsonl
        # verifies in cleanup's first phase and is
        # replaced before its second-phase removal.
        # The re-verification preserves it, and the
        # foreign report names it. (Round 24 left the
        # path in the owned set, so the report omitted
        # it and the caller surfaced a bare ENOTEMPTY
        # from the quarantine root.)
        trash = self.root / "phase-two-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_digest = ConsentFixture._descriptor_digest
        replaced = []

        def digest_then_replace(fd):
            result = real_digest(fd)
            if not replaced:
                replaced.append(True)
                target.unlink()
                target.write_bytes(b"foreign-replacement-bytes")
                bumped = target.stat().st_mtime_ns + 1_000_000_000
                os.utime(target, ns=(bumped, bumped))
            return result

        with mock.patch.object(ConsentFixture, "_descriptor_digest",
                               staticmethod(digest_then_replace)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(replaced, "phase-two replacement not exercised")
        self.assertEqual(foreign, ["trace.jsonl"],
                         "phase-two replacement omitted from "
                         "the foreign report")
        self.assertEqual(target.read_bytes(),
                         b"foreign-replacement-bytes",
                         "cleanup deleted the phase-two "
                         "replacement")

    def test_phase_two_recycled_directory_preserved_and_reported(self):
        # Round 25 (Sol r24 defect 3): nested/
        # verifies in cleanup's first phase; after its
        # child is removed, a foreign directory takes
        # its place reporting the same device and
        # inode (simulated recycling) with its own
        # times. Directory removal re-verifies the
        # full signature against the held descriptor
        # immediately before rmdir, so the recycled
        # directory is preserved and reported.
        # (Round 24 re-checked only device, inode, and
        # type, and rmdir'd the foreign directory.)
        trash = self.root / "phase-two-dir-trash"
        trash.mkdir()
        nested = trash / "nested"
        nested.mkdir()
        extra = nested / "extra.txt"
        extra.write_bytes(b"nested-bytes")
        created_entries = {
            "nested": (
                ConsentFixture._entry_signature(os.lstat(nested)), None),
            "nested/extra.txt": (
                ConsentFixture._entry_signature(os.lstat(extra)),
                hashlib.sha256(b"nested-bytes").hexdigest()),
        }
        original_identity = (nested.stat().st_dev, nested.stat().st_ino)
        real_unlink = os.unlink
        real_lstat = os.lstat
        replaced = []
        replacement_identity = []

        def unlink_then_replace(path, *args, **kwargs):
            # Round 27: the verified child is removed
            # through removal staging, so the
            # replacement lands after the staged
            # unlink (the child's path is already
            # vacated by the staging rename).
            result = real_unlink(path, *args, **kwargs)
            target = Path(path)
            dir_fd = kwargs.get("dir_fd")
            if dir_fd is not None and not target.is_absolute():
                target = Path(os.readlink(
                    f"/proc/self/fd/{dir_fd}")) / target
            if ".stage" in target.parent.name and not replaced:
                replaced.append(True)
                nested.rmdir()
                nested.mkdir()
                fresh = real_stat(nested)
                replacement_identity.append(
                    (fresh.st_dev, fresh.st_ino))
                bumped = fresh.st_mtime_ns + 5_000_000_000
                os.utime(nested, ns=(bumped, bumped))
            return result

        def stat_with_recycled_inode(path, *args, **kwargs):
            result = real_stat(path, *args, **kwargs)
            if replaced and (Path(path) == nested
                             or path == nested.name):
                fake = types.SimpleNamespace(**{
                    field: getattr(result, field)
                    for field in dir(result)
                    if field.startswith("st_")})
                fake.st_dev, fake.st_ino = original_identity
                return fake
            return result

        real_stat = os.stat
        with mock.patch.object(os, "unlink",
                               unlink_then_replace), \
                mock.patch.object(os, "lstat",
                                  stat_with_recycled_inode), \
                mock.patch.object(os, "stat",
                                  stat_with_recycled_inode):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(replaced, "directory replacement not exercised")
        self.assertIn("nested", foreign,
                      "recycled directory omitted from the "
                      "foreign report")
        self.assertTrue(nested.is_dir(),
                        "cleanup removed the recycled directory")
        self.assertEqual((nested.stat().st_dev, nested.stat().st_ino),
                         replacement_identity[0],
                         "recycled directory was substituted")
        self.assertFalse(extra.exists(),
                         "attempt-created child survived cleanup")

    def test_recreated_at_removed_path_reported_as_foreign(self):
        # Round 26 (Sol r25 defect 1): a foreign entry
        # recreated at a path cleanup just removed was
        # skipped by the final walk because the path
        # stayed in the owned set — the report named
        # only the parent (nested case) or nothing at
        # all (top-level case, surfacing as a bare
        # ENOTEMPTY from the quarantine root). Removal
        # now consumes ownership, so the recreated
        # entry is named.
        real_unlink = os.unlink
        for label, nested_case in (("top", False), ("nested", True)):
            trash = self.root / f"recreated-{label}-trash"
            trash.mkdir()
            if nested_case:
                parent = trash / "nested"
                parent.mkdir()
            else:
                parent = trash
            target = parent / "trace.jsonl"
            target.write_bytes(b"attempt-bytes")
            created_entries = {
                target.relative_to(trash).as_posix(): (
                    ConsentFixture._entry_signature(
                        os.lstat(target)),
                    hashlib.sha256(b"attempt-bytes").hexdigest()),
            }
            if nested_case:
                created_entries["nested"] = (
                    ConsentFixture._entry_signature(
                        os.lstat(parent)), None)
            recreated = []

            def unlink_then_recreate(path, *args, **kwargs):
                # Round 27: removal unlinks the staged
                # entry; the recreation lands at the
                # vacated original path right after.
                result = real_unlink(path, *args, **kwargs)
                resolved = Path(path)
                dir_fd = kwargs.get("dir_fd")
                if dir_fd is not None and not resolved.is_absolute():
                    resolved = Path(os.readlink(
                        f"/proc/self/fd/{dir_fd}")) / resolved
                if ".stage" in resolved.parent.name \
                        and not recreated:
                    recreated.append(True)
                    target.write_bytes(b"recreated-foreign-bytes")
                return result

            with mock.patch.object(os, "unlink",
                                   unlink_then_recreate):
                foreign = ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
            self.assertTrue(recreated,
                            "recreation after removal not exercised")
            self.assertIn(
                target.relative_to(trash).as_posix(), foreign,
                "entry recreated at a removed path omitted "
                "from the foreign report")
            if nested_case:
                self.assertIn("nested", foreign)
            self.assertEqual(target.read_bytes(),
                             b"recreated-foreign-bytes",
                             "cleanup deleted the recreated entry")

    def test_verified_file_replaced_by_directory_preserved(self):
        # Round 26 (Sol r25 defect 2): trace.jsonl
        # verifies in cleanup's second phase and is
        # replaced by a directory holding a child
        # before removal. The round-25 pathname
        # dispatch re-checked the type after
        # verification and recursively deleted the
        # substituted subtree. Removal is now a
        # nonrecursive unlink, which fails closed on
        # a directory: the subtree is preserved and
        # reported.
        trash = self.root / "dir-swap-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_digest = ConsentFixture._descriptor_digest
        digest_calls = []
        swapped = []

        def digest_then_swap_dir(fd):
            result = real_digest(fd)
            digest_calls.append(True)
            if len(digest_calls) == 2 and not swapped:
                # Second-phase verification has read the
                # verified file's digest; substitute a
                # directory before removal runs.
                swapped.append(True)
                target.unlink()
                target.mkdir()
                (target / "child.txt").write_bytes(
                    b"foreign-child-bytes")
            return result

        with mock.patch.object(ConsentFixture, "_descriptor_digest",
                               staticmethod(digest_then_swap_dir)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(swapped, "directory substitution not exercised")
        self.assertEqual((target / "child.txt").read_bytes(),
                         b"foreign-child-bytes",
                         "cleanup recursively deleted the "
                         "directory substituted for a verified file")
        self.assertEqual(sorted(foreign),
                         ["trace.jsonl", "trace.jsonl/child.txt"],
                         "substituted directory omitted from "
                         "the foreign report")

    def test_regular_file_substitution_before_removal_preserved(self):
        # Round 27 (Sol r26 defect 1): trace.jsonl
        # verifies in cleanup's second phase and is
        # replaced by a different regular file before
        # removal. The round-26 unlink by name deleted
        # the replacement on the strength of the
        # earlier verification, and the final walk
        # had nothing left to report — violating §3's
        # abort-cleanup promise to remove only
        # attempt-created entries and preserve
        # replacements. Removal is now identity-bound:
        # the verified entry is renamed no-replace
        # into attempt-owned staging, re-verified
        # there (inode, size, times, digest), and
        # unlinked only on a match; a mismatch is
        # renamed back and preserved.
        trash = self.root / "file-swap-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_digest = ConsentFixture._descriptor_digest
        digest_calls = []
        swapped = []

        def digest_then_swap_file(fd):
            result = real_digest(fd)
            digest_calls.append(True)
            if len(digest_calls) == 2 and not swapped:
                # Second-phase verification has read the
                # verified file's digest; substitute a
                # different regular file before removal.
                swapped.append(True)
                target.unlink()
                target.write_bytes(b"foreign-regular-bytes")
            return result

        with mock.patch.object(ConsentFixture, "_descriptor_digest",
                               staticmethod(digest_then_swap_file)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(swapped, "file substitution not exercised")
        self.assertEqual(target.read_bytes(),
                         b"foreign-regular-bytes",
                         "cleanup deleted the regular file "
                         "substituted for a verified file")
        self.assertEqual(foreign, ["trace.jsonl"],
                         "substituted regular file omitted "
                         "from the foreign report")

    def test_staging_name_occupied_preserves_entry(self):
        # Round 27 (Sol r26 defect 1): the no-replace
        # rename into removal staging fails because
        # the staging name is occupied. Nothing may
        # be moved or deleted on that failure: the
        # entry stays at its path, preserved and
        # reported, with its bytes intact.
        self.assertTrue(
            hasattr(ConsentFixture, "_rename_noreplace_at"),
            "identity-bound staging rename not implemented")
        trash = self.root / "staging-occupied-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        rename_calls = []
        real_rename_at = ConsentFixture._rename_noreplace_at

        def rename_name_taken(cls, src_fd, src_name,
                              dst_fd, dst_name):
            # Only the staging-entry name is
            # occupied; teardown's claim rename to
            # its unique name proceeds normally.
            if dst_name.startswith("e"):
                rename_calls.append(True)
                raise FileExistsError(
                    errno.EEXIST, "staging name occupied")
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_name_taken)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(rename_calls,
                        "staging rename not attempted")
        self.assertEqual(target.read_bytes(), b"attempt-bytes",
                         "entry moved or deleted after the "
                         "staging rename failed no-replace")
        self.assertEqual(foreign, ["trace.jsonl"],
                         "entry preserved after staging "
                         "rename failure omitted from the "
                         "foreign report")

    def test_staging_restore_blocked_preserves_in_staging(self):
        # Round 27 (Sol r26 defect 1): the staged
        # entry fails re-verification (a substituted
        # regular file was renamed into staging) and
        # the original name is reoccupied before the
        # restore rename. The entry is preserved in
        # staging — never deleted, never renamed
        # over the occupant — and the report names
        # its staging location.
        trash = self.root / "staging-blocked-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_digest = ConsentFixture._descriptor_digest
        real_rename_at = ConsentFixture._rename_noreplace_at
        digest_calls = []
        swapped = []
        reoccupied = []

        def digest_then_swap_file(fd):
            result = real_digest(fd)
            digest_calls.append(True)
            if len(digest_calls) == 2 and not swapped:
                swapped.append(True)
                target.unlink()
                target.write_bytes(b"foreign-regular-bytes")
            return result

        def rename_then_reoccupy(cls, src_fd, src_name,
                                 dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if not reoccupied:
                reoccupied.append(True)
                target.write_bytes(b"occupant-bytes")
            return result

        with mock.patch.object(ConsentFixture, "_descriptor_digest",
                               staticmethod(digest_then_swap_file)), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(rename_then_reoccupy)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(swapped and reoccupied,
                        "staging restore block not exercised")
        self.assertEqual(target.read_bytes(), b"occupant-bytes",
                         "restore renamed over the occupant")
        staging = trash.with_name(trash.name + ".stage")
        staged = list(staging.iterdir())
        self.assertEqual(len(staged), 1,
                         "mismatched entry not preserved in "
                         "staging")
        self.assertEqual(staged[0].read_bytes(),
                         b"foreign-regular-bytes",
                         "staged entry bytes altered")
        self.assertTrue(
            any("trace.jsonl" in entry
                and "removal staging" in entry
                for entry in foreign),
            f"staging location not named in report: {foreign}")

    def test_interrupt_after_forward_staging_rename_restores(self):
        # Round 28 (Sol r27 defect 1): the forward
        # rename into removal staging completes and
        # a KeyboardInterrupt lands before the
        # bookkeeping records the staged entry. The
        # recovery handler must still see the entry
        # as mid-staging, rename it back to its
        # path, and let the interruption propagate
        # — never strand the entry in staging with
        # no diagnostic naming its location.
        trash = self.root / "staging-interrupt-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_rename_at = ConsentFixture._rename_noreplace_at
        interrupted = []

        def rename_then_interrupt(cls, src_fd, src_name,
                                  dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if not interrupted:
                interrupted.append(True)
                raise KeyboardInterrupt
            return result

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_then_interrupt)):
            with self.assertRaises(KeyboardInterrupt):
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(interrupted,
                        "forward staging rename not exercised")
        self.assertEqual(target.read_bytes(), b"attempt-bytes",
                         "entry stranded in staging after "
                         "interruption following the forward "
                         "rename")
        staging = trash.with_name(trash.name + ".stage")
        self.assertFalse(staging.exists(),
                         "staging directory left behind after "
                         "interruption recovery")

    def test_interrupt_during_staging_rename_back_names_location(self):
        # Round 28 (Sol r27 defect 1): the staged
        # entry fails re-verification and every
        # rename-back attempt is interrupted. The
        # entry stays preserved in staging and the
        # raised diagnostic must name its staging
        # location instead of letting the
        # interruption escape silently.
        trash = self.root / "staging-rename-back-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_digest = ConsentFixture._descriptor_digest
        real_rename_at = ConsentFixture._rename_noreplace_at
        digest_calls = []
        swapped = []
        rename_back_attempts = []

        def digest_then_swap_file(fd):
            result = real_digest(fd)
            digest_calls.append(True)
            if len(digest_calls) == 2 and not swapped:
                swapped.append(True)
                target.unlink()
                target.write_bytes(b"foreign-regular-bytes")
            return result

        def rename_interrupt_back(cls, src_fd, src_name,
                                  dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                rename_back_attempts.append(True)
                raise KeyboardInterrupt
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(ConsentFixture, "_descriptor_digest",
                               staticmethod(digest_then_swap_file)), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(rename_interrupt_back)):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(swapped and rename_back_attempts,
                        "interrupted rename-back not exercised")
        staging = trash.with_name(trash.name + ".stage")
        staged = list(staging.iterdir())
        self.assertEqual(len(staged), 1,
                         "entry not preserved in staging after "
                         "interrupted rename-back")
        self.assertEqual(staged[0].read_bytes(),
                         b"foreign-regular-bytes",
                         "staged entry bytes altered")
        self.assertIn(str(staged[0]), str(raised.exception),
                      "staging location not named in the "
                      "diagnostic after interrupted rename-back")

    def test_staging_teardown_preserves_substitute_directory(self):
        # Round 28 (Sol r27 defect 2): after the
        # staged entry is unlinked, the claimed
        # staging directory is moved aside and an
        # empty replacement installed at its path.
        # Teardown must verify the pathname still
        # names the claimed directory before any
        # rmdir: the replacement is another
        # writer's directory and is preserved and
        # reported, never removed.
        trash = self.root / "staging-teardown-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        staging = trash.with_name(trash.name + ".stage")
        moved_aside = trash.with_name(trash.name + ".stage-moved")
        real_unlink = os.unlink
        substituted = []

        def unlink_then_substitute_staging(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if kwargs.get("dir_fd") is not None \
                    and not substituted:
                substituted.append(True)
                os.rename(staging, moved_aside)
                staging.mkdir()
            return result

        with mock.patch("os.unlink", unlink_then_substitute_staging):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(substituted,
                        "staging substitution not exercised")
        self.assertTrue(staging.is_dir(),
                        "teardown removed the substitute "
                        "staging directory")
        self.assertTrue(moved_aside.is_dir(),
                        "claimed staging directory lost")
        self.assertTrue(
            any("removal staging" in entry for entry in foreign),
            f"staging substitution not reported: {foreign}")

    def _staging_recovery_fixture(self, label):
        trash = self.root / label
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        return trash, target, created_entries

    def test_double_interrupt_in_staging_recovery_names_location(self):
        # Round 29 (Sol r28 defect 1): the forward
        # rename completes, an interruption lands,
        # the rename-back fails, and a second
        # interruption hits the recovery stat that
        # decides whether the entry is stranded.
        # The raised diagnostic must still name
        # the staging location; the second
        # interrupt must not escape before the
        # leftover scan.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-double-interrupt-trash"))
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_stat = os.stat
        interrupted = []
        stat_interrupted = []

        def rename_forward_then_interrupt(cls, src_fd, src_name,
                                          dst_fd, dst_name):
            if dst_name.startswith("e"):
                result = real_rename_at(src_fd, src_name,
                                        dst_fd, dst_name)
                interrupted.append(True)
                raise KeyboardInterrupt
            raise OSError(errno.EIO, "rename-back failed")

        def stat_then_interrupt(path, *args, **kwargs):
            if path == "e0" and kwargs.get("dir_fd") is not None:
                stat_interrupted.append(True)
                raise KeyboardInterrupt
            return real_stat(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_forward_then_interrupt)), \
                mock.patch("os.stat", stat_then_interrupt):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(interrupted and stat_interrupted,
                        "double interruption not exercised")
        staging = trash.with_name(trash.name + ".stage")
        staged = staging / "e0"
        self.assertEqual(staged.read_bytes(), b"attempt-bytes",
                         "staged entry lost after double "
                         "interruption")
        self.assertIn(str(staged), str(raised.exception),
                      "staging location not named after "
                      "double interruption")

    def test_recovery_stat_eio_is_not_absence_proof(self):
        # Round 29 (Sol r28 defect 1): only
        # FileNotFoundError proves the staged name
        # is gone. A recovery stat failing with
        # EIO leaves the entry's state unknown, so
        # recovery must name the staging location
        # instead of treating the entry as
        # restored.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-stat-eio-trash"))
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_stat = os.stat
        stat_failed = []

        def rename_forward_then_interrupt(cls, src_fd, src_name,
                                          dst_fd, dst_name):
            if dst_name.startswith("e"):
                result = real_rename_at(src_fd, src_name,
                                        dst_fd, dst_name)
                raise KeyboardInterrupt
            raise OSError(errno.EIO, "rename-back failed")

        def stat_eio(path, *args, **kwargs):
            if path == "e0" and kwargs.get("dir_fd") is not None:
                stat_failed.append(True)
                raise OSError(errno.EIO, "recovery stat failed")
            return real_stat(path, *args, **kwargs)

        def listdir_unavailable(path=None, *args, **kwargs):
            # The leftover scan cannot rescue the
            # false absence conclusion: with the
            # scan unavailable, only the recovery
            # handler's own accounting can name
            # the staged location.
            raise OSError(errno.EIO, "staging scan unavailable")

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_forward_then_interrupt)), \
                mock.patch("os.stat", stat_eio), \
                mock.patch("os.listdir", listdir_unavailable):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(stat_failed,
                        "recovery stat failure not exercised")
        staging = trash.with_name(trash.name + ".stage")
        staged = staging / "e0"
        self.assertEqual(staged.read_bytes(), b"attempt-bytes",
                         "staged entry lost after recovery "
                         "stat EIO")
        self.assertIn(str(staged), str(raised.exception),
                      "staging location not named after "
                      "recovery stat EIO")

    def test_staging_claim_open_failure_names_leftovers(self):
        # Round 29 (Sol r28 defect 2): the staging
        # claim's open fails after the exclusive
        # mkdir, with a foreign leftover already
        # inside the candidate directory. Round 67:
        # the candidate directory is recorded in the
        # ledger before the open attempt, so
        # exception-path reporting names the
        # surviving directory itself even though no
        # staging descriptor was held; the foreign
        # name inside it is not a diagnostic
        # location.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-claim-open-trash"))
        staging = trash.with_name(trash.name + ".stage")
        real_open = os.open
        claim_failed = []

        def open_then_fail_claim(path, flags, *args, **kwargs):
            if str(path) == str(staging) \
                    and flags & os.O_DIRECTORY \
                    and not claim_failed:
                claim_failed.append(True)
                (staging / "e0").write_bytes(b"leftover-bytes")
                raise PermissionError(
                    errno.EACCES, "denied", str(staging))
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("os.open", open_then_fail_claim):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(claim_failed,
                        "staging claim open failure not "
                        "exercised")
        self.assertEqual((staging / "e0").read_bytes(),
                         b"leftover-bytes",
                         "staging leftover altered after "
                         "claim open failure")
        # Round 67: the established staging directory
        # itself is named from its ledger record; the
        # foreign name inside it is preserved on disk
        # but never named as a diagnostic location.
        self.assertIn(str(staging),
                      str(raised.exception),
                      "staging directory not named after "
                      "claim open failure")
        self.assertNotIn(str(staging / "e0"),
                         str(raised.exception),
                         "foreign staging name named after "
                         "claim open failure")

    def test_staging_teardown_swap_after_sample_preserved(self):
        # Round 29 (Sol r28 defect 3): the staging
        # pathname is swapped immediately after
        # teardown's identity sample. Teardown
        # claims the directory entry by a
        # no-replace rename to a teardown-unique
        # name and verifies the renamed
        # directory's identity before removing
        # it, so the substitute installed after
        # the sample is renamed back and
        # preserved, never removed.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-teardown-swap-trash"))
        staging = trash.with_name(trash.name + ".stage")
        moved_aside = trash.with_name(trash.name + ".stage-moved")
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_lstat = os.lstat
        real_unlink = os.unlink
        unlinked = []
        swapped = []

        def swap_staging():
            swapped.append(True)
            os.rename(staging, moved_aside)
            staging.mkdir()

        def unlink_marking(path, *args, **kwargs):
            result = real_unlink(path, *args, **kwargs)
            if kwargs.get("dir_fd") is not None:
                unlinked.append(True)
            return result

        def lstat_then_swap(path, *args, **kwargs):
            result = real_lstat(path, *args, **kwargs)
            if str(path) == str(staging) and unlinked \
                    and not swapped:
                swap_staging()
            return result

        def rename_swap_at_teardown(cls, src_fd, src_name,
                                    dst_fd, dst_name):
            if ".teardown" in dst_name and not swapped:
                swap_staging()
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch("os.unlink", unlink_marking), \
                mock.patch("os.lstat", lstat_then_swap), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(rename_swap_at_teardown)):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(swapped,
                        "post-sample staging swap not "
                        "exercised")
        self.assertTrue(staging.is_dir(),
                        "teardown removed the substitute "
                        "installed after its identity "
                        "sample")
        self.assertTrue(moved_aside.is_dir(),
                        "claimed staging directory lost")
        self.assertTrue(
            any("removal staging" in entry for entry in foreign),
            f"staging substitution not reported: {foreign}")

    def test_parent_open_failure_with_pending_error_names_late_entry(self):
        # Round 30 (Sol r29 defect 1): cleanup is
        # already raising (an interruption after
        # the forward staging rename, recovered by
        # rename-back) when teardown's parent open
        # fails, and a foreign entry arrives in
        # staging after recovery but before that
        # failed open. Reporting runs after
        # teardown, so the raised diagnostic names
        # the late entry instead of preserving it
        # silently behind the pending exception.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-parent-open-trash"))
        staging = trash.with_name(trash.name + ".stage")
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_open = os.open
        interrupted = []
        parent_failed = []

        def rename_forward_then_interrupt(cls, src_fd, src_name,
                                          dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if dst_name.startswith("e") and not interrupted:
                interrupted.append(True)
                raise KeyboardInterrupt
            return result

        def open_parent_then_fail(path, flags, *args, **kwargs):
            if str(path) == str(self.root) \
                    and flags & os.O_DIRECTORY \
                    and not parent_failed:
                parent_failed.append(True)
                (staging / "late-entry").write_bytes(
                    b"late-bytes")
                raise PermissionError(
                    errno.EACCES, "denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_forward_then_interrupt)), \
                mock.patch("os.open", open_parent_then_fail):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(interrupted and parent_failed,
                        "pending error with parent open "
                        "failure not exercised")
        self.assertEqual((staging / "late-entry").read_bytes(),
                         b"late-bytes",
                         "late staging entry altered")
        # Round 67: reporting names the established
        # staging directory behind the pending error;
        # the foreign late entry inside it is
        # preserved on disk but its name is never a
        # diagnostic location.
        self.assertIn(str(staging),
                      str(raised.exception),
                      "staging directory preserved without "
                      "being named behind the pending error")
        self.assertNotIn("late-entry",
                         str(raised.exception),
                         "foreign late entry named as a "
                         "diagnostic location")

    def test_teardown_names_exhausted_with_pending_error_named(self):
        # Round 30 (Sol r29 defect 2): every
        # teardown candidate name is occupied
        # while an exception is already pending.
        # Teardown leaves the staging pathname in
        # place, and the post-teardown diagnostic
        # names it instead of letting the pending
        # exception escape with the preserved
        # directory unreported.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-teardown-names-trash"))
        staging = trash.with_name(trash.name + ".stage")
        candidates = [
            self.root / (staging.name + f".teardown-{n}")
            for n in range(33)]
        for candidate in candidates:
            candidate.mkdir()
        real_rename_at = ConsentFixture._rename_noreplace_at
        interrupted = []

        def rename_forward_then_interrupt(cls, src_fd, src_name,
                                          dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if dst_name.startswith("e") and not interrupted:
                interrupted.append(True)
                raise KeyboardInterrupt
            return result

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_forward_then_interrupt)):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(interrupted,
                        "pending error not exercised")
        self.assertTrue(staging.is_dir(),
                        "staging directory removed despite "
                        "exhausted teardown names")
        self.assertTrue(
            all(candidate.is_dir() for candidate in candidates),
            "teardown removed an occupied candidate "
            "directory")
        self.assertIn(str(staging), str(raised.exception),
                      "staging directory preserved without "
                      "being named behind the pending error")

    def test_interrupt_during_teardown_verification_names_location(self):
        # Round 30 (Sol r29 defect 3): an
        # interruption lands during teardown's
        # identity verification of the renamed
        # staging directory. The teardown
        # candidate was recorded before the claim
        # rename, so the raised diagnostic names
        # the teardown location, and every
        # descriptor close is still attempted.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-teardown-interrupt-trash"))
        staging = trash.with_name(trash.name + ".stage")
        teardown_path = self.root / (
            staging.name + ".teardown-0")
        real_stat = os.stat
        real_open = os.open
        real_close = os.close
        verification_interrupted = []
        opened_fds = []
        closed_fds = []

        def stat_then_interrupt(path, *args, **kwargs):
            if ".teardown" in str(path) \
                    and kwargs.get("dir_fd") is not None \
                    and not verification_interrupted:
                verification_interrupted.append(True)
                raise KeyboardInterrupt
            return real_stat(path, *args, **kwargs)

        def open_tracking(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            opened_fds.append(fd)
            return fd

        def close_tracking(fd):
            closed_fds.append(fd)
            return real_close(fd)

        with mock.patch("os.stat", stat_then_interrupt), \
                mock.patch("os.open", open_tracking), \
                mock.patch("os.close", close_tracking):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(verification_interrupted,
                        "teardown verification interruption "
                        "not exercised")
        self.assertTrue(teardown_path.is_dir(),
                        "claimed staging directory lost "
                        "after teardown interruption")
        self.assertIn(str(teardown_path), str(raised.exception),
                      "teardown location not named after "
                      "verification interruption")
        self.assertTrue(opened_fds, "no descriptors opened")
        self.assertTrue(
            all(fd in closed_fds for fd in opened_fds),
            "descriptor closes skipped after teardown "
            f"interruption: opened {opened_fds}, "
            f"closed {closed_fds}")

    def test_survivor_and_reoccupied_staging_both_named(self):
        # Round 30 (Sol r29 defect 4): after the
        # teardown removal, the claimed staging
        # directory survives elsewhere in the
        # parent AND the original staging
        # pathname is reoccupied. Both locations
        # are probed and named; the survivor
        # still holds an entry, so its second
        # removal attempt preserves it.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-survivor-reoccupied-trash"))
        staging = trash.with_name(trash.name + ".stage")
        survivor = self.root / (staging.name + ".survivor")
        real_rmdir = os.rmdir
        relocated = []

        def rmdir_relocating_claimed(path, *args, **kwargs):
            if ".teardown" in str(path) \
                    and kwargs.get("dir_fd") is not None \
                    and not relocated:
                relocated.append(True)
                os.rename(path, survivor.name,
                          src_dir_fd=kwargs["dir_fd"],
                          dst_dir_fd=kwargs["dir_fd"])
                (survivor / "kept.txt").write_bytes(
                    b"survivor-bytes")
                staging.mkdir()
                return None
            return real_rmdir(path, *args, **kwargs)

        with mock.patch("os.rmdir", rmdir_relocating_claimed):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(relocated,
                        "survivor relocation not exercised")
        self.assertEqual((survivor / "kept.txt").read_bytes(),
                         b"survivor-bytes",
                         "surviving claimed directory removed "
                         "or altered")
        self.assertTrue(staging.is_dir(),
                        "reoccupied staging pathname removed")
        self.assertTrue(
            any(str(survivor) in entry for entry in foreign),
            f"survivor not named in report: {foreign}")
        self.assertIn(
            f"removal staging directory preserved at {staging}",
            foreign,
            f"reoccupied staging pathname not named: {foreign}")

    def test_reporting_observation_failure_names_recorded_staging(self):
        # Round 31 (Sol r30 defect 1): the
        # parent-open failure case, with the
        # post-teardown reporting scan itself
        # interrupted — listdir of the staging
        # directory raises KeyboardInterrupt and
        # so does the fallback lstat. Both
        # observation handlers previously skipped
        # the recorded path, teardown_intent was
        # unset, and the original pending
        # exception was re-raised with the
        # recorded staging directory and its late
        # entry unnamed. A recorded path whose
        # observation fails must be named from
        # the record itself.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-report-scan-trash"))
        staging = trash.with_name(trash.name + ".stage")
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_open = os.open
        real_listdir = os.listdir
        real_lstat = os.lstat
        interrupted = []
        parent_failed = []
        scan_interrupted = []

        def rename_forward_then_interrupt(cls, src_fd, src_name,
                                          dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if dst_name.startswith("e") and not interrupted:
                interrupted.append(True)
                raise KeyboardInterrupt
            return result

        def open_parent_then_fail(path, flags, *args, **kwargs):
            if str(path) == str(self.root) \
                    and flags & os.O_DIRECTORY \
                    and not parent_failed:
                parent_failed.append(True)
                (staging / "late-entry").write_bytes(
                    b"late-bytes")
                raise PermissionError(
                    errno.EACCES, "denied", str(path))
            return real_open(path, flags, *args, **kwargs)

        def listdir_then_interrupt(path=None, *args, **kwargs):
            if parent_failed and str(path) == str(staging):
                scan_interrupted.append("listdir")
                raise KeyboardInterrupt
            return real_listdir(path, *args, **kwargs)

        def lstat_then_interrupt(path, *args, **kwargs):
            if parent_failed and str(path) == str(staging):
                scan_interrupted.append("lstat")
                raise KeyboardInterrupt
            return real_lstat(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_forward_then_interrupt)), \
                mock.patch("os.open", open_parent_then_fail), \
                mock.patch("os.listdir", listdir_then_interrupt), \
                mock.patch("os.lstat", lstat_then_interrupt):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(interrupted and parent_failed,
                        "pending error with parent open "
                        "failure not exercised")
        # Round 67: reporting names the recorded
        # staging directory from the ledger and only
        # verifies it by lstat — no listdir scan
        # supplies locations — so the interrupted
        # verification is the lstat alone.
        self.assertEqual(scan_interrupted, ["lstat"],
                         "reporting verification interruption "
                         "not exercised")
        self.assertEqual((staging / "late-entry").read_bytes(),
                         b"late-bytes",
                         "late staging entry altered")
        self.assertIn(str(staging), str(raised.exception),
                      "recorded staging directory unnamed "
                      "when reporting observation failed")
        self.assertIn("could not be verified",
                      str(raised.exception),
                      "observation failure not distinguished "
                      "from verified preservation")

    def test_rename_fallback_close_failure_placeholder(self):
        # Round 31 (Sol r30 defect 2): with
        # renameat2 unavailable, the fallback
        # claims the destination name exclusively
        # and closed its descriptor before the
        # cleanup try. A close failure left the
        # placeholder behind with no signal, so
        # callers treated the rename as provably
        # unmoved. The close now runs inside the
        # cleanup: a failed close unlinks the
        # placeholder (provably removed, original
        # error propagates), and when the unlink
        # also fails the placeholder remains and
        # the helper raises its placeholder-
        # remains signal so the caller records
        # the candidate.
        signal = getattr(
            ConsentFixture, "_RenamePlaceholderRemains", None)
        self.assertIsNotNone(
            signal, "placeholder-remains signal missing")
        source_dir = self.root / "rename-fallback-source"
        dest_dir = self.root / "rename-fallback-dest"
        source_dir.mkdir()
        dest_dir.mkdir()
        source = source_dir / "entry"
        source.write_bytes(b"entry-bytes")
        source_fd = os.open(source_dir, os.O_RDONLY)
        dest_fd = os.open(dest_dir, os.O_RDONLY)
        real_open = os.open
        real_close = os.close
        real_unlink = os.unlink
        claim_fds = []
        close_failed = []

        def open_tracking_claim(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_EXCL:
                claim_fds.append(fd)
            return fd

        def close_then_fail(fd):
            if fd in claim_fds and not close_failed:
                close_failed.append(True)
                real_close(fd)
                raise OSError(errno.EIO, "claim close failed")
            return real_close(fd)

        def unlink_then_fail(path, *args, **kwargs):
            # Round 32: identity-verified cleanup
            # unlinks at the claim's cleanup name and
            # renames the placeholder back when that
            # unlink fails, so fail every unlink of
            # the claim or its cleanup name.
            if str(path).startswith("moved"):
                raise OSError(errno.EIO, "claim unlink failed")
            return real_unlink(path, *args, **kwargs)

        try:
            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.open", open_tracking_claim), \
                    mock.patch("os.close", close_then_fail):
                with self.assertRaises(OSError) as raised:
                    ConsentFixture._rename_noreplace_at(
                        source_fd, "entry", dest_fd, "moved")
            self.assertTrue(close_failed,
                            "claim close failure not exercised")
            self.assertNotIsInstance(
                raised.exception, signal,
                "placeholder signal raised although the "
                "placeholder was removed")
            self.assertFalse(
                (dest_dir / "moved").exists(),
                "placeholder left behind after successful "
                "cleanup unlink")
            self.assertEqual(source.read_bytes(), b"entry-bytes",
                             "source moved by failed rename")
            close_failed.clear()
            claim_fds.clear()
            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.open", open_tracking_claim), \
                    mock.patch("os.close", close_then_fail), \
                    mock.patch("os.unlink", unlink_then_fail):
                with self.assertRaises(signal):
                    ConsentFixture._rename_noreplace_at(
                        source_fd, "entry", dest_fd, "moved")
            self.assertTrue(
                (dest_dir / "moved").exists(),
                "placeholder missing after failed cleanup "
                "unlink")
            self.assertEqual(source.read_bytes(), b"entry-bytes",
                             "source moved by failed rename")
        finally:
            os.close(source_fd)
            os.close(dest_fd)

    def test_teardown_fallback_placeholder_named(self):
        # Round 31 (Sol r30 defect 2): teardown's
        # claim rename runs through the fallback
        # (renameat2 unavailable); the claim
        # close fails and the placeholder unlink
        # fails too, so the placeholder remains
        # at the teardown candidate. Teardown
        # previously cleared its intent on the
        # plain OSError and recorded only the
        # staging pathname, leaving the
        # placeholder unnamed. The candidate is
        # now recorded whenever the placeholder
        # may exist, so the report names it.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-teardown-placeholder-trash"))
        staging = trash.with_name(trash.name + ".stage")
        candidate = staging.with_name(staging.name + ".teardown-0")
        real_open = os.open
        real_close = os.close
        real_unlink = os.unlink
        claim_fds = []
        close_failed = []

        def open_tracking_claim(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_EXCL and ".teardown-" in str(path):
                claim_fds.append(fd)
            return fd

        def close_then_fail(fd):
            if fd in claim_fds and not close_failed:
                close_failed.append(True)
                real_close(fd)
                raise OSError(errno.EIO, "claim close failed")
            return real_close(fd)

        def unlink_then_fail(path, *args, **kwargs):
            if ".teardown-" in str(path):
                raise OSError(errno.EIO, "claim unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.open", open_tracking_claim), \
                mock.patch("os.close", close_then_fail), \
                mock.patch("os.unlink", unlink_then_fail):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(close_failed,
                        "teardown claim close failure not "
                        "exercised")
        self.assertTrue(candidate.exists(),
                        "teardown placeholder missing after "
                        "failed cleanup unlink")
        self.assertTrue(staging.is_dir(),
                        "staging directory removed although "
                        "its claim rename failed")
        self.assertTrue(
            any(str(candidate) in entry for entry in foreign),
            f"teardown placeholder not named in report: "
            f"{foreign}")

    def test_rename_fallback_replaced_placeholder_preserved(self):
        # Round 32 (Sol r31 defect 1): the fallback
        # cleanup unlinked the destination basename
        # without checking the claim's identity, so
        # a foreign file substituted for the
        # placeholder before the failure was deleted
        # by the cleanup and the plain OSError let
        # callers treat the rename as provably
        # unmoved. Cleanup now verifies the sampled
        # claim identity: a replacement is preserved
        # untouched and the placeholder-remains
        # signal names its location.
        signal = getattr(
            ConsentFixture, "_RenamePlaceholderRemains", None)
        self.assertIsNotNone(
            signal, "placeholder-remains signal missing")
        source_dir = self.root / "rename-replaced-source"
        dest_dir = self.root / "rename-replaced-dest"
        source_dir.mkdir()
        dest_dir.mkdir()
        source = source_dir / "entry"
        source.write_bytes(b"entry-bytes")
        source_fd = os.open(source_dir, os.O_RDONLY)
        dest_fd = os.open(dest_dir, os.O_RDONLY)
        real_open = os.open
        real_close = os.close
        real_rename = os.rename
        claim_fds = []
        replaced = []

        def open_tracking_claim(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_EXCL:
                claim_fds.append(fd)
            return fd

        def replace_placeholder():
            os.unlink("moved", dir_fd=dest_fd)
            fd = real_open("moved", os.O_WRONLY | os.O_CREAT,
                           0o600, dir_fd=dest_fd)
            try:
                os.write(fd, b"foreign-bytes")
            finally:
                real_close(fd)
            replaced.append(True)

        def close_replace_then_fail(fd):
            if fd in claim_fds and not replaced:
                replace_placeholder()
                real_close(fd)
                raise OSError(errno.EIO, "claim close failed")
            return real_close(fd)

        def rename_replace_then_fail(src, dst, *args, **kwargs):
            if dst == "moved" and not replaced:
                replace_placeholder()
                raise OSError(errno.EIO, "rename failed")
            return real_rename(src, dst, *args, **kwargs)

        try:
            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.open", open_tracking_claim), \
                    mock.patch("os.close",
                               close_replace_then_fail):
                with self.assertRaises(signal) as raised:
                    ConsentFixture._rename_noreplace_at(
                        source_fd, "entry", dest_fd, "moved")
            self.assertTrue(replaced,
                            "placeholder replacement not "
                            "exercised")
            self.assertEqual(
                raised.exception.placeholder_location, "moved",
                "signal does not name the replacement "
                "location")
            self.assertEqual(
                (dest_dir / "moved").read_bytes(),
                b"foreign-bytes",
                "foreign replacement deleted or altered "
                "by cleanup")
            self.assertEqual(source.read_bytes(), b"entry-bytes",
                             "source moved by failed rename")
            replaced.clear()
            claim_fds.clear()
            (dest_dir / "moved").unlink()
            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.open", open_tracking_claim), \
                    mock.patch("os.rename",
                               rename_replace_then_fail):
                with self.assertRaises(signal) as raised:
                    ConsentFixture._rename_noreplace_at(
                        source_fd, "entry", dest_fd, "moved")
            self.assertTrue(replaced,
                            "rename-time replacement not "
                            "exercised")
            self.assertEqual(
                raised.exception.placeholder_location, "moved",
                "signal does not name the replacement "
                "location")
            self.assertEqual(
                (dest_dir / "moved").read_bytes(),
                b"foreign-bytes",
                "foreign replacement deleted or altered "
                "by cleanup")
            self.assertEqual(source.read_bytes(), b"entry-bytes",
                             "source moved by failed rename")
        finally:
            os.close(source_fd)
            os.close(dest_fd)

    def test_teardown_replaced_placeholder_named(self):
        # Round 32 (Sol r31 defect 1): teardown's
        # fallback claim placeholder is replaced by
        # a foreign file before the claim close
        # fails. The round-31 cleanup deleted the
        # replacement and teardown cleared its
        # intent on the plain OSError. Identity-
        # verified cleanup now preserves the
        # replacement, and teardown keeps its
        # intent so the report names the candidate.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-teardown-replaced-trash"))
        staging = trash.with_name(trash.name + ".stage")
        candidate = staging.with_name(staging.name + ".teardown-0")
        real_open = os.open
        real_close = os.close
        claim_fds = []
        replaced = []

        def open_tracking_claim(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_EXCL and ".teardown-" in str(path) \
                    and "cleanup" not in str(path):
                claim_fds.append(fd)
            return fd

        def close_replace_then_fail(fd):
            if fd in claim_fds and not replaced:
                os.unlink(candidate)
                candidate.write_bytes(b"foreign-bytes")
                replaced.append(True)
                real_close(fd)
                raise OSError(errno.EIO, "claim close failed")
            return real_close(fd)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.open", open_tracking_claim), \
                mock.patch("os.close", close_replace_then_fail):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(replaced,
                        "teardown placeholder replacement "
                        "not exercised")
        self.assertEqual(candidate.read_bytes(), b"foreign-bytes",
                         "foreign replacement deleted or "
                         "altered by teardown cleanup")
        self.assertTrue(staging.is_dir(),
                        "staging directory removed although "
                        "its claim rename failed")
        self.assertTrue(
            any(str(candidate) in entry for entry in foreign),
            f"replaced teardown placeholder not named in "
            f"report: {foreign}")

    def test_quarantine_fallback_claim_failure_named(self):
        # Round 32 (Sol r31 defect 2): the
        # path-based rename fallback claims the
        # destination by mkdir; when the rename
        # then fails and removing the claim also
        # fails, the round-31 cleanup suppressed
        # the removal error and re-raised the
        # rename error, leaving the claim directory
        # behind unnamed. Cleanup failure now
        # raises the placeholder-remains signal
        # naming the claim, and the quarantine
        # caller records the candidate in its
        # failure.
        signal = getattr(
            ConsentFixture, "_RenamePlaceholderRemains", None)
        self.assertIsNotNone(
            signal, "placeholder-remains signal missing")
        source = self.root / "quarantine-claim-source"
        destination = self.root / "quarantine-claim-dest"
        source.mkdir()
        (source / "trace.jsonl").write_bytes(b"attempt-bytes")
        real_rename = os.rename
        real_rmdir = os.rmdir
        rename_failed = []
        rmdir_failed = []

        def rename_then_fail(src, dst, *args, **kwargs):
            if os.fspath(dst) == os.fspath(destination) \
                    and not rename_failed:
                rename_failed.append(True)
                raise OSError(errno.EIO, "rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def rmdir_then_fail(path, *args, **kwargs):
            if "quarantine-claim-dest" in str(path):
                rmdir_failed.append(True)
                raise PermissionError(
                    errno.EACCES, "claim removal failed")
            return real_rmdir(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.rename", rename_then_fail), \
                mock.patch("os.rmdir", rmdir_then_fail):
            with self.assertRaises(signal) as raised:
                ConsentFixture._rename_noreplace(
                    source, destination)
        self.assertTrue(rename_failed and rmdir_failed,
                        "quarantine claim failure not "
                        "exercised")
        self.assertEqual(
            raised.exception.placeholder_location,
            os.fspath(destination),
            "signal does not name the claim location")
        self.assertTrue(destination.is_dir(),
                        "claim directory missing after "
                        "failed cleanup")
        self.assertEqual(
            (source / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "source moved by failed rename")
        # The quarantine caller records the
        # candidate when the signal propagates:
        # the discard failure names the candidate
        # and its placeholder location, and the
        # tree stays at the canonical path.
        backup = self.root / "quarantine-caller-backup"
        backup.mkdir()
        (backup / "trace.jsonl").write_bytes(b"attempt-bytes")
        token = "a" * 32
        candidate = backup.with_name(
            ".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, {})
        rename_failed.clear()
        rmdir_failed.clear()

        def caller_rename_then_fail(src, dst, *args, **kwargs):
            if os.fspath(dst) == os.fspath(candidate) \
                    and not rename_failed:
                rename_failed.append(True)
                raise OSError(errno.EIO, "rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def caller_rmdir_then_fail(path, *args, **kwargs):
            if ".opg-discard-" in str(path):
                rmdir_failed.append(True)
                raise PermissionError(
                    errno.EACCES, "claim removal failed")
            return real_rmdir(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.rename",
                           caller_rename_then_fail), \
                mock.patch("os.rmdir",
                           caller_rmdir_then_fail):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(rename_failed and rmdir_failed,
                        "caller claim failure not exercised")
        self.assertIn(str(candidate), str(raised.exception),
                      "quarantine candidate not named in "
                      "discard failure")
        self.assertTrue(candidate.is_dir(),
                        "quarantine claim directory missing "
                        "after failed cleanup")
        self.assertEqual(
            (backup / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "backup moved by failed quarantine rename")

    def test_mismatch_restore_stranded_claim_named(self):
        # Round 33 (Sol r32 defect 1): a staged
        # identity mismatch restores the entry from
        # staging; when that restore's claim cleanup
        # strands a placeholder, the generic catch
        # recorded only the staged source and dropped
        # the claim's location. Round 67: the claim is
        # stranded through the real fallback mechanics
        # (the rename-back rename fails and the cleanup
        # unlink fails), recorded in the recovery ledger
        # by the rename helper itself, and named by its
        # path within the tree alongside the staged
        # entry.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-mismatch-claim-trash"))
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_rename = os.rename
        real_unlink = os.unlink
        substituted = []
        rename_back_failed = []
        cleanup_unlink_failed = []

        def substitute_forward(cls, src_fd, src_name,
                               dst_fd, dst_name):
            if dst_name.startswith("e") and not substituted:
                substituted.append(True)
                os.unlink(src_name, dir_fd=src_fd)
                fd = os.open(src_name, os.O_WRONLY | os.O_CREAT,
                             0o600, dir_fd=src_fd)
                try:
                    os.write(fd, b"foreign-bytes")
                finally:
                    os.close(fd)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "restore rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def cleanup_unlink_then_fail(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_forward)), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch("os.unlink", cleanup_unlink_then_fail):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(
            substituted and rename_back_failed
            and cleanup_unlink_failed,
            "mismatch restore claim not exercised")
        staging = trash.with_name(trash.name + ".stage")
        self.assertEqual(
            (staging / "e0").read_bytes(), b"foreign-bytes",
            "mismatched entry not preserved in staging")
        self.assertTrue(
            (trash / "trace.jsonl").exists(),
            "stranded restore claim missing")
        self.assertTrue(
            any("trace.jsonl (rename claim placeholder "
                "preserved)" in entry for entry in foreign),
            f"stranded restore claim not named as a "
            f"placeholder in report: {foreign}")

    def test_rename_back_failure_names_both_stranded(self):
        # Round 33 (Sol r32 defect 2): identity-
        # verified cleanup moves the unverified entry
        # to its cleanup name and renames it back when
        # removal there fails. When the rename-back
        # fails (EIO) and removing the fresh claim
        # also fails (EACCES), two entries are
        # stranded — the entry at the cleanup name
        # and the fresh claim at the destination —
        # but the round-32 signal carried only the
        # cleanup name. The signal now carries every
        # stranded location in both helpers.
        signal = getattr(
            ConsentFixture, "_RenamePlaceholderRemains", None)
        self.assertIsNotNone(
            signal, "placeholder-remains signal missing")
        source_dir = self.root / "rename-back-source"
        dest_dir = self.root / "rename-back-dest"
        source_dir.mkdir()
        dest_dir.mkdir()
        source = source_dir / "entry"
        source.write_bytes(b"entry-bytes")
        source_fd = os.open(source_dir, os.O_RDONLY)
        dest_fd = os.open(dest_dir, os.O_RDONLY)
        real_open = os.open
        real_close = os.close
        real_rename = os.rename
        real_unlink = os.unlink
        claim_fds = []
        close_failed = []
        rename_back_failed = []
        unlink_failed = []

        def open_tracking_claim(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if flags & os.O_EXCL:
                claim_fds.append(fd)
            return fd

        def close_then_fail(fd):
            if fd in claim_fds and not close_failed:
                close_failed.append(True)
                real_close(fd)
                raise OSError(errno.EIO, "claim close failed")
            return real_close(fd)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if "claim-cleanup" in str(src) and dst == "moved":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "rename-back failed")
            return real_rename(src, dst, *args, **kwargs)

        def unlink_then_fail(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            if str(path) == "moved":
                raise PermissionError(
                    errno.EACCES, "claim removal failed")
            return real_unlink(path, *args, **kwargs)

        try:
            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.open", open_tracking_claim), \
                    mock.patch("os.close", close_then_fail), \
                    mock.patch("os.rename",
                               rename_back_then_fail), \
                    mock.patch("os.unlink", unlink_then_fail):
                with self.assertRaises(signal) as raised:
                    ConsentFixture._rename_noreplace_at(
                        source_fd, "entry", dest_fd, "moved")
        finally:
            os.close(source_fd)
            os.close(dest_fd)
        self.assertTrue(
            close_failed and rename_back_failed and unlink_failed,
            "rename-back double failure not exercised")
        locations = getattr(
            raised.exception, "stranded_locations", ())
        cleanup_names = [
            name for name in os.listdir(dest_dir)
            if "claim-cleanup" in name]
        self.assertEqual(len(cleanup_names), 1,
                         "cleanup entry missing after failed "
                         "rename-back")
        self.assertTrue(
            (dest_dir / "moved").exists(),
            "fresh claim missing after failed removal")
        self.assertEqual(
            set(locations), {cleanup_names[0], "moved"},
            "signal does not name both stranded locations")
        self.assertEqual(source.read_bytes(), b"entry-bytes",
                         "source moved by failed rename")
        # The path-based helper strands the same pair:
        # rename-back EIO plus fresh-claim removal
        # EACCES leaves the claim directory at its
        # cleanup name and the fresh claim at the
        # destination.
        tree_source = self.root / "rename-back-tree-source"
        destination = self.root / "rename-back-tree-dest"
        tree_source.mkdir()
        (tree_source / "trace.jsonl").write_bytes(b"attempt-bytes")
        real_rmdir = os.rmdir
        tree_rename_back_failed = []
        rmdir_failed = []

        def tree_rename_then_fail(src, dst, *args, **kwargs):
            if os.fspath(dst) == os.fspath(destination):
                if "claim-cleanup" in str(src):
                    tree_rename_back_failed.append(True)
                raise OSError(errno.EIO, "rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def rmdir_then_fail(path, *args, **kwargs):
            if "claim-cleanup" in str(path) or os.fspath(
                    path) == os.fspath(destination):
                rmdir_failed.append(True)
                raise PermissionError(
                    errno.EACCES, "claim removal failed")
            return real_rmdir(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.rename", tree_rename_then_fail), \
                mock.patch("os.rmdir", rmdir_then_fail):
            with self.assertRaises(signal) as raised:
                ConsentFixture._rename_noreplace(
                    tree_source, destination)
        self.assertTrue(
            tree_rename_back_failed and rmdir_failed,
            "tree rename-back double failure not exercised")
        locations = getattr(
            raised.exception, "stranded_locations", ())
        cleanup_paths = [
            str(path) for path in self.root.iterdir()
            if "claim-cleanup" in path.name]
        self.assertEqual(len(cleanup_paths), 1,
                         "tree cleanup directory missing after "
                         "failed rename-back")
        self.assertTrue(destination.is_dir(),
                        "fresh tree claim missing after failed "
                        "removal")
        self.assertEqual(
            set(locations),
            {cleanup_paths[0], os.fspath(destination)},
            "tree signal does not name both stranded locations")
        self.assertEqual(
            (tree_source / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "tree source moved by failed rename")

    def test_cleanup_token_failure_signals_destination(self):
        # Round 34 (Sol r33 defect 1): both discard
        # helpers drew the per-attempt cleanup token
        # with os.urandom after verifying the claim
        # exists, outside the guards converting
        # cleanup failures into the
        # placeholder-remains signal. An entropy
        # failure escaped as a plain OSError with no
        # stranded location. Token generation is
        # guarded in both helpers: failure signals
        # the destination, whose established location
        # the signal names from the ledger record.
        signal = getattr(
            ConsentFixture, "_RenamePlaceholderRemains", None)
        self.assertIsNotNone(
            signal, "placeholder-remains signal missing")
        # Descriptor-relative helper.
        dest_dir = self.root / "token-failure-dest"
        dest_dir.mkdir()
        placeholder = dest_dir / "moved"
        placeholder.write_bytes(b"claim-bytes")
        identity = (
            os.stat(placeholder).st_dev,
            os.stat(placeholder).st_ino)
        dest_fd = os.open(dest_dir, os.O_RDONLY)
        try:
            with mock.patch(
                    "os.urandom",
                    side_effect=OSError(
                        errno.EIO, "entropy failed")):
                with self.assertRaises(signal) as raised:
                    ConsentFixture._discard_rename_claim_at(
                        dest_fd, "moved", None, identity,
                        OSError(errno.EIO, "rename failed"))
        finally:
            os.close(dest_fd)
        self.assertEqual(
            raised.exception.stranded_locations, ("moved",),
            "token failure did not signal the destination name")
        self.assertEqual(
            placeholder.read_bytes(), b"claim-bytes",
            "placeholder removed by failed token draw")
        # Path-based helper.
        destination = self.root / "token-failure-claim"
        destination.mkdir()
        claim_identity = (
            os.lstat(destination).st_dev,
            os.lstat(destination).st_ino)
        with mock.patch(
                "os.urandom",
                side_effect=OSError(
                    errno.EIO, "entropy failed")):
            with self.assertRaises(signal) as raised:
                ConsentFixture._discard_rename_claim(
                    destination, None, claim_identity,
                    OSError(errno.EIO, "rename failed"))
        self.assertEqual(
            raised.exception.stranded_locations,
            (str(destination),),
            "token failure did not signal the destination")
        self.assertTrue(
            destination.is_dir(),
            "claim directory removed by failed token draw")

    def test_nonempty_claim_replacement_named_by_restored_path(self):
        # Round 34 (Sol r33 defect 2): a nonempty
        # foreign directory replacing the staged entry
        # was reported by absolute quarantine path, and
        # the caller's rename of the quarantine root
        # back to the canonical path left those paths
        # stale. Round 67: the replacement directory is
        # preserved in staging and the claim stranded
        # by its failed restore is named by
        # tree-relative path in both the normal report
        # and the post-teardown diagnostic; foreign
        # names inside the staging directory (the
        # replacement's child) are never named as
        # diagnostic locations.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-claim-dir-trash"))
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_rename = os.rename
        real_unlink = os.unlink
        substituted = []
        rename_back_failed = []
        cleanup_unlink_failed = []

        def substitute_dir_forward(cls, src_fd, src_name,
                                   dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if dst_name.startswith("e") and not substituted:
                substituted.append(True)
                os.unlink(dst_name, dir_fd=dst_fd)
                os.mkdir(dst_name, 0o700, dir_fd=dst_fd)
                fd = os.open(
                    f"{dst_name}/child.txt",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600, dir_fd=dst_fd)
                try:
                    os.write(fd, b"foreign-child")
                finally:
                    os.close(fd)
            return result

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "restore rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def cleanup_unlink_then_fail(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_dir_forward)), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch("os.unlink", cleanup_unlink_then_fail):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(
            substituted and rename_back_failed
            and cleanup_unlink_failed,
            "mismatch restore claim not exercised")
        staging = trash.with_name(trash.name + ".stage")
        self.assertEqual(
            (staging / "e0" / "child.txt").read_bytes(),
            b"foreign-child",
            "foreign replacement directory not preserved")
        self.assertTrue(
            any("trace.jsonl (rename claim placeholder "
                "preserved)" in entry for entry in foreign),
            f"stranded claim not labeled in report: "
            f"{foreign}")
        self.assertFalse(
            any("child.txt" in entry for entry in foreign),
            f"foreign staging child named as a location: "
            f"{foreign}")
        self.assertFalse(
            any(f"{trash}/" in entry for entry in foreign),
            f"stale absolute quarantine path in report: "
            f"{foreign}")
        # The post-teardown diagnostic names the same
        # locations relatively: interrupt the
        # directory-removal phase after the mismatch
        # restore recorded the in-tree claim, so
        # reporting runs with a pending error.
        trash2 = self.root / "staging-claim-dir-diag-trash"
        trash2.mkdir()
        target2 = trash2 / "trace.jsonl"
        target2.write_bytes(b"attempt-bytes")
        (trash2 / "emptydir").mkdir()
        created_entries2 = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(
                    os.lstat(target2)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
            "emptydir": (
                ConsentFixture._entry_signature(
                    os.lstat(trash2 / "emptydir")),
                None),
        }
        substituted2 = []
        rename_back_failed2 = []
        cleanup_unlink_failed2 = []

        def substitute_dir_forward2(cls, src_fd, src_name,
                                    dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if dst_name.startswith("e") and not substituted2:
                substituted2.append(True)
                os.unlink(dst_name, dir_fd=dst_fd)
                os.mkdir(dst_name, 0o700, dir_fd=dst_fd)
                fd = os.open(
                    f"{dst_name}/child.txt",
                    os.O_WRONLY | os.O_CREAT | os.O_EXCL,
                    0o600, dir_fd=dst_fd)
                try:
                    os.write(fd, b"foreign-child")
                finally:
                    os.close(fd)
            return result

        def rename_back_then_fail2(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                rename_back_failed2.append(True)
                raise OSError(errno.EIO, "restore rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def cleanup_unlink_then_fail2(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed2.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            return real_unlink(path, *args, **kwargs)

        real_rmdir = os.rmdir

        def rmdir_then_interrupt(path, *args, **kwargs):
            if os.fspath(path) == "emptydir":
                raise KeyboardInterrupt(
                    "directory removal interrupted")
            return real_rmdir(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_dir_forward2)), \
                mock.patch("os.rename", rename_back_then_fail2), \
                mock.patch("os.unlink",
                           cleanup_unlink_then_fail2), \
                mock.patch("os.rmdir", rmdir_then_interrupt):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash2, created_entries2)
        self.assertTrue(
            substituted2 and rename_back_failed2
            and cleanup_unlink_failed2,
            "diagnostic claim not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            "trace.jsonl (rename claim placeholder "
            "preserved)", diagnostic,
            "diagnostic does not label claim root")
        self.assertNotIn(
            "child.txt", diagnostic,
            "diagnostic names foreign staging child")
        self.assertNotIn(
            f"{trash2}/", diagnostic,
            "diagnostic carries stale absolute quarantine "
            "path")

    def test_staged_unlink_failure_names_claim_relatively(self):
        # Round 35 (Sol r34 defect): the staged-unlink
        # failure path formatted stranded rename
        # claims as absolute quarantine paths; the
        # caller re-raised the diagnostic after
        # restoring the tree, leaving stale paths.
        # Round 67: the claim stranded by the failed
        # rename-back (real fallback mechanics) is
        # recorded in the ledger by tree-relative path
        # and named relatively in the diagnostic.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "staging-unlink-claim-trash"))
        real_rename = os.rename
        real_unlink = os.unlink
        unlink_failed = []
        rename_back_failed = []
        cleanup_unlink_failed = []

        def unlink_staged_fails(path, *args, **kwargs):
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and "claim-cleanup" not in str(path)
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(
                    errno.EIO, "staged unlink failed")
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            return real_unlink(path, *args, **kwargs)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "restore rename failed")
            return real_rename(src, dst, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.unlink", unlink_staged_fails), \
                mock.patch("os.rename", rename_back_then_fail):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(
            unlink_failed and rename_back_failed
            and cleanup_unlink_failed,
            "staged-unlink claim path not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            "trace.jsonl (rename claim placeholder "
            "preserved)",
            diagnostic,
            "diagnostic does not name claim by restored "
            "tree-relative path")
        self.assertNotIn(
            f"{trash}/", diagnostic,
            "diagnostic carries stale absolute quarantine "
            "path")

    def test_in_tree_claim_named_relatively_at_establishment(self):
        # Round 35 (Sol r34 note) / round 67: an
        # in-tree stranded claim must be named by its
        # tree-relative path, never by an absolute
        # quarantine path the caller's restore rename
        # would leave stale. The ledger computes the
        # relative path from the held parent
        # descriptor's fixture-registered root at
        # establishment time — no reporting walk
        # relativizes recorded roots after the fact —
        # so a claim stranded in a nested directory is
        # named by its full tree-relative path.
        trash = self.root / "staging-nested-claim-trash"
        sub = trash / "sub"
        sub.mkdir(parents=True)
        target = sub / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "sub": (
                ConsentFixture._entry_signature(os.lstat(sub)),
                None),
            "sub/trace.jsonl": (
                ConsentFixture._entry_signature(
                    os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_rename = os.rename
        real_unlink = os.unlink
        substituted = []
        rename_back_failed = []
        cleanup_unlink_failed = []

        def substitute_forward(cls, src_fd, src_name,
                               dst_fd, dst_name):
            if dst_name.startswith("e") and not substituted:
                substituted.append(True)
                os.unlink(src_name, dir_fd=src_fd)
                fd = os.open(src_name, os.O_WRONLY | os.O_CREAT,
                             0o600, dir_fd=src_fd)
                try:
                    os.write(fd, b"foreign-bytes")
                finally:
                    os.close(fd)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "restore rename failed")
            return real_rename(src, dst, *args, **kwargs)

        def cleanup_unlink_then_fail(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "cleanup unlink failed")
            return real_unlink(path, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_forward)), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch("os.unlink", cleanup_unlink_then_fail):
            foreign = ConsentFixture._remove_attempt_entries(
                trash, created_entries)
        self.assertTrue(
            substituted and rename_back_failed
            and cleanup_unlink_failed,
            "nested claim stranding not exercised")
        self.assertTrue(
            any("sub/trace.jsonl (rename claim placeholder "
                "preserved)" in entry for entry in foreign),
            f"nested in-tree claim not named relatively: "
            f"{foreign}")
        self.assertFalse(
            any(f"{trash}/" in entry for entry in foreign),
            f"stale absolute quarantine path in report: "
            f"{foreign}")

    def _prepare_recovery_diagnostic(self):
        backup = self.root / (
            f"recovery-diagnostic-backup-{time.monotonic_ns()}")
        backup.mkdir()
        target = backup / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        token = "recovery-token-0123456789abcdef"
        candidate = backup.with_name(".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, created_entries)
        return backup, candidate, proof

    def _run_recovery_diagnostic(self, error):
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        real_rmdir = Path.rmdir
        # Round 65 (Sol r54 defect 2): the assertions below
        # must prove the discard actually ran — the injected
        # rmdir failure fired against a quarantine tree that
        # existed with its attempt entry already removed,
        # and the tree was then restored. Without them the
        # tests passed against a discard stub that merely
        # raised the expected message.
        observed = {"rmdir": False, "quarantine_existed": False,
                    "trace_removed": False}

        def fail_quarantine_rmdir(path_self, *args, **kwargs):
            if path_self == candidate:
                observed["rmdir"] = True
                observed["quarantine_existed"] = candidate.is_dir()
                observed["trace_removed"] = not (
                    candidate / "trace.jsonl").exists()
                raise error
            return real_rmdir(path_self, *args, **kwargs)

        with mock.patch.object(Path, "rmdir", fail_quarantine_rmdir):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(observed["rmdir"],
                        "injected quarantine rmdir failure did not fire")
        self.assertTrue(observed["quarantine_existed"],
                        "quarantine tree did not exist at rmdir failure")
        self.assertTrue(observed["trace_removed"],
                        "attempt trace entry was not removed before "
                        "the rmdir failure")
        self.assertTrue(backup.is_dir())
        self.assertFalse((backup / "trace.jsonl").exists(),
                         "attempt trace entry was not removed before recovery")
        self.assertFalse(candidate.exists())
        return backup, raised.exception

    def test_recovery_diagnostic_preserves_caller_entry(self):
        # A1 through the normal discard entry point: correction must not
        # remove or replace entries from the pending caller exception.
        caller_state = {"keep": ["caller-owned"]}
        class EraseEntryError(OSError):
            def __str__(self):
                caller_state.pop("keep", None)
                return "discard failed"

        error = EraseEntryError("discard failed")
        error.args = ("discard failed", caller_state)
        before = list(caller_state.items())
        backup, diagnostic = self._run_recovery_diagnostic(error)
        self.assertEqual(list(caller_state.items()), before)
        self.assertIn(f"tree restored at {backup}", str(diagnostic))

    def test_recovery_diagnostic_rejects_quarantine_injection(self):
        # A2 through the normal discard entry point: exception rendering
        # cannot inject a quarantine path into the diagnostic input.
        called = []
        class HostileError(OSError):
            def __str__(self):
                called.append(True)
                return "failed at /quarantine/injected"
        backup, diagnostic = self._run_recovery_diagnostic(
            HostileError("discard failed"))
        self.assertEqual(called, [])
        self.assertIn(f"tree restored at {backup}", str(diagnostic))
        self.assertNotIn("/quarantine/injected", str(diagnostic))

    def test_recovery_diagnostic_uses_recovery_location_after_value_swap(self):
        # A-new through the normal discard entry point: a caller object
        # cannot swap renderer inputs and redirect the reported location.
        mapping = {"location": "clean", "other": "/quarantine/fraud"}
        class SwapError(OSError):
            def __str__(self):
                mapping["location"], mapping["other"] = (
                    mapping["other"], mapping["location"])
                return "discard failed"
        backup, diagnostic = self._run_recovery_diagnostic(
            SwapError("discard failed"))
        self.assertEqual(mapping["location"], "clean")
        self.assertIn(f"tree restored at {backup}", str(diagnostic))
        self.assertNotIn("/quarantine/fraud", str(diagnostic))

    def test_restore_retry_never_formats_hostile_rename_error(self):
        # Round 65 (Sol r54 defect 1): the first rename-back
        # raises an OSError whose __str__ raises RuntimeError.
        # Formatting it inside the restore helper let the
        # RuntimeError escape the retry handler, stranding
        # the tree quarantined with no diagnostic. The
        # callback must never run; the retry restores the
        # tree and the restored diagnostic is emitted.
        backup = self.root / "hostile-restore-backup"
        backup.mkdir()
        (backup / "trace.jsonl").write_bytes(b"attempt-bytes")
        token = "hostile-restore-token-0123456789ab"
        candidate = backup.with_name(".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, {})
        real_rename = ConsentFixture._rename_noreplace
        called = []
        attempts = []

        class HostileRenameError(OSError):
            def __str__(self):
                called.append(True)
                raise RuntimeError("hostile __str__")

        def rename_hostile_once(cls, src, dst):
            if dst == backup and not attempts:
                attempts.append(True)
                raise HostileRenameError(
                    errno.EIO, "Input/output error")
            return real_rename(src, dst)

        with mock.patch.object(
                self.fx, "_backup_owned_by_attempt",
                side_effect=[True, False]), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(rename_hostile_once)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(attempts,
                        "hostile rename-back failure not exercised")
        self.assertEqual(called, [],
                         "hostile __str__ ran on the recovery route")
        self.assertIn(f"tree restored at {backup}",
                      str(raised.exception))
        self.assertEqual((backup / "trace.jsonl").read_bytes(),
                         b"attempt-bytes",
                         "retry did not restore the tree")
        self.assertFalse(candidate.exists(),
                         "tree left quarantined after retry")

    def test_restore_retry_never_reads_hostile_signal_payload(self):
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        real_rename = ConsentFixture._rename_noreplace
        attempts = []
        callbacks = []

        class HostileSignal(ConsentFixture._RenamePlaceholderRemains):
            def __getattribute__(self, name):
                if name == "stranded_locations":
                    callbacks.append(name)
                    raise KeyboardInterrupt("payload read")
                return super().__getattribute__(name)

        def raise_once(cls, src, dst):
            if dst == backup and not attempts:
                attempts.append(True)
                raise HostileSignal("placeholder remains")
            return real_rename(src, dst)

        with mock.patch.object(
                self.fx, "_backup_owned_by_attempt",
                side_effect=[True, False]), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(raise_once)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(attempts, "restore failure was not exercised")
        self.assertEqual(callbacks, [])
        self.assertIn(f"tree restored at {backup}", str(raised.exception))
        self.assertTrue((backup / "trace.jsonl").is_file())
        self.assertFalse(candidate.exists())

    def test_restore_wrapper_keeps_explicit_cause(self):
        backup, candidate, _proof = self._prepare_recovery_diagnostic()
        cause = OSError(errno.EIO, "rename failed")
        with mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                side_effect=cause):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._restore_quarantine(candidate, backup)
        self.assertIs(raised.exception.__cause__, cause)

    def test_forged_staging_report_cannot_supply_location(self):
        forged = ConsentFixture._RemovalStagingReport("forged")
        forged.staging_locations = (
            "preserved at /quarantine/fraud",)
        backup, diagnostic = self._run_recovery_diagnostic(forged)
        rendered = str(diagnostic)
        self.assertIn(f"tree restored at {backup}", rendered)
        self.assertNotIn("/quarantine/fraud", rendered)

    def test_restore_retry_never_renders_hostile_signal_location(self):
        # Round 66 (Sol r55 defect 1): a placeholder signal
        # whose payload locations render through a hostile
        # __str__ must run zero callbacks on the recovery
        # route. Locations come only from the fixture-owned
        # registry; an unregistered signal takes the
        # ordinary-failure route and the retry restores.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        real_rename = ConsentFixture._rename_noreplace
        attempts = []
        callbacks = []

        class HostileLocation:
            def __str__(self):
                callbacks.append("location __str__")
                raise RuntimeError("hostile location")

        class HostileSignal(ConsentFixture._RenamePlaceholderRemains):
            def __getattribute__(self, name):
                if name == "stranded_locations":
                    callbacks.append(name)
                    return (HostileLocation(),)
                if name == "placeholder_location":
                    callbacks.append(name)
                    return HostileLocation()
                return super().__getattribute__(name)

            def __str__(self):
                callbacks.append("signal __str__")
                return "forged placeholder"

        def raise_once(cls, src, dst):
            if dst == backup and not attempts:
                attempts.append(True)
                raise HostileSignal("placeholder remains")
            return real_rename(src, dst)

        with mock.patch.object(
                self.fx, "_backup_owned_by_attempt",
                side_effect=[True, False]), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(raise_once)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(attempts, "restore failure was not exercised")
        self.assertEqual(callbacks, [],
                         "hostile signal payload ran on the "
                         "recovery route")
        self.assertIn(f"tree restored at {backup}",
                      str(raised.exception))
        self.assertTrue((backup / "trace.jsonl").is_file())
        self.assertFalse(candidate.exists())

    def test_fallback_restore_interrupt_propagates_same_instance(self):
        # Round 66 (Sol r55 defect 4): on the path-based
        # no-replace fallback, the rename-back raises a
        # specific interrupt instance and the claim
        # cleanup's first lstat then fails with EIO. The
        # cleanup converted the interrupt into the
        # placeholder signal and the outer caller emitted
        # the uncertainty OSError. The same interrupt
        # instance must propagate; cleanup cannot mask it.
        for interrupt in (KeyboardInterrupt("stop"),
                          SystemExit("stop")):
            with self.subTest(interrupt=type(interrupt).__name__):
                # An entry-free tree keeps the route on the
                # quarantine-root rmdir failure: no staging
                # work runs, so forcing the path-based
                # fallback cannot divert the discard onto
                # the foreign-entries route.
                backup = self.root / (
                    f"fallback-interrupt-backup-"
                    f"{time.monotonic_ns()}")
                backup.mkdir()
                token = "fallback-token-0123456789abcdef"
                candidate = backup.with_name(
                    ".opg-discard-" + token[:16])
                proof = (
                    ConsentFixture._backup_path_identity(backup),
                    token, True, {})
                real_rmdir = Path.rmdir
                real_rename = os.rename
                real_lstat = os.lstat
                rmdir_failed = []
                rename_interrupted = []

                def rmdir_root_fails(path_self, *args, **kwargs):
                    if path_self == candidate and not rmdir_failed:
                        rmdir_failed.append(True)
                        raise OSError(errno.EIO,
                                      "Input/output error")
                    return real_rmdir(path_self, *args, **kwargs)

                def rename_interrupt(src, dst, *args, **kwargs):
                    if (os.fspath(src) == str(candidate)
                            and os.fspath(dst) == str(backup)):
                        rename_interrupted.append(True)
                        raise interrupt
                    return real_rename(src, dst, *args, **kwargs)

                def lstat_cleanup_eio(path, *args, **kwargs):
                    if rename_interrupted and (
                            os.fspath(path) == str(backup)):
                        raise OSError(errno.EIO,
                                      "Input/output error")
                    return real_lstat(path, *args, **kwargs)

                with mock.patch.object(
                        ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                        mock.patch.object(
                            self.fx, "_backup_owned_by_attempt",
                            side_effect=[True, True]), \
                        mock.patch.object(Path, "rmdir",
                                          rmdir_root_fails), \
                        mock.patch("os.rename", rename_interrupt), \
                        mock.patch("os.lstat", lstat_cleanup_eio):
                    with self.assertRaises(
                            type(interrupt)) as raised:
                        self.fx._discard_attempt_backup(backup, proof)
                self.assertIs(raised.exception, interrupt,
                              "interrupt instance was replaced")
                self.assertTrue(rmdir_failed and rename_interrupted,
                                "fallback interrupt route not "
                                "exercised")
                self.assertTrue(candidate.is_dir(),
                                "tree not preserved quarantined")
                shutil.rmtree(candidate)
                if backup.exists():
                    # The fallback claim directory the
                    # interrupted cleanup could not remove.
                    shutil.rmtree(backup)

    def test_staging_rename_back_claim_named_after_retry_failure(self):
        # Round 66 (Sol r55 defect 3 of R55B): the staged
        # entry's unlink fails; its first rename-back
        # strands a claim placeholder in the tree; the
        # recovery retry then fails and the root restore
        # succeeds. The first catch put the claim only in
        # an intermediate message, so the final diagnostic
        # named the staged entry but dropped the claim.
        # Round 67: the claim is stranded through the
        # real fallback mechanics and recorded in the
        # ledger at establishment, so both locations are
        # named, the claim relative to the restored tree.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_unlink = os.unlink
        real_rename = os.rename
        real_rename_at = ConsentFixture._rename_noreplace_at
        unlink_failed = []
        rename_back_attempts = []
        cleanup_unlink_failed = []

        def unlink_staged_fails(path, *args, **kwargs):
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and "claim-cleanup" not in str(path)
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_rename(src, dst, *args, **kwargs)

        def count_rename_back(cls, src_fd, src_name,
                              dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                rename_back_attempts.append(True)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.unlink", unlink_staged_fails), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(count_rename_back)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(unlink_failed, "staged unlink not exercised")
        self.assertTrue(cleanup_unlink_failed,
                        "claim stranding not exercised")
        self.assertEqual(len(rename_back_attempts), 2,
                         "rename-back retry not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        staged = list(staging.iterdir())
        self.assertEqual(len(staged), 1,
                         "entry not preserved in staging")
        self.assertEqual(staged[0].read_bytes(), b"attempt-bytes")
        self.assertIn(str(staged[0]), diagnostic,
                      "staged entry not named in the diagnostic")
        self.assertTrue((backup / "trace.jsonl").is_file(),
                        "claim placeholder not preserved in the "
                        "restored tree")
        self.assertIn(
            "trace.jsonl (rename claim placeholder preserved)",
            diagnostic,
            "rename-back claim dropped from the diagnostic")

    def test_r56_forged_and_replayed_signals_establish_nothing(self):
        # Round 67 (Sol r56 defect A1): a signal built by
        # caller code — through the old factory, or a
        # genuine signal replayed from an earlier
        # operation — supplied forged or stale locations
        # to the restore diagnostic. Locations now come
        # only from ledger entries the current call
        # established, so both take the uncertainty route.
        trash = self.root / "r56-forge-trash"
        trash.mkdir()
        (trash / "entry.txt").write_bytes(b"payload")
        backup = self.root / "r56-forge-backup"
        real_rename = ConsentFixture._rename_noreplace
        attempts = []

        def forge_once(cls, src, dst):
            if not attempts:
                attempts.append(True)
                factory = getattr(
                    cls, "_placeholder_remains", None)
                if factory is not None:
                    raise factory(
                        "/quarantine/fraud",
                        OSError(errno.EIO, "forged"))
                signal = cls._RenamePlaceholderRemains(
                    "placeholder remains")
                signal.placeholder_location = "/quarantine/fraud"
                signal.stranded_locations = ("/quarantine/fraud",)
                raise signal
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(forge_once)):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._restore_quarantine(trash, backup)
        self.assertTrue(attempts, "forged signal not exercised")
        self.assertIn("uncertain", str(raised.exception))
        self.assertNotIn("/quarantine/fraud", str(raised.exception))
        self.assertNotIn("placeholder remains at",
                         str(raised.exception))
        self.assertTrue((trash / "entry.txt").exists())
        # Replay: strand a genuine claim in one operation,
        # then replay its signal into another restore.
        source = self.root / "r56-replay-source"
        destination = self.root / "r56-replay-dest"
        source.mkdir()
        (source / "entry.txt").write_bytes(b"payload")
        real_os_rename = os.rename
        real_rmdir = os.rmdir

        def rename_then_fail(src, dst, *args, **kwargs):
            if os.fspath(dst) == os.fspath(destination):
                raise OSError(errno.EIO, "rename failed")
            return real_os_rename(src, dst, *args, **kwargs)

        def rmdir_then_fail(path, *args, **kwargs):
            if "r56-replay-dest" in str(path):
                raise PermissionError(
                    errno.EACCES, "claim removal failed")
            return real_rmdir(path, *args, **kwargs)

        signal_type = ConsentFixture._RenamePlaceholderRemains
        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.rename", rename_then_fail), \
                mock.patch("os.rmdir", rmdir_then_fail):
            with self.assertRaises(signal_type) as genuine:
                ConsentFixture._rename_noreplace(
                    source, destination)
        replayed = genuine.exception
        self.assertTrue(destination.is_dir())
        attempts.clear()

        def replay_once(cls, src, dst):
            if not attempts:
                attempts.append(True)
                raise replayed
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(replay_once)):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._restore_quarantine(trash, backup)
        self.assertTrue(attempts, "replayed signal not exercised")
        self.assertIn("uncertain", str(raised.exception))
        self.assertNotIn(str(destination), str(raised.exception),
                         "replayed signal supplied a stale "
                         "location")

    def test_r56_location_normalization_is_callback_free_and_once(self):
        # Round 67 (Sol r56 defect A2): location
        # normalization ran caller callbacks repeatedly,
        # retained the original objects, and raised
        # TypeError on a bytes subclass. Normalization
        # now runs once at establishment and only the
        # exact string is retained.
        signal_type = ConsentFixture._RenamePlaceholderRemains
        real_rename = os.rename
        real_rmdir = os.rmdir

        def strand(source, destination_arg, destination_text):
            def rename_then_fail(src, dst, *args, **kwargs):
                if str(dst) == destination_text:
                    raise OSError(errno.EIO, "rename failed")
                return real_rename(src, dst, *args, **kwargs)

            def rmdir_then_fail(path, *args, **kwargs):
                if destination_text in str(path):
                    raise PermissionError(
                        errno.EACCES, "claim removal failed")
                return real_rmdir(path, *args, **kwargs)

            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.rename", rename_then_fail), \
                    mock.patch("os.rmdir", rmdir_then_fail):
                with self.assertRaises(signal_type) as raised:
                    ConsentFixture._rename_noreplace(
                        source, destination_arg)
            return raised.exception

        class CountingPathLike:
            def __init__(self, text):
                self.text = text
                self.calls = 0

            def __fspath__(self):
                self.calls += 1
                return self.text

        source = self.root / "r56-norm-source"
        destination = self.root / "r56-norm-dest"
        source.mkdir()
        (source / "entry.txt").write_bytes(b"payload")
        hostile = CountingPathLike(str(destination))
        signal = strand(source, hostile, str(destination))
        self.assertEqual(
            hostile.calls, 1,
            "path-like normalization ran caller callbacks "
            "more than once")
        self.assertIn(str(destination), str(signal))
        # A bytes-subclass destination normalizes to the
        # same exact text instead of raising TypeError.
        class BytesDest(bytes):
            pass

        source2 = self.root / "r56-norm-source-2"
        destination2 = self.root / "r56-norm-dest-2"
        source2.mkdir()
        (source2 / "entry.txt").write_bytes(b"payload")
        signal2 = strand(
            source2, BytesDest(os.fsencode(destination2)),
            str(destination2))
        self.assertIn(str(destination2), str(signal2))

    def test_r56_completed_operations_release_signal_records(self):
        # Round 67 (Sol r56 defect A3): the class-level
        # registry retained every signal (with its cause
        # and traceback) for the life of the process.
        # The operation ledger dies with the operation,
        # so completed operations release their signals.
        import gc
        signal_type = ConsentFixture._RenamePlaceholderRemains
        real_rename = os.rename
        real_rmdir = os.rmdir
        refs = []
        for index in range(3):
            source = self.root / f"r56-release-source-{index}"
            destination = self.root / f"r56-release-dest-{index}"
            source.mkdir()
            (source / "entry.txt").write_bytes(b"payload")

            def rename_then_fail(src, dst, *args,
                                 _dest=str(destination), **kwargs):
                if str(dst) == _dest:
                    raise OSError(errno.EIO, "rename failed")
                return real_rename(src, dst, *args, **kwargs)

            def rmdir_then_fail(path, *args,
                                _dest=str(destination), **kwargs):
                if _dest in str(path):
                    raise PermissionError(
                        errno.EACCES, "claim removal failed")
                return real_rmdir(path, *args, **kwargs)

            with mock.patch.object(
                    ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                    mock.patch("os.rename", rename_then_fail), \
                    mock.patch("os.rmdir", rmdir_then_fail):
                try:
                    ConsentFixture._rename_noreplace(
                        source, destination)
                except signal_type as signal:
                    refs.append(weakref.ref(signal))
                else:
                    self.fail("placeholder signal not raised")
        gc.collect()
        self.assertTrue(
            all(ref() is None for ref in refs),
            "completed operations retain their signals")
        registry = getattr(
            ConsentFixture, "_placeholder_signal_locations", {})
        self.assertEqual(
            registry, {},
            "class-level signal registry retains records")

    def test_r56_staging_handoff_cannot_be_written_by_caller(self):
        # Round 67 (Sol r56 defect A4): the staging
        # handoff passed a mutable list through the
        # wrapped staging helper; a caller retaining it
        # could append forged locations before the
        # record froze. No mutable container crosses
        # that boundary now.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        real_remove = ConsentFixture._remove_attempt_entries
        real_rename = ConsentFixture._rename_noreplace
        real_unlink = os.unlink
        real_rename_at = ConsentFixture._rename_noreplace_at
        retained = []
        unlink_failed = []

        def wrap_remove(cls, trash, created, *args, **kwargs):
            retained.extend(args)
            return real_remove(trash, created, *args, **kwargs)

        def restore_hook(cls, src, dst):
            if dst == backup:
                for item in retained:
                    if isinstance(item, list):
                        item.append(
                            "preserved at /quarantine/fraud")
            return real_rename(src, dst)

        def unlink_staged_fails(path, *args, **kwargs):
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_refused(cls, src_fd, src_name,
                                dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_remove_attempt_entries",
                classmethod(wrap_remove)), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(restore_hook)), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(rename_back_refused)), \
                mock.patch("os.unlink", unlink_staged_fails):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(unlink_failed,
                        "staging failure route not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        self.assertNotIn("/quarantine/fraud", diagnostic,
                         "caller wrote into the staging handoff")

    def test_r56_foreign_staging_names_are_not_diagnostic_locations(self):
        # Round 67 (Sol r56 defect A5): foreign names
        # scanned under recorded staging roots became
        # staging evidence in the diagnostic. Only
        # locations the fixture established may be
        # named; the staging directory itself may be
        # named, foreign basenames inside it may not.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_unlink = os.unlink
        real_rename_at = ConsentFixture._rename_noreplace_at
        unlink_failed = []

        def unlink_then_foreign(path, *args, **kwargs):
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and not unlink_failed):
                unlink_failed.append(True)
                (staging / "foreign-secret").write_bytes(
                    b"foreign-bytes")
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_refused(cls, src_fd, src_name,
                                dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_back_refused)), \
                mock.patch("os.unlink", unlink_then_foreign):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(unlink_failed,
                        "staging failure route not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        self.assertIn(str(staging / "e0"), diagnostic,
                      "established staged entry not named")
        self.assertNotIn("foreign-secret", diagnostic,
                         "foreign staging name promoted to a "
                         "diagnostic location")
        self.assertEqual(
            (staging / "foreign-secret").read_bytes(),
            b"foreign-bytes",
            "foreign staging entry not preserved on disk")

    def test_r56_unregistered_signals_establish_no_claims(self):
        # Round 67 (Sol r56 defect A6): unregistered
        # signals established placeholder claims through
        # fallback substitution — the attempted
        # quarantine candidate, and the staged rename-back
        # destination. A signal the call did not
        # establish now substitutes nothing.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        real_rename = ConsentFixture._rename_noreplace
        fired = []

        def bare_once(cls, src, dst):
            if dst == candidate and not fired:
                fired.append(True)
                raise cls._RenamePlaceholderRemains("bare signal")
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(bare_once)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(fired, "bare quarantine signal not exercised")
        self.assertNotIn("placeholder remains",
                         str(raised.exception),
                         "unregistered signal asserted a "
                         "placeholder")
        self.assertFalse(candidate.exists(),
                         "placeholder created by bare signal")
        self.assertEqual(
            (backup / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "tree moved by bare-signal quarantine failure")
        # Staged rename-back route.
        backup2, candidate2, proof2 = (
            self._prepare_recovery_diagnostic())
        staging2 = candidate2.with_name(candidate2.name + ".stage")
        real_unlink = os.unlink
        real_rename_at = ConsentFixture._rename_noreplace_at
        unlink_failed = []

        def unlink_staged_fails(path, *args, **kwargs):
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def bare_rename_back(cls, src_fd, src_name,
                             dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                raise cls._RenamePlaceholderRemains("bare signal")
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(bare_rename_back)), \
                mock.patch("os.unlink", unlink_staged_fails):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup2, proof2)
        self.assertTrue(unlink_failed,
                        "staged unlink route not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(str(staging2 / "e0"), diagnostic,
                      "preserved staged entry not named")
        self.assertNotIn(
            "trace.jsonl (rename claim placeholder preserved)",
            diagnostic,
            "unregistered signal established a rename-back "
            "claim")
        self.assertFalse((backup2 / "trace.jsonl").exists(),
                         "claim created by bare rename-back "
                         "signal")

    def test_r56_interrupt_classification_never_consults_dunder_class(self):
        # Round 67 (Sol r56 defects A7/B3):
        # isinstance(sample_error, Exception) consulted
        # a spoofable __class__, misclassifying an
        # interrupt as an ordinary failure or replacing
        # it with a callback's error. Handlers are now
        # structured so the original interrupt instance
        # propagates without classification.
        class SpoofInterrupt(KeyboardInterrupt):
            @property
            def __class__(self):
                return OSError

        class RaisingInterrupt(KeyboardInterrupt):
            # Raise on the first __class__ consultation
            # only: a classification inside the fixture
            # is replaced by the callback's error, while
            # later test-runner formatting still works.
            _class_calls = 0

            @property
            def __class__(self):
                type(self)._class_calls += 1
                if type(self)._class_calls == 1:
                    raise RuntimeError("class callback")
                return KeyboardInterrupt

        real_fstat = os.fstat
        for interrupt in (SpoofInterrupt("stop"),
                          RaisingInterrupt("stop")):
            with self.subTest(interrupt=type(interrupt).__name__):
                source = self.root / (
                    f"r56-spoof-source-{time.monotonic_ns()}")
                destination = self.root / (
                    f"r56-spoof-dest-{time.monotonic_ns()}")
                source.mkdir()
                (source / "entry.txt").write_bytes(b"payload")
                sampled = []

                def fstat_then_interrupt(fd, *args, **kwargs):
                    if not sampled:
                        sampled.append(True)
                        raise interrupt
                    return real_fstat(fd, *args, **kwargs)

                with mock.patch.object(
                        ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                        mock.patch("os.fstat",
                                   fstat_then_interrupt):
                    with self.assertRaises(
                            KeyboardInterrupt) as raised:
                        ConsentFixture._rename_noreplace(
                            source, destination)
                self.assertTrue(sampled,
                                "claim sampling not exercised")
                self.assertIs(raised.exception, interrupt,
                              "interrupt instance was replaced "
                              "or misclassified")
                self.assertEqual(
                    (source / "entry.txt").read_bytes(),
                    b"payload",
                    "source moved after sampling interrupt")

    def test_r56_fallback_descriptor_closes_propagate_first_interrupt(self):
        # Round 67 (Sol r56 defect B1): both fallback
        # descriptor closes swallowed the first
        # interrupt. A close raising the first interrupt
        # now propagates it; only a close running while
        # an interrupt already propagates suppresses.
        real_open = os.open
        real_close = os.close
        real_rename = os.rename
        # Destination claim close after a successful rename.
        source = self.root / "r56-close-source"
        destination = self.root / "r56-close-dest"
        source.mkdir()
        (source / "entry.txt").write_bytes(b"payload")
        interrupt = KeyboardInterrupt("close stop")
        claim_fds = []
        close_fired = []

        def open_tracking(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if str(path) == str(destination):
                claim_fds.append(fd)
            return fd

        def close_then_interrupt(fd):
            if fd in claim_fds and not close_fired:
                close_fired.append(True)
                real_close(fd)
                raise interrupt
            return real_close(fd)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.open", open_tracking), \
                mock.patch("os.close", close_then_interrupt):
            with self.assertRaises(KeyboardInterrupt) as raised:
                ConsentFixture._rename_noreplace(
                    source, destination)
        self.assertTrue(close_fired, "claim close not exercised")
        self.assertIs(raised.exception, interrupt,
                      "first interrupt from claim close was "
                      "swallowed")
        self.assertEqual(
            (destination / "entry.txt").read_bytes(), b"payload",
            "successful rename lost after close interrupt")
        # Temporary cleanup descriptor close during an
        # ordinary rename failure.
        source2 = self.root / "r56-close-source-2"
        destination2 = self.root / "r56-close-dest-2"
        source2.mkdir()
        (source2 / "entry.txt").write_bytes(b"payload")
        interrupt2 = KeyboardInterrupt("cleanup close stop")
        cleanup_fds = []
        close_fired2 = []

        def open_tracking_cleanup(path, flags, *args, **kwargs):
            fd = real_open(path, flags, *args, **kwargs)
            if "claim-cleanup" in str(path):
                cleanup_fds.append(fd)
            return fd

        def close_cleanup_interrupt(fd):
            if fd in cleanup_fds and not close_fired2:
                close_fired2.append(True)
                real_close(fd)
                raise interrupt2
            return real_close(fd)

        def rename_then_fail(src, dst, *args, **kwargs):
            if str(dst) == str(destination2):
                raise OSError(errno.EIO, "rename failed")
            return real_rename(src, dst, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.open", open_tracking_cleanup), \
                mock.patch("os.close", close_cleanup_interrupt), \
                mock.patch("os.rename", rename_then_fail):
            with self.assertRaises(KeyboardInterrupt) as raised:
                ConsentFixture._rename_noreplace(
                    source2, destination2)
        self.assertTrue(close_fired2,
                        "cleanup close not exercised")
        self.assertIs(raised.exception, interrupt2,
                      "first interrupt from cleanup close "
                      "was swallowed")

    def test_r56_interrupted_cleanup_records_generated_claim_location(self):
        # Round 67 (Sol r56 defect B2): interrupted
        # fallback cleanup stranded a claim at its
        # generated cleanup name unrecorded, and an
        # interrupt on the claim open left the created
        # destination unrecorded. Established locations
        # are now recorded at move/creation time.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_unlink = os.unlink
        real_rename = os.rename
        unlink_failed = []
        cleanup_interrupted = []

        def unlink_staged_then_interrupt_cleanup(path, *args,
                                                 **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_interrupted.append(True)
                raise KeyboardInterrupt("cleanup interrupted")
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_rename(src, dst, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.unlink",
                           unlink_staged_then_interrupt_cleanup), \
                mock.patch("os.rename", rename_back_then_fail):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(unlink_failed and cleanup_interrupted,
                        "interrupted cleanup not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        cleanup_entries = [
            path for path in backup.iterdir()
            if "claim-cleanup" in path.name]
        self.assertTrue(
            cleanup_entries,
            "interrupted cleanup left no generated claim "
            "in the restored tree")
        self.assertTrue(
            any(path.name in diagnostic
                for path in cleanup_entries),
            f"generated claim location not recorded: "
            f"{diagnostic}")
        self.assertIn(str(staging / "e0"), diagnostic,
                      "preserved staged entry not named")
        # Claim-open interrupt: the exclusive open
        # creates the destination and is interrupted
        # before returning a descriptor.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "r56-claim-open-trash"))
        staging2 = trash.with_name(trash.name + ".stage")
        real_open = os.open
        open_interrupted = []

        def open_then_interrupt(path, flags, *args, **kwargs):
            if (flags & os.O_EXCL and str(path).startswith("e")
                    and not open_interrupted):
                open_interrupted.append(True)
                fd = real_open(path, flags, *args, **kwargs)
                os.close(fd)
                raise KeyboardInterrupt("claim open interrupted")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.open", open_then_interrupt):
            with self.assertRaises(OSError) as raised:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
        self.assertTrue(open_interrupted,
                        "claim open interrupt not exercised")
        self.assertTrue((staging2 / "e0").exists(),
                        "created claim destination lost")
        self.assertIn(str(staging2 / "e0"),
                      str(raised.exception),
                      "interrupted claim open left its "
                      "destination unrecorded")

    def test_r56_root_restore_locations_reach_discard_diagnostic(self):
        # Round 67 (Sol r56 defect B4): the outer
        # discard lost locations established by root
        # restore — the quarantine root and a usable
        # base for in-tree claims — on both outer
        # handlers. The ledger carries them to the
        # diagnostic.
        real_rename = ConsentFixture._rename_noreplace
        real_unlink = os.unlink
        real_os_rename = os.rename
        # Removal-error route.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        unlink_failed = []
        cleanup_unlink_failed = []
        occupied = []

        def unlink_staged_fails(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            if (kwargs.get("dir_fd") is not None
                    and str(path).startswith("e")
                    and not unlink_failed):
                unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_os_rename(src, dst, *args, **kwargs)

        def occupy_then_restore(cls, src, dst):
            if dst == backup and not occupied:
                occupied.append(True)
                backup.mkdir()
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch("os.unlink", unlink_staged_fails), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(occupy_then_restore)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(
            unlink_failed and cleanup_unlink_failed and occupied,
            "root-restore establishment not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree remains at {candidate}", diagnostic,
                      "established quarantine root dropped")
        self.assertIn(
            f"trace.jsonl (rename claim placeholder "
            f"preserved at {candidate}/trace.jsonl)",
            diagnostic,
            "in-tree claim left without a usable base")
        self.assertTrue((candidate / "trace.jsonl").exists())
        # Clear the first route's quarantined tree so the
        # second route's identical candidate name is free.
        shutil.rmtree(candidate)
        staging_left = candidate.with_name(candidate.name + ".stage")
        if staging_left.exists():
            shutil.rmtree(staging_left)
        if backup.exists():
            backup.rmdir()
        # Foreign-entries route.
        backup2, candidate2, proof2 = (
            self._prepare_recovery_diagnostic())
        real_rename_at = ConsentFixture._rename_noreplace_at
        substituted = []
        cleanup_unlink_failed2 = []
        occupied2 = []

        def substitute_forward(cls, src_fd, src_name,
                               dst_fd, dst_name):
            if dst_name.startswith("e") and not substituted:
                substituted.append(True)
                os.unlink(src_name, dir_fd=src_fd)
                fd = os.open(src_name, os.O_WRONLY | os.O_CREAT,
                             0o600, dir_fd=src_fd)
                try:
                    os.write(fd, b"foreign-bytes")
                finally:
                    os.close(fd)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        def cleanup_unlink_fails2(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed2.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def occupy_then_restore2(cls, src, dst):
            if dst == backup2 and not occupied2:
                occupied2.append(True)
                backup2.mkdir()
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_forward)), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch("os.unlink", cleanup_unlink_fails2), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(occupy_then_restore2)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup2, proof2)
        self.assertTrue(
            substituted and cleanup_unlink_failed2 and occupied2,
            "foreign-route root establishment not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree remains at {candidate2}", diagnostic,
                      "foreign-route quarantine root dropped")
        self.assertIn(
            f"trace.jsonl (rename claim placeholder "
            f"preserved at {candidate2}/trace.jsonl)",
            diagnostic,
            "foreign-route claim left without a usable base")

    def test_r56_normal_staging_return_names_in_tree_claims(self):
        # Round 67 (Sol r56 defect B5): the normal
        # staging return put registered in-tree claims
        # only in the foreign list, so the uncertainty
        # diagnostic dropped them. Ledger entries render
        # on either outcome.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_rename_at = ConsentFixture._rename_noreplace_at
        real_rename = ConsentFixture._rename_noreplace
        real_os_rename = os.rename
        real_unlink = os.unlink
        substituted = []
        cleanup_unlink_failed = []
        restore_failed = []

        def substitute_forward(cls, src_fd, src_name,
                               dst_fd, dst_name):
            if dst_name.startswith("e") and not substituted:
                substituted.append(True)
                os.unlink(src_name, dir_fd=src_fd)
                fd = os.open(src_name, os.O_WRONLY | os.O_CREAT,
                             0o600, dir_fd=src_fd)
                try:
                    os.write(fd, b"foreign-bytes")
                finally:
                    os.close(fd)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        def rename_back_then_fail(src, dst, *args, **kwargs):
            if str(src).startswith("e") and dst == "trace.jsonl":
                raise OSError(errno.EIO, "Input/output error")
            return real_os_rename(src, dst, *args, **kwargs)

        def cleanup_unlink_fails(path, *args, **kwargs):
            if "claim-cleanup" in str(path):
                cleanup_unlink_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def restore_eio(cls, src, dst):
            if dst == backup:
                restore_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_RENAMEAT2_SYSCALL", {}), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(substitute_forward)), \
                mock.patch("os.rename", rename_back_then_fail), \
                mock.patch("os.unlink", cleanup_unlink_fails), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(restore_eio)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(
            substituted and cleanup_unlink_failed
            and restore_failed,
            "normal-return claim route not exercised")
        diagnostic = str(raised.exception)
        self.assertIn("restored location is uncertain", diagnostic)
        self.assertIn(
            "trace.jsonl (rename claim placeholder preserved)",
            diagnostic,
            "in-tree claim dropped from the uncertainty "
            "diagnostic")
        self.assertIn(str(staging / "e0"), diagnostic,
                      "preserved staged entry not named")

    def test_r56_empty_staging_directory_named_after_claim_open_failure(self):
        # Round 67 (Sol r56 defect B6): an empty
        # staging directory surviving a failed claim
        # open produced no scan note and was omitted
        # from the diagnostic. The directory is
        # recorded in the ledger at creation.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_open = os.open
        claim_failed = []

        def open_then_fail_claim(path, flags, *args, **kwargs):
            if str(path) == str(staging) \
                    and flags & os.O_DIRECTORY \
                    and not claim_failed:
                claim_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_open(path, flags, *args, **kwargs)

        with mock.patch("os.open", open_then_fail_claim):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(claim_failed,
                        "staging claim open failure not "
                        "exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        self.assertIn(str(staging), diagnostic,
                      "empty surviving staging directory "
                      "omitted")
        self.assertTrue(staging.is_dir(),
                        "staging directory lost")

    def test_r56_teardown_survivor_named_when_second_removal_interrupted(self):
        # Round 67 (Sol r56 defect B7): teardown
        # identified a surviving staging directory by
        # its held identity, then an interrupted second
        # removal bypassed the handler that recorded
        # it, and the diagnostic named only the old
        # teardown intent. The survivor is now recorded
        # at identification time.
        trash, _target, created_entries = (
            self._staging_recovery_fixture(
                "r56-teardown-survivor-trash"))
        staging = trash.with_name(trash.name + ".stage")
        survivor = self.root / (staging.name + ".survivor")
        real_rmdir = os.rmdir
        relocated = []
        survivor_interrupted = []

        def rmdir_relocate_then_interrupt(path, *args, **kwargs):
            if ".teardown" in str(path) \
                    and kwargs.get("dir_fd") is not None \
                    and not relocated:
                relocated.append(True)
                os.rename(path, survivor.name,
                          src_dir_fd=kwargs["dir_fd"],
                          dst_dir_fd=kwargs["dir_fd"])
                os.mkdir(path, dir_fd=kwargs["dir_fd"])
                return real_rmdir(path, *args, **kwargs)
            if str(path) == survivor.name:
                survivor_interrupted.append(True)
                raise KeyboardInterrupt(
                    "survivor removal interrupted")
            return real_rmdir(path, *args, **kwargs)

        with mock.patch("os.rmdir", rmdir_relocate_then_interrupt):
            try:
                ConsentFixture._remove_attempt_entries(
                    trash, created_entries)
            except OSError as raised:
                diagnostic = str(raised)
            except BaseException as escaped:
                self.fail(
                    "teardown interrupt escaped instead of "
                    f"the survivor diagnostic: "
                    f"{type(escaped).__name__}")
            else:
                self.fail("teardown survivor raised no "
                          "diagnostic")
        self.assertTrue(relocated and survivor_interrupted,
                        "survivor identification/interruption "
                        "not exercised")
        self.assertTrue(survivor.is_dir(),
                        "identified survivor lost")
        self.assertIn(str(survivor), diagnostic,
                      "teardown-identified survivor omitted "
                      "after interrupted second removal")

    def test_staging_failure_never_formats_hostile_pending_error(self):
        # Round 65 (Sol r54 defect 1): the staged entry's
        # unlink raises an OSError whose __str__ raises
        # RuntimeError, and the rename-back then fails, so
        # the staging report is built while that error is
        # pending. Formatting the pending error ran the
        # callback before the fixed handoff. The callback
        # must never run, and the discard diagnostic names
        # the restored tree and the staging location.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_unlink = os.unlink
        real_rename_at = ConsentFixture._rename_noreplace_at
        called = []
        unlink_failed = []
        rename_back_failed = []

        class HostileUnlinkError(OSError):
            def __str__(self):
                called.append(True)
                raise RuntimeError("hostile __str__")

        def unlink_hostile(path, *args, **kwargs):
            if kwargs.get("dir_fd") is not None and not unlink_failed:
                unlink_failed.append(True)
                raise HostileUnlinkError(
                    errno.EIO, "Input/output error")
            return real_unlink(path, *args, **kwargs)

        def rename_back_refused(cls, src_fd, src_name,
                                dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                rename_back_failed.append(True)
                raise OSError(errno.EIO, "Input/output error")
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        with mock.patch("os.unlink", unlink_hostile), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace_at",
                    classmethod(rename_back_refused)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(unlink_failed and rename_back_failed,
                        "staging failure route not exercised")
        self.assertEqual(called, [],
                         "hostile __str__ ran on the staging route")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        staged = list(staging.iterdir())
        self.assertEqual(len(staged), 1,
                         "entry not preserved in staging")
        self.assertIn(str(staged[0]), diagnostic,
                      "staging location not named in the "
                      "discard diagnostic")
        self.assertEqual(staged[0].read_bytes(), b"attempt-bytes")

    def test_foreign_entry_failed_restore_reports_uncertainty(self):
        # Round 65 (Sol r54 defect 3): a foreign entry is
        # preserved and the rename-back fails with EIO. The
        # restore on this route sat outside the guarded
        # handoff, so the helper's formatted
        # quarantine-location error escaped, contradicting
        # the document contract. The diagnostic must be the
        # fixed uncertainty text with no quarantine-location
        # claim; the tree stays preserved at its quarantine
        # name, unreported.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        (backup / ".opg-discard-forged removal staging").write_bytes(
            b"foreign-bytes")
        real_rename = ConsentFixture._rename_noreplace
        restore_failed = []

        def rename_back_eio(cls, src, dst):
            if dst == backup:
                restore_failed.append(True)
                raise OSError(errno.EIO, "Input/output error",
                              str(src))
            return real_rename(src, dst)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace",
                classmethod(rename_back_eio)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(restore_failed,
                        "failed restore not exercised")
        diagnostic = str(raised.exception)
        self.assertIn("restored location is uncertain", diagnostic)
        self.assertNotIn("tree remains at", diagnostic,
                         "diagnostic promises a quarantine location")
        self.assertNotIn(".opg-discard-", diagnostic,
                         "diagnostic carries a quarantine path")
        self.assertFalse(backup.exists(),
                         "canonical path reappeared after failed restore")
        self.assertEqual(
            (candidate / ".opg-discard-forged removal staging").read_bytes(),
            b"foreign-bytes",
            "foreign entry not preserved in the quarantined tree")
        self.assertFalse((candidate / "trace.jsonl").exists(),
                         "attempt entry not removed before restore")

    def test_restore_interrupt_propagates_unchanged(self):
        # Round 65 (Sol r54 defect 4): the quarantine root
        # rmdir fails with OSError and the recovery
        # rename-back raises KeyboardInterrupt (then, in a
        # second run, SystemExit). The recovery catch
        # converted the interrupt into an ordinary cleanup
        # OSError. Interrupts must propagate unchanged.
        for interrupt in (KeyboardInterrupt, SystemExit):
            with self.subTest(interrupt=interrupt.__name__):
                backup, candidate, proof = (
                    self._prepare_recovery_diagnostic())
                real_rmdir = Path.rmdir
                real_rename = ConsentFixture._rename_noreplace
                rmdir_failed = []
                rename_interrupted = []

                def rmdir_root_fails(path_self, *args, **kwargs):
                    if path_self == candidate and not rmdir_failed:
                        rmdir_failed.append(True)
                        raise OSError(errno.EIO,
                                      "Input/output error")
                    return real_rmdir(path_self, *args, **kwargs)

                def rename_interrupt(cls, src, dst):
                    if dst == backup:
                        rename_interrupted.append(True)
                        raise interrupt
                    return real_rename(src, dst)

                with mock.patch.object(Path, "rmdir",
                                       rmdir_root_fails), \
                        mock.patch.object(
                            ConsentFixture, "_rename_noreplace",
                            classmethod(rename_interrupt)):
                    with self.assertRaises(interrupt):
                        self.fx._discard_attempt_backup(backup, proof)
                self.assertTrue(rmdir_failed and rename_interrupted,
                                "interrupt route not exercised")
                # The interrupted restore leaves the tree at
                # its quarantine name; clear it so the next
                # iteration's identical candidate name is free.
                if candidate.exists():
                    shutil.rmtree(candidate)

    def test_discard_names_staging_location_after_successful_restore(self):
        # Round 65 (Sol r54 defect 5): through the discard
        # entry point, an entry stranded in the staging
        # sibling by an interrupted rename-back, with the
        # quarantine root then restoring successfully. The
        # staging helper identifies the preserved entry, but
        # the outer handler replaced its report with the
        # canonical-root message. The discard diagnostic
        # must name the staging location alongside the
        # restored tree.
        backup, candidate, proof = self._prepare_recovery_diagnostic()
        staging = candidate.with_name(candidate.name + ".stage")
        real_rename_at = ConsentFixture._rename_noreplace_at
        swapped = []
        rename_back_attempts = []

        def rename_at_with_swap(cls, src_fd, src_name,
                                dst_fd, dst_name):
            result = real_rename_at(src_fd, src_name,
                                    dst_fd, dst_name)
            if src_name == "trace.jsonl" \
                    and dst_name.startswith("e") and not swapped:
                swapped.append(True)
                (staging / dst_name).write_bytes(
                    b"foreign-regular-bytes")
            return result

        def rename_back_interrupt(cls, src_fd, src_name,
                                  dst_fd, dst_name):
            if src_name.startswith("e") and dst_name == "trace.jsonl":
                rename_back_attempts.append(True)
                raise KeyboardInterrupt
            return rename_at_with_swap(cls, src_fd, src_name,
                                       dst_fd, dst_name)

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(rename_back_interrupt)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(swapped and rename_back_attempts,
                        "stranded staging entry not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(f"tree restored at {backup}", diagnostic)
        staged = list(staging.iterdir())
        self.assertEqual(len(staged), 1,
                         "entry not preserved in staging")
        self.assertEqual(staged[0].read_bytes(),
                         b"foreign-regular-bytes")
        self.assertIn(str(staged[0]), diagnostic,
                      "discard diagnostic dropped the staging "
                      "location")
        self.assertTrue(backup.is_dir(),
                        "quarantine root not restored")
        self.assertFalse(candidate.exists(),
                         "quarantine name still present")

    def test_root_rmdir_failure_names_restored_tree(self):
        # Round 36 (Sol r35 defect 1): the
        # quarantine root's rmdir fails with the
        # trash path as the error filename, the
        # follow-up walk finds no entries, and the
        # handler restores the tree before
        # re-raising. The diagnostic named the
        # quarantine path although the tree was
        # back at the canonical path. The
        # corrected diagnostic names the restored
        # tree, and no link of its exception chain
        # resurrects the quarantine name.
        backup = self.root / "root-rmdir-backup"
        backup.mkdir()
        target = backup / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(
                    os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        token = "root-rmdir-token-0123456789abcdef"
        candidate = backup.with_name(
            ".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, created_entries)
        real_rmdir = Path.rmdir
        rmdir_failed = []

        def rmdir_root_fails(path_self, *args, **kwargs):
            if path_self == candidate and not rmdir_failed:
                rmdir_failed.append(True)
                raise OSError(
                    errno.EIO, "Input/output error",
                    str(candidate))
            return real_rmdir(path_self, *args, **kwargs)

        with mock.patch.object(Path, "rmdir",
                               rmdir_root_fails):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(rmdir_failed,
                        "root rmdir failure not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            f"tree restored at {backup}", diagnostic,
            "diagnostic does not name the restored tree")
        self.assertNotIn(
            ".opg-discard-", diagnostic,
            "diagnostic carries stale quarantine path")
        chain = []
        seen = set()
        error = raised.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertFalse(
            any(".opg-discard-" in message
                for message in chain),
            f"exception chain resurrects quarantine "
            f"path: {chain}")
        self.assertTrue(backup.is_dir(),
                        "tree not restored to canonical path")
        self.assertFalse(candidate.exists(),
                         "quarantine name still present "
                         "after restore")

    def test_restore_retry_success_names_restored_tree(self):
        # Round 36 (Sol r35 defect 2): on a
        # post-quarantine ownership mismatch the
        # first restore fails transiently and
        # reports "tree remains at" the quarantine
        # name; the handler retries the restore,
        # which succeeds, but the bare re-raise
        # still told the caller the tree remained
        # quarantined. The corrected diagnostic
        # reports the tree restored at the
        # canonical path.
        backup = self.root / "restore-retry-backup"
        backup.mkdir()
        (backup / "trace.jsonl").write_bytes(
            b"attempt-bytes")
        token = "restore-retry-token-0123456789abcde"
        candidate = backup.with_name(
            ".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, {})
        real_rename = ConsentFixture._rename_noreplace
        restore_failed = []

        def rename_restore_transient(cls, src, dst):
            if dst == backup and not restore_failed:
                restore_failed.append(True)
                raise OSError(
                    errno.EIO, "Input/output error",
                    str(src))
            return real_rename(src, dst)

        with mock.patch.object(
                self.fx, "_backup_owned_by_attempt",
                side_effect=[True, False]), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(rename_restore_transient)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(restore_failed,
                        "transient restore failure not "
                        "exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            f"tree restored at {backup}", diagnostic,
            "diagnostic does not report the restored "
            "tree")
        self.assertNotIn(
            "tree remains at", diagnostic,
            "diagnostic still claims the tree remains "
            "quarantined")
        self.assertNotIn(
            ".opg-discard-", diagnostic,
            "diagnostic carries stale quarantine path")
        chain = []
        seen = set()
        error = raised.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertFalse(
            any(".opg-discard-" in message
                for message in chain),
            f"exception chain resurrects quarantine "
            f"path: {chain}")
        self.assertEqual(
            (backup / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "tree not restored to canonical path")
        self.assertFalse(candidate.exists(),
                         "quarantine name still present "
                         "after restore")

    def test_backslash_parent_root_rmdir_names_restored_tree(self):
        # Round 37 (Sol r36 defect 1): with a
        # backslash in the backup parent's name,
        # the root-rmdir OSError renders its
        # filename repr-escaped, so the raw trash
        # path never appears in the error text and
        # a substring guard returned the stale
        # error. The corrected diagnostic names
        # the restored tree.
        parent = self.root / "team\\qa"
        parent.mkdir()
        backup = parent / "raw-backup"
        backup.mkdir()
        target = backup / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(
                    os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        token = "backslash-rmdir-token-0123456789ab"
        candidate = backup.with_name(
            ".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, created_entries)
        real_rmdir = Path.rmdir
        rmdir_failed = []

        def rmdir_root_fails(path_self, *args, **kwargs):
            if path_self == candidate and not rmdir_failed:
                rmdir_failed.append(True)
                raise OSError(
                    errno.EIO, "Input/output error",
                    str(candidate))
            return real_rmdir(path_self, *args, **kwargs)

        with mock.patch.object(Path, "rmdir",
                               rmdir_root_fails):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(rmdir_failed,
                        "root rmdir failure not exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            f"tree restored at {backup}", diagnostic,
            "diagnostic does not name the restored tree")
        self.assertNotIn(
            ".opg-discard-", diagnostic,
            "diagnostic carries stale quarantine path")
        self.assertTrue(backup.is_dir(),
                        "tree not restored to canonical path")
        self.assertFalse(candidate.exists(),
                         "quarantine name still present "
                         "after restore")

    def test_backslash_parent_restore_retry_names_restored_tree(self):
        # Round 37 (Sol r36 defect 1): on the
        # restore-retry path the raw trash path
        # reaches the rewrite, and a plain
        # re.sub replacement string reads the
        # restored path's backslash as a regex
        # escape, raising re.error while the
        # original exception is active. The
        # corrected diagnostic reports the tree
        # restored, with no regex failure.
        parent = self.root / "team\\qa"
        parent.mkdir()
        backup = parent / "raw-backup"
        backup.mkdir()
        (backup / "trace.jsonl").write_bytes(
            b"attempt-bytes")
        token = "backslash-retry-token-0123456789a"
        candidate = backup.with_name(
            ".opg-discard-" + token[:16])
        proof = (
            ConsentFixture._backup_path_identity(backup),
            token, True, {})
        real_rename = ConsentFixture._rename_noreplace
        restore_failed = []

        def rename_restore_transient(cls, src, dst):
            if dst == backup and not restore_failed:
                restore_failed.append(True)
                raise OSError(
                    errno.EIO, "Input/output error",
                    str(src))
            return real_rename(src, dst)

        with mock.patch.object(
                self.fx, "_backup_owned_by_attempt",
                side_effect=[True, False]), \
                mock.patch.object(
                    ConsentFixture, "_rename_noreplace",
                    classmethod(rename_restore_transient)):
            with self.assertRaises(OSError) as raised:
                self.fx._discard_attempt_backup(backup, proof)
        self.assertTrue(restore_failed,
                        "transient restore failure not "
                        "exercised")
        diagnostic = str(raised.exception)
        self.assertIn(
            f"tree restored at {backup}", diagnostic,
            "diagnostic does not report the restored "
            "tree")
        self.assertNotIn(
            "tree remains at", diagnostic,
            "diagnostic still claims the tree remains "
            "quarantined")
        self.assertNotIn(
            ".opg-discard-", diagnostic,
            "diagnostic carries stale quarantine path")
        self.assertEqual(
            (backup / "trace.jsonl").read_bytes(),
            b"attempt-bytes",
            "tree not restored to canonical path")
        self.assertFalse(candidate.exists(),
                         "quarantine name still present "
                         "after restore")


















































    def test_endless_dict_items_bounded_rebuild_linear(self):
        # Round 65 (Sol r54 defect 2): the diagnostic
        # renders from the fixture-owned recovery record
        # and never reads the pending exception's payload,
        # so discard cost must not scale with payload size
        # or iteration behavior. Only the discard
        # operation is timed — fixture setup and the
        # filesystem assertions run outside the timed
        # region, so setup cost cannot mask a superlinear
        # diagnostic — and the payload is seeded with the
        # helper's actual quarantine candidate path.
        def run_timed(build_error):
            backup, candidate, proof = (
                self._prepare_recovery_diagnostic())
            error = build_error(candidate)
            real_rmdir = Path.rmdir
            fired = []

            def fail_quarantine_rmdir(path_self, *args, **kwargs):
                if path_self == candidate:
                    fired.append(True)
                    raise error
                return real_rmdir(path_self, *args, **kwargs)

            with mock.patch.object(Path, "rmdir",
                                   fail_quarantine_rmdir):
                started = time.process_time()
                try:
                    self.fx._discard_attempt_backup(backup, proof)
                except OSError as raised:
                    diagnostic = raised
                else:
                    self.fail("discard did not raise")
                elapsed = time.process_time() - started
            self.assertTrue(fired,
                            "injected rmdir failure did not fire")
            self.assertTrue(backup.is_dir(),
                            "tree not restored after timed discard")
            self.assertFalse((backup / "trace.jsonl").exists(),
                             "attempt entry not removed")
            self.assertFalse(candidate.exists(),
                             "quarantine name still present")
            return elapsed, backup, diagnostic

        class EndlessDict(dict):
            def items(self):
                return (
                    (index, str(self.location))
                    for index in itertools.count())

        def endless_error(candidate):
            payload = EndlessDict()
            payload.location = candidate
            error = OSError(f"failed at {candidate}")
            error.placeholder_location = payload
            return error

        # The bound is process time, not wall time: an
        # unbounded payload read never returns, so a 45s
        # CPU bound still falsifies it.
        elapsed, backup, corrected = run_timed(endless_error)
        self.assertLess(
            elapsed, 45,
            "endless dict items were read without bound")
        self.assertIn(
            str(backup), str(corrected),
            "endless dict location blocked the restored report")

        # Linearity is asserted as a process-time scaling
        # ratio: a diagnostic whose cost grew
        # superlinearly with payload size would show ~16x
        # for a 4x size increase; the 8x bound separates
        # that from the payload-independent discard cost.
        def nested_location(size, candidate):
            nodes = [(str(candidate),)]
            for _index in range(size - 1):
                nodes.append((nodes[-1],))
            return tuple(reversed(nodes))

        def rebuild_cpu(size):
            # Best-of-3 with collection suspended during
            # the timed discard — GC pauses scale with heap
            # growth and inflated the large-size process
            # time under load.
            import gc as _gc

            best = None
            for _trial in range(3):
                def sized_error(candidate, size=size):
                    error = OSError(f"failed at {candidate}")
                    error.placeholder_location = \
                        nested_location(size, candidate)
                    return error

                _gc.disable()
                try:
                    elapsed, backup, corrected = \
                        run_timed(sized_error)
                finally:
                    _gc.enable()
                self.assertIn(
                    str(backup), str(corrected),
                    "fixture-owned recovery location "
                    "was not rendered")
                if best is None or elapsed < best:
                    best = elapsed
            return best

        small_cpu = rebuild_cpu(1500)
        large_cpu = rebuild_cpu(6000)
        self.assertLess(
            large_cpu, 8 * small_cpu,
            "discard cost scaled superlinearly with payload size")
        self.assertLess(
            large_cpu, 30,
            "discard exceeded the absolute CPU bound")

    def test_fifo_substituted_at_source_does_not_hang(self):
        # Round 28 (Sol r27 defect 3): a FIFO is
        # substituted for the verified file after
        # second-phase verification and renamed
        # into staging. The staged identity check
        # must type-check without a blocking open:
        # opening a writerless FIFO read-only
        # blocks forever, so cleanup would hang
        # instead of restoring and reporting the
        # substitution. The cleanup runs in a
        # thread with a timeout guard so a hang
        # fails the test instead of the suite.
        trash = self.root / "staging-fifo-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_rename_at = ConsentFixture._rename_noreplace_at
        substituted = []

        def fifo_then_rename(cls, src_fd, src_name,
                             dst_fd, dst_name):
            if not substituted:
                substituted.append(True)
                os.unlink(src_name, dir_fd=src_fd)
                os.mkfifo(src_name, dir_fd=src_fd)
            return real_rename_at(src_fd, src_name,
                                  dst_fd, dst_name)

        outcome = {}

        def run_cleanup():
            try:
                outcome["foreign"] = (
                    ConsentFixture._remove_attempt_entries(
                        trash, created_entries))
            except BaseException as error:  # noqa: BLE001
                outcome["error"] = error

        with mock.patch.object(
                ConsentFixture, "_rename_noreplace_at",
                classmethod(fifo_then_rename)):
            worker = threading.Thread(target=run_cleanup,
                                      daemon=True)
            worker.start()
            worker.join(timeout=20)
        self.assertFalse(worker.is_alive(),
                         "cleanup hung on the substituted FIFO")
        self.assertTrue(substituted,
                        "FIFO substitution not exercised")
        self.assertNotIn("error", outcome,
                         f"cleanup raised: {outcome.get('error')}")
        self.assertTrue(stat.S_ISFIFO(os.lstat(target).st_mode),
                        "substituted FIFO not restored to its "
                        "path")
        self.assertEqual(outcome["foreign"], ["trace.jsonl"],
                         "substituted FIFO omitted from the "
                         "foreign report")

    def test_fifo_at_entry_path_does_not_hang_verification(self):
        # Round 28 (Sol r27 defect 3, audit): the
        # entry verifies as a regular file by stat
        # and a FIFO is substituted before the
        # verification open. The open must not
        # block on the writerless FIFO: it is
        # nonblocking, the descriptor's signature
        # refuses the entry, and the FIFO is
        # preserved and reported.
        trash = self.root / "entry-fifo-trash"
        trash.mkdir()
        target = trash / "trace.jsonl"
        target.write_bytes(b"attempt-bytes")
        created_entries = {
            "trace.jsonl": (
                ConsentFixture._entry_signature(os.lstat(target)),
                hashlib.sha256(b"attempt-bytes").hexdigest()),
        }
        real_open = os.open
        substituted = []

        def open_then_fifo(path, flags, *args, **kwargs):
            # Phase-two verification addresses the
            # entry by name through the held parent
            # descriptor; substitute the FIFO in
            # the stat-to-open window of that call.
            if kwargs.get("dir_fd") is not None \
                    and path == "trace.jsonl" \
                    and not substituted:
                substituted.append(True)
                os.unlink(path, dir_fd=kwargs["dir_fd"])
                os.mkfifo(path, dir_fd=kwargs["dir_fd"])
            return real_open(path, flags, *args, **kwargs)

        outcome = {}

        def run_cleanup():
            try:
                outcome["foreign"] = (
                    ConsentFixture._remove_attempt_entries(
                        trash, created_entries))
            except BaseException as error:  # noqa: BLE001
                outcome["error"] = error

        with mock.patch("os.open", open_then_fifo):
            worker = threading.Thread(target=run_cleanup,
                                      daemon=True)
            worker.start()
            worker.join(timeout=20)
        self.assertFalse(worker.is_alive(),
                         "cleanup hung verifying the FIFO entry")
        self.assertTrue(substituted,
                        "FIFO substitution not exercised")
        self.assertNotIn("error", outcome,
                         f"cleanup raised: {outcome.get('error')}")
        self.assertTrue(stat.S_ISFIFO(os.lstat(target).st_mode),
                        "FIFO entry removed or altered")
        self.assertEqual(outcome["foreign"], ["trace.jsonl"],
                         "FIFO entry omitted from the foreign "
                         "report")

    def test_post_mkdir_sampling_failure_not_masked_by_open(self):
        # Round 27 (Sol r26 defect 2): the lstat
        # sampling a just-created backup directory
        # fails, and the holding open would fail too
        # (the directory was removed in between). The
        # round-26 code attempted the open anyway, so
        # the open's error surfaced and the chained
        # sampling diagnostic was never reached. A
        # sampling failure now takes the fail-closed
        # path before any open: the raised error
        # names the sampling failure and chains it.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        nested = backup / "nested"
        real_lstat = os.lstat
        real_open = os.open
        sample_failed = []
        open_attempts = []

        def lstat_failing_sample(path, *args, **kwargs):
            if Path(path) == nested and not sample_failed:
                sample_failed.append(True)
                raise FileNotFoundError(
                    errno.ENOENT, "sampling lstat refused")
            return real_lstat(path, *args, **kwargs)

        def open_failing(path, flags, mode=0o777, *, dir_fd=None):
            if (flags & os.O_DIRECTORY) and Path(path) == nested:
                open_attempts.append(True)
                raise FileNotFoundError(
                    errno.ENOENT, "holding open refused")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        def runner(path):
            sources = capture_inputs(path)
            extra_dir = Path(path) / "nested"
            extra_dir.mkdir()
            (extra_dir / "extra.txt").write_bytes(b"nested-bytes")
            return sources

        with mock.patch.object(os, "lstat", lstat_failing_sample), \
                mock.patch.object(os, "open", open_failing):
            with self.assertRaises(OSError) as caught:
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(sample_failed, "sampling failure not exercised")
        self.assertFalse(
            open_attempts,
            "holding open attempted on an unsampled creation")
        chain = []
        seen = set()
        error = caught.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(
            any("could not be sampled after creation" in entry
                for entry in chain),
            "sampling failure masked by the open failure: "
            f"{chain}")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

    def test_quarantine_root_recreation_named_in_error(self):
        # Round 26 (Sol r25 defect 1, caller arm): an
        # entry recreated after cleanup's final walk,
        # while the quarantine root is being removed,
        # must be named in the preserved-entries error
        # — never surfaced as a bare ENOTEMPTY.
        self.consent_both_a()
        backup = self.root / "pilot" / "backups" / SESSION_ID / "raw"
        real_rmdir = Path.rmdir
        recreated = []

        def rmdir_then_recreate(path_self, *args, **kwargs):
            if path_self.name.startswith(".opg-discard-") \
                    and not recreated:
                recreated.append(True)
                (path_self / "trace.jsonl").write_bytes(
                    b"recreated-after-walk")
                raise OSError(errno.ENOTEMPTY,
                              "Directory not empty")
            return real_rmdir(path_self, *args, **kwargs)

        def copytree_partial_then_fails(src, dst, *args, **kwargs):
            (Path(dst) / "trace.jsonl").write_bytes(b"partial-bytes")
            raise PermissionError("copy refused mid-copy")

        def runner(path):
            return capture_inputs(path)

        with mock.patch.object(Path, "rmdir", rmdir_then_recreate), \
                mock.patch.object(shutil, "copytree",
                                  copytree_partial_then_fails):
            with self.assertRaises(OSError) as caught:
                self.fx.start_trial(SESSION_ID, runner)
        self.assertTrue(recreated, "post-walk recreation not exercised")
        chain = []
        seen = set()
        error = caught.exception
        while error is not None and id(error) not in seen:
            seen.add(id(error))
            chain.append(str(error))
            error = error.__cause__ or error.__context__
        self.assertTrue(
            any("foreign entries preserved" in entry
                and "trace.jsonl" in entry for entry in chain),
            "quarantine-root recreation surfaced as a bare "
            f"ENOTEMPTY instead of naming the entry: {chain}")
        self.assertEqual((backup / "trace.jsonl").read_bytes(),
                         b"recreated-after-walk",
                         "recreated entry not restored with the "
                         "preserved backup")
        self.assertFalse(self.fx.records[SESSION_ID]["completed"])
        self._assert_attempt_bindings_cleared()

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
                       "every receipt emission", "notification-bearing",
                       "cross-process file lock", "TMPDIR", "swap-phase",
                       "byte-identical", "canonical", "fresh fixture",
                       "missing backup", "disk state", "serialized",
                       "explicit", "thread-scoped", "write-ahead",
                       "preempts", "opaque IDs", "refused_invalid_recipient",
                       "inode", "malformed journal", "no-journal",
                       "scratch presence alone", "global order",
                       "revocation marker", "fsynced", "every journal phase",
                       "case-insensitive", "at-fork", "unlink gap",
                       "10,000-level", "prior binding untouched",
                       "actor ID as a label",
                       "inherited section", "own flock",
                       "directory fsync", "storage honoring fsync",
                       "invalid role", "fails the withdrawal closed",
                       "commit point", "post-binding cleanup",
                       "confirmation persist", "immediately before every",
                       "hook ordering", "lazy pid-check",
                       "durability witness", "pending",
                       "all-or-nothing", "mixed copies",
                       "preemption", "directory fds",
                       "pinned fds", "monotonic",
                       "list-valued label", "both copies",
                       "session's recorded", "never the journal's own claim",
                       "wrong digests",
                       "duplicate closed", "open file",
                       "validated witness", "empty, torn, or mismatched",
                       "malicious writer fabricating",
                       "publishes durability under the consent flock",
                       "durably before use", "never reuse",
                       "post-confirmation", "non-cooperating writer",
                       "journal unlink is the last step",
                       "already repaired", "stale persisted",
                       "in-flight registry", "acquisition window",
                       "crash-monotonic", "never truncates",
                       "fabrication of the witness alone",
                       "confirmed-but-unfinalized", "finalized",
                       "undo_started", "already restored",
                       "unverified bytes", "anchored trace",
                       "pending-open", "open-to-register",
                       "revocation flock", "sync receipt",
                       "sync success is tracked explicitly",
                       "overlapping cooperating retries",
                       "missing `finalized` field",
                       "undo_restoring_<copy>",
                       "descriptors 0-2",
                       "renamed into place only after its content sync",
                       "never becomes visible",
                       "guarded commit section",
                       "reentrant",
                       "runner-boundary",
                       "zero runner calls",
                       "completion gate",
                       "abort-discard exception",
                       "current start attempt",
                       "never consented into retention",
                       "pending-evidence deletion",
                       "held open across",
                       "verify presence, identity, and content",
                       "missing evidence is never skipped",
                       "check-then-act",
                       "presence set",
                       "regular files by lstat",
                       "directory entry itself",
                       "positive ownership proof",
                       "owner marker",
                       "source scan",
                       "identity-bound",
                       "rename quarantine",
                       "attempt-unique trash",
                       "owner marker is removed",
                       "full identity",
                       "inode number",
                       "consecutive identical",
                       "directory listing",
                       "literal last observation",
                       "reverse order",
                       "backup destination is never",
                       "entry-scoped",
                       "foreign entries are preserved",
                       "atomic no-replace",
                       "RENAME_NOREPLACE",
                       "indeterminate restore\nuses fixed uncertainty text",
                       "recovery ledger by\nthe staging operation that established them",
                       "bounded operation-scoped\nrecovery ledger",
                       "signal the call did not establish",
                       "established quarantine root",
                       "foreign names inside staging are\nnever named",
                       "dies with the operation",
                       "first interrupt",
                       "bounded operation-scoped\nrecovery ledger",
                       "exception graph is not traversed or repaired",
                       "Inode zero means unknown",
                       "interleaved",
                       "identity signature",
                       "last check before completion",
                       "closed on every exit path",
                       "substituted during the final evidence read",
                       "creation-derived",
                       "held placeholder",
                       "full signature",
                       "content digest",
                       "inode number alone",
                       "recycled",
                       "per-file observation cutoff",
                       "while confirmation is still running",
                       "only after confirmation",
                       "all\nsampled metadata equal",
                       "three rotations",
                       "in-place rewrite",
                       "capability",
                       "withdrawal cutoff",
                       "identity sample taken immediately after",
                       "post-completion withdrawal",
                       "Removal consumes\nownership",
                       "recreated at the\njust-removed path",
                       "identity-bound\nthrough removal staging",
                       "renamed — atomically, without replacing",
                       "attempt-owned staging directory",
                       "re-verified there against its",
                       "unlinked only on a match",
                       "preserved in\nstaging with its staging location named",
                       "cooperating writers never mutate",
                       "directory substituted for the verified",
                       "staging intent is recorded before the forward",
                       "names the staging location where the",
                       "every exception",
                       "only a\nfile-not-found result proves the staged name",
                       "recovery ledger before its open attempt",
                       "claimed by a no-replace\nrename to a teardown-unique name",
                       "renamed\ndirectory still names the claimed directory",
                       "Reporting on an exception exit\nruns after teardown",
                       "records its candidate name before the\nclaim rename",
                       "every descriptor close is attempted",
                       "both a surviving claimed directory and a\nreoccupied staging pathname",
                       "second\nidentity-verified removal attempt",
                       "ledger record when verification cannot observe",
                       "recorded but unverified instead of being dropped",
                       "closed inside the rename's\ncleanup",
                       "placeholder is\nnever left behind unreported",
                       "cleanup name carries a per-attempt\ntoken",
                       "failure to draw that token",
                       "signals the\ndestination like any other cleanup failure",
                       "nonempty\nforeign directory that replaces such a claim",
                       "by tree-relative path",
                       "Every raised diagnostic follows\nthe same rule",
                       "relative path is computed at\nestablishment",
                       "every stranded location is\nrecorded and named",
                       "path\nwithin the restored tree",
                       "identity is sampled from\nits held descriptor",
                       "unlinked only on an identity match",
                       "substituted for the placeholder\nis renamed back and preserved",
                       "quarantine claim directory",
                       "substitute directory installed at the",
                       "type-check before",
                       "hanging cleanup on a blocking open",
                       "sample the created directory likewise fails",
                       "names the sampling failure",
                       "byte-identical rebuild leaves",
                       ):
            self.assertIn(needle, text)
        self.assertNotIn("consent record export view", text)
        self.assertNotIn(
            "inside the post-confirmation bound stated below", text)
        for name in HANDOFF_FILES:
            self.assertIn(name, text)


if __name__ == "__main__":
    unittest.main()
