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
- Before a lease is granted, injected read-only inspections must show a
  dedicated world under operator control: no TrafficManager or
  ScenarioRunner auto-ticker, no unowned clients, settings compatible with
  the fixed 0.05 s step, and a consistent tick/snapshot frame pair.
- The supervisor snapshots the clock-related settings subset and handle
  fingerprints before the run and re-verifies them afterwards. A run is
  only "cleaned" when cleanup is verified (snapshotted settings subset
  restored, handles unchanged, frame advance exact); settings outside
  the snapshotted subset are not verified by the supervisor. A hard
  timeout or any verification failure quarantines the world.
- Quarantine is persisted durably, separately from the mutable state
  file: an initialization marker and a quarantine marker live beside the
  state file and are fsynced with state transitions. Deleting the state
  file after initialization — or after quarantine — fails closed into
  quarantine; it never returns the world to idle. Quarantine evidence is
  cleared only by an explicit operator reset backed by fresh
  inspections. A supervisor that starts and finds a previous lease
  interrupted mid-flight (leased/running/cleaned) likewise quarantines
  the world instead of assuming it was restored.
- The supervisor never retries a failed run automatically, never steals a
  live lock, and never destroys foreign actors. Refusal and quarantine are
  the only responses to foreign ownership.

This module performs no network access and imports no CARLA package. Real
inspection wiring against a live server is host qualification work; see
``docs/native/ownership.md``. Nothing here is host evidence.
"""
from __future__ import annotations

from dataclasses import dataclass
import json
import math
import os
from pathlib import Path
import tempfile
import threading
from time import monotonic

try:
    import fcntl
except ImportError:  # pragma: no cover - native hosts are POSIX (T02)
    fcntl = None

SCHEMA = "opg.native-supervisor-state.v1"
INIT_SCHEMA = "opg.native-supervisor-init.v1"
QUARANTINE_SCHEMA = "opg.native-supervisor-quarantine.v1"
FIXED_DELTA_SECONDS = 0.05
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

    Seeded with the frame observed at lease time. Each observation must be
    exactly one frame later than the previous and must agree with the tick
    snapshot frame; anything else means another ticker advanced the world.
    The supervisor requires one successful observation per declared native
    tick: a guard that was never called, or called fewer times than the
    declared tick count, proves nothing and quarantines the world.
    """

    def __init__(self, initial_frame):
        if type(initial_frame) is not int or initial_frame < 0:
            raise ValueError("initial frame must be a nonnegative integer")
        self._initial_frame = initial_frame
        self._last_frame = initial_frame
        self._observations = 0

    @property
    def last_frame(self):
        return self._last_frame

    @property
    def observations(self):
        """Successful per-tick observations recorded so far."""
        return self._observations

    def observe(self, tick_frame, snapshot_frame):
        tick_frame, snapshot_frame = _normalize_frame_pair((tick_frame, snapshot_frame))
        if tick_frame != snapshot_frame:
            raise ForeignFrameError(
                f"tick/snapshot frame mismatch: {tick_frame} != {snapshot_frame}")
        if tick_frame != self._last_frame + 1:
            raise ForeignFrameError(
                f"non-unit frame increment: {self._last_frame} -> {tick_frame}")
        self._last_frame = tick_frame
        self._observations += 1
        return tick_frame


