"""Host-local lease supervisor around the gated native (CARLA) run.

One supervisor instance guards one dedicated simulator world on one host.
It wraps the existing gated run (``opg.carla_session.run_carla_session`` or
an equivalent bounded runner); it is not a second simulation loop and never
ticks, spawns, or destroys anything itself.

Ownership model, stated plainly:

- A host-local exclusive file lock (``flock``) is acquired before any
  mutation and serializes *cooperating* contenders on this host. The lock
  prevents cooperating rivals from running concurrently; it proves nothing
  about external or non-cooperating clients. Sole tick ownership is never
  inferred from the lock, from a token, or from a port number.
- A lease is granted only against a validated episode plan (or its
  horizon): the expected native tick count — plan horizon plus the one
  priming tick the gated episode executes first — is bound at grant
  time, never declared by the caller at run time. A run cannot certify
  a short or zero-tick execution against a count it chose itself. Plan
  identity is bound too: the run's result must echo the grant-bound
  plan digest, and the run-time timeout may not exceed the plan
  timeout bound at grant time.
- Before a lease is granted, injected read-only inspections must show a
  dedicated world under operator control: no TrafficManager or
  ScenarioRunner auto-ticker, no unowned clients, settings compatible with
  the fixed 0.05 s step, and a consistent tick/snapshot frame pair.
- The supervisor snapshots the clock-related settings subset and handle
  fingerprints before the run and re-verifies them afterwards. A run is
  only "cleaned" when cleanup is verified (snapshotted settings subset
  restored, handles unchanged, frame advance exact) and the runner
  positively confirms teardown: a success result must carry
  ``cleanup_status == "complete"``, and a runner failure returns the
  world to idle only when the failure itself carries teardown
  confirmation (``cleanup_error is False`` or ``cleanup_status ==
  "complete"``) — a plain exception supplies no teardown evidence and
  quarantines. Settings outside the snapshotted subset are not
  verified by the supervisor. A hard timeout or any verification
  failure quarantines the world.
- Quarantine is persisted durably, separately from the mutable state
  file: an initialization marker and a quarantine marker live beside the
  state file and are fsynced with state transitions. Deleting the state
  file after initialization — or after quarantine — fails closed into
  quarantine; it never returns the world to idle. Quarantine evidence is
  cleared only by an explicit operator reset backed by fresh
  inspections, and that reset also repairs corrupt markers so a
  completed reset actually re-enables claims. A persistence step whose
  fsync fails is never treated as durable: the transition fails closed
  into quarantine, and the host flock is released on every failure
  path — a persistence failure can never strand the lock. Lock
  release is ownership-checked by token, so closing a stale lease
  cannot free a newer lease's flock, and the run-started flag is set
  under the close mutex before invocation, so a racing close cannot
  drop the flock ahead of the runner. Reset is generation-bound,
  attempt-bound, and commit-record-gated: claims require the state
  record, the init marker, and a separate reset commit record to
  all carry the same generation and the same reset-attempt nonce
  with no quarantine marker present. Each reset attempt mints a
  fresh nonce and advances the generation past every generation
  any JSON-parseable record carries as a valid nonnegative
  integer — including an otherwise malformed record, whose
  parseable generation still enters the scan; if any record is
  unreadable (a transient read error, as opposed to corrupt
  content), reset refuses outright rather than guess a
  generation, so a stale commit record can never validate a
  later attempt. Reset writes the commit record — fsynced,
  still unsealed — while the quarantine marker is still
  asserted, unlinks the marker and fsyncs the directory, and
  only then seals the commit record: claims require a sealed
  commit record, so the commit is not claimable until the
  unlink's fsync has succeeded, and an unlink fsync failure
  denies claims in the same boot even when every restore write
  and unlink also fails. The seal rename is the commit point:
  a seal visible to a re-read commits the reset in the same
  boot even if its directory fsync fails (a confirming fsync
  is attempted first; after a crash the unsealed record may
  resurrect, which denies claims — the safe direction). Any
  failure before the seal lands — including KeyboardInterrupt
  or SystemExit anywhere in the commit region — restores
  non-claimable visibility through independent avenues (the
  quarantine marker, a quarantined state record, an init
  re-base, and record unlinks) before the flock is released
  and the failure re-raised; restore catches BaseException on
  each avenue so one interrupted avenue cannot skip the rest,
  and it never unlinks the last evidence record — a sole
  remaining record already denies claims, and a record-free
  directory would read as fresh. Restore never writes a commit
  record, so it can never manufacture the missing commit
  evidence that claims require. The lock file itself is
  prior-use evidence by existence: a lock file present before
  initialization — even size-zero or partial, as a holder
  interrupted mid-write leaves it — refuses fresh
  initialization, which only a lock file this very
  initialization created (O_EXCL) can permit. Clock readings and timeouts are
  validated like the gated session's and compared exactly
  (integer readings and integer timeouts are never rounded
  through float; elapsed arithmetic is exact rational
  arithmetic; a Fraction timeout is snapshotted to an exact
  built-in Fraction from its stored numerator and denominator
  before any comparison, so a Fraction subclass with lying or
  raising comparisons can neither pass validation dishonestly
  nor strand the lease at the deadline comparison): a
  non-finite start reading refuses before invocation, and a
  backward or non-finite elapsed reading quarantines as a clock
  fault, distinct from a deadline timeout. A supervisor that starts and finds a previous lease
  interrupted mid-flight (leased/running/cleaned) re-reads the state
  under the host lock before recovering, so it cannot overwrite a
  rival's completed cleanup, and quarantines only a lease that is
  still interrupted under the lock.
- The supervisor never retries a failed run automatically, never steals a
  live lock, and never destroys foreign actors. Refusal and quarantine are
  the only responses to foreign ownership.

This module performs no network access and imports no CARLA package. Real
inspection wiring against a live server is host qualification work; see
``docs/native/ownership.md``. Nothing here is host evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic
import uuid

try:
    import fcntl
except ImportError:  # pragma: no cover - native hosts are POSIX (T02)
    fcntl = None

SCHEMA = "opg.native-supervisor-state.v1"
INIT_SCHEMA = "opg.native-supervisor-init.v1"
QUARANTINE_SCHEMA = "opg.native-supervisor-quarantine.v1"
COMMIT_SCHEMA = "opg.native-supervisor-commit.v1"
FIXED_DELTA_SECONDS = 0.05
# The gated episode (opg.carla_episode.run_carla_episode) executes one
# priming native step before its horizon steps, so a plan with horizon H
# executes H + 1 native ticks. The lease binds that total at grant time.
PRIMING_TICKS = 1
STATES = ("idle", "leased", "running", "cleaned", "quarantined")
_INTERRUPTED_STATES = ("leased", "running", "cleaned")
_AUTO_TICKER_KINDS = ("traffic_manager", "scenario_runner")


class SupervisorError(RuntimeError):
    """Base class for native supervisor failures."""


class LeaseUnavailable(SupervisorError):
    """The host lock is held by a cooperating rival, or a lease is active."""


class LeaseRefused(SupervisorError):
    """Pre-mutation inspection refused the lease; nothing was mutated."""


class QuarantinedError(SupervisorError):
    """The world is quarantined; claims are denied until operator reset."""


class ForeignFrameError(SupervisorError):
    """A non-unit frame increment or tick/snapshot mismatch was observed."""


class VerificationError(SupervisorError):
    """Post-run verification failed; the world was quarantined."""


@dataclass(frozen=True)
class SettingsSnapshot:
    """The clock-relevant subset of world settings, snapshotted read-only."""

    synchronous_mode: bool
    fixed_delta_seconds: float | None
    substepping: bool
    max_substep_delta_time: float | None
    max_substeps: int | None


def _number_or_none(value, field):
    if value is None:
        return None
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{field} must be a finite number or None")
    return float(value)


def _normalize_settings(raw):
    if isinstance(raw, SettingsSnapshot):
        raw = {
            "synchronous_mode": raw.synchronous_mode,
            "fixed_delta_seconds": raw.fixed_delta_seconds,
            "substepping": raw.substepping,
            "max_substep_delta_time": raw.max_substep_delta_time,
            "max_substeps": raw.max_substeps,
        }
    if not isinstance(raw, dict):
        raise ValueError("settings inspection must return a mapping")
    synchronous = raw.get("synchronous_mode")
    substepping = raw.get("substepping")
    if type(synchronous) is not bool or type(substepping) is not bool:
        raise ValueError("settings synchronous_mode and substepping must be booleans")
    max_substeps = raw.get("max_substeps")
    if max_substeps is not None and (type(max_substeps) is not int or max_substeps < 1):
        raise ValueError("settings max_substeps must be a positive integer or None")
    return SettingsSnapshot(
        synchronous_mode=synchronous,
        fixed_delta_seconds=_number_or_none(raw.get("fixed_delta_seconds"),
                                            "fixed_delta_seconds"),
        substepping=substepping,
        max_substep_delta_time=_number_or_none(raw.get("max_substep_delta_time"),
                                               "max_substep_delta_time"),
        max_substeps=max_substeps,
    )


def _settings_compatible(settings):
    """True when substepping can cover one fixed 0.05 s step exactly."""
    if not settings.substepping:
        return True
    step = settings.max_substep_delta_time
    count = settings.max_substeps
    if step is None or count is None or step <= 0:
        return False
    if step > FIXED_DELTA_SECONDS + 1e-9:
        return False
    return step * count >= FIXED_DELTA_SECONDS - 1e-9


def _settings_equal(left, right):
    if left.synchronous_mode != right.synchronous_mode:
        return False
    if left.substepping != right.substepping or left.max_substeps != right.max_substeps:
        return False
    for field in ("fixed_delta_seconds", "max_substep_delta_time"):
        a, b = getattr(left, field), getattr(right, field)
        if (a is None) != (b is None):
            return False
        if a is not None and not math.isclose(a, b, rel_tol=0.0, abs_tol=1e-9):
            return False
    return True


def _normalize_frame_pair(raw):
    if isinstance(raw, dict):
        tick_frame, snapshot_frame = raw.get("frame"), raw.get("snapshot_frame")
    elif isinstance(raw, (tuple, list)) and len(raw) == 2:
        tick_frame, snapshot_frame = raw
    else:
        raise ValueError("frame inspection must return a (frame, snapshot_frame) pair")
    for value in (tick_frame, snapshot_frame):
        if type(value) is not int or value < 0:
            raise ValueError("frame values must be nonnegative integers")
    return tick_frame, snapshot_frame


def _foreign_tick_owners(raw):
    """Return descriptors of tick owners that disqualify a dedicated world."""
    foreign = []
    for entry in raw:
        if not isinstance(entry, dict):
            raise ValueError("tick owner inspection must return mappings")
        kind = entry.get("kind")
        if type(kind) is not str or not kind:
            raise ValueError("tick owner entries require a kind")
        if kind in _AUTO_TICKER_KINDS or entry.get("owned") is not True:
            foreign.append(entry)
    return foreign


class FrameGuard:
    """Per-tick frame continuity checker the runner must call each tick.

    Seeded with the frame observed at lease time. Each observation is
    the native tick/snapshot frame pair observed at the runner boundary:
    the tick frame must be exactly one frame later than the previous
    observation and must agree with the snapshot frame; anything else
    means another ticker advanced the world. The supervisor requires
    one successful observation per grant-bound native tick: a guard
    that was never called, or called fewer times than the bound tick
    count, proves nothing and quarantines the world.

    Failures latch. The first mismatched, duplicate, non-unit, or
    malformed observation records a permanent failure on the guard;
    later observations keep raising and post-run verification cannot
    clear the latch. A runner that catches the guard's exception and
    returns normally therefore still quarantines the world.
    """

    def __init__(self, initial_frame):
        if type(initial_frame) is not int or initial_frame < 0:
            raise ValueError("initial frame must be a nonnegative integer")
        self._initial_frame = initial_frame
        self._last_frame = initial_frame
        self._observations = 0
        self._failure = None

    @property
    def last_frame(self):
        return self._last_frame

    @property
    def observations(self):
        """Successful per-tick observations recorded so far."""
        return self._observations

    @property
    def failure(self):
        """The latched frame-evidence failure, or None if none occurred."""
        return self._failure

    def _latch(self, message):
        self._failure = message
        raise ForeignFrameError(message)

    def observe(self, tick_frame, snapshot_frame):
        if self._failure is not None:
            raise ForeignFrameError(
                f"frame guard failure already latched: {self._failure}")
        try:
            tick_frame, snapshot_frame = _normalize_frame_pair(
                (tick_frame, snapshot_frame))
        except ValueError as exc:
            self._latch(f"malformed frame observation: {exc}")
        if tick_frame != snapshot_frame:
            self._latch(
                f"tick/snapshot frame mismatch: {tick_frame} != {snapshot_frame}")
        if tick_frame != self._last_frame + 1:
            self._latch(
                f"non-unit frame increment: {self._last_frame} -> {tick_frame}")
        self._last_frame = tick_frame
        self._observations += 1
        return tick_frame


class _HostLock:
    """Nonblocking exclusive flock on a host-local file. Never stolen.

    The lock file is created once and never unlinked: unlinking would let a
    rival lock a fresh inode while this holder still holds the old one.

    Release is ownership-checked: ``acquire`` returns an opaque token and
    only ``release`` with that exact token frees the flock. A stale lease
    closing after a newer lease was granted on the same supervisor
    therefore cannot drop the newer lease's lock.
    """

    def __init__(self, path):
        self._path = Path(path)
        self._fd = None
        self._token = None
        # True when the most recent acquire found the lock file
        # already present (created by an earlier holder, however
        # briefly). Fresh initialization consults this: only an
        # acquire that created the lock file itself (O_EXCL) may
        # treat the directory as fresh, so a size-zero or partial
        # holder record left by a holder interrupted between
        # creating the file and writing its record still counts
        # as prior-use evidence.
        self._file_preexisted = False

    @property
    def file_preexisted(self):
        """Whether the lock file predates the current hold."""
        return self._file_preexisted

    def acquire(self):
        if fcntl is None:
            raise SupervisorError("flock is unavailable on this platform; refusing to lease")
        if self._fd is not None:
            raise LeaseUnavailable("this supervisor already holds the host lock")
        try:
            fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600)
            preexisted = False
        except FileExistsError:
            fd = os.open(self._path, os.O_RDWR, 0o600)
            preexisted = True
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise LeaseUnavailable(
                "host lock is held by a cooperating rival; not stealing it") from None
        except OSError as exc:
            os.close(fd)
            raise SupervisorError(f"host lock could not be acquired: {exc}") from exc
        # Informational only: who holds the lock. This record is never used
        # as ownership proof and grants no clock authority. If recording
        # it fails, the flock must not leak: closing the descriptor
        # releases the flock, so close it before reporting failure.
        # The record is written before truncating to its length, so
        # the file never passes through a size-zero state that a
        # concurrent constructor could mistake for no prior use
        # (existence is the evidence in any case; see file_preexisted).
        record = json.dumps({"pid": os.getpid(), "schema": SCHEMA}).encode("ascii")
        try:
            os.lseek(fd, 0, os.SEEK_SET)
            os.write(fd, record)
            os.ftruncate(fd, len(record))
            os.fsync(fd)
        except OSError as exc:
            os.close(fd)
            raise SupervisorError(
                f"host lock holder record could not be written: {exc}") from exc
        self._fd = fd
        self._token = object()
        self._file_preexisted = preexisted
        return self._token

    def release(self, token=None):
        """Release the flock only for its current owner.

        ``token`` must be the token ``acquire`` returned for the live
        hold; a stale or foreign token is a no-op, so closing a refused
        or superseded lease can never free a newer lease's lock.
        """
        if self._fd is None or token is not self._token:
            return
        fd, self._fd, self._token = self._fd, None, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

    def owns(self, token):
        return token is not None and token is self._token

    @property
    def held(self):
        return self._fd is not None


class NativeSupervisor:
    """Lease, run, verify, and quarantine one dedicated native world.

    All world contact goes through injected read-only inspection callables:

    - ``inspect_handles()`` -> mapping of name to hashable fingerprint for
      the client/world/map handles the run will use.
    - ``inspect_tick_owners()`` -> iterable of ``{"kind": str, "owned":
      bool}`` descriptors for every tick-capable owner the operator can
      detect (clients, TrafficManager, ScenarioRunner). Any auto-ticker or
      unowned entry refuses the lease. The callback reports what the
      operator's wiring detects; no real CARLA enumeration exists yet
      (T24 host work), so owner-absence is unproven until that wiring is
      qualified on a host. Native execution stays blocked meanwhile.
    - ``inspect_settings()`` -> settings mapping or ``SettingsSnapshot``.
    - ``inspect_frame()`` -> ``(frame, snapshot_frame)`` pair.

    ``run_episode`` callables passed to a lease perform the gated run and
    return its result mapping (the episode result shape from
    ``opg.carla_episode``). They are executed exactly once per lease.
    """

    def __init__(self, lock_path, *, inspect_handles, inspect_tick_owners,
                 inspect_settings, inspect_frame, state_path=None, clock=monotonic):
        for name, callback in (("inspect_handles", inspect_handles),
                               ("inspect_tick_owners", inspect_tick_owners),
                               ("inspect_settings", inspect_settings),
                               ("inspect_frame", inspect_frame),
                               ("clock", clock)):
            if not callable(callback):
                raise TypeError(f"{name} must be callable")
        self._lock = _HostLock(lock_path)
        self._lock_path = Path(lock_path)
        self._state_path = (Path(state_path) if state_path is not None
                            else Path(str(lock_path) + ".state.json"))
        # Durable evidence lives beside the mutable state file. The init
        # marker records that this world was initialized; the quarantine
        # marker records quarantine independently of the state file, so
        # deleting the state file can never clear either fact.
        self._init_marker_path = Path(str(self._state_path) + ".init.json")
        self._quarantine_marker_path = Path(
            str(self._state_path) + ".quarantine.json")
        # The reset commit record: written unsealed by operator
        # reset under the asserted quarantine marker and sealed
        # only after the marker unlink is fsynced. Claims require
        # a sealed record whose generation and attempt nonce agree
        # with the state record and the init marker, so a reset
        # that fails before the seal lands can never reopen claims.
        self._commit_record_path = Path(
            str(self._state_path) + ".commit.json")
        self._inspect_handles = inspect_handles
        self._inspect_tick_owners = inspect_tick_owners
        self._inspect_settings = inspect_settings
        self._inspect_frame = inspect_frame
        self._clock = clock
        self._mutex = threading.RLock()
        self._binding = None
        # Committed reset generation and attempt nonce: the values
        # the commit record, the init marker, and the state record
        # must agree on for claims. _max_generation is the highest
        # generation any readable durable record carries; each
        # reset attempt advances past it and mints a fresh nonce,
        # so a stale commit record can never match a later
        # attempt's idle record. _records_unreadable is set when a
        # load hits a transient read error (as opposed to corrupt
        # content): reset refuses while it is set, because an
        # unreadable record's generation cannot be scanned and
        # reusing a generation could let a stale commit validate
        # the attempt. _load_state refreshes all of these from the
        # durable records on every read.
        self._generation = 0
        self._max_generation = 0
        self._attempt = None
        self._records_unreadable = False
        self._state, self._detail = self._initialize_or_load()
        if self._state in _INTERRUPTED_STATES:
            # Distinguish a live rival mid-lease from a holder that died or
            # was hard-killed: only quarantine when the host lock is free.
            # A timeout or crash cannot prove the world was restored. The
            # pre-lock read above may be stale — a rival may have finished
            # a verified cleanup and released the lock between that read
            # and this acquisition — so the state is re-read under the
            # flock and recovery acts only on what the re-read shows.
            try:
                token = self._lock.acquire()
            except LeaseUnavailable:
                self._detail = "a cooperating lease is in progress on this host"
            else:
                try:
                    state, detail = self._load_state()
                    if state in _INTERRUPTED_STATES:
                        self._transition(
                            "quarantined",
                            "recovered interrupted lease; world "
                            "restoration unproven")
                    else:
                        # A rival completed cleanup (or quarantined)
                        # under the lock; adopt its persisted truth.
                        self._state, self._detail = state, detail
                finally:
                    self._lock.release(token)

    # -- state persistence -------------------------------------------------
    #
    # Four files carry the durable record, all on host-local disk:
    # the init marker (written first, at initialization), the quarantine
    # marker (written whenever the world enters quarantine, cleared only
    # by operator reset), the reset commit record (written by
    # initialization and, fsynced under the asserted marker, by
    # operator reset), and the mutable state
    # file. Claims require all three generation-bearing records to
    # agree on generation and attempt nonce with no quarantine
    # marker present. The lock file's
    # holder record is a fourth piece of prior-use evidence. A missing
    # state file therefore never reads as "idle": after initialization it
    # fails closed into quarantine, and re-initialization requires an
    # operator reset. Only a directory with no evidence at all — no
    # markers, no state file, no lock record — is fresh, and it becomes
    # idle only through explicit initialization that writes the markers
    # first.

    def _evidence_present(self, *, include_lock_record=True):
        if self._init_marker_path.exists() or self._quarantine_marker_path.exists() \
                or self._commit_record_path.exists() \
                or self._state_path.exists():
            return True
        if not include_lock_record:
            return False
        # The lock file is prior-use evidence by existence, not by
        # size: a holder interrupted between creating the file and
        # writing its record leaves a size-zero (or partial) file
        # that must refuse fresh initialization. A stat error other
        # than absence also fails closed.
        try:
            self._lock_path.stat()
            return True
        except FileNotFoundError:
            return False
        except OSError:
            return True

    def _initialize_or_load(self):
        if self._evidence_present():
            return self._load_state()
        # Fresh directory: initialize explicitly under the host lock so a
        # simultaneous fresh contender cannot interleave marker writes.
        try:
            token = self._lock.acquire()
        except SupervisorError:
            # A rival is initializing or holding a lease; report the
            # persisted truth (fail-closed until initialization lands).
            return self._load_state()
        try:
            # Under our own lock the holder record we just wrote is not
            # prior-use evidence; only markers/state count here. But a
            # lock file that predates this acquire is prior-use
            # evidence even at size zero: a competitor may have
            # created it, been interrupted mid-record, and released
            # the flock between our first evidence check and this
            # acquisition. Only a lock file this acquire created
            # (O_EXCL) can belong to a fresh directory.
            if self._lock.file_preexisted:
                return self._load_state()
            if self._evidence_present(include_lock_record=False):
                return self._load_state()
            # No visible evidence, but a transient read error can
            # hide records from exists(): probe with a real load
            # and fail closed instead of initializing over records
            # that could not be read.
            probe_state, probe_detail = self._load_state()
            if self._records_unreadable:
                return probe_state, probe_detail
            self._state = "idle"
            self._detail = "initialized; no prior lease recorded"
            self._generation = 0
            self._max_generation = 0
            self._attempt = uuid.uuid4().hex
            self._persist_state(initialize=True)
            return self._state, self._detail
        finally:
            self._lock.release(token)

    @staticmethod
    def _generation_of(raw):
        """Reset generation carried by a record, or None if malformed.

        Records written before generations existed carry none and read
        as generation 0.
        """
        generation = raw.get("generation", 0)
        if type(generation) is not int or generation < 0:
            return None
        return generation

    @staticmethod
    def _attempt_of(raw):
        """Reset-attempt nonce carried by a record.

        Returns the nonce string, None for a legacy record written
        before nonces existed, or False for a malformed nonce.
        """
        attempt = raw.get("attempt")
        if attempt is None:
            return None
        if type(attempt) is not str or not attempt:
            return False
        return attempt

    @staticmethod
    def _scan_generation_of(raw):
        """Generation a record contributes to the reset scan.

        Any JSON-parseable record carrying a valid nonnegative
        integer generation contributes it to the scan, even when
        the record is otherwise malformed (wrong schema, invalid
        state value, malformed nonce): discarding a malformed
        record's generation would let a reset reuse it. Content
        that does not parse as JSON contributes nothing — its
        generation is not parseable — and a missing generation
        field reads as the legacy generation 0.
        """
        if not isinstance(raw, dict):
            return None
        return NativeSupervisor._generation_of(raw)

    def _read_init_marker(self):
        """Return (status, generation, attempt) for the init marker.

        Status is "absent", "ok", "corrupt" (content unreadable as
        a record), or "unreadable" (a transient read error such as
        EIO: the record may exist with a generation the scan cannot
        see, so reset must refuse rather than guess). A corrupt
        but JSON-parseable record still returns its parseable
        generation for the scan.
        """
        try:
            raw = json.loads(self._init_marker_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "absent", None, None
        except OSError:
            return "unreadable", None, None
        except ValueError:
            return "corrupt", None, None
        generation = self._scan_generation_of(raw)
        if not isinstance(raw, dict) or raw.get("schema") != INIT_SCHEMA \
                or raw.get("initialized") is not True:
            return "corrupt", generation, None
        attempt = self._attempt_of(raw)
        if generation is None or attempt is False:
            return "corrupt", generation, None
        return "ok", generation, attempt

    def _read_quarantine_marker(self):
        """Return (status, detail, generation) for the quarantine marker."""
        try:
            raw = json.loads(
                self._quarantine_marker_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "absent", None, None
        except OSError:
            return "unreadable", None, None
        except ValueError:
            return "corrupt", None, None
        generation = self._scan_generation_of(raw) \
            if isinstance(raw, dict) and "generation" in raw else None
        if not isinstance(raw, dict) or raw.get("schema") != QUARANTINE_SCHEMA \
                or type(raw.get("detail")) is not str:
            return "corrupt", None, generation
        if "generation" in raw and generation is None:
            return "corrupt", None, None
        return "ok", raw["detail"], generation

    def _read_commit_record(self):
        """Return (status, generation, attempt, sealed) for the commit record.

        ``sealed`` is True only when the record carries an
        explicit ``sealed: true``: reset writes the commit record
        unsealed while the quarantine marker is asserted and
        seals it only after the marker unlink is fsynced, so an
        unsealed (or legacy, pre-seal) commit record denies
        claims. A corrupt but JSON-parseable record still
        returns its parseable generation for the scan.
        """
        try:
            raw = json.loads(
                self._commit_record_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "absent", None, None, False
        except OSError:
            return "unreadable", None, None, False
        except ValueError:
            return "corrupt", None, None, False
        generation = self._scan_generation_of(raw)
        if not isinstance(raw, dict) or raw.get("schema") != COMMIT_SCHEMA:
            return "corrupt", generation, None, False
        attempt = self._attempt_of(raw)
        if generation is None or "generation" not in raw or attempt is False:
            return "corrupt", generation, None, False
        return "ok", generation, attempt, raw.get("sealed") is True

    def _read_state_record(self):
        """Return (status, raw, generation, attempt) for the state file.

        The state record is always read, even when another record
        is corrupt, so its generation always enters the reset
        generation scan: a corrupt init marker must never hide the
        state record's generation and let a reset reuse it. A
        malformed but JSON-parseable state record (for example an
        invalid state value carrying generation 9) likewise
        contributes its parseable generation to the scan.
        """
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "absent", None, None, None
        except OSError:
            return "unreadable", None, None, None
        except ValueError:
            return "corrupt", None, None, None
        generation = self._scan_generation_of(raw)
        if not isinstance(raw, dict) or raw.get("schema") != SCHEMA \
                or raw.get("state") not in STATES:
            return "corrupt", None, generation, None
        attempt = self._attempt_of(raw)
        if generation is None or attempt is False:
            return "corrupt", None, generation, None
        return "ok", raw, generation, attempt

    def _load_state(self):
        init_status, init_generation, init_attempt = self._read_init_marker()
        quarantine_status, quarantine_detail, marker_generation = \
            self._read_quarantine_marker()
        commit_status, commit_generation, commit_attempt, commit_sealed = \
            self._read_commit_record()
        state_status, raw, state_generation, state_attempt = \
            self._read_state_record()
        statuses = (init_status, quarantine_status, commit_status,
                    state_status)
        self._records_unreadable = "unreadable" in statuses
        generations = [generation for generation in
                       (init_generation, marker_generation, commit_generation,
                        state_generation)
                       if generation is not None]
        self._max_generation = max(generations) if generations else 0
        if commit_status == "ok":
            self._generation = commit_generation
            self._attempt = commit_attempt
        elif init_status == "ok":
            self._generation = init_generation
            self._attempt = init_attempt
        elif state_status == "ok":
            # No committed generation to agree with; reset re-bases
            # past the state record's generation when repairing.
            self._generation = state_generation
            self._attempt = state_attempt
        # A transient read error fails closed and, for reset,
        # refuses outright: the unreadable record's generation is
        # invisible to the scan, so no new generation may be
        # allocated until the record can be read.
        if init_status == "unreadable":
            return "quarantined", \
                "initialization marker unreadable; failing closed"
        if quarantine_status == "unreadable":
            return "quarantined", \
                "quarantine marker unreadable; failing closed"
        if commit_status == "unreadable":
            return "quarantined", \
                "reset commit record unreadable; failing closed"
        if state_status == "unreadable":
            return "quarantined", "supervisor state unreadable; failing closed"
        if quarantine_status == "corrupt":
            return "quarantined", "quarantine marker corrupt; failing closed"
        if init_status == "corrupt":
            return "quarantined", "initialization marker corrupt; failing closed"
        if commit_status == "corrupt":
            return "quarantined", "reset commit record corrupt; failing closed"
        if state_status == "absent":
            if quarantine_status == "ok":
                return "quarantined", quarantine_detail or \
                    "quarantined; state file missing"
            if init_status == "ok":
                return "quarantined", \
                    "state file missing after initialization; failing closed"
            return "quarantined", \
                "supervisor state not initialized; failing closed"
        if state_status == "corrupt":
            return "quarantined", "supervisor state malformed; failing closed"
        if quarantine_status == "ok":
            # The marker outranks the mutable state file: editing or
            # replacing the state file cannot clear quarantine.
            return "quarantined", quarantine_detail or \
                "quarantined (durable marker)"
        if init_status != "ok":
            # A state file that initialization never wrote is not trusted.
            return "quarantined", \
                "state file present without initialization marker; failing closed"
        if commit_status != "ok":
            # Claims require positive commit evidence: without a
            # commit record no reset (or initialization) has
            # completed durably, so nothing is claimable.
            return "quarantined", \
                "reset commit record missing; failing closed"
        if not commit_sealed:
            # The commit record is written unsealed and sealed
            # only after the quarantine-marker unlink is fsynced:
            # an unsealed commit record is a reset that never
            # reached its commit point, so nothing is claimable
            # even with the marker visibly absent.
            return "quarantined", \
                "reset commit record not sealed; failing closed"
        if state_generation != init_generation \
                or commit_generation != state_generation \
                or state_attempt != init_attempt \
                or commit_attempt != state_attempt:
            # Commit-record-gated, attempt-bound reset: an idle
            # record written under a generation or attempt nonce
            # the commit record has not committed (or vice versa)
            # is a reset that did not complete — or a stale commit
            # from an earlier attempt — and must never read as
            # claimable.
            return "quarantined", \
                "reset incomplete: generation mismatch; failing closed"
        detail = raw.get("detail")
        return raw["state"], detail if type(detail) is str else ""

    @staticmethod
    def _fsync_dir(parent):
        # A directory fsync failure means the rename/unlink it was meant
        # to make durable may not survive a crash. Propagate it: the
        # persistence step must fail closed, never report durable.
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError as exc:
            raise SupervisorError(
                f"directory fsync failed for {parent}: {exc}") from exc

    @classmethod
    def _write_json_atomic(cls, path, payload_dict):
        payload = json.dumps(payload_dict, sort_keys=True).encode("ascii")
        fd, tmp = tempfile.mkstemp(prefix=path.name + ".tmp", dir=path.parent)
        try:
            os.write(fd, payload)
            os.fsync(fd)
            os.close(fd)
            fd = None
            os.replace(tmp, path)
        finally:
            if fd is not None:
                os.close(fd)
            try:
                os.unlink(tmp)
            except OSError:
                pass
        cls._fsync_dir(path.parent)

    def _persist_state(self, *, clear_quarantine=False, repair_init=False,
                       initialize=False):
        try:
            self._persist_state_inner(clear_quarantine=clear_quarantine,
                                      repair_init=repair_init,
                                      initialize=initialize)
        except SupervisorError:
            raise
        except OSError as exc:
            raise SupervisorError(
                f"supervisor state could not be persisted: {exc}") from exc

    # Sentinel for "carry the supervisor's current committed attempt".
    _KEEP_ATTEMPT = object()

    def _write_state_record(self, state, detail, generation=None,
                            attempt=_KEEP_ATTEMPT):
        record = {"schema": SCHEMA, "state": state,
                  "detail": detail, "pid": os.getpid(),
                  "generation": self._generation if generation is None
                  else generation}
        effective_attempt = self._attempt if attempt is self._KEEP_ATTEMPT \
            else attempt
        if effective_attempt is not None:
            record["attempt"] = effective_attempt
        if self._binding is not None:
            record["expected_ticks"] = self._binding["expected_ticks"]
            record["plan_sha256"] = self._binding["plan_sha256"]
        self._write_json_atomic(self._state_path, record)

    def _write_init_marker(self, generation, attempt=_KEEP_ATTEMPT):
        record = {"schema": INIT_SCHEMA, "initialized": True,
                  "generation": generation, "pid": os.getpid()}
        effective_attempt = self._attempt if attempt is self._KEEP_ATTEMPT \
            else attempt
        if effective_attempt is not None:
            record["attempt"] = effective_attempt
        self._write_json_atomic(self._init_marker_path, record)

    def _write_quarantine_marker(self, detail, generation=None, attempt=None):
        record = {"schema": QUARANTINE_SCHEMA, "detail": detail,
                  "pid": os.getpid()}
        if generation is not None:
            record["generation"] = generation
        if attempt is not None:
            record["attempt"] = attempt
        self._write_json_atomic(self._quarantine_marker_path, record)

    def _write_commit_record(self, generation, attempt=_KEEP_ATTEMPT,
                             sealed=False):
        record = {"schema": COMMIT_SCHEMA, "generation": generation,
                  "sealed": sealed, "pid": os.getpid()}
        effective_attempt = self._attempt if attempt is self._KEEP_ATTEMPT \
            else attempt
        if effective_attempt is not None:
            record["attempt"] = effective_attempt
        self._write_json_atomic(self._commit_record_path, record)

    def _unlink_record(self, path):
        """Remove a record so claims deny on its absence.

        Returns (landed, durable): landed when the record is
        visibly absent afterwards (the unlink succeeded or the
        record was already absent), durable when the directory
        fsync also succeeded. A visible unlink denies claims for
        a live reader even when its fsync fails; durability is
        what makes the denial survive a crash.
        """
        try:
            os.unlink(path)
        except FileNotFoundError:
            pass
        except OSError:
            return False, False
        try:
            self._fsync_dir(path.parent)
        except SupervisorError:
            return True, False
        return True, True

    def _evidence_record_count(self):
        """How many durable evidence records are currently present."""
        return sum(1 for path in (self._init_marker_path,
                                  self._quarantine_marker_path,
                                  self._commit_record_path,
                                  self._state_path)
                   if path.exists())

    def _restore_quarantine_visibility(self, detail, attempt_generation,
                                       attempt, committed_attempt):
        """Best-effort: make the on-disk record non-claimable again.

        Restore re-asserts denial through independent avenues,
        each sufficient on its own and each attempted even when
        another raises — a raw OSError, or KeyboardInterrupt /
        SystemExit interrupting one avenue, never skips the
        rest: the quarantine marker, a quarantined state record,
        the init marker rewritten at the attempt generation with
        the committed attempt nonce — a combination that
        disagrees with the committed trio on generation and with
        the attempt trio on nonce, so it can never complete a
        claimable trio — and record unlinks (a visible unlink
        denies claims even when every restore write fails before
        its rename). Restore never writes a commit record, and
        never rewrites the init marker onto the committed
        generation and nonce: either could manufacture the
        missing evidence and complete a claimable trio the reset
        never committed (for example by repairing a corrupt init
        marker into agreement with a stale idle state and commit
        record). Restore also never removes the last evidence
        record: any single remaining record (init, quarantine,
        commit, or state) already denies claims on its own, so
        denial never requires deleting it, while a directory
        with no records at all could read as fresh. Unlinks
        therefore stop as soon as one lands durably, never
        unlink while only one evidence record remains, and the
        init record is unlinked only while the quarantine marker
        remains as evidence. After the avenues run, restore
        re-reads the record and retries the marker and commit
        unlink once if claims would still be grantable.
        """
        self._state = "quarantined"
        self._detail = detail
        restored = False
        for write in (
                lambda: self._write_quarantine_marker(
                    detail, generation=attempt_generation, attempt=attempt),
                lambda: self._write_state_record(
                    "quarantined", detail, generation=attempt_generation,
                    attempt=attempt),
                lambda: self._write_init_marker(
                    attempt_generation, attempt=committed_attempt)):
            try:
                write()
                restored = True
            except BaseException:
                pass
        candidates = [self._commit_record_path, self._state_path]
        try:
            marker_present = self._quarantine_marker_path.exists()
        except BaseException:
            marker_present = False
        if marker_present:
            candidates.append(self._init_marker_path)
        for path in candidates:
            try:
                if self._evidence_record_count() <= 1:
                    # Never delete the last evidence record: it
                    # already denies claims by itself.
                    break
                landed, durable = self._unlink_record(path)
            except BaseException:
                continue
            if landed:
                restored = True
                if durable:
                    break
        # Verify denial from the record itself; if claims would
        # still be grantable (for example a sealed commit landed
        # before the failure and every avenue above was
        # interrupted), retry the two strongest avenues once.
        try:
            visible_state, _ = self._load_state()
        except BaseException:
            visible_state = "quarantined"
        self._state = "quarantined"
        self._detail = detail
        if visible_state != "quarantined":
            try:
                self._write_quarantine_marker(
                    detail, generation=attempt_generation, attempt=attempt)
                restored = True
            except BaseException:
                pass
            try:
                if self._evidence_record_count() > 1:
                    landed, _ = self._unlink_record(
                        self._commit_record_path)
                    restored = restored or landed
            except BaseException:
                pass
            self._state = "quarantined"
            self._detail = detail
        return restored

    def _persist_state_inner(self, *, clear_quarantine=False,
                             repair_init=False, initialize=False):
        # Markers first: a crash between writes must leave the more
        # restrictive record behind, never a clean slate. Every write is
        # fsynced (file and directory); any failure propagates so the
        # caller fails closed instead of treating the step as durable.
        if clear_quarantine:
            # Commit-record-gated, attempt-bound reset. Claims
            # require the state record, the init marker, and the
            # commit record to all carry the same generation and
            # the same attempt nonce with no quarantine marker
            # present. The attempt generation advances past every
            # generation any readable record carries, and the
            # attempt mints a fresh nonce, so a stale commit record
            # can never match this attempt's idle record. If any
            # record is unreadable, the generation scan cannot see
            # its generation and reset refuses before any write:
            # generations are never reused on a guess.
            #   1. assert the quarantine marker (reset in progress,
            #      carrying the attempt generation and nonce);
            #   2. repair/advance the init marker to the attempt
            #      generation and nonce;
            #   3. write a quarantined state record on the attempt
            #      generation and nonce;
            #   4. write the idle state record on the attempt
            #      generation and nonce — visible, but
            #      non-claimable: the marker is present and the
            #      commit record still carries the previous
            #      generation and nonce;
            #   5. write the commit record on the attempt
            #      generation and nonce, unsealed, and fsync it —
            #      still non-claimable, because the marker is
            #      present and claims require a sealed commit, so
            #      a commit fsync failure denies claims with no
            #      restore needed. If the commit rename is visible
            #      but its fsync failed, durability is confirmed
            #      with one more fsync, and only a commit record
            #      matching THIS attempt's generation and nonce may
            #      be so confirmed: a stale commit from an earlier
            #      attempt can never validate this one;
            #   6. unlink the marker and fsync the directory. If
            #      the fsync fails the marker may be visibly
            #      absent, but the commit record is still unsealed,
            #      so claims deny in the same boot even when every
            #      restore write and unlink also fails; a crash
            #      before the fsync can only resurrect the marker,
            #      which also denies. The commit is therefore not
            #      claimable until this fsync has succeeded;
            #   7. re-read under the flock and require the attempt
            #      trio (idle state, init, unsealed commit at this
            #      attempt's generation and nonce, marker absent,
            #      records readable) before sealing;
            #   8. seal the commit record (rewrite it sealed and
            #      fsync). The seal rename is the commit point: a
            #      seal confirmed visible by re-read commits the
            #      reset in the same boot even if its directory
            #      fsync fails — a confirming fsync is attempted,
            #      and after a crash the unsealed record may
            #      resurrect, which denies claims (the safe
            #      direction; reboot denial after a seal fsync
            #      failure is bounded by storage behavior, never a
            #      grant). A seal write that fails before its
            #      rename leaves the unsealed record denying.
            #   9. re-read under the flock and require the sealed
            #      committed idle record before reporting success.
            # Any failure before the seal is confirmed visible —
            # including KeyboardInterrupt or SystemExit anywhere
            # in the commit region — restores non-claimable
            # visibility through independent avenues (marker,
            # quarantined state, record unlinks, init re-base —
            # never a commit write), catching BaseException so an
            # interrupted avenue cannot skip the others, and only
            # then re-raises; the flock is released only after
            # the denial attempt. Claims require the flock, which
            # reset holds throughout, so the criterion is the
            # record visible when the flock is released: after any
            # reset failure it must deny claims. The one exception
            # is an interruption after the seal rename has landed
            # whose rollback storage rejects entirely: the commit
            # then stands and reset reports success — reset never
            # raises over a grantable record.
            if self._records_unreadable:
                raise SupervisorError(
                    "operator reset refused: supervisor records are "
                    "unreadable; failing closed without reusing a "
                    "generation")
            committed_generation = self._generation
            committed_attempt = self._attempt
            target_state = self._state
            target_detail = self._detail
            new_generation = self._max_generation + 1
            attempt = uuid.uuid4().hex
            detail = ("operator reset in progress; reset did not "
                      "complete durably")
            try:
                self._write_quarantine_marker(
                    detail, generation=new_generation, attempt=attempt)
                self._write_init_marker(new_generation, attempt=attempt)
                self._write_state_record("quarantined", detail,
                                         generation=new_generation,
                                         attempt=attempt)
                self._write_state_record(self._state, self._detail,
                                         generation=new_generation,
                                         attempt=attempt)
                try:
                    self._write_commit_record(new_generation, attempt=attempt,
                                              sealed=False)
                except (SupervisorError, OSError):
                    # The commit rename may be visible while its
                    # directory fsync failed. Confirm durability
                    # with one more directory fsync, but only for
                    # a commit record bound to THIS attempt: the
                    # generation and nonce must both match, so a
                    # stale commit left by an earlier attempt (or
                    # an unreadable/corrupt record) can never
                    # validate this one. If the confirming fsync
                    # also fails, the failure propagates and
                    # restore re-asserts denial.
                    commit_status, commit_generation, commit_attempt, _ = \
                        self._read_commit_record()
                    if commit_status != "ok" \
                            or commit_generation != new_generation \
                            or commit_attempt != attempt:
                        raise
                    self._fsync_dir(self._state_path.parent)
                try:
                    os.unlink(self._quarantine_marker_path)
                except FileNotFoundError:
                    pass
                self._fsync_dir(self._state_path.parent)
                # Pre-seal verification: the attempt trio must be
                # visible and readable with the marker absent
                # while the commit is still unsealed (and therefore
                # still denying). A KeyboardInterrupt here leaves
                # an unsealed commit record, which denies claims
                # even if restore cannot land a single mutation.
                init_status, init_generation, init_attempt = \
                    self._read_init_marker()
                quarantine_status, _, _ = self._read_quarantine_marker()
                commit_status, commit_generation, commit_attempt, \
                    commit_sealed = self._read_commit_record()
                state_status, state_raw, state_generation, state_attempt = \
                    self._read_state_record()
                if init_status != "ok" \
                        or init_generation != new_generation \
                        or init_attempt != attempt \
                        or quarantine_status != "absent" \
                        or commit_status != "ok" \
                        or commit_generation != new_generation \
                        or commit_attempt != attempt \
                        or commit_sealed \
                        or state_status != "ok" \
                        or state_raw.get("state") != self._state \
                        or state_generation != new_generation \
                        or state_attempt != attempt:
                    raise SupervisorError(
                        "operator reset commit could not be verified "
                        "under the host lock")
                # Seal: the commit point. Only now — after the
                # marker unlink is fsynced and the trio verified —
                # may the commit record become claimable.
                try:
                    self._write_commit_record(new_generation, attempt=attempt,
                                              sealed=True)
                except (SupervisorError, OSError):
                    # The seal rename may be visible while its
                    # directory fsync failed. A seal confirmed
                    # visible by re-read commits the reset in this
                    # boot: attempt one confirming fsync, and
                    # commit either way — after a crash the
                    # unsealed record may resurrect, which denies
                    # claims, never grants them. A seal that is
                    # not visible propagates and restore re-denies.
                    commit_status, commit_generation, commit_attempt, \
                        commit_sealed = self._read_commit_record()
                    if commit_status != "ok" \
                            or commit_generation != new_generation \
                            or commit_attempt != attempt \
                            or not commit_sealed:
                        raise
                    try:
                        self._fsync_dir(self._state_path.parent)
                    except SupervisorError:
                        pass
                state, _ = self._load_state()
                if state != self._state \
                        or self._generation != new_generation \
                        or self._attempt != attempt \
                        or self._records_unreadable:
                    raise SupervisorError(
                        "operator reset commit could not be verified "
                        "under the host lock")
            except BaseException:
                self._generation = committed_generation
                self._attempt = committed_attempt
                self._max_generation = max(self._max_generation,
                                           new_generation)
                self._restore_quarantine_visibility(
                    "operator reset could not durably clear quarantine "
                    "evidence; world remains quarantined",
                    new_generation, attempt, committed_attempt)
                # Reset never raises over a grantable record. A
                # sealed, agreeing attempt trio can only be
                # visible if the seal rename already landed; if
                # restore could not re-deny it (storage rejecting
                # every restore mutation), the commit stands and
                # reset reports success consistently. In every
                # other case the record denies and the original
                # failure propagates.
                try:
                    visible_state, _ = self._load_state()
                except BaseException:
                    visible_state = "quarantined"
                if visible_state == target_state \
                        and self._generation == new_generation \
                        and self._attempt == attempt \
                        and not self._records_unreadable:
                    self._state = target_state
                    self._detail = target_detail
                    return
                self._state = "quarantined"
                self._detail = ("operator reset could not durably clear "
                                "quarantine evidence; world remains "
                                "quarantined")
                raise
            return
        if initialize:
            # Fresh initialization commits generation 0 explicitly,
            # bound to the initialization attempt nonce: init
            # marker, commit record, then the idle state record. A
            # crash between writes leaves missing state or a
            # missing commit record, both fail-closed.
            self._write_init_marker(self._generation)
            self._write_commit_record(self._generation, sealed=True)
            self._write_state_record(self._state, self._detail)
            return
        if repair_init or not self._init_marker_path.exists():
            # repair_init is operator-reset only: a corrupt init marker
            # otherwise reports quarantined forever with no repair path.
            self._write_init_marker(self._generation)
        if self._state == "quarantined":
            self._write_quarantine_marker(self._detail)
        self._write_state_record(self._state, self._detail)

    def _transition(self, state, detail, *, clear_quarantine=False,
                    repair_init=False):
        self._state = state
        self._detail = detail
        try:
            self._persist_state(clear_quarantine=clear_quarantine,
                                repair_init=repair_init)
        except SupervisorError:
            raise
        except OSError as exc:
            raise SupervisorError(
                f"supervisor state could not be persisted: {exc}") from exc

    def status(self):
        with self._mutex:
            if not self._lock.held:
                # A cooperating rival may have moved the world since this
                # instance last looked; report persisted truth.
                self._state, self._detail = self._load_state()
            return {"state": self._state, "detail": self._detail,
                    "lock_held": self._lock.held}

    # -- inspections ---------------------------------------------------------

    def _inspect_world(self):
        """Run every read-only inspection; raise ValueError on bad evidence."""
        handles = self._inspect_handles()
        if not isinstance(handles, dict) or not handles:
            raise ValueError("handle inspection must return a nonempty mapping")
        for name, fingerprint in handles.items():
            if type(name) is not str or not name:
                raise ValueError("handle names must be nonempty strings")
            hash(fingerprint)  # fingerprints must be comparable snapshots
        foreign = _foreign_tick_owners(self._inspect_tick_owners())
        settings = _normalize_settings(self._inspect_settings())
        tick_frame, snapshot_frame = _normalize_frame_pair(self._inspect_frame())
        return {
            "handles": dict(handles),
            "foreign_tick_owners": foreign,
            "settings": settings,
            "frame": tick_frame,
            "snapshot_frame": snapshot_frame,
        }

    def _require_dedicated(self, inspection):
        if inspection["foreign_tick_owners"]:
            kinds = sorted({entry["kind"] for entry in inspection["foreign_tick_owners"]})
            raise LeaseRefused(
                "world is not dedicated: foreign tick owners present ("
                + ", ".join(kinds) + "); refusing before any mutation")
        if inspection["frame"] != inspection["snapshot_frame"]:
            raise LeaseRefused(
                "tick/snapshot frame mismatch before lease: "
                f"{inspection['frame']} != {inspection['snapshot_frame']}")
        if not _settings_compatible(inspection["settings"]):
            raise LeaseRefused(
                "world substepping is incompatible with the fixed "
                f"{FIXED_DELTA_SECONDS} s step; refusing before any mutation")

    # -- lease lifecycle -----------------------------------------------------

    @staticmethod
    def _bind_plan(plan, horizon_ticks):
        """Validate the grant plan and bind its native tick count.

        Returns the binding recorded on the lease and persisted with the
        leased state: the expected native tick count (plan horizon plus
        the gated episode's priming tick), the plan digest when a full
        plan was supplied, and the plan timeout when available. The
        count is fixed here, at grant time; no run-time declaration can
        shrink it, so a short or zero-tick execution cannot certify
        itself.
        """
        from .carla_plan import MAX_TICKS, plan_digest, validate_plan

        if plan is not None and horizon_ticks is not None:
            raise ValueError("supply a plan or horizon_ticks, not both")
        if plan is not None:
            validated = validate_plan(plan)
            horizon = validated["horizon_ticks"]
            bound_timeout = validated["timeout_seconds"]
            if isinstance(bound_timeout, Fraction):
                bound_timeout = NativeSupervisor._canonical_fraction(
                    bound_timeout)
            else:
                # Exact rational bound: Fraction(float) is exact,
                # so the grant-bound timeout never rounds.
                bound_timeout = Fraction(bound_timeout)
            return {
                "expected_ticks": horizon + PRIMING_TICKS,
                "plan_sha256": plan_digest(validated),
                "timeout_seconds": bound_timeout,
            }
        if horizon_ticks is None:
            raise ValueError(
                "acquire_lease requires a validated plan or horizon_ticks: "
                "the expected native tick count is bound at grant time")
        if type(horizon_ticks) is not int or not 1 <= horizon_ticks <= MAX_TICKS:
            raise ValueError(
                f"horizon_ticks must be an integer in 1..{MAX_TICKS}")
        return {
            "expected_ticks": horizon_ticks + PRIMING_TICKS,
            "plan_sha256": None,
            "timeout_seconds": None,
        }

    def acquire_lease(self, *, plan=None, horizon_ticks=None):
        """Acquire the host lock and grant a lease, or raise without mutating.

        ``plan`` is a CARLA episode plan (validated with
        ``opg.carla_plan.validate_plan``); ``horizon_ticks`` binds the
        same horizon without a full plan. Either way the expected
        native tick count (horizon + priming tick) is bound to the
        lease here and persisted with the leased state.
        """
        binding = self._bind_plan(plan, horizon_ticks)
        with self._mutex:
            if self._lock.held:
                raise LeaseUnavailable("this supervisor already holds a lease")
            # The flock serializes cooperating contenders; persisted state
            # is only trusted when read under it.
            token = self._lock.acquire()
            try:
                state, detail = self._load_state()
                if state == "quarantined":
                    self._state, self._detail = state, detail
                    # Make the quarantine durable even when it was derived
                    # from missing/corrupt evidence rather than recorded.
                    self._persist_state()
                    raise QuarantinedError(
                        "world is quarantined; operator reset with fresh "
                        f"reinspection is required ({detail})")
                if state != "idle":
                    # A previous holder died mid-lease: the lock is free
                    # but restoration was never verified.
                    self._transition(
                        "quarantined",
                        f"interrupted lease state {state!r} found under lock")
                    raise QuarantinedError(
                        "interrupted lease state found; world restoration unproven")
                self._binding = binding
                self._transition(
                    "leased",
                    "host lock held; inspecting world "
                    f"(grant-bound native ticks: {binding['expected_ticks']})")
                try:
                    inspection = self._inspect_world()
                    self._require_dedicated(inspection)
                except LeaseRefused:
                    self._transition("idle", "lease refused before mutation")
                    raise
                except Exception as exc:
                    self._transition("idle", "lease inspection failed before mutation")
                    raise LeaseRefused(
                        f"world inspection failed before mutation: {exc}") from exc
            except BaseException:
                self._lock.release(token)
                raise
            return Lease(self, inspection, binding, token)

    def operator_reset(self, note):
        """Clear quarantine after operator reinspection of the world.

        This is an explicit host operator action, not a token: it re-runs
        every inspection and only returns the world to idle when the world
        is again dedicated and consistent. It destroys nothing; foreign
        tick owners keep the world quarantined until the operator removes
        them by other means and resets again.
        """
        if type(note) is not str or not note.strip():
            raise ValueError("operator reset requires a nonempty reinspection note")
        with self._mutex:
            if self._lock.held:
                raise SupervisorError("cannot reset while this supervisor holds a lease")
            token = self._lock.acquire()
            try:
                state, detail = self._load_state()
                self._state, self._detail = state, detail
                if self._records_unreadable:
                    # A transient read error hides some record's
                    # generation from the scan. Reset must refuse
                    # rather than reuse a generation a stale commit
                    # record could then validate.
                    raise SupervisorError(
                        "operator reset refused: supervisor records "
                        "are unreadable; failing closed without "
                        "reusing a generation")
                if state != "quarantined":
                    raise SupervisorError(
                        f"operator reset applies only to a quarantined world, not {state}")
                inspection = self._inspect_world()
                self._require_dedicated(inspection)
                # Repair, not just clear: a corrupt init marker left in
                # place would report quarantined forever. The reset
                # rewrites the init marker, writes idle state, and
                # clears the quarantine marker, so a completed reset
                # actually re-enables claims.
                self._transition(
                    "idle", f"operator reset after reinspection: {note.strip()}",
                    clear_quarantine=True, repair_init=True)
            except BaseException:
                self._lock.release(token)
                raise
            self._lock.release(token)
            return self.status()

    # -- run execution (called by Lease) --------------------------------------

    @staticmethod
    def _is_teardown_error(failure):
        """True when the runner reported that teardown is unconfirmed.

        The gated episode raises ``EpisodeCleanupError``
        (``opg.carla_episode``) when actor destruction or engine close
        cannot be confirmed; detection matches the class name anywhere
        in the failure's MRO, so a renamed subclass is still a teardown
        failure report. Any runner failure carrying a ``cleanup_error``
        other than an explicit ``False`` is the same signal. Such a
        failure quarantines the world regardless of supervisor
        inspections: settings, handles, and frames matching cannot
        prove owned actors were destroyed.
        """
        if failure is None:
            return False
        if any(cls.__name__ == "EpisodeCleanupError"
               for cls in type(failure).__mro__):
            return True
        cleanup_error = getattr(failure, "cleanup_error", None)
        return cleanup_error is not None and cleanup_error is not False

    @staticmethod
    def _teardown_confirmed(failure):
        """Positive runner evidence that teardown completed.

        Returning to idle after a runner failure requires the runner
        to affirm teardown: ``cleanup_error is False`` or a
        ``cleanup_status == "complete"`` attribute on the failure. A
        plain exception carries no such evidence — the supervisor's
        inspections cannot prove actor destruction — so it cannot
        release the world.
        """
        if failure is None:
            return False
        if getattr(failure, "cleanup_error", None) is False:
            return True
        return getattr(failure, "cleanup_status", None) == "complete"

    def _refuse_run(self, lease, detail):
        """Return an unused lease to idle and release the lock.

        Used for every pre-mutation run refusal so no argument error —
        including a TypeError from a malformed call — can strand the
        persisted leased state or the flock.
        """
        lease._consumed = True
        try:
            self._transition("idle", detail)
        finally:
            self._lock.release(lease._lock_token)

    def _read_clock(self):
        """Return an exact finite clock reading, or raise SupervisorError.

        Mirrors the gated session's clock validation
        (``opg.carla_session``): the reading must be an int/float
        (never a bool) and finite. The reading is returned
        unconverted — an int stays an exact int — so elapsed-time
        arithmetic never rounds through float: at magnitudes past
        2**53 a float conversion would hide both backward movement
        and a deadline breach. A clock that raises propagates its
        own exception; callers treat either as a clock fault.
        """
        reading = self._clock()
        if type(reading) is int:
            return reading
        if type(reading) is float and math.isfinite(reading):
            return reading
        raise SupervisorError(
            f"clock returned a non-finite reading: {reading!r}")

    @staticmethod
    def _canonical_fraction(value):
        """Snapshot a Fraction as an exact built-in Fraction.

        A Fraction subclass can override comparisons (or the
        numerator/denominator properties) to lie or raise, so
        the stored exact parts are read through Fraction's own
        property getters — bypassing any subclass override —
        validated as exact ints, and rebuilt as a built-in
        Fraction before any comparison touches the value. Every
        later comparison is then total exact rational arithmetic
        that cannot raise or lie.
        """
        if type(value) is Fraction:
            return value
        if not isinstance(value, Fraction):
            raise ValueError("value is not a Fraction")
        try:
            numerator = Fraction.numerator.fget(value)
            denominator = Fraction.denominator.fget(value)
        except Exception as exc:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly") from exc
        if type(numerator) is not int or type(denominator) is not int \
                or denominator <= 0:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly")
        return Fraction(numerator, denominator)

    @staticmethod
    def _validate_timeout(timeout_seconds, bound_timeout):
        """Return the effective timeout as an exact Fraction.

        The timeout is preserved exactly end to end: an integer
        timeout becomes Fraction(int) with no float conversion, so
        a deadline such as 2**53 + 3 is never rounded up to
        2**53 + 4 before comparison, and equality at the exact
        deadline breaches. A float timeout becomes Fraction(float),
        which is exact for binary floats. A Fraction timeout is
        snapshotted to an exact built-in Fraction (see
        _canonical_fraction) before any comparison, so a subclass
        whose __le__ lies about zero or raises at the deadline
        comparison is canonicalized into honest exact arithmetic.
        When the grant bound a plan timeout, a run-time timeout
        may not exceed it — the plan timeout fixed at grant time
        cannot be extended at run time — and that comparison is
        exact too.
        """
        if type(timeout_seconds) is int:
            value = Fraction(timeout_seconds)
        elif type(timeout_seconds) is float:
            if not math.isfinite(timeout_seconds):
                raise ValueError(
                    "timeout_seconds must be a positive finite number "
                    "(supply it, or bind a plan with a timeout)")
            value = Fraction(timeout_seconds)
        elif isinstance(timeout_seconds, Fraction):
            try:
                value = NativeSupervisor._canonical_fraction(timeout_seconds)
            except ValueError:
                raise ValueError(
                    "timeout_seconds must be a positive finite number "
                    "(supply it, or bind a plan with a timeout)") from None
        else:
            raise ValueError(
                "timeout_seconds must be a positive finite number "
                "(supply it, or bind a plan with a timeout)")
        if value <= 0:
            raise ValueError(
                "timeout_seconds must be a positive finite number "
                "(supply it, or bind a plan with a timeout)")
        if bound_timeout is not None:
            if isinstance(bound_timeout, Fraction):
                bound = NativeSupervisor._canonical_fraction(bound_timeout)
            elif type(bound_timeout) is int:
                bound = Fraction(bound_timeout)
            elif type(bound_timeout) is float \
                    and math.isfinite(bound_timeout):
                bound = Fraction(bound_timeout)
            else:
                raise ValueError(
                    "grant-bound plan timeout is not an exact finite number")
            if value > bound:
                raise ValueError(
                    f"timeout_seconds {timeout_seconds} exceeds the "
                    f"grant-bound plan timeout {bound_timeout}: the plan "
                    "timeout bound at grant time cannot be extended at "
                    "run time")
        return value

    def _execute(self, lease, run_episode, *, timeout_seconds, expected_ticks,
                 expected_frame_advance, extra_args=(), extra_kwargs=None):
        with self._mutex:
            if lease._consumed:
                raise SupervisorError("this lease has already been used")
            if self._state != "leased" or not self._lock.owns(lease._lock_token):
                lease._consumed = True
                raise SupervisorError("lease is no longer active")
            # A malformed call — extra positional or keyword arguments
            # a misspelling would produce — refuses cleanly instead of
            # raising TypeError at argument binding with the lease and
            # flock stranded.
            if extra_args or extra_kwargs:
                self._refuse_run(lease, "run refused: malformed run call")
                raise TypeError(
                    "Lease.run accepts only run_episode, timeout_seconds, "
                    "expected_ticks, and expected_frame_advance")
            # Run parameters resolve against the grant binding before
            # any mutation. Omitted values fall back to the binding; a
            # supplied count that differs from the grant-bound count —
            # zero, short, or long — refuses the run, as does a timeout
            # above the grant-bound plan timeout. Every refusal returns
            # the world to idle and releases the lock.
            bound_ticks = lease._binding["expected_ticks"]
            bound_timeout = lease._binding["timeout_seconds"]
            if not callable(run_episode):
                self._refuse_run(lease, "run refused: run_episode not callable")
                raise TypeError("run_episode must be callable")
            if timeout_seconds is None:
                timeout_seconds = bound_timeout
            if expected_ticks is None:
                expected_ticks = bound_ticks
            try:
                timeout_seconds = self._validate_timeout(
                    timeout_seconds, bound_timeout)
                if type(expected_ticks) is not int or expected_ticks != bound_ticks:
                    raise ValueError(
                        f"expected_ticks {expected_ticks!r} does not match "
                        f"the grant-bound native tick count {bound_ticks}: "
                        "the count is fixed by the lease grant, not "
                        "declared at run time")
                if expected_frame_advance is not None and (
                        type(expected_frame_advance) is not int
                        or expected_frame_advance != bound_ticks):
                    raise ValueError(
                        "expected_frame_advance must equal the grant-bound "
                        f"native tick count {bound_ticks} or be None: each "
                        "bound tick advances the frame by exactly one")
            except (ValueError, OverflowError, TypeError):
                self._refuse_run(lease, "run refused: invalid lease parameters")
                raise
            except BaseException:
                # An interruption during parameter validation must
                # not strand the persisted leased state or the
                # flock: refuse the unused lease (which releases
                # the lock even if its own transition fails), then
                # re-raise.
                try:
                    self._refuse_run(
                        lease, "run refused: invalid lease parameters")
                except BaseException:
                    pass
                raise
            lease._consumed = True
            try:
                # Handles must not have drifted between lease inspection
                # and run.
                try:
                    current = self._inspect_world()
                    self._require_dedicated(current)
                except LeaseRefused:
                    self._refuse_run(
                        lease, "world changed before run; refused before mutation")
                    raise
                except Exception as exc:
                    self._refuse_run(
                        lease, "pre-run inspection failed before mutation")
                    raise LeaseRefused(f"pre-run inspection failed: {exc}") from exc
                if current["handles"] != lease._inspection["handles"]:
                    self._refuse_run(lease, "inspected handles changed before run")
                    raise LeaseRefused("inspected handles changed between lease and run")
                if not _settings_equal(current["settings"], lease._inspection["settings"]):
                    self._refuse_run(lease, "world settings changed before run")
                    raise LeaseRefused("world settings changed between lease and run")
                baseline = current
                guard = FrameGuard(baseline["frame"])
                lease._guard = guard
                self._transition("running", "gated run executing under lease")
                # Mark the run started and read the start clock while
                # still holding the mutex. close() takes the same mutex
                # and frees only leases that never started, so there is
                # no window in which a concurrent close can release the
                # flock and let the runner enter without it: the runner
                # is invoked only after this point, with _started set
                # and the flock owned by this lease.
                lease._started = True
                # Validate the start reading before invocation, like
                # the gated session: a clock that raises or returns a
                # non-finite reading must never let the runner execute.
                # The persisted "running" record quarantines the next
                # claim; the except path below releases the flock.
                started = self._read_clock()
            except BaseException:
                # A failure before the runner starts — above all a
                # persistence failure entering "running" — must not
                # strand the flock. Refusals above already released it
                # via _refuse_run (releasing again is a no-op); a
                # persistence failure leaves the persisted record
                # interrupted (leased/running), so the next claim
                # quarantines. Here we only guarantee the lock is free.
                self._lock.release(lease._lock_token)
                raise
        # The mutex is not held across the run: status stays readable and a
        # same-process rival observes state "running" and is refused. The
        # host flock, held throughout, excludes cooperating processes.
        result = None
        failure = None
        timed_out = False
        try:
            result = run_episode(guard)
        except TimeoutError as exc:
            failure, timed_out = exc, True
        except BaseException as exc:  # includes ForeignFrameError, KeyboardInterrupt
            failure = exc
        # The post-run clock read is inside the failure handling: a
        # clock that raises, returns a non-finite reading, or runs
        # backwards after invocation must quarantine and release,
        # never strand the flock outside the release path. A clock
        # fault is persisted distinctly from a deadline timeout:
        # deadline compliance is unproven because the clock itself
        # cannot be trusted, not because the run ran long.
        clock_fault = False
        elapsed = None
        try:
            # Exact elapsed arithmetic: Fraction(int) and
            # Fraction(float) are both exact (a float is an exact
            # binary rational), so the subtraction and the deadline
            # comparison below lose nothing at any magnitude.
            elapsed = Fraction(self._read_clock()) - Fraction(started)
            if elapsed < 0:
                raise SupervisorError(
                    "clock did not remain monotonic after invocation")
        except BaseException as exc:
            clock_fault = True
            if failure is None:
                failure = TimeoutError(
                    "run clock fault after invocation; deadline "
                    "compliance unproven, world restoration unproven")
                failure.__cause__ = exc
        if not clock_fault and not timed_out:
            # The timeout was canonicalized to an exact built-in
            # Fraction at validation, so this comparison is total;
            # guard it anyway: a comparison exception must
            # quarantine and release like a clock fault, never
            # strand the persisted running state or the flock
            # outside the release path below.
            try:
                breach = elapsed >= timeout_seconds
            except BaseException as exc:
                clock_fault = True
                if failure is None:
                    failure = TimeoutError(
                        "run clock fault after invocation; deadline "
                        "compliance unproven, world restoration unproven")
                    failure.__cause__ = exc
                breach = False
            if breach:
                # A return at or after the deadline is not trusted: the
                # bounded run's own guarantees lapsed (the gated session
                # treats elapsed >= timeout as expired), so restoration
                # is unproven.
                timed_out = True
                if failure is None:
                    failure = TimeoutError(
                        "gated run exceeded its deadline; world restoration unproven")
        with self._mutex:
            try:
                if clock_fault:
                    self._transition(
                        "quarantined",
                        "run clock fault; deadline compliance unproven, "
                        "world restoration unproven")
                    raise failure
                if timed_out:
                    self._transition(
                        "quarantined",
                        "run timed out; a hard timeout cannot prove the world was restored")
                    raise failure
                problems = self._verify_cleanup(
                    baseline, guard, result, failure, expected_ticks,
                    lease._binding)
                if problems:
                    self._transition(
                        "quarantined",
                        "cleanup unverified: " + "; ".join(problems))
                    if failure is not None:
                        raise failure
                    raise VerificationError(
                        "post-run verification failed; world quarantined: "
                        + "; ".join(problems))
                self._transition("cleaned", "cleanup verified against pre-run snapshot")
                self._transition("idle", "lease released after verified cleanup")
            finally:
                # The lock is released even when a persistence step
                # fails; the persisted state then still shows an
                # interrupted lease, which the next claim quarantines.
                self._lock.release(lease._lock_token)
            if failure is not None:
                raise failure
            return result

    def _verify_cleanup(self, baseline, guard, result, failure,
                        expected_ticks, binding):
        problems = []
        # A runner-reported teardown failure quarantines regardless of
        # inspections: matching settings, handles, and frames cannot
        # prove owned actors were destroyed. Idle requires verified
        # cleanup AND positive teardown evidence from the runner.
        if self._is_teardown_error(failure):
            problems.append(
                "runner reported teardown failure (cleanup unconfirmed); "
                "world restoration is not independently verified")
        elif failure is not None and not self._teardown_confirmed(failure):
            problems.append(
                "runner failed without confirming teardown; a plain "
                "exception supplies no teardown evidence, so world "
                "restoration is not independently verified")
        if failure is None:
            # The success path must carry the runner's own cleanup
            # confirmation; an absent or non-complete status means
            # teardown was not confirmed by the only party that can
            # confirm actor destruction.
            status = result.get("cleanup_status") \
                if isinstance(result, dict) else None
            if status != "complete":
                problems.append(
                    "runner result does not confirm cleanup "
                    f"(cleanup_status={status!r})")
            # Plan identity is enforced, not just the tick count: the
            # result must echo the grant-bound plan digest. A plan
            # mutated after grant (same horizon, different digest)
            # executed a different plan than the one granted. Under a
            # horizon-only grant there is no bound digest, so a result
            # carrying one executed an unverifiable plan; absent or
            # None marks the run plan-less.
            bound_digest = binding["plan_sha256"]
            result_digest = result.get("plan_sha256") \
                if isinstance(result, dict) else None
            if bound_digest is not None and result_digest != bound_digest:
                problems.append(
                    "runner result plan_sha256 does not match the "
                    "grant-bound plan digest; the executed plan is not "
                    "the granted plan")
            if bound_digest is None and result_digest is not None:
                problems.append(
                    "runner result carries a plan_sha256 under a "
                    "horizon-only grant; the executed plan cannot be "
                    "verified against any grant-bound digest")
        # A latched guard failure is permanent frame evidence: even a
        # runner that caught the guard's exception and returned a
        # clean-looking result quarantines.
        if guard.failure is not None:
            problems.append(
                f"frame guard latched failure: {guard.failure}")
        try:
            after = self._inspect_world()
        except Exception as exc:
            return problems + [f"post-run inspection failed: {exc}"]
        if after["foreign_tick_owners"]:
            kinds = sorted({entry["kind"] for entry in after["foreign_tick_owners"]})
            problems.append("foreign tick owners present after run: " + ", ".join(kinds))
        if after["handles"] != baseline["handles"]:
            problems.append("inspected handles changed during run")
        if not _settings_equal(after["settings"], baseline["settings"]):
            problems.append(
                "snapshotted clock-related settings subset was not restored "
                "to the pre-run snapshot")
        if after["frame"] != after["snapshot_frame"]:
            problems.append(
                f"tick/snapshot frame mismatch after run: "
                f"{after['frame']} != {after['snapshot_frame']}")
        advance = after["frame"] - baseline["frame"]
        if advance < 0:
            problems.append("world frame moved backwards during run")
        # The expected count is the grant-bound native tick count, never
        # a run-time declaration and never the runner's own result:
        # runner-supplied evidence cannot certify itself. Each bound
        # native tick must advance the frame by one and must have been
        # observed by the guard.
        if advance != expected_ticks:
            problems.append(
                f"frame advance {advance} does not match grant-bound "
                f"native ticks {expected_ticks}; a foreign tick may have "
                "advanced the world")
        if guard.observations == 0:
            problems.append(
                "frame guard recorded no observations; per-tick frame "
                "continuity is unproven")
        elif guard.observations != expected_ticks:
            problems.append(
                f"frame guard observations {guard.observations} do not match "
                f"grant-bound native ticks {expected_ticks}")
        if guard.last_frame != after["frame"]:
            problems.append("per-tick frame guard disagrees with post-run frame")
        return problems

    def _release_unused_lease(self, lease):
        with self._mutex:
            if lease._consumed and lease._started:
                # The run executed (or is executing); its own path owns
                # verification, quarantine, and lock release. close()
                # during a run must not release the flock early.
                return
            if lease._consumed:
                # The run was refused or failed before the runner
                # started. _execute releases the lock on those paths;
                # if it is somehow still held by THIS lease, release it
                # here so close() can always free a lease whose run
                # never started. Release is ownership-checked: a stale
                # lease closing after a newer lease was granted holds a
                # superseded token and cannot free the newer lock. The
                # persisted record is left as the refusal path left it
                # — an interrupted record quarantines the next claim
                # rather than claiming nothing mutated.
                self._lock.release(lease._lock_token)
                return
            lease._consumed = True
            if self._state == "leased" and self._lock.owns(lease._lock_token):
                # No run started, so this supervisor mutated nothing.
                try:
                    self._transition("idle", "lease released without running")
                finally:
                    self._lock.release(lease._lock_token)


class Lease:
    """One granted lease. Runs the gated episode exactly once."""

    def __init__(self, supervisor, inspection, binding, lock_token):
        self._supervisor = supervisor
        self._inspection = inspection
        self._binding = binding
        # The flock token this lease owns. Lock release is
        # ownership-checked against it, so closing this lease after a
        # newer lease was granted cannot free the newer lease's lock.
        self._lock_token = lock_token
        self._consumed = False
        self._started = False
        self._guard = None

    @property
    def baseline_frame(self):
        return self._inspection["frame"]

    @property
    def settings_snapshot(self):
        return self._inspection["settings"]

    @property
    def expected_ticks(self):
        """The grant-bound native tick count (horizon + priming tick)."""
        return self._binding["expected_ticks"]

    @property
    def plan_sha256(self):
        """Digest of the validated grant plan, or None for horizon grants."""
        return self._binding["plan_sha256"]

    def run(self, /, *args, **kwargs):
        """Execute ``run_episode(guard)`` once under this lease.

        The expected native tick count was bound at grant time from the
        validated plan horizon plus the priming tick; it is not
        declared here. ``expected_ticks`` may be omitted (the bound
        count applies) or repeated exactly; any other value — zero,
        short, or long — refuses the run before mutation.
        ``expected_frame_advance`` likewise must equal the bound count
        or be omitted. ``timeout_seconds`` defaults to the grant
        plan's timeout when a plan was bound and may not exceed it:
        the plan timeout fixed at grant time cannot be extended at
        run time. Extra positional or keyword arguments are refused
        the same way, so a malformed call (a misspelled keyword, an
        non-finite timeout, a runner supplied both positionally and
        by keyword) returns the lease to idle and releases the lock
        instead of stranding both.

        The callable receives a ``FrameGuard`` it must call once per
        native tick with the tick/snapshot frame pair; the supervisor
        requires the guard's observation count and the total frame
        advance to equal the bound count, and a latched guard failure
        quarantines even when the runner catches the guard's exception.
        The callable must perform the existing gated run and return its
        result mapping with ``cleanup_status == "complete"`` and, under
        a plan grant, ``plan_sha256`` echoing the grant-bound digest —
        a result executing a different plan quarantines. A runner
        that cannot confirm teardown must raise ``EpisodeCleanupError``
        (``opg.carla_episode``), which quarantines regardless of
        inspections; a runner that fails after confirming teardown
        must carry that confirmation on the failure
        (``cleanup_error is False`` or ``cleanup_status ==
        "complete"``), because a plain exception supplies no teardown
        evidence and quarantines. The supervisor never retries: any
        failure propagates after the world is either verified cleaned
        (back to idle) or quarantined.
        """
        # The signature is fully variadic and parsed by hand: a
        # duplicate runner argument (positional plus keyword) or any
        # other binding-level malformation must reach the supervisor's
        # refusal path, not raise TypeError at argument binding with
        # the lease and flock stranded.
        run_episode = None
        timeout_seconds = None
        expected_ticks = None
        expected_frame_advance = None
        extra_args = ()
        extra_kwargs = {}
        if args:
            run_episode, extra_args = args[0], args[1:]
        for name, value in kwargs.items():
            if name == "run_episode":
                if args:
                    extra_kwargs[name] = value  # duplicate runner argument
                else:
                    run_episode = value
            elif name == "timeout_seconds":
                timeout_seconds = value
            elif name == "expected_ticks":
                expected_ticks = value
            elif name == "expected_frame_advance":
                expected_frame_advance = value
            else:
                extra_kwargs[name] = value
        return self._supervisor._execute(
            self, run_episode, timeout_seconds=timeout_seconds,
            expected_ticks=expected_ticks,
            expected_frame_advance=expected_frame_advance,
            extra_args=extra_args, extra_kwargs=extra_kwargs)

    def release(self):
        self._supervisor._release_unused_lease(self)

    def close(self):
        self.release()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.release()
        return False


# -- duck-typed inspection helpers for a real host (wiring is T24 work) -----

def settings_from_world(world):
    """Read the clock-relevant settings subset from a CARLA-like world."""
    settings = world.get_settings()
    return SettingsSnapshot(
        synchronous_mode=settings.synchronous_mode,
        fixed_delta_seconds=settings.fixed_delta_seconds,
        substepping=settings.substepping,
        max_substep_delta_time=settings.max_substep_delta_time,
        max_substeps=settings.max_substeps,
    )


def frame_from_world(world):
    """Read the (snapshot frame, snapshot frame) pair from a CARLA-like world.

    A live tick return value is only available to the ticking caller; the
    per-tick guard covers that side. This helper reports snapshot
    consistency at inspection time.
    """
    frame = world.get_snapshot().frame
    return frame, frame


def handles_from(client, world):
    """Fingerprint the exact client/world handles a run will use."""
    return {
        "client": id(client),
        "world": id(world),
        "map": world.get_map().name,
    }