class _HostLock:
    """Nonblocking exclusive flock on a host-local file. Never stolen.

    The lock file is created once and never unlinked: unlinking would let a
    rival lock a fresh inode while this holder still holds the old one.
    """

    def __init__(self, path):
        self._path = Path(path)
        self._fd = None

    def acquire(self):
        if fcntl is None:
            raise SupervisorError("flock is unavailable on this platform; refusing to lease")
        if self._fd is not None:
            raise LeaseUnavailable("this supervisor already holds the host lock")
        fd = os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise LeaseUnavailable(
                "host lock is held by a cooperating rival; not stealing it") from None
        except OSError as exc:
            os.close(fd)
            raise SupervisorError(f"host lock could not be acquired: {exc}") from exc
        self._fd = fd
        # Informational only: who holds the lock. This record is never used
        # as ownership proof and grants no clock authority.
        record = json.dumps({"pid": os.getpid(), "schema": SCHEMA}).encode("ascii")
        os.ftruncate(fd, 0)
        os.write(fd, record)
        os.fsync(fd)

    def release(self):
        if self._fd is None:
            return
        fd, self._fd = self._fd, None
        try:
            fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            os.close(fd)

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
        self._inspect_handles = inspect_handles
        self._inspect_tick_owners = inspect_tick_owners
        self._inspect_settings = inspect_settings
        self._inspect_frame = inspect_frame
        self._clock = clock
        self._mutex = threading.RLock()
        self._state, self._detail = self._initialize_or_load()
        if self._state in _INTERRUPTED_STATES:
            # Distinguish a live rival mid-lease from a holder that died or
            # was hard-killed: only quarantine when the host lock is free.
            # A timeout or crash cannot prove the world was restored.
            try:
                self._lock.acquire()
            except LeaseUnavailable:
                self._detail = "a cooperating lease is in progress on this host"
            else:
                self._state = "quarantined"
                self._detail = "recovered interrupted lease; world restoration unproven"
                self._persist_state()
                self._lock.release()

    # -- state persistence -------------------------------------------------
    #
    # Three files carry the durable record, all on host-local disk:
    # the init marker (written first, at initialization), the quarantine
    # marker (written whenever the world enters quarantine, cleared only
    # by operator reset), and the mutable state file. The lock file's
    # holder record is a fourth piece of prior-use evidence. A missing
    # state file therefore never reads as "idle": after initialization it
    # fails closed into quarantine, and re-initialization requires an
    # operator reset. Only a directory with no evidence at all — no
    # markers, no state file, no lock record — is fresh, and it becomes
    # idle only through explicit initialization that writes the markers
    # first.

    def _evidence_present(self, *, include_lock_record=True):
        if self._init_marker_path.exists() or self._quarantine_marker_path.exists() \
                or self._state_path.exists():
            return True
        if not include_lock_record:
            return False
        try:
            return self._lock_path.stat().st_size > 0
        except OSError:
            return False

    def _initialize_or_load(self):
        if self._evidence_present():
            return self._load_state()
        # Fresh directory: initialize explicitly under the host lock so a
        # simultaneous fresh contender cannot interleave marker writes.
        try:
            self._lock.acquire()
        except SupervisorError:
            # A rival is initializing or holding a lease; report the
            # persisted truth (fail-closed until initialization lands).
            return self._load_state()
        try:
            # Under our own lock the holder record we just wrote is not
            # prior-use evidence; only markers/state count here.
            if self._evidence_present(include_lock_record=False):
                return self._load_state()
            self._state = "idle"
            self._detail = "initialized; no prior lease recorded"
            self._persist_state()
            return self._state, self._detail
        finally:
            self._lock.release()

    @staticmethod
    def _read_marker(path, schema, field):
        """Return ("absent"|"ok"|"corrupt", value) for a marker file."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return "absent", None
        except (OSError, ValueError):
            return "corrupt", None
        if not isinstance(raw, dict) or raw.get("schema") != schema:
            return "corrupt", None
        value = raw.get(field)
        if field == "initialized" and value is not True:
            return "corrupt", None
        if field == "detail" and type(value) is not str:
            return "corrupt", None
        return "ok", value

    def _load_state(self):
        init_status, _ = self._read_marker(
            self._init_marker_path, INIT_SCHEMA, "initialized")
        quarantine_status, quarantine_detail = self._read_marker(
            self._quarantine_marker_path, QUARANTINE_SCHEMA, "detail")
        if quarantine_status == "corrupt":
            return "quarantined", "quarantine marker corrupt; failing closed"
        if init_status == "corrupt":
            return "quarantined", "initialization marker corrupt; failing closed"
        try:
            raw = json.loads(self._state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            if quarantine_status == "ok":
                return "quarantined", quarantine_detail or \
                    "quarantined; state file missing"
            if init_status == "ok":
                return "quarantined", \
                    "state file missing after initialization; failing closed"
            return "quarantined", \
                "supervisor state not initialized; failing closed"
        except (OSError, ValueError):
            return "quarantined", "supervisor state unreadable; failing closed"
        if not isinstance(raw, dict) or raw.get("schema") != SCHEMA \
                or raw.get("state") not in STATES:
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
        detail = raw.get("detail")
        return raw["state"], detail if type(detail) is str else ""

    @staticmethod
    def _fsync_dir(parent):
        try:
            dir_fd = os.open(parent, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except OSError:
            pass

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

    def _persist_state(self, *, clear_quarantine=False):
        # Markers first: a crash between writes must leave the more
        # restrictive record behind, never a clean slate.
        if not self._init_marker_path.exists():
            self._write_json_atomic(
                self._init_marker_path,
                {"schema": INIT_SCHEMA, "initialized": True,
                 "pid": os.getpid()})
        if self._state == "quarantined":
            self._write_json_atomic(
                self._quarantine_marker_path,
                {"schema": QUARANTINE_SCHEMA, "detail": self._detail,
                 "pid": os.getpid()})
        self._write_json_atomic(
            self._state_path,
            {"schema": SCHEMA, "state": self._state, "detail": self._detail,
             "pid": os.getpid()})
        if clear_quarantine:
            # Only operator reset may clear quarantine evidence, and only
            # after fresh inspections pass. Clearing after the state write
            # keeps every crash interleaving fail-closed.
            try:
                os.unlink(self._quarantine_marker_path)
            except FileNotFoundError:
                pass
            self._fsync_dir(self._state_path.parent)

    def _transition(self, state, detail, *, clear_quarantine=False):
        self._state = state
        self._detail = detail
        self._persist_state(clear_quarantine=clear_quarantine)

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

    def acquire_lease(self):
        """Acquire the host lock and grant a lease, or raise without mutating."""
        with self._mutex:
            if self._lock.held:
                raise LeaseUnavailable("this supervisor already holds a lease")
            # The flock serializes cooperating contenders; persisted state
            # is only trusted when read under it.
            self._lock.acquire()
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
                    self._state = "quarantined"
                    self._detail = f"interrupted lease state {state!r} found under lock"
                    self._persist_state()
                    raise QuarantinedError(
                        "interrupted lease state found; world restoration unproven")
                self._transition("leased", "host lock held; inspecting world")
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
                self._lock.release()
                raise
            return Lease(self, inspection)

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
            self._lock.acquire()
            try:
                state, detail = self._load_state()
                self._state, self._detail = state, detail
                if state != "quarantined":
                    raise SupervisorError(
                        f"operator reset applies only to a quarantined world, not {state}")
                inspection = self._inspect_world()
                self._require_dedicated(inspection)
            except BaseException:
                self._lock.release()
                raise
            self._transition(
                "idle", f"operator reset after reinspection: {note.strip()}",
                clear_quarantine=True)
            self._lock.release()
            return self.status()

    # -- run execution (called by Lease) --------------------------------------

    def _execute(self, lease, run_episode, *, timeout_seconds, expected_ticks,
                 expected_frame_advance):
        with self._mutex:
            if lease._consumed:
                raise SupervisorError("this lease has already been used")
            lease._consumed = True
            if self._state != "leased" or not self._lock.held:
                raise SupervisorError("lease is no longer active")
            # Lease parameters are validated before any mutation; a bad
            # declaration refuses the run and returns the world to idle.
            try:
                if type(timeout_seconds) not in (int, float) \
                        or not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
                    raise ValueError("timeout_seconds must be a positive finite number")
                if type(expected_ticks) is not int or expected_ticks < 0:
                    raise ValueError(
                        "expected_ticks must be a nonnegative integer: the "
                        "native tick count (including any priming tick) the "
                        "runner is declared to execute")
                if expected_frame_advance is not None and (
                        type(expected_frame_advance) is not int
                        or expected_frame_advance < 0):
                    raise ValueError(
                        "expected_frame_advance must be a nonnegative integer or None")
            except ValueError:
                self._transition("idle", "run refused: invalid lease parameters")
                self._lock.release()
                raise
            # Handles must not have drifted between lease inspection and run.
            try:
                current = self._inspect_world()
                self._require_dedicated(current)
            except LeaseRefused:
                self._transition("idle", "world changed before run; refused before mutation")
                self._lock.release()
                raise
            except Exception as exc:
                self._transition("idle", "pre-run inspection failed before mutation")
                self._lock.release()
                raise LeaseRefused(f"pre-run inspection failed: {exc}") from exc
            if current["handles"] != lease._inspection["handles"]:
                self._transition("idle", "inspected handles changed before run")
                self._lock.release()
                raise LeaseRefused("inspected handles changed between lease and run")
            if not _settings_equal(current["settings"], lease._inspection["settings"]):
                self._transition("idle", "world settings changed before run")
                self._lock.release()
                raise LeaseRefused("world settings changed between lease and run")
            baseline = current
            guard = FrameGuard(baseline["frame"])
            lease._guard = guard
            self._transition("running", "gated run executing under lease")
        # The mutex is not held across the run: status stays readable and a
        # same-process rival observes state "running" and is refused. The
        # host flock, held throughout, excludes cooperating processes.
        started = self._clock()
        result = None
        failure = None
        timed_out = False
        try:
            result = run_episode(guard)
        except TimeoutError as exc:
            failure, timed_out = exc, True
        except BaseException as exc:  # includes ForeignFrameError, KeyboardInterrupt
            failure = exc
        elapsed = self._clock() - started
        if not timed_out and elapsed > timeout_seconds:
            # A late return is not trusted: the bounded run's own
            # guarantees lapsed, so restoration is unproven.
            timed_out = True
            if failure is None:
                failure = TimeoutError(
                    "gated run exceeded its deadline; world restoration unproven")
        with self._mutex:
            if timed_out:
                self._transition(
                    "quarantined",
                    "run timed out; a hard timeout cannot prove the world was restored")
                self._lock.release()
                raise failure
            problems = self._verify_cleanup(
                baseline, guard, result, expected_ticks, expected_frame_advance)
            if problems:
                self._transition(
                    "quarantined",
                    "cleanup unverified: " + "; ".join(problems))
                self._lock.release()
                if failure is not None:
                    raise failure
                raise VerificationError(
                    "post-run verification failed; world quarantined: "
                    + "; ".join(problems))
            self._transition("cleaned", "cleanup verified against pre-run snapshot")
            self._transition("idle", "lease released after verified cleanup")
            self._lock.release()
            if failure is not None:
                raise failure
            return result

    def _verify_cleanup(self, baseline, guard, result, expected_ticks,
                        expected_frame_advance):
        problems = []
        try:
            after = self._inspect_world()
        except Exception as exc:
            return [f"post-run inspection failed: {exc}"]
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
        # The expected count comes from the lease declaration, never from
        # the runner's own result: runner-supplied evidence cannot certify
        # itself. Each declared native tick must advance the frame by one
        # and must have been observed by the guard.
        expected = expected_ticks if expected_frame_advance is None \
            else expected_frame_advance
        if advance != expected:
            problems.append(
                f"frame advance {advance} does not match expected {expected}; "
                "a foreign tick may have advanced the world")
        if guard.observations == 0 and expected_ticks > 0:
            problems.append(
                "frame guard recorded no observations; per-tick frame "
                "continuity is unproven")
        elif guard.observations != expected_ticks:
            problems.append(
                f"frame guard observations {guard.observations} do not match "
                f"declared native ticks {expected_ticks}")
        if guard.last_frame != after["frame"]:
            problems.append("per-tick frame guard disagrees with post-run frame")
        return problems

    def _release_unused_lease(self, lease):
        with self._mutex:
            if lease._consumed:
                return
            lease._consumed = True
            if self._state == "leased" and self._lock.held:
                # No run started, so this supervisor mutated nothing.
                self._transition("idle", "lease released without running")
                self._lock.release()


class Lease:
    """One granted lease. Runs the gated episode exactly once."""

    def __init__(self, supervisor, inspection):
        self._supervisor = supervisor
        self._inspection = inspection
        self._consumed = False
        self._guard = None

    @property
    def baseline_frame(self):
        return self._inspection["frame"]

    @property
    def settings_snapshot(self):
        return self._inspection["settings"]

    def run(self, run_episode, *, timeout_seconds, expected_ticks,
            expected_frame_advance=None):
        """Execute ``run_episode(guard)`` once under this lease.

        ``expected_ticks`` is the caller's independent declaration of how
        many native ticks the run will execute, including any priming
        tick. The callable receives a ``FrameGuard`` it must call once
        per native tick; the supervisor requires the guard's observation
        count to equal ``expected_ticks`` and the total frame advance to
        match it (or ``expected_frame_advance`` when given). A runner
        that never calls the guard, calls it fewer times than the
        declared ticks, or advances the frame by a different count
        quarantines the world: per-tick continuity cannot be certified
        from the runner's result alone. The callable must perform the
        existing gated run and return its result mapping. The supervisor
        never retries: any failure propagates after the world is either
        verified cleaned (back to idle) or quarantined.
        """
        if not callable(run_episode):
            raise TypeError("run_episode must be callable")
        return self._supervisor._execute(
            self, run_episode, timeout_seconds=timeout_seconds,
            expected_ticks=expected_ticks,
            expected_frame_advance=expected_frame_advance)

    def release(self):
        self._supervisor._release_unused_lease(self)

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
