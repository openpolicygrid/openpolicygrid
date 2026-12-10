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
  path — a persistence failure can never strand the lock. Record
  mutations are descriptor-relative to a pinned record directory
  (temp creation, rename, and unlink all act through the pinned
  descriptor, and the directory fsync syncs that same descriptor),
  so a directory replaced mid-step cannot divert a mutation into
  the replacement or make its fsync persist the wrong directory;
  a step additionally reports success only while the record path
  still names the pinned directory, failing closed when a
  permanent replacement has diverged the durable state from the
  state replay follows. Sync completions are bound to the
  mutation sequence they cover, so no mutation inherits an
  earlier mutation's sync — an unlink counts durable only
  when a completion for its pinned directory reaches its
  own landing sequence, and an identity sampling failure
  leaves durability unproven; the completion publishes its
  durable bit and sequence stamp in one update, so no
  interrupt can leave a durable bit whose stamp never
  landed for a later-sequenced landing to borrow, and an
  unstamped bit beside recorded landing sequences proves
  nothing; error returns recheck the pinned
  directory identity exactly like success returns, and a
  landing whose recheck fails is downgraded to uncertain in
  shared state so no sync of a replacement directory can
  count it as denial made durable there; seal
  recovery pins before its confirmation reads, the pin must
  name the decision's own directory (a replacement pin, or
  an unproven decision stamp with no bound evidence to
  recover it from, publishes no classification), and
  confirmation reads are descriptor-relative under the pin
  governing their confirming sync, so verification and sync
  evidence never describe two directories; the fallback's
  verification load is bound the same way — pin and
  reported load identity must equal the synced directory,
  so a load that read a replacement throughout classifies
  nothing and the classification stays pending; pre-seal
  recovery rechecks the path after its confirming fsync
  and re-raises the original write error on a mismatch;
  reset decisions
  classify the seal (from its shared rename box, whose sync
  stamps durability on the fsync's own line) before rollback
  mutations can hide it, retrying the classification past
  transient proof-check failures and preserving the commit
  record while it stays inconclusive; re-assertion
  exhausting with readable denial still visible, or with
  every trio read failing and landing proof incomplete,
  never records a commit; and the sealed-commit exhaustion
  shortcut requires the trio verified — by pinned reads or
  by complete landing proof with the commit record present
  — before success.
  Mutations also bind to the directory
  the deciding load inspected (sampled before and after the
  reads), grant avenues and landing re-derivations carry the
  identity of the directory they landed in, record payloads
  are written whole or not at all, and record reads and
  directory opens never block on a FIFO, device, or symlink
  planted at a record path. Descriptor reclaim is
  cross-thread safe: snapshot/reclaim windows run under
  a reclaim lock pin opens also take, dup adoption
  requires the duplicate's open-description sentinel,
  and pin release retries past release-entry
  interrupts reclaiming every orphan, so no reclaim
  closes a rival's descriptor and no release fault
  strands a pin. Lock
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
  evidence that claims require. After the commit point the
  outcome is decided by durable state, not by fallible
  verification reads: a post-seal failure rolls back only
  when the rollback denial is proven durable (an avenue
  completed with its directory fsync, so replaying the last
  durable directory state still denies); when rollback
  durability cannot be proven — restore mutations rejected,
  or every restore directory fsync failing — the sealed
  commit stands, its visibility is re-asserted, and reset
  reports success, as it does when a post-commit status
  re-read is interrupted. Every outcome classification is
  recorded in shared state before the call that could be
  interrupted at its return boundary: each restore avenue
  records landing and durability at its rename and fsync
  boundaries — durability recorded inside the fsync itself,
  so an interrupt after a rollback fsync completed still
  counts the denial durable while an interrupt delivered
  before a sync runs never does — the rollback and
  re-assertion outcomes are recorded before their calls
  return, the outcome decision is recorded and idempotent
  (an interrupt inside the failure handler still runs it),
  and a verified reset commit is recorded before the
  persistence call returns (an interrupt at that return
  boundary still reports the committed reset). Reset raises
  exactly when claims deny, live and after reboot replay,
  and never raises over a grantable record. A denied claim's
  quarantine persistence likewise carries the scanned
  generation into its rewrites, so it can never erase a
  malformed record's generation and let a later reset reuse
  it. The host lock's acquisition is guarded by a
  BaseException cleanup from before the flock call through
  the token return, with the hold registered before the
  holder record is written, so an interrupt at holder
  registration, at the holder-record fsync, or on the
  token-return line releases the flock instead of stranding
  a lock reported as not held; the lock holds its token only
  weakly, so a token that never reaches an owner (an
  interrupt at the return boundary, an interrupted lease
  handoff) abandons the hold, and release retries past
  single interrupts until the flock is free. The lock file itself is
  prior-use evidence by existence: a lock file present before
  initialization — even size-zero or partial, as a holder
  interrupted mid-write leaves it — refuses fresh
  initialization, which only a lock file this very
  initialization created (O_EXCL) can permit. Clock readings and timeouts are
  validated like the gated session's and compared exactly
  (integer readings and integer timeouts are never rounded
  through float; elapsed arithmetic is exact rational
  arithmetic; a Fraction timeout must be an exact Fraction
  and is snapshotted into a new built-in Fraction from its
  numerator and denominator before any comparison — a
  Fraction subclass, whose comparisons or backing storage can
  lie or raise, is refused outright, and the snapshot never
  aliases the caller's object, so mutating the caller's
  Fraction after validation cannot move the deadline): a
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
import _thread
import errno
from fractions import Fraction
import json
import math
import os
from pathlib import Path
import sys
import threading
from time import monotonic
import uuid
import weakref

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
# Durable records are small JSON objects (well under a kilobyte in
# every writer here). A record read is capped far above any
# legitimate record so a planted oversized file, device, or
# symlink target can never make a load read without bound.
_RECORD_MAX_BYTES = 1 << 20


class _RecordNotRegular(Exception):
    """A record path holds something that is not a regular file.

    A FIFO, device, socket, directory, or symlink at a record
    name is present but is not a record: loads classify it
    corrupt (failing closed, like unparseable content) instead
    of opening it — opening a FIFO would block the load
    forever, and following a symlink would read some other
    file's bytes as the record.
    """


def _write_all(fd, data):
    """Write every byte of ``data`` to ``fd`` or raise.

    A single os.write may legally return a short count (a
    signal boundary, a full-disk edge, a file-size limit): the
    caller must never fsync and rename — or sentinel-check — a
    silently truncated buffer as if it were whole. Zero
    progress without an error is a storage failure, raised
    like one.
    """
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        if written <= 0:
            raise OSError("short write: no progress writing record")
        view = view[written:]


def _pwrite_all(fd, data, offset):
    """Write every byte of ``data`` at ``offset`` or raise."""
    view = memoryview(data)
    while view:
        written = os.pwrite(fd, view, offset)
        if written <= 0:
            raise OSError("short write: no progress writing record")
        view = view[written:]
        offset += written
_AUTO_TICKER_KINDS = ("traffic_manager", "scenario_runner")


class SupervisorError(RuntimeError):
    """Base class for native supervisor failures."""


class ReleaseIncompleteError(SupervisorError):
    """The reset committed but the flock could not be released.

    Descriptor identity verification keeps failing (for
    example persistent EIO from fstat), so the owned
    descriptor was never verifiably closed and the flock
    stays held. The hold registration is retained: once
    identity checks succeed again, a release retry — or
    token-death reaping — frees the flock. This is raised
    instead of reporting ordinary reset success, which
    would claim the world claimable while contenders stay
    blocked.
    """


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


class _LockToken:
    """Opaque ownership token for one _HostLock hold.

    Weak-referenceable so the lock can abandon a hold whose
    token never reached (or no longer has) an owner: see
    _HostLock._token_died.
    """

    __slots__ = ("__weakref__",)


def _box_token(token_box):
    """The live token recorded in a token box, or None.

    Boxes hold tokens weakly (see _HostLock.acquire): a dead
    reference means the token never reached an owner and
    the hold has already been abandoned.
    """
    ref = token_box.get("token")
    return ref() if ref is not None else None


class _HostLock:
    """Nonblocking exclusive flock on a host-local file. Never stolen.

    The lock file is created once and never unlinked: unlinking would let a
    rival lock a fresh inode while this holder still holds the old one.

    Release is ownership-checked: ``acquire`` returns an opaque token and
    only ``release`` with that exact token frees the flock. A stale lease
    closing after a newer lease was granted on the same supervisor
    therefore cannot drop the newer lease's lock.

    The lock holds its token only weakly. The token's owner —
    the caller that received it, a lease, or a token box a
    caller activated before acquiring — holds the strong
    reference for exactly as long as the hold is owned. If
    the token is dropped without a release (an interrupt at
    acquire's return boundary, a handoff interrupted between
    flock success and caller receipt, a lease abandoned
    without closing), the token dies and the hold is
    abandoned: the flock is unlocked and the descriptor
    closed. A hold therefore cannot strand the flock behind
    a caller that never received the token, at any single
    interrupt boundary.
    """

    # Open-description sentinel recorded on the lock
    # descriptor at acquire time (see _unlock_close): a
    # 16-byte random content token written into the lock
    # file while the flock is held, a distinctive file
    # position beyond EOF, and the F_GETFL flags. The
    # content token is the primary distinguisher: a
    # replacement hold taken through this same class
    # overwrites the token with its own 128-bit draw, so
    # a stale close retry preads a different token and
    # recognizes the replacement (two acquires collide
    # with probability ~2**-128 per pair). The position
    # component is randomized per acquire but bounded
    # below 2**43: ext4 bounds seeks on extent-mapped
    # files with 4 KiB blocks to roughly 16 TiB (2**44),
    # so an unbounded offset range would make most
    # acquires fail with EINVAL on such filesystems.
    _SENTINEL_OFFSET = 0x0BAD5EED
    _SENTINEL_TOKEN_BYTES = 16

    def __init__(self, path):
        self._path = Path(path)
        self._fd = None
        self._fd_sentinel = None
        self._token_ref = None
        self._pending_token = None
        # True when the supervisor recorded that this hold's
        # release budgets expired with the descriptor still
        # registered (ReleaseIncompleteError). Observations
        # then retry the release independently of token
        # liveness: a caller retaining that exception — its
        # traceback frames reference the token — must not be
        # able to strand the flock by keeping the token
        # alive past identity-check recovery.
        # The incomplete-release marker carries the
        # marked token's identity (r64-3): a weak
        # reference to the token whose release
        # expired, never a bare Boolean. The reaper
        # honors the marker only while it names
        # the live hold's token, so a stale mark
        # stored after its hold was reaped and a
        # newer hold granted cannot reap the newer
        # hold — the check-to-store window that
        # let a Boolean marker attach to the wrong
        # hold is harmless by construction.
        self._release_incomplete_ref = None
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
    def _token(self):
        """The live hold's token, or None (weakly held; see class doc)."""
        return self._token_ref() if self._token_ref is not None else None

    @_token.setter
    def _token(self, token):
        self._token_ref = None if token is None else weakref.ref(
            token, self._token_died)

    def _token_died(self, ref):
        """Abandon the hold when its token loses its last owner.

        Fires when the token object is collected: an interrupt
        at acquire's return boundary (the caller never binds
        the return value), a handoff interrupted before the
        token reaches a lease, or an owner dropping the token
        without releasing. Only the current hold's token can
        abandon it: a superseded or already-released hold's
        token dying is a no-op. The unlock/close retries past
        single interrupts (including one at its own entry):
        the registration is cleared only once the descriptor
        is closed.
        """
        if self._token_ref is ref and self._fd is not None:
            fd = self._fd
            for _ in range(3):
                box = {}
                try:
                    self._unlock_close(fd, box, self._fd_sentinel)
                except BaseException:
                    pass
                if box.get("closed"):
                    self._fd = None
                    self._fd_sentinel = None
                    self._token_ref = None
                    self._release_incomplete_ref = None
                    break

    @property
    def file_preexisted(self):
        """Whether the lock file predates the current hold."""
        return self._file_preexisted

    # Callers that must survive an interrupt at acquire's
    # return boundary activate a token box on this thread
    # before calling acquire(): the box receives the token
    # inside acquire(), before the return, so the caller's
    # cleanup handler can release the flock even when the
    # interrupt arrives before the caller's own assignment.
    _token_box_local = threading.local()

    def acquire(self):
        token_box = getattr(type(self)._token_box_local, "box", None)
        if fcntl is None:
            raise SupervisorError("flock is unavailable on this platform; refusing to lease")
        self._reap_dead_token()
        if self._fd is not None:
            raise LeaseUnavailable("this supervisor already holds the host lock")
        # One cleanup guard covers the whole acquisition, from
        # before the flock call through the token return: the
        # flock is held from the moment flock() succeeds, so any
        # interrupt from that moment on — at holder registration,
        # at the holder-record serialization or fsync, or on the
        # token-return line itself — must release it, never
        # strand a held flock behind a supervisor reporting it
        # free (or behind a caller that never received the
        # token). The successful return sits inside the guard:
        # returning normally does not trigger the cleanup, but
        # an interrupt delivered at the return boundary does.
        # An activated token box (see _token_box_local) receives
        # the token before the return, so a caller interrupted
        # between this call returning and its own assignment
        # still has the token its cleanup handler needs.
        fd = None
        flocked = False
        token = None
        try:
            try:
                fd = os.open(self._path,
                             os.O_CREAT | os.O_EXCL | os.O_RDWR
                             | os.O_NONBLOCK, 0o600)
                preexisted = False
            except FileExistsError:
                fd = os.open(self._path, os.O_RDWR | os.O_NONBLOCK,
                             0o600)
                preexisted = True
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            flocked = True
            # Register the hold before any further fallible step,
            # so ``held`` reports the true flock state even while
            # the holder record is being written.
            self._fd = fd
            token = _LockToken()
            self._token = token
            self._release_incomplete_ref = None
            self._file_preexisted = preexisted
            # Informational only: who holds the lock. This record is
            # never used as ownership proof and grants no clock
            # authority. If recording it fails, the flock must not
            # leak: closing the descriptor releases the flock, so
            # close it before reporting failure. The serialization
            # itself (os.getpid, JSON encoding) runs inside this
            # guard: an interrupt delivered there must release the
            # flock exactly like one at the fsync, never strand a
            # held flock behind a supervisor reporting it free.
            # The record is written before truncating to its length,
            # so the file never passes through a size-zero state
            # that a concurrent constructor could mistake for no
            # prior use (existence is the evidence in any case; see
            # file_preexisted).
            record = json.dumps(
                {"pid": os.getpid(), "schema": SCHEMA}).encode("ascii")
            os.lseek(fd, 0, os.SEEK_SET)
            # Written whole or not at all: a short write
            # would leave a truncated holder record and a
            # sentinel token whose tail is zeros, and the
            # release-side sentinel check would then refuse
            # to close this very hold — stranding the flock
            # behind a supervisor reporting itself free.
            _write_all(fd, record)
            # Write the content sentinel while the flock is
            # held: 16 random bytes immediately after the
            # holder record. A replacement hold overwrites
            # them with its own draw, so a stale close
            # retry can tell the replacement description
            # apart by content alone (128-bit entropy; two
            # acquires collide with probability ~2**-128
            # per pair). The token rides in the same fsync
            # as the holder record.
            sentinel_token = os.urandom(self._SENTINEL_TOKEN_BYTES)
            sentinel_token_offset = len(record)
            _pwrite_all(fd, sentinel_token, sentinel_token_offset)
            os.ftruncate(fd, sentinel_token_offset
                         + self._SENTINEL_TOKEN_BYTES)
            os.fsync(fd)
            # Record the open-description sentinel release
            # verifies before closing: (device, inode) name
            # the file, but only the content token, the
            # file position, and F_GETFL flags name this
            # open description. The sentinel position is
            # beyond EOF (lseek there does not extend the
            # file); nothing in the supervisor moves the
            # lock descriptor's position afterwards, so a
            # descriptor number reused by a replacement
            # description — same inode, fresh position,
            # its own content token — is recognized and
            # never closed or unlocked by this hold's
            # release. The position is randomized per
            # acquire over a 0x1000 stride but bounded
            # below 2**43: ext4 bounds seeks on
            # extent-mapped 4 KiB-block files to roughly
            # 16 TiB, and an offset range reaching ~1 EiB
            # would make nearly every acquire fail with
            # EINVAL there. The bounded position is
            # defense in depth behind the content token,
            # whose 128 bits carry the distinction.
            stat = os.fstat(fd)
            sentinel_offset = self._SENTINEL_OFFSET + int.from_bytes(
                os.urandom(3), "little") * 0x1000 + 0x1000
            os.lseek(fd, sentinel_offset, os.SEEK_SET)
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            self._fd_sentinel = (stat.st_dev, stat.st_ino,
                                 sentinel_offset, flags,
                                 sentinel_token,
                                 sentinel_token_offset)
            if token_box is not None:
                # Weakly: the box must never keep a token alive
                # past its owner's receipt. The return value
                # carries the strong reference to the caller;
                # if an interrupt at the return boundary drops
                # it, the handler below abandons the hold and
                # clears this frame's strong reference, so a
                # traceback retained by the caller cannot pin
                # the token (or the flock) alive.
                token_box["token"] = weakref.ref(token)
            # Deliver through a pending slot, not a frame
            # local: an interrupt at this function's return
            # event bypasses its own handler, and a retained
            # traceback would pin any strong token reference
            # left in this frame. With the local cleared and
            # the pending slot taken, the token's only
            # reference is the return value itself; if the
            # return is interrupted it dies and _token_died
            # abandons the hold.
            self._pending_token = token
            token = None
            return self._take_pending_token()
        except BlockingIOError:
            if fd is not None:
                self._abandon_hold(fd)
            raise LeaseUnavailable(
                "host lock is held by a cooperating rival; not stealing it") from None
        except OSError as exc:
            if fd is None:
                # The lock file itself could not be opened:
                # nothing is held, and the raw error propagates
                # exactly as before.
                raise
            self._abandon_hold(fd)
            if flocked:
                raise SupervisorError(
                    f"host lock holder record could not be written: {exc}") from exc
            raise SupervisorError(f"host lock could not be acquired: {exc}") from exc
        except BaseException:
            if fd is not None:
                self._abandon_hold(fd)
            # Drop this frame's strong token reference before
            # propagating: a retained traceback must not keep
            # an undelivered token (and its flock) alive.
            token = None
            self._pending_token = None
            raise

    def _take_pending_token(self):
        token = self._pending_token
        self._pending_token = None
        return token

    @staticmethod
    def _description_state(fd, sentinel):
        """Classify ``fd`` against a recorded open-description sentinel.

        Returns "same" when the descriptor still refers to
        the recorded open description — same (device,
        inode), same content token (when one was recorded
        at acquire time), same file position, same
        F_GETFL flags; "gone" when the number no longer
        refers to any description (EBADF); "different"
        when the number now refers to another description
        (a different inode, or the same inode reopened: a
        fresh description starts at position 0, and a
        same-class replacement hold has overwritten the
        content token with its own draw); and "unknown"
        when verification itself fails (for example EIO
        from fstat or pread, or an interrupt), which
        proves nothing either way. The content check uses
        pread, which does not move the file position it
        helps verify.
        """
        dev, ino, position, flags, token, token_offset = sentinel
        try:
            stat = os.fstat(fd)
        except OSError as exc:
            return "gone" if exc.errno == errno.EBADF else "unknown"
        except BaseException:
            return "unknown"
        if (stat.st_dev, stat.st_ino) != (dev, ino):
            return "different"
        if token is not None:
            try:
                current_token = os.pread(fd, len(token), token_offset)
            except OSError as exc:
                return "gone" if exc.errno == errno.EBADF else "unknown"
            except BaseException:
                return "unknown"
            if current_token != token:
                return "different"
        try:
            current_position = os.lseek(fd, 0, os.SEEK_CUR)
            current_flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        except OSError as exc:
            return "gone" if exc.errno == errno.EBADF else "unknown"
        except BaseException:
            return "unknown"
        if current_position != position or current_flags != flags:
            return "different"
        return "same"

    @staticmethod
    def _capture_sentinel(fd):
        """Record ``fd``'s current open-description sentinel.

        Used when no acquire-time sentinel exists (a hold
        abandoned before its sentinel was recorded, so no
        content token was written for it either). Returns
        the sentinel — (device, inode), current position,
        and F_GETFL flags, with no content token — "gone"
        when the descriptor is already closed (EBADF), or
        None when capture fails (for example EIO): an
        uncapturable identity proves nothing, and the
        caller must not treat the descriptor as closed.
        """
        for _ in range(3):
            try:
                stat = os.fstat(fd)
                position = os.lseek(fd, 0, os.SEEK_CUR)
                flags = fcntl.fcntl(fd, fcntl.F_GETFL)
                return (stat.st_dev, stat.st_ino, position, flags,
                        None, 0)
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    return "gone"
            except BaseException:
                pass
        return None

    @staticmethod
    def _unlock_close(fd, box=None, sentinel=None):
        """Unlock and close ``fd``, retrying past single interrupts.

        An interrupt delivered at any single boundary — at the
        unlock, at the close, between them — must not strand
        the flock: each step retries, and closing the
        descriptor releases the flock even if every explicit
        unlock attempt is interrupted. ``box["closed"]`` is
        recorded on the close's own line, so a caller whose
        call is interrupted at this function's return boundary
        still knows the descriptor is closed and never closes
        a possibly reused descriptor number twice.

        The close is description-checked, not merely
        inode-checked: before unlocking or closing, the
        descriptor must still match the sentinel recorded
        at acquire time — (device, inode), the content
        token the acquire wrote into the lock file, the
        sentinel file position, and F_GETFL flags. A
        number reused by a replacement open description
        of the same inode (fresh position, its own
        content token, its own flock) therefore counts
        this hold already closed and is never unlocked or
        closed by the retry, so the replacement owner's
        flock survives. Only EBADF (or a verified
        description change) counts as closed: a
        verification failure such as EIO proves nothing,
        leaves ``box["closed"]`` unset, and the caller's
        registration stays in place so release retries
        until the owned descriptor is verifiably closed —
        ``held`` never reports False while the owned
        descriptor remains open.
        """
        if box is None:
            box = {}
        if sentinel is None:
            sentinel = _HostLock._capture_sentinel(fd)
            if sentinel == "gone":
                box["closed"] = True
                return
            if sentinel is None:
                return
        for _ in range(3):
            state = _HostLock._description_state(fd, sentinel)
            if state in ("gone", "different"):
                box["closed"] = True
                return
            if state == "unknown":
                # Verification failed (EIO, an interrupt):
                # retry it rather than guess. An unverified
                # descriptor is neither unlocked nor closed
                # here, and never reported closed.
                continue
            for _ in range(3):
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                    break
                except BaseException:
                    pass
            state = _HostLock._description_state(fd, sentinel)
            if state in ("gone", "different"):
                box["closed"] = True
                return
            if state == "unknown":
                continue
            try:
                os.close(fd); box["closed"] = True
                return
            except OSError:
                # A close error (including EBADF) is settled
                # by re-verification: gone or different
                # counts closed; still-same retries the
                # close; unknown retries verification.
                state = _HostLock._description_state(fd, sentinel)
                if state in ("gone", "different"):
                    box["closed"] = True
                    return
                continue
            except BaseException:
                # An interrupt around the close: the loop
                # re-verifies. If the close landed, the
                # number is gone or reused by a different
                # description and counts closed without
                # touching the replacement.
                continue

    def _abandon_hold(self, fd):
        """Release a just-acquired flock after a holder-record failure.

        Unlocks and closes retry-safely (including past an
        interrupt at the unlock/close entry) and clears the
        registered hold once the descriptor is closed, so
        ``held`` is truthful throughout. If the descriptor
        somehow remains open, the registration stays and the
        token's death retries the abandonment.
        """
        for _ in range(3):
            box = {}
            try:
                self._unlock_close(fd, box, self._fd_sentinel)
            except BaseException:
                pass
            if box.get("closed"):
                self._fd = None
                self._fd_sentinel = None
                self._token = None
                self._release_incomplete_ref = None
                break

    def mark_release_incomplete(self, token):
        """Record that this hold's release could not complete.

        Set by the supervisor when a committed reset's
        release budgets expire with the hold still
        registered. From then on every lock observation
        retries the release (see _reap_dead_token), so
        recovery does not depend on the token dying: a
        caller retaining the ReleaseIncompleteError — and
        with it, through traceback frames, the token —
        cannot strand the flock once descriptor identity
        checks succeed again.
        """
        # Token-scoped (r63-2): only the token
        # that owns the live hold may mark it.
        # A stale run resuming after its hold
        # was reaped and a newer lease granted
        # used to mark the newer hold, and the
        # next lock observation released the
        # newer lease's flock under its runner.
        # The marker is the token's own weak
        # reference in a single store (r64-3):
        # an interrupt between the comparison
        # and the store, with a reap and a
        # newer grant in between, stores a
        # reference to the stale token, which
        # the reaper's identity check ignores.
        # The mark itself is bounded and
        # never raising (r64-3): a fault
        # constructing the reference used
        # to propagate out of the mark,
        # replacing the caller's
        # ReleaseIncompleteError and
        # leaving the hold unmarked.
        # The result is reported (r68-2):
        # True when the mark is stored
        # and read back, or moot (no
        # live hold for this token);
        # False when the store exhausts,
        # so a caller holding the only
        # other recovery reference keeps
        # it instead of discarding on
        # an unconfirmed mark.
        for _ in range(8):
            try:
                if self._fd is not None \
                        and token is self._token:
                    self._release_incomplete_ref = \
                        weakref.ref(token)
                    if self._release_incomplete_ref \
                            is not None \
                            and self._release_incomplete_ref() \
                            is token:
                        return True
                    continue
                return True
            except BaseException:
                continue
        return False

    def release(self, token=None):
        """Release the flock only for its current owner.

        ``token`` must be the token ``acquire`` returned for the live
        hold; a stale or foreign token is a no-op, so closing a refused
        or superseded lease can never free a newer lease's lock.

        Release is idempotent and retry-safe under interrupt:
        the unlock and close each retry past an interrupt at
        any single boundary, and the hold is unregistered
        only once the descriptor is recorded closed, so an
        interrupted release still frees the flock and a
        repeated release after completion is a no-op. An
        interrupt delivered before this body runs (at the
        call boundary), or at the unlock/close entry, leaves
        the registration in place for the caller's retry:
        supervisor release paths retry until the lock reports
        free, and a token dropped without a completed release
        abandons the hold (see _token_died).
        """
        try:
            self._release_once(token)
        finally:
            # An interrupt anywhere inside the release attempt
            # — at its checks, its unlock, its close — must
            # still free the flock before the interrupt
            # propagates: finish the release here, retry-safe,
            # while the hold is still registered to this token.
            if self._fd is not None and token is self._token:
                for _ in range(2):
                    try:
                        self._release_once(token)
                        break
                    except BaseException:
                        pass

    def _release_once(self, token):
        if self._fd is None or token is not self._token:
            return
        fd = self._fd
        for _ in range(3):
            box = {}
            try:
                self._unlock_close(fd, box, self._fd_sentinel)
            except BaseException:
                pass
            if box.get("closed"):
                self._fd = None
                self._fd_sentinel = None
                self._token = None
                self._release_incomplete_ref = None
                break

    def _reap_dead_token(self):
        """Abandon a hold whose token died without its callback running.

        The weakref callback (_token_died) abandons the hold
        when the token is collected, but an interrupt
        delivered at the callback's own entry can prevent it
        from running, and the callback never refires. Every
        lock observation therefore reaps lazily: a registered
        hold whose token reference is dead is abandoned here,
        retry-safely, before the observation is answered.
        A hold whose release the supervisor recorded
        incomplete (mark_release_incomplete) is reaped the
        same way regardless of token liveness: the token
        may be pinned alive by a retained
        ReleaseIncompleteError traceback, and recovery must
        not wait for the caller to drop it.
        """
        live_token = self._token
        marked = self._release_incomplete_ref
        if self._fd is not None and self._token_ref is not None \
                and (live_token is None
                     or (marked is not None
                         and marked() is live_token)):
            fd = self._fd
            for _ in range(3):
                box = {}
                try:
                    self._unlock_close(fd, box, self._fd_sentinel)
                except BaseException:
                    pass
                if box.get("closed"):
                    self._fd = None
                    self._fd_sentinel = None
                    self._token_ref = None
                    self._release_incomplete_ref = None
                    break

    def owns(self, token):
        self._reap_dead_token()
        return token is not None and token is self._token

    @property
    def held(self):
        self._reap_dead_token()
        return self._fd is not None


class _FsyncWorker:
    """Worker thread running one directory fsync.

    The worker owns its thread lifecycle instead of
    delegating to ``threading.Thread``: launch goes
    through ``_thread.start_new_thread`` with a
    bootstrap wrapper whose first actions claim the
    target and set the launched marker, and whose
    ``finally`` always records the outcome and sets
    the done event. No ``Thread.start`` started-wait,
    ``_limbo`` entry, ident, or entry event is ever
    consulted to infer whether a thread exists, so a
    bootstrap failure at any point still leaves a
    terminal outcome the harvest can resolve.

    Launch state lives in the single ``_state`` field
    (``new`` / ``launching`` / ``launched`` /
    ``refused``); there is no split refusal flag. An
    interrupt at any instruction boundary leaves a
    resolvable state:

    - Before ``launching`` is assigned, no launch
      call has been entered, so re-driving launch is
      provably safe.
    - In ``launching``, a native thread may or may
      not exist. Re-driving launch is safe because
      the bootstrap claim is atomic: exactly one
      wrapper runs the target, duplicates exit
      without touching it, and the claiming wrapper
      sets done in its ``finally``.
    - A ``RuntimeError`` from the native launch on a
      first attempt excludes creation, so the state
      becomes ``refused`` in the same step that
      cancels the claim; on a re-drive after an
      ambiguous attempt it first waits for the
      launched marker, because a pending bootstrap
      may still claim the target, and only a marker
      that never arrives lets the refusal cancel the
      claim under the lock — a late bootstrap then
      observes the cancellation and never runs the
      target, so the attempt fails closed as
      ``EAGAIN`` with no inline fsync and no fsync
      on a descriptor the harvest already closed.
    """

    # How long a re-drive whose native launch is
    # refused waits for a possibly pending bootstrap
    # to claim the target before cancelling the
    # claim. Expiry is safe, never a guess that the
    # thread is dead: cancellation is atomic with
    # the claim, so a bootstrap arriving later skips
    # the target and the attempt fails closed.
    _MARKER_GRACE_SECONDS = 10.0

    def __init__(self, target, done, outcome):
        self._target = target
        self._done = done
        self._outcome = outcome
        self._state = "new"
        self._ident = None
        self._claim_lock = threading.RLock()
        self._claimed = False
        self._cancelled = False
        self._launched_marker = threading.Event()
        # Plain-attribute terminal fallbacks (r47-1):
        # the outcome store and the done set retry
        # past finite interrupts, but a persistent
        # fault in either must still leave a terminal
        # outcome the harvest can settle on, never a
        # spin. ``_outcome_error`` carries the target
        # error when the outcome dict itself cannot
        # store it; ``_owner_terminal`` marks the
        # claiming bootstrap finished (target run or
        # claim-failed after landing); and
        # ``_terminal_outcome`` marks a responsible
        # bootstrap reached a terminal outcome (the
        # owner, a cancelled claim, or a claim that
        # failed closed). A duplicate that lost the
        # claim sets neither: the owner signals.
        self._outcome_error = None
        self._owner_terminal = False
        self._terminal_outcome = False
        # Claim-lock hold record (r62-11): a
        # timed acquisition that lands and is
        # then interrupted before its caller
        # can enter a release finally used to
        # strand the lock held forever — the
        # retry acquired against its own hold
        # until it returned False. The hold
        # list records the acquisition the
        # moment it lands (an append either
        # landed or did not, so a faulted
        # append still distinguishes held
        # from not held), and every bounded
        # acquisition consults it first, so a
        # stranded hold is adopted by the
        # next caller instead of blocking it.
        self._claim_lock_hold = []
        # Ownership mutex + pending record
        # (r68-5): compatibility-lock
        # ownership used to derive from a
        # witness observation and a
        # recursive probe taken as two
        # separate observations, so a
        # handoff between them fabricated
        # ownership, a nonrecursive hold
        # read as another thread's, and
        # the probe's own landed-then-
        # raised acquire added a hold per
        # drain iteration. Every
        # compatibility acquire, release,
        # witness, and probe now runs
        # under this mutex as one atomic
        # observation against the hold
        # record, and an enter-only
        # acquisition records a pending
        # intent before entering so a
        # landed-then-raised entry is
        # never an unrecorded hold.
        self._claim_lock_mutex = \
            threading.RLock()
        self._claim_lock_pending = []
        # First claim-lock acquisition fault
        # (r63-12): the bounded acquire retries
        # past interrupts, but a swallowed
        # interrupt must not vanish from an
        # otherwise clean fsync. The fault is
        # recorded here; the bootstrap merges
        # it into its outcome and the harvest
        # classification consults it.
        self._claim_lock_fault = None
        self._grace_waited = False

    @property
    def state(self):
        return self._state

    def _store_outcome(self, exc):
        # Record the target error in the shared
        # outcome, retrying past finite interrupts.
        # A persistent fault in the store itself
        # (OSError, or interrupts past the bound)
        # falls back to the plain-attribute record
        # the harvest also consults, so the outcome
        # is never lost and the store never spins
        # (r47-1).
        failures = 0
        while True:
            try:
                self._outcome.setdefault("error", exc)
                return
            except OSError:
                try:
                    if "error" not in self._outcome:
                        self._outcome["error"] = exc
                    return
                except BaseException:
                    break
            except BaseException:
                failures += 1
                if failures >= 8:
                    break
        # The fallback record itself retries past
        # finite interrupts (r48-1): a single
        # interrupt at the plain-attribute store
        # must not lose the outcome the bounded
        # store just failed to land.
        for _ in range(8):
            try:
                if self._outcome_error is None:
                    self._outcome_error = exc
                return
            except BaseException:
                continue

    def _set_terminal_flags(self, owner=False):
        # Stamp the terminal flags the harvest
        # settles on, retrying past finite
        # interrupts (r48-1): an interrupt at a
        # flag store must not kill the bootstrap
        # before the harvest can settle. A
        # persistent flag-store fault exhausts
        # the bound and the harvest's bounded
        # witness fallback settles fail-closed.
        for _ in range(8):
            try:
                if owner:
                    self._owner_terminal = True
                self._terminal_outcome = True
                return
            except BaseException:
                continue

    def _signal_done(self):
        # Set done, retrying past finite interrupts.
        # A persistent fault in the set itself ends
        # the signaling attempt: the terminal flags
        # set by the caller settle the harvest
        # instead (r47-1).
        failures = 0
        while True:
            try:
                self._done.set()
                return
            except OSError:
                return
            except BaseException:
                failures += 1
                if failures >= 8:
                    return

    def _claim_lock_held(self):
        # Whether the hold record shows this
        # thread's claim-lock acquisition
        # landed (r62-11), bounded and never
        # raising: callers whose acquisition
        # call faulted use it to tell a
        # landed acquisition (whose release
        # they now owe) from one that never
        # landed. The record is keyed by
        # thread identity: another thread's
        # hold is never adopted, so mutual
        # exclusion across the bootstrap and
        # harvest threads is preserved.
        ident = threading.get_ident()
        is_owned = getattr(
            self._claim_lock, "_is_owned", None)
        if is_owned is None:
            return self._claim_lock_held_compat()
        for _ in range(8):
            try:
                recorded = ident in \
                    self._claim_lock_hold
                # Ownership is derived from the
                # lock itself, never from the
                # record alone (r64-13): a
                # release whose record-clear
                # faulted left a stale record,
                # and the next bounded acquire
                # returned True from it while
                # another thread owned the
                # RLock. A recorded-but-unowned
                # hold is stale and clears; an
                # owned-but-unrecorded hold (a
                # landed acquire whose record
                # store faulted) adopts.
                owned = bool(is_owned())
                if owned and not recorded:
                    self._claim_lock_hold.append(
                        ident)
                    return True
                if recorded and not owned:
                    while ident in \
                            self._claim_lock_hold:
                        self._claim_lock_hold \
                            .remove(ident)
                    return False
                return owned
            except BaseException as exc:
                # A recovered ownership or
                # record fault is still an
                # attempt interrupt (r65-14):
                # the retry used to swallow it
                # silently, and a clean fsync
                # classification then lost it.
                # Note it like an acquisition
                # fault so the outcome records
                # it.
                self._note_claim_lock_fault(exc)
                continue
        return False

    def _record_claim_lock_hold(self):
        # Record this thread's hold
        # under the ownership mutex
        # (r68-5), bounded and never
        # raising: a recovered
        # hold-record fault is still an
        # attempt interrupt (r65-14),
        # noted like an acquisition
        # fault so a clean fsync
        # classification does not lose
        # it.
        ident = threading.get_ident()
        if not self._claim_mutex_acquire():
            return
        try:
            for _ in range(8):
                try:
                    if ident not in self._claim_lock_hold:
                        self._claim_lock_hold.append(ident)
                    return
                except BaseException as exc:
                    self._note_claim_lock_fault(exc)
                    continue
        finally:
            self._claim_mutex_release()

    def _note_claim_lock_fault(self, exc):
        # Record the first acquisition fault
        # (r63-12), bounded and never raising.
        for _ in range(8):
            try:
                if self._claim_lock_fault is None:
                    self._claim_lock_fault = exc
                return
            except BaseException:
                continue

    def _acquire_claim_lock_bounded(self):
        # Bounded claim-lock acquisition for
        # harvest-side callers (r61-19): a
        # bootstrap paused inside its claim
        # section holds the lock, and a
        # blocking acquire in the harvest's
        # close path stranded the supervisor
        # call past its advertised cycle
        # bound — the retry count advanced
        # only on exceptions, never on a
        # blocked acquisition. Timed attempts
        # count toward the bound like faults;
        # False leaves the caller on its
        # plain-read fallback or leak posture.
        # The acquisition is recorded in the
        # hold list the moment it lands
        # (r62-11): an interrupt between the
        # successful acquire and the return
        # used to retry against its own hold
        # and return False with the lock
        # stranded, blocking a pending
        # bootstrap forever. A recorded hold
        # is adopted instead — this call
        # returns True for it, and the
        # caller's release finally frees it.
        if self._claim_lock_held():
            for _ in range(8):
                try:
                    return True
                except BaseException as exc:
                    self._note_claim_lock_fault(exc)
                    continue
            return True
        acquire = getattr(
            self._claim_lock, "acquire", None)
        release = getattr(
            self._claim_lock, "release", None)
        ident = threading.get_ident()
        if acquire is None:
            # A lock without a timed acquire
            # (a test double): fall back to its
            # context-manager entry. The
            # production lock is a
            # threading.RLock and always
            # takes the timed path. A pending
            # intent records before entering
            # (r68-8): an entry that lands
            # and then raises used to strand
            # a hold no record counted. The
            # faulted entry now reconciles
            # under the ownership mutex —
            # another recorded holder proves
            # it never landed, and with no
            # other holder the entry exits;
            # an entry that cannot reconcile
            # stays pending so the release
            # drain still exits it.
            if not self._claim_mutex_acquire():
                return False
            try:
                self._claim_pending_add_locked(
                    ident)
            finally:
                self._claim_mutex_release()
            try:
                self._claim_lock.__enter__()
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                if not self._claim_mutex_acquire():
                    return False
                try:
                    holders, _pending, read = \
                        self._claim_holders_locked()
                    if read and holders:
                        self._claim_pending_remove_locked(
                            ident)
                        return False
                    for _ in range(8):
                        try:
                            self._claim_lock.__exit__(
                                None, None, None)
                            self._claim_pending_remove_locked(
                                ident)
                            return False
                        except RuntimeError as exit_exc:
                            self._note_claim_lock_fault(
                                exit_exc)
                            self._claim_pending_remove_locked(
                                ident)
                            return False
                        except BaseException as exit_exc:
                            self._note_claim_lock_fault(
                                exit_exc)
                    return False
                finally:
                    self._claim_mutex_release()
            if not self._claim_mutex_acquire():
                return True
            try:
                self._claim_pending_remove_locked(
                    ident)
                self._record_claim_lock_hold()
            finally:
                self._claim_mutex_release()
            return True

        def release_fn():
            if release is not None:
                release()
            else:
                self._claim_lock.__exit__(
                    None, None, None)

        def acquire_fn():
            return acquire(blocking=False)

        for _ in range(8):
            # Each attempt is one critical
            # section under the ownership
            # mutex (r68-5): the holder
            # snapshot, the timed acquire,
            # and any reconciliation of a
            # landed-then-raised acquire
            # observe the same lock state,
            # so no handoff between them
            # can fabricate ownership.
            if not self._claim_mutex_acquire():
                return False
            try:
                holders, _pending, _read = \
                    self._claim_holders_locked()
                try:
                    landed = acquire(timeout=0.05)
                except BaseException as exc:
                    self._note_claim_lock_fault(exc)
                    if holders:
                        # Another holder was
                        # recorded in this
                        # section: the acquire
                        # cannot have landed.
                        continue
                    # The lock was free: the
                    # acquire may have
                    # landed. Release the
                    # possible landing to a
                    # proven zero, then
                    # acquire cleanly.
                    if not self._claim_release_balanced(
                            release_fn, acquire_fn,
                            1):
                        return self._claim_lock_held_locked()
                    try:
                        landed = acquire(
                            blocking=False)
                    except BaseException as retry_exc:
                        self._note_claim_lock_fault(
                            retry_exc)
                        continue
                    if landed:
                        self._record_claim_lock_hold()
                        return True
                    continue
                if landed:
                    self._record_claim_lock_hold()
                    for _ in range(8):
                        try:
                            return True
                        except BaseException as exc:
                            self._note_claim_lock_fault(
                                exc)
                            continue
                    return True
            finally:
                self._claim_mutex_release()
        return self._claim_lock_held()

    def _claim_mutex(self):
        mutex = getattr(
            self, "_claim_lock_mutex", None)
        if mutex is None:
            mutex = threading.RLock()
            self._claim_lock_mutex = mutex
            self._claim_lock_pending = []
        return mutex

    def _claim_mutex_acquire(self):
        # Take the ownership mutex
        # (r68-5), bounded and never
        # raising: every compatibility
        # ownership observation runs
        # under it, so a witness, a
        # probe, and the hold record
        # are read as one atomic state
        # and no supervisor thread can
        # hand the claim lock off
        # between them.
        mutex = self._claim_mutex()
        for _ in range(64):
            try:
                mutex.acquire()
                return True
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return False

    def _claim_mutex_release(self):
        mutex = self._claim_mutex()
        for _ in range(64):
            try:
                mutex.release()
                return
            except BaseException as exc:
                self._note_claim_lock_fault(exc)

    def _claim_holders_locked(self):
        # (holders, pending, read): the
        # recorded holder idents and
        # pending enter-only intents,
        # read under the ownership
        # mutex (r68-5). Exhaustion is
        # unknown, never empty.
        for _ in range(8):
            try:
                return (
                    set(self._claim_lock_hold),
                    set(self._claim_lock_pending),
                    True)
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return set(), set(), False

    def _claim_record_add_locked(self, ident):
        for _ in range(8):
            try:
                if ident not in \
                        self._claim_lock_hold:
                    self._claim_lock_hold.append(
                        ident)
                return True
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return False

    def _claim_record_remove_locked(self, ident):
        for _ in range(8):
            try:
                while ident in \
                        self._claim_lock_hold:
                    self._claim_lock_hold.remove(
                        ident)
                return True
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return False

    def _claim_pending_add_locked(self, ident):
        for _ in range(8):
            try:
                if ident not in \
                        self._claim_lock_pending:
                    self._claim_lock_pending \
                        .append(ident)
                return True
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return False

    def _claim_pending_remove_locked(self, ident):
        for _ in range(8):
            try:
                while ident in \
                        self._claim_lock_pending:
                    self._claim_lock_pending \
                        .remove(ident)
                return True
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
        return False

    def _claim_release_balanced(self, release_fn,
                                acquire_fn, holds,
                                _unbounded=False):
        # Release ``holds`` holds of the
        # claim lock acquired by this
        # thread, proving the count
        # reaches zero (r68-7/9): a
        # release that lands and then
        # raises and a release faulted
        # before taking effect look
        # alike, so a RuntimeError is
        # reconciled with a balanced
        # acquire/release pair instead
        # of a verdict — three
        # RuntimeErrors each separated
        # by a clean pair prove the
        # count empty, and normal
        # releases decrement it. The
        # daemon witness retries
        # without bound — it must
        # never terminate while owning
        # the lock — and its join
        # bounds the caller's wait;
        # main-thread callers bound
        # the loop and report
        # unproven past it.
        runtime_pairs = 0
        attempts = 0
        while holds > 0:
            attempts += 1
            if not _unbounded and attempts > 512:
                return False
            if _unbounded and attempts > 64:
                # Yield between retries
                # past the transient-fault
                # range so a persistently
                # faulted release cannot
                # spin the witness thread:
                # a bare yield first, a
                # timed wait once faults
                # persist far past any
                # transient range.
                try:
                    threading.Event().wait(
                        0.001
                        if attempts > 10000
                        else 0)
                except BaseException:
                    pass
            try:
                release_fn()
            except RuntimeError as exc:
                self._note_claim_lock_fault(exc)
                if acquire_fn is None:
                    return True
                got = None
                for _ in range(8):
                    try:
                        got = acquire_fn()
                        break
                    except BaseException as probe_exc:
                        self._note_claim_lock_fault(
                            probe_exc)
                if got is not True:
                    continue
                # A clean pair: the probe
                # hold releases normally.
                for _ in range(8):
                    try:
                        release_fn()
                        break
                    except BaseException as pair_exc:
                        self._note_claim_lock_fault(
                            pair_exc)
                else:
                    continue
                runtime_pairs += 1
                if runtime_pairs >= 3:
                    return True
                continue
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                continue
            holds -= 1
        return True

    def _claim_lock_probe_recursive(self):
        # Whether this thread already
        # holds the compatibility claim
        # lock (r67-12), balanced
        # (r68-7): the probe acquire
        # used to land, raise, retry,
        # and release once, adding a
        # hold on every drain
        # iteration. A faulted probe
        # acquire now reconciles its
        # possible landing through the
        # balanced release before any
        # retry, so the probe never
        # changes the hold count.
        # Runs under the ownership
        # mutex (r68-5). True: this
        # thread holds. False: another
        # thread holds (or the lock is
        # free and this thread does
        # not). None: unproven.
        acquire = getattr(
            self._claim_lock, "acquire", None)
        release = getattr(
            self._claim_lock, "release", None)
        if acquire is None:
            return None

        def release_fn():
            if release is not None:
                release()
            else:
                self._claim_lock.__exit__(
                    None, None, None)

        def acquire_fn():
            return acquire(blocking=False)

        for _ in range(8):
            try:
                if not acquire(blocking=False):
                    return False
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                # The acquire may have
                # landed: reconcile to a
                # proven zero before
                # retrying, so the retry
                # cannot stack a second
                # hold on the first.
                if self._claim_release_balanced(
                        release_fn, acquire_fn, 1):
                    continue
                return None
            if self._claim_release_balanced(
                    release_fn, acquire_fn, 1):
                return True
            return None
        return None

    def _claim_lock_held_compat(self):
        # Ownership derivation for a
        # compatibility lock with no
        # _is_owned (r67-12, r68-5):
        # the witness, the probe, and
        # the hold record are read as
        # one atomic observation under
        # the ownership mutex. The
        # two-observation derivation
        # fabricated ownership when a
        # holder released between the
        # witness and the probe, and
        # rejected a real nonrecursive
        # hold because the owner's own
        # probe acquire also fails. A
        # witness proving the lock
        # free clears a stale record;
        # a held lock with this
        # thread recorded proves this
        # thread's hold; a held lock
        # with another thread recorded
        # proves theirs; a held lock
        # with no record resolves
        # through the balanced probe.
        ident = threading.get_ident()
        if getattr(
                self._claim_lock, "acquire",
                None) is None:
            # An enter-only lock cannot
            # probe: the record and any
            # pending intent answer
            # (r68-8). A pending intent
            # means an entry may have
            # landed, so the release
            # drain still runs.
            if not self._claim_mutex_acquire():
                return False
            try:
                holders, pending, read = \
                    self._claim_holders_locked()
                if not read:
                    return False
                return ident in holders \
                    or ident in pending
            finally:
                self._claim_mutex_release()
        if not self._claim_mutex_acquire():
            return False
        try:
            return self._claim_lock_held_locked()
        finally:
            self._claim_mutex_release()

    def _claim_lock_held_locked(self):
        # _claim_lock_held_compat with
        # the ownership mutex held
        # (r68-5).
        ident = threading.get_ident()
        holders, pending, read = \
            self._claim_holders_locked()
        if not read:
            return False
        if self._claim_lock_free_witness():
            if ident in holders:
                self._claim_record_remove_locked(
                    ident)
            if ident in pending:
                self._claim_pending_remove_locked(
                    ident)
            return False
        if ident in holders:
            return True
        if holders:
            return False
        probe = self._claim_lock_probe_recursive()
        if probe is True:
            self._claim_record_add_locked(ident)
            return True
        if probe is False:
            return False
        return ident in pending

    def _claim_lock_free_witness(self):
        return self._claim_witness_state() == "free"

    def _claim_witness_state(self):
        # Witness verdict on the claim
        # lock (r66-13), atomic under
        # the ownership mutex (r68-5):
        # the caller holds the mutex,
        # so no supervisor thread can
        # acquire or release the claim
        # lock between the witness and
        # the caller's next
        # observation. "free": the
        # witness acquired and
        # released the lock. "held":
        # the witness acquire returned
        # False cleanly. "unknown":
        # the acquire faulted or the
        # join timed out. The witness
        # releases only a hold its own
        # acquire proved (r68-10): a
        # faulted acquire with a
        # holder recorded never
        # attempts a release, so it
        # cannot free that thread's
        # hold on an ownerless lock; a
        # faulted acquire with no
        # holder recorded retries the
        # acquire to learn whether the
        # first attempt landed. A
        # witness that holds releases
        # through the balanced loop
        # (r68-9), which retries past
        # any finite fault count
        # instead of terminating while
        # owning the lock; the join
        # bounds only the caller's
        # wait for proof.
        lock = self._claim_lock
        acquire = getattr(lock, "acquire", None)
        release = getattr(lock, "release", None)
        holders, _pending, _read = \
            self._claim_holders_locked()
        verdict = []

        def witness():
            holds = 0
            if acquire is None:
                try:
                    lock.__enter__()
                    holds = 1
                except BaseException:
                    if holders:
                        verdict.append("unknown")
                        return
                    holds = 1
            else:
                try:
                    if not acquire(blocking=False):
                        verdict.append("held")
                        return
                    holds = 1
                except BaseException:
                    if holders:
                        verdict.append("unknown")
                        return
                    # No holder recorded:
                    # the faulted acquire
                    # may have landed. A
                    # retry acquire that
                    # returns False proves
                    # the first attempt
                    # landed on a
                    # nonrecursive lock; a
                    # retry that returns
                    # True adds a second
                    # hold; repeated faults
                    # prove nothing.
                    for _ in range(8):
                        try:
                            if acquire(blocking=False):
                                holds = 2
                            else:
                                holds = 1
                            break
                        except BaseException:
                            continue
                    else:
                        verdict.append("unknown")
                        return

            def release_fn():
                if release is not None:
                    release()
                else:
                    lock.__exit__(
                        None, None, None)

            def acquire_fn():
                return acquire(blocking=False)

            if self._claim_release_balanced(
                    release_fn,
                    acquire_fn
                    if acquire is not None
                    else None,
                    holds, _unbounded=True):
                verdict.append("free")

        try:
            thread = threading.Thread(
                target=witness, daemon=True)
            thread.start()
            thread.join(0.25)
        except BaseException as exc:
            self._note_claim_lock_fault(exc)
            return "unknown"
        if verdict:
            return verdict[0]
        return "unknown"

    def _claim_main_free_probe(self):
        # This thread's balanced free
        # probe (r68-5): a nonblocking
        # acquire that succeeds and
        # releases proves the lock was
        # free or this thread's
        # reentrant hold; paired with
        # a witness "unknown" verdict
        # (the witness acquire
        # faulted, so a reentrant hold
        # of this thread's would have
        # read "held") it proves the
        # lock free. True: probe
        # succeeded balanced. False:
        # the lock is held. None:
        # unproven.
        acquire = getattr(
            self._claim_lock, "acquire", None)
        release = getattr(
            self._claim_lock, "release", None)
        if acquire is None:
            return None

        def release_fn():
            if release is not None:
                release()
            else:
                self._claim_lock.__exit__(
                    None, None, None)

        def acquire_fn():
            return acquire(blocking=False)

        for _ in range(8):
            try:
                if not acquire(blocking=False):
                    return False
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                if self._claim_release_balanced(
                        release_fn, acquire_fn, 1):
                    continue
                return None
            if self._claim_release_balanced(
                    release_fn, acquire_fn, 1):
                return True
            return None
        return None

    def _release_claim_lock(self):
        # Release this thread's hold fully
        # (r62-11, r63-11): the drain retries
        # release until ownership is proven
        # gone, and the hold record clears
        # only after that proof. The old
        # drain broke out on the first
        # release or ownership-check fault
        # and cleared the record while the
        # RLock remained held, stranding
        # every other thread against it. Past the
        # bound with ownership unproven, the
        # record stays so a later acquisition
        # adopts and releases the hold
        # instead of the record lying. A
        # RuntimeError alone proves
        # nothing (r65-13, r66-13):
        # nonownership is proven by
        # _is_owned() when the lock offers
        # it, else by a witness thread
        # that acquires and releases the
        # lock — a same-thread probe on a
        # reentrant wrapper only adds a
        # recursive hold and proves
        # nothing about the original.
        release = getattr(
            self._claim_lock, "release", None)
        is_owned = getattr(
            self._claim_lock, "_is_owned", None)
        if is_owned is None:
            # Compatibility locks drain
            # under the ownership mutex
            # (r68-5): the witness and
            # probe observations that end
            # the drain are taken in the
            # same critical section as
            # the releases they judge, so
            # a handoff cannot fabricate
            # the proof.
            self._release_claim_lock_compat()
            return
        if is_owned is None and not \
                self._claim_lock_held():
            # No ownership proof and no
            # recorded hold (r64-12): a
            # context-manager lock's exit
            # releases whoever's hold is
            # live, so an unconditional
            # release here would free
            # another thread's claim
            # section. Nothing of this
            # thread's is held; the record
            # is already clear.
            return
        released = False
        for _ in range(16):
            try:
                if release is not None:
                    release()
                else:
                    self._claim_lock.__exit__(
                        None, None, None)
            except RuntimeError as exc:
                # A RuntimeError raised before
                # release() lands is not proof
                # of nonownership (r65-13):
                # the drain used to treat any
                # RuntimeError as that proof,
                # skip the ownership check,
                # and clear the record while
                # the native RLock stayed
                # owned. The verdict now
                # comes from ownership proof:
                # _is_owned() when the lock
                # offers it, else a
                # nonblocking acquire probe
                # (success proves the lock
                # was free; the probe hold
                # releases at once). Only
                # proven nonownership ends
                # the drain as released.
                self._note_claim_lock_fault(exc)
                if is_owned is not None:
                    owned_now = None
                    for _ in range(8):
                        try:
                            owned_now = bool(
                                is_owned())
                            break
                        except BaseException as probe_exc:
                            self._note_claim_lock_fault(
                                probe_exc)
                            continue
                    if owned_now is False:
                        released = True
                        break
                    continue
                # A compatibility lock with
                # no ownership query (r66-13):
                # only a witness thread
                # acquiring and releasing
                # the lock proves it free.
                # The same-thread probe this
                # replaces succeeded by
                # adding a recursive hold on
                # a reentrant wrapper, one
                # release left the original
                # hold in place, and a
                # context-manager lock with
                # no acquire counted
                # released with no witness
                # at all. An unproven
                # release retries the drain;
                # the record clears only on
                # proof.
                if self._claim_lock_free_witness():
                    released = True
                    break
                if self._claim_lock_probe_recursive() \
                        is False:
                    # Another thread holds
                    # the lock now: this
                    # thread's holds are
                    # drained, and the
                    # witness could not
                    # acquire only because
                    # the lock changed hands.
                    released = True
                    break
                continue
            except BaseException as exc:
                # A recovered release fault is
                # still an attempt interrupt
                # (r64-14): the drain used to
                # retry past it silently, and
                # the harvest classified the
                # fsync clean. Note it like an
                # acquisition fault so the
                # outcome records it.
                self._note_claim_lock_fault(exc)
                continue
            if is_owned is None:
                # One clean release proves
                # nothing about a
                # recursive hold beneath
                # it (r67-12): an
                # acquisition that landed
                # and then raised left the
                # record counting one hold
                # over two, and this fast
                # path cleared the record
                # with the second hold
                # live. Only the witness
                # proof ends the drain; an
                # unproven release drains
                # the next hold.
                if self._claim_lock_free_witness():
                    released = True
                    break
                if self._claim_lock_probe_recursive() \
                        is False:
                    # Another thread holds
                    # the lock now: this
                    # thread's holds are
                    # drained, and the
                    # witness could not
                    # acquire only because
                    # the lock changed hands.
                    released = True
                    break
                continue
            try:
                if not is_owned():
                    released = True
                    break
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                continue
        if not released:
            owned = None
            if is_owned is not None:
                for _ in range(8):
                    try:
                        owned = is_owned()
                        break
                    except BaseException as exc:
                        self._note_claim_lock_fault(
                            exc)
                        continue
            if owned is not False:
                return
        # The record clear is guarded as a
        # whole (r64-13): an interrupt at the
        # thread-id read or the loop entry
        # used to escape with the record
        # stale; the ownership-derived hold
        # check now also refuses a stale
        # record, so the clear is belt and
        # braces rather than the only guard.
        for _ in range(8):
            try:
                ident = threading.get_ident()
                while ident in \
                        self._claim_lock_hold:
                    self._claim_lock_hold.remove(
                        ident)
                return
            except BaseException as exc:
                self._note_claim_lock_fault(exc)
                continue

    def _release_claim_lock_compat(self):
        # Drain this thread's holds of a
        # compatibility claim lock
        # (r68-5): the whole drain runs
        # under the ownership mutex, so
        # the witness proof, the probe,
        # and the hold record judge the
        # same lock state the releases
        # produced. The record clears
        # only on proof: a witness
        # proving the lock free, or the
        # lock held with no record of
        # this thread left (another
        # thread's hold, drained past).
        # Past the bound unproven, the
        # record stands so a later
        # acquisition adopts the hold.
        release = getattr(
            self._claim_lock, "release", None)
        ident = threading.get_ident()
        if not self._claim_mutex_acquire():
            return
        try:
            holders, pending, read = \
                self._claim_holders_locked()
            if read and ident not in holders \
                    and ident not in pending:
                if not self._claim_lock_held_locked():
                    return
            released = False
            for _ in range(16):
                try:
                    if release is not None:
                        release()
                    else:
                        self._claim_lock.__exit__(
                            None, None, None)
                except BaseException as exc:
                    self._note_claim_lock_fault(exc)
                # One proof sequence judges
                # every release outcome
                # (r68-5): the witness
                # verdict, the holder
                # record, and this thread's
                # balanced probe are read
                # in this same critical
                # section. A witness "free"
                # ends the drain; another
                # recorded holder with none
                # of this thread's left ends
                # it; a probe success with
                # a witness "unknown" (the
                # witness acquire faulted
                # on a lock this thread's
                # release had already
                # freed) ends it; a probe
                # success with a witness
                # "held" is this thread's
                # reentrant hold and the
                # drain releases the next.
                state = self._claim_witness_state()
                if state == "free":
                    released = True
                    break
                holders, pending, read = \
                    self._claim_holders_locked()
                if read and holders \
                        and ident not in holders:
                    released = True
                    break
                probe = self._claim_main_free_probe()
                if probe is True \
                        and state == "unknown":
                    released = True
                    break
                if read and ident not in holders \
                        and ident not in pending \
                        and probe is False:
                    # Held with no record
                    # of this thread's and
                    # the probe cannot
                    # enter: another
                    # thread's hold.
                    released = True
                    break
                continue
            if released:
                self._claim_record_remove_locked(
                    ident)
                self._claim_pending_remove_locked(
                    ident)
        finally:
            self._claim_mutex_release()

    def _release_claim_lock_bounded(self):
        # Release the claim lock past faults
        # in the release path itself
        # (r64-12): a finally whose first
        # statement faulted used to strand
        # the RLock with its hold record
        # standing, and every other thread
        # could only time out. The bounded
        # retry absorbs faults inside the
        # release; layered finallys at the
        # call sites absorb a fault at
        # this call's own boundary.
        for _ in range(8):
            try:
                self._release_claim_lock()
                return
            except BaseException as exc:
                self._note_claim_lock_fault(exc)

    def _rollback_claim_publication(self, exc):
        # Undo a plain-store cancellation that
        # raced a landing claim (r63-14): the
        # owner owns the terminal outcome, so
        # the duplicate's cancelled flag and
        # stored error must not stand.
        for _ in range(8):
            try:
                self._cancelled = False
                break
            except BaseException:
                continue
        for _ in range(8):
            try:
                if self._outcome.get("error") is exc:
                    del self._outcome["error"]
                break
            except BaseException:
                continue
        for _ in range(8):
            try:
                if self._outcome_error is exc:
                    self._outcome_error = None
                break
            except BaseException:
                continue

    def _publish_claim_failure(self, exc):
        # Publish a failed claim's terminal
        # outcome only while no owner holds
        # the claim (r63-14): a failed
        # duplicate used to set _cancelled
        # and signal done during the real
        # owner's fsync, and the harvest
        # spent its witness budget on the
        # fabricated error. Publication is
        # decided under the claim lock when
        # reachable; the plain-store fallback
        # re-checks the claim after every
        # store and rolls back if an owner
        # landed meanwhile (the owner's own
        # claim section re-checks
        # _cancelled, so exactly one side
        # publishes).
        # The release finally is armed before
        # the acquisition runs (r64-12): an
        # interrupt at the first test after a
        # landed acquire used to escape with
        # the RLock held and its record
        # standing, and every other thread
        # could only time out.
        acquired = False
        try:
            try:
                acquired = \
                    self._acquire_claim_lock_bounded()
            except BaseException:
                acquired = self._claim_lock_held()
            if acquired:
                publish = False
                try:
                    if not self._claimed:
                        self._cancelled = True
                        publish = True
                except BaseException:
                    publish = None
                if publish:
                    self._store_outcome(exc)
                    self._signal_done()
                    self._set_terminal_flags()
                    return
                if publish is False:
                    return
            if self._claimed:
                return
            self._cancelled = True
            if self._claimed:
                self._rollback_claim_publication(
                    exc)
                return
            self._store_outcome(exc)
            if self._claimed:
                self._rollback_claim_publication(
                    exc)
                return
            self._signal_done()
            self._set_terminal_flags()
        finally:
            for _ in range(8):
                try:
                    if acquired or self._claim_lock_held():
                        self._release_claim_lock_bounded()
                    break
                except BaseException:
                    continue

    def _fail_claim(self, exc):
        # Fail a claim that cannot land closed:
        # publish the failure through
        # _publish_claim_failure, which defers
        # to a landed owner and releases the
        # claim lock on every path (r63-11:
        # the old acquired path returned on a
        # seen claim without releasing).
        self._publish_claim_failure(exc)

    def _stamp_terminal_bounded(
            self, claim_token, claim_error,
            owner_hint=False):
        # Stamp the terminal outcome from the
        # claim token (r62-13, r63-13/14):
        # ownership is re-derived bounded from
        # the token, and each terminal call is
        # itself bounded, so no single fault
        # between the claim and the flags can
        # strand the outcome. A claim-error
        # fallback publishes only while no
        # owner holds the claim — a failed
        # duplicate must never signal done
        # during the real owner's run.
        is_owner = owner_hint
        for _ in range(8):
            try:
                is_owner = self._claimed \
                    is claim_token
                break
            except BaseException:
                continue
        cancelled = False
        for _ in range(8):
            try:
                cancelled = bool(self._cancelled)
                break
            except BaseException:
                continue
        if is_owner:
            for _ in range(8):
                try:
                    self._signal_done()
                    break
                except BaseException:
                    continue
            for _ in range(8):
                try:
                    self._set_terminal_flags(
                        owner=True)
                    break
                except BaseException:
                    continue
        elif cancelled:
            for _ in range(8):
                try:
                    self._signal_done()
                    break
                except BaseException:
                    continue
            for _ in range(8):
                try:
                    self._set_terminal_flags()
                    break
                except BaseException:
                    continue
        elif claim_error is not None:
            # The claim-error dispatch faulted
            # before _fail_claim could cancel:
            # publish here, bounded and
            # owner-deferring, so the attempt
            # still reaches a terminal outcome
            # instead of a published token with
            # no responsible bootstrap.
            for _ in range(8):
                try:
                    self._publish_claim_failure(
                        claim_error)
                    break
                except BaseException:
                    continue

    def _bootstrap_entry(self):
        # Thread entry (r63-13): the bootstrap
        # body's own finally stamps the
        # terminal outcome, but an interrupt
        # at that finally's first statement
        # aborts the finally itself. This
        # wrapper is the backstop: any escape
        # from the body — including a faulted
        # finally — stamps the terminal
        # outcome from the recorded claim
        # token before the thread dies, so a
        # published token never lacks
        # owner-terminal flags.
        # The claim token is this bootstrap's
        # own local (r64-15): it used to live
        # in a shared field a duplicate
        # bootstrap overwrote, so this
        # wrapper's finally could stamp the
        # real owner's token terminal while
        # the owner still ran its target.
        claim_token = object()
        try:
            self._bootstrap(claim_token)
        finally:
            # The stamp and the claim-lock
            # release retry as one unit
            # (r64-12/15): a fault at this
            # finally's first statement
            # used to skip both, stranding
            # the lock behind a published
            # token. The token is this
            # bootstrap's own local, so a
            # duplicate can never stamp
            # the real owner's token.
            for _ in range(8):
                try:
                    self._stamp_terminal_bounded(
                        claim_token,
                        OSError(
                            errno.EIO,
                            "bootstrap exited "
                            "without a terminal "
                            "outcome; failing "
                            "closed"))
                    break
                except BaseException:
                    continue
            if self._claim_lock_held():
                self._release_claim_lock_bounded()

    def _bootstrap(self, claim_token=None):
        # The claim decision retries until it
        # lands (r46-1, r47-1): an interrupt at
        # the lock entry or at the marker set
        # must not exit the wrapper with no
        # claim taken and no terminal outcome.
        # Claim publication is a single store
        # of this bootstrap's token (r61-20):
        # ownership is derived from the
        # token's identity after every fault.
        # The whole claim loop and dispatch run
        # inside one try whose finally stamps
        # the terminal outcome from the token
        # (r63-13): the claim loop used to exit
        # through a break into a second try, so
        # an interrupt at the break, at the
        # post-loop try boundary, or at the
        # finally's first assignment escaped
        # with the token published and no
        # terminal flags.
        owner = False
        claim_error = None
        oserror_failures = 0
        interrupt_failures = 0
        if claim_token is None:
            claim_token = object()
        try:
            while True:
                try:
                    # Bounded acquisition with
                    # the hold record (r62-11),
                    # released by a finally armed
                    # before the acquisition runs
                    # (r63-11): an interrupt after
                    # the timed acquire returned
                    # but before the release guard
                    # started used to break out on
                    # a seen claim without
                    # releasing, stranding the
                    # RLock.
                    acquired = False
                    try:
                        acquired = \
                            self._acquire_claim_lock_bounded()
                        if not acquired:
                            raise OSError(
                                errno.EAGAIN,
                                "claim lock unavailable; "
                                "failing claim closed")
                        if not self._cancelled \
                                and not self._claimed:
                            self._claimed = claim_token
                        owner = self._claimed \
                            is claim_token
                        if owner \
                                and self._cancelled:
                            # A plain-store
                            # cancellation landed
                            # mid-claim (r50-1):
                            # un-claim and take
                            # the cancelled exit.
                            self._claimed = False
                            owner = False
                        if owner:
                            self._launched_marker.set()
                    finally:
                        for _ in range(8):
                            try:
                                if acquired \
                                        or self._claim_lock_held():
                                    self._release_claim_lock_bounded()
                                break
                            except BaseException:
                                continue
                    break
                except OSError as exc:
                    owner = self._claimed \
                        is claim_token
                    if owner:
                        claim_error = exc
                        break
                    if self._claimed \
                            or self._cancelled:
                        break
                    oserror_failures += 1
                    if oserror_failures >= 3:
                        claim_error = exc
                        break
                except BaseException:
                    owner = self._claimed \
                        is claim_token
                    if owner:
                        interrupt_failures += 1
                        if interrupt_failures >= 8:
                            claim_error = OSError(
                                errno.EIO,
                                "bootstrap marker "
                                "repeatedly "
                                "interrupted; "
                                "failing closed")
                            break
                        continue
                    if self._claimed \
                            or self._cancelled:
                        break
                    interrupt_failures += 1
                    if interrupt_failures >= 8:
                        claim_error = OSError(
                            errno.EIO,
                            "bootstrap claim "
                            "repeatedly "
                            "interrupted; "
                            "failing closed")
                        break
            owner = self._claimed is claim_token
            if claim_error is not None:
                if owner:
                    self._store_outcome(claim_error)
                else:
                    self._fail_claim(claim_error)
                return
            try:
                if owner:
                    self._target()
            except BaseException as exc:
                if owner:
                    self._store_outcome(exc)
            if owner \
                    and self._claim_lock_fault \
                    is not None:
                # A claim-lock acquisition fault
                # the bounded acquire retried
                # past (r63-12): the target ran,
                # but the interrupt must not
                # vanish from an otherwise clean
                # fsync. Recording it as the
                # outcome (first error wins, so
                # a target error stands) makes
                # the harvest classify the
                # attempt as interrupted instead
                # of publishing clean evidence.
                self._store_outcome(
                    self._claim_lock_fault)
        finally:
            try:
                self._stamp_terminal_bounded(
                    claim_token, claim_error,
                    owner_hint=owner)
            except BaseException:
                self._stamp_terminal_bounded(
                    claim_token, claim_error,
                    owner_hint=owner)

    def _refuse(self, entry_state):
        # Resolve a native-launch RuntimeError. A
        # claimed target means a thread exists and
        # will set done: the launch stands. Otherwise
        # cancel the claim and record the refusal in
        # the single state field; an interrupt between
        # the two stores leaves ``launching`` with the
        # claim already cancelled, which the next
        # start() re-drive resolves to ``refused``
        # without another native call. The lock
        # acquisition is bounded (r62-12): a
        # bootstrap paused inside its claim section
        # holds the lock, and a blocking acquire here
        # stranded the harvest's re-drive past every
        # cycle bound — the cycle counter cannot
        # advance while start() blocks. An
        # unavailable lock leaves the launch
        # ambiguous (``launching``) for the next
        # re-drive instead of cancelling a claim it
        # cannot atomically cancel; the harvest's
        # total bound still settles fail-closed.
        # Release finally armed before the
        # acquisition (r64-12), as in
        # _publish_claim_failure.
        acquired = False
        try:
            try:
                acquired = \
                    self._acquire_claim_lock_bounded()
            except BaseException:
                acquired = self._claim_lock_held()
            if not acquired:
                if self._claimed:
                    self._state = "launched"
                    return self._state
                return "launching"
            if self._claimed:
                self._state = "launched"
                return self._state
            self._cancelled = True
            self._state = "refused"
        finally:
            for _ in range(8):
                try:
                    if acquired or self._claim_lock_held():
                        self._release_claim_lock_bounded()
                    break
                except BaseException:
                    continue
        raise RuntimeError("can't start new thread")

    def start(self):
        if self._state in ("launched", "refused"):
            return self._state
        if self._claimed:
            self._state = "launched"
            return self._state
        if self._cancelled:
            self._state = "refused"
            return self._state
        entry_state = self._state
        self._state = "launching"
        try:
            ident = _thread.start_new_thread(
                self._bootstrap_entry, ())
        except RuntimeError:
            if entry_state == "launching" \
                    and not self._claimed \
                    and not self._cancelled:
                # A prior attempt ended ambiguously: a
                # bootstrap may still be pending. Give
                # it the grace window to claim before
                # the refusal cancels the claim. The
                # window is spent once (r62-12):
                # re-waiting it on every harvest
                # re-drive would stretch the cycle
                # bound by the grace length per
                # cycle, and a marker arriving after
                # the window is still honored — the
                # refusal re-checks the claim under
                # the lock before cancelling.
                if not self._grace_waited:
                    self._grace_waited = True
                    if self._launched_marker.wait(
                            self._MARKER_GRACE_SECONDS):
                        self._state = "launched"
                        return self._state
            try:
                return self._refuse(entry_state)
            finally:
                # Backstop for a fault at the
                # refusal's own release finally
                # (r64-12): release only a
                # hold this thread provably
                # owns, so it can only free a
                # hold the refusal stranded,
                # never another thread's.
                if self._claim_lock_held():
                    self._release_claim_lock_bounded()
        self._ident = ident
        self._state = "launched"
        return self._state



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
        self._pending_lease = None
        self._reap_pending = set()
        # The attribute channel for reap
        # registration (r68-1): a plain
        # attribute store the drain also
        # consults, so a registration
        # whose set add exhausts still
        # leaves the lease findable.
        self._reap_last_lease = None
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
        # Which records the last load could not read ("init",
        # "quarantine", "commit", "state"). Claim-path
        # persistence must never rewrite an unreadable record:
        # its hidden generation is invisible to the scan, and
        # overwriting it at the scanned generation would erase
        # that generation and let a later reset reuse it.
        self._unreadable_records = frozenset()
        # Identity of the directory the last load's reads
        # provably came from (sampled before and after the
        # reads and required to agree). Persistence binds its
        # mutations to this identity: a directory replaced
        # between the inspection reads and the mutation pin
        # must fail closed instead of landing the inspected
        # decision in a directory that was never inspected.
        self._inspected_dir_identity = None
        self._state, self._detail = self._initialize_or_load()
        if self._state in _INTERRUPTED_STATES:
            # Distinguish a live rival mid-lease from a holder that died or
            # was hard-killed: only quarantine when the host lock is free.
            # A timeout or crash cannot prove the world was restored. The
            # pre-lock read above may be stale — a rival may have finished
            # a verified cleanup and released the lock between that read
            # and this acquisition — so the state is re-read under the
            # flock and recovery acts only on what the re-read shows.
            # One guard covers acquisition through release: the
            # token box receives the token inside acquire()
            # before it returns, and the finally releases
            # whichever token the hold produced — bound local
            # or box — so an interrupt at any single boundary
            # (acquire's return, the handoff into the recovery
            # body, the re-read) frees the flock instead of
            # stranding it behind a failed construction.
            token_box = {}
            _HostLock._token_box_local.box = token_box
            token = None
            try:
                try:
                    token = self._lock.acquire()
                except LeaseUnavailable:
                    self._detail = "a cooperating lease is in progress on this host"
                else:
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
                _HostLock._token_box_local.box = None
                held_token = token if token is not None \
                    else _box_token(token_box)
                if held_token is not None:
                    self._release_lock(held_token)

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
        # One guard covers acquisition through release: the token
        # box receives the token inside acquire() before it
        # returns, and the finally releases whichever token the
        # hold produced — bound local or box — so an interrupt
        # at any single boundary (acquire's return, the handoff
        # into the initialization body, a marker write) frees
        # the flock instead of stranding it.
        token_box = {}
        _HostLock._token_box_local.box = token_box
        token = None
        try:
            try:
                token = self._lock.acquire()
            except SupervisorError:
                # A rival is initializing or holding a lease; report the
                # persisted truth (fail-closed until initialization lands).
                return self._load_state()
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
            _HostLock._token_box_local.box = None
            held_token = token if token is not None \
                else _box_token(token_box)
            if held_token is not None:
                self._release_lock(held_token)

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

    @classmethod
    def _read_record_text(cls, path, dir_fd=None):
        """Read one durable record's text without ever blocking.

        The record name is opened nonblocking and without
        following symlinks, and the descriptor must name a
        regular file: a FIFO planted at the record name would
        block a plain open forever (wedging the load instead
        of failing closed), a symlink would read some other
        file's bytes as the record, and a device such as
        /dev/zero would read without bound. Non-regular
        content raises _RecordNotRegular (classified corrupt
        by the readers); a regular file larger than any
        legitimate record is corrupt the same way. Genuine
        read errors (EIO) propagate as OSError so the readers
        classify them unreadable, and a missing record
        propagates FileNotFoundError. The descriptor pins the
        inode it opened, so the bytes read are one file's
        content even when the name is replaced mid-read.
        With ``dir_fd`` the record is opened relative to
        that pinned directory descriptor instead of by
        pathname: a confirmation read paired with a
        confirming fsync must describe the directory the
        fsync syncs, and a pathname read could reach a
        replacement that took the path between the pin
        and the read.
        """
        import stat as stat_module
        try:
            if dir_fd is not None:
                fd = os.open(path.name,
                             os.O_RDONLY | os.O_NONBLOCK
                             | os.O_NOFOLLOW, dir_fd=dir_fd)
            else:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK
                             | os.O_NOFOLLOW)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise _RecordNotRegular(
                    f"record path is a symlink: {path}") from exc
            raise
        try:
            if not stat_module.S_ISREG(os.fstat(fd).st_mode):
                raise _RecordNotRegular(
                    f"record path is not a regular file: {path}")
            chunks = []
            total = 0
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > _RECORD_MAX_BYTES:
                    raise _RecordNotRegular(
                        f"record exceeds {_RECORD_MAX_BYTES} bytes: "
                        f"{path}")
                chunks.append(chunk)
            return b"".join(chunks).decode("utf-8")
        finally:
            try:
                os.close(fd)
            except BaseException:
                pass

    def _read_init_marker(self, dir_fd=None):
        """Return (status, generation, attempt) for the init marker.

        Status is "absent", "ok", "corrupt" (content unreadable as
        a record), or "unreadable" (a transient read error such as
        EIO: the record may exist with a generation the scan cannot
        see, so reset must refuse rather than guess). A corrupt
        but JSON-parseable record still returns its parseable
        generation for the scan.
        """
        try:
            raw = json.loads(
                type(self)._read_record_text(
                    self._init_marker_path, dir_fd=dir_fd))
        except FileNotFoundError:
            return "absent", None, None
        except _RecordNotRegular:
            return "corrupt", None, None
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

    def _read_quarantine_marker(self, dir_fd=None):
        """Return (status, detail, generation) for the quarantine marker."""
        try:
            raw = json.loads(type(self)._read_record_text(
                self._quarantine_marker_path, dir_fd=dir_fd))
        except FileNotFoundError:
            return "absent", None, None
        except _RecordNotRegular:
            return "corrupt", None, None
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

    def _read_commit_record(self, dir_fd=None):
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
            raw = json.loads(type(self)._read_record_text(
                self._commit_record_path, dir_fd=dir_fd))
        except FileNotFoundError:
            return "absent", None, None, False
        except _RecordNotRegular:
            return "corrupt", None, None, False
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

    def _read_state_record(self, dir_fd=None):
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
            raw = json.loads(
                type(self)._read_record_text(
                    self._state_path, dir_fd=dir_fd))
        except FileNotFoundError:
            return "absent", None, None, None
        except _RecordNotRegular:
            return "corrupt", None, None, None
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

    def _load_state(self, dir_fd=None):
        # The record directory's identity is sampled before
        # and after the reads: the decision this load feeds
        # may only mutate the directory the reads came from
        # (see _inspected_dir_identity). A directory replaced
        # mid-load mixes two directories' records into one
        # scan, so the load fails closed as quarantined; an
        # unproven identity leaves the load unbound, and the
        # grant path refuses to lease on it. With ``dir_fd``
        # the reads are descriptor-relative under a pinned
        # directory (see _read_record_text): every record
        # comes from that one directory, the inspected
        # identity is the pin's, and a record path that no
        # longer names the pinned directory fails closed
        # the same way — the scan describes a directory
        # replay does not follow.
        if dir_fd is not None:
            identity_before = type(self)._dir_identity(
                dir_fd, self._state_path.parent)
        else:
            identity_before = self._current_record_dir_identity()
        init_status, init_generation, init_attempt = \
            self._read_init_marker(dir_fd=dir_fd)
        quarantine_status, quarantine_detail, marker_generation = \
            self._read_quarantine_marker(dir_fd=dir_fd)
        commit_status, commit_generation, commit_attempt, commit_sealed = \
            self._read_commit_record(dir_fd=dir_fd)
        state_status, raw, state_generation, state_attempt = \
            self._read_state_record(dir_fd=dir_fd)
        statuses = (init_status, quarantine_status, commit_status,
                    state_status)
        self._unreadable_records = frozenset(
            name for name, status in zip(
                ("init", "quarantine", "commit", "state"), statuses)
            if status == "unreadable")
        self._records_unreadable = bool(self._unreadable_records)
        generations = [generation for generation in
                       (init_generation, marker_generation, commit_generation,
                        state_generation)
                       if generation is not None]
        self._max_generation = max(generations) if generations else 0
        identity_after = self._current_record_dir_identity()
        replaced_during_load = False
        if dir_fd is not None:
            # The reads came from the pinned directory;
            # they describe the directory replay follows
            # only while the path still names it.
            if type(self)._identity_proven(identity_before):
                self._inspected_dir_identity = identity_before
                replaced_during_load = \
                    identity_after != identity_before
            else:
                self._inspected_dir_identity = None
        elif type(self)._identity_proven(identity_before) \
                and type(self)._identity_proven(identity_after):
            self._inspected_dir_identity = identity_after
            replaced_during_load = identity_before != identity_after
        else:
            self._inspected_dir_identity = None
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
        if replaced_during_load:
            # The four reads straddle a directory
            # replacement, so the scan above mixes two
            # directories' records: no decision may rest on
            # it. The inspected identity names the directory
            # now at the path, so a quarantine persistence
            # that follows still lands its denial where
            # replay follows. The load is unreadable,
            # not readable denial: its quarantined
            # result describes no single directory, so
            # a caller crediting it as verified denial
            # (and fsyncing the pinned directory on
            # that credit) could record durable denial
            # over a directory holding a sealed grant.
            # Marking it unreadable routes every
            # consumer to its retry/fail-closed path.
            self._records_unreadable = True
            self._unreadable_records = frozenset(
                set(self._unreadable_records)
                | {"replaced"})
            return "quarantined", \
                "record directory replaced during load; failing closed"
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

    @classmethod
    def _fsync_dir(cls, parent):
        # A directory fsync failure means the rename/unlink it was meant
        # to make durable may not survive a crash. Propagate it: the
        # persistence step must fail closed, never report durable.
        #
        # An active durability box records completion here, at
        # the fsync itself: ``durable`` is set on the fsync's
        # own line, immediately after os.fsync returns, so it
        # is true exactly when the fsync completed. An
        # interrupt delivered before the fsync runs (at the
        # call boundary, or on the fsync line) leaves it
        # false; an interrupt at or after completion — at this
        # call's return boundary, in the close, in the caller
        # before it can record the outcome — finds it true.
        # Callers therefore never infer durability from the
        # kind of exception a sync raised: an uncompleted sync
        # is not durable, whatever interrupted it.
        box = cls._active_durability_box() or {}
        sink = cls._active_ambiguity_sink()
        # Share a denial fsync's box into the decision's
        # outcome before the fsync runs, exactly like the
        # grant fsync box: ``durable`` is recorded into
        # the box on the fsync's own line, so the
        # completion fact lives in shared state the
        # moment it is established, independent of the
        # helper return and the caller's merge that an
        # interrupt can preempt. A grant fsync's box is
        # never shared this way: it is already recorded
        # as the grant box, and its completion proves
        # the opposite durable state.
        if sink is not None \
                and sink.get("grant_fsync_box") is not box \
                and (getattr(cls._mutation_side_local,
                             "side", None) == "denial"
                     or box.get("denial_confirmed_visible")
                     or cls._box_landed(box)):
            # Boxes accumulate append-only: a later
            # fsync's box must never replace an earlier
            # box that alone carries a completed denial
            # fsync's proof (its recording preempted).
            # Replacing it would erase the only surviving
            # proof before this fsync even runs, and a
            # failed sync afterwards could then commit
            # over denial replay still follows.
            # _denial_fsync_proven scans every box.
            boxes = sink.setdefault("denial_fsync_boxes", [])
            previous = sink.get("denial_fsync_box") or {}
            if previous and all(
                    existing is not previous
                    for existing in boxes):
                boxes.append(previous)
            if all(existing is not box for existing in boxes):
                boxes.append(box)
            sink["denial_fsync_box"] = box
        # Every local the cleanup helpers read is
        # initialized here, before the first fallible
        # setup step, and every helper is defined
        # below before the stage machine runs: a
        # setup failure can therefore never reach
        # cleanup through an unbound helper or local
        # (r44-10). The sync then runs as an explicit
        # stage machine — setup, attempts, settling,
        # closing — inside one iterative loop: an
        # interrupt at any stage or substate entry
        # re-enters the same loop and the same
        # substate, so finite interrupts cannot
        # exhaust a fixed stack of harvest layers
        # (r44-4) and publication never recurses
        # (r44-7). Outcomes are recorded before any
        # resolved/settled flag is set (r44-5), and
        # the phase settles in the harvest the moment
        # an attempt's outcome is classified, before
        # the inline recorder runs (r44-6).
        dir_fd = None
        pinned_fd = None
        dir_identity = (
            "unknown", os.path.realpath(str(parent)))
        box["fsync_dir_path"] = dir_identity[1]
        durable_ids = box.get("durable_identities")
        if durable_ids is None:
            durable_ids = set()
            if box.get("durable") and box.get(
                    "fsync_dir_identity") is not None:
                durable_ids.add(box["fsync_dir_identity"])
            box["durable_identities"] = durable_ids
        unknown_ids = box.get("unknown_identities")
        if unknown_ids is None:
            unknown_ids = set()
            if box.get("unknown") and box.get(
                    "fsync_dir_identity") is not None:
                unknown_ids.add(box["fsync_dir_identity"])
            box["unknown_identities"] = unknown_ids
        completed_this_call = False
        # The mutation and grant-event sequences a
        # completed fsync of this call covers, bound
        # at each attempt's start (below), before its
        # syscall runs: sampling them after the
        # syscall returns would stamp a landing
        # recorded in between as covered by a sync
        # that persisted the pre-landing state.
        completion_seq = None
        completion_grant_seq = 0
        completion_event = 0
        # The highest mutation sequence an
        # interrupted attempt of this call may have
        # persisted, and the ordering of unbounded
        # ambiguity against completions (see
        # _publish_minimal).
        ambiguous_seq = None
        ambiguous_unbounded = False
        unbounded_marker_event = 0
        unbounded_after_attempt = 0
        attempt_seq, attempt_grant_seq = None, 0
        attempt_event = 0
        interrupt = None
        saw_interrupt = False
        pending_oserror = None
        # Completions proven by this call, stamped by
        # the fsync worker the moment its os.fsync
        # returns, so a main-thread interrupt
        # delivered anywhere after the syscall
        # returns finds the start-bound proof already
        # recorded and can never discard it.
        completion_holder = []
        # Phase: "attempts" while a worker syscall
        # may be in flight or an attempt's outcome is
        # ambiguous; "settled" once the harvest has
        # classified a clean outcome (proof or plain
        # failure). Only attempt-phase interrupts
        # classify ambiguity; settled-phase
        # interrupts are propagation-only.
        phase = "attempts"
        recorder_recorded = False
        recorder_failures = 0
        recorder_token = object()
        publish_done = False
        settling_failures = 0
        closing_failures = 0
        redrive_failures = 0
        redrive_key = None
        outstanding = []
        current_entry = None
        current_entry_attempt = -1
        stage = "setup"
        attempt_index = 0
        attempt_phase = "bind"
        bound_attempt = -1
        setup_snapshot = None
        # Setup-open reclaim state (r55-1): the target
        # directory identity sampled with the snapshot,
        # whether the setup open may have created a
        # descriptor whose registration an interrupt
        # preempted, and a slot recording the opened
        # descriptor before the setup stage assigns it,
        # so an interrupt at the assignment still leaves
        # the owned number known to the closing step.
        setup_target_identity = None
        setup_may_have_leaked = False
        setup_fd_slot = []
        setup_close_receipts = {}
        dir_close_receipt = {}
        dir_fd_closed = False
        unknown_identity_tuple = (
            "unknown", box["fsync_dir_path"])

        def _alloc_event():
            # Allocate a fresh fsync event past every event
            # stamped so far. The counter stamp is this
            # call family's own key, read back by direct
            # indexing so a preempted sample cannot strand
            # the allocation; nested syncs allocate from
            # the same counter, keeping events monotonic.
            try:
                counter = box["fsync_event_counter"]
            except KeyError:
                counter = 0
            counter += 1
            box["fsync_event_counter"] = counter
            return counter

        def _record_unbounded_marker():
            # Stamp unbounded ambiguity with a fresh event
            # past every completion stamped so far: the
            # recorder keeps the classification pending
            # beside a proof exactly when this marker
            # postdates that proof's completing attempt
            # (see _record_denial_fsync_completion).
            nonlocal unbounded_marker_event
            marker_event = _alloc_event()
            unbounded_marker_event = max(
                unbounded_marker_event, marker_event)
            try:
                events = box["ambiguous_unbounded_events"]
            except KeyError:
                events = {}
            events[dir_identity] = marker_event
            box["ambiguous_unbounded_events"] = events

        def _note_propagation_interrupt(exc):
            # Record an interrupt for propagation only: it
            # arrived after every attempt's outcome was
            # known, so it classifies nothing. The first
            # recorded exception keeps winning propagation,
            # exactly as attempt noting preserves it.
            nonlocal interrupt
            if interrupt is None:
                interrupt = exc

        def _merge_completion_stamp():
            # Merge this completion's sequence and event
            # stamps into the box stamps, preserving any
            # higher stamp a nested sync recorded. The
            # stamp keys are this call family's own,
            # read back by direct indexing and merged by
            # max, so re-running the merge after an
            # interrupt is idempotent.
            try:
                seqs = box["durable_mutation_seqs"]
            except KeyError:
                seqs = {}
            seqs[dir_identity] = max(
                seqs.get(dir_identity, 0), completion_seq)
            box["durable_mutation_seqs"] = seqs
            try:
                events = box["durable_attempt_events"]
            except KeyError:
                events = {}
            events[dir_identity] = max(
                events.get(dir_identity, 0), completion_event)
            box["durable_attempt_events"] = events

        def _publish_minimal():
            # Publish the minimal evidence — proof flags
            # or ambiguity flags — through direct
            # assignments and stamp merges only: no
            # sampled reads precede the flags, so an
            # interrupt delivered inside publication
            # cannot strand the evidence in locals. This
            # runs incrementally: when an attempt
            # interrupt is noted, when a worker harvest
            # completes, and again in the settled
            # publication step. It is idempotent and
            # recomputes the retain decision from the
            # current locals on every run. The completion
            # recorder (the full publication) runs after
            # it and refines the sink's recorded proof;
            # the box proof stamped here already proves
            # denial through the box scan when the
            # recorder itself is preempted.
            nonlocal completion_seq, completion_grant_seq
            nonlocal completion_event
            if completion_holder:
                # The stamp is the widest-coverage
                # completion, not the latest appended
                # (r51-2): an abandoned owner's late
                # completion appends after the retry's,
                # and selecting by append order would
                # re-date the proof to the older
                # attempt's sequence and event —
                # retaining ambiguity the retry's
                # completion already settles (its
                # attempt started after the older
                # ambiguity arose and bound its
                # coverage past it). Coverage order
                # is sequence, then event: both are
                # bound at attempt start and grow
                # with attempt order, so the maximum
                # is the completing attempt whose
                # fsync covers the most.
                completion_seq, completion_grant_seq, \
                    completion_event = max(
                        completion_holder,
                        key=lambda stamp: (
                            stamp[0], stamp[2]))[:3]
                # The completed sync settles only the
                # ambiguity it covers: an interrupted
                # attempt that may have persisted a
                # landing past the covered sequence keeps
                # this directory's ambiguity in both the
                # box and the shared sink. Unbounded
                # ambiguity stands against this completion
                # only when it arose after the completing
                # attempt started: its marker postdates
                # the completion's attempt event, or its
                # marker recording was preempted in an
                # attempt no earlier than the completing
                # one. A completing attempt that started
                # after the marker arose bound its
                # coverage past every landing the
                # ambiguous attempt may have persisted, so
                # its completion settles the older
                # ambiguity without re-dating the marker.
                unbounded_stands = ambiguous_unbounded and (
                    unbounded_marker_event > completion_event
                    or unbounded_after_attempt
                    >= completion_event)
                retain_ambiguity = unbounded_stands or (
                    ambiguous_seq is not None
                    and ambiguous_seq > completion_seq)
                durable_ids.add(dir_identity)
                box["durable"] = True
                box["fsync_dir_identity"] = dir_identity
                box["durable_identities"] = durable_ids
                if sink is not None:
                    box["grant_event_seq_at_completion"] = \
                        completion_grant_seq
                if retain_ambiguity:
                    unknown_ids.add(dir_identity)
                    box["unknown"] = True
                    box["unknown_identities"] = unknown_ids
                    if sink is not None:
                        sink.setdefault(
                            "denial_unknown_dirs",
                            set()).add(dir_identity)
                        sink["denial_unknown"] = True
                        # The recording below resolves only
                        # the covered sequence; the newer
                        # attempt's classification stays
                        # pending beside its ambiguity. The
                        # pending flag is recorded before
                        # the recorder runs — and the
                        # recorder preserves it whenever a
                        # landing or ambiguity beyond the
                        # covered sequence stands — so an
                        # interrupt at the recorder's return
                        # cannot leave the older completion
                        # closing the newer classification.
                        sink["denial_classification_pending"] \
                            = True
                    if unbounded_stands:
                        # Re-stamp the unbounded marker past
                        # this proof in case its recording
                        # in the attempt handler was itself
                        # preempted. A marker this completion
                        # settles is never re-stamped.
                        try:
                            _record_unbounded_marker()
                        except BaseException:
                            pass
                else:
                    unknown_ids.discard(dir_identity)
                    box["unknown"] = False
                    box["unknown_identities"] = unknown_ids
                    if sink is not None:
                        unknown_dirs = sink.setdefault(
                            "denial_unknown_dirs", set())
                        if dir_identity[0] != "unknown":
                            unknown_dirs.discard(dir_identity)
                            unknown_dirs.discard(
                                unknown_identity_tuple)
                        sink["denial_unknown"] = bool(
                            unknown_dirs)
                _merge_completion_stamp()
            elif saw_interrupt:
                # Ambiguity is sticky across the whole
                # retry sequence, classified by every
                # attempt, never by the first exception
                # alone: an interrupt anywhere in the
                # sequence may have landed after a
                # completed fsync, so completion is
                # unproven until a confirming fsync
                # completes. Record the ambiguity so
                # outcome decisions fail closed instead
                # of treating the sync as proven
                # non-completion. Only a completed fsync
                # (above) clears it. The shared ambiguity
                # sink records it at noting time, so an
                # interrupt delivered at any later
                # classification or return boundary
                # cannot lose it.
                unknown_ids.add(dir_identity)
                box["unknown"] = True
                box["unknown_identities"] = unknown_ids
                if sink is not None:
                    sink.setdefault(
                        "denial_unknown_dirs",
                        set()).add(dir_identity)
                    sink["denial_unknown"] = True

        def _note_attempt_interrupt(exc):
            nonlocal interrupt, saw_interrupt
            nonlocal ambiguous_seq
            nonlocal ambiguous_unbounded
            nonlocal unbounded_after_attempt
            if phase == "settled":
                _note_propagation_interrupt(exc)
                return
            if interrupt is None:
                interrupt = exc
            if isinstance(exc, OSError):
                return
            saw_interrupt = True
            # This attempt may have persisted every
            # landing recorded up to the interrupt — its
            # syscall may have completed before the
            # interrupt landed — so its ambiguity
            # reaches the sequence now recorded, not
            # only the sequence bound at its start. A
            # sequence that cannot even be sampled
            # leaves the reach unbounded: the ambiguity
            # stands against every completion this call
            # publishes, however the current sequence
            # compares to the covered one.
            try:
                current_seq = box.get("mutation_seq", 0)
            except BaseException:
                current_seq = None
            if current_seq is None:
                ambiguous_unbounded = True
                unbounded_after_attempt = max(
                    unbounded_after_attempt, attempt_event)
                try:
                    _record_unbounded_marker()
                except BaseException:
                    pass
                current_seq = attempt_seq \
                    if attempt_seq is not None else 0
            ambiguous_seq = max(
                ambiguous_seq
                if ambiguous_seq is not None else -1,
                attempt_seq if attempt_seq is not None else 0,
                current_seq)
            # Stamp the ambiguity into shared state at
            # noting time: the minimal evidence stands
            # even if every later publication layer is
            # itself interrupted.
            try:
                _publish_minimal()
            except BaseException:
                pass

        def _record_entry_error(entry, exc):
            # Record an attempt error from the main
            # thread with the same bounded discipline
            # as the worker's outcome store (r48-3):
            # the shared outcome dict is tried first,
            # and a persistent fault in it falls back
            # to the entry's plain field, which every
            # outcome reader consults through
            # _entry_error. An unguarded assignment
            # here would escape to the stage handler
            # and re-enter the same substate forever
            # under a persistent store fault.
            outcome = entry["outcome"]
            failures = 0
            while True:
                try:
                    outcome.setdefault("error", exc)
                    return
                except OSError:
                    try:
                        if "error" not in outcome:
                            outcome["error"] = exc
                        return
                    except BaseException:
                        break
                except BaseException:
                    failures += 1
                    if failures >= 8:
                        break
            if entry.get("outcome_error") is None:
                entry["outcome_error"] = exc

        def _entry_error(entry):
            # Resolve an attempt's recorded error
            # from every record a bounded store may
            # have landed in: the shared outcome
            # dict, the worker's plain-attribute
            # fallback, and the entry's plain field.
            # The dict read retries past finite
            # interrupts; a persistent read fault
            # with no fallback record fails the
            # attempt closed as a synthetic OSError
            # instead of spinning its readers
            # (r48-3).
            outcome = entry["outcome"]
            failures = 0
            error = None
            while True:
                try:
                    error = outcome.get("error")
                    break
                except BaseException:
                    failures += 1
                    if failures >= 8:
                        break
            if error is not None:
                return error
            worker = entry.get("worker")
            if worker is not None \
                    and worker._outcome_error is not None:
                return worker._outcome_error
            if entry.get("outcome_error") is not None:
                return entry["outcome_error"]
            if failures >= 8:
                return OSError(
                    errno.EIO,
                    "fsync outcome unreadable; "
                    "failing closed")
            return None

        def _open_fd_set_ex():
            # Snapshot the open descriptors, verified
            # still open after the listing returns:
            # the listing's own transient descriptor
            # appears in its output but is closed by
            # the time it returns, and a duplicate
            # created next would reuse its number —
            # an unverified snapshot would then hide
            # exactly the duplicate adoption must
            # find. Returns (snapshot, complete):
            # a descriptor that closed since the
            # listing (EBADF) is legitimately
            # absent, but any other validation
            # fault makes the snapshot partial
            # (r62-6) — silently omitting a live
            # descriptor lets a later successful
            # validation present it as new, and
            # adoption can claim a pre-existing
            # open. A partial snapshot still
            # serves the direct dup path (which
            # needs no baseline), but adoption
            # requires completeness on both
            # sides. EINTR retries the validation
            # bounded.
            try:
                names = os.listdir("/proc/self/fd")
            except OSError:
                # A failed listing proves nothing
                # about which descriptors predate
                # the window (r61-16): returning
                # an empty set made every
                # descriptor look new, and
                # adoption could claim a
                # pre-existing independent open.
                # None marks the snapshot unknown;
                # callers fail closed on it.
                return None, False
            result = set()
            complete = True
            for name in names:
                try:
                    fd = int(name)
                except ValueError:
                    continue
                validated = False
                gone = False
                for _ in range(8):
                    try:
                        os.fstat(fd)
                        validated = True
                        break
                    except OSError as exc:
                        if exc.errno == errno.EBADF:
                            gone = True
                            break
                        if exc.errno == errno.EINTR:
                            continue
                        complete = False
                        break
                if validated:
                    result.add(fd)
                elif not gone:
                    # EINTR exhaustion (r63-7): eight
                    # interrupted validations prove
                    # nothing about this descriptor;
                    # omitting it from a supposedly
                    # complete snapshot presents a
                    # live pre-existing alias as new
                    # to the next scan. The snapshot
                    # is partial, never evidence.
                    complete = False
            return result, complete

        def _open_fd_set():
            snapshot, _complete = _open_fd_set_ex()
            return snapshot

        def _close_fd_quietly(fd):
            # Bounded (r47-4): a persistently
            # interrupted close leaks the descriptor
            # and returns with the interrupt noted,
            # instead of spinning its caller. The
            # retry is description-verified (r56-1,
            # strengthened r57-1): an interrupt
            # delivered after the close syscall
            # landed but before its success
            # registered would otherwise retry the
            # close against a descriptor number a
            # rival has already reused, closing the
            # rival's descriptor. Verification is
            # by kcmp against a guard duplicate —
            # the (device, inode, flags, offset)
            # tuple alone cannot tell two
            # independent opens of one directory
            # apart — with the tuple as fallback;
            # an unverifiable retry leaks instead
            # of closing blind.
            _landed, noted = \
                cls._close_descriptor_verified(fd)
            if noted is not None:
                _note_propagation_interrupt(noted)

        def _adopt_dup(entry):
            # Re-derive ownership of the worker
            # duplicate from its reserved slot
            # (r63-6): the slot number was
            # reserved by a placeholder and
            # recorded on the entry before dup2
            # replaced the placeholder
            # atomically, so a slot naming
            # dir_fd's description (and, when
            # stamped, its sentinel offset) is
            # this entry's duplicate by
            # construction. The snapshot scan
            # this replaces could only prove a
            # shared description, which a
            # foreign alias dup'ed after the
            # snapshot also has — it could
            # claim and close a foreign
            # descriptor. A slot still naming
            # the placeholder proves the dup2
            # never landed; a faulted probe is
            # inconclusive and claims nothing.
            slot = entry.get("dup_slot")
            if slot is None:
                return None
            slot_receipt = entry.get(
                "dup_slot_receipt")
            if slot_receipt is not None:
                # The receipt state reads
                # strict (r65-10):
                # exhausted landed reads
                # used to fall through to
                # the identity checks, and
                # a spent slot whose number
                # an ordinary dup of the
                # source reused adopted as
                # this entry's duplicate. An
                # unreadable state, or a
                # recorded arm with no
                # readable landing proof,
                # claims nothing.
                slot_state = cls._receipt_state(
                    slot_receipt)
                if slot_state is None:
                    return None
                if slot_state["landed"]:
                    # The slot close
                    # landed (r64-9): the
                    # number is free or a
                    # rival's, never this
                    # entry's duplicate.
                    return None
                if slot_state["started"] \
                        and slot_state[
                            "close_armed"] \
                        and not slot_state[
                            "not_landed_proven"]:
                    return None
            try:
                target = os.fstat(dir_fd)
                target_identity = (
                    target.st_dev, target.st_ino)
                target_flags = fcntl.fcntl(
                    dir_fd, fcntl.F_GETFL)
            except BaseException:
                return None
            try:
                stat = os.fstat(slot)
                if (stat.st_dev, stat.st_ino) \
                        != target_identity:
                    return None
                if fcntl.fcntl(
                        slot, fcntl.F_GETFL) \
                        != target_flags:
                    return None
                sentinel = entry.get("dup_sentinel")
                if sentinel is not None \
                        and os.lseek(
                            slot, 0, os.SEEK_CUR) \
                        != sentinel:
                    return None
            except BaseException:
                return None
            return slot

        def _adopt_dup_guarded(entry):
            # Adoption retries past interrupts
            # delivered inside it: an interrupt at
            # the adoption probe (or at its return)
            # must not strand the duplicate the dup
            # created — adoption is idempotent (the
            # reserved slot's ownership is
            # re-derived from the entry record on
            # every pass, and a slot whose receipted
            # close landed no longer adopts), so
            # re-running it re-derives the same
            # ownership (r46-2). Retries are bounded
            # (r47-2): a persistent probe fault
            # returns no adoption to the dup loop,
            # whose own bound then fails the attempt
            # closed; an OSError escaping the probe
            # is terminal for adoption at once.
            failures = 0
            while True:
                try:
                    return _adopt_dup(entry)
                except OSError:
                    return None
                except BaseException as exc:
                    entry["interrupted"] = True
                    failures += 1
                    note_failures = 0
                    while True:
                        try:
                            _note_attempt_interrupt(exc)
                            break
                        except OSError:
                            break
                        except BaseException:
                            note_failures += 1
                            if note_failures >= 8:
                                break
                    if failures >= 8:
                        return None

        def _acquire_dup(entry):
            # The dup window runs under the fd-reclaim
            # lock with an open-description sentinel
            # stamped on dir_fd (r55-1): the snapshot,
            # dup, and adoption scan are one critical
            # section against pin opens and rival dup
            # windows, and the sentinel (a randomized
            # nonzero offset the duplicate inherits)
            # lets adoption tell this entry's
            # duplicate from any other directory
            # descriptor. The sentinel is stamped once
            # per entry so a re-entry after an escaped
            # interrupt still recognizes the duplicate
            # an earlier interrupted dup created; the
            # original offset is restored once the
            # entry reaches a terminal state (the
            # offset is irrelevant to every
            # descriptor-relative operation meanwhile).
            def _note_bounded(exc):
                entry["interrupted"] = True
                note_failures = 0
                while True:
                    try:
                        _note_attempt_interrupt(exc)
                        break
                    except OSError:
                        break
                    except BaseException:
                        note_failures += 1
                        if note_failures >= 8:
                            break

            def _restore_dup_offset():
                # Restore dir_fd's saved offset,
                # retrying past finite interrupts
                # (r56-2): a single faulted restore
                # would otherwise leave the stamped
                # sentinel offset on a descriptor
                # that may be the caller's pin,
                # polluting its file position for
                # every later user of that pin. The
                # bound matches every other cleanup
                # bound here (r57-4): at three, a
                # four-fault burst stranded the
                # sentinel, and the next stamp then
                # saved the sentinel itself as the
                # offset to restore, making the
                # pollution permanent. Restore
                # interrupts are noted as attempt
                # interrupts, never swallowed: a
                # silently swallowed interrupt would
                # let the attempt report clean
                # evidence for a call its caller
                # cancelled. A restore that exhausts
                # the bound records the stranded
                # sentinel in the registry (r58-3)
                # so the next stamp restores the
                # original offset instead of saving
                # the sentinel as its restore
                # target.
                saved = entry.get(
                    "dup_saved_offset", 0)
                for _ in range(8):
                    try:
                        os.lseek(
                            dir_fd, saved, os.SEEK_SET)
                        if entry.get(
                                "dup_registry_match"):
                            cls._stranded_dup_sentinels \
                                .pop(dir_fd, None)
                            cls._clear_stranded_fallback(
                                dir_fd)
                            entry[
                                "dup_registry_match"
                            ] = False
                        return
                    except OSError:
                        pass
                    except BaseException as exc:
                        _note_bounded(exc)
                # The exhaust CUR read retries
                # bounded and notes its interrupts
                # (r59-3): a single faulted read
                # used to swallow its interrupt
                # unnoted and, when the stamp's own
                # registration was the preempted
                # step, lose the stranded sentinel
                # entirely. The candidate recorded
                # before the stamp lseek is the
                # fallback when the read cannot
                # land; EBADF means the description
                # is gone and nothing registers.
                stranded = entry.get("dup_sentinel")
                if stranded is None:
                    stranded = entry.get(
                        "dup_sentinel_candidate")
                current = None
                fd_gone = False
                for _ in range(8):
                    try:
                        current = os.lseek(
                            dir_fd, 0, os.SEEK_CUR)
                        break
                    except OSError as exc:
                        if exc.errno == errno.EBADF:
                            fd_gone = True
                            break
                    except BaseException as exc:
                        _note_bounded(exc)
                if current is not None:
                    stranded = current
                if fd_gone:
                    cls._stranded_dup_sentinels.pop(
                        dir_fd, None)
                    cls._clear_stranded_fallback(dir_fd)
                    entry["dup_registry_match"] = False
                elif stranded is not None \
                        and stranded != saved:
                    identity = \
                        cls._fd_description_identity(
                            dir_fd)
                    noted_exc = cls._take_close_noted()
                    if noted_exc is not None:
                        _note_bounded(noted_exc)
                    record = {
                        "sentinel": stranded,
                        "saved": saved,
                        "identity": identity[:3]
                        if identity is not None
                        else None,
                    }
                    # Registration retries bounded
                    # (r59-3): an insert fault used
                    # to escape the restore and
                    # lose the record, so the next
                    # stamp saved the sentinel as
                    # its target. A persistent
                    # insert fault falls back to
                    # the plain-attribute slots.
                    # Either store supersedes the
                    # other for this fd (r60-4): a
                    # dict insert clears the fd's
                    # slots and a slot registration
                    # pops the fd's dict entry, so
                    # a stale record in one store
                    # can never shadow the newer
                    # record in the other at the
                    # next stamp.
                    registered = False
                    for _ in range(8):
                        try:
                            cls._stranded_dup_sentinels[
                                dir_fd] = record
                            registered = True
                            break
                        except BaseException as exc:
                            _note_bounded(exc)
                    if registered:
                        cls._clear_stranded_fallback(
                            dir_fd)
                    else:
                        slot_registered = False
                        for _ in range(8):
                            try:
                                slots = cls \
                                    ._stranded_dup_sentinel_fallback_slots
                                target = None
                                for slot in slots:
                                    if slot[0] == dir_fd:
                                        target = slot
                                        break
                                if target is None:
                                    for slot in slots:
                                        if slot[0] is None:
                                            target = slot
                                            break
                                if target is None:
                                    # Never evict a live
                                    # record (r61-21):
                                    # evicting the
                                    # oldest live
                                    # registration lost
                                    # another owner's
                                    # recovery record,
                                    # and its next stamp
                                    # saved the stranded
                                    # sentinel as its
                                    # restore target.
                                    # Grow the slots
                                    # instead; only a
                                    # slot whose
                                    # descriptor is
                                    # provably gone
                                    # (EBADF) may be
                                    # reused when growth
                                    # itself faults.
                                    try:
                                        slots.append(
                                            [None, None, 0])
                                        target = slots[-1]
                                    except BaseException:
                                        target = None
                                        for slot in slots:
                                            try:
                                                os.fstat(
                                                    slot[0])
                                            except OSError \
                                                    as exc:
                                                if exc.errno \
                                                        == errno.EBADF:
                                                    target = slot
                                                    break
                                            except BaseException:
                                                continue
                                        if target is None:
                                            raise
                                seq = cls \
                                    ._stranded_fallback_seq[0]
                                cls._stranded_fallback_seq[0] = \
                                    seq + 1
                                target[0] = dir_fd
                                target[1] = record
                                target[2] = seq
                                slot_registered = True
                                break
                            except BaseException as exc:
                                _note_bounded(exc)
                        if slot_registered:
                            for _ in range(8):
                                try:
                                    cls._stranded_dup_sentinels \
                                        .pop(dir_fd, None)
                                    break
                                except BaseException as exc:
                                    _note_bounded(exc)
                elif current is not None \
                        and entry.get(
                            "dup_registry_match"):
                    cls._stranded_dup_sentinels.pop(
                        dir_fd, None)
                    cls._clear_stranded_fallback(dir_fd)
                    entry["dup_registry_match"] = False

            with cls._fd_reclaim_lock:
                if "dup_sentinel" not in entry:
                    try:
                        current_offset = os.lseek(
                            dir_fd, 0, os.SEEK_CUR)
                        saved_offset = current_offset
                        entry["dup_registry_match"] = \
                            False
                        stranded = \
                            cls._stranded_registry_get(
                                dir_fd)
                        if stranded is not None \
                                and current_offset \
                                != stranded["sentinel"]:
                            # A slot record naming
                            # the offset actually on
                            # this description is
                            # the current stranded
                            # record even when a
                            # stale dict entry
                            # shadows it (r60-4):
                            # registration keeps one
                            # store authoritative,
                            # but a supersede pop
                            # that faulted past its
                            # bound can leave both.
                            slot_record = \
                                cls._stranded_fallback_get(
                                    dir_fd)
                            if slot_record is not None \
                                    and current_offset \
                                    == slot_record[
                                        "sentinel"]:
                                stranded = slot_record
                        if stranded is not None:
                            identity = \
                                cls._fd_description_identity(
                                    dir_fd)
                            noted_exc = \
                                cls._take_close_noted()
                            if noted_exc is not None:
                                _note_bounded(noted_exc)
                            reg_identity = \
                                stranded["identity"]
                            if reg_identity is not None \
                                    and identity \
                                    is not None \
                                    and identity[:3] \
                                    != reg_identity:
                                # The number was
                                # reused by a
                                # different
                                # description: the
                                # registry entry is
                                # stale.
                                cls._stranded_dup_sentinels \
                                    .pop(dir_fd, None)
                                cls._clear_stranded_fallback(
                                    dir_fd)
                            elif current_offset \
                                    == stranded[
                                        "sentinel"]:
                                # The stranded
                                # sentinel is still
                                # on this
                                # description: restore
                                # the original offset
                                # it displaced, never
                                # the sentinel itself
                                # (r58-3). The
                                # sentinel is a
                                # randomized 43-bit
                                # offset, so an exact
                                # offset match on
                                # this number is the
                                # stranded description
                                # even when the
                                # identity capture
                                # faulted.
                                saved_offset = \
                                    stranded["saved"]
                                entry[
                                    "dup_registry_match"
                                ] = True
                            else:
                                # The offset healed
                                # or moved elsewhere:
                                # the registry entry
                                # no longer describes
                                # this descriptor.
                                cls._stranded_dup_sentinels \
                                    .pop(dir_fd, None)
                                cls._clear_stranded_fallback(
                                    dir_fd)
                        elif cls \
                                ._stranded_stamp_records \
                                .get(current_offset) \
                                is not None:
                            # A fallback close's
                            # stranded stamp
                            # (r64-5): restore
                            # its recorded
                            # original, never
                            # the sentinel. The
                            # fallback record
                            # stays for its own
                            # replay; this
                            # stamp's restore
                            # returns the offset
                            # to the same
                            # original.
                            saved_offset = cls \
                                ._stranded_stamp_records[
                                    current_offset][
                                        "original_offset"]
                        elif current_offset != 0:
                            # No record, but a
                            # nonzero offset on a
                            # directory descriptor
                            # whose position only
                            # these stamps move
                            # (r61-21): a stranded
                            # sentinel whose record
                            # was lost past every
                            # registration bound.
                            # The pre-stamp offset
                            # of every directory
                            # descriptor here is 0
                            # (fresh opens and pins
                            # sit at 0; stamp and
                            # restore are serialized
                            # under the reclaim
                            # lock), so 0 is the
                            # restore target —
                            # never the stranded
                            # sentinel itself.
                            saved_offset = 0
                            entry[
                                "dup_registry_match"
                            ] = True
                        entry["dup_saved_offset"] = \
                            saved_offset
                        sentinel = int.from_bytes(
                            os.urandom(6), "little") \
                            % ((1 << 43) - 1) + 1
                        # Record the candidate before
                        # the stamp lands (r59-3): an
                        # interrupt between the lseek
                        # and the registration below
                        # otherwise loses the sentinel
                        # value, and a faulted exhaust
                        # read then strands it
                        # unregistered.
                        entry["dup_sentinel_candidate"] = \
                            sentinel
                        os.lseek(dir_fd, sentinel,
                                 os.SEEK_SET)
                        entry["dup_sentinel"] = sentinel
                    except OSError:
                        entry["dup_sentinel"] = None
                        # The stamp may have landed
                        # before the fault preempted
                        # its registration: restore
                        # the saved offset now so a
                        # faulted stamp never leaves
                        # the sentinel offset behind
                        # (r56-2). Adoption without a
                        # sentinel ignores the offset,
                        # so restoring cannot weaken
                        # it.
                        if "dup_saved_offset" in entry:
                            _restore_dup_offset()
                    except BaseException as exc:
                        entry["dup_sentinel"] = None
                        # A stamp interrupt is an
                        # attempt interrupt (r58-1):
                        # swallowing it would let the
                        # attempt report clean
                        # evidence for a cancelled
                        # call, exactly like the
                        # restore interrupts r57-4
                        # notes.
                        _note_bounded(exc)
                        if "dup_saved_offset" in entry:
                            _restore_dup_offset()
                try:
                    _acquire_dup_locked(entry)
                finally:
                    # Restore whenever a saved offset
                    # exists and the entry is
                    # terminal — including the
                    # stamp-faulted case, whose
                    # sentinel is None but whose
                    # stamp may still have moved
                    # dir_fd (r56-2).
                    if "dup_saved_offset" in entry and (
                            entry["fd"] is not None
                            or _entry_error(entry)
                            is not None):
                        _restore_dup_offset()

        def _close_dup_slot(entry):
            # Close the reserved slot through
            # its receipt (r64-9): the close
            # used to be receipt-free with the
            # entry cleared after it, so an
            # interrupt between the landed
            # close and the clear left the
            # stale number for harvest or a
            # retry to close or dup2 over a
            # rival. The receipt records the
            # landed outcome inside the close,
            # before any clear: every later
            # reader replays it instead of
            # touching the number again.
            slot = entry.get("dup_slot")
            if slot is None:
                return
            receipt = entry.get("dup_slot_receipt")
            if receipt is not None:
                for _ in range(8):
                    try:
                        if receipt.get("landed"):
                            entry["dup_slot"] = None
                            return
                        break
                    except BaseException:
                        continue
            if receipt is None:
                receipt = {}
                stored = False
                for _ in range(8):
                    try:
                        entry["dup_slot_receipt"] = \
                            receipt
                        stored = True
                        break
                    except BaseException:
                        continue
                if not stored:
                    # An unrecordable receipt
                    # must not close (r64-9):
                    # closing through a
                    # local receipt the entry
                    # never recorded let a
                    # later reader mint a
                    # fresh receipt against
                    # a reused number. Leak
                    # bounded; the entry
                    # retains the number.
                    return
            _landed, noted = cls \
                ._close_descriptor_verified(
                    slot, _receipt=receipt)
            if noted is not None:
                _note_propagation_interrupt(
                    noted)
            for _ in range(8):
                try:
                    entry["dup_slot"] = None
                    break
                except BaseException:
                    continue

        def _acquire_dup_locked(entry):
            # Acquire the worker's duplicate on a
            # reserved slot (r63-6): a
            # placeholder descriptor reserves
            # the number, the slot is recorded
            # on the entry, and dup2 replaces
            # the placeholder atomically. An
            # interrupt after the dup2 landed
            # re-derives ownership from the
            # slot; an interrupt before it
            # landed leaves the placeholder,
            # and the loop retries the dup2.
            # No snapshot scan claims anything:
            # a scan proves a shared
            # description, not ownership.
            # Interrupted attempts are bounded
            # (r47-2): past the bound the
            # attempt fails closed as an OSError
            # outcome and the slot closes
            # verified — it is this entry's
            # number either way, placeholder or
            # duplicate.
            failures = 0
            while entry["fd"] is None \
                    and _entry_error(entry) is None:
                if entry["dup_attempted"]:
                    adopted = _adopt_dup_guarded(entry)
                    if adopted is not None:
                        entry["fd"] = adopted
                        break
                # A slot whose receipted close
                # landed is spent (r64-9):
                # clear it and reserve afresh
                # instead of dup2-ing over a
                # number a rival may own.
                slot_receipt = entry.get(
                    "dup_slot_receipt")
                if entry.get("dup_slot") \
                        is not None \
                        and slot_receipt is not None:
                    # The receipt state reads
                    # strict (r65-10):
                    # exhausted landed reads
                    # used to leave the old
                    # slot integer intact, and
                    # the loop dup2-ed over a
                    # number a rival may own.
                    # A landed slot clears; a
                    # spent-or-unknown slot
                    # (recorded arm, no
                    # readable landing proof)
                    # clears without dup2 —
                    # its placeholder leaks
                    # bounded behind the
                    # receipt — and an
                    # unreadable state fails
                    # the attempt closed.
                    slot_state = cls \
                        ._receipt_state(slot_receipt)
                    if slot_state is None:
                        _record_entry_error(
                            entry,
                            OSError(
                                errno.EIO,
                                "dup slot receipt "
                                "unreadable; failing "
                                "closed"))
                        return
                    if slot_state["landed"] \
                            or (slot_state["started"]
                                and slot_state[
                                    "close_armed"]
                                and not slot_state[
                                    "not_landed_proven"]):
                        slot_cleared = False
                        for _ in range(8):
                            try:
                                entry["dup_slot"] = \
                                    None
                                slot_cleared = True
                                break
                            except BaseException:
                                continue
                        if not slot_cleared:
                            # The clear store
                            # exhausted (r66-10):
                            # the spent slot
                            # number is still
                            # recorded, and
                            # falling through
                            # dup2-ed over a
                            # number a rival may
                            # own. Fail the
                            # attempt closed
                            # instead; the
                            # receipt replays the
                            # slot state on the
                            # next attempt.
                            _record_entry_error(
                                entry,
                                OSError(
                                    errno.EIO,
                                    "dup slot clear "
                                    "failed; failing "
                                    "closed"))
                            return
                if entry.get("dup_slot") is None:
                    # The slot receipt is
                    # preallocated and published
                    # before the open (r64-8/9):
                    # every later close of this
                    # number replays it.
                    slot_receipt = {}
                    receipt_stored = False
                    for _ in range(8):
                        try:
                            entry["dup_slot_receipt"] = \
                                slot_receipt
                            receipt_stored = True
                            break
                        except BaseException:
                            continue
                    if not receipt_stored:
                        _record_entry_error(
                            entry,
                            OSError(
                                errno.EIO,
                                "dup slot receipt "
                                "publication failed; "
                                "failing closed"))
                        return
                    slot = None
                    registered = False
                    fault = None

                    def _close_unregistered_slot():
                        # Receipt-close an
                        # assigned slot no
                        # record contains
                        # (r64-8), idempotent
                        # through the slot
                        # receipt: the fault
                        # handler's own first
                        # statement used to be
                        # the last chance to
                        # close it, and a
                        # fault there lost
                        # the number.
                        if slot is not None \
                                and entry.get(
                                    "dup_slot") \
                                != slot:
                            for _ in range(8):
                                try:
                                    _landed, noted = \
                                        cls._close_descriptor_verified(
                                            slot,
                                            _receipt=slot_receipt)
                                    break
                                except BaseException:
                                    continue
                            else:
                                return
                            if noted is not None:
                                _note_propagation_interrupt(
                                    noted)

                    try:
                        try:
                            slot = os.open(
                                "/dev/null",
                                os.O_RDONLY
                                | os.O_CLOEXEC)
                            for _ in range(8):
                                try:
                                    entry["dup_slot"] = \
                                        slot
                                    registered = True
                                    break
                                except BaseException:
                                    continue
                        except OSError as exc:
                            if slot is None:
                                _record_entry_error(
                                    entry, exc)
                                return
                            fault = exc
                        except BaseException as exc:
                            fault = exc
                        try:
                            if fault is not None:
                                # An assigned slot the
                                # fault kept unregistered
                                # (r64-8): the open had
                                # returned into the
                                # local, the entry record
                                # was still empty, and
                                # recovery had no number
                                # to close. Receipt-close
                                # it here, under the
                                # receipt published
                                # before the open.
                                _note_attempt_interrupt(
                                    fault)
                                entry["interrupted"] = True
                                failures += 1
                                if slot is not None \
                                        and entry.get(
                                            "dup_slot") \
                                        != slot:
                                    _landed, noted = cls \
                                        ._close_descriptor_verified(
                                            slot,
                                            _receipt=slot_receipt)
                                    if noted is not None:
                                        _note_propagation_interrupt(
                                            noted)
                                if failures >= 4:
                                    _record_entry_error(
                                        entry,
                                        OSError(
                                            errno.EIO,
                                            "dup slot repeatedly "
                                            "interrupted; "
                                            "failing closed"))
                                    return
                                continue
                            if not registered:
                                # The slot number is known
                                # locally but cannot be
                                # recorded: close it
                                # through its receipt and
                                # fail closed rather than
                                # dup2 onto an unrecorded
                                # number.
                                if entry.get("dup_slot") \
                                        == slot:
                                    _close_dup_slot(entry)
                                else:
                                    _landed, noted = cls \
                                        ._close_descriptor_verified(
                                            slot,
                                            _receipt=slot_receipt)
                                    if noted is not None:
                                        _note_propagation_interrupt(
                                            noted)
                                _record_entry_error(
                                    entry,
                                    OSError(
                                        errno.EIO,
                                        "dup slot registration "
                                        "failed; failing "
                                        "closed"))
                                return
                        finally:
                            _close_unregistered_slot()
                    finally:
                        _close_unregistered_slot()
                entry["dup_attempted"] = True
                try:
                    os.dup2(
                        dir_fd, entry["dup_slot"],
                        inheritable=False)
                    entry["fd"] = entry["dup_slot"]
                except OSError as exc:
                    _close_dup_slot(entry)
                    _record_entry_error(entry, exc)
                    return
                except BaseException as exc:
                    _note_attempt_interrupt(exc)
                    entry["interrupted"] = True
                    adopted = _adopt_dup_guarded(entry)
                    if adopted is not None:
                        entry["fd"] = adopted
                if entry["fd"] is None:
                    failures += 1
                    if failures >= 4:
                        _close_dup_slot(entry)
                        _record_entry_error(
                            entry,
                            OSError(
                                errno.EIO,
                                "dup repeatedly "
                                "interrupted; failing "
                                "closed"))
                        return

        def _close_entry_fd(entry):
            # Close the entry's duplicate exactly
            # once: fd_closed is marked only after
            # close returns (or reports the descriptor
            # already gone), and an interrupted close
            # retries instead of being marked done.
            # Retries are bounded (r47-4): a close
            # interrupted past the bound marks the
            # entry closed and leaks the descriptor
            # rather than spinning the harvest
            # forever — the leaked number is never
            # reused while open, so no later close
            # can hit a wrong descriptor, and the
            # noted interrupt still propagates. The
            # retry is description-verified (r56-3,
            # strengthened r57-1): an interrupt
            # delivered after the close landed but
            # before fd_closed registered would
            # otherwise retry against a number a
            # rival has reused. Verification is by
            # kcmp against a guard duplicate, so a
            # same-directory rival open with equal
            # flags and offset is still told apart
            # from the duplicate; a leaked close
            # marks the entry closed exactly as the
            # bounded posture always has.
            if entry["fd"] is not None \
                    and not entry["fd_closed"]:
                # The entry's close receipt
                # (r61-12): an interrupt between
                # the verified close returning and
                # fd_closed landing re-enters here,
                # and the receipt replays the
                # recorded outcome instead of
                # capturing a fresh guard for a
                # number a rival may have reused.
                receipt = entry.get("close_receipt")
                if receipt is None:
                    receipt = {}
                    entry["close_receipt"] = receipt
                _landed, noted = \
                    cls._close_descriptor_verified(
                        entry["fd"], _receipt=receipt)
                if noted is not None:
                    _note_propagation_interrupt(
                        noted)
                entry["fd_closed"] = True
            slot = entry.get("dup_slot")
            if slot is not None \
                    and slot != entry["fd"]:
                # An unadopted reserved slot
                # (r63-6): placeholder or
                # duplicate, the number is this
                # entry's; close it through
                # its receipt (r64-9) so a
                # landed close is never
                # replayed against a rival.
                _close_dup_slot(entry)

        def _close_or_leak_entry_fd(entry):
            # Close the duplicate only when no
            # bootstrap can still claim it (r49-1):
            # a non-terminal settle (the forced
            # witness fallback, the start re-drive
            # bound) or the closing stage may reach
            # an entry whose bootstrap is still
            # pending its claim, and closing the
            # duplicate then lets the late claim
            # fsync — and close — a descriptor
            # number the next attempt has reused.
            # The claim is cancelled under the
            # claim lock before closing, exactly as
            # the refusal path cancels it: a
            # bootstrap claiming concurrently is
            # observed and the duplicate leaks to
            # its owner instead, and a bootstrap
            # arriving later observes the
            # cancellation and never runs the
            # target. Lock-entry faults retry past
            # finite interrupts; past the bound
            # the close falls back to plain reads
            # only on the terminal proof the
            # harvest's re-check accepts
            # (cancelled, unclaimed, terminal
            # outcome recorded), and otherwise
            # leaks — an unproven cancellation
            # never closes under a possible claim.
            worker = entry["worker"]
            if worker is None or entry["fd"] is None \
                    or entry["fd_closed"] \
                    or worker._owner_terminal:
                _close_entry_fd(entry)
                return
            failures = 0
            while failures < 8:
                # Bounded acquisition (r61-19):
                # a bootstrap paused holding the
                # claim lock must not strand this
                # close past the harvest bound;
                # timed-out attempts count like
                # faults and the fallback below
                # decides on plain reads. The
                # acquisition call itself is
                # fault-guarded (r62-11): an
                # interrupt between the landed
                # acquisition and the release
                # finally below adopts the
                # recorded hold instead of
                # stranding the lock.
                # Release finally armed before
                # the acquisition (r64-12).
                acquired = False
                try:
                    try:
                        acquired = worker \
                            ._acquire_claim_lock_bounded()
                    except BaseException:
                        acquired = \
                            worker._claim_lock_held()
                    if not acquired:
                        break
                    if worker._claimed \
                            and not worker._owner_terminal:
                        entry["fd_closed"] = True
                        return
                    worker._cancelled = True
                except BaseException:
                    failures += 1
                    continue
                finally:
                    for _ in range(8):
                        try:
                            if acquired or worker \
                                    ._claim_lock_held():
                                worker._release_claim_lock_bounded()
                            break
                        except BaseException:
                            continue
                _close_entry_fd(entry)
                return
            if worker._cancelled \
                    and not worker._claimed \
                    and worker._terminal_outcome:
                _close_entry_fd(entry)
                return
            entry["fd_closed"] = True

        def _classify_entry_outcome(entry):
            # Record the attempt's outcome before the
            # entry resolves: a worker interrupt
            # classifies ambiguity here, in the
            # harvest, so no later handler interrupt
            # can lose it (r44-5). A clean outcome —
            # a stamped proof or a plain OSError
            # failure — publishes the minimal
            # evidence and settles the phase at once,
            # before any recorder runs (r44-6).
            # Idempotent: re-entry after an interrupt
            # re-notes and re-publishes.
            nonlocal phase
            if entry["classified"]:
                _publish_minimal()
                return
            # Every record a bounded store may have
            # landed in (r48-3): the outcome dict,
            # the worker's fallback, the entry's
            # plain field.
            error = _entry_error(entry)
            if error is None \
                    and entry["worker"] is not None \
                    and entry["worker"] \
                    ._claim_lock_fault is not None:
                # A claim-lock fault the bounded
                # acquire retried past (r63-12)
                # is an attempt interrupt: it
                # must not vanish from an
                # otherwise clean completion.
                error = entry["worker"] \
                    ._claim_lock_fault
            if error is None and entry["worker"] \
                    is not None and not completion_holder:
                # A responsible bootstrap settled with
                # no completion and no recorded error:
                # its outcome record was lost to a
                # persistent store fault. A claimed
                # worker ran the syscall, so its
                # outcome is unproven and classifies
                # ambiguity; an unclaimed worker never
                # ran it, so the attempt fails as a
                # plain OSError (r48-3).
                if entry["worker"]._claimed:
                    error = KeyboardInterrupt(
                        "fsync worker outcome "
                        "unrecorded; failing closed")
                else:
                    error = OSError(
                        errno.EIO,
                        "fsync worker outcome "
                        "unrecorded; failing closed")
            if error is not None \
                    and not isinstance(error, OSError):
                # A worker interrupt is an attempt
                # outcome however late the harvest
                # runs: classify its ambiguity even
                # when this harvest runs inside
                # settled publication, where
                # main-thread interrupts are
                # propagation-only.
                phase = "attempts"
                _note_attempt_interrupt(error)
                entry["interrupted"] = True
            else:
                if error is not None:
                    _note_propagation_interrupt(error)
                # Publication retries past finite
                # interrupts but is bounded (r47-3):
                # a persistent publication fault
                # still classifies the entry — the
                # inline and settling publications
                # re-stamp the evidence, and an
                # unstamped proof fails closed
                # instead of spinning the harvest.
                failures = 0
                while True:
                    try:
                        _publish_minimal()
                        break
                    except BaseException as exc:
                        _note_propagation_interrupt(exc)
                        failures += 1
                        if failures >= 8:
                            break
                phase = "settled"
            entry["classified"] = True

        def _harvest_entry(entry, settled=False):
            # Wait for a responsible bootstrap's
            # terminal flags, which its wrapper sets
            # in a finally on every path — target
            # success, target failure, bootstrap
            # failure — so the wait can never strand
            # on a signal no thread can set (r44-2).
            # Done alone never settles a worker
            # entry (r48-2): a failed claim signals
            # done before a concurrent bootstrap's
            # claim lands, and settling on done
            # would close the duplicate under the
            # claiming owner. The flags are the
            # settle witness, with the no-claim case
            # re-checked under the claim lock.
            # Launch is re-driven through the
            # worker's idempotent start(): an
            # interrupted launch re-drives safely
            # under the atomic claim (r44-1), and a
            # confirmed refusal resolves the attempt
            # as EAGAIN in the worker's single state
            # field (r44-3). Every operation in the
            # wait is bounded (r48-4): a persistent
            # fault in start, the done read or wait,
            # or the lock re-check fails the attempt
            # closed instead of spinning the harvest,
            # and the total wait is bounded too
            # (r50-2): a worker whose syscall never
            # returns settles fail-closed past the
            # cycle bound instead of stranding the
            # harvest on a signal no thread sets.
            # Interrupts delivered while waiting are
            # absorbed and noted; the loop re-enters
            # until the outcome is classified, the
            # duplicate closed (or leaked past a
            # possibly live owner), and only then
            # the entry resolved.
            recheck_failures = 0
            done_read_failures = 0
            wait_failures = 0
            start_failures = 0

            def _worker_terminal(worker):
                # A responsible bootstrap reached a
                # terminal outcome (r47-1): the owner
                # finished, or a cancelled/failed
                # claim settled with no claim landed.
                # The no-claim case is re-checked
                # under the claim lock so a bootstrap
                # claiming concurrently is observed
                # and the harvest keeps waiting for
                # its owner instead of settling
                # under it. Lock-entry faults retry
                # across harvest cycles and fall back
                # to plain reads only past the bound,
                # when no claim section can still be
                # completing (r48-4).
                nonlocal recheck_failures
                if worker._owner_terminal:
                    return True
                if not worker._terminal_outcome:
                    return False
                # Bounded acquisition (r61-19):
                # a bootstrap paused inside its
                # claim section must not block
                # the harvest cycle on this
                # re-check; a timed-out acquire
                # counts as a recheck failure
                # and the plain-read fallback
                # past the bound still applies.
                # Release finally armed before
                # the acquisition runs
                # (r65-12): an interrupt at
                # the first test after a
                # landed acquire used to
                # escape with the RLock held,
                # because the release finally
                # started only inside the
                # acquired branch.
                acquired = False
                try:
                    try:
                        acquired = worker \
                            ._acquire_claim_lock_bounded()
                    except BaseException:
                        # Adopt a landed acquisition
                        # whose return faulted
                        # (r62-11) instead of
                        # stranding the lock.
                        acquired = \
                            worker._claim_lock_held()
                    if acquired:
                        recheck_failures = 0
                        return not worker._claimed
                finally:
                    for _ in range(8):
                        try:
                            if acquired or worker \
                                    ._claim_lock_held():
                                worker._release_claim_lock_bounded()
                            break
                        except BaseException:
                            continue
                recheck_failures += 1
                if recheck_failures >= 8:
                    return not worker._claimed \
                        and worker._cancelled
                return False

            def _done_is_set():
                nonlocal done_read_failures
                if done_read_failures >= 8:
                    return False
                try:
                    return entry["done"].is_set()
                except BaseException:
                    done_read_failures += 1
                    return False

            resolve_failures = 0
            witness_cycles = 0
            wait_cycles = 0
            total_cycles = 0
            outer_failures = 0
            while True:
                try:
                    if entry["resolved"]:
                        return
                    worker = entry["worker"]
                    settle = False
                    forced = False
                    if worker is None:
                        settle = True
                    elif _worker_terminal(worker):
                        settle = True
                    else:
                        try:
                            worker.start()
                        except RuntimeError:
                            pass
                        except BaseException as exc:
                            if settled \
                                    or phase == "settled":
                                _note_propagation_interrupt(
                                    exc)
                            else:
                                _note_attempt_interrupt(
                                    exc)
                                entry["interrupted"] = True
                            start_failures += 1
                            if start_failures >= 8:
                                _record_entry_error(
                                    entry,
                                    OSError(
                                        errno.EAGAIN,
                                        "cannot start fsync "
                                        "worker thread"))
                                settle = True
                        if not settle and worker.state \
                                == "refused":
                            _record_entry_error(
                                entry,
                                OSError(
                                    errno.EAGAIN,
                                    "cannot start fsync "
                                    "worker thread"))
                            settle = True
                        if not settle:
                            # Flags-lost fallback
                            # (r48-4): a responsible
                            # bootstrap records its
                            # outcome before signaling,
                            # so a recorded outcome, a
                            # completion, or a set done
                            # witnesses a finished
                            # bootstrap whose flag
                            # stores persistently
                            # faulted. Past the bound
                            # the harvest settles
                            # fail-closed with ambiguity
                            # noted and the duplicate
                            # leaked, never closing it
                            # under a possibly live
                            # owner.
                            witness = bool(
                                completion_holder) \
                                or _entry_error(entry) \
                                is not None \
                                or _done_is_set()
                            if witness:
                                witness_cycles += 1
                            else:
                                witness_cycles = 0
                            # Total-wait bound (r50-2):
                            # the witness bound above
                            # only fires once a witness
                            # appears, so a worker
                            # whose syscall never
                            # returns — a hung fsync
                            # producing no completion,
                            # error, or done signal —
                            # would strand the harvest
                            # (and the supervisor
                            # mutex behind it) forever.
                            # Past the same cycle bound
                            # with no terminal outcome
                            # the harvest settles
                            # fail-closed exactly like
                            # the witness fallback:
                            # ambiguity noted, the
                            # duplicate leaked to its
                            # possibly live owner, and
                            # the bounded attempt
                            # sequence retries. A late
                            # completion from the
                            # abandoned owner is safe:
                            # its stamp covers only
                            # its own attempt's bound
                            # sequence and the retry
                            # re-syncs. The claimed
                            # bound counts only cycles
                            # with the claim landed: it
                            # bounds the syscall wait,
                            # while a claimed owner is
                            # in the target whose
                            # return the bound governs.
                            # The total bound counts
                            # every cycle (r51-1): an
                            # unclaimed bootstrap
                            # normally settles the
                            # harvest through the flags
                            # once its bounded claim
                            # section runs, but a
                            # bootstrap that dies
                            # without a terminal
                            # outcome — a persistent
                            # fault in the claim
                            # loop's handler reads or
                            # in the failed-claim
                            # cancellation store kills
                            # the thread before any
                            # flag lands — never
                            # claims and never cancels,
                            # so counting claimed
                            # cycles only would strand
                            # the harvest (and the
                            # supervisor mutex behind
                            # it) forever. Past the
                            # total bound the harvest
                            # settles fail-closed the
                            # same way; the forced
                            # settle's close cancels a
                            # still-pending claim
                            # under the claim lock
                            # before closing, so a
                            # live-but-unscheduled
                            # bootstrap arriving later
                            # observes the
                            # cancellation and never
                            # runs the target. The
                            # bounds are hang
                            # backstops, not
                            # slow-storage deadlines:
                            # 400 cycles (~20 s of
                            # timed waits) is far past
                            # a legitimate directory
                            # fsync and past the claim
                            # section's bounded run
                            # once scheduled, so a
                            # slow-but-live syscall or
                            # claim is awaited and only
                            # a wait that never
                            # resolves settles here.
                            total_cycles += 1
                            if worker._claimed:
                                wait_cycles += 1
                            else:
                                wait_cycles = 0
                            if witness_cycles >= 200 \
                                    or wait_cycles >= 400 \
                                    or total_cycles >= 400:
                                settle = True
                                forced = True
                    if settle:
                        try:
                            if forced:
                                _note_attempt_interrupt(
                                    KeyboardInterrupt(
                                        "fsync worker "
                                        "terminal flags "
                                        "unrecorded; "
                                        "failing closed"))
                                entry["interrupted"] = True
                            _classify_entry_outcome(entry)
                            # Close only past a
                            # cancelled claim, or leak
                            # to a live or possibly
                            # claiming owner (r49-1):
                            # a forced or start-bound
                            # settle may reach a
                            # bootstrap still pending
                            # its claim.
                            _close_or_leak_entry_fd(entry)
                            entry["resolved"] = True
                            return
                        except BaseException as exc:
                            # Resolve steps retry past
                            # finite interrupts but are
                            # bounded (r47-3): a
                            # persistent resolve fault
                            # returns unresolved to the
                            # stage machine, whose
                            # bounded attempts and
                            # settling fail the sync
                            # closed instead of spinning
                            # the harvest.
                            if settled \
                                    or phase == "settled":
                                _note_propagation_interrupt(
                                    exc)
                            else:
                                _note_attempt_interrupt(
                                    exc)
                                entry["interrupted"] = True
                            resolve_failures += 1
                            if resolve_failures >= 8:
                                return
                            continue
                    try:
                        entry["done"].wait(0.05)
                    except BaseException as exc:
                        if settled or phase == "settled":
                            _note_propagation_interrupt(
                                exc)
                        else:
                            _note_attempt_interrupt(exc)
                            entry["interrupted"] = True
                        wait_failures += 1
                        if wait_failures >= 8:
                            threading.Event().wait(0.05)
                except BaseException as exc:
                    if settled or phase == "settled":
                        _note_propagation_interrupt(exc)
                    else:
                        _note_attempt_interrupt(exc)
                        entry["interrupted"] = True
                    outer_failures += 1
                    if outer_failures >= 200:
                        # The settle computation itself
                        # persistently faulted past
                        # every bounded helper: return
                        # unresolved to the stage
                        # machine, whose bounded
                        # attempts, settling, and
                        # closing fail the sync closed
                        # (r48-4).
                        return

        def _harvest_outstanding(settled=False):
            for entry in outstanding:
                if not entry["resolved"]:
                    _harvest_entry(entry, settled=settled)

        def _recorder_step():
            # Run the completion recorder once per
            # obligation, with explicit completion
            # evidence: the recorder stamps this
            # call's token as its final action (inside
            # the proof update, or before a no-op
            # return), so an interrupt at its return
            # is told apart from a preempted update
            # by the token's presence — never by
            # covered-list identity against a snapshot
            # that may be stale or interrupted
            # (r44-8). A normal return is complete,
            # including a no-op recording; a raised
            # call with the token landed is complete;
            # anything else retries in the settling
            # loop. The pending token is re-armed
            # before every call so a nested sync's
            # token cannot strand this obligation.
            nonlocal recorder_recorded, recorder_failures
            if recorder_recorded \
                    or not completion_holder \
                    or sink is None:
                return
            try:
                sink["denial_fsync_recorder_token_pending"] \
                    = recorder_token
                cls._record_denial_fsync_completion(
                    sink, box)
            except BaseException:
                try:
                    landed = sink[
                        "denial_fsync_recorder_token"] \
                        is recorder_token
                except (KeyError, TypeError):
                    landed = False
                if landed:
                    recorder_recorded = True
                    raise
                # Bounded (r47-3): a recorder that
                # persistently fails gives up its
                # obligation instead of spinning
                # publication forever. The box proof
                # stamped by _publish_minimal already
                # proves denial through the box scan
                # when the recorder is preempted, so
                # giving up manufactures no ambiguity
                # after the known outcome; the noted
                # interrupt still propagates.
                recorder_failures += 1
                if recorder_failures >= 8:
                    recorder_recorded = True
                    return
                raise
            recorder_recorded = True

        def _publish_step():
            # Settled publication: freeze the phase,
            # harvest anything outstanding, publish
            # the minimal evidence, then the recorder.
            # Every step is idempotent, so the stage
            # loop retries the whole step past
            # interrupts delivered inside it.
            nonlocal phase, publish_done, stage
            phase = "settled"
            _harvest_outstanding(settled=True)
            _publish_minimal()
            _recorder_step()
            publish_done = True
            stage = "closing"

        def _publish_guard():
            # Retry settled publication iteratively
            # until it completes: the completion
            # check sits inside the guard and no
            # recursive frame is ever added, however
            # often the header is interrupted
            # (r44-7). Interrupts inside publication
            # are propagation-only. Retries are
            # bounded (r47-3): a persistently
            # faulted publication returns with the
            # interrupt noted — the minimal evidence
            # stamped at noting time stands, and the
            # caller fails closed on the propagated
            # interrupt instead of spinning here.
            failures = 0
            while True:
                try:
                    if publish_done:
                        return
                    _publish_step()
                except BaseException as exc:
                    _note_propagation_interrupt(exc)
                    failures += 1
                    if failures >= 8:
                        return

        def _setup_leaked_fds():
            # No scan claim (r62-5): a snapshot
            # diff cannot prove a candidate is
            # this call's setup descriptor. The
            # reclaim lock serializes supervisor
            # opens, but an ordinary
            # same-process caller outside the
            # lock can open the same directory
            # with matching flags inside the
            # window, and an interrupt delivered
            # before os.open allocated anything
            # leaves that foreign descriptor as
            # the single matching addition. No
            # generation evidence distinguishes
            # the two, so the leaked descriptor
            # (if the open allocated one) leaks
            # bounded instead of closing a
            # descriptor this call cannot prove
            # it owns.
            return []

        def _setup_open_dir():
            # Open the sync directory under the
            # fd-reclaim lock (r55-1): snapshot,
            # target-identity sample, and open are
            # one critical section against pin opens
            # and dup windows, so the reclaim scan
            # below can only ever meet this call's
            # own descriptor. Returns (fd, is_pinned).
            # The opened descriptor is recorded in
            # setup_fd_slot before returning, so an
            # interrupt at the caller's assignment
            # still leaves the owned number known.
            nonlocal setup_snapshot
            nonlocal setup_target_identity
            nonlocal setup_may_have_leaked
            nonlocal pinned_fd

            def _setup_close_known_fd(known_fd):
                # Close a setup descriptor whose
                # number is known but whose slot
                # registration exhausted (r63-10),
                # through the drain's own receipt:
                # the exhaustion path used to close
                # directly while the number stayed
                # in setup_fd_slot, and the drain
                # then minted a fresh receipt and
                # closed a rival that reused the
                # number. Installing the receipt
                # first makes this close the single
                # close path — the drain replays
                # its recorded outcome. When the
                # receipt cannot be installed, the
                # descriptor closes directly only
                # when the slot provably does not
                # contain it; an unprovable slot
                # state leaks bounded instead of
                # closing on two paths.
                receipt = None
                for _ in range(8):
                    try:
                        receipt = \
                            setup_close_receipts \
                            .setdefault(known_fd, {})
                        break
                    except BaseException:
                        continue
                if receipt is not None:
                    _landed, noted = cls \
                        ._close_descriptor_verified(
                            known_fd,
                            _receipt=receipt)
                    if noted is not None:
                        _note_propagation_interrupt(
                            noted)
                    return
                in_slot = None
                for _ in range(8):
                    try:
                        in_slot = known_fd \
                            in setup_fd_slot
                        break
                    except BaseException:
                        continue
                if in_slot is False:
                    _close_fd_quietly(known_fd)

            def _setup_decide_reclaim():
                # Decide the reclaim now, still
                # under the lock (r61-13): no
                # candidate is claimed (r62-5 —
                # a snapshot diff cannot prove
                # ownership against an ordinary
                # open outside the lock), the
                # marker clears, and the leaked
                # descriptor (if the open
                # allocated one) leaks bounded
                # instead of being rescanned
                # for. The clear retries bounded
                # past interrupts; past the
                # bound the marker may stay set,
                # but no rescan ever runs
                # against the stale snapshot.
                for _ in range(8):
                    try:
                        setup_may_have_leaked = False
                        break
                    except BaseException:
                        continue

            with cls._fd_reclaim_lock:
                pinned = cls._pinned_dir_fd(parent)
                if pinned is not None:
                    # Record the borrowed marker
                    # before returning (r61-14):
                    # the caller's split
                    # assignment stored dir_fd
                    # before pinned_fd, and an
                    # interrupt at the second
                    # store entered closing with a
                    # number and no borrowed
                    # marker, closing the pin
                    # under its owner.
                    pinned_fd = pinned
                    return pinned, True
                # The snapshot is refreshed at
                # every attempt window (r61-13):
                # a snapshot carried across
                # windows predates pins other
                # supervisors opened between
                # windows, and a later window's
                # reclaim decision would claim
                # such a pin as this call's
                # leaked descriptor. A descriptor
                # an earlier window leaked and
                # its decision failed to claim
                # falls into the refreshed
                # snapshot and leaks bounded —
                # the fail-closed side of the
                # trade.
                setup_snapshot = _open_fd_set()
                try:
                    stat = os.stat(parent)
                    setup_target_identity = (
                        stat.st_dev, stat.st_ino)
                except BaseException:
                    setup_target_identity = None
                # The registration state exists
                # before the open (r63-9): the
                # append loop used to start after
                # the open's handler ended, so an
                # interrupt at the first statement
                # past the open lost a descriptor
                # whose number was already known.
                # Open and registration now share
                # one guarded region; any escape
                # with fd assigned registers or
                # receipt-closes it before
                # propagating.
                fd = None
                appended = False
                append_fault = None
                setup_closed = False

                def _register_or_close_setup_fd():
                    # Register the assigned setup
                    # descriptor with the closing
                    # drain or receipt-close it
                    # (r64-11), idempotent: the
                    # except handler's own first
                    # statement used to be the
                    # last chance to own the
                    # number, and a fault there
                    # lost an assigned
                    # descriptor no record
                    # contained. The leak
                    # marker clears only once
                    # the descriptor is owned.
                    nonlocal appended, setup_closed, \
                        setup_may_have_leaked
                    if fd is None or appended \
                            or setup_closed:
                        if fd is not None \
                                and (appended
                                     or setup_closed):
                            for _ in range(8):
                                try:
                                    setup_may_have_leaked = \
                                        False
                                    break
                                except BaseException:
                                    continue
                        return
                    for _ in range(8):
                        try:
                            if fd not in \
                                    setup_fd_slot:
                                setup_fd_slot.append(fd)
                            appended = True
                            break
                        except BaseException:
                            continue
                    if not appended:
                        for _ in range(8):
                            try:
                                _setup_close_known_fd(fd)
                                setup_closed = True
                                break
                            except BaseException:
                                continue
                    if appended or setup_closed:
                        for _ in range(8):
                            try:
                                setup_may_have_leaked = \
                                    False
                                break
                            except BaseException:
                                continue

                try:
                    try:
                        try:
                            # The leak marker is set
                            # inside the guarded region
                            # (r61-13): an interrupt
                            # between the marker and the
                            # open used to escape with
                            # the marker set and no
                            # reclaim decided, and the
                            # closing backstop then
                            # rescanned the stale
                            # snapshot and could claim a
                            # later supervisor's pin.
                            setup_may_have_leaked = True
                            # The fallback open is
                            # nonblocking and directory-only,
                            # like _pin_dir: a FIFO at the
                            # record path must fail the sync
                            # closed, never block it.
                            fd = os.open(
                                parent,
                                os.O_RDONLY | os.O_NONBLOCK
                                | os.O_DIRECTORY | os.O_CLOEXEC)
                            for _ in range(8):
                                try:
                                    # Deduplicate the slot
                                    # (r62-3): an append that
                                    # landed before its
                                    # interrupt registered
                                    # used to append the
                                    # number a second time on
                                    # retry, and the drain
                                    # then closed both entries
                                    # — the second close
                                    # obtaining fresh evidence
                                    # for a rival that reused
                                    # the number between the
                                    # closes. Membership is
                                    # re-derived each pass, so
                                    # a landed append is
                                    # adopted, never repeated.
                                    if fd not in setup_fd_slot:
                                        setup_fd_slot.append(fd)
                                    appended = True
                                    break
                                except BaseException as exc:
                                    append_fault = exc
                        except BaseException as exc:
                            # An OSError is the open's only
                            # while fd is unassigned
                            # (r64-11): an OSError injected
                            # at the append loop's first
                            # line, after the open returned
                            # into fd, used to take the
                            # no-descriptor exit and lose
                            # an assigned descriptor that
                            # neither the slot nor the
                            # drain receipts contained.
                            # With fd assigned, the
                            # finally below registers or
                            # receipt-closes it before
                            # the fault propagates.
                            if fd is None \
                                    and isinstance(
                                        exc, OSError):
                                setup_may_have_leaked = \
                                    False
                                raise
                            if fd is None:
                                # The open may have created
                                # the descriptor before the
                                # interrupt: decide the
                                # reclaim now, still under
                                # the lock.
                                _setup_decide_reclaim()
                                raise
                            if append_fault is None:
                                append_fault = exc
                            raise
                        if not appended:
                            # Append exhaustion
                            # (r63-10): the finally
                            # closes through the
                            # drain's receipt, never
                            # directly while the slot
                            # may still hold the
                            # number.
                            raise append_fault
                        if append_fault is not None:
                            # A recovered append still
                            # surfaces its interrupt
                            # (r62-4): consulting the
                            # fault only when every retry
                            # failed let an otherwise
                            # clean fsync report success
                            # for a cancelled call. The
                            # descriptor stays registered
                            # in the slot for the closing
                            # drain, and the setup stage
                            # fails with the interrupt.
                            raise append_fault
                        return fd, False
                    finally:
                        _register_or_close_setup_fd()
                finally:
                    _register_or_close_setup_fd()

        def _close_dir_fd_step():
            nonlocal dir_fd_closed
            if dir_fd_closed:
                return
            # Drain the setup slot before closing
            # anything (r56-5, widened r61-13):
            # slot numbers are this call's own,
            # proven under the reclaim lock at
            # decision time, and draining first
            # means an interrupt between the
            # closes and dir_fd_closed marking
            # re-enters to an empty slot instead
            # of re-closing a recorded number a
            # rival reused. There is no rescan
            # backstop (r61-13): a stale-snapshot
            # rescan cannot tell this call's
            # leaked descriptor from a pin
            # another supervisor opened later,
            # so an undecided reclaim leaks
            # bounded instead of rescanning.
            # Move slot numbers into the drain
            # receipts first (r62-3): a drain
            # re-entry after an interrupt
            # between the closes and
            # dir_fd_closed marking replays
            # each candidate's recorded close
            # outcome instead of closing the
            # number again against a possible
            # rival reuse, and a candidate
            # recorded twice closes once.
            for candidate in list(setup_fd_slot):
                if candidate not in \
                        setup_close_receipts:
                    setup_close_receipts[candidate] = {}
            setup_fd_slot.clear()
            for candidate, receipt in list(
                    setup_close_receipts.items()):
                if candidate == dir_fd \
                        or candidate == pinned_fd:
                    continue
                _landed, noted = \
                    cls._close_descriptor_verified(
                        candidate, _receipt=receipt)
                if noted is not None:
                    _note_propagation_interrupt(
                        noted)
            if dir_fd is None:
                dir_fd_closed = True
                return
            if pinned_fd is not None:
                # A pinned descriptor belongs to the
                # pin's owner, which closes it on
                # release; only a descriptor opened
                # here is closed here.
                dir_fd_closed = True
                return
            # Description-verified retry (r56-5,
            # strengthened r57-1): an interrupt
            # after the close landed but before
            # dir_fd_closed registered must not
            # retry against a number a rival has
            # reused; verification is by kcmp
            # against a guard duplicate, with the
            # bounded leak posture (r47-4) past
            # the retry bound. The close receipt
            # (r61-12) makes the re-entry replay
            # the recorded outcome instead of
            # capturing a fresh guard.
            _landed, noted = \
                cls._close_descriptor_verified(
                    dir_fd,
                    _receipt=dir_close_receipt)
            if noted is not None:
                _note_propagation_interrupt(noted)
            dir_fd_closed = True

        def _closing_step():
            nonlocal stage
            for entry in outstanding:
                # Close only past a cancelled
                # claim, or leak to a live or
                # possibly claiming owner (r49-1):
                # an unresolved entry's bootstrap
                # may still be pending its claim,
                # and closing its duplicate here
                # would let the late claim fsync
                # a reused descriptor number.
                _close_or_leak_entry_fd(entry)
            _close_dir_fd_step()
            stage = "done"

        try:
            try:
                while stage != "done":
                    try:
                        if stage == "setup":
                            if dir_fd is None:
                                dir_fd, _is_pinned = \
                                    _setup_open_dir()
                                pinned_fd = dir_fd \
                                    if _is_pinned else None
                            dir_identity = cls._dir_identity(dir_fd, parent)
                            # Stamp the box with the
                            # directory this fsync
                            # actually syncs, sampled
                            # from the open descriptor
                            # before the sync runs:
                            # completion proofs consult
                            # the stamp, and the
                            # per-identity bits describe
                            # this call's identity.
                            box["fsync_dir_identity"] = \
                                dir_identity
                            box["fsync_dir_path"] = \
                                os.path.realpath(
                                    str(parent))
                            box["durable"] = \
                                dir_identity in durable_ids
                            box["unknown"] = \
                                dir_identity in unknown_ids
                            unknown_identity_tuple = (
                                "unknown",
                                box["fsync_dir_path"])
                            stage = "attempts"
                        elif stage == "attempts":
                            if attempt_index >= 3:
                                stage = "settling"
                            elif attempt_phase == "bind":
                                phase = "attempts"
                                if bound_attempt \
                                        != attempt_index:
                                    attempt_seq = None
                                    attempt_grant_seq = 0
                                    attempt_event = \
                                        _alloc_event()
                                    attempt_seq = box.get(
                                        "mutation_seq", 0)
                                    attempt_grant_seq = \
                                        sink.get(
                                            "grant_event_seq",
                                            0) \
                                        if sink is not None \
                                        else 0
                                    bound_attempt = \
                                        attempt_index
                                attempt_phase = "run"
                            elif attempt_phase == "run":
                                if current_entry is None \
                                        or current_entry_attempt \
                                        != attempt_index:
                                    outcome = {}
                                    entered_event = \
                                        threading.Event()
                                    done_event = \
                                        threading.Event()
                                    entry = {
                                        "worker": None,
                                        "fd": None,
                                        "fd_snapshot": None,
                                        "dup_slot": None,
                                        "dup_slot_receipt": None,
                                        "dup_attempted": False,
                                        "done": done_event,
                                        "outcome": outcome,
                                        "outcome_error": None,
                                        "worker_create_failures": 0,
                                        "interrupted": False,
                                        "resolved": False,
                                        "classified": False,
                                        "fd_closed": False,
                                        "close_receipt": {},
                                    }
                                    outstanding.append(entry)
                                    current_entry = entry
                                    current_entry_attempt = \
                                        attempt_index
                                entry = current_entry
                                if entry["fd"] is None \
                                        and _entry_error(entry) \
                                        is None:
                                    _acquire_dup(entry)
                                if _entry_error(entry) \
                                        is None \
                                        and entry["worker"] \
                                        is None:
                                    def _run_fsync(
                                            _entry=entry,
                                            _seq=attempt_seq,
                                            _grant=
                                            attempt_grant_seq,
                                            _event=
                                            attempt_event):
                                        try:
                                            entered_event.set()
                                            completion_holder.append((
                                                _seq,
                                                _grant,
                                                _event,
                                                os.fsync(
                                                    _entry["fd"])))
                                        except BaseException \
                                                as exc:
                                            try:
                                                _entry["outcome"][
                                                    "error"] = exc
                                            except BaseException:
                                                # The store
                                                # itself was
                                                # interrupted:
                                                # re-raise the
                                                # syscall's own
                                                # outcome so
                                                # the bootstrap
                                                # records it
                                                # through its
                                                # bounded store
                                                # instead of
                                                # replacing it
                                                # with the
                                                # store fault
                                                # (r48-3).
                                                raise exc
                                        finally:
                                            # Bounded close
                                            # (r47-4): a
                                            # persistently
                                            # interrupted
                                            # close leaks
                                            # the duplicate
                                            # and still
                                            # signals, so
                                            # the harvest
                                            # settles
                                            # instead of
                                            # waiting on a
                                            # worker spinning
                                            # in its finally.
                                            # Description-
                                            # verified retry
                                            # (r56-3,
                                            # strengthened
                                            # r57-1): an
                                            # interrupt after
                                            # the close landed
                                            # must not retry
                                            # against a number
                                            # a rival reused;
                                            # kcmp guard
                                            # verification
                                            # tells a
                                            # same-directory
                                            # rival open
                                            # apart from the
                                            # duplicate.
                                            _landed, _close_noted = \
                                                cls._close_descriptor_verified(
                                                    _entry["fd"],
                                                    _receipt=
                                                    _entry.get(
                                                        "close_receipt"))
                                            if _close_noted \
                                                    is not None:
                                                # The close
                                                # helper's
                                                # recorded
                                                # interrupt is
                                                # an outcome
                                                # (r61-18):
                                                # discarding
                                                # it let the
                                                # bootstrap
                                                # record no
                                                # error and
                                                # the harvest
                                                # publish a
                                                # clean result
                                                # for a
                                                # cancelled
                                                # call. Record
                                                # it bounded,
                                                # first error
                                                # wins, with
                                                # the entry's
                                                # plain-field
                                                # fallback.
                                                for _ in range(8):
                                                    try:
                                                        _entry[
                                                            "outcome"
                                                        ].setdefault(
                                                            "error",
                                                            _close_noted)
                                                        break
                                                    except BaseException:
                                                        continue
                                                else:
                                                    for _ in range(8):
                                                        try:
                                                            if _entry.get(
                                                                    "outcome_error") \
                                                                    is None:
                                                                _entry[
                                                                    "outcome_error"
                                                                ] = _close_noted
                                                            break
                                                        except BaseException:
                                                            continue
                                            _entry[
                                                "fd_closed"] = True
                                            try:
                                                _entry[
                                                    "done"].set()
                                            except BaseException:
                                                # The
                                                # bootstrap
                                                # finally
                                                # signals
                                                # the same
                                                # event and
                                                # its terminal
                                                # flags settle
                                                # the harvest
                                                # (r47-1).
                                                pass

                                    try:
                                        worker = _FsyncWorker(
                                            target=_run_fsync,
                                            done=entry["done"],
                                            outcome=
                                            entry["outcome"])
                                    except BaseException \
                                            as exc:
                                        # Worker creation
                                        # retries past
                                        # finite interrupts
                                        # but is bounded
                                        # (r48-4): a
                                        # persistently
                                        # faulted
                                        # construction
                                        # fails the attempt
                                        # closed instead of
                                        # re-entering this
                                        # substate forever.
                                        _note_attempt_interrupt(
                                            exc)
                                        entry["interrupted"] = True
                                        entry["worker_create_failures"] += 1
                                        if entry["worker_create_failures"] >= 8:
                                            _record_entry_error(
                                                entry,
                                                OSError(
                                                    errno.EIO,
                                                    "fsync worker "
                                                    "creation "
                                                    "repeatedly "
                                                    "interrupted; "
                                                    "failing "
                                                    "closed"))
                                            attempt_phase = "harvest"
                                        else:
                                            attempt_phase = "run"
                                    else:
                                        entry["worker"] = worker
                                        try:
                                            worker.start()
                                        except RuntimeError:
                                            # Confirmed
                                            # creation
                                            # refusal,
                                            # recorded in
                                            # the worker's
                                            # state: the
                                            # harvest
                                            # resolves the
                                            # attempt as
                                            # EAGAIN.
                                            pass
                                        except BaseException \
                                                as exc:
                                            # Interrupted
                                            # inside start():
                                            # the worker may
                                            # already be
                                            # launched; the
                                            # harvest keeps
                                            # its descriptor
                                            # valid and
                                            # collects its
                                            # result.
                                            _note_attempt_interrupt(exc)
                                            entry["interrupted"] = True
                                        attempt_phase = "harvest"
                                else:
                                    attempt_phase = "harvest"
                            elif attempt_phase == "harvest":
                                entry = current_entry
                                _harvest_entry(entry)
                                attempt_phase = "classify"
                            elif attempt_phase == "classify":
                                entry = current_entry
                                # Inline publication
                                # requires a proven
                                # completion (r48-3): an
                                # attempt with no recorded
                                # error but also no
                                # completion — its outcome
                                # record lost, or its
                                # harvest unresolved —
                                # fails and retries instead
                                # of indexing an empty
                                # completion holder.
                                if _entry_error(entry) \
                                        is None \
                                        and not entry[
                                            "interrupted"] \
                                        and completion_holder:
                                    attempt_phase = "inline"
                                else:
                                    attempt_phase = "bind"
                                    attempt_index += 1
                                    if attempt_index >= 3:
                                        stage = "settling"
                            else:
                                # Inline publication of
                                # the completed attempt:
                                # the phase settled in
                                # the harvest, so an
                                # interrupt here is
                                # propagation-only and
                                # the confirming retries
                                # still run (r44-6).
                                # Widest-coverage
                                # stamp, as in
                                # _publish_minimal
                                # (r51-2): a late
                                # completion from an
                                # abandoned attempt
                                # may append after
                                # this attempt's.
                                completion_seq, \
                                    completion_grant_seq, \
                                    completion_event = \
                                    max(
                                        completion_holder,
                                        key=lambda stamp: (
                                            stamp[0],
                                            stamp[2]))[:3]
                                completed_this_call = True
                                seqs = dict(
                                    box.get(
                                        "durable_mutation_seqs")
                                    or {})
                                seqs[dir_identity] = max(
                                    seqs.get(dir_identity, 0),
                                    completion_seq)
                                durable_ids.add(dir_identity)
                                events = dict(
                                    box.get(
                                        "durable_attempt_events")
                                    or {})
                                events[dir_identity] = max(
                                    events.get(dir_identity, 0),
                                    completion_event)
                                completion_update = {
                                    "durable_attempt_events":
                                        events,
                                    "fsync_dir_identity":
                                        dir_identity,
                                    "durable": True,
                                    "durable_identities":
                                        durable_ids,
                                    "durable_mutation_seqs":
                                        seqs,
                                }
                                if sink is not None:
                                    completion_update[
                                        "grant_event_seq_at_completion"
                                    ] = completion_grant_seq
                                box.update(completion_update)
                                _recorder_step()
                                unknown_ids.discard(
                                    dir_identity)
                                box["unknown"] = False
                                if sink is not None:
                                    unknown_dirs = \
                                        sink.setdefault(
                                            "denial_unknown_dirs",
                                            set())
                                    if dir_identity[0] \
                                            != "unknown":
                                        unknown_dirs.discard(
                                            dir_identity)
                                        unknown_dirs.discard(
                                            unknown_identity_tuple)
                                    sink["denial_unknown"] = \
                                        bool(unknown_dirs)
                                stage = "settling"
                        elif stage == "settling":
                            _publish_step()
                        else:
                            _closing_step()
                    except BaseException as exc:
                        if stage == "setup":
                            if isinstance(exc, OSError):
                                if pending_oserror is None:
                                    pending_oserror = exc
                            else:
                                _note_propagation_interrupt(
                                    exc)
                            stage = "closing"
                        elif stage == "attempts":
                            if current_entry is not None \
                                    and not current_entry[
                                        "resolved"]:
                                current_entry[
                                    "interrupted"] = True
                            _note_attempt_interrupt(exc)
                            if current_entry is not None \
                                    and current_entry[
                                        "resolved"]:
                                # The attempt's outcome
                                # is classified and the
                                # interrupt landed
                                # after it: a
                                # confirming attempt
                                # still runs.
                                attempt_phase = "bind"
                                attempt_index += 1
                                redrive_failures = 0
                                if attempt_index >= 3:
                                    stage = "settling"
                            elif attempt_phase == "bind" \
                                    and bound_attempt \
                                    != attempt_index:
                                # The binding itself
                                # was preempted: the
                                # attempt fails and
                                # the retry sequence
                                # classifies it.
                                attempt_index += 1
                                redrive_failures = 0
                                if attempt_index >= 3:
                                    stage = "settling"
                            elif attempt_phase == "run" \
                                    and (current_entry
                                         is None
                                         or current_entry_attempt
                                         != attempt_index):
                                # Entry creation itself
                                # was preempted (r47-3):
                                # no entry exists for
                                # this attempt to
                                # re-drive, so the
                                # attempt fails and the
                                # bounded sequence
                                # classifies it instead
                                # of re-entering creation
                                # forever. An existing
                                # unresolved entry still
                                # re-drives (dup
                                # re-derivation, r46-2).
                                attempt_phase = "bind"
                                attempt_index += 1
                                redrive_failures = 0
                                if attempt_index >= 3:
                                    stage = "settling"
                            else:
                                # Re-drives of an
                                # existing substate are
                                # bounded (r52-1): an
                                # interrupt escaping a
                                # substate before its
                                # progress marker lands
                                # — inside the harvest's
                                # own handler, or at a
                                # phase assignment —
                                # re-enters the same
                                # substate with its
                                # internal counters
                                # reset, so a persistent
                                # fault at that line
                                # would reset every
                                # internal bound and
                                # strand the sync (and
                                # the supervisor mutex
                                # behind it) forever.
                                # Finite escapes still
                                # re-drive and recover
                                # (dup re-derivation,
                                # r46-2); past the bound
                                # the attempt fails and
                                # the bounded sequence
                                # classifies it, exactly
                                # like a preempted
                                # binding. The count is
                                # keyed to the (attempt,
                                # substate) it re-drives
                                # (r54-1): escapes spent
                                # in an earlier substate
                                # reset only that
                                # substate's internal
                                # counters, and escapes
                                # spent in an earlier
                                # attempt — which the
                                # classify advance, unlike
                                # the handler advances,
                                # does not reset — must
                                # not consume a later
                                # substate's or attempt's
                                # budget, or a healthy
                                # attempt fails on its
                                # first finite escape.
                                # Each (attempt,
                                # substate) still bounds
                                # at 8, attempts at 3,
                                # so the keying cannot
                                # reopen an unbounded
                                # re-entry.
                                redrive_current = (
                                    attempt_index,
                                    attempt_phase)
                                if redrive_current \
                                        != redrive_key:
                                    redrive_key = \
                                        redrive_current
                                    redrive_failures = 0
                                redrive_failures += 1
                                if redrive_failures >= 8:
                                    attempt_phase = "bind"
                                    attempt_index += 1
                                    redrive_failures = 0
                                    if attempt_index >= 3:
                                        stage = "settling"
                        elif stage == "settling":
                            _note_propagation_interrupt(exc)
                            settling_failures += 1
                            if settling_failures >= 8:
                                # Bounded (r47-3): a
                                # persistently faulted
                                # publication closes
                                # with the interrupt
                                # noted; the minimal
                                # evidence stamped at
                                # noting time stands.
                                stage = "closing"
                        else:
                            _note_propagation_interrupt(exc)
                            closing_failures += 1
                            if closing_failures >= 8:
                                # Bounded (r47-4): a
                                # persistently faulted
                                # close finishes with
                                # descriptors leaked
                                # and the interrupt
                                # noted, never spinning.
                                stage = "done"
                if interrupt is not None:
                    raise interrupt
                if pending_oserror is not None:
                    raise pending_oserror
            finally:
                # Safety net for an escape from the
                # stage loop itself (its header, or a
                # noting boundary): settle and close
                # iteratively before the descriptor
                # goes away. After a normal loop exit
                # this is a no-op. Bounded (r47-3):
                # the guard and close steps are
                # themselves bounded, and a persistent
                # fault escaping both still ends the
                # net with the interrupt noted.
                net_failures = 0
                while True:
                    try:
                        _publish_guard()
                        _close_dir_fd_step()
                        break
                    except BaseException as exc:
                        _note_propagation_interrupt(exc)
                        net_failures += 1
                        if net_failures >= 8:
                            break
        except OSError as exc:
            raise SupervisorError(
                f"directory fsync failed for {parent}: {exc}") from exc


    # While the current thread's depth is nonzero,
    # _write_json_atomic lands renames without the directory
    # fsync. Seal re-assertion defers directory fsyncs this
    # way: a directory fsync persists every pending directory
    # change, so fsyncing after the first re-asserted record
    # would make a still-visible partial rollback durable
    # before the remaining re-assertion mutations land. The
    # depth is thread-local because _write_json_atomic is a
    # classmethod and re-assertion's writes run synchronously
    # on the caller's thread under the supervisor mutex; a
    # concurrent supervisor on another thread keeps its own
    # per-write fsyncs. Re-assertion restores the depth in a
    # finally block.
    _dir_fsync_deferred = threading.local()

    # While a durability box is active on the current thread,
    # _write_json_atomic and _unlink_record record their effect
    # boundaries into it: ``landed`` when the rename/unlink
    # takes effect, ``durable`` when the directory fsync
    # completes. Quarantine restore activates a box per avenue
    # so a caller interrupted at a return boundary (the fsync
    # completed, but the interrupt arrived before the caller
    # could record completion) still sees the true
    # classification in shared state. The recording is exact,
    # never inferred from an exception kind: ``durable`` is
    # set inside _fsync_dir on the fsync's own line, after
    # os.fsync returns, so an interrupt delivered before the
    # fsync runs leaves it false and only an interrupt at or
    # after actual fsync completion counts durable. ``landed``
    # is set after the rename/unlink returns, and an
    # interrupt around it is classified by positive
    # filesystem proof (the destination carrying the temp
    # file's recorded inode AND reading back with exactly
    # the payload's bytes proves the rename landed — inode
    # equality alone does not, since an unrelated file can
    # carry a reused inode number; a stat raising
    # FileNotFoundError proves the unlink landed — a
    # missing temp file or a failed stat proves nothing),
    # so an interrupt delivered before the mutation runs
    # never counts as landed. Thread-local
    # for the same reason as the deferred-fsync depth
    # above: writes run synchronously on the caller's
    # thread under the supervisor mutex.
    _durability_box_local = threading.local()

    # While a reset failure decision runs, an ambiguity sink
    # (the decision's outcome box) is active on the current
    # thread: _fsync_dir records fsync ambiguity into it at
    # the fsync itself, keyed by directory identity, and a
    # completing fsync clears only its own directory's
    # ambiguity. Ambiguity therefore lives in shared state
    # across every retry of the same reset — restore,
    # re-assertion, and the fail-closed fallback all consult
    # and update the same record — instead of in a frame
    # local an interrupted return could discard, and an
    # unrelated directory's fsync can never clear the state
    # directory's ambiguity. The sink is exact, never
    # inferred: it is set on the same line that records
    # ``unknown`` in the active durability box, and cleared
    # on the same line that records ``durable``, because a
    # completed directory fsync persists every pending
    # change of its own directory and so settles earlier
    # ambiguity about that directory's durability.
    # Thread-local for the same reason as the durability
    # box above.
    _ambiguity_sink_local = threading.local()

    # While a reset decision runs, the current thread also
    # carries a mutation side: "denial" while rollback,
    # fallback, or visible-denial mutations land, "grant"
    # while sealed-trio re-assertion mutations land. Every
    # landed denial mutation is recorded into the decision's
    # outcome box (the ambiguity sink) at the rename/unlink
    # itself, so the fail-closed fallback accounts for ALL
    # denial mutations landed during the reset attempt —
    # rollback mutations included — not only its own: a
    # completing fallback fsync persists whatever denial
    # landed earlier, and classifying by the fallback's own
    # mutations alone would record a commit over it. A
    # landed denial mutation also clears the box's
    # grant-overwrite proofs. The grant side overwrites a
    # denial landing when every grant avenue (init, state,
    # sealed commit, marker absent) has since landed, or
    # when a re-read verifies the sealed trio visible;
    # either proof means a completing fsync persists the
    # grant trio rather than the superseded denial, and
    # the fallback classifies by that durable state
    # instead of by fsync completion alone.
    _mutation_side_local = threading.local()

    # While a mutation and the directory fsync that makes it
    # durable run, the current thread carries a pinned
    # directory descriptor: the record directory opened once,
    # before the mutation. _fsync_dir syncs the pinned
    # descriptor instead of re-opening the directory by path,
    # and the mutation's landing is verified inside the
    # pinned directory, so the directory a mutation lands in
    # and the directory its fsync syncs are the same by
    # construction — a directory replaced (or a symlink
    # flipped) between the rename and the fsync can no
    # longer make the fsync persist a directory the mutation
    # never touched while the step reports durable. The pin
    # is a stack because mutations nest (a write inside a
    # pinned confirming-fsync scope pins again), and the
    # innermost pin for a path governs its fsyncs.
    # Thread-local for the same reason as the durability
    # box above.
    _pinned_dir_local = threading.local()

    # Process-wide lock serializing descriptor
    # snapshot/reclaim windows against descriptor
    # creation (r55-1): _fsync_dir reclaims a leaked
    # setup or dup descriptor by scanning the process
    # descriptor set against a pre-open snapshot, and
    # directory identity alone cannot tell this call's
    # leaked descriptor from a concurrent pin, sync
    # duplicate, or lock descriptor opened inside the
    # window — closing the wrong one releases a rival
    # flock or wedges a rival sync. Pin opens, the
    # setup open, and dup acquisition therefore run
    # their open+register windows under this lock, so
    # a reclaim scan only ever sees descriptors that
    # predate its snapshot or its own call's. The
    # dup adoption additionally verifies an
    # open-description sentinel (offset+flags) so a
    # foreign directory descriptor opened outside
    # this discipline is never adopted or closed.
    _fd_reclaim_lock = threading.RLock()

    # Stranded dup-sentinel registry (r58-3),
    # keyed by descriptor number: when a sentinel
    # offset restore exhausts its bound, the
    # stranded sentinel, the offset it should have
    # restored, and the description identity are
    # recorded here so the next stamp on that
    # descriptor restores the original offset
    # instead of saving the stranded sentinel as
    # its own restore target and making the
    # pollution permanent. All access runs under
    # _fd_reclaim_lock (the stamp/restore windows
    # already hold it).
    _stranded_dup_sentinels = {}

    # Plain-attribute fallback slots for the
    # registry (r59-3, widened r60-4): when a
    # registry insert faults persistently (a
    # MemoryError the bounded insert retries
    # cannot clear), the stranded record lands
    # in a slot here as [fd, record, seq]
    # instead, so the next stamp still
    # restores the original offset. The slots
    # are preallocated mutable triples —
    # writing one allocates nothing — and
    # there are several: the single slot r59
    # shipped lost a stranded record whenever
    # a second descriptor stranded before the
    # first one's next stamp consumed it
    # (concurrent fsyncs of different
    # directories, or interleaved pins), and
    # the losing descriptor's next stamp then
    # saved its sentinel as its restore
    # target. Registration keeps at most one
    # store authoritative per fd: a dict
    # insert clears the fd's slots, a slot
    # registration pops the fd's dict entry,
    # so a stale dict record can never shadow
    # a newer slot record (r60-4). Slots are
    # never evicted while their descriptor
    # lives (r61-21): any eviction of a live
    # record — fixed slot or oldest — loses
    # that owner's recovery record and its
    # next stamp saves the stranded sentinel
    # as its restore target. When every slot
    # is occupied the list grows; only a
    # slot whose descriptor is provably gone
    # (EBADF) may be reused, and only when
    # growth itself faults. The seq stamps
    # order registrations for that reuse.
    # Guarded by _fd_reclaim_lock like the
    # dict.
    _stranded_dup_sentinel_fallback_slots = [
        [None, None, 0] for _ in range(8)]
    _stranded_fallback_seq = [0]

    # Stranded fallback-stamp registry
    # (r64-5), keyed by sentinel offset:
    # every fallback stamp registers its
    # (stamped identity, original offset)
    # here before the stamp lseek, under
    # the reclaim lock. A stamp whose
    # close escaped before restoration —
    # including receipt-free closes with
    # no receipt to replay — leaves this
    # record behind, and the next identity
    # capture that samples the sentinel
    # offset restores the original instead
    # of adopting the sentinel as its
    # resting offset. The record drops
    # only once restoration is proven.
    _stranded_stamp_records = {}
    _stranded_stamp_seq = [0]
    # Preallocated pending-guard
    # channel (r68-5): a guard whose
    # receipt publication and stamp
    # publication both exhaust still
    # needs a recovery reference the
    # target's replay and finish gate
    # consult. Entries are
    # (guard_fd, guard_receipt,
    # id(target_receipt)); a landed
    # reclaim removes its entry.
    _pending_guard_orphans = []
    # Registry capacity (r65-7): a
    # landed close whose description no
    # alias survives marks its record
    # dead instead of dropping it (an
    # alias the supervisor cannot see
    # may still capture and restore
    # from it), and registration evicts
    # the oldest dead records past the
    # capacity. Live records are never
    # evicted — each names a stamped
    # description an alias may still
    # capture — so growth past the
    # capacity is bounded by live
    # stamped descriptions, and dead
    # records cannot accumulate.
    _STRANDED_STAMP_CAPACITY = 256

    @classmethod
    def _register_stranded_stamp(
            cls, sentinel, stamped_identity,
            original_offset):
        cls._stranded_stamp_seq[0] += 1
        record = {
            "identity": stamped_identity,
            "original_offset": original_offset,
            "seq": cls._stranded_stamp_seq[0],
            "dead": False,
            "restore": None}
        for _ in range(8):
            try:
                records = cls._stranded_stamp_records
                while len(records) >= \
                        cls._STRANDED_STAMP_CAPACITY:
                    dead = [
                        (rec.get("seq", 0), key)
                        for key, rec in
                        records.items()
                        if rec.get("dead")
                        or rec.get("retired")]
                    if not dead:
                        # Full of live records
                        # (r66-9): refuse the
                        # registration instead
                        # of growing past the
                        # capacity or evicting
                        # a record a surviving
                        # alias may still
                        # capture from. The
                        # stamp never lands and
                        # the caller takes its
                        # single armed close,
                        # so growth is bounded
                        # by construction.
                        return False
                    dead.sort()
                    records.pop(dead[0][1], None)
                records[sentinel] = record
                return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _mark_stranded_stamp_dead(
            cls, sentinel, stamped_identity):
        # Mark a landed close's stamp
        # record dead (r65-7): the
        # close landed and no restore
        # handle survived to prove
        # restoration, so the record
        # stays for an alias capture to
        # restore from, but it is
        # evictable past the registry
        # capacity instead of
        # accumulating forever when no
        # alias exists. Bounded and
        # never raising.
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        sentinel)
                if record is not None \
                        and record["identity"] \
                        == stamped_identity:
                    record["dead"] = True
                return
            except BaseException as exc:
                cls._note_close_interrupt(exc)

    @classmethod
    def _retire_stranded_stamp(
            cls, sentinel, stamped_identity):
        # Retire a stamp record whose
        # stamp is proven not installed
        # (r67-8): retirement is one
        # state flip on the record,
        # verified by read-back, so the
        # caller clears its candidate
        # proof only behind proof the
        # record left the live set.
        # Removal used to exhaust
        # silently — the pop's faults
        # swallowed, the caller clearing
        # anyway — abandoning a live
        # record keyed by a sentinel no
        # descriptor carried, until
        # repeated abandonments filled
        # the registry and disabled new
        # stamping. A retired record is
        # evictable at registration and
        # still heals a capture that
        # finds its sentinel installed
        # after all. True also when no
        # matching record is registered
        # (nothing to retire); False
        # leaves the record live and
        # the caller keeps its proof.
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        sentinel)
                if record is None \
                        or record["identity"] \
                        != stamped_identity:
                    return True
                record["retired"] = True
                if cls._stranded_stamp_records \
                        .get(sentinel) is record \
                        and record.get(
                            "retired") is True:
                    return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _stranded_stamp_get_strict(cls, sentinel):
        # (record, read): the stamp
        # record keyed by sentinel, the
        # single accessor for stamp
        # lookups (r68-6): the drop and
        # the finish gate used to
        # consult the worker-dup
        # registry keyed by descriptor
        # number, so a stamp record's
        # orphans never reclaimed on
        # those paths and the gate
        # published landed over a live
        # guard. Exhaustion is unknown,
        # never absence.
        for _ in range(8):
            try:
                return cls \
                    ._stranded_stamp_records.get(
                        sentinel), True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None, False

    @classmethod
    def _mark_stamp_restored(cls, record):
        # Mark a stamp record restored
        # with read-back proof
        # (r68-3): the mark keeps a
        # record whose orphan reclaim
        # failed reachable at the
        # resting offset, and an
        # exhausted mark used to leave
        # the record keyed only by its
        # healed sentinel. False on
        # exhaustion; the capture scan
        # also treats a record holding
        # an orphan slot as reachable,
        # so the mark is not the only
        # channel.
        for _ in range(8):
            try:
                record["restored"] = True
                if record.get("restored") is True:
                    return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _record_has_orphan(cls, record):
        # Whether a stamp record holds
        # an orphan slot (r68-3): a
        # slot read that exhausts
        # counts as present, never
        # empty.
        for slot_key in ("restore",
                         "guard_orphan"):
            for _ in range(8):
                try:
                    if record.get(slot_key) \
                            is not None:
                        return True
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
            else:
                return True
        return False

    @classmethod
    def _publish_pending_guard(
            cls, guard_fd, guard_receipt,
            target_receipt):
        # Publish an unpublished guard
        # into the preallocated
        # pending channel (r68-5) with
        # identity read-back: the last
        # recovery reference for a
        # guard whose receipt and stamp
        # publications exhausted. True
        # only when the entry reads
        # back present.
        entry = (
            guard_fd, guard_receipt,
            id(target_receipt)
            if target_receipt is not None
            else None)
        for _ in range(8):
            try:
                cls._pending_guard_orphans.append(
                    entry)
                for candidate in cls \
                        ._pending_guard_orphans:
                    if candidate is entry:
                        return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _drop_stranded_stamp(
            cls, sentinel, stamped_identity,
            _suppress=None):
        # Remove a stamp record whose
        # restoration is proven. True
        # when the record is gone or
        # retired-verified: a pop that
        # exhausts used to leave the
        # record registered live with
        # no report, so the drop now
        # falls back to the verified
        # retirement flip, which makes
        # the record evictable instead
        # of silently live (r67-8).
        # Orphan handles published into
        # the record reclaim before the
        # record drops (r67-2):
        # dropping first stranded a
        # published guard or restore
        # handle with no registry entry
        # left to reclaim it. A failed
        # reclaim marks the record
        # restored — the stamp no longer
        # needs healing, the orphan
        # still needs reclaiming — and
        # the record stays reachable
        # for the next capture.
        record, record_read = cls \
            ._stranded_stamp_get_strict(
                sentinel)
        if not record_read:
            return False
        if record is not None \
                and record.get("identity") \
                == stamped_identity:
            if not cls._reclaim_orphaned_restore(
                    record, _suppress,
                    _record_key=sentinel):
                cls._mark_stamp_restored(record)
                return False
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        sentinel)
                if record is None \
                        or record["identity"] \
                        != stamped_identity:
                    return True
                cls._stranded_stamp_records.pop(
                    sentinel, None)
                if cls._stranded_stamp_records \
                        .get(sentinel) is not record:
                    return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return cls._retire_stranded_stamp(
            sentinel, stamped_identity)

    @classmethod
    def _publish_orphaned_restore(
            cls, sentinel, stamped_identity,
            restore_fd, restore_receipt):
        # Publish a receipt-free close's
        # restore handle into its stamp
        # record (r66-12): the handle used
        # to exist only in the unwinding
        # frame, so an unresolved outcome
        # orphaned it behind a stamp no
        # record could reclaim. The stamp
        # record is the durable proof
        # object a receipt-free close
        # leaves behind; the next capture
        # that heals the stamp reclaims
        # the handle from it. Bounded and
        # never raising; False leaves the
        # caller to close the handle
        # itself rather than orphan it.
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        sentinel)
                if record is None \
                        or record["identity"] \
                        != stamped_identity:
                    return False
                entry = (
                    restore_fd, restore_receipt)
                record["restore"] = entry
                # Read-back proof (r68-5):
                # a store that lands and
                # then raises reports
                # success only when the
                # slot reads back holding
                # this entry.
                if record.get("restore") is entry:
                    return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _reclaim_orphaned_restore(
            cls, record, _suppress=None,
            _record_key=None):
        # Close a stamp record's orphaned
        # handles (r66-12) through their
        # own receipts: the restore
        # handle a receipt-free close
        # published, and a guard handle
        # whose target-receipt
        # publication exhausted (r67-2).
        # True only when every recorded
        # slot reads proven-empty or its
        # close landed; an exhausted
        # slot read is unknown, never
        # empty (r67-11) — the read used
        # to initialize to None and
        # report success past eight
        # faults, and capture then
        # dropped the record holding a
        # live handle. False keeps the
        # record for the next capture.
        # The caller's heal suppression
        # rides into the child closes
        # (r67-3): an orphan close is a
        # child replay and must not
        # heal a live outer stamp. The
        # record's own key joins the
        # suppression (r67-10): the
        # orphan's capture scan would
        # otherwise find this restored
        # record and re-enter its
        # reclaim without bound.
        child_suppress = cls \
            ._heal_suppress_set(_suppress)
        if _record_key is not None:
            child_suppress = child_suppress \
                | {_record_key}
        landed = True
        for slot_key in ("restore",
                         "guard_orphan"):
            orphan = None
            orphan_read = False
            for _ in range(8):
                try:
                    orphan = record.get(slot_key)
                    orphan_read = True
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
            if not orphan_read:
                landed = False
                continue
            if orphan is None:
                continue
            try:
                orphan_fd = orphan[0]
                orphan_receipt = orphan[1]
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                landed = False
                continue
            child_landed, _noted = cls \
                ._close_descriptor_verified(
                    orphan_fd, 1,
                    _receipt=orphan_receipt,
                    _heal_suppress=child_suppress)
            if not child_landed:
                landed = False
        return landed

    @classmethod
    def _publish_orphaned_guard(
            cls, sentinel, stamped_identity,
            guard_fd, guard_receipt,
            target_receipt=None):
        # Publish a guard handle whose
        # target-receipt publication
        # exhausted into its own stamp
        # record (r67-2): the guard's
        # close stamped the description
        # and left this record as its
        # durable proof object, so the
        # next capture that heals the
        # stamp reclaims the guard
        # instead of the guard leaking
        # behind a target receipt that
        # never recorded it. The entry
        # tags the target receipt's
        # identity so the target's
        # replay can find and reclaim
        # the guard even when no
        # capture heals first. Bounded
        # and never raising; False
        # leaves the caller reporting
        # the close unlanded with the
        # guard receipt unpublished.
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        sentinel)
                if record is None \
                        or record["identity"] \
                        != stamped_identity:
                    return False
                entry = (
                    guard_fd, guard_receipt,
                    id(target_receipt)
                    if target_receipt is not None
                    else None)
                record["guard_orphan"] = entry
                if record.get("guard_orphan") \
                        is entry:
                    return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _restore_stranded_stamp(cls, fd, identity,
                                _suppress=None):
        # If the sampled offset is a
        # registered stranded sentinel for
        # this description, restore the
        # recorded original and re-capture
        # (r64-5). Runs under the reclaim
        # lock at the fallback capture. A
        # suppressed sentinel (r66-3) is
        # an in-flight close's live stamp
        # proof: healing it would restore
        # the resting tuple over that
        # close's still-open descriptor
        # and let its replay count the
        # tuple landed, so the capture
        # returns the stamped identity
        # untouched instead. Suppression
        # is a set (r67-3): nested
        # closes each hold a live stamp
        # the others must not heal, and
        # a single-sentinel suppression
        # replaced the inherited one
        # whenever a nested close
        # selected its own.
        suppress = cls._heal_suppress_set(
            _suppress)
        if identity[3] in suppress:
            return identity
        record = None
        record_key = None
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        identity[3])
                record_key = identity[3]
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        if record is None \
                or record["identity"][:3] \
                != identity[:3]:
            # A record whose restoration
            # already proved but whose
            # orphan reclaim failed stays
            # reachable (r67-10): the
            # offset-keyed lookup misses
            # it once the description
            # rests at the original
            # offset, and the retained
            # record used to become
            # unreachable with its live
            # handle. Reachability no
            # longer rests on the restored
            # mark alone (r68-3): a
            # record holding an orphan
            # slot is reachable whether
            # or not its mark landed, so
            # a mark that exhausts cannot
            # strand the record. Every
            # matching record is
            # processed (r68-4): the scan
            # used to stop at the first
            # match, and one record whose
            # reclaim kept failing
            # starved every later record
            # naming the same
            # description. A record drops
            # only when its reclaim lands
            # and restoration is proven —
            # the sampled offset is the
            # record's original.
            matches = []
            for _ in range(8):
                try:
                    matches = [
                        (key, candidate)
                        for key, candidate in list(
                            cls
                            ._stranded_stamp_records
                            .items())
                        if key not in suppress
                        and candidate[
                            "identity"][:3]
                        == identity[:3]
                        and (candidate.get(
                                "restored")
                            or cls
                            ._record_has_orphan(
                                candidate))]
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
            for key, candidate in matches:
                if cls._reclaim_orphaned_restore(
                        candidate, suppress,
                        _record_key=key) \
                        and identity[3] \
                        == candidate.get(
                            "original_offset"):
                    cls._drop_stranded_stamp(
                        key,
                        candidate["identity"],
                        suppress)
            return identity
        original = record["original_offset"]
        for _ in range(8):
            try:
                os.lseek(
                    fd, original, os.SEEK_SET)
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        fresh = cls._fd_description_identity(fd)
        if fresh is not None \
                and fresh[:3] == identity[:3] \
                and fresh[3] == original:
            # Restoration proven (r64-5): only
            # now may the record drop. The
            # record used to drop
            # unconditionally, so a restore
            # whose lseek exhausted returned
            # the sentinel itself as the
            # captured identity and the next
            # stamp saved it as the resting
            # offset. An orphaned restore
            # handle recorded on the record
            # (r66-12) reclaims first: the
            # record drops only once the
            # handle's close lands, so a
            # faulted reclaim keeps the
            # record for the next capture
            # instead of orphaning the
            # handle a second time. A
            # failed reclaim marks the
            # record restored (r67-10) so
            # the scan above keeps it
            # reachable at the resting
            # offset instead of stranding
            # it under the healed
            # sentinel key.
            if cls._reclaim_orphaned_restore(
                    record, suppress,
                    _record_key=identity[3]):
                cls._drop_stranded_stamp(
                    identity[3],
                    record["identity"],
                    suppress)
            else:
                cls._mark_stamp_restored(record)
            return fresh
        # Restoration unproven: keep the
        # record for the next capture and
        # report no identity, so the caller
        # takes its single armed close
        # instead of stamping over a
        # sentinel it cannot account for.
        return None

    @classmethod
    def _heal_suppress_set(cls, suppress):
        # Normalize a heal-suppression
        # value to a frozenset of
        # sentinels (r67-3): callers
        # pass None, one sentinel, or
        # an inherited set, and nested
        # closes union their own live
        # stamp into the inherited set
        # instead of replacing it.
        if suppress is None:
            return frozenset()
        if isinstance(suppress, int):
            return frozenset((suppress,))
        return frozenset(suppress)

    @classmethod
    def _stranded_fallback_get(cls, fd):
        # The fallback-slot record for fd, or
        # None. Bounded-retry and never raising
        # like the registry get.
        for _ in range(8):
            try:
                for slot in cls \
                        ._stranded_dup_sentinel_fallback_slots:
                    if slot[0] == fd \
                            and slot[1] is not None:
                        return slot[1]
                return None
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _stranded_registry_get(cls, fd):
        # The registry record for fd (dict first,
        # then the fallback slots), or None.
        # Bounded-retry and never raising
        # (r59-1): callers include the verified
        # close's entry, where an escape would
        # abort the close before it starts.
        for _ in range(8):
            try:
                record = \
                    cls._stranded_dup_sentinels.get(fd)
                if record is not None:
                    return record
                return cls._stranded_fallback_get(fd)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _stranded_registry_get_strict(cls, fd):
        # (record, read): the registry
        # record for fd with exhaustion
        # distinguishable from absence
        # (r67-5). The lenient get
        # returns the same None for
        # both, and the displaced-stamp
        # verdict read an exhausted
        # lookup as "no displaced
        # stamp" and counted a landing.
        for _ in range(8):
            try:
                record = \
                    cls._stranded_dup_sentinels.get(fd)
                if record is not None:
                    return record, True
                for slot in cls \
                        ._stranded_dup_sentinel_fallback_slots:
                    if slot[0] == fd \
                            and slot[1] is not None:
                        return slot[1], True
                return None, True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None, False

    @classmethod
    def _clear_stranded_fallback(cls, fd):
        # Drop every fallback slot naming fd.
        # Bounded and never raising; called
        # from stamp/restore windows that already
        # hold _fd_reclaim_lock.
        for _ in range(8):
            try:
                for slot in cls \
                        ._stranded_dup_sentinel_fallback_slots:
                    if slot[0] == fd:
                        slot[0] = None
                        slot[1] = None
                        slot[2] = 0
                return
            except BaseException as exc:
                cls._note_close_interrupt(exc)

    @classmethod
    def _stranded_registry_drop(cls, fd, record):
        # Remove exactly the record object a
        # landed close snapshotted (r59-4),
        # under the reclaim lock the stamp and
        # registration windows hold, so a fresh
        # record a concurrent stamp registered
        # for a reused number survives. Bounded
        # and never raising: a cleanup fault
        # leaves the stale record for the stamp
        # path's own stale checks.
        for _ in range(8):
            try:
                with cls._fd_reclaim_lock:
                    if cls._stranded_dup_sentinels.get(
                            fd) is record:
                        cls._stranded_dup_sentinels.pop(
                            fd, None)
                    for slot in cls \
                            ._stranded_dup_sentinel_fallback_slots:
                        if slot[0] == fd \
                                and slot[1] is record:
                            slot[0] = None
                            slot[1] = None
                            slot[2] = 0
                return
            except BaseException as exc:
                cls._note_close_interrupt(exc)

    # kcmp(2) probe cache for close verification
    # (r57-1): None = unprobed, False = unavailable,
    # else (libc, syscall number). A (device, inode,
    # flags, offset) tuple cannot distinguish two
    # independent opens of one directory with equal
    # flags at offset 0 — exactly the descriptions a
    # rival pin or setup open creates — so tuple
    # verification alone retries a landed close
    # against a same-tuple rival. kcmp with
    # KCMP_FILE compares open descriptions exactly:
    # a guard duplicate held across the close lets
    # every retry prove the number still names the
    # owned description before closing again.
    _kcmp_state = None

    # First interrupt recorded by the close-verification
    # helpers on this thread (r58-1): capture, guard
    # scan/dup, verification, and probe faults used to
    # swallow interrupts, so a cancelled call could
    # report clean evidence. Helpers note interrupts
    # here (first wins, OSErrors excluded) and
    # _close_descriptor_verified merges the note into
    # its returned ``noted``. The stamp path takes the
    # note explicitly and re-notes it as an attempt
    # interrupt.
    _close_noted_local = threading.local()

    @classmethod
    def _note_close_interrupt(cls, exc):
        # Bounded-retry and never raising (r59-1):
        # an interrupt delivered inside the noting
        # store itself used to escape the helper
        # that was recording an earlier interrupt,
        # aborting the close mid-verification and
        # leaking its guard. The store retries
        # past finite interrupts like every other
        # cleanup here; first wins, OSErrors
        # excluded. Past the bound the note may be
        # lost under a persistent fault, but the
        # noting path never replaces the outcome
        # it was recording.
        if isinstance(exc, OSError):
            return
        for _ in range(8):
            try:
                if getattr(cls._close_noted_local,
                           "noted", None) is None:
                    cls._close_noted_local.noted = exc
                return
            except BaseException:
                continue

    @classmethod
    def _take_close_noted(cls):
        # Bounded-retry and never raising (r59-1):
        # an interrupt at the clear inside the
        # take used to escape _finish after the
        # close had landed, and the caller's retry
        # then reset the note away unrecorded.
        # The captured note is sticky across the
        # retries (r60-1): a clear that lands and
        # then faults — or an interrupt at the
        # return after the clear — used to make
        # the retry re-read the cleared store
        # and return None, losing the note the
        # first pass had already captured. A
        # fault inside the take is itself noted
        # (r61-1): with the store empty, an
        # interrupt at the clear or the return
        # used to be swallowed by the retry, so
        # a call cancelled at that boundary
        # reported clean evidence. Noting it
        # lands it in the empty store, the retry
        # captures and returns it, and
        # first-wins still governs when the
        # store already holds an earlier note —
        # the noted fault drops against it and
        # the sticky capture returns the earlier
        # note.
        captured = None
        for _ in range(8):
            try:
                current = getattr(
                    cls._close_noted_local,
                    "noted", None)
                if captured is None:
                    captured = current
                cls._close_noted_local.noted = None
                return captured
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                continue
        return captured

    @classmethod
    def _take_close_noted_with_fault(cls):
        # The take, surfacing its own first
        # fault distinctly (r62-10): with a
        # stale note in the store, an
        # interrupt inside the take drops
        # against the stale note first-wins,
        # and the entry clear then discards
        # the taken stale note as predating
        # the close — losing the take's own
        # interrupt with it. Returning the
        # fault beside the captured note
        # lets the entry clear re-note it
        # into the emptied store. The fault
        # is also noted into the store like
        # the plain take's, so an empty-store
        # fault is captured and returned as
        # the note itself.
        captured = None
        first_fault = None
        for _ in range(8):
            try:
                current = getattr(
                    cls._close_noted_local,
                    "noted", None)
                if captured is None:
                    captured = current
                cls._close_noted_local.noted = None
                return captured, first_fault
            except BaseException as exc:
                if first_fault is None:
                    first_fault = exc
                cls._note_close_interrupt(exc)
                continue
        return captured, first_fault

    @classmethod
    def _peek_close_noted(cls):
        # Faults inside the peek are noted like
        # the take's (r61-1): a peek whose read
        # or return faulted used to swallow the
        # interrupt and report None, and the
        # outermost take then found an empty
        # store. Noting lands the fault in an
        # empty store for the retry to return,
        # and drops it against an earlier note
        # first-wins.
        for _ in range(8):
            try:
                return getattr(
                    cls._close_noted_local,
                    "noted", None)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                continue
        return None

    @classmethod
    def _peek_close_noted_strict(cls):
        # One strict read of the note store for
        # the verified close's entry clear
        # (r61-1): (value, True) when the read
        # landed cleanly, (fault, False) when
        # the read or its return faulted. The
        # fault is noted before returning, so
        # it lands in an empty store and drops
        # against an earlier note; the caller
        # distinguishes the two by identity
        # against the take's result.
        try:
            return getattr(
                cls._close_noted_local,
                "noted", None), True
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return exc, False

    @classmethod
    def _kcmp_probe(cls, witness_fd=None):
        state = cls._kcmp_state
        if state is not None:
            return state
        try:
            import ctypes
            import platform

            sysno = {"x86_64": 312,
                     "aarch64": 272}.get(
                         platform.machine())
            if sysno is None:
                cls._kcmp_state = False
                return False
            libc = ctypes.CDLL(
                "libc.so.6", use_errno=True)
        except OSError as exc:
            if exc.errno in (errno.EMFILE,
                             errno.ENFILE,
                             errno.EAGAIN,
                             errno.EINTR,
                             errno.ENOMEM):
                # Transient load failure (r59-2;
                # ENOMEM added r61-2): dlopen
                # opens files and allocates, so
                # descriptor or memory exhaustion
                # says nothing about kcmp
                # availability; reprobe instead of
                # caching unavailable forever.
                return None
            cls._kcmp_state = False
            return False
        except BaseException as exc:
            # A probe interrupt proves nothing about
            # kcmp availability (r58-2): note it and
            # leave the cache unprobed so a later
            # close reprobes instead of demoting
            # every close to tuple verification
            # forever.
            cls._note_close_interrupt(exc)
            return None
        # The self-test compares a witness
        # descriptor with itself (r62-8/9):
        # the caller already holds the
        # descriptor being verified, so the
        # probe needs no pipe pair of its
        # own. The pipe acquisition it
        # replaces recovered a lost pair by
        # snapshot diff — exactly-two-new-
        # FIFOs matching a foreign thread's
        # ordinary pipe as readily as its
        # own, closing both foreign ends —
        # and a successfully assigned pair
        # still leaked when an interrupt
        # landed before its cleanup finally
        # was installed. A witness that
        # proves gone (EBADF) is transient,
        # never a definitive answer.
        if witness_fd is None:
            return None
        try:
            ctypes.set_errno(0)
            rc = libc.syscall(
                sysno, os.getpid(), os.getpid(),
                0, witness_fd, witness_fd)
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            rc = None
        if rc is None:
            return None
        if rc != 0:
            if rc < 0 and ctypes.get_errno() in (
                    errno.EINTR, errno.EAGAIN,
                    errno.EBADF):
                # Transient syscall answer (r59-2;
                # EBADF added r62-8 for a witness
                # descriptor that closed before
                # the self-test): an interrupted,
                # would-block, or witness-less
                # kcmp proves nothing about
                # availability, so it reprobes
                # instead of demoting every later
                # close to tuple verification
                # forever. A definitive answer
                # (ENOSYS, EINVAL, EPERM under a
                # seccomp/ptrace policy, or an
                # impossible positive comparison
                # of a descriptor with itself)
                # still caches unavailable.
                return None
            cls._kcmp_state = False
            return False
        cls._kcmp_state = (libc, sysno)
        return cls._kcmp_state

    @classmethod
    def _fd_same_description(cls, fd, guard):
        """Whether fd and guard name one open description.

        True: same description. False: fd is gone or
        names a different description (its close
        landed; a reused number belongs to its new
        owner). None: unverifiable — callers must not
        close on an unverifiable verdict. The
        wrapper retries escapes bounded (r59-1):
        an interrupt delivered at any line of the
        verdict — the syscall call itself, a
        return — notes and re-derives the verdict
        instead of escaping the close and leaking
        its guard.
        """
        for _ in range(8):
            try:
                return cls._fd_same_description_once(
                    fd, guard)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _fd_same_description_once(cls, fd, guard):
        state = cls._kcmp_probe(fd)
        if not state:
            return None
        libc, sysno = state
        try:
            import ctypes
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None

        try:
            os.fstat(fd)
        except OSError as exc:
            return False \
                if exc.errno == errno.EBADF else None
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None
        try:
            os.fstat(guard)
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None
        try:
            ctypes.set_errno(0)
            rc = libc.syscall(
                sysno, os.getpid(), os.getpid(),
                0, fd, guard)
        except BaseException as exc:
            # The syscall call itself faulted
            # (r59-1): it proves nothing either
            # way, so the verdict is unverifiable
            # and the interrupt is noted instead
            # of escaping the close.
            cls._note_close_interrupt(exc)
            return None
        if rc == 0:
            return True
        if rc > 0:
            return False
        # EBADF proves the close landed; every
        # other errno (EINTR, EAGAIN, EPERM,
        # EINVAL) is unverifiable and the caller
        # leaks rather than closing blind.
        return False \
            if ctypes.get_errno() == errno.EBADF \
            else None

    @classmethod
    def _open_fd_set_snapshot(cls):
        # A faulted scan returns None (no guard),
        # never propagates: guard acquisition is
        # an optimization of the close, and a
        # persistent scan fault must degrade the
        # close to tuple verification, not block
        # it and leak the descriptor it was
        # closing (r57-7). The wrapper retries
        # escapes bounded (r59-1): an interrupt
        # at an unguarded scan line (iteration,
        # the set add, a return) notes and
        # rescans instead of escaping guard
        # acquisition.
        for _ in range(8):
            try:
                return cls._open_fd_set_snapshot_once()
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _open_fd_set_snapshot_once(cls):
        try:
            names = os.listdir("/proc/self/fd")
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None
        result = set()
        for name in names:
            try:
                fd = int(name)
            except ValueError:
                continue
            # EBADF is a descriptor that closed
            # since the listing — legitimately
            # absent. Any other validation
            # fault makes the snapshot partial
            # (r62-6): omitting a live
            # descriptor lets a later scan
            # present it as new, and guard
            # recovery could claim a
            # pre-existing open. A partial
            # snapshot is unknown (None),
            # never evidence; EINTR retries
            # the validation bounded.
            validated = False
            gone = False
            for _ in range(8):
                try:
                    os.fstat(fd)
                    validated = True
                    break
                except OSError as exc:
                    if exc.errno == errno.EBADF:
                        gone = True
                        break
                    if exc.errno == errno.EINTR:
                        continue
                    return None
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
                    return None
            if validated:
                result.add(fd)
            elif not gone:
                # EINTR exhaustion (r63-7): the
                # descriptor was never validated,
                # so this snapshot is partial;
                # returning it as complete lets a
                # later scan present the live
                # alias as new. Partial is None.
                return None
        return result

    @classmethod
    def _store_guard_box(cls, box, guard):
        # Record a proven guard in the caller's
        # box the moment its number is known
        # (r61-3), bounded and never raising:
        # an escape at any later boundary —
        # the acquisition's return, the reclaim
        # lock's release, the wrapper's return
        # — then recovers the guard from the
        # box instead of re-duping and leaking
        # the landed duplicate. Past the bound
        # the guard may still leak on a later
        # escape (bounded, like every other
        # persistent-fault leak here).
        if box is None:
            return False
        for _ in range(8):
            try:
                box["guard"] = guard
                return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _clear_guard_box(cls, box):
        # Drop the boxed guard once its number
        # is held in a caller local, bounded
        # and never raising. Exhaustion leaves
        # the box stale, but the box is local
        # to one verified close and no later
        # recovery reads it once the caller
        # holds the guard.
        if box is None:
            return
        for _ in range(8):
            try:
                box["guard"] = None
                return
            except BaseException as exc:
                cls._note_close_interrupt(exc)

    @classmethod
    def _recover_boxed_guard(cls, fd, _guard_depth,
                             box,
                             _heal_suppress=None):
        # The guard a faulted acquisition
        # already proved, recovered from the
        # caller's box (r61-3), or None when
        # the box holds no usable guard. The
        # box is created fresh by the verified
        # close and written only by its own
        # acquisition, so a boxed number is
        # certainly this acquisition's dup: a
        # verdict proving it no longer names
        # fd's description (fd closed or
        # reused past the escape) closes it
        # verified as cleanup instead of
        # leaking it, and an unverifiable
        # verdict adopts it — the close loop's
        # own verdicts govern its retries, and
        # its first close is the owned close
        # either way. The box is left holding
        # the guard on adoption; the caller
        # clears it once the number is in a
        # local, so an escape at the return
        # carrying the guard back still
        # recovers it.
        if box is None:
            return None
        entry = None
        for _ in range(8):
            try:
                entry = box.get("guard")
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        if entry is None:
            return None
        # The box holds the slot and its
        # close receipt in one published
        # entry (r64-10): a placeholder
        # close that landed before its
        # box-clear faulted replays the
        # receipt's landed outcome here
        # instead of fresh-closing the
        # number a rival reused.
        try:
            guard = entry["fd"]
            guard_receipt = entry["receipt"]
        except BaseException as exc:
            # An unreadable entry is
            # unknown, never absent
            # (r68-3): recovery claims
            # nothing and the box keeps
            # the slot for a later
            # recovery.
            cls._note_close_interrupt(exc)
            return None
        # The receipt state reads strict
        # (r65-10): exhausted landed
        # reads used to fall through to
        # the identity verdicts, and a
        # spent slot whose number a
        # rival dup reused adopted and
        # closed as the guard. An
        # unreadable state, or a
        # recorded arm with no readable
        # landing proof, gives no
        # positive proof the reservation
        # survived: recovery claims
        # nothing and closes nothing.
        guard_state = cls._receipt_state(
            guard_receipt)
        if guard_state is None:
            return None
        if guard_state["landed"]:
            cls._clear_guard_box(box)
            return None
        if guard_state["started"] \
                and guard_state["close_armed"] \
                and not guard_state[
                    "not_landed_proven"]:
            return None
        verdict = None
        for _ in range(3):
            verdict = cls._fd_same_description(
                guard, fd)
            if verdict is not None:
                break
        if verdict is None:
            # A reserved slot whose dup2 never
            # landed still names the
            # placeholder (r63-6): its
            # (device, inode) differs from
            # fd's, which distinguishes it
            # from a landed guard even when
            # kcmp is unverifiable. Adopting
            # the placeholder as a guard would
            # make every later verdict false.
            guard_identity = \
                cls._fd_description_identity(guard)
            fd_identity = \
                cls._fd_description_identity(fd)
            if guard_identity is not None \
                    and fd_identity is not None \
                    and guard_identity[:2] \
                    != fd_identity[:2]:
                verdict = False
        if verdict is False:
            _landed, guard_noted = \
                cls._close_descriptor_verified(
                    guard, _guard_depth + 1,
                    _receipt=guard_receipt,
                    _heal_suppress=_heal_suppress)
            if guard_noted is not None:
                cls._note_close_interrupt(
                    guard_noted)
            # The box clears only
            # behind a landed close
            # (r68-3): clearing past an
            # unlanded cleanup dropped
            # the last reference to a
            # live boxed slot.
            if _landed:
                cls._clear_guard_box(box)
            return None
        return guard

    @classmethod
    def _acquire_close_guard(cls, fd, _guard_depth=0,
                             _guard_box=None,
                             _heal_suppress=None):
        # Bounded-retry wrapper (r60-3): an
        # escape from the acquisition — a probe
        # return preempted, a return or lock
        # boundary interrupt — used to abort
        # the verified close before any close
        # attempt, leaking the descriptor (an
        # unpin whose stack entry was already
        # removed could never retry it). The
        # wrapper notes escapes and re-derives
        # the guard like the verdict and scan
        # wrappers; past the bound the close
        # degrades to tuple verification. A
        # dup that landed before the escape is
        # recovered from the guard box rather
        # than re-duped (r61-3): re-deriving
        # blind leaked one guard per retry —
        # eight across the bound — while the
        # boxed guard is adopted after a kcmp
        # verdict, so the retry leaks nothing.
        if _guard_box is None:
            _guard_box = {}
        for _ in range(8):
            try:
                return cls._acquire_close_guard_once(
                    fd, _guard_depth, _guard_box,
                    _heal_suppress)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                recovered = \
                    cls._recover_boxed_guard(
                        fd, _guard_depth,
                        _guard_box,
                        _heal_suppress)
                if recovered is not None:
                    for _ in range(8):
                        try:
                            return recovered
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                    return recovered
        return None

    @classmethod
    def _acquire_close_guard_once(cls, fd, _guard_depth=0,
                                  _guard_box=None,
                                  _heal_suppress=None):
        """Duplicate fd as a close-verification guard.

        The dup runs under the reclaim lock on a
        reserved slot: a placeholder descriptor
        occupies the number, the slot and its
        close receipt publish in the caller's
        box in one store, and dup2 replaces the
        placeholder atomically (r63-6), so the
        guard's ownership is proven by
        construction and an escape at any later
        boundary recovers the number from the
        box. Returns the guard number, or None
        when no guard could be proven (kcmp
        unavailable or the dup failed closed) —
        callers then fall back to tuple
        verification. Interrupts the
        acquisition absorbs are noted for the
        caller's ``noted`` (r58-1), and a
        placeholder whose dup2 never landed
        closes through its receipt instead of
        a single-shot close a preempted attempt
        would leak.
        """
        # A transient probe answer (None) retries
        # bounded before degrading this close to
        # tuple verification (r59-2): a probe
        # interrupt or a momentary descriptor
        # exhaustion would otherwise demote the
        # close even though an immediate reprobe
        # proves the guard. A definitive False
        # still falls back at once.
        probe_state = None
        for _ in range(3):
            probe_state = cls._kcmp_probe(fd)
            if probe_state:
                break
            if probe_state is False:
                return None
        if not probe_state:
            return None
        with cls._fd_reclaim_lock:
            # Reserved-slot dup (r63-6): the
            # guard number is reserved before
            # the dup runs — a placeholder
            # descriptor occupies the slot, the
            # slot is boxed, and dup2 replaces
            # the placeholder atomically. A
            # scan of new descriptors could
            # only prove a shared description,
            # which a foreign alias dup'ed
            # after the snapshot also has; the
            # reserved slot proves ownership:
            # only this dup2 can turn the
            # placeholder into fd's
            # description. The box is consulted
            # before any new reservation
            # (r62-7), and a boxed slot is
            # recovered (or closed as a
            # placeholder) instead of being
            # overwritten by a later scan
            # (r63-8).
            for _ in range(4):
                boxed = None
                if _guard_box is not None:
                    for _ in range(8):
                        try:
                            boxed = _guard_box.get(
                                "guard")
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                if boxed is not None:
                    recovered = cls \
                        ._recover_boxed_guard(
                            fd, _guard_depth,
                            _guard_box,
                            _heal_suppress)
                    if recovered is not None:
                        return recovered
                    # The boxed slot proved to
                    # be a placeholder (or a
                    # stale guard) and was
                    # closed and cleared by the
                    # recovery; reserve afresh.
                    continue
                slot = None
                entry = None
                # The slot receipt is
                # preallocated before the
                # open (r65-9): every close
                # of this slot — the
                # not-published path, the
                # dup2-failure path, and
                # both layered finallys —
                # replays this one receipt.
                # Each used to mint a fresh
                # receipt when the entry
                # construction faulted, so
                # the second finally could
                # fresh-close a rival that
                # reused the number.
                slot_receipt = {}
                published = False
                adopted = False

                def _close_unadopted_slot():
                    # Receipt-close an assigned
                    # slot no adoption claimed
                    # (r64-8): the recovery
                    # block after a faulted
                    # box store used to be
                    # the last chance to
                    # close it, and a fault
                    # at its first statement
                    # lost the number. A
                    # boxed slot whose dup2
                    # landed stays for
                    # recovery adoption.
                    if slot is None or adopted:
                        return
                    receipt = slot_receipt
                    boxed = None
                    if _guard_box is not None:
                        for _ in range(8):
                            try:
                                boxed = _guard_box.get(
                                    "guard")
                                break
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
                    if entry is not None \
                            and boxed is entry:
                        # A spent slot is not
                        # kept for adoption
                        # (r65-10): a recorded
                        # arm with no readable
                        # landing proof gives
                        # no positive proof the
                        # reservation survived,
                        # so the receipted
                        # close below replays
                        # the decision instead
                        # of a verdict adopting
                        # a possible rival dup.
                        # An unreadable state
                        # keeps the slot boxed
                        # and fails closed.
                        slot_state = cls \
                            ._receipt_state(
                                slot_receipt)
                        if slot_state is None:
                            return
                        if not (
                                slot_state["started"]
                                and slot_state[
                                    "close_armed"]
                                and not slot_state[
                                    "not_landed_proven"]):
                            verdict = None
                            for _ in range(3):
                                verdict = cls \
                                    ._fd_same_description(
                                        slot, fd)
                                if verdict is not None:
                                    break
                            if verdict is True:
                                return
                            if verdict is None:
                                slot_identity = cls \
                                    ._fd_description_identity(
                                        slot)
                                fd_identity = cls \
                                    ._fd_description_identity(
                                        fd)
                                if slot_identity is not None \
                                        and fd_identity \
                                        is not None \
                                        and slot_identity[:2] \
                                        == fd_identity[:2]:
                                    return
                    landed = False
                    for _ in range(8):
                        try:
                            landed, slot_noted = cls \
                                ._close_descriptor_verified(
                                    slot,
                                    _guard_depth + 1,
                                    _receipt=receipt,
                                    _heal_suppress=_heal_suppress)
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                    else:
                        return
                    if slot_noted is not None:
                        cls._note_close_interrupt(
                            slot_noted)
                    if landed:
                        cls._clear_guard_box(
                            _guard_box)

                try:
                    try:
                        try:
                            slot = os.open(
                                "/dev/null",
                                os.O_RDONLY | os.O_CLOEXEC)
                            # Box the slot and its
                            # receipt in one store
                            # before dup2 (r64-8/10):
                            # an escape at any later
                            # boundary recovers this
                            # number, and the recovery
                            # verdict tells a landed
                            # dup2 (adopt) from the
                            # placeholder (receipted
                            # close). The open and the
                            # store share one guarded
                            # region: an interrupt
                            # between the open's return
                            # and the store used to
                            # lose an assigned slot no
                            # record contained.
                            entry = {
                                "fd": slot,
                                "receipt": slot_receipt}
                            published = cls \
                                ._store_guard_box(
                                    _guard_box, entry)
                        except OSError:
                            if slot is None:
                                return None
                            published = False
                        except BaseException as exc:
                            cls._note_close_interrupt(exc)
                            published = False
                        if not published:
                            if slot is None:
                                continue
                            boxed = None
                            if _guard_box is not None:
                                for _ in range(8):
                                    try:
                                        boxed = _guard_box.get(
                                            "guard")
                                        break
                                    except BaseException as exc:
                                        cls._note_close_interrupt(
                                            exc)
                            if entry is not None \
                                    and boxed is entry:
                                published = True
                            else:
                                # Both locals None
                                # used to compare
                                # equal here
                                # (r65-9): an
                                # interrupt between
                                # the open and the
                                # entry construction
                                # left boxed and
                                # entry both None,
                                # and the identity
                                # test falsely
                                # authorized dup2
                                # onto an unpublished
                                # slot. Publication
                                # now requires a
                                # constructed entry.
                                receipt = slot_receipt
                                _landed, slot_noted = cls \
                                    ._close_descriptor_verified(
                                        slot,
                                        _guard_depth + 1,
                                        _receipt=receipt,
                                    _heal_suppress=_heal_suppress)
                                if slot_noted is not None:
                                    cls._note_close_interrupt(
                                        slot_noted)
                                if not _landed:
                                    # The slot stays
                                    # boxed for
                                    # recovery
                                    # (r68-3): an
                                    # unlanded
                                    # cleanup keeps
                                    # its recovery
                                    # reference
                                    # instead of
                                    # dropping it.
                                    cls._store_guard_box(
                                        _guard_box,
                                        entry)
                                continue
                        dup2_landed = False
                        for _ in range(4):
                            try:
                                os.dup2(
                                    fd, slot,
                                    inheritable=False)
                                dup2_landed = True
                                break
                            except OSError:
                                break
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
                                verdict = None
                                for _ in range(3):
                                    verdict = cls \
                                        ._fd_same_description(
                                            slot, fd)
                                    if verdict is not None:
                                        break
                                if verdict is True:
                                    dup2_landed = True
                                    break
                                if verdict is False:
                                    # The dup2 did not
                                    # land, or fd is gone:
                                    # retry the dup2 while
                                    # fd still exists.
                                    try:
                                        os.fstat(fd)
                                    except OSError:
                                        break
                                    except BaseException:
                                        break
                                    continue
                                # Verdict unverifiable: the
                                # placeholder identity
                                # distinguishes a landed
                                # dup2 (slot names fd's
                                # file) from the placeholder
                                # (r63-6).
                                slot_identity = cls \
                                    ._fd_description_identity(
                                        slot)
                                fd_identity = cls \
                                    ._fd_description_identity(
                                        fd)
                                if slot_identity is not None \
                                        and fd_identity \
                                        is not None:
                                    if slot_identity[:2] \
                                            == fd_identity[:2]:
                                        dup2_landed = True
                                        break
                                    continue
                                break
                        if dup2_landed:
                            adopted = True
                            return slot
                        # No proven guard on this slot:
                        # close the placeholder through
                        # the verified path and clear
                        # the box, then degrade to tuple
                        # verification (the caller's
                        # fallback) instead of claiming
                        # an unproven descriptor.
                        _landed, slot_noted = cls \
                            ._close_descriptor_verified(
                                slot, _guard_depth + 1,
                                _receipt=slot_receipt,
                                _heal_suppress=_heal_suppress)
                        if slot_noted is not None:
                            cls._note_close_interrupt(
                                slot_noted)
                        # The box clears only
                        # behind a landed
                        # placeholder close
                        # (r68-3); an unlanded
                        # one keeps the boxed
                        # slot for recovery
                        # instead of dropping
                        # its last reference.
                        if _landed:
                            cls._clear_guard_box(
                                _guard_box)
                        return None
                    finally:
                        _close_unadopted_slot()
                finally:
                    _close_unadopted_slot()
            return None

    @classmethod
    def _fd_description_identity(cls, fd):
        # (device, inode, flags, offset) naming one
        # open description, or None when it cannot
        # be captured. Fallback verification only:
        # two independent opens of one directory
        # can share this tuple, so it never outranks
        # a kcmp guard verdict (r57-1). The wrapper
        # retries escapes bounded (r59-1) so an
        # interrupt at a capture return notes and
        # re-derives instead of escaping the close.
        for _ in range(8):
            try:
                return cls._fd_description_identity_once(
                    fd)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _fd_description_identity_once(cls, fd):
        try:
            stat = os.fstat(fd)
            flags = fcntl.fcntl(fd, fcntl.F_GETFL)
            offset = os.lseek(fd, 0, os.SEEK_CUR)
            # The per-descriptor flags (r66-14)
            # ride along as a fifth element:
            # an ordinary dup of a surviving
            # alias onto a just-freed number
            # reproduces the description tuple
            # exactly, but dup clears the
            # close-on-exec descriptor flag
            # our dup2/open paths set, so the
            # descriptor flags distinguish the
            # owned descriptor from its dup
            # replacement where the
            # description tuple cannot.
            fd_flags = fcntl.fcntl(
                fd, fcntl.F_GETFD)
            return (stat.st_dev, stat.st_ino,
                    flags, offset, fd_flags)
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None

    @classmethod
    def _fd_description_matches(cls, fd, identity):
        # True: fd still names the captured tuple.
        # False: gone (EBADF) or different — the
        # owned close landed. None: verification
        # itself faulted; it proves nothing either
        # way, and callers must not close on it
        # (r57-2: a faulted verification previously
        # answered True and the blind retry closed
        # a rival). The wrapper retries escapes
        # bounded (r59-1) like the capture.
        for _ in range(8):
            try:
                return cls._fd_description_matches_once(
                    fd, identity)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _fd_description_matches_once(cls, fd, identity):
        try:
            stat = os.fstat(fd)
            if (stat.st_dev, stat.st_ino) \
                    != identity[:2]:
                return False
            if fcntl.fcntl(fd, fcntl.F_GETFL) \
                    != identity[2]:
                return False
            if len(identity) > 4 \
                    and fcntl.fcntl(
                        fd, fcntl.F_GETFD) \
                    != identity[4]:
                return False
            return os.lseek(fd, 0, os.SEEK_CUR) \
                == identity[3]
        except OSError as exc:
            return False \
                if exc.errno == errno.EBADF else None
        except BaseException as exc:
            cls._note_close_interrupt(exc)
            return None

    @classmethod
    def _receipt_store(cls, receipt, key, value):
        # Bounded receipt store (r63-4): the
        # fallback close records its stamp
        # proof in the receipt before the
        # stamp lands, so a re-entry after an
        # interrupt can prove the descriptor
        # is still its own and reclaim it
        # instead of leaking it behind a
        # started receipt.
        if receipt is None:
            return False
        for _ in range(8):
            try:
                receipt[key] = value
                return True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return False

    @classmethod
    def _receipt_get(cls, receipt, key):
        if receipt is None:
            return None
        for _ in range(8):
            try:
                return receipt.get(key)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _receipt_get_strict(cls, receipt, key):
        # (value, read): exhaustion is
        # distinguishable from an absent
        # entry (r65-11). _receipt_get
        # returns the same None for both,
        # and a replay that read an
        # exhausted restore entry as
        # absent reported the handle
        # reclaimed over a live
        # descriptor.
        if receipt is None:
            return None, True
        for _ in range(8):
            try:
                return receipt.get(key), True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None, False

    @classmethod
    def _stamp_proof_read(cls, receipt):
        # (proof, read): the receipt's
        # generation-bound stamp proof
        # (r67-7), read strict like
        # _receipt_get_strict. The proof
        # is one dict value published in
        # a single store, so a reader
        # can never pair one attempt's
        # stamped identity with another
        # attempt's proven flag — the
        # field-by-field publication
        # let a fresh attempt inherit a
        # prior attempt's committed
        # proof when its first flag
        # store exhausted.
        if receipt is None:
            return None, True
        for _ in range(8):
            try:
                proof = receipt.get("stamp_proof")
                if proof is not None \
                        and not isinstance(
                            proof, dict):
                    return None, False
                return proof, True
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None, False

    @classmethod
    def _stamp_proof_store(cls, receipt, proof):
        # Publish a stamp proof in one
        # store (r67-7): the generation,
        # capture identity, candidate,
        # and proven flags move
        # together, so no exhausted
        # store can leave a candidate
        # paired with a stale proven
        # flag. The legacy fields
        # mirror best-effort for
        # readers that predate the
        # proof dict; _receipt_state
        # derives from the proof
        # whenever one is present and
        # never trusts the mirror over
        # it.
        if receipt is None:
            return False
        if not cls._receipt_store(
                receipt, "stamp_proof", proof):
            return False
        cls._receipt_store(
            receipt, "identity",
            proof.get("identity"))
        cls._receipt_store(
            receipt, "original_offset",
            proof.get("original_offset"))
        cls._receipt_store(
            receipt, "stamp_proven",
            proof.get("stamp_proven"))
        cls._receipt_store(
            receipt, "stamp_restored",
            proof.get("stamp_restored"))
        cls._receipt_store(
            receipt, "sentinel",
            proof.get("sentinel"))
        cls._receipt_store(
            receipt, "stamped_identity",
            proof.get("stamped_identity"))
        return True

    @classmethod
    def _receipt_state(cls, receipt):
        # The receipt's decision fields
        # read as one bounded unit
        # (r65-10/11), or None when any
        # read exhausts: adoption and
        # replay decisions used to read
        # landed/armed/marker through
        # _receipt_get, whose exhaustion
        # None reads as absent — a spent
        # slot then adopted as live, and
        # an armed receipt replayed as
        # never-armed. An unreadable
        # state is unknown, never
        # evidence; callers fail closed.
        # The stamp fields derive from
        # the generation-bound proof
        # dict (r67-7) whenever one is
        # present: the proof publishes
        # in a single store, so the
        # identity, candidate, and
        # proven flag a reader sees
        # always belong to one attempt
        # generation. Legacy field
        # reads remain only for
        # receipts no stamp attempt has
        # published a proof into.
        if receipt is None:
            return None
        for _ in range(8):
            try:
                proof = receipt.get("stamp_proof")
                if proof is not None \
                        and not isinstance(
                            proof, dict):
                    return None
                if proof is not None:
                    stamped_identity = proof.get(
                        "stamped_identity")
                    identity = proof.get(
                        "identity")
                    original_offset = proof.get(
                        "original_offset")
                    sentinel = proof.get(
                        "sentinel")
                    stamp_proven = proof.get(
                        "stamp_proven")
                    stamp_restored = bool(
                        proof.get("stamp_restored"))
                    stamp_generation = proof.get(
                        "generation")
                    # The generation floor
                    # (r68-11): a stamp
                    # attempt stores its
                    # generation floor
                    # before its proof, so a
                    # proof older than the
                    # floor is a prior
                    # attempt's and reads as
                    # no proof — a bump
                    # store that exhausted
                    # used to leave the
                    # prior attempt's
                    # positive proof usable
                    # by the new attempt's
                    # replay.
                    floor = receipt.get(
                        "stamp_generation_floor")
                    if isinstance(floor, int) \
                            and not isinstance(
                                stamp_generation,
                                int):
                        stamped_identity = None
                        identity = None
                        original_offset = None
                        sentinel = None
                        stamp_proven = False
                        stamp_restored = False
                    elif isinstance(floor, int) \
                            and stamp_generation \
                            < floor:
                        stamped_identity = None
                        identity = None
                        original_offset = None
                        sentinel = None
                        stamp_proven = False
                        stamp_restored = False
                else:
                    stamped_identity = receipt.get(
                        "stamped_identity")
                    identity = receipt.get(
                        "identity")
                    original_offset = receipt.get(
                        "original_offset")
                    sentinel = receipt.get(
                        "sentinel")
                    stamp_proven = receipt.get(
                        "stamp_proven")
                    stamp_restored = bool(
                        receipt.get(
                            "stamp_restored"))
                    stamp_generation = None
                    if isinstance(
                            receipt.get(
                                "stamp_generation_floor"),
                            int):
                        # A floor with no
                        # proof (r68-11): the
                        # attempt's proof
                        # store exhausted
                        # behind its floor,
                        # and the legacy
                        # mirror fields are
                        # a prior attempt's.
                        stamped_identity = None
                        identity = None
                        original_offset = None
                        sentinel = None
                        stamp_proven = False
                        stamp_restored = False
                return {
                    "started": bool(
                        receipt.get("started")),
                    "landed": bool(
                        receipt.get("landed")),
                    "noted": receipt.get("noted"),
                    "stamped_identity":
                        stamped_identity,
                    "identity": identity,
                    "original_offset":
                        original_offset,
                    "sentinel": sentinel,
                    "close_armed": bool(
                        receipt.get("close_armed")),
                    "not_landed_proven": bool(
                        receipt.get(
                            "not_landed_proven")),
                    "stamp_proven": stamp_proven,
                    "stamp_restored":
                        stamp_restored,
                    "stamp_generation":
                        stamp_generation,
                    "restore":
                        receipt.get("restore"),
                    "guard":
                        receipt.get("guard"),
                }
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _fd_gone(cls, fd):
        # True: the number is provably
        # gone (EBADF). False: it still
        # names a descriptor. None: the
        # probe itself exhausted and
        # proves nothing (r65-2/6):
        # tuple verdicts conflate gone
        # with mismatched, and a close
        # whose stamp was never proven
        # needs the distinction before
        # counting a landing.
        for _ in range(8):
            try:
                os.fstat(fd)
                return False
            except OSError as exc:
                if exc.errno == errno.EBADF:
                    return True
                cls._note_close_interrupt(exc)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        return None

    @classmethod
    def _stamp_description(
            cls, fd, identity, receipt, noted,
            _heal_suppress=None):
        # Stamp a randomized sentinel offset
        # on fd's description and prove it
        # landed (r61-11, r63-4, r64-5): the
        # stamp proof records in the receipt
        # and the stranded-stamp registry
        # before the lseek, so an interrupt
        # at any later boundary leaves a
        # re-entry able to prove and reclaim
        # the descriptor. The proof clears
        # only once restoration is proven
        # (r65-6): an unproven stamp whose
        # restoration seeks exhausted used
        # to drop the registry record and
        # clear the receipt proof anyway,
        # leaving a surviving alias stamped
        # with no original-offset record for
        # the next capture. Returns
        # (stamped_identity, sentinel,
        # stamp_may_have_landed, noted,
        # stamp_proven); stamp_proven is
        # True only when a probe read the
        # sentinel back on the description,
        # and an unproven stamp returns its
        # candidate identity with the proof
        # kept so the close and replay fail
        # closed instead of counting a
        # landing they cannot prove. Runs
        # under the reclaim lock (the
        # caller holds it).
        original_offset = identity[3]
        proof = None
        if receipt is not None:
            # The attempt opens by bumping
            # the proof generation in one
            # checked store (r67-7): the
            # fresh proof carries this
            # attempt's capture and no
            # candidate, so every field a
            # prior attempt committed —
            # its stamped identity, its
            # proven flag — stops being
            # readable as this attempt's
            # proof in the same store
            # that records the capture.
            # The field-by-field opening
            # wrote the capture first and
            # the unproven flags later,
            # and an exhausted flag store
            # left the prior attempt's
            # stamped identity paired
            # with its proven flag for
            # replay to count landed. An
            # unrecordable generation
            # bump aborts the stamp
            # before any seek; the caller
            # takes its single armed
            # close at the resting tuple.
            prior, prior_read = cls \
                ._stamp_proof_read(receipt)
            if not prior_read:
                # Abort (r68-11): with
                # the prior proof
                # unreadable, no floor
                # can retire it, and an
                # armed close now would
                # let replay count the
                # resting tuple landed
                # behind the prior
                # attempt's proof.
                return (None, None, False,
                        noted, False, True)
            generation = 1
            if prior is not None:
                prior_generation = prior.get(
                    "generation")
                if isinstance(
                        prior_generation, int):
                    generation = \
                        prior_generation + 1
            # The generation floor lands
            # before the proof (r68-11):
            # once the floor reads back,
            # _receipt_state retires
            # every older proof, so a
            # proof store that exhausts
            # leaves no usable prior
            # proof. A floor that cannot
            # land aborts the attempt
            # before any marker is
            # consumed or any close
            # armed.
            if not cls._receipt_store(
                    receipt,
                    "stamp_generation_floor",
                    generation):
                return (None, None, False,
                        noted, False, True)
            proof = {
                "generation": generation,
                "identity": identity,
                "original_offset":
                    original_offset,
                "sentinel": None,
                "stamped_identity": None,
                "stamp_proven": False,
                "stamp_restored": False}
            if not cls._stamp_proof_store(
                    receipt, proof):
                return (None, None, False,
                        noted, False, False)
        sentinel = None
        stamped_identity = None
        stamp_may_have_landed = False
        stamp_proven = False
        candidate = None
        candidate_identity = None
        for _ in range(8):
            try:
                candidate = int.from_bytes(
                    os.urandom(6), "little") \
                    % ((1 << 43) - 1) + 1
                if candidate == original_offset:
                    continue
                candidate_identity = \
                    identity[:3] + (candidate,) \
                    + identity[4:]
                if receipt is not None:
                    # The candidate publishes
                    # as one proof value
                    # (r67-7): sentinel,
                    # stamped identity, and
                    # the unproven flags move
                    # in a single store under
                    # this attempt's
                    # generation, so an
                    # exhausted store leaves
                    # the generation's empty
                    # proof — never a
                    # candidate replay could
                    # pair with another
                    # attempt's proven flag.
                    proof = dict(
                        proof,
                        sentinel=candidate,
                        stamped_identity=
                        candidate_identity,
                        stamp_proven=False,
                        stamp_restored=False)
                    if not cls._stamp_proof_store(
                            receipt, proof):
                        break
                # Register the stamp before
                # it lands (r64-5): a close
                # that escapes before
                # restoration — receipt-free
                # ones included — leaves
                # the record for the next
                # capture to restore from.
                # An unregistrable stamp
                # never lands. The may-have-
                # landed flag sets before the
                # registration (r66-8): an
                # interrupt between the
                # registration returning and
                # the flag store used to skip
                # the exception path's
                # restoration and retirement,
                # abandoning a live registry
                # record for an offset that
                # never installed. With the
                # flag set first, the handler
                # probes and retires the
                # record either way.
                stamp_may_have_landed = True
                if not cls \
                        ._register_stranded_stamp(
                            candidate,
                            candidate_identity,
                            original_offset):
                    break
                os.lseek(
                    fd, candidate, os.SEEK_SET)
                stamped = \
                    cls._fd_description_identity(fd)
                if stamped is not None \
                        and stamped \
                        == candidate_identity:
                    sentinel = candidate
                    stamped_identity = \
                        candidate_identity
                    stamp_proven = True
                    if receipt is not None:
                        proof = dict(
                            proof,
                            stamp_proven=True)
                        cls._stamp_proof_store(
                            receipt, proof)
                    break
                # The stamp is unproven:
                # restore the original
                # offset, then let a probe
                # decide the proof's fate
                # (r65-6). A probe reading
                # the sentinel back proves
                # the stamp landed after
                # all; a probe reading the
                # original proves
                # restoration (or that the
                # stamp never landed) and
                # only then may the record
                # drop and the proof clear
                # before a retry. Any other
                # probe outcome keeps the
                # record and proof and
                # returns the candidate
                # unproven, so no later
                # capture saves the sentinel
                # as its resting offset.
                for _ in range(8):
                    try:
                        os.lseek(
                            fd, original_offset,
                            os.SEEK_SET)
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                        if noted is None:
                            noted = exc
                probe = cls \
                    ._fd_description_identity(fd)
                if probe is not None \
                        and probe \
                        == candidate_identity:
                    sentinel = candidate
                    stamped_identity = \
                        candidate_identity
                    stamp_proven = True
                    if receipt is not None:
                        proof = dict(
                            proof,
                            stamp_proven=True)
                        cls._stamp_proof_store(
                            receipt, proof)
                    break
                if probe is not None \
                        and probe[:3] \
                        == identity[:3] \
                        and probe[3] \
                        == original_offset:
                    # Retirement is a verified
                    # state flip (r67-8): the
                    # record leaves the live
                    # set only once its
                    # retired flag reads back,
                    # and the candidate proof
                    # clears only behind that
                    # proof. The removal used
                    # to exhaust silently
                    # while the caller cleared
                    # the candidate and
                    # retried, abandoning a
                    # live record no capture
                    # could reach. An
                    # unproven retirement
                    # keeps the candidate
                    # proof and returns it
                    # unproven instead.
                    if not cls \
                            ._retire_stranded_stamp(
                                candidate,
                                candidate_identity):
                        sentinel = candidate
                        stamped_identity = \
                            candidate_identity
                        break
                    cls._drop_stranded_stamp(
                        candidate,
                        candidate_identity,
                        _heal_suppress)
                    if receipt is not None:
                        proof = dict(
                            proof,
                            sentinel=None,
                            stamped_identity=None,
                            stamp_proven=False,
                            stamp_restored=False)
                        cls._stamp_proof_store(
                            receipt, proof)
                    stamp_may_have_landed = False
                    continue
                sentinel = candidate
                stamped_identity = \
                    candidate_identity
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                if noted is None:
                    noted = exc
                sentinel = None
                stamped_identity = None
                stamp_proven = False
                if stamp_may_have_landed \
                        and candidate is not None:
                    for _ in range(8):
                        try:
                            os.lseek(
                                fd,
                                original_offset,
                                os.SEEK_SET)
                            break
                        except BaseException:
                            continue
                    probe = cls \
                        ._fd_description_identity(fd)
                    if probe is not None \
                            and probe \
                            == candidate_identity:
                        sentinel = candidate
                        stamped_identity = \
                            candidate_identity
                        stamp_proven = True
                        if receipt is not None:
                            proof = dict(
                                proof,
                                stamp_proven=True)
                            cls._stamp_proof_store(
                                receipt, proof)
                        break
                    if probe is not None \
                            and probe[:3] \
                            == identity[:3] \
                            and probe[3] \
                            == original_offset:
                        # Verified retirement
                        # gates the candidate
                        # clearing here too
                        # (r67-8): an exhausted
                        # removal used to leave
                        # the record registered
                        # live while the proof
                        # cleared and the loop
                        # retried.
                        if cls \
                                ._retire_stranded_stamp(
                                    candidate,
                                    candidate_identity):
                            cls._drop_stranded_stamp(
                                candidate,
                                candidate_identity,
                                _heal_suppress)
                            if receipt is not None:
                                proof = dict(
                                    proof,
                                    sentinel=None,
                                    stamped_identity=
                                    None,
                                    stamp_proven=
                                    False,
                                    stamp_restored=
                                    False)
                                cls._stamp_proof_store(
                                    receipt, proof)
                            stamp_may_have_landed = \
                                False
                        else:
                            sentinel = candidate
                            stamped_identity = \
                                candidate_identity
                            break
                    else:
                        # Restoration unproven
                        # (r65-6): keep the
                        # record and proof and
                        # return the candidate
                        # unproven instead of
                        # discarding both.
                        sentinel = candidate
                        stamped_identity = \
                            candidate_identity
                        break
        return (stamped_identity, sentinel,
                stamp_may_have_landed, noted,
                stamp_proven, False)

    @classmethod
    def _record_not_landed_proven(cls, receipt):
        # Record that a faulted close was
        # proven not landed (r64-16): the
        # post-attempt verdict still named
        # this close's descriptor, so a
        # replay may fresh-close instead of
        # counting the armed resting tuple
        # as landed over a live descriptor.
        # The store result is the proof
        # (r66-4): callers used to set
        # their local marker flag whether
        # or not the store landed, and
        # restoration then ran without a
        # durable marker for replay to
        # read. Returns True only when
        # the marker recorded (receipt-free
        # closes have no replay and count
        # as recorded).
        if receipt is None:
            return True
        return cls._receipt_store(
            receipt, "not_landed_proven", True)

    @classmethod
    def _displaced_stamp_proven(
            cls, fd, stamped_identity,
            original_offset, receipt_state=None,
            receipt=None):
        # Whether fd still names the stamped
        # description with its offset
        # displaced by another registered
        # stamp (r64-5): a worker dup stamp
        # or a later fallback stamp moves
        # the shared offset while this
        # close's descriptor is still open,
        # and the tuple mismatch then
        # reads as gone-or-reused. A
        # registered sentinel on the same
        # (device, inode, flags) alone no
        # longer proves ownership
        # (r65-4): a later operation's
        # stamp on an independent reopen
        # of the same directory registers
        # its own sentinel on the same
        # tuple, and this close's replay
        # used to accept it, restore its
        # own offset over the reopen, and
        # fresh-close the other
        # operation's descriptor. The
        # registry match now only counts
        # with continuity proof: the
        # close never armed (its number
        # was never freed), a not-landed
        # marker no attempt has consumed
        # (the descriptor was open at
        # recording and no attempt ran
        # since), or a kcmp verdict
        # proving fd and the recorded
        # restore handle name one open
        # description. Without one, the
        # displaced tuple is another
        # operation's descriptor and the
        # caller counts its own close
        # landed. With proof, the resting
        # offset restores here and the
        # caller fresh-closes.
        # Tri-state verdict (r66-5):
        # True proves continuity and
        # restores the resting offset;
        # False proves the number no
        # longer names this close's
        # descriptor (gone, reused, or
        # a different description), so
        # the caller counts its close
        # landed; None means a
        # displaced stamp is present
        # but continuity or restoration
        # is unproven — the descriptor
        # may still be this close's,
        # live — and the caller fails
        # closed instead of counting a
        # landing it cannot prove. The
        # binary verdict used to fold
        # unproven continuity into
        # False, and the caller then
        # completed a live target.
        probe = cls._fd_description_identity(fd)
        if stamped_identity is None:
            return False
        if probe is None:
            # A faulted identity sample
            # proves nothing (r67-5):
            # the binary verdict folded
            # capture exhaustion into
            # False, and the caller
            # counted a landing over a
            # live displaced target and
            # reclaimed both children.
            # Only a provably gone
            # number proves the close
            # landed; anything else is
            # unproven.
            if cls._fd_gone(fd) is True:
                return False
            return None
        if probe[:3] != stamped_identity[:3] \
                or probe[3] == original_offset:
            return False
        if len(stamped_identity) > 4 \
                and len(probe) > 4 \
                and probe[4] \
                != stamped_identity[4]:
            # Descriptor-flag mismatch
            # (r66-14): the number names
            # a dup replacement of the
            # same description, not the
            # owned descriptor; the
            # owned close landed.
            return False
        displaced = False
        displaced_read = False
        for _ in range(8):
            try:
                record = cls \
                    ._stranded_stamp_records.get(
                        probe[3])
                if record is not None \
                        and record["identity"][:3] \
                        == probe[:3]:
                    displaced = True
                # Completeness marks only
                # after the record is
                # evaluated (r68-9): the
                # flag used to set before
                # the identity check, so
                # a fault inside the check
                # left a completed-read
                # verdict the evaluation
                # never produced.
                displaced_read = True
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        if not displaced_read:
            # An exhausted registry
            # lookup is unknown, never
            # "no displaced stamp"
            # (r67-5): exhaustion used
            # to fall through to the
            # worker registry and then
            # to False, counting a
            # landing the lookup never
            # disproved.
            return None
        if not displaced:
            dup_record, dup_read = cls \
                ._stranded_registry_get_strict(fd)
            if not dup_read:
                return None
            if dup_record is not None \
                    and dup_record.get(
                        "sentinel") == probe[3]:
                reg_identity = dup_record.get(
                    "identity")
                if reg_identity is None \
                    or reg_identity[:3] \
                        == probe[:3]:
                    displaced = True
        if not displaced:
            return False
        if receipt_state is None:
            return None
        if receipt_state["close_armed"] \
                and not receipt_state[
                    "not_landed_proven"]:
            restore = receipt_state["restore"]
            if restore is None:
                return None
            if receipt_state.get(
                    "stamp_restored"):
                # Restoration proven with
                # a restore handle and no
                # not-landed marker proves
                # the close landed
                # (r67-6) — but only when
                # the handle is a live
                # alias of this
                # description (r68-10): a
                # spent placeholder handle
                # whose close landed, with
                # the pre-restore intent
                # recorded, used to prove
                # landing over the live
                # displaced target. The
                # placeholder's stamp
                # names its own
                # description, never this
                # one, so the shortcut
                # requires the witness
                # stamp to name this
                # description; anything
                # else falls through to
                # the witness proof below.
                shortcut_state = cls \
                    ._receipt_state(restore[1]) \
                    if restore[1] is not None \
                    else None
                if shortcut_state is None:
                    return None
                shortcut_stamped = \
                    shortcut_state[
                        "stamped_identity"]
                if shortcut_stamped is not None \
                        and shortcut_stamped[:3] \
                        == stamped_identity[:3]:
                    return False
            # The kcmp witness must be a
            # live alias, proven before
            # kcmp runs (r67-6): the gate
            # used to reach kcmp with an
            # unarmed slot whose stamp
            # was absent or mismatched —
            # a placeholder whose False
            # verdict then counted as
            # landing proof — and with
            # an armed slot a rival may
            # already have reused. The
            # witness now proves itself
            # first: its receipt's stamp
            # names this description
            # with a proven flag, and
            # its number still matches
            # that stamped identity, so
            # the slot is a live alias
            # of this description and
            # not a spent number. A
            # landed witness proves
            # nothing about the target —
            # a child close also runs
            # behind a proven not-landed
            # target outcome — so a
            # spent witness leaves
            # continuity unproven
            # instead of completing the
            # target.
            restore_state = cls._receipt_state(
                restore[1]) \
                if restore[1] is not None \
                else None
            if restore_state is None:
                return None
            if restore_state["landed"]:
                return None
            witness_stamped = restore_state[
                "stamped_identity"]
            alias_proven = \
                witness_stamped is not None \
                and witness_stamped[:3] \
                == stamped_identity[:3] \
                and restore_state[
                    "stamp_proven"] is True
            if not alias_proven:
                # A restore number still
                # matching the target's
                # stamped tuple is itself
                # a live alias (r67-6):
                # the randomized sentinel
                # offset and descriptor
                # flags cannot be
                # reproduced by a reused
                # number, so the match
                # proves the slot was
                # never freed even when
                # the handle's own close
                # never stamped it.
                for _ in range(3):
                    live = cls \
                        ._fd_description_matches(
                            restore[0],
                            stamped_identity)
                    if live is not None:
                        break
                if live is not True:
                    return None
                # One description carries
                # one offset: a witness
                # still at the stamped
                # sentinel while fd sits
                # displaced proves fd
                # names a different
                # description, with no
                # kcmp verdict needed.
                if probe[3] \
                        != stamped_identity[3]:
                    return False
                alias_proven = True
            else:
                live = None
                for _ in range(3):
                    live = cls \
                        ._fd_description_matches(
                            restore[0],
                            witness_stamped)
                    if live is not None:
                        break
                if live is not True:
                    return None
            verdict = None
            for _ in range(3):
                verdict = cls._fd_same_description(
                    fd, restore[0])
                if verdict is not None:
                    break
            if verdict is False:
                # A live witness proves
                # fd names a different
                # description: the owned
                # close landed.
                return False
            if verdict is not True:
                return None
        # Continuity is proven: the
        # descriptor is this close's
        # and still open. Publish that
        # proof before restoring the
        # offset (r67-4): the seek used
        # to run first, and an
        # exhausted confirmation probe
        # — or an interrupt after this
        # helper returned True — left
        # the live descriptor at the
        # armed resting tuple with no
        # marker, so the next replay
        # counted it landed. The
        # marker records the proven
        # not-landed outcome while the
        # descriptor still sits at the
        # displaced offset; an
        # unrecordable marker stops
        # the restoration instead.
        if not cls._record_not_landed_proven(
                receipt):
            return None
        for _ in range(8):
            try:
                os.lseek(
                    fd, original_offset,
                    os.SEEK_SET)
                break
            except BaseException as exc:
                cls._note_close_interrupt(exc)
        probe = cls._fd_description_identity(fd)
        if probe is not None \
                and probe[:3] \
                == stamped_identity[:3] \
                and probe[3] == original_offset:
            return True
        # Continuity was proven but the
        # restoration seek did not land
        # (r66-5): the descriptor is
        # still this close's, so the
        # outcome is unproven, never
        # landed.
        return None

    @classmethod
    def _arm_close(cls, receipt):
        # Record that a close attempt is
        # about to run (r64-4): replay
        # distinguishes an attempted close
        # (whose resting tuple may name a
        # rival's reopen) from a stamp that
        # never landed only through this
        # marker, so an unrecordable marker
        # must stop the close instead of
        # letting it proceed unarmed — the
        # unchecked store used to exhaust
        # silently and replay then
        # fresh-closed a rival. Receipt-free
        # closes have no replay and always
        # arm.
        if receipt is None:
            return True
        # Arming consumes any prior
        # not-landed proof (r65-3): the
        # marker proves the descriptor
        # was open when it was recorded,
        # and this attempt is the first
        # event that can falsify it. The
        # marker used to survive the
        # attempt it preceded, so a
        # replay after a landed attempt
        # fresh-closed a rival's reopen
        # on the stale proof. The clear
        # stores first; an unrecordable
        # clear or arm stops the close.
        if not cls._receipt_store(
                receipt, "not_landed_proven",
                False):
            return False
        return cls._receipt_store(
            receipt, "close_armed", True)

    @classmethod
    def _reclaim_restore_handle(cls, receipt,
                                _guard_depth,
                                _heal_suppress=None):
        # Close a fallback restore handle
        # recorded in the receipt (r63-5):
        # the handle's own close used to be a
        # one-shot os.close whose interrupt
        # discarded the known number, and
        # re-entry replayed the target
        # receipt with no handle to reclaim.
        # The handle now carries its own
        # receipt; reclaim restores the
        # shared offset first when the handle
        # still sits at the sentinel, then
        # closes it verified.
        if receipt is None:
            return True
        # The restore handle and its
        # receipt publish as one entry
        # (r64-7): reclaim never mints a
        # fresh receipt for a recorded
        # number, so a reused number is
        # never fresh-closed here. The
        # entry read is strict (r65-11):
        # an exhausted read used to
        # return the same None as an
        # absent entry, and reclaim
        # reported success over a live
        # handle. An unreadable entry
        # fails closed.
        restore, restore_read = cls \
            ._receipt_get_strict(receipt, "restore")
        if not restore_read:
            return False
        if restore is None:
            return True
        restore_fd, restore_receipt = restore
        # The sentinel and original
        # offset derive from the
        # generation-bound proof
        # (r67-7): per-field reads
        # could pair one attempt's
        # sentinel with another's
        # restore target. The child
        # close carries the caller's
        # heal suppression (r67-3):
        # reclaiming the handle is a
        # child replay, and its
        # capture healing a live
        # outer stamp restored the
        # resting tuple over the
        # outer close's still-open
        # descriptor.
        state = cls._receipt_state(receipt)
        sentinel = state["sentinel"] \
            if state is not None else None
        original = state["original_offset"] \
            if state is not None else None
        if sentinel is not None \
                and original is not None:
            probe = cls._fd_description_identity(
                restore_fd)
            if probe is not None \
                    and probe[3] == sentinel:
                for _ in range(8):
                    try:
                        os.lseek(
                            restore_fd, original,
                            os.SEEK_SET)
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
        landed, _noted = cls \
            ._close_descriptor_verified(
                restore_fd, _guard_depth + 1,
                _receipt=restore_receipt,
                _heal_suppress=_heal_suppress)
        return landed

    @classmethod
    def _close_stamped_fallback(
            cls, fd, stamped_identity,
            original_offset, sentinel, receipt,
            _guard_depth, noted, stamp_proven=True,
            _heal_suppress=None):
        # Close fd, proven ours by its stamped
        # identity, restoring the shared
        # description's original offset on
        # every outcome (r63-3/4/5/6). The
        # restore handle is a reserved slot:
        # a placeholder occupies the number,
        # the slot and its receipt publish
        # in one receipt entry before dup2
        # replaces the placeholder
        # atomically (r64-7), so the
        # handle's ownership is proven by
        # construction — a scan could only
        # prove a shared description, which a
        # foreign alias also has. Slot
        # preparation, stamp close, restore,
        # and handle close share one guarded
        # region whose finally is armed
        # before preparation runs (r64-5):
        # an interrupt during preparation
        # used to escape with the shared
        # offset still stamped and no
        # restoration armed. The finally
        # restores only through a descriptor
        # still proven to name the stamped
        # description, drops the stranded-
        # stamp record once restoration is
        # proven, and a restore handle that
        # does not land makes the whole
        # close report unlanded (r64-6) so
        # the receipt replays its reclaim
        # instead of claiming completion
        # over a live handle. Runs under
        # the reclaim lock (the caller holds
        # it).
        restore_fd = None
        restore_receipt = {}
        slot = None
        slot_closed = False
        landed = False
        offset_restored = False
        marker_recorded = False
        stamp_restored = False
        restore_unlanded = False
        # Child closes before this
        # close's outcome is proven
        # suppress this stamp as well
        # as any inherited one
        # (r67-3): an adoption close's
        # capture healing the sentinel
        # restored the resting tuple
        # over the still-open target,
        # and a faulted first close
        # attempt then counted the
        # tuple landed. Once the
        # outcome proves (landed or
        # marker), healing is safe and
        # the finally closes use the
        # inherited set alone.
        child_suppress = cls \
            ._heal_suppress_set(_heal_suppress) \
            | {sentinel}
        try:
            # The recorded-handle probe runs
            # inside the guarded region
            # (r64-5): it used to run before
            # the try, so an interrupt at its
            # placeholder close escaped with
            # the shared offset still stamped
            # and no restoration armed. The
            # entry read is strict and the
            # placeholder close's outcome
            # gates replacement (r65-11):
            # the close result used to be
            # ignored, and a replacement
            # store then overwrote the only
            # ownership record of a live
            # placeholder. A recorded entry
            # that is neither adopted nor
            # proven closed blocks
            # replacement and reports the
            # close unlanded, so replay
            # reclaims it.
            recorded, recorded_read = cls \
                ._receipt_get_strict(
                    receipt, "restore")
            if not recorded_read:
                restore_unlanded = True
            elif recorded is not None:
                rec_fd, rec_receipt = recorded
                # The child receipt gates
                # every use of the recorded
                # number (r66-6): adoption
                # used to trust a tuple
                # probe before consulting
                # the receipt, so a spent
                # slot whose close landed —
                # its number reopened by a
                # rival on the same
                # directory — adopted as
                # the restore handle and
                # closed through the landed
                # receipt's cleanup. A
                # landed receipt proves the
                # slot spent: replacement
                # reserves a fresh number
                # and never touches the old
                # one. An armed receipt with
                # no landing proof is
                # ambiguous: its own replay
                # resolves it first, and
                # only a landed resolution
                # permits replacement. An
                # unreadable receipt fails
                # closed.
                rec_state = cls._receipt_state(
                    rec_receipt) \
                    if rec_receipt is not None \
                    else None
                if rec_state is None:
                    restore_unlanded = True
                elif rec_state["landed"]:
                    pass
                elif rec_state["started"] \
                        and rec_state[
                            "close_armed"] \
                        and not rec_state[
                            "not_landed_proven"]:
                    rec_landed, rec_noted = cls \
                        ._close_descriptor_verified(
                            rec_fd,
                            _guard_depth + 1,
                            _receipt=rec_receipt,
                                _heal_suppress=child_suppress)
                    if noted is None:
                        noted = rec_noted
                    if not rec_landed:
                        restore_unlanded = True
                else:
                    probe = cls \
                        ._fd_description_identity(
                            rec_fd)
                    if probe is not None \
                            and probe[:3] \
                            == stamped_identity[:3]:
                        # The reserved slot
                        # names the stamped
                        # description and its
                        # receipt proves no
                        # close was attempted
                        # against it (or one
                        # was proven not
                        # landed): ownership
                        # by construction,
                        # adopt it as the
                        # handle.
                        restore_fd = rec_fd
                        restore_receipt = \
                            rec_receipt
                    elif probe is not None \
                            and probe[:2] \
                            != stamped_identity[:2]:
                        # A placeholder from an
                        # earlier attempt
                        # whose dup2 never
                        # landed: close it
                        # verified before
                        # reserving afresh,
                        # and reserve only
                        # once that close
                        # landed.
                        rec_landed, rec_noted = cls \
                            ._close_descriptor_verified(
                                rec_fd,
                                _guard_depth + 1,
                                _receipt=rec_receipt,
                                _heal_suppress=child_suppress)
                        if noted is None:
                            noted = rec_noted
                        if not rec_landed:
                            restore_unlanded = True
                    else:
                        # The recorded
                        # number's identity
                        # is unprovable
                        # (r65-11): the entry
                        # may name a live
                        # child handle, so
                        # keep it and report
                        # unlanded for replay
                        # to reclaim.
                        restore_unlanded = True
            # Restore handles stop at depth 3
            # (r64-6): a restore handle's own
            # fallback close used to create
            # another restore handle without
            # bound. At depth 3 the close
            # takes the no-restore path —
            # offset restored on the
            # descriptor itself before its
            # single armed close — so the
            # recursion terminates while
            # every level's receipt still
            # proves its close.
            if restore_fd is None \
                    and not restore_unlanded \
                    and _guard_depth < 3:
                published = False
                try:
                    slot = os.open(
                        "/dev/null",
                        os.O_RDONLY | os.O_CLOEXEC)
                    restore_receipt = {}
                    if receipt is not None:
                        published = \
                            cls._receipt_store(
                                receipt, "restore",
                                (slot,
                                 restore_receipt))
                    if receipt is not None \
                            and not published:
                        # The handle cannot be
                        # published (r64-7):
                        # close the slot through
                        # its local receipt and
                        # degrade to the
                        # no-restore path rather
                        # than dup2 onto a
                        # number no record
                        # contains.
                        slot_landed, slot_noted = \
                            cls._close_descriptor_verified(
                                slot,
                                _guard_depth + 1,
                                _receipt=restore_receipt,
                                _heal_suppress=child_suppress)
                        if noted is None:
                            noted = slot_noted
                        slot_closed = slot_landed
                        if slot_landed:
                            # A spent placeholder
                            # leaves no restore
                            # entry (r68-10): the
                            # entry used to stand
                            # behind the recorded
                            # pre-restore intent,
                            # and the displaced
                            # verdict read the
                            # pair as landing
                            # proof over the live
                            # target.
                            cls._receipt_store(
                                receipt, "restore",
                                None)
                        if not slot_landed:
                            restore_unlanded = True
                    else:
                        for _ in range(4):
                            try:
                                os.dup2(
                                    fd, slot,
                                    inheritable=False)
                                restore_fd = slot
                                break
                            except OSError:
                                break
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
                                if noted is None:
                                    noted = exc
                                probe = cls \
                                    ._fd_description_identity(
                                        slot)
                                if probe is not None \
                                        and probe[:3] \
                                        == stamped_identity[:3] \
                                        and probe[3] in (
                                            sentinel,
                                            original_offset):
                                    restore_fd = slot
                                    break
                                if probe is not None \
                                        and probe[:2] \
                                        != stamped_identity[:2]:
                                    continue
                                break
                        if restore_fd is None \
                                and slot is not None:
                            slot_landed, slot_noted = \
                                cls._close_descriptor_verified(
                                    slot,
                                    _guard_depth + 1,
                                    _receipt=restore_receipt,
                                _heal_suppress=child_suppress)
                            if noted is None:
                                noted = slot_noted
                            slot_closed = slot_landed
                            if slot_landed:
                                cls._receipt_store(
                                    receipt, "restore",
                                    None)
                            if not slot_landed:
                                restore_unlanded = True
                except OSError:
                    if slot is not None \
                            and not published:
                        slot_landed, slot_noted = \
                            cls._close_descriptor_verified(
                                slot,
                                _guard_depth + 1,
                                _receipt=restore_receipt,
                                _heal_suppress=child_suppress)
                        if noted is None:
                            noted = slot_noted
                        slot_closed = slot_landed
                        if slot_landed:
                            # A spent placeholder
                            # leaves no restore
                            # entry (r68-10): the
                            # entry used to stand
                            # behind the recorded
                            # pre-restore intent,
                            # and the displaced
                            # verdict read the
                            # pair as landing
                            # proof over the live
                            # target.
                            cls._receipt_store(
                                receipt, "restore",
                                None)
                        if not slot_landed:
                            restore_unlanded = True
                except BaseException as exc:
                    # An assigned slot the fault
                    # kept unpublished (r64-8):
                    # receipt-close it here;
                    # recovery has no number
                    # to close otherwise. A
                    # published slot the fault
                    # kept unused is closed by
                    # the finally below.
                    cls._note_close_interrupt(exc)
                    if noted is None:
                        noted = exc
                    if slot is not None \
                            and not published:
                        slot_landed, slot_noted = \
                            cls._close_descriptor_verified(
                                slot,
                                _guard_depth + 1,
                                _receipt=restore_receipt,
                                _heal_suppress=child_suppress)
                        if noted is None:
                            noted = slot_noted
                        slot_closed = slot_landed
                        if slot_landed:
                            # A spent placeholder
                            # leaves no restore
                            # entry (r68-10): the
                            # entry used to stand
                            # behind the recorded
                            # pre-restore intent,
                            # and the displaced
                            # verdict read the
                            # pair as landing
                            # proof over the live
                            # target.
                            cls._receipt_store(
                                receipt, "restore",
                                None)
                        if not slot_landed:
                            restore_unlanded = True
            # Arm the receipt before the
            # first close attempt (r64-4): a
            # replay that finds the resting
            # tuple with the close armed
            # knows the close was attempted
            # and never fresh-closes a number
            # a rival may have reopened. An
            # unrecordable arm stops the
            # close (r64-4): the stamp
            # stays on the description and
            # replay's stamped verdict
            # closes the still-owned
            # descriptor.
            if cls._arm_close(receipt):
                # The stamp stays on the
                # description through every
                # close attempt (r65-2/5):
                # retries verify against the
                # stamped identity only, so a
                # close that landed and a
                # rival reopened at the
                # resting tuple reads as
                # gone, never as a retryable
                # match. The no-restore path
                # used to restore the resting
                # offset before closing and
                # retry against it, closing
                # the rival; and the finally
                # restored even when no
                # attempt had run, so replay
                # counted the armed resting
                # tuple landed over a live
                # descriptor. Restoration now
                # happens only in the
                # finally, and only once the
                # close landed or a verdict
                # proved it did not.
                verdict_identity = stamped_identity
                if restore_fd is None:
                    # No alias survives this
                    # close to restore the
                    # offset through after it
                    # lands (r65-2): the
                    # description may outlive
                    # the close through an
                    # alias outside this
                    # receipt (a pin dup's
                    # pin), so the resting
                    # offset is restored
                    # before the single close
                    # attempt below. The
                    # intent records first:
                    # replay reads a resting
                    # tuple under a recorded
                    # pre-restore as ambiguous
                    # and fails closed, never
                    # counting it landed and
                    # never fresh-closing it.
                    # A faulted attempt is not
                    # retried against the
                    # resting tuple: a landed
                    # close and a rival
                    # reopened at that tuple
                    # are indistinguishable
                    # from an unlanded close.
                    intent = receipt is None
                    if receipt is not None:
                        # The pre-restore intent
                        # publishes inside the
                        # generation-bound proof
                        # (r67-7): a per-field
                        # store could pair this
                        # attempt's intent with
                        # another attempt's
                        # candidate.
                        proof, proof_read = cls \
                            ._stamp_proof_read(
                                receipt)
                        if proof_read \
                                and proof is not None:
                            intent = cls \
                                ._stamp_proof_store(
                                    receipt,
                                    dict(
                                        proof,
                                        stamp_restored=
                                        True))
                    if intent:
                        for _ in range(8):
                            probe = cls \
                                ._fd_description_identity(
                                    fd)
                            if probe is None:
                                continue
                            if probe[:3] != \
                                    stamped_identity[:3]:
                                break
                            if probe[3] == \
                                    original_offset:
                                stamp_restored = True
                                break
                            if probe[3] != sentinel:
                                break
                            try:
                                os.lseek(
                                    fd,
                                    original_offset,
                                    os.SEEK_SET)
                            except OSError:
                                pass
                    if stamp_restored:
                        offset_restored = True
                        verdict_identity = \
                            stamped_identity[:3] + \
                            (original_offset,) + \
                            stamped_identity[4:]
                failures = 0
                while True:
                    try:
                        os.close(fd)
                        landed = True
                        break
                    except OSError:
                        landed = True
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                        if noted is None:
                            noted = exc
                        failures += 1
                        if failures >= 8:
                            break
                        verdict = None
                        for _ in range(3):
                            verdict = cls \
                                ._fd_description_matches(
                                    fd,
                                    verdict_identity)
                            if verdict is not None:
                                break
                        if verdict is False:
                            if stamp_restored:
                                # The resting tuple
                                # is gone: only a
                                # provably gone
                                # number counts as
                                # landed (r65-2).
                                if cls._fd_gone(fd):
                                    landed = True
                                break
                            if stamp_proven:
                                landed = True
                                break
                            # An unproven stamp's
                            # mismatch proves
                            # nothing (r65-6):
                            # the descriptor may
                            # sit at its original
                            # offset with the
                            # close unlanded.
                            # Only a provably
                            # gone number counts
                            # as landed.
                            if cls._fd_gone(fd):
                                landed = True
                            break
                        if verdict is None:
                            break
                        if stamp_restored:
                            # A resting-tuple
                            # match after a
                            # faulted attempt is
                            # ambiguous (r65-2):
                            # this descriptor
                            # unlanded, or a
                            # rival reopened
                            # after the close
                            # landed. Never
                            # retry against it.
                            break
                if not landed:
                    # Prove the descriptor is
                    # still this close's for
                    # replay (r64-16): the
                    # finally restores the
                    # offset once this proof
                    # records, so without the
                    # marker replay would
                    # count the armed resting
                    # tuple landed over a
                    # live descriptor. The
                    # marker records only at
                    # loop exit (r65-3): a
                    # marker recorded before
                    # a retry survived that
                    # retry's landing and
                    # authorized a fresh
                    # close of a rival.
                    for _ in range(3):
                        verdict = cls \
                            ._fd_description_matches(
                                fd,
                                stamped_identity)
                        if verdict is not None:
                            if verdict:
                                marker_recorded = \
                                    cls._record_not_landed_proven(
                                        receipt)
                            break
                # The landing publishes only
                # through _finish, after its
                # child gate (r67-9): this
                # store used to record
                # landed=True before the
                # finally reclaimed the
                # restore handle, and a
                # child left live past an
                # interrupted corrective
                # store left receipt
                # consumers reading spent
                # over the live child —
                # restore adoption then
                # replaced the entry that
                # reached it. An interrupt
                # before _finish stamps
                # replays through the
                # stamped verdict instead,
                # which reclaims the
                # children idempotently.
        finally:
            # Restoration runs only once
            # the close outcome is proven
            # (r65-5): landed, or a verdict
            # proved it did not land and
            # recorded the marker. An
            # escape before any attempt —
            # or with the outcome
            # unverifiable — leaves the
            # stamp on the description, so
            # replay's stamped verdict
            # still proves ownership
            # instead of reading a restored
            # resting tuple as landed over
            # a live descriptor.
            restored_proven = False
            if landed or marker_recorded:
                for _ in range(8):
                    try:
                        if not offset_restored:
                            target = restore_fd \
                                if restore_fd is not None \
                                else fd
                            probe = cls \
                                ._fd_description_identity(
                                    target)
                            if probe is not None \
                                    and probe[:3] \
                                    == stamped_identity[:3] \
                                    and probe[3] \
                                    == sentinel:
                                try:
                                    os.lseek(
                                        target,
                                        original_offset,
                                        os.SEEK_SET)
                                except OSError:
                                    pass
                                # A faulted restore
                                # lseek retries
                                # (r64-5): the
                                # restore used to
                                # count itself done
                                # after one swallowed
                                # OSError, leaving
                                # the sentinel for
                                # the record alone
                                # to heal.
                                probe = cls \
                                    ._fd_description_identity(
                                        target)
                                if probe is not None \
                                        and probe[:3] \
                                        == stamped_identity[:3] \
                                        and probe[3] \
                                        == sentinel:
                                    continue
                            offset_restored = True
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(exc)
                        if noted is None:
                            noted = exc
                # Restoration proof comes
                # only from a descriptor
                # still proven ours: the
                # restore handle, or fd
                # itself while the marker
                # proves it never closed. A
                # landed close's fd number
                # may name a rival at the
                # resting tuple, whose probe
                # proves nothing about this
                # description.
                if stamp_restored:
                    restored_proven = True
                elif restore_fd is not None:
                    probe = cls \
                        ._fd_description_identity(
                            restore_fd)
                    if probe is not None \
                            and probe[:3] \
                            == stamped_identity[:3] \
                            and probe[3] \
                            == original_offset:
                        restored_proven = True
                elif marker_recorded:
                    probe = cls \
                        ._fd_description_identity(fd)
                    if probe is not None \
                            and probe[:3] \
                            == stamped_identity[:3] \
                            and probe[3] \
                            == original_offset:
                        restored_proven = True
            if restored_proven:
                cls._drop_stranded_stamp(
                    sentinel, stamped_identity,
                    _heal_suppress)
            # An unproven restoration keeps
            # its record live (r66-9): the
            # landed close proved only that
            # no restore handle survived in
            # this receipt, never that no
            # alias outside it still carries
            # the sentinel, and marking the
            # record dead let eviction
            # discard the original offset a
            # surviving alias later captured
            # as its resting offset. Growth
            # is bounded at registration
            # instead: a registry full of
            # live records refuses new
            # stamps, and a capture through
            # any surviving alias restores
            # from the record and drops it.
            if restore_fd is not None \
                    and (landed or marker_recorded):
                # The handle closes only once
                # this close's outcome is
                # proven (r65-5): closing it
                # while the outcome is
                # unproven lets its own
                # capture restore the offset
                # and destroys the stamp
                # proof replay needs, so the
                # armed resting tuple counted
                # landed over the live
                # descriptor. Unproven, the
                # handle stays published in
                # the receipt for replay to
                # adopt and close.
                restore_landed, restore_noted = \
                    cls._close_descriptor_verified(
                        restore_fd,
                        _guard_depth + 1,
                        _receipt=restore_receipt,
                                _heal_suppress=_heal_suppress)
                if noted is None:
                    noted = restore_noted
                if not restore_landed:
                    landed = False
            elif slot is not None \
                    and restore_fd is None \
                    and not slot_closed:
                # A published slot the fault
                # kept unused (r64-7): dup2
                # never ran, so the
                # placeholder is still open
                # and no replay would ever
                # reclaim it behind a landed
                # target receipt. Close it
                # through its receipt here.
                slot_landed, slot_noted = \
                    cls._close_descriptor_verified(
                        slot,
                        _guard_depth + 1,
                        _receipt=restore_receipt,
                                _heal_suppress=child_suppress)
                if noted is None:
                    noted = slot_noted
                if not slot_landed:
                    landed = False
                    if receipt is None:
                        # A receipt-free slot
                        # whose close did not
                        # land publishes into
                        # the stamp record
                        # (r66-12) instead of
                        # orphaning with the
                        # unwinding frame.
                        cls._publish_orphaned_restore(
                            sentinel,
                            stamped_identity,
                            slot, restore_receipt)
            if restore_fd is not None \
                    and not (landed
                             or marker_recorded) \
                    and receipt is None:
                # A receipt-free close has
                # no receipt to replay its
                # handle from (r66-12):
                # publish the handle into
                # the stamp record, the
                # durable proof object this
                # close leaves behind, so
                # the next capture on this
                # description reclaims it.
                # An unpublishable handle
                # closes here instead —
                # with the stamp suppressed
                # from healing — rather
                # than orphaning behind a
                # stamp no record reaches.
                if not cls \
                        ._publish_orphaned_restore(
                            sentinel,
                            stamped_identity,
                            restore_fd,
                            restore_receipt):
                    orphan_landed, orphan_noted = \
                        cls._close_descriptor_verified(
                            restore_fd,
                            _guard_depth + 1,
                            _receipt=restore_receipt,
                            _heal_suppress=child_suppress)
                    if noted is None:
                        noted = orphan_noted
                    if not orphan_landed:
                        landed = False
            if restore_unlanded:
                landed = False
        return landed, noted

    @classmethod
    def _reclaim_guard_handle(cls, receipt,
                              _guard_depth,
                              _heal_suppress=None):
        # Close a guard handle recorded in
        # the receipt (r66-2): the guard
        # publishes into the target receipt
        # in one store the moment it is
        # acquired, so a guard whose close
        # did not land replays through its
        # own receipt instead of leaking
        # behind a landed target while
        # replay acquires a second guard.
        # The entry read is strict: an
        # unreadable entry fails closed.
        if receipt is None:
            return True
        guard_entry, guard_read = cls \
            ._receipt_get_strict(receipt, "guard")
        if not guard_read:
            return False
        if guard_entry is None:
            # A guard whose publication
            # exhausted published into
            # its stamp record tagged
            # with this receipt (r67-2),
            # or into the preallocated
            # pending channel when the
            # stamp publication also
            # exhausted (r68-5): reclaim
            # it here so replay never
            # reports landed over the
            # open guard while no
            # capture has healed the
            # stamp yet. The scans are
            # strict (r68-7): an
            # exhausted scan is unknown,
            # never empty — it used to
            # report a successful reclaim
            # with the guard still open.
            orphan_record = None
            orphan_entry = None
            scan_read = False
            for _ in range(8):
                try:
                    for candidate in list(
                            cls
                            ._stranded_stamp_records
                            .values()):
                        entry = candidate.get(
                            "guard_orphan")
                        if entry is not None \
                                and len(entry) > 2 \
                                and entry[2] \
                                == id(receipt):
                            orphan_record = \
                                candidate
                            orphan_entry = entry
                            break
                    scan_read = True
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
            if not scan_read:
                return False
            pending_entry = None
            pending_read = False
            for _ in range(8):
                try:
                    for entry in list(
                            cls
                            ._pending_guard_orphans):
                        if entry[2] \
                                == id(receipt):
                            pending_entry = entry
                            break
                    pending_read = True
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
            if not pending_read:
                return False
            if orphan_entry is None \
                    and pending_entry is None:
                return True
            if orphan_entry is not None:
                landed, _noted = cls \
                    ._close_descriptor_verified(
                        orphan_entry[0],
                        _guard_depth + 1,
                        _receipt=orphan_entry[1],
                        _heal_suppress=_heal_suppress)
                if landed:
                    for _ in range(8):
                        try:
                            if orphan_record.get(
                                    "guard_orphan") \
                                    is orphan_entry:
                                orphan_record[
                                    "guard_orphan"] = \
                                    None
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                if not landed:
                    return False
            if pending_entry is not None:
                landed, _noted = cls \
                    ._close_descriptor_verified(
                        pending_entry[0],
                        _guard_depth + 1,
                        _receipt=pending_entry[1],
                        _heal_suppress=_heal_suppress)
                if landed:
                    for _ in range(8):
                        try:
                            cls._pending_guard_orphans \
                                .remove(pending_entry)
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                return landed
            return True
        guard_fd, guard_receipt = guard_entry
        landed, _noted = cls \
            ._close_descriptor_verified(
                guard_fd, _guard_depth + 1,
                _receipt=guard_receipt,
                _heal_suppress=_heal_suppress)
        return landed

    @classmethod
    def _close_descriptor_verified(
            cls, fd, _guard_depth=0, _receipt=None,
            _heal_suppress=None):
        """Close fd, retrying only verified retries.

        Returns (landed, noted): landed is True
        when the close landed or the descriptor is
        already gone, False when the descriptor
        leaks open past the bound; noted is the
        first interrupt a faulted attempt recorded
        (or None), for the caller to note for
        propagation. A retry proceeds only while
        verification proves the number still names
        the owned description — by kcmp against a
        guard duplicate when available (r57-1),
        else by the description tuple with bounded
        capture and verification retries. An
        unverifiable retry never closes: it leaks
        instead (r57-2/3). The guard itself closes
        through the same verified path one level
        deep under its own receipt (r65-8), and
        every level stamps and records its proof
        like the fallback, so no level ever
        retries a close it cannot verify and a
        replay reclaims provably at any depth.
        Interrupts the
        capture, guard-acquisition, verification,
        and probe helpers absorb are noted into
        the same ``noted`` (r58-1): a faulted
        helper proves nothing, but its interrupt
        still propagates instead of letting the
        call report clean evidence.

        ``_receipt`` is the caller's close receipt
        (r61-12): the helper stamps ``started``
        before its first close attempt and the
        outcome before returning, so a caller
        re-entering after an interrupt between
        this return and its own closed-marking
        replays the recorded outcome instead of
        capturing a fresh guard — a fresh guard
        duped from a reused number proves the
        rival's description and the retry would
        close the rival. A re-entry with no
        landed proof leaks unless the number is
        provably gone.
        """
        noted = None
        # Heal suppression is a set of
        # live sentinels (r67-3): this
        # close unions its own stamp
        # into the inherited set for
        # child closes instead of
        # replacing it, so nested
        # closes never heal an outer
        # close's still-live stamp.
        _heal_suppress = cls \
            ._heal_suppress_set(_heal_suppress)
        # Suppression rides in the
        # receipt (r68-8): a threaded
        # parameter is one forgotten
        # argument away from a nested
        # cleanup healing a live outer
        # stamp, so the receipt carries
        # the union and every entry
        # unions the parameter with the
        # carried set and stores the
        # union back. A replay or child
        # close that drops the
        # parameter still suppresses.
        if _receipt is not None:
            carried, carried_read = cls \
                ._receipt_get_strict(
                    _receipt, "heal_suppress")
            if carried_read \
                    and carried is not None:
                _heal_suppress = \
                    _heal_suppress | cls \
                    ._heal_suppress_set(carried)
            cls._receipt_store(
                _receipt, "heal_suppress",
                _heal_suppress)
        # Set when this close's guard
        # close does not land (r67-2):
        # _finish folds it into every
        # outcome, so a stamped
        # fallback that runs after a
        # failed guard publication can
        # never report success over a
        # guard or child still open.
        guard_unlanded = False
        if _guard_depth == 0:
            # Bounded clear (r59-1): a direct
            # assignment could raise at the entry
            # line and escape before any close
            # attempt, and the retry's reset would
            # then wipe the pending note away.
            # The clear discards only the note
            # that predates this close (r61-1):
            # an interrupt raised by the entry
            # read or the take itself is this
            # close's first interrupt and is
            # re-noted for _finish instead of
            # being discarded with the stale
            # note. A strict pre-read tells the
            # two apart: on a clean pre-read, a
            # taken value differing from it was
            # adopted during the take; on a
            # faulted pre-read, its fault is
            # preserved whether the take discarded
            # it (it had landed in the empty
            # store) or discarded the stale note
            # it dropped against.
            pre_noted, pre_clean = \
                cls._peek_close_noted_strict()
            taken_entry, take_fault = \
                cls._take_close_noted_with_fault()
            if not pre_clean:
                if pre_noted is not None:
                    cls._note_close_interrupt(
                        pre_noted)
            # The take's own fault is this
            # close's interrupt even when it
            # dropped against the stale note
            # inside the take (r62-10): re-note
            # it into the emptied store, where
            # _finish merges it. An earlier
            # pre-read fault noted above wins
            # first-wins, preserving order.
            if take_fault is not None:
                cls._note_close_interrupt(
                    take_fault)
            elif pre_clean and taken_entry is not None \
                    and taken_entry is not pre_noted:
                cls._note_close_interrupt(
                    taken_entry)
        # The stranded-sentinel registry entry
        # this number carries at entry (r59-4):
        # a landed close removes exactly that
        # entry object, so entries for dead
        # descriptions do not accumulate until a
        # later stamp happens to reuse the
        # number, and a fresh entry a concurrent
        # stamp registered for a reused number
        # is never removed by this close.
        registry_entry = cls._stranded_registry_get(fd)

        def _finish(landed, noted_value):
            # Merge interrupts the verification
            # helpers noted (r58-1): the earliest
            # noted interrupt wins, and only the
            # outermost close takes the note.
            if guard_unlanded:
                landed = False
            if landed and _receipt is not None:
                # Landing is gated on the
                # recorded children (r66-11):
                # every path that reports
                # landed — including a fresh
                # close that finds the number
                # already gone — reclaims the
                # restore and guard handles
                # first, so a landed outcome
                # never publishes over a live
                # child whose only record
                # the caller's tombstone
                # removal would discard.
                # Child reclaims replay
                # their own receipts, so the
                # gate is idempotent where a
                # branch already reclaimed.
                landed = cls \
                    ._reclaim_restore_handle(
                        _receipt, _guard_depth, _heal_suppress) \
                    and cls._reclaim_guard_handle(
                        _receipt, _guard_depth, _heal_suppress)
            if landed and _receipt is not None:
                # Orphan handles published
                # into this receipt's stamp
                # record gate landing too
                # (r67-2): a guard or
                # restore handle whose
                # receipt publication
                # exhausted lives in the
                # record, not the receipt,
                # and a landed outcome
                # published over it would
                # let the caller's
                # tombstone removal discard
                # its only record. Reclaim
                # the record's orphans;
                # failure keeps the close
                # unlanded and the record
                # reachable.
                finish_state = cls \
                    ._receipt_state(_receipt)
                if finish_state is None:
                    # An unreadable receipt
                    # state is unknown, never
                    # orphan-free (r68-6):
                    # the gate used to skip
                    # and publish landed.
                    landed = False
                elif finish_state[
                        "sentinel"] is not None:
                    finish_record, finish_read \
                        = cls \
                        ._stranded_stamp_get_strict(
                            finish_state[
                                "sentinel"])
                    if not finish_read:
                        landed = False
                    elif finish_record \
                            is not None \
                            and finish_record.get(
                                "identity") \
                            == finish_state[
                                "stamped_identity"]:
                        landed = cls \
                            ._reclaim_orphaned_restore(
                                finish_record,
                                _heal_suppress,
                                _record_key=
                                finish_state[
                                    "sentinel"])
                # The pending-channel guard
                # tagged with this receipt
                # already gated landing in
                # the guard reclaim above
                # (r68-5).
            if landed and registry_entry is not None:
                cls._stranded_registry_drop(
                    fd, registry_entry)
            if _guard_depth == 0:
                taken = cls._take_close_noted()
                final_noted = taken or noted_value
            else:
                final_noted = \
                    cls._peek_close_noted() \
                    or noted_value
            if _receipt is not None:
                # Stamp the outcome into the
                # caller's receipt before
                # returning (r61-12), bounded and
                # never raising: an interrupt
                # between this return and the
                # caller's closed-marking then
                # replays this outcome instead of
                # re-closing a possibly reused
                # number. A fault inside the
                # stamp is itself an interrupt of
                # this close (r62-10): noting it
                # after final_noted was computed
                # used to persist None and return
                # clean, so the stamp loop merges
                # post-stamp notes back into both
                # the receipt and the return.
                for _ in range(8):
                    try:
                        _receipt["landed"] = landed
                        if _receipt.get("noted") \
                                is None:
                            _receipt["noted"] = \
                                final_noted
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                        if _guard_depth == 0:
                            extra = \
                                cls._take_close_noted()
                            if final_noted is None:
                                final_noted = extra
            if _guard_depth == 0:
                extra = cls._take_close_noted()
                if extra is not None \
                        and final_noted is None:
                    final_noted = extra
                    if _receipt is not None:
                        for _ in range(8):
                            try:
                                if _receipt.get(
                                        "noted") is None:
                                    _receipt["noted"] = \
                                        final_noted
                                break
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
            return landed, final_noted

        if _receipt is not None:
            # Receipt discipline (r61-12): a
            # receipt already started means an
            # earlier call began closing this
            # number; its ownership proof is
            # spent, so this re-entry never
            # closes again. A recorded landed
            # outcome replays; a provably gone
            # number (EBADF) proves the earlier
            # close landed; anything else leaks
            # bounded rather than capturing a
            # guard for a possible rival. A
            # fresh receipt is stamped started
            # before any close attempt below.
            # The decision fields read as
            # one strict unit (r65-11):
            # per-field _receipt_get reads
            # returned the same None on
            # exhaustion as on absence, so
            # an armed receipt could
            # replay as never-armed and an
            # exhausted restore entry as
            # absent. An unreadable state
            # fails closed below.
            receipt_state = cls._receipt_state(
                _receipt)
            receipt_read = receipt_state is not None
            receipt_started = bool(
                receipt_state
                and receipt_state["started"])
            receipt_landed = bool(
                receipt_state
                and receipt_state["landed"])
            receipt_noted = \
                receipt_state["noted"] \
                if receipt_state else None
            if not receipt_read:
                # Read exhaustion fails closed
                # (r62-2): defaulting started to
                # False drove the fresh-close
                # branch against a receipt whose
                # earlier close may already have
                # landed and whose number a rival
                # may have reused. An unreadable
                # receipt never closes; only a
                # provably gone number (EBADF)
                # reports landed — and only
                # once its recorded children
                # reclaim (r66-11): the gone
                # verdict used to publish
                # landed without checking a
                # live nested restore handle,
                # and the caller's tombstone
                # removal then discarded the
                # only receipt reaching it. A
                # number still naming a
                # descriptor preserves every
                # child proof untouched.
                gone = False
                for _ in range(8):
                    try:
                        os.fstat(fd)
                        break
                    except OSError as exc:
                        gone = exc.errno == \
                            errno.EBADF
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                        if receipt_noted is None:
                            receipt_noted = exc
                if not gone:
                    return _finish(
                        False, receipt_noted)
                children_landed = cls \
                    ._reclaim_restore_handle(
                        _receipt, _guard_depth, _heal_suppress) \
                    and cls._reclaim_guard_handle(
                        _receipt, _guard_depth, _heal_suppress)
                return _finish(
                    children_landed, receipt_noted)
            reclaim_fresh = False
            if receipt_started:
                if receipt_landed:
                    restore_landed = cls \
                        ._reclaim_restore_handle(
                            _receipt, _guard_depth, _heal_suppress)
                    guard_landed = cls \
                        ._reclaim_guard_handle(
                            _receipt, _guard_depth, _heal_suppress)
                    return _finish(
                        restore_landed
                        and guard_landed,
                        receipt_noted)
                stamped_identity = \
                    receipt_state["stamped_identity"]
                # Proven means recorded True
                # (r66-7): a partially
                # published candidate whose
                # stamp_proven store
                # exhausted left the field
                # absent, and reading
                # absence as proven counted
                # the resting tuple landed
                # over a live descriptor
                # whose stamp never ran.
                stamp_proven = \
                    receipt_state["stamp_proven"] \
                    is True
                if stamped_identity is not None:
                    # Generation-proved reclaim
                    # (r63-4): the receipt recorded
                    # the stamped identity before
                    # the stamp landed, so a
                    # descriptor still matching it
                    # is provably this close's own
                    # — an interrupt after the
                    # stamp no longer strands it
                    # behind a started receipt.
                    original_offset = \
                        receipt_state[
                            "original_offset"]
                    sentinel = \
                        receipt_state["sentinel"]
                    with cls._fd_reclaim_lock:
                        verdict = None
                        for _ in range(3):
                            verdict = cls \
                                ._fd_description_matches(
                                    fd,
                                    stamped_identity)
                            if verdict is not None:
                                break
                        if verdict is True:
                            landed, reclaim_noted = \
                                cls._close_stamped_fallback(
                                    fd,
                                    stamped_identity,
                                    original_offset,
                                    sentinel,
                                    _receipt,
                                    _guard_depth,
                                    receipt_noted,
                                    stamp_proven,
                                    _heal_suppress)
                            if landed:
                                # The target outcome
                                # is proven, so the
                                # recorded guard
                                # reclaims (r66-2);
                                # an unlanded guard
                                # keeps the close
                                # unlanded for replay
                                # instead of leaking
                                # behind a landed
                                # target.
                                landed = cls \
                                    ._reclaim_guard_handle(
                                        _receipt,
                                        _guard_depth, _heal_suppress)
                            return _finish(
                                landed,
                                reclaim_noted)
                        if verdict is False:
                            pre_identity = \
                                receipt_state["identity"]
                            pre_verdict = None
                            if pre_identity \
                                    is not None:
                                for _ in range(3):
                                    pre_verdict = cls \
                                        ._fd_description_matches(
                                            fd,
                                            pre_identity)
                                    if pre_verdict \
                                            is not None:
                                        break
                            if pre_verdict is True:
                                if receipt_state[
                                        "not_landed_proven"]:
                                    # The faulted
                                    # close was
                                    # proven not
                                    # landed while
                                    # its guard or
                                    # stamp lived
                                    # (r64-16): the
                                    # resting tuple
                                    # is this
                                    # close's own
                                    # descriptor,
                                    # so fresh-close
                                    # instead of
                                    # counting it
                                    # landed.
                                    if not cls \
                                            ._reclaim_restore_handle(
                                                _receipt,
                                                _guard_depth, _heal_suppress):
                                        return _finish(
                                            False,
                                            receipt_noted)
                                    if not cls \
                                            ._reclaim_guard_handle(
                                                _receipt,
                                                _guard_depth, _heal_suppress):
                                        return _finish(
                                            False,
                                            receipt_noted)
                                    reclaim_fresh = True
                                elif receipt_state[
                                        "stamp_restored"]:
                                    # A pre-restored
                                    # no-alias close
                                    # left the
                                    # resting tuple
                                    # ambiguous
                                    # (r65-2):
                                    # unlanded, or
                                    # landed with a
                                    # rival
                                    # reopened. Fail
                                    # closed: never
                                    # count it
                                    # landed, never
                                    # fresh-close
                                    # it. The
                                    # recorded
                                    # children stay
                                    # untouched
                                    # (r66-4):
                                    # reclaiming them
                                    # here restored
                                    # the shared
                                    # offset and
                                    # closed the
                                    # handle replay
                                    # still needs as
                                    # its proof.
                                    return _finish(
                                        False,
                                        receipt_noted)
                                elif receipt_state[
                                        "close_armed"] \
                                        and not stamp_proven:
                                    # Armed at the
                                    # resting tuple
                                    # with an
                                    # unproven stamp
                                    # (r65-6): the
                                    # stamp may
                                    # never have
                                    # landed, so
                                    # the tuple
                                    # cannot tell a
                                    # landed close
                                    # from a live
                                    # descriptor
                                    # whose close
                                    # faulted. Fail
                                    # closed instead
                                    # of counting a
                                    # landing, with
                                    # every child
                                    # proof preserved
                                    # (r66-4).
                                    return _finish(
                                        False,
                                        receipt_noted)
                                elif receipt_state[
                                        "close_armed"]:
                                    # The close was
                                    # attempted and
                                    # the resting
                                    # tuple now
                                    # names either
                                    # our restored
                                    # descriptor or
                                    # a rival's
                                    # reopen of the
                                    # same directory
                                    # (r64-4): the
                                    # tuple cannot
                                    # tell them
                                    # apart, so the
                                    # close counts
                                    # as landed and
                                    # the number is
                                    # never
                                    # fresh-closed.
                                    restore_landed = \
                                        cls._reclaim_restore_handle(
                                            _receipt,
                                            _guard_depth, _heal_suppress)
                                    guard_landed = \
                                        cls._reclaim_guard_handle(
                                            _receipt,
                                            _guard_depth, _heal_suppress)
                                    return _finish(
                                        restore_landed
                                        and guard_landed,
                                        receipt_noted)
                                # The stamp never
                                # landed: fall
                                # through to the
                                # fresh close below.
                                reclaim_fresh = True
                            elif pre_verdict is False \
                                    and (displaced := cls
                                    ._displaced_stamp_proven(
                                        fd,
                                        stamped_identity,
                                        original_offset,
                                        receipt_state,
                                        _receipt)) \
                                    is True:
                                # The descriptor
                                # still names this
                                # close's
                                # description, but
                                # another stamp
                                # displaced its
                                # offset (r64-5):
                                # the tuple
                                # mismatch used to
                                # count as gone or
                                # reused, reporting
                                # landed over a
                                # live descriptor.
                                # A registered
                                # sentinel offset
                                # on the same
                                # description
                                # proves ownership
                                # (a rival cannot
                                # reproduce a
                                # randomized
                                # sentinel), so
                                # restore the
                                # resting offset,
                                # reclaim any
                                # restore handle,
                                # and fresh-close.
                                if not cls \
                                        ._reclaim_restore_handle(
                                            _receipt,
                                            _guard_depth, _heal_suppress):
                                    return _finish(
                                        False,
                                        receipt_noted)
                                if not cls \
                                        ._reclaim_guard_handle(
                                            _receipt,
                                            _guard_depth, _heal_suppress):
                                    return _finish(
                                        False,
                                        receipt_noted)
                                reclaim_fresh = True
                            elif pre_verdict is False \
                                    and displaced \
                                    is None:
                                # A displaced
                                # stamp with
                                # unproven
                                # continuity
                                # (r66-5): the
                                # descriptor may
                                # still be this
                                # close's, live.
                                # Fail closed
                                # with every
                                # proof preserved
                                # instead of
                                # counting the
                                # close landed.
                                return _finish(
                                    False, receipt_noted)
                            elif pre_verdict is False:
                                # Gone or reused:
                                # the earlier close
                                # landed.
                                restore_landed = cls \
                                    ._reclaim_restore_handle(
                                        _receipt,
                                        _guard_depth, _heal_suppress)
                                guard_landed = cls \
                                    ._reclaim_guard_handle(
                                        _receipt,
                                        _guard_depth, _heal_suppress)
                                return _finish(
                                    restore_landed
                                    and guard_landed,
                                    receipt_noted)
                            else:
                                # The resting
                                # verdict exhausted
                                # (r65-11): it
                                # proves nothing,
                                # so fail closed
                                # instead of
                                # counting the
                                # close landed,
                                # with the restore
                                # handle and stamp
                                # preserved for
                                # the next replay
                                # (r66-4).
                                return _finish(
                                    False, receipt_noted)
                        else:
                            # The stamped verdict
                            # exhausted (r66-4):
                            # reclaiming the
                            # restore handle here
                            # restored the shared
                            # offset and closed
                            # the handle, so the
                            # next replay read
                            # the armed resting
                            # tuple as landed
                            # over the live
                            # target. Preserve
                            # every proof and
                            # fail closed.
                            return _finish(
                                False, receipt_noted)
                if not reclaim_fresh \
                        and stamped_identity \
                        is None \
                        and receipt_state[
                            "not_landed_proven"]:
                    # Armed but proven not
                    # landed (r64-16): the
                    # guard verdicts named
                    # this descriptor after
                    # the faulted close, so
                    # the number was never
                    # freed. Fresh-close.
                    reclaim_fresh = True
                if not reclaim_fresh \
                        and stamped_identity \
                        is None \
                        and not receipt_state[
                            "close_armed"]:
                    # Started but never armed
                    # (r64-16): the earlier call
                    # faulted before its first
                    # close attempt — guard
                    # setup, capture — so the
                    # number was never freed and
                    # still names this close's
                    # descriptor. Fall through
                    # to the fresh close instead
                    # of leaking behind the
                    # started receipt.
                    reclaim_fresh = True
                if not reclaim_fresh:
                    gone = False
                    for _ in range(8):
                        try:
                            os.fstat(fd)
                            break
                        except OSError as exc:
                            gone = exc.errno == \
                                errno.EBADF
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(
                                exc)
                            if receipt_noted is None:
                                receipt_noted = exc
                    if not gone:
                        # The number still
                        # names a descriptor
                        # (r66-4): preserve
                        # the recorded
                        # children as replay
                        # proof instead of
                        # reclaiming them
                        # into a false
                        # resting tuple.
                        return _finish(
                            False, receipt_noted)
                    children_landed = cls \
                        ._reclaim_restore_handle(
                            _receipt, _guard_depth, _heal_suppress) \
                        and cls \
                        ._reclaim_guard_handle(
                            _receipt, _guard_depth, _heal_suppress)
                    return _finish(
                        children_landed,
                        receipt_noted)
            if not receipt_started:
                started_stamped = False
                for _ in range(8):
                    try:
                        _receipt["started"] = True
                        started_stamped = True
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(exc)
                if not started_stamped:
                    # Write exhaustion fails closed
                    # (r62-2): closing without a
                    # durable started marker lets a
                    # re-entry after a landed close
                    # capture a rival's reused
                    # number as fresh. Leak bounded
                    # instead; a re-entry whose stamp
                    # lands closes safely.
                    return _finish(False, receipt_noted)

        # Depth-2 closes take the stamped
        # fallback below instead of a
        # single attempt (r64-6): a single
        # pre-landing interrupt used to
        # leave a started receipt with no
        # stamp and no landed proof, and
        # replay never attempted the close
        # again while the parent reported
        # landed over the live handle. The
        # fallback stamps and records its
        # proof at every depth, so replay
        # reclaims provably; only guard
        # acquisition stops at depth 2,
        # bounding the guard recursion.
        # Guard acquisition behind its own
        # bounded recovery (r61-3): an escape
        # at the wrapper's return boundary used
        # to abort the close with the guard
        # duped and the descriptor unattempted
        # — a permanent leak for an unpin whose
        # stack entry was already removed. The
        # guard box carries the proven guard
        # across that boundary; recovery adopts
        # it and the close proceeds.
        if _receipt is not None \
                and receipt_started \
                and reclaim_fresh:
            # A prior attempt's recorded
            # guard reclaims before a fresh
            # guard publishes over its
            # entry (r66-2): the fresh
            # publication used to orphan a
            # live prior guard behind the
            # overwritten receipt entry.
            if not cls._reclaim_guard_handle(
                    _receipt, _guard_depth, _heal_suppress):
                return _finish(
                    False, receipt_noted)
        # The guard proof objects exist
        # before acquisition runs
        # (r66-2): the guard receipt used
        # to be created after acquisition
        # returned, and an interrupt at
        # that store escaped with the
        # guard reachable only through
        # the unwinding frame while its
        # cleanup finally had yet to
        # start. Acquisition now runs
        # inside the finally's region,
        # the guard publishes into the
        # target receipt in one store
        # the moment it is acquired, and
        # the finally receipt-closes it
        # on every path — including an
        # unlanded guard close, which
        # keeps the whole close unlanded
        # for replay instead of
        # discarding the guard receipt.
        guard_box = {}
        guard = None
        guard_receipt = {}
        guard_closed = False
        guard_publish_failed = False
        guard_published = False
        adopted_receipt = None
        landed = False
        stamped_identity = None
        sentinel = None
        original_offset = None
        stamp_proven = False
        stamp_abort = False
        try:
            for _ in range(
                    8 if _guard_depth < 2 else 0):
                try:
                    guard = cls \
                        ._acquire_close_guard(
                            fd, _guard_depth,
                            guard_box,
                            _heal_suppress)
                    if guard is None:
                        # Never degrade over a
                        # live boxed guard
                        # (r61-3).
                        guard = cls \
                            ._recover_boxed_guard(
                                fd, _guard_depth,
                                guard_box,
                                _heal_suppress)
                    break
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
                    guard = cls \
                        ._recover_boxed_guard(
                            fd, _guard_depth,
                            guard_box,
                            _heal_suppress)
                    if guard is not None:
                        break
            if guard is not None:
                # The slot receipt the box
                # published at reservation
                # is the guard's one proof
                # object (r66-2): the guard
                # close replays it instead
                # of minting a second
                # receipt whose landing the
                # box recovery could not
                # see. Adoption reads the
                # box strict (r67-2): an
                # exhausted read used to
                # leave a fresh empty
                # receipt in place while
                # the box held the real
                # one, and the box clear
                # below then discarded the
                # only link to it.
                adopted = False
                for _ in range(8):
                    try:
                        entry = guard_box.get(
                            "guard")
                        if entry is not None \
                                and entry["fd"] \
                                == guard:
                            guard_receipt = \
                                entry["receipt"]
                            adopted_receipt = \
                                guard_receipt
                        adopted = True
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                if not adopted:
                    guard_publish_failed = True
                elif _receipt is not None:
                    if cls._receipt_store(
                            _receipt, "guard",
                            (guard,
                             guard_receipt)):
                        guard_published = True
                    else:
                        # An unpublishable
                        # guard never guards a
                        # close (r66-2): the
                        # finally retries
                        # publication before
                        # closing it, and the
                        # close degrades to
                        # the stamped fallback,
                        # whose proof publishes
                        # through the receipt
                        # instead.
                        guard_publish_failed = True
            if guard_published:
                # The box clears only once
                # publication is confirmed
                # (r67-2): clearing it past
                # a failed store discarded
                # the recovery record
                # while the guard receipt
                # lived only in this frame.
                cls._clear_guard_box(guard_box)
            if guard is not None \
                    and not guard_publish_failed:
                # A receipted guard close stamps
                # the description like the
                # fallback (r64-16): the guard
                # proves retries while it lives,
                # but a faulted close whose
                # verdicts exhaust used to leave
                # a started, armed receipt with
                # no generation proof, and
                # replay could only leak behind
                # it. The stamp survives the
                # guard's own close, so replay
                # reclaims provably; the guard
                # restores the resting offset
                # after a landed close.
                # The identity capture runs
                # for receipt-free closes too
                # (r66-14): its descriptor
                # flags are the continuity
                # witness a faulted retry
                # checks before closing
                # again, receipt or not. The
                # stamp itself records only
                # through a receipt.
                identity = None
                flags_baseline = None
                with cls._fd_reclaim_lock:
                    for _ in range(8):
                        identity = cls \
                            ._fd_description_identity(
                                fd)
                        if identity is not None:
                            break
                    if identity is not None:
                        identity = cls \
                            ._restore_stranded_stamp(
                                fd, identity,
                                _heal_suppress)
                    if identity is not None \
                            and len(identity) > 4:
                        flags_baseline = identity[4]
                    if flags_baseline is None:
                        # The descriptor-flags
                        # baseline captures on
                        # its own (r67-14): the
                        # full identity capture
                        # can exhaust while a
                        # bare F_GETFD still
                        # reads, and the retry
                        # used to skip the
                        # continuity check
                        # entirely when the
                        # identity was None,
                        # closing a dup
                        # replacement the kcmp
                        # verdict could not
                        # distinguish.
                        for _ in range(8):
                            try:
                                flags_baseline = \
                                    fcntl.fcntl(
                                        fd,
                                        fcntl.F_GETFD)
                                break
                            except OSError as exc:
                                if exc.errno \
                                        == errno.EBADF:
                                    break
                                cls._note_close_interrupt(
                                    exc)
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
                    if identity is not None \
                            and _receipt is not None:
                        original_offset = \
                            identity[3]
                        (stamped_identity,
                         sentinel,
                         _stamp_may,
                         noted,
                         stamp_proven,
                         stamp_abort) = cls \
                            ._stamp_description(
                                fd, identity,
                                _receipt, noted,
                                _heal_suppress)
                        if sentinel is not None:
                            _heal_suppress = \
                                _heal_suppress \
                                | {sentinel}
                            cls._receipt_store(
                                _receipt,
                                "heal_suppress",
                                _heal_suppress)
                landed = False
                if stamp_abort:
                    # The generation floor
                    # could not retire the
                    # prior proof (r68-11):
                    # arming a close now
                    # would let replay count
                    # the resting tuple
                    # landed behind that
                    # proof over the live
                    # descriptor. The
                    # attempt reports
                    # unlanded and consumes
                    # nothing.
                    pass
                elif cls._arm_close(_receipt):
                    failures = 0
                    while True:
                        try:
                            os.close(fd)
                            landed = True
                            break
                        except OSError:
                            landed = True
                            break
                        except BaseException as exc:
                            cls._note_close_interrupt(exc)
                            if noted is None:
                                noted = exc
                            failures += 1
                            if failures >= 8:
                                break
                            verdict = None
                            for _ in range(3):
                                verdict = \
                                    cls._fd_same_description(
                                        fd, guard)
                                if verdict is not None:
                                    break
                            if verdict is False:
                                landed = True
                                break
                            if verdict is None:
                                break
                            # Description
                            # identity is not
                            # number continuity
                            # (r66-14): a close
                            # that landed, with
                            # an ordinary dup of
                            # a surviving alias
                            # onto the freed
                            # number before the
                            # post-syscall
                            # interrupt, still
                            # kcmp-matches the
                            # guard. The
                            # descriptor flags
                            # dup clears prove
                            # the number is a
                            # replacement: the
                            # owned close landed
                            # and the retry must
                            # not close the dup.
                            # The check runs
                            # against the flags
                            # baseline captured
                            # before the attempt
                            # (r67-14), and a
                            # missing baseline
                            # stops the retry:
                            # kcmp alone cannot
                            # distinguish the
                            # replacement.
                            if flags_baseline is None:
                                break
                            continuity = None
                            for _ in range(3):
                                try:
                                    continuity = \
                                        fcntl.fcntl(
                                            fd,
                                            fcntl.F_GETFD) \
                                        == flags_baseline
                                    break
                                except OSError as exc:
                                    if exc.errno \
                                            == errno.EBADF:
                                        continuity = \
                                            False
                                    break
                                except BaseException as exc:
                                    cls._note_close_interrupt(
                                        exc)
                            if continuity is False:
                                landed = True
                                break
                            if continuity is None:
                                break
                    # No landed store here
                    # (r67-9): the guard child
                    # still has to close in
                    # the finally, and a
                    # landed=True published
                    # before that cleanup let
                    # receipt consumers treat
                    # the guard slot as spent
                    # while it lived. _finish
                    # stamps the outcome after
                    # its child gate.
                    if not landed:
                        # Prove the descriptor is
                        # still this close's for
                        # replay (r64-16): a
                        # faulted close whose
                        # verdicts exhausted
                        # re-probes ownership
                        # while the guard lives,
                        # and the marker lets
                        # replay fresh-close
                        # instead of counting
                        # the armed tuple landed.
                        proven = False
                        flags_verified = False
                        for _ in range(3):
                            verdict = \
                                cls._fd_same_description(
                                    fd, guard)
                            if verdict is not None:
                                proven = verdict
                                break
                        if not proven \
                                and stamped_identity \
                                is not None \
                                and stamp_proven:
                            # The kcmp verdict
                            # exhausted, but the
                            # stamped tuple is
                            # generation proof of
                            # its own (r64-16): a
                            # descriptor still at
                            # the randomized
                            # sentinel is this
                            # close's, so the
                            # marker records even
                            # when the guard
                            # verdict cannot.
                            for _ in range(3):
                                verdict = cls \
                                    ._fd_description_matches(
                                        fd,
                                        stamped_identity)
                                if verdict is not None:
                                    proven = verdict
                                    # The stamped
                                    # tuple match
                                    # verifies the
                                    # descriptor
                                    # flags itself
                                    # (r67-15).
                                    flags_verified = \
                                        verdict
                                    break
                        if proven \
                                and not flags_verified:
                            # The marker needs
                            # number continuity
                            # too (r66-14): a
                            # dup replacement
                            # kcmp-matches the
                            # guard, and a
                            # marker recorded
                            # for it would let
                            # replay fresh-close
                            # the replacement.
                            # A descriptor-flag
                            # mismatch proves
                            # the owned close
                            # landed instead.
                            # The verification
                            # must conclude
                            # (r67-15): faulted
                            # flag reads used to
                            # leave proven true
                            # and publish the
                            # marker for the
                            # replacement, so an
                            # exhausted or
                            # baselineless check
                            # withholds the
                            # marker and leaves
                            # the outcome
                            # unproven.
                            if flags_baseline is None:
                                proven = False
                            else:
                                for _ in range(3):
                                    try:
                                        if fcntl.fcntl(
                                                fd,
                                                fcntl.F_GETFD) \
                                                != flags_baseline:
                                            proven = False
                                            landed = True
                                        else:
                                            flags_verified \
                                                = True
                                        break
                                    except OSError as exc:
                                        if exc.errno \
                                                == errno.EBADF:
                                            proven = False
                                            landed = True
                                        break
                                    except BaseException as exc:
                                        cls._note_close_interrupt(
                                            exc)
                                if not flags_verified \
                                        and proven:
                                    proven = False
                        if proven:
                            cls._record_not_landed_proven(
                                _receipt)
                    if landed \
                            and stamped_identity \
                            is not None:
                        # Restore the resting
                        # offset through the
                        # guard alias; the
                        # stranded-stamp record
                        # drops only once the
                        # restoration proves.
                        for _ in range(8):
                            probe = cls \
                                ._fd_description_identity(
                                    guard)
                            if probe is None \
                                    or probe[:3] \
                                    != stamped_identity[:3] \
                                    or probe[3] \
                                    != sentinel:
                                break
                            try:
                                os.lseek(
                                    guard,
                                    original_offset,
                                    os.SEEK_SET)
                            except BaseException as exc:
                                cls._note_close_interrupt(
                                    exc)
                                if noted is None:
                                    noted = exc
                                continue
                            probe = cls \
                                ._fd_description_identity(
                                    guard)
                            if probe is not None \
                                    and probe[:3] \
                                    == stamped_identity[:3] \
                                    and probe[3] \
                                    == original_offset:
                                cls._drop_stranded_stamp(
                                    sentinel,
                                    stamped_identity,
                                    _heal_suppress)
                                break
        finally:
            if guard is None \
                    and not guard_closed:
                # An escape inside
                # acquisition may have
                # left a proven guard in
                # the box with no local
                # holding it (r66-2):
                # recover and close it
                # here instead of
                # orphaning it behind
                # the unwinding frame.
                for _ in range(8):
                    try:
                        guard = cls \
                            ._recover_boxed_guard(
                                fd, _guard_depth,
                                guard_box,
                                _heal_suppress)
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
            if guard is not None \
                    and _receipt is not None \
                    and not guard_published:
                # Publication is ensured
                # here on every path
                # (r67-2): an interrupt
                # after acquisition
                # assigned the guard but
                # before the publication
                # store used to skip
                # publication entirely —
                # the recovery branch
                # required guard is None —
                # and a publication store
                # that exhausted left the
                # guard receipt in this
                # frame alone. Adopt the
                # box receipt strict, then
                # publish; the box clears
                # only behind a confirmed
                # publication.
                # The finally publishes
                # only a receipt it read
                # cleanly and verified
                # (r68-4): the adoption
                # loop used to proceed
                # past eight faulted reads
                # and publish the frame's
                # initial empty receipt,
                # then clear the box —
                # publishing the wrong
                # receipt and discarding
                # the real one. An
                # unconfirmed adoption
                # publishes nothing and
                # keeps the box.
                adoption_clean = False
                entry_matched = False
                for _ in range(8):
                    try:
                        entry = guard_box.get(
                            "guard")
                        if entry is not None \
                                and entry["fd"] \
                                == guard:
                            guard_receipt = \
                                entry["receipt"]
                            entry_matched = True
                        adoption_clean = True
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                if adopted_receipt is not None:
                    if guard_receipt \
                            is not adopted_receipt:
                        adoption_clean = False
                elif not entry_matched:
                    adoption_clean = False
                if not adoption_clean:
                    guard_publish_failed = True
                else:
                    guard_published = cls \
                        ._receipt_store(
                            _receipt, "guard",
                            (guard, guard_receipt))
                    if guard_published:
                        cls._clear_guard_box(
                            guard_box)
            if guard is not None \
                    and not guard_closed:
                # The guard close must not
                # heal this close's live
                # stamp (r66-3): while the
                # target outcome is
                # unproven — not landed, no
                # not-landed marker — the
                # guard's capture restored
                # the resting offset over
                # the still-open target,
                # and replay counted the
                # armed resting tuple
                # landed. Suppressing the
                # heal keeps the sentinel
                # as replay's generation
                # proof. Suppression unions
                # (r67-3): this close's
                # sentinel joins the
                # inherited set instead of
                # replacing it, so an outer
                # close's live stamp stays
                # suppressed through this
                # guard close too. An
                # unlanded guard close
                # keeps the whole close
                # unlanded (r66-2): its
                # receipt stays published
                # for replay instead of
                # being discarded with the
                # frame.
                heal_suppress = _heal_suppress
                if stamped_identity is not None:
                    # This close's own
                    # sentinel suppresses
                    # the guard close only
                    # while the outcome is
                    # unproven (r68-8): the
                    # receipt-carried set
                    # gained the sentinel at
                    # stamp time, and
                    # carrying it past a
                    # proven outcome kept
                    # the guard close's
                    # capture from healing
                    # the stamp, so its
                    # proof recorded the
                    # sentinel as its
                    # original offset and
                    # replay read the
                    # resting tuple as
                    # gone.
                    heal_suppress = \
                        _heal_suppress \
                        - {sentinel}
                    if not landed:
                        marker_state = cls \
                            ._receipt_state(
                                _receipt) \
                            if _receipt is not None \
                            else None
                        if marker_state is None \
                                or not marker_state[
                                    "not_landed_proven"]:
                            heal_suppress = \
                                heal_suppress \
                                | {sentinel}
                for _ in range(8):
                    try:
                        _guard_landed, guard_noted = \
                            cls._close_descriptor_verified(
                                guard,
                                _guard_depth + 1,
                                _receipt=guard_receipt,
                                _heal_suppress=heal_suppress)
                        guard_closed = True
                        if not _guard_landed:
                            landed = False
                            guard_unlanded = True
                        if noted is None:
                            noted = guard_noted
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(
                            exc)
                        if noted is None:
                            noted = exc
                if not guard_closed:
                    # Cleanup exhaustion is
                    # unlanded (r68-5): eight
                    # faulted cleanup calls
                    # used to leave
                    # guard_unlanded False,
                    # and the close could
                    # report landed over the
                    # open guard.
                    guard_unlanded = True
                    landed = False
                if guard_unlanded \
                        and _receipt is not None \
                        and not guard_published:
                    # The guard close did
                    # not land and its
                    # receipt never reached
                    # the target receipt
                    # (r67-2): retry the
                    # publication, and past
                    # exhaustion publish the
                    # guard into its own
                    # stamp record, tagged
                    # with this receipt, so
                    # replay and capture
                    # reclaim it instead of
                    # the stamped fallback
                    # reporting success over
                    # the open guard.
                    guard_published = cls \
                        ._receipt_store(
                            _receipt, "guard",
                            (guard,
                             guard_receipt))
                    if guard_published:
                        cls._clear_guard_box(
                            guard_box)
                    else:
                        # Publication falls
                        # through verified
                        # channels (r68-5):
                        # the guard's stamp
                        # record, then the
                        # target's, then the
                        # preallocated
                        # pending channel —
                        # each read back
                        # before the next is
                        # skipped, so the
                        # last recovery
                        # reference survives
                        # any one channel's
                        # exhaustion.
                        orphan_published = False
                        guard_state = cls \
                            ._receipt_state(
                                guard_receipt)
                        if guard_state is not None \
                                and guard_state[
                                    "sentinel"] \
                                is not None \
                                and guard_state[
                                    "stamped_identity"] \
                                is not None:
                            orphan_published = cls \
                                ._publish_orphaned_guard(
                                    guard_state[
                                        "sentinel"],
                                    guard_state[
                                        "stamped_identity"],
                                    guard,
                                    guard_receipt,
                                    _receipt)
                        if not orphan_published:
                            target_state = cls \
                                ._receipt_state(
                                    _receipt)
                            if target_state \
                                    is not None \
                                    and target_state[
                                        "sentinel"] \
                                    is not None \
                                    and target_state[
                                        "stamped_identity"] \
                                    is not None:
                                orphan_published = \
                                    cls._publish_orphaned_guard(
                                        target_state[
                                            "sentinel"],
                                        target_state[
                                            "stamped_identity"],
                                        guard,
                                        guard_receipt,
                                        _receipt)
                        if not orphan_published:
                            cls._publish_pending_guard(
                                guard,
                                guard_receipt,
                                _receipt)
                if guard_unlanded \
                        and _receipt is None:
                    # A receipt-free close's
                    # unlanded guard publishes
                    # into its stamp record
                    # (r68-5), the durable
                    # proof object a capture
                    # reclaims from; the
                    # pending channel is the
                    # fallback.
                    orphan_published = False
                    guard_state = cls \
                        ._receipt_state(
                            guard_receipt)
                    if guard_state is not None \
                            and guard_state[
                                "sentinel"] \
                            is not None \
                            and guard_state[
                                "stamped_identity"] \
                            is not None:
                        orphan_published = cls \
                            ._publish_orphaned_guard(
                                guard_state[
                                    "sentinel"],
                                guard_state[
                                    "stamped_identity"],
                                guard,
                                guard_receipt,
                                None)
                    if not orphan_published:
                        cls._publish_pending_guard(
                            guard,
                            guard_receipt,
                            None)
        if guard is not None \
                and not guard_publish_failed:
            return _finish(landed, noted)
        # The identity capture, stamp, close,
        # and restore share the reclaim lock
        # (r63-3): the original offset used to
        # be sampled before the lock, so a
        # worker paused before its close could
        # sample another operation's temporary
        # sentinel and restore it as the
        # original. Sampling inside the lock
        # serializes against every other
        # stamp window.
        with cls._fd_reclaim_lock:
            identity = None
            for _ in range(8):
                identity = \
                    cls._fd_description_identity(fd)
                if identity is not None:
                    break
                try:
                    os.fstat(fd)
                except OSError as exc:
                    if exc.errno == errno.EBADF:
                        return _finish(True, noted)
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
                    if noted is None:
                        noted = exc
            if identity is not None:
                identity = cls \
                    ._restore_stranded_stamp(
                        fd, identity,
                        _heal_suppress)
            if identity is None:
                if not cls._arm_close(_receipt):
                    return _finish(False, noted)
                try:
                    os.close(fd)
                    return _finish(True, noted)
                except OSError:
                    return _finish(True, noted)
                except BaseException as exc:
                    cls._note_close_interrupt(exc)
                    if noted is None:
                        noted = exc
                    return _finish(False, noted)
            # Generation-bearing tuple (r61-11):
            # stamp a randomized nonzero offset
            # sentinel and verify it landed; the
            # retry then proves this description
            # by its sentinel. The stamp proof
            # is recorded in the receipt before
            # the stamp lseek (r63-4), so an
            # interrupt at any boundary after
            # the stamp leaves a re-entry able
            # to prove and reclaim the
            # descriptor. When the proof cannot
            # be recorded or the stamp cannot
            # be proven, the close is a single
            # attempt and a faulted attempt
            # leaks instead of retrying on the
            # bare tuple.
            original_offset = identity[3]
            (stamped_identity, sentinel,
             stamp_may_have_landed, noted,
             stamp_proven, stamp_abort) = \
                cls._stamp_description(
                    fd, identity, _receipt, noted,
                    _heal_suppress)
            if stamp_abort:
                # The generation floor
                # could not retire the
                # prior proof (r68-11):
                # the single armed close
                # below would consume the
                # marker and let replay
                # count the resting tuple
                # landed behind the prior
                # proof. Report unlanded
                # with nothing consumed.
                return _finish(False, noted)
            if sentinel is not None:
                _heal_suppress = \
                    _heal_suppress | {sentinel}
                cls._receipt_store(
                    _receipt, "heal_suppress",
                    _heal_suppress)
            if stamped_identity is not None:
                if guard_unlanded \
                        and guard is not None \
                        and _receipt is not None \
                        and not guard_published:
                    # The guard's own stamp
                    # record may already have
                    # dropped behind its
                    # proven restoration
                    # (r67-2), leaving the
                    # finally's orphan
                    # publication nowhere to
                    # land. This stamp's
                    # record exists now, and
                    # publishing before the
                    # fallback runs lets its
                    # restoration drop reclaim
                    # the guard through the
                    # record instead of
                    # dropping past it.
                    guard_published = cls \
                        ._receipt_store(
                            _receipt, "guard",
                            (guard,
                             guard_receipt))
                    if guard_published:
                        cls._clear_guard_box(
                            guard_box)
                    else:
                        if not cls \
                                ._publish_orphaned_guard(
                                    sentinel,
                                    stamped_identity,
                                    guard,
                                    guard_receipt,
                                    _receipt):
                            cls._publish_pending_guard(
                                guard,
                                guard_receipt,
                                _receipt)
                landed, noted = \
                    cls._close_stamped_fallback(
                        fd, stamped_identity,
                        original_offset, sentinel,
                        _receipt, _guard_depth,
                        noted, stamp_proven,
                        _heal_suppress)
                return _finish(landed, noted)
            if stamp_may_have_landed:
                # The stamp may have landed
                # but restoration is proven
                # (r65-6): _stamp_description
                # returns no identity here
                # only after a probe read
                # the original offset back,
                # so the single attempt
                # below closes a descriptor
                # at its resting tuple.
                # Re-prove before closing:
                # a probe that cannot read
                # the original back fails
                # closed instead of closing
                # on an unaccounted stamp.
                for _ in range(8):
                    try:
                        os.lseek(
                            fd, original_offset,
                            os.SEEK_SET)
                        break
                    except BaseException as exc:
                        cls._note_close_interrupt(exc)
                        if noted is None:
                            noted = exc
                probe = cls \
                    ._fd_description_identity(fd)
                if probe is None \
                        or probe[:3] \
                        != identity[:3] \
                        or probe[3] \
                        != original_offset:
                    return _finish(False, noted)
            if not cls._arm_close(_receipt):
                return _finish(False, noted)
            try:
                os.close(fd)
                return _finish(True, noted)
            except OSError:
                return _finish(True, noted)
            except BaseException as exc:
                cls._note_close_interrupt(exc)
                if noted is None:
                    noted = exc
                # A mismatched tuple is not
                # landing proof (r65-6): an
                # alias stamp can move the
                # offset of a descriptor
                # whose close never landed.
                # Only a provably gone
                # number counts as landed.
                return _finish(
                    cls._fd_gone(fd) is True,
                    noted)

    # While a persistence step runs, the current thread also
    # carries the directory identity its decision inspected
    # (see _load_state): a mutation whose pin names a
    # different directory fails closed instead of landing an
    # inspected decision in a directory that was never
    # inspected. The pin recheck alone (pinned == path-now)
    # cannot see that case — a replacement that lands
    # between the inspection reads and the pin makes the
    # pin itself name the replacement, and every later
    # check passes against it. Reset failure decisions
    # clear the expectation: their denial avenues must land
    # in the directory replay follows now, governed by the
    # decision's stamped identity folds instead.
    _expected_dir_identity_local = threading.local()

    @classmethod
    def _expected_dir_identity(cls):
        """The inspected directory identity mutations must match."""
        identity = getattr(
            cls._expected_dir_identity_local, "identity", None)
        return identity if cls._identity_proven(identity) else None

    @classmethod
    def _pin_matches_expected(cls, pin, parent):
        """Whether a fresh pin names the inspected directory.

        True when no expectation is bound (mutations outside
        a persistence step keep their pin/path rechecks) or
        when the pin's proven identity equals the inspected
        identity. An unproven pin identity matches nothing.
        """
        expected = cls._expected_dir_identity()
        if expected is None:
            return True
        return cls._dir_identity(pin["fd"], parent) == expected

    @classmethod
    def _pin_dir(cls, parent):
        """Open ``parent`` once and pin it for this thread.

        Returns the pin entry; the caller releases it with
        _unpin_dir. An open failure propagates: a mutation
        whose directory cannot even be opened cannot land
        durably, and failing here fails closed exactly like
        the temp creation or unlink that would follow. The
        open is nonblocking and directory-only: a FIFO (or
        other non-directory) planted at the record path
        fails ENOTDIR at once instead of blocking the pin
        forever waiting for a writer.
        """
        # The open and its registration run under the
        # fd-reclaim lock: _fsync_dir reclaims a leaked
        # descriptor by scanning the process descriptor
        # set against a pre-open snapshot, and a pin
        # opened inside that window would be
        # indistinguishable from the leaked descriptor
        # by directory identity alone. Holding the lock
        # across open+register makes the pin either
        # predate the snapshot (excluded) or open after
        # the reclaim scan (never a candidate), so no
        # reclaim can close a live pin (r55-1).
        with cls._fd_reclaim_lock:
            return cls._pin_dir_locked(parent)

    @classmethod
    def _pin_dir_locked(cls, parent):
        # The entry and its rollback exist
        # before the open runs (r62-16): the
        # open used to run before the try,
        # so an interrupt after the syscall
        # allocated the descriptor — or at
        # the entry initialization before
        # the try was entered — lost the
        # number with no rollback owning it,
        # leaking one pin descriptor per
        # faulted acquisition. The entry is
        # created first, the try wraps the
        # open, and the rollback below owns
        # every descriptor whose number the
        # open returned.
        # The close receipt exists before the
        # fd is assigned (r63-16): unpin never
        # installs a receipt after the fact, so
        # receipt-install exhaustion cannot
        # strand a close on None, and the
        # closing flag tombstones the entry in
        # place (r63-15) instead of deleting
        # the only record that reaches the fd.
        entry = {"key": os.path.abspath(str(parent)),
                 "fd": None, "_close_receipt": {},
                 "_closing": False}
        fd = None
        try:
            fd = os.open(parent, os.O_RDONLY | os.O_NONBLOCK
                         | os.O_DIRECTORY | os.O_CLOEXEC)
            entry["fd"] = fd
            stack = getattr(cls._pinned_dir_local, "stack", None)
            if stack is None:
                stack = []
                cls._pinned_dir_local.stack = stack
            # The pin is keyed by the path's lexical
            # absolute form, never its resolved form: the
            # lookup in _fsync_dir must find this pin even
            # when the path has been replaced (a flipped
            # symlink resolves elsewhere), because syncing
            # the pinned descriptor is exactly what makes
            # the replacement irrelevant.
            stack.append(entry)
        except BaseException:
            # An interrupt between the open and the
            # caller's receipt of the entry must not
            # leak the pin: a leaked entry would govern
            # later fsyncs of this path with a stale
            # descriptor and strand its fd. Remove the
            # entry if it landed, close the descriptor,
            # and propagate. The removal retries
            # bounded and the close is gated on its
            # proof (r61-15): the rollback used to
            # swallow a removal fault and close
            # unconditionally, leaving a closed
            # descriptor on the pin stack whose
            # orphan release could close a rival
            # that reused the number, and whose
            # lookup returned the dead number as a
            # live pin. When removal cannot be
            # proven past the bound, the descriptor
            # stays open under its entry and the
            # caller's orphan release reclaims it
            # through the removal-gated unpin.
            # Rollback unpins through the
            # tombstone path (r63-15/16): the
            # removal-then-close order lost the
            # descriptor when an interrupt fell
            # between the deletion and the
            # close, and closed without a
            # receipt. An unpin fault leaves
            # the entry (live or tombstone) on
            # the stack for the caller's orphan
            # release instead of stranding it.
            stored = fd is None
            if fd is not None:
                for _ in range(8):
                    try:
                        entry["fd"] = fd
                        stored = True
                        break
                    except BaseException:
                        continue
            if stored:
                try:
                    cls._unpin_dir(entry)
                except BaseException:
                    pass
            else:
                # The fd is known locally but
                # never stored; the store
                # precedes the append, so the
                # entry is not stacked. Close the
                # local number through the entry
                # receipt.
                receipt = None
                for _ in range(8):
                    try:
                        receipt = entry.get(
                            "_close_receipt")
                        break
                    except BaseException:
                        continue
                if receipt is not None:
                    cls._close_descriptor_verified(
                        fd, _receipt=receipt)
            raise
        return entry

    @classmethod
    def _unpin_dir(cls, entry):
        """Release a pin from _pin_dir, closing its descriptor.

        The entry tombstones in place before any
        close attempt (r63-15/16): it stays on the
        stack carrying its pre-installed close
        receipt, closes through that receipt, and
        leaves the stack only after the receipt is
        terminal, so an interrupt at any boundary
        leaves a retry — explicit or orphan — able
        to reach the descriptor through its own
        receipt. The close stays swallowed: the
        pin's work is already classified by the
        fsync and landing records made under it, so
        a close failure must not replace that
        outcome.
        """
        # The descriptor closes only when this
        # call actually removed the entry
        # (r56-4): a release retry after an
        # interrupt that followed a completed
        # unpin would otherwise close the number
        # a second time, hitting a rival that
        # reused it. Removal faults past the
        # bound raise instead of closing: the
        # entry stays on the stack with its
        # descriptor still open (a live pin a
        # later release can still reclaim),
        # never stranded closed for a later
        # sync to adopt after reuse. The
        # bounded release retries the whole
        # release on that raise.
        # Receipt-before-removal tombstone
        # (r63-15/16): the entry is the single
        # ownership record. It tombstones in
        # place (_closing, receipt attached,
        # still on the stack), closes through
        # its pre-installed receipt, and leaves
        # the stack only after the receipt is
        # terminal. The old order deleted the
        # entry first, so an interrupt between
        # deletion and close left the bounded
        # retry — explicit or orphan — with no
        # entry to reach; and receipt-install
        # exhaustion closed with None, letting
        # a retry mint a fresh receipt against
        # a rival's reused number.
        receipt = None
        fd = None
        noted = None
        obtained = False
        for _ in range(8):
            try:
                receipt = entry.get("_close_receipt")
                fd = entry["fd"]
                obtained = receipt is not None
                break
            except BaseException as exc:
                noted = exc
        if not obtained:
            # Fail closed: entry untouched on
            # the stack, descriptor open; the
            # bounded release retries.
            if noted is not None:
                raise noted
            raise RuntimeError(
                "pin entry without close receipt")
        marked = False
        for _ in range(8):
            try:
                entry["_closing"] = True
                marked = True
                break
            except BaseException as exc:
                noted = exc
        if not marked:
            raise noted
        if fd is not None:
            # The close runs through the entry
            # receipt while the tombstone is
            # still stacked: any interrupt
            # leaves fd+receipt reachable, and
            # re-entry replays the receipt
            # (r61-12) instead of closing again.
            # The verified close retries past
            # finite interrupts and never
            # retries into a reused number; its
            # noted interrupt stays swallowed —
            # the pin's work is already
            # classified, and a close fault must
            # not replace that outcome.
            cls._close_descriptor_verified(
                fd, _receipt=receipt)
        terminal = fd is None
        receipt_noted = None
        if not terminal:
            for _ in range(8):
                try:
                    # Terminal means landed
                    # (r64-16): a started
                    # receipt whose close
                    # faulted before its first
                    # attempt used to count as
                    # terminal, and the
                    # tombstone — the only
                    # record reaching the
                    # still-open descriptor —
                    # was deleted. An unlanded
                    # receipt keeps the
                    # tombstone stacked for
                    # the bounded release's
                    # replay.
                    terminal = bool(
                        receipt.get("landed"))
                    receipt_noted = \
                        receipt.get("noted")
                    break
                except BaseException as exc:
                    noted = exc
        if not terminal:
            # The close was never attempted
            # (its started stamp exhausted):
            # keep the tombstone stacked and
            # raise so the bounded release
            # retries the close.
            if receipt_noted is not None:
                raise receipt_noted
            if noted is not None:
                raise noted
            raise RuntimeError(
                "pin close not attempted; "
                "tombstone retained")
        # Removal, derived from stack state
        # (r62-17), gated on the terminal
        # receipt: an interrupt after the
        # deletion landed loses nothing — the
        # close is already replayable from
        # the entry, and an orphan retry has
        # nothing left to reclaim. Removal
        # faults past the bound raise with
        # the tombstone still stacked.
        failures = 0
        while True:
            try:
                stack = getattr(
                    cls._pinned_dir_local, "stack", None)
                if stack is not None:
                    for index in range(
                            len(stack) - 1, -1, -1):
                        if stack[index] is entry:
                            del stack[index]
                            break
                break
            except BaseException:
                failures += 1
                if failures >= 8:
                    raise

    @classmethod
    def _pin_stack_snapshot(cls):
        """The pin stack as it stands before an acquisition.

        Callers snapshot before acquiring so their
        cleanup can tell the entry an interrupted
        acquisition registered from the pins that
        were already held (see _release_pin).
        """
        stack = getattr(cls._pinned_dir_local, "stack", None)
        return list(stack) if stack else []

    @classmethod
    def _release_pin(cls, pin, pins_before):
        """Release a pin, reclaiming an orphaned acquisition.

        Cleanup is registered before the pin is
        acquired (the caller's finally holds the
        pre-acquisition snapshot), so no interrupt
        point exists between acquisition and
        cleanup registration: an interrupt
        delivered as _pin_dir returns — after its
        entry is registered, before the caller's
        assignment lands — still releases the pin
        instead of stranding a descriptor a later
        same-thread sync would adopt after the
        path moved. When the assignment never
        landed, the orphaned entry the
        acquisition registered (the one absent
        from the snapshot) is reclaimed here.
        The snapshot itself is taken inside the
        caller's guard (``pins_before`` starts
        as None): an interrupt at the snapshot
        leaves it None, no acquisition followed
        it, and there is nothing to release —
        in particular no pin held before the
        snapshot may be reclaimed as an orphan.
        """
        if pins_before is None:
            if pin is not None:
                cls._unpin_dir(pin)
            return
        # Each unpin is isolated (r57-6): a faulting
        # unpin — the pin's own or one orphan's —
        # must not abort the release and strand
        # every later orphan across all bounded
        # retries. The first noted interrupt
        # propagates after every reclaim was
        # attempted, so the bounded release still
        # retries the whole release and no genuine
        # interrupt is swallowed.
        noted = None
        if pin is not None:
            try:
                cls._unpin_dir(pin)
            except BaseException as exc:
                noted = exc
        # Reclaim every orphaned entry absent from the
        # snapshot, not only the first (r55-2): nested
        # acquisitions whose own releases were
        # interrupted leave orphans below this pin, and
        # reclaiming one per release lets the stack —
        # and its descriptors — grow without bound
        # across repeated faults. Entries absent from
        # the snapshot and still on the stack at this
        # release can only be orphans: every nested
        # scope that legitimately held one has already
        # returned through this finally.
        stack = getattr(cls._pinned_dir_local, "stack", None)
        if stack:
            for entry in list(reversed(stack)):
                if entry is pin:
                    continue
                if all(entry is not prior
                       for prior in pins_before):
                    try:
                        cls._unpin_dir(entry)
                    except BaseException as exc:
                        if noted is None:
                            noted = exc
        if noted is not None:
            raise noted

    @classmethod
    def _release_pin_bounded(cls, pin, pins_before):
        """Release a pin, retrying past release-entry interrupts.

        Finally blocks call this instead of _release_pin
        directly: an interrupt delivered as the release
        call is entered — before its body can run —
        would otherwise strand the pin (r55-2), exactly
        like the acquisition-return interrupts the
        snapshot discipline guards. The release retries
        bounded (8) until it lands; the first noted
        interrupt then propagates, so a genuine
        interrupt is never swallowed, only prevented
        from stranding the descriptor. Past the bound
        the interrupt propagates with the pin possibly
        stranded — the same bounded-leak posture as
        every other cleanup here.
        """
        noted = None
        for _ in range(8):
            try:
                cls._release_pin(pin, pins_before)
                break
            except BaseException as exc:
                if noted is None:
                    noted = exc
        if noted is not None:
            raise noted

    @classmethod
    def _pinned_dir_fd(cls, parent):
        """The innermost pinned descriptor for ``parent``, or None."""
        stack = getattr(cls._pinned_dir_local, "stack", None)
        if not stack:
            return None
        key = os.path.abspath(str(parent))
        for entry in reversed(stack):
            # A tombstoned entry (r63-15) is
            # closing or closed: its number is
            # never handed out as a live pin.
            if entry["key"] == key \
                    and not entry.get("_closing"):
                return entry["fd"]
        return None

    @classmethod
    def _dest_identity_in_dir(cls, dir_fd, name):
        """Identity of ``name`` inside an open directory.

        The destination-identity contract — ``(st_dev, st_ino)``
        when present, None when provably absent, ``"unknown"``
        when observation fails — sampled through the pinned
        descriptor, so it describes the directory the
        mutation was pinned to even when the path now
        resolves elsewhere.
        """
        # Sampled with stat, never open: opening the
        # destination would block on a FIFO planted at
        # the record name and would follow a symlink to
        # some other file's identity. The link itself
        # is what a rename replaces and what an unlink
        # removes, so its own identity is the landing
        # evidence.
        try:
            stat = os.stat(name, dir_fd=dir_fd,
                           follow_symlinks=False)
        except FileNotFoundError:
            return None
        except BaseException:
            return "unknown"
        return (stat.st_dev, stat.st_ino)

    @classmethod
    def _pin_path_identity_matches(cls, pin, parent):
        """Whether ``parent`` still names the pinned directory.

        The pinned descriptor's identity (sampled from
        the descriptor) must be proven and equal the
        identity of the directory now at the path. A
        mutation made durable in the pinned directory
        reports success only while the path replay
        follows still names that directory: a
        permanent replacement between the mutation and
        this check means the durable state and the
        visible state have diverged, and the step
        fails closed instead of reporting a durability
        replay will not follow. Any sampling failure
        proves nothing and matches nothing.
        """
        pinned = cls._dir_identity(pin["fd"], parent)
        if not cls._identity_proven(pinned):
            return False
        try:
            stat = os.stat(parent)
        except BaseException:
            return False
        return (stat.st_dev, stat.st_ino) == pinned

    def _box_sync_proven(self, box, sink):
        """Whether a box's fsync completion counts durable here.

        A completed fsync proves durability only for the
        directory it synced: the box's stamped identity must
        be proven, must equal the identity the decision
        pinned (when a sink carries one), and must equal the
        identity of the directory now at the record path —
        the directory replay follows. A fsync that synced a
        replaced directory, or whose directory identity is
        unproven, proves nothing about the pinned directory,
        however cleanly it completed.
        """
        cls = type(self)
        if not box or not box.get("durable"):
            return False
        identity = box.get("fsync_dir_identity")
        if not cls._identity_proven(identity):
            return False
        # The completion must cover every landing
        # recorded in the box: a sync that completed
        # before a later landing in the same box
        # persisted the pre-landing state, so the
        # box's durable flag alone — set by that
        # earlier sync — proves nothing about the
        # later landing (see _fsync_dir's
        # durable_mutation_seqs).
        seqs = box.get("durable_mutation_seqs") or {}
        if box.get("mutation_seq", 0) > seqs.get(identity, 0):
            return False
        if sink is not None:
            pinned = sink.get("record_dir_identity")
            if pinned is not None:
                return cls._identity_proven(pinned) \
                    and identity == pinned \
                    and self._current_record_dir_identity() \
                    == pinned
        return self._current_record_dir_identity() == identity

    @classmethod
    def _active_durability_box(cls):
        return getattr(cls._durability_box_local, "box", None)

    @classmethod
    def _mutation_key(cls, op, path, attempt=None):
        """Identity of one record mutation for landing tracking.

        A mutation is one operation (``"write"`` rename or
        ``"unlink"``) against one target record, bound to
        the attempt that issued it — the payload's attempt
        for writes, the active decision's attempt for
        unlinks (which carry no payload). Landing
        classification is recorded per mutation under this
        key, never as a single box-wide flag: a proven
        non-landing is a fact about one mutation only, and
        a box-wide ``not_landed`` would let one mutation's
        non-landing dismiss another mutation's
        interruption (the fallback's marker write proving
        not landed while its commit unlink landed under
        interrupt). Aggregates that only ever widen
        (``landed``, ``uncertain``) stay box-wide; the
        narrowing fact — proven not landed — is
        per-mutation.
        """
        if attempt is None:
            sink = cls._active_ambiguity_sink()
            if sink is not None:
                attempt = sink.get("attempt")
        return (op, path.name, attempt)

    @classmethod
    def _record_mutation_classification(cls, box, key, state,
                                        dir_identity=None):
        """Record one mutation's landing classification in a box.

        ``state`` is ``"landed"``, ``"not_landed"``, or
        ``"uncertain"`` for the mutation ``key`` names.
        Records never downgrade: landed outranks uncertain
        outranks not_landed, so a later attempt against
        the same target cannot erase an earlier attempt's
        stronger fact. The widening aggregates are kept
        alongside — any landed mutation sets
        ``box["landed"]``, any uncertain one sets
        ``box["uncertain"]`` — because every consumer of
        those reads them as "some mutation", the safe
        direction. ``not_landed`` has no aggregate: it is
        consulted only through the specific mutation's
        record (see _mutation_proven_not_landed).

        The widening aggregate is recorded first, in one
        update, and the per-mutation record second, in
        one assignment: an interrupt delivered at any
        statement of this recording can still preempt
        part of it, so no consumer may treat a missing
        record as proof either way. Consumers therefore
        re-derive a mutation's landing from the
        destination state itself — the filesystem state
        the mutation produced before its recording ran —
        whenever the record is missing or weaker than
        the destination proves (see _box_landed,
        _write_landed_by_identity_bound, and the fallback's
        destination-state accounting). A proven
        non-landing whose recording was preempted is
        recovered the same way: the destination the
        rename never replaced, or the record the unlink
        never removed, is still there to be observed.
        """
        if box is None or key is None:
            return
        if state == "landed":
            # The mutation sequence orders landings
            # against sync completions in the same box:
            # a completion proves durability only for
            # mutations whose sequence it reaches (see
            # _fsync_dir's durable_mutation_seqs), so a
            # later mutation sharing the box can never
            # inherit an earlier mutation's sync. The
            # directory the landing acted in is recorded
            # in the same update: a completion proves
            # durability only for landings in the
            # directory it synced, so a landing in a
            # replaced directory can never be counted
            # as covered by a sync of its replacement
            # (see _record_denial_fsync_completion).
            seq = box.get("mutation_seq", 0) + 1
            mutation_seqs = dict(
                box.get("mutation_seqs") or {})
            mutation_seqs[key] = seq
            update = {"landed": True,
                      "mutation_seq": seq,
                      "mutation_seqs": mutation_seqs}
            if cls._identity_proven(dir_identity):
                mutation_dirs = dict(
                    box.get("mutation_dirs") or {})
                mutation_dirs[key] = dir_identity
                update["mutation_dirs"] = mutation_dirs
            box.update(update)
        elif state == "uncertain":
            box.update({"uncertain": True})
        mutations = box.setdefault("mutations", {})
        rank = {"not_landed": 0, "uncertain": 1, "landed": 2}
        mutations[key] = state if (
            key not in mutations
            or rank[state] > rank[mutations[key]]) \
            else mutations[key]

    @classmethod
    def _downgrade_mutation_to_uncertain(cls, box, key):
        """Downgrade one mutation's record to uncertain.

        The one exception to records never downgrading:
        a landing proven inside a pinned directory the
        record path no longer names is a fact about that
        directory, not about the directory replay
        follows. For replay the landing is uncertain —
        the replacement's record was never touched — so
        the per-mutation record is forced to uncertain
        (the ranking in _record_mutation_classification
        would otherwise preserve the landed record and
        let a later sync of the replacement count this
        mutation as covered denial there). The widening
        aggregate stays: some mutation did land, in
        some directory, and consumers reading it as
        "some mutation" stay safe; directory-scoped
        consumers consult the per-mutation record and
        its recorded directory instead.
        """
        if box is None or key is None:
            return
        mutations = box.setdefault("mutations", {})
        mutations[key] = "uncertain"
        box.update({"uncertain": True})

    @classmethod
    def _box_landed_in_dir(cls, box, identity):
        """Whether the box proves a landing in one directory.

        A landed classification counts only with its
        recorded landing directory equal to the proven
        ``identity``: the per-mutation record, or the
        widening aggregate whose recorded directories
        include it (the aggregate and its directory
        record land in one update, so an interrupt
        between the two recordings still names the
        directory). A landing recorded without a
        proven directory, or in another directory,
        proves nothing about this one.
        """
        if box is None or not cls._identity_proven(identity):
            return False
        mutation_dirs = box.get("mutation_dirs") or {}
        if any(state == "landed"
               and mutation_dirs.get(key) == identity
               for key, state
               in box.get("mutations", {}).items()):
            return True
        return bool(box.get("landed")) \
            and identity in mutation_dirs.values()

    @classmethod
    def _box_landing_dir(cls, box):
        """The single directory a box's landings acted in.

        Derived from the landed per-mutation
        records and their recorded landing
        directories: exactly one proven directory
        across every landed record names the
        directory the box's mutations acted in.
        Landings split across directories, or no
        landed record at all, name nothing — a
        caller binding evidence to a directory
        from this derivation must stay inconclusive
        rather than pick one. A landing whose
        per-mutation record an interrupt preempted
        left only the widening aggregate and its
        directory (recorded in the same update),
        so the aggregate's single recorded
        directory counts the same way.
        """
        if box is None:
            return None
        mutation_dirs = box.get("mutation_dirs") or {}
        landed_dirs = {
            mutation_dirs.get(key)
            for key, state
            in box.get("mutations", {}).items()
            if state == "landed"
            and cls._identity_proven(
                mutation_dirs.get(key))}
        if len(landed_dirs) == 1:
            return next(iter(landed_dirs))
        if landed_dirs:
            return None
        if box.get("landed"):
            aggregate_dirs = {
                identity for identity
                in mutation_dirs.values()
                if cls._identity_proven(identity)}
            if len(aggregate_dirs) == 1:
                return next(iter(aggregate_dirs))
        return None

    @classmethod
    def _box_completion_seq(cls, box, identity):
        """Mutation sequence a box's fsync completion covers.

        The sequence stamped for ``identity`` when a sync
        of that directory completed (see _fsync_dir): the
        completion persisted every landing whose sequence
        it reaches and no landing after it. Zero when no
        completion for the directory is recorded.
        """
        if box is None or not cls._identity_proven(identity):
            return 0
        seqs = box.get("durable_mutation_seqs") or {}
        return seqs.get(identity, 0)

    @classmethod
    def _box_completion_covers_landings(cls, box, identity):
        """Whether a completion covers every recorded landing.

        True only when a sync of ``identity`` completed
        and its stamped sequence reaches the box's
        current mutation sequence — every landing
        recorded (or recovered, see the fallback's
        recovered-landing sequence) up to now. A bare
        ``durable`` bit from a sync that completed
        before a later landing covers nothing about
        that landing and never counts here.
        """
        if box is None or not box.get("durable"):
            return False
        return cls._box_completion_seq(box, identity) \
            >= box.get("mutation_seq", 0)

    @classmethod
    def _mutation_landed_in_dir(cls, box, op, path, identity):
        """Whether this mutation landed in one directory.

        The per-mutation record must read landed with
        its recorded landing directory equal to the
        proven ``identity``: a landing recorded in a
        directory the path has since left proves
        nothing about the directory replay follows,
        however its ranked state stands.
        """
        if box is None or not cls._identity_proven(identity):
            return False
        mutation_dirs = box.get("mutation_dirs") or {}
        return any(
            state == "landed"
            and mutation_dirs.get(key) == identity
            for key, state
            in box.get("mutations", {}).items()
            if key[0] == op and key[1] == path.name)

    @classmethod
    def _box_denial_completion_covers(cls, box):
        """Whether a box's completion covered a denial landing.

        A landed mutation in the synced directory whose
        landing sequence the completion reaches, or —
        for a landing whose per-mutation record an
        interrupt preempted, leaving its recorded
        sequence and directory with the widening
        aggregate — a completion reaching that
        landing's own sequence. A landed record
        carrying no sequence entry is never credited
        through the aggregate, and never vetoes a
        sequenced landing's proof either: it stays
        pending beside it. A sync that completed
        before the landing it is asked to cover
        persisted the pre-landing state and covers
        no denial.
        """
        if box is None or not box.get("durable"):
            return False
        identity = box.get("fsync_dir_identity")
        if not cls._identity_proven(identity):
            return False
        if "durable_mutation_seqs" not in box:
            # No completion stamp: the durable bit
            # stands without the sequence it covers.
            # _fsync_dir publishes bit and stamp in
            # one update, so a production box in this
            # state either predates sequencing or had
            # its stamp preempted — and a box carrying
            # landing sequences proves the latter
            # ordering is possible: a landing sequenced
            # after the sync (its aggregate recorded,
            # or its sequence stamped at recovery)
            # must never borrow the unstamped bit, so
            # sequenced boxes prove nothing here. Only
            # a box with no sequence evidence at all
            # keeps the legacy reading — every landing
            # recorded in it preceded its fsync,
            # classification preceding a mutation's
            # own fsync — so the landed record in the
            # synced directory is the coverage proof.
            if box.get("mutation_seq") \
                    or box.get("mutation_seqs") \
                    or box.get("recovered_landing_seq"):
                return False
            return cls._box_landed_in_dir(box, identity)
        covered_seq = cls._box_completion_seq(box, identity)
        if not covered_seq:
            return False
        mutation_dirs = box.get("mutation_dirs") or {}
        mutation_seqs = box.get("mutation_seqs") or {}
        mutations = box.get("mutations", {})
        if any(state == "landed"
               and mutation_dirs.get(key) == identity
               and key in mutation_seqs
               and mutation_seqs[key] <= covered_seq
               for key, state in mutations.items()):
            return True
        # Aggregate fallback: a landing whose
        # per-mutation record an interrupt preempted
        # left its sequence and directory recorded
        # (they land in the same update as the
        # aggregate) with the record replacement
        # still outstanding. The fallback credits
        # exactly that landing, attributed by its
        # own sequence and directory entries: a
        # sequence entry in this directory the
        # completion reaches, whose record is
        # missing or still weaker than landed — a
        # prior not_landed (or uncertain) record
        # for the same key is the earlier
        # attempt's fact the retry's sequence
        # publication superseded, never a veto.
        # The attribution is per landing, so
        # neither the box's whole sequence nor a
        # separate record vetoes it: a landed
        # record carrying no sequence entry is
        # explicitly unsequenced — no completion
        # can be shown to reach it — and it stays
        # pending beside the sequenced landing's
        # proof (see _record_denial_fsync_
        # completion), and a landing sequenced
        # past the completion likewise keeps its
        # own pending classification instead of
        # discarding the proof for the landing
        # the completion does reach.
        if not box.get("landed"):
            return False
        return any(
            mutation_dirs.get(key) == identity
            and seq <= covered_seq
            and mutations.get(key) != "landed"
            for key, seq in mutation_seqs.items())

    @classmethod
    def _mutation_proven_not_landed(cls, box, op, path):
        """Whether the box proves this mutation did not land.

        True only when the box carries a classification
        record for this operation against this target and
        every such record is ``"not_landed"``: a missing
        record (an interrupt preempted the classification)
        or a landed/uncertain record for the same target
        proves nothing dismissible. Records are matched
        on operation and target, not on the attempt
        component of the key, so the lookup cannot miss
        the record over an attempt-binding difference
        between the mutation layer and its caller; the
        all-records condition keeps that widening safe —
        any stronger fact for the target blocks
        dismissal.
        """
        if box is None:
            return False
        records = [state for (rec_op, rec_name, _attempt), state
                   in box.get("mutations", {}).items()
                   if rec_op == op and rec_name == path.name]
        return bool(records) \
            and all(state == "not_landed" for state in records)

    @classmethod
    def _mutation_recorded_state(cls, box, op, path):
        """Strongest classification recorded for one mutation.

        The per-mutation record for this operation against
        this target, or None when the box carries none —
        the classification was preempted, or the mutation
        was never classified. Records never downgrade, so
        the strongest recorded state is the mutation's
        recorded classification.
        """
        if box is None:
            return None
        rank = {"not_landed": 0, "uncertain": 1, "landed": 2}
        records = [state for (rec_op, rec_name, _attempt), state
                   in box.get("mutations", {}).items()
                   if rec_op == op and rec_name == path.name]
        if not records:
            return None
        return max(records, key=rank.__getitem__)

    @classmethod
    def _box_landed(cls, box):
        """Whether any mutation in the box landed.

        The widening aggregate or any per-mutation landed
        record: an interrupt between the two recordings
        leaves one without the other, and either alone
        proves a landing the consumer must not lose.
        """
        if box is None:
            return False
        return bool(box.get("landed")) or any(
            state == "landed"
            for state in box.get("mutations", {}).values())

    @classmethod
    def _box_uncertain(cls, box):
        """Whether any mutation in the box is uncertain.

        The widening aggregate or any per-mutation
        uncertain record, for the same reason as
        _box_landed.
        """
        if box is None:
            return False
        return bool(box.get("uncertain")) or any(
            state == "uncertain"
            for state in box.get("mutations", {}).values())

    @classmethod
    def _bound_dest_identity(cls, path):
        """Destination identity bound to its directory identity.

        Returns ``(dir_identity, dest_identity)`` sampled
        together inside a pinned directory: the destination
        identity describes the pinned directory's record,
        and the directory identity names which directory
        that was. Path-sampled identities cannot support
        landing re-derivation across a directory
        replacement — the replacement's destination carries
        a different identity whether or not any rename
        landed — so re-derivation compares bound samples
        and proves nothing when the directory changed
        between them. A pin failure proves nothing either:
        both identities come back unproven/unknown.
        """
        pin = None
        pins_before = None
        try:
            pins_before = cls._pin_stack_snapshot()
            try:
                pin = cls._pin_dir(path.parent)
            except BaseException:
                return (("unknown",
                         os.path.realpath(str(path.parent))),
                        "unknown")
            return (cls._dir_identity(pin["fd"], path.parent),
                    cls._dest_identity_in_dir(
                        pin["fd"], path.name))
        finally:
            if pins_before is not None:
                cls._release_pin_bounded(pin, pins_before)

    @classmethod
    def _write_landed_by_identity_bound(cls, before, path):
        """Re-derive a rename's landing from bound identities.

        ``before`` is a _bound_dest_identity sample taken
        before the write. The landing is proven only when
        both samples name the same proven directory — and,
        when the active decision stamped its record
        directory, that directory — so a replacement (or a
        flip away and back) between the samples can never
        mint a landing from the replacement's destination
        identity. Directory disagreement proves nothing:
        returns None, and the caller treats the landing as
        uncertain. Destination comparison then follows
        the destination-identity comparison exactly.
        """
        after_dir, after = cls._bound_dest_identity(path)
        before_dir, before_dest = before
        if not cls._identity_proven(before_dir) \
                or not cls._identity_proven(after_dir) \
                or before_dir != after_dir:
            return None
        sink = cls._active_ambiguity_sink()
        if sink is not None:
            stamped = sink.get("record_dir_identity")
            if cls._identity_proven(stamped) \
                    and after_dir != stamped:
                return None
        if before_dest == "unknown" or after == "unknown":
            return None
        if after is None:
            return False if before_dest is None else None
        return after != before_dest

    @classmethod
    def _decision_dest_identity(cls, path, sink):
        """Destination identity for a decision's re-derivation.

        Sampled bound to its directory: when the decision
        stamped its record directory, a sample from any
        other directory (a replacement the path now names)
        proves nothing about the pinned directory's record
        and reads "unknown", exactly like a failed stat.
        An unproven sampled directory proves nothing
        either. With no proven stamp the bound sample
        stands on its own — the directory the path names
        now, sampled inside its pin — and the identity
        folds still gate every durability claim built on
        it.
        """
        dir_identity, dest = cls._bound_dest_identity(path)
        if not cls._identity_proven(dir_identity):
            return "unknown"
        if sink is not None:
            stamped = sink.get("record_dir_identity")
            if cls._identity_proven(stamped) \
                    and dir_identity != stamped:
                return "unknown"
        return dest

    @classmethod
    def _snapshot_grant_proofs(cls, sink):
        """Snapshot the grant proofs a mutation may revoke.

        An uncertain mutation revokes the proofs built
        before it (see _record_uncertain_mutation). When
        destination-state re-derivation then proves that
        same mutation landed (as a grant avenue) or did
        not land, the revocation it caused is undone
        from this snapshot: the proofs described a
        visible state the mutation provably did not
        disturb beyond its own proven landing. A
        revocation recorded by an earlier mutation is
        never undone — the snapshot carries it.
        """
        if sink is None:
            return None
        return {
            "grant_avenues": set(sink.get("grant_avenues", set())),
            "grant_avenue_identities": dict(
                sink.get("grant_avenue_identities") or {}),
            "grant_overwrite_verified": bool(
                sink.get("grant_overwrite_verified")),
            "grant_mutation_uncertain": bool(
                sink.get("grant_mutation_uncertain")),
            "grant_avenues_complete_seq": sink.get(
                "grant_avenues_complete_seq", 0),
            "grant_verified_box": sink.get(
                "grant_verified_box") or {},
        }

    @classmethod
    def _restore_grant_proofs(cls, sink, snapshot, avenue=None,
                              dir_identity=None):
        """Undo one mutation's revocation from its snapshot.

        A re-derived avenue landing is restored with the
        directory identity its bound re-derivation proved:
        an avenue counts toward the overwrite only for the
        directory it landed in (see _grant_avenues_proof).
        """
        if sink is None or snapshot is None:
            return
        avenues = set(snapshot["grant_avenues"])
        identities = dict(
            snapshot.get("grant_avenue_identities") or {})
        if avenue is not None:
            avenues.add(avenue)
            if cls._identity_proven(dir_identity):
                seq = sink.get("grant_event_seq", 0) + 1
                sink["grant_event_seq"] = seq
                identities[avenue] = (dir_identity, seq)
        complete_seq = snapshot.get(
            "grant_avenues_complete_seq", 0)
        if avenue is not None \
                and cls._GRANT_AVENUES <= avenues \
                and not complete_seq:
            # This mutation's proven landing completed
            # the avenue set: stamp the ordering now,
            # at the re-derivation that proved it.
            complete_seq = sink.get("grant_event_seq", 0) + 1
            sink["grant_event_seq"] = complete_seq
        sink.update({
            "grant_avenues": avenues,
            "grant_avenue_identities": identities,
            "grant_overwrite_verified":
                snapshot["grant_overwrite_verified"],
            "grant_mutation_uncertain":
                snapshot["grant_mutation_uncertain"],
            "grant_avenues_complete_seq": complete_seq,
            "grant_verified_box": snapshot.get(
                "grant_verified_box") or {},
        })

    @classmethod
    def _grant_avenues_proof(cls, sink):
        """``(complete, complete_seq)`` for the avenue overwrite.

        An avenue landing proves an overwrite only for the
        directory it landed in: every avenue must carry a
        recorded landing identity equal to the decision's
        stamped record-directory identity, and the
        completion sequence is the latest of those
        landings, so a fsync can be proven to have run
        over the complete set only when its own completion
        stamp reaches it. Avenue landings split across a
        directory replacement — some in the pinned
        directory, some in its replacement — complete
        nothing for either directory, however the path
        later flips back. A sink carrying no landing
        identities was constructed outside the recording
        paths (every production avenue recording binds
        its identity); its recorded avenue set is trusted
        only while the stamped identity itself is proven,
        the same posture as the recorded denial flags.
        """
        if sink is None:
            return False, 0
        stamped = sink.get("record_dir_identity")
        if not cls._identity_proven(stamped):
            return False, 0
        identities = sink.get("grant_avenue_identities")
        if identities:
            seqs = []
            for avenue in cls._GRANT_AVENUES:
                entry = identities.get(avenue)
                if entry is None or entry[0] != stamped:
                    return False, 0
                seqs.append(entry[1])
            return True, max(seqs)
        complete = bool(sink.get("grant_overwrite_landed")) \
            or cls._GRANT_AVENUES <= sink.get(
                "grant_avenues", set())
        if not complete:
            return False, 0
        seq = sink.get("grant_avenues_complete_seq", 0) \
            or sink.get("grant_event_seq", 0)
        return True, seq

    @classmethod
    def _grant_overwrite_landed(cls, sink):
        """Whether every grant avenue landed since the denial.

        Derived from the identity-bound avenue landings
        themselves (see _grant_avenues_proof), not only
        from the recorded flag: the avenue is added and
        the flag set in separate statements, and an
        interrupt between them must not lose a completed
        avenue set the landings already prove — and an
        avenue set split across a directory replacement
        must never complete for the pinned directory.
        """
        return cls._grant_avenues_proof(sink)[0]

    @classmethod
    def _record_denial_fsync_completion(cls, sink, box):
        """Record a completed denial fsync in shared state.

        Called from _fsync_dir at the fsync itself, on
        every completing attempt and once more before an
        interrupt propagates when the box proves a
        completion its recording was preempted from. The
        proof is recorded only when this fsync covered
        denial: a denial mutation landed in this box
        (the fsync is that mutation's own, running
        synchronously after its landing, so the state
        it persisted denies), or the caller verified
        visible denial before this fsync and flagged
        the box ``denial_confirmed_visible`` (the
        confirming fsyncs). A fsync covering neither —
        a grant fsync, or a confirming fsync over a
        state no denial mutation landed in — proves
        nothing about denial and records nothing: the
        fallback classification by re-read governs it.

        The recording is one update: denial durable,
        the covered mutations and generation, and the
        grant proofs the persisted denial supersedes
        swap in together, so no interrupt point exists
        between "fsync completed" and "proof recorded"
        inside the recording itself. A later grant
        fsync completing over a verified trio
        supersedes this proof (see _denial_fsync_proven);
        a grant rewrite merely landing visibly does
        not — replay follows this fsync until a grant
        fsync completes.
        """
        if sink is None or box is None:
            return
        # Explicit completion evidence: when the
        # caller armed a recorder token in the sink,
        # stamping it is this recording's final
        # action on every path — inside the proof
        # update below, or immediately before a
        # no-op return — so a caller whose recorder
        # call was interrupted at its return can tell
        # a landed recording (token present) from a
        # preempted one (token absent) without
        # comparing covered-list identity against a
        # possibly stale snapshot. The token is read
        # by direct indexing so an interrupted sink
        # sample cannot strand the evidence.
        try:
            recorder_token = sink[
                "denial_fsync_recorder_token_pending"]
        except (KeyError, TypeError):
            recorder_token = None

        def _stamp_recorder_token():
            if recorder_token is not None:
                sink["denial_fsync_recorder_token"] = \
                    recorder_token

        if sink.get("grant_fsync_box") is box:
            _stamp_recorder_token()
            return
        if not cls._box_dir_matches(sink, box):
            # This fsync synced some other directory (or
            # its directory identity is unproven): it
            # persisted nothing about the record
            # directory, so it records no denial proof.
            _stamp_recorder_token()
            return
        # Covered means landed in the directory this
        # fsync synced: a mutation that landed in a
        # directory the path has since left persisted
        # nothing here, however its record stands, so
        # it is never counted as denial this sync
        # made durable in the synced directory.
        synced_identity = box.get("fsync_dir_identity")
        mutation_dirs = box.get("mutation_dirs") or {}
        # Covered also means sequenced no later than
        # this completion: a landing recorded after
        # the sync completed (a same-thread rename
        # landing between the fsync and this
        # recording, whose own sync then failed)
        # persisted nothing in this sync, however its
        # per-mutation record stands, so it never
        # counts as denial this sync made durable.
        # A box with no sequence evidence at all
        # keeps the legacy reading — every landing
        # recorded in it preceded its fsync — exactly
        # as in _box_denial_completion_covers.
        mutation_seqs = box.get("mutation_seqs") or {}
        covered_seq = cls._box_completion_seq(
            box, synced_identity)
        # A landed record with no sequence entry in
        # a sequenced box proves no coverage: its
        # landing sequence is unrecorded, so no
        # completion can be shown to reach it (the
        # aggregate branch below covers the
        # preempted-record case only when the
        # completion reaches the box's whole
        # sequence). Only a box with no sequence
        # evidence at all keeps the legacy reading.
        legacy_unsequenced = \
            "durable_mutation_seqs" not in box \
            and not box.get("mutation_seq") \
            and not mutation_seqs \
            and not box.get("recovered_landing_seq")
        covered = sorted(
            f"{op}:{name}"
            for (op, name, _attempt), state
            in box.get("mutations", {}).items()
            if state == "landed"
            and mutation_dirs.get((op, name, _attempt))
            == synced_identity
            and (legacy_unsequenced
                 or ((op, name, _attempt) in mutation_seqs
                     and mutation_seqs[
                         (op, name, _attempt)]
                     <= covered_seq)))
        if not covered and cls._box_denial_completion_covers(
                box):
            # A landing whose per-mutation record an
            # interrupt preempted left only the widening
            # aggregate and its directory in the box;
            # this fsync ran after that landing (the
            # aggregate's sequence is stamped into the
            # box before the mutation's own fsync), so
            # the completion covers it exactly like a
            # per-mutation record.
            covered = ["aggregate"]
        if not covered and not box.get(
                "denial_confirmed_visible"):
            _stamp_recorder_token()
            return
        # This completion resolves only the landings
        # its sequence reaches. A landing in the
        # synced directory sequenced past the
        # completion — or recorded landed with no
        # sequence entry in a sequenced box, so no
        # completion can be shown to reach it — and
        # ambiguity recorded for this directory
        # reaching past the completion keep the
        # classification pending beside the proof
        # recorded below: publishing an older
        # completion must never close a newer
        # landing's classification, however the
        # recording itself is interrupted. The
        # pending value rides in the same update as
        # the proof, so no interrupt point exists
        # between "proof recorded" and "pending
        # preserved".
        classification_pending = False
        for key, state in box.get("mutations", {}).items():
            if state not in ("landed", "uncertain") \
                    or mutation_dirs.get(key) \
                    != synced_identity:
                continue
            if key not in mutation_seqs:
                if not legacy_unsequenced \
                        and state == "landed":
                    classification_pending = True
            elif mutation_seqs[key] > covered_seq:
                classification_pending = True
        if box.get("mutation_seq", 0) > covered_seq and (
                box.get("unknown")
                or synced_identity in (
                    sink.get("denial_unknown_dirs")
                    or set())
                or (box.get("landed")
                    and synced_identity
                    in mutation_dirs.values())):
            classification_pending = True
        # Unbounded ambiguity — an interrupted
        # attempt whose sequence reach could not
        # even be sampled — stands against every
        # completion stamped before it arose,
        # however the current sequence compares
        # to the covered one: the sequence
        # equality that would settle bounded
        # ambiguity proves nothing about a reach
        # that was never sampled. The marker is
        # event-stamped past the completions it
        # stands against (see _fsync_dir), and a
        # completion whose attempt started after
        # the marker arose settles it, because
        # that fsync persisted the directory
        # state the ambiguous attempt may have
        # left behind.
        unbounded_event = (
            box.get("ambiguous_unbounded_events")
            or {}).get(synced_identity)
        if unbounded_event is not None \
                and unbounded_event > (
                    box.get("durable_attempt_events")
                    or {}).get(synced_identity, 0):
            classification_pending = True
        # Ambiguity the minimal publication retained
        # for this directory keeps the classification
        # pending beside this proof even when the
        # marker evidence above is absent (r52-2):
        # the marker recording itself can be
        # preempted — at noting time and again at
        # the publication's re-stamp — leaving the
        # retained unknown flags as the only record
        # that unbounded ambiguity stands past this
        # completion. The publication clears those
        # flags exactly when its completion settles
        # the ambiguity, so a retained unknown here
        # always postdates this proof's coverage;
        # recording pending=False over it would
        # split the ambiguity readers (pending
        # resolved, unknown standing) and destroy
        # the pending evidence the publication
        # stamped before this recording ran.
        if synced_identity in (
                box.get("unknown_identities") or set()):
            classification_pending = True
        boxes = sink.setdefault("denial_fsync_boxes", [])
        if all(existing is not box for existing in boxes):
            boxes.append(box)
        proof_update = {
            "denial_landed": True,
            "denial_fsync_completed": True,
            "denial_fsync_generation": sink.get(
                "generation"),
            "denial_fsync_covered": covered
            or ["confirmed_visible"],
            "denial_fsync_box": box,
            # Bind the recorded proof to the directory
            # this fsync synced (the pinned identity the
            # gate above just matched): the recorded
            # flags prove denial only while they still
            # describe that directory (see
            # _denial_fsync_proven).
            "denial_fsync_dir_identity": box.get(
                "fsync_dir_identity"),
            "denial_durable": True,
            "denial_classification_pending":
                classification_pending,
            "grant_overwrite_verified": False,
            "grant_avenues": set(),
            "grant_avenue_identities": {},
            "grant_overwrite_landed": False,
            "grant_fsync_completed": False,
            "grant_fsync_box": {},
            "grant_fsync_dir_identity": None,
            "grant_avenues_complete_seq": 0,
            "grant_verified_box": {},
        }
        if recorder_token is not None:
            # The completion evidence rides in the
            # same update as the proof: no interrupt
            # point exists between "proof recorded"
            # and "recording complete".
            proof_update["denial_fsync_recorder_token"] = \
                recorder_token
        sink.update(proof_update)

    @classmethod
    def _box_dir_matches(cls, sink, box):
        """Whether the box's fsync synced the record directory.

        Every fsync box is stamped at its fsync with the
        identity of the directory it synced (see
        _fsync_dir), and the decision's outcome carries
        the record directory's identity (see
        _stamp_record_dir_identity). A box proves a
        completion for this decision only when the two
        proven identities match: a same-thread fsync of
        an unrelated directory — its box shared into the
        outcome by the denial-side sharing in _fsync_dir
        — must never supersede a durable denial or mint
        one, because it persisted some other directory's
        state. An unknown identity on either side proves
        nothing and matches nothing, failing closed
        exactly like the ambiguity keying.
        """
        if sink is None or box is None:
            return False
        expected = sink.get("record_dir_identity")
        if expected is None or expected[0] == "unknown":
            return False
        return box.get("fsync_dir_identity") == expected

    @classmethod
    def _identity_proven(cls, identity):
        """Whether a directory identity is proven.

        Identities are (st_dev, st_ino) pairs; the
        ("unknown", path) form records that sampling
        failed and proves nothing — it matches no
        directory, including itself.
        """
        return identity is not None \
            and identity[0] != "unknown"

    def _current_record_dir_identity(self):
        """Identity of the directory now at the record path.

        Sampled fresh from the path, so a directory
        replaced since the decision pinned its
        identity samples as the replacement, never as
        the pinned directory.
        """
        parent = self._state_path.parent
        try:
            stat = os.stat(parent)
            return (stat.st_dev, stat.st_ino)
        except BaseException:
            return ("unknown",
                    os.path.realpath(str(parent)))

    def _stamp_record_dir_identity(self, outcome_box):
        """Record the record directory's identity in shared state.

        Fsync completion proofs are directory-scoped
        (see _box_dir_matches): the outcome carries the
        identity every proof box must match, sampled
        from the state directory itself. Stamped once
        per decision — a directory replaced mid-decision
        leaves earlier boxes mismatched and unproven,
        failing closed — and re-stamped only while the
        recorded identity is still unknown, so a
        transient stat failure does not pin the
        decision to an unprovable identity.
        """
        if outcome_box is None:
            return
        existing = outcome_box.get("record_dir_identity")
        if existing is not None and existing[0] != "unknown":
            return
        parent = self._state_path.parent
        # A restamp derives from evidence already
        # bound to this decision before it samples
        # the path fresh: the seal attempt's bound
        # directory, the mutation binding, and the
        # identity the deciding load inspected all
        # name the directory this decision's evidence
        # describes. Sampling the path first would
        # adopt a replacement that took the path
        # after inspection as the decision's
        # directory, letting its records classify
        # this decision's seal and proofs. Only with
        # no bound evidence at all does the stamp
        # sample the path.
        bound = None
        seal_identity = outcome_box.get("seal_dir_identity")
        if type(self)._identity_proven(seal_identity):
            bound = seal_identity
        if bound is None:
            expected = type(self)._expected_dir_identity()
            if type(self)._identity_proven(expected):
                bound = expected
        if bound is None and type(self)._identity_proven(
                self._inspected_dir_identity):
            bound = self._inspected_dir_identity
        if bound is None:
            rename_box = outcome_box.get("seal_rename_box")
            if rename_box is not None:
                # The seal rename's recorded landing
                # directory is bound evidence even
                # when its fsync failed before
                # stamping an identity: an attempt
                # that could bind no identity at
                # entry still acted in the directory
                # its rename landed in, and a fresh
                # path sample must never adopt a
                # replacement over that record.
                bound = type(self)._box_landing_dir(
                    rename_box)
            if bound is None and rename_box is not None \
                    and type(self)._identity_proven(
                        rename_box.get("fsync_dir_identity")):
                bound = rename_box["fsync_dir_identity"]
        outcome_box["record_dir_identity"] = \
            bound if bound is not None else \
            self._current_record_dir_identity()
        outcome_box["record_dir_path"] = os.path.realpath(
            str(parent))

    @classmethod
    def _box_covered_denial(cls, box):
        """Whether the box carries a landed denial mutation.

        A landed classification counts, per-mutation or
        through the widening aggregate an interrupt
        between the two recordings can leave standing
        alone: the aggregate is set only by a landed
        recording, never by an uncertain one (see
        _record_uncertain_mutation), so an
        uncertain-only box — a mutation whose landing
        was never proven either way — covers no denial
        a fsync could be proven to have persisted.
        The landing must be in the directory the box's
        fsync synced: a denial mutation that landed in
        a replaced directory covers no denial in the
        synced one. An unproven synced identity keeps
        the widening reading, failing closed.
        """
        identity = (box or {}).get("fsync_dir_identity")
        if cls._identity_proven(identity):
            return cls._box_landed_in_dir(box, identity)
        return cls._box_landed(box)

    @classmethod
    def _grant_fsync_proven(cls, sink):
        """The fsync box proving a grant fsync completed, or None.

        A grant fsync's completion proof must exist in
        shared state before any recording of it can be
        preempted, exactly like the denial proof: the
        recorded grant completion and the shared grant
        fsync box (shared before its fsync runs, its
        ``durable`` set on the fsync's own line) prove
        it directly. The fallback's confirming fsync
        runs denial-side, so its box is never the grant
        box; its grant classification is instead
        witnessed in shared state before the grant
        recording runs — a re-read verifying the trio
        records the very box it classified
        (``grant_verified_box``), and complete grant
        avenues are ordered against the fsync by the
        grant-event sequence stamped into the box at
        completion, so avenues landing only after the
        fsync can never borrow its completion. Either
        witness proves the fsync persisted the grant
        trio: the box covered no landed denial
        mutation (a denial landing in the box is what
        the fsync persisted instead), it is not a
        confirming fsync over verified visible denial,
        and no denial landing or uncertain mutation
        has since revoked the witness (each clears it
        in the same update that revokes the proofs).
        An uncertain grant mutation blocks every
        witness until a fresh re-read rebuilds it.
        """
        if sink is None:
            return None
        if sink.get("grant_mutation_uncertain"):
            return None
        grant_box = sink.get("grant_fsync_box") or {}
        if sink.get("grant_fsync_completed"):
            # The recorded completion counts only for
            # the directory its fsync synced: the
            # identity bound at recording time (or,
            # for a recording that predates the
            # binding, the shared box's stamp) must
            # match the pinned identity. A completion
            # recorded for a replaced directory proves
            # no grant here and falls through to the
            # box witnesses below, which apply the
            # same match.
            recorded = sink.get("grant_fsync_dir_identity")
            if recorded is not None:
                if cls._identity_proven(recorded) \
                        and recorded == sink.get(
                            "record_dir_identity") \
                        and grant_box.get(
                            "fsync_dir_identity") == recorded:
                    return grant_box
            elif cls._box_dir_matches(sink, grant_box):
                return grant_box
        if grant_box.get("durable") \
                and cls._box_dir_matches(sink, grant_box):
            return grant_box
        boxes = list(sink.get("denial_fsync_boxes") or [])
        latest = sink.get("denial_fsync_box") or {}
        if latest and all(existing is not latest
                          for existing in boxes):
            boxes.append(latest)
        verified_box = sink.get("grant_verified_box") or {}
        if verified_box and sink.get(
                "grant_overwrite_verified"):
            for box in boxes:
                if box is verified_box \
                        and box.get("durable") \
                        and cls._box_dir_matches(sink, box) \
                        and not cls._box_covered_denial(box) \
                        and not box.get(
                            "denial_confirmed_visible"):
                    return box
        _avenues_complete, complete_seq = \
            cls._grant_avenues_proof(sink)
        if complete_seq and _avenues_complete:
            for box in boxes:
                if box.get("durable") \
                        and cls._box_dir_matches(sink, box) \
                        and not cls._box_covered_denial(box) \
                        and not box.get(
                            "denial_confirmed_visible") \
                        and box.get(
                            "grant_event_seq_at_completion",
                            -1) >= complete_seq:
                    return box
        return None

    @classmethod
    def _denial_fsync_proven(cls, sink):
        """Whether shared state proves a denial fsync completed.

        True when a denial fsync completed over landed
        denial (see _record_denial_fsync_completion)
        and no grant fsync has since completed over a
        verified trio to supersede it. The proof is
        consulted independently of any helper return
        or caller merge: the recorded fields, and —
        when an interrupt preempted even the recording
        — the shared denial fsync box itself, whose
        ``durable`` was set on the fsync's own line.
        A completed grant fsync supersedes: its box
        is shared into the outcome before it runs and
        cleared by every denial landing, so a durable
        grant box (or the recorded grant completion,
        likewise cleared by denial landings and by
        the denial recording itself) proves the grant
        fsync completed after the last denial landing
        this proof could cover.
        """
        if sink is None:
            return False
        if cls._grant_fsync_proven(sink) is not None:
            return False
        boxes = list(sink.get("denial_fsync_boxes") or [])
        latest = sink.get("denial_fsync_box") or {}
        if latest and all(existing is not latest
                          for existing in boxes):
            boxes.append(latest)
        if sink.get("denial_durable") or (
                sink.get("denial_fsync_completed")
                and sink.get("denial_fsync_covered")):
            # The recorded flags count only for the
            # directory the recording fsync synced:
            # the identity bound at recording time
            # must still match the pinned identity.
            # Every production recording binds that
            # identity (see
            # _record_denial_fsync_completion and the
            # gated denial_durable recordings), so a
            # sink whose flags carry no bound identity
            # was constructed outside the recording
            # paths; it is trusted only while the
            # pinned identity itself is proven, and
            # the grant-supersession check above has
            # already run.
            recorded = sink.get("denial_fsync_dir_identity")
            if recorded is not None:
                return cls._identity_proven(recorded) \
                    and recorded == sink.get(
                        "record_dir_identity") \
                    and cls._identity_proven(
                        sink.get("record_dir_identity"))
            return cls._identity_proven(
                sink.get("record_dir_identity"))
        return any(
            box.get("durable")
            and cls._box_dir_matches(sink, box) and (
                cls._box_denial_completion_covers(box)
                or box.get("denial_confirmed_visible"))
            for box in boxes)

    @classmethod
    def _record_grant_fsync_completion(cls, sink, box=None):
        """Record a completed grant fsync in shared state.

        Symmetric to _record_denial_fsync_completion: a
        fsync that completed over the grant trio — a
        verified trio, or complete grant avenues with no
        denial mutation landed since — persisted the
        grant, so every denial completion proof it
        supersedes is cleared in the same update: the
        recorded fields and every retained denial fsync
        box. Clearing only ``denial_durable`` would
        leave the older denial proof standing for
        _denial_fsync_proven to resurrect at the commit
        guard, refusing a commit over the grant the
        fsync just persisted. The grant box is shared
        before the fsync runs wherever the fsync site
        owns one, so ``grant_fsync_box`` durable alone
        already supersedes in _denial_fsync_proven; this
        recording makes the supersession explicit and
        durable against a later denial landing clearing
        the grant proofs (the cleared denial boxes
        cannot resurrect: replay follows this grant
        fsync until a new denial fsync completes).
        """
        if sink is None:
            return
        if box is None:
            # A boxless recording still needs its fsync
            # box: the shared grant box carries the
            # stamp of the directory the fsync synced,
            # and the recording is refused without a
            # box whose stamp matches the pinned
            # identity — completion is never recorded
            # directory-blind.
            box = sink.get("grant_fsync_box") or {}
        if not cls._box_dir_matches(sink, box):
            # The box's fsync synced some other
            # directory (or no proven directory): it
            # persisted no grant trio here and
            # supersedes no denial proof.
            return
        sink.update({
            "grant_fsync_completed": True,
            "grant_fsync_box": box,
            "grant_fsync_dir_identity": box.get(
                "fsync_dir_identity"),
            "grant_verified_box": box,
            "denial_durable": False,
            "denial_fsync_completed": False,
            "denial_fsync_covered": [],
            "denial_fsync_box": {},
            "denial_fsync_boxes": [],
            "denial_fsync_dir_identity": None,
            "denial_classification_pending": False,
        })

    @classmethod
    def _active_ambiguity_sink(cls):
        return getattr(cls._ambiguity_sink_local, "box", None)

    # The avenues a grant overwrite must land to supersede
    # a denial mutation: every record a claim reads must
    # carry the attempt's grant-side value — init, state,
    # and sealed commit rewritten, quarantine marker
    # absent. A denial avenue left standing (for example a
    # marker whose unlink was rejected) keeps the visible
    # state denying, so partial grant landings never count
    # as an overwrite.
    _GRANT_AVENUES = frozenset(
        ("init", "state", "commit", "marker_absent"))

    @classmethod
    def _record_landed_mutation(cls, avenue=None,
                                dir_identity=None):
        """Record a landed mutation into the reset decision's box.

        Denial-side landings set ``denial_landed`` and clear
        both grant-overwrite proofs in the active ambiguity
        sink (the decision's outcome box). Grant-side
        landings record their avenue together with the
        identity of the directory the landing acted in
        (``dir_identity``, sampled from the mutation's pin
        by the caller): when every avenue has landed in
        the decision's stamped directory since the last
        denial landing, the grant side has visibly
        overwritten the denial there —
        ``grant_overwrite_landed`` — so a directory fsync
        completing after that point persists the grant
        trio, not the superseded denial. A landing in a
        replacement directory completes nothing for the
        pinned directory, however the path later flips
        back. A re-read verifying the sealed trio visible
        (``grant_overwrite_verified``) remains the stronger
        proof and is recorded separately where re-reads
        run; the landed-avenue proof covers the case where
        the trio landed but verification reads fail, which
        a re-read alone cannot settle. Outside a reset
        decision (no sink, or no side set) this is a
        no-op.
        """
        sink = cls._active_ambiguity_sink()
        if sink is None:
            return
        side = getattr(cls._mutation_side_local, "side", None)
        if side == "denial":
            # One update swaps in the invalidated proof
            # state: an interrupt delivered between
            # separate assignments could otherwise leave
            # denial_landed set beside grant proofs the
            # landing already superseded, and a later
            # classification would read the stale proofs.
            sink.update({
                "denial_landed": True,
                "grant_overwrite_verified": False,
                "grant_avenues": set(),
                "grant_avenue_identities": {},
                "grant_overwrite_landed": False,
                "grant_fsync_completed": False,
                "grant_fsync_box": {},
                "grant_avenues_complete_seq": 0,
                "grant_verified_box": {},
            })
        elif side == "grant" and avenue is not None:
            avenues = sink.setdefault("grant_avenues", set())
            avenues.add(avenue)
            # Order the landing against fsync
            # completions: the sequence increments on
            # every avenue landing, and the completion
            # stamp records the sequence at which the
            # identity-bound set became complete, so a
            # fsync can be proven to have run over the
            # complete set only when its own completion
            # stamp (see _fsync_dir) reaches it.
            seq = sink.get("grant_event_seq", 0) + 1
            sink["grant_event_seq"] = seq
            if cls._identity_proven(dir_identity):
                sink.setdefault(
                    "grant_avenue_identities", {})[avenue] = (
                        dir_identity, seq)
            complete, complete_seq = cls._grant_avenues_proof(
                sink)
            if complete:
                sink["grant_overwrite_landed"] = True
                if not sink.get(
                        "grant_avenues_complete_seq"):
                    sink["grant_avenues_complete_seq"] = \
                        complete_seq

    @classmethod
    def _record_uncertain_mutation(cls, key=None):
        """Record a mutation whose landing is unproven either way.

        A denial-side mutation attempted under interrupt or
        storage error, with neither positive landing proof
        nor proof it did not land, may have taken effect:
        replay can deny on it once a fsync completes. It
        therefore invalidates every earlier grant proof
        exactly like a proven denial landing — the proofs
        described a visible state this mutation may have
        replaced — and counts as a denial landing for
        classification until a re-read verifies the grant
        trio again. Only a mutation proven not landed (a
        clean failure with the destination proven unchanged)
        leaves grant proof intact.

        Grant-side uncertainty is symmetric: an unproven
        grant mutation may have changed the visible state
        while an earlier durable denial still governs
        replay, so it likewise invalidates every grant
        proof built before it — avenues, verified
        overwrite, and any completed-fsync record — and
        sets ``grant_mutation_uncertain``, which blocks
        every classification shortcut (landing-proof,
        seal-standing, fsync-completion recovery) until
        fresh evidence — a re-read verifying the sealed
        trio visible — rebuilds the proof. An unproven
        grant mutation never completes a proof; it
        revokes the ones standing.

        The invalidation is interrupt-atomic: the first
        effect on shared state is a single ``update``
        swapping in the invalidated proof state, so no
        interrupt point exists between "mutation
        uncertain" and "proofs invalid" inside the
        recording itself — an interrupt delivered at any
        later statement finds the proofs already gone,
        and one delivered at the update itself is
        covered by the callers' re-derivation (the
        fail-closed fallback re-derives uncertainty from
        its own mutation attempts and from marker
        visibility, independently of this record). The
        durability box is marked on every call, sink or
        no sink: box-folding callers (rollback, the
        fallback) must see the uncertainty even when no
        decision outcome is installed as the sink. When
        the caller names the mutation (``key``, see
        _mutation_key), the uncertainty is also recorded
        against that mutation alone, so a later proven
        non-landing of a different mutation in the same
        box can never dismiss this one.
        """
        side = getattr(cls._mutation_side_local, "side", None)
        sink = cls._active_ambiguity_sink()
        durability_box = cls._active_durability_box()
        if side == "denial":
            if sink is not None:
                sink.update({
                    "denial_landed": True,
                    "grant_overwrite_verified": False,
                    "grant_avenues": set(),
                    "grant_avenue_identities": {},
                    "grant_overwrite_landed": False,
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "grant_avenues_complete_seq": 0,
                    "grant_verified_box": {},
                })
            if durability_box is not None:
                # The box records uncertainty only,
                # never a landing: an uncertain mutation
                # may have landed, but no proof may
                # promote it to one — a fsync over an
                # uncertain-only box proves no durable
                # denial (see _box_covered_denial), and
                # consumers re-derive the landing from
                # the destination state instead.
                durability_box.update({"uncertain": True})
                cls._record_mutation_classification(
                    durability_box, key, "uncertain")
        elif side == "grant":
            if sink is not None:
                sink.update({
                    "grant_overwrite_verified": False,
                    "grant_avenues": set(),
                    "grant_avenue_identities": {},
                    "grant_overwrite_landed": False,
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "grant_mutation_uncertain": True,
                    "grant_avenues_complete_seq": 0,
                    "grant_verified_box": {},
                })
            if durability_box is not None:
                durability_box.update({"uncertain": True})
                cls._record_mutation_classification(
                    durability_box, key, "uncertain")
        elif durability_box is not None:
            durability_box.update({"uncertain": True})
            cls._record_mutation_classification(
                durability_box, key, "uncertain")

    @classmethod
    def _grant_avenue_of(cls, payload_dict):
        """Grant avenue a record write lands, from its payload.

        Only grant-side record values count: the sealed
        commit (an unsealed commit write denies), a
        non-quarantined state record, and the init marker.
        The marker-absent avenue is landed by unlinking
        the quarantine marker, never by a write. A write
        counts only when it carries the decision
        attempt's generation and nonce: an avenue is
        recorded solely on positive landing proof (the
        rename's return, or inode-plus-content proof
        after an interrupt), and a record bound to a
        different generation or attempt — a stale trio
        rewrite, a pre-decision write — must never
        complete the avenue set falsely. Incomplete
        avenues are unproven, never an overwrite.
        """
        sink = cls._active_ambiguity_sink()
        if sink is not None and "generation" in sink:
            if payload_dict.get("generation") \
                    != sink.get("generation") \
                    or payload_dict.get("attempt") \
                    != sink.get("attempt"):
                return None
        schema = payload_dict.get("schema")
        if schema == INIT_SCHEMA:
            return "init"
        if schema == COMMIT_SCHEMA:
            return "commit" \
                if payload_dict.get("sealed") is True else None
        if schema == SCHEMA:
            return "state" \
                if payload_dict.get("state") != "quarantined" \
                else None
        return None

    @classmethod
    def _dir_identity(cls, dir_fd, parent):
        """Identity of an open directory for ambiguity keying.

        (st_dev, st_ino) of the directory itself, so two
        paths naming the same directory share one identity
        and different directories never do. When fstat
        fails the identity is unknown — ("unknown", path) —
        never a path-based guess at identity: two different
        directories at the same path (a replacement) would
        share a path key, so a completing fsync keyed by
        path alone could clear ambiguity recorded for a
        directory it never synced. An unknown identity
        records ambiguity that blocks later success claims
        for the path, and a completing fsync with an
        unknown identity clears nothing (see _fsync_dir);
        only a completing fsync with a proven identity
        settles ambiguity, so an identity failure fails
        closed instead of clearing on a guess.
        """
        try:
            stat = os.fstat(dir_fd)
            return (stat.st_dev, stat.st_ino)
        except BaseException:
            return ("unknown", os.path.realpath(str(parent)))

    @classmethod
    def _write_json_atomic(cls, path, payload_dict):
        durability_box = cls._active_durability_box()
        # Plain persistence (no decision sink, no
        # caller box) still records its fsync
        # completion in a box of its own: the box is
        # stamped at the fsync with the directory it
        # synced, so the completion's directory is
        # observable at the fsync boundary instead of
        # being discarded with a throwaway dict.
        own_box = durability_box is None \
            and cls._active_ambiguity_sink() is None
        if own_box:
            durability_box = {"landed": False,
                              "durable": False}
            cls._durability_box_local.box = durability_box
        mutation_key = cls._mutation_key(
            "write", path, payload_dict.get("attempt"))
        payload = json.dumps(payload_dict, sort_keys=True).encode("ascii")
        # Pin the record directory before the rename:
        # the landing is verified inside the pinned
        # directory and the directory fsync below syncs
        # the pinned descriptor, so the rename and its
        # fsync act on one directory even when the path
        # is replaced between them (see _pin_dir). The
        # pin snapshot is taken inside the guard, so an
        # interrupt at the snapshot still clears the
        # temporary durability box installed above
        # instead of stranding it for the next write
        # on this thread to adopt as caller-owned.
        pin = None
        pins_before = None
        try:
            pins_before = cls._pin_stack_snapshot()
            pin = cls._pin_dir(path.parent)
            if not cls._pin_matches_expected(pin, path.parent):
                # The pin names a directory the decision
                # never inspected (replaced between the
                # inspection reads and this pin): landing
                # the inspected decision there would grant
                # or deny on state no load ever read. Fail
                # closed as an uncertain mutation, exactly
                # like an unproven landing.
                cls._record_mutation_classification(
                    durability_box, mutation_key, "uncertain")
                cls._record_uncertain_mutation(mutation_key)
                raise SupervisorError(
                    "record directory replaced since "
                    f"inspection; write of {path.name} "
                    "refused")
            # The temp file is created inside the pinned
            # directory by descriptor, and the rename
            # below is descriptor-relative too: a path
            # replaced between the pin and the rename
            # can no longer divert the mutation into the
            # replacement directory. Landing there would
            # be detected by the pinned verification,
            # but detection does not undo the side
            # effect — a sealed commit or a removed
            # marker in the replacement could make it
            # claimable while this write fails closed.
            # The candidate name is recorded before the
            # open and the creation loop runs inside the
            # cleanup guard: an interrupt delivered after
            # the temp open succeeds must still remove
            # the orphan temp (and close the descriptor
            # whenever its assignment completed) instead
            # of stranding both in the record directory.
            fd = None
            tmp = None
            try:
                for _ in range(100):
                    candidate = path.name + ".tmp" \
                        + os.urandom(6).hex()
                    tmp = candidate
                    try:
                        fd = os.open(
                            candidate,
                            os.O_CREAT | os.O_EXCL | os.O_WRONLY,
                            0o600, dir_fd=pin["fd"])
                    except FileExistsError:
                        # The candidate names a pre-existing
                        # file, never ours to remove.
                        tmp = None
                        continue
                    break
                if fd is None:
                    raise SupervisorError(
                        "could not create a temp record in "
                        f"the pinned directory for {path.name}")
                # Written whole or not at all: a short
                # os.write would fsync and rename a
                # truncated payload while the landing
                # proof (identity only, on the success
                # path) still reported the record landed
                # and durable.
                _write_all(fd, payload)
                os.fsync(fd)
                # Record the temp file's identity before the
                # rename, and hold the descriptor open across
                # it: the identity is part of the positive
                # landing proof an interrupt around the rename
                # is classified by, and holding the descriptor
                # keeps the inode allocated, so no unrelated
                # file can reuse the number while the proof is
                # checked.
                tmp_stat = os.fstat(fd)
                tmp_identity = (tmp_stat.st_dev, tmp_stat.st_ino)
                if tmp_stat.st_size != len(payload):
                    # The temp file does not hold the whole
                    # payload (a truncated write the write
                    # loop could not complete): renaming it
                    # would land a record that is not the
                    # payload while reporting success. The
                    # destination is untouched, so callers
                    # re-derive a proven non-landing from
                    # its unchanged identity.
                    raise SupervisorError(
                        "temp record for "
                        f"{path.name} does not hold the "
                        "whole payload; write refused")
                try:
                    os.replace(tmp, path.name,
                               src_dir_fd=pin["fd"],
                               dst_dir_fd=pin["fd"])
                except BaseException:
                    # A failure around the rename — interrupt
                    # or storage error — is classified by
                    # positive filesystem proof, and inode
                    # equality alone is not proof: an unrelated
                    # file can carry the temp file's inode
                    # number (reuse after the temp link was
                    # removed), and a missing temp file proves
                    # nothing — another writer may have removed
                    # it, and a stat failure (EIO) reads as
                    # absence to exists(). The rename counts
                    # landed only when the destination both
                    # carries the temp file's recorded
                    # (device, inode) and reads back with
                    # exactly this payload's bytes — the record
                    # this write sealed. It counts not landed
                    # only when the temp link still carries
                    # that identity: a rename consumes its
                    # source, so a surviving temp link proves
                    # the rename never took effect. Anything
                    # else — destination unreadable, temp link
                    # gone without destination proof — leaves
                    # the landing uncertain: the mutation may
                    # have replaced the visible state, so a
                    # denial-side write invalidates earlier
                    # grant proof instead of leaving it stale
                    # (see _record_uncertain_mutation). There
                    # is no landed-but-unreadable
                    # classification, because identity without
                    # content cannot distinguish the rename
                    # landing from an inode-number coincidence.
                    # Classification samples the pinned
                    # directory by descriptor, exactly
                    # like the rename: the destination
                    # at a replaced path describes some
                    # other directory's record and proves
                    # nothing about this rename. The
                    # read-back opens nonblocking and
                    # re-verifies identity and regularity
                    # from the descriptor, so a FIFO or
                    # symlink swapped into the window
                    # cannot block or redirect the proof.
                    landed = False
                    try:
                        dest_stat = os.stat(
                            path.name, dir_fd=pin["fd"],
                            follow_symlinks=False)
                    except OSError:
                        dest_stat = None
                    if dest_stat is not None and (
                            dest_stat.st_dev, dest_stat.st_ino) \
                            == tmp_identity:
                        try:
                            read_fd = os.open(
                                path.name,
                                os.O_RDONLY | os.O_NONBLOCK,
                                dir_fd=pin["fd"])
                            try:
                                read_stat = os.fstat(read_fd)
                                if (read_stat.st_dev,
                                        read_stat.st_ino) \
                                        == tmp_identity:
                                    # Read at most one byte
                                    # past the payload: the
                                    # proof needs equality
                                    # with the payload, never
                                    # an unbounded read of
                                    # whatever the inode now
                                    # holds.
                                    chunks = []
                                    remaining = len(payload) + 1
                                    while remaining > 0:
                                        chunk = os.read(
                                            read_fd,
                                            min(65536, remaining))
                                        if not chunk:
                                            break
                                        chunks.append(chunk)
                                        remaining -= len(chunk)
                                    landed = b"".join(
                                        chunks) == payload
                            finally:
                                os.close(read_fd)
                        except OSError:
                            landed = False
                    if landed:
                        pin_identity = cls._dir_identity(
                            pin["fd"], path.parent)
                        cls._record_mutation_classification(
                            durability_box, mutation_key, "landed",
                            dir_identity=pin_identity)
                        if cls._pin_path_identity_matches(
                                pin, path.parent):
                            cls._record_landed_mutation(
                                cls._grant_avenue_of(
                                    payload_dict),
                                dir_identity=pin_identity)
                        else:
                            # The rename landed in the
                            # pinned directory, but the
                            # record path no longer names
                            # it: for the directory replay
                            # follows the landing is
                            # uncertain, exactly like the
                            # success path's post-fsync
                            # recheck. Recording it landed
                            # for replay would let a later
                            # sync of the replacement count
                            # this foreign landing as
                            # covered denial there.
                            cls._downgrade_mutation_to_uncertain(
                                durability_box, mutation_key)
                            cls._record_uncertain_mutation(
                                mutation_key)
                    else:
                        try:
                            tmp_stat_after = os.stat(
                                tmp, dir_fd=pin["fd"],
                                follow_symlinks=False)
                            not_landed = (
                                tmp_stat_after.st_dev,
                                tmp_stat_after.st_ino) == tmp_identity
                        except OSError:
                            not_landed = False
                        if not_landed:
                            # Proven not landed, recorded
                            # against this mutation alone so
                            # callers re-deriving uncertainty
                            # from a raised mutation can tell
                            # this mutation's proven
                            # non-landing from an interrupt
                            # that preempted another
                            # mutation's classification.
                            cls._record_mutation_classification(
                                durability_box, mutation_key,
                                "not_landed")
                        else:
                            cls._record_uncertain_mutation(
                                mutation_key)
                    raise
                # The rename returned: prove it landed in
                # the pinned directory before recording
                # the landing. The destination inside the
                # pinned directory must carry the temp
                # file's recorded identity — the
                # descriptor is still held open, so the
                # inode cannot have been reused — or the
                # rename landed in a replacement
                # directory (or its landing cannot be
                # observed), and the mutation is
                # uncertain: it may have replaced a
                # visible state replay does not follow,
                # so it invalidates earlier grant proof
                # and the write fails closed instead of
                # reporting a landing its fsync would
                # not persist.
                in_dir = cls._dest_identity_in_dir(
                    pin["fd"], path.name)
                if in_dir != tmp_identity:
                    cls._record_mutation_classification(
                        durability_box, mutation_key,
                        "uncertain")
                    cls._record_uncertain_mutation(
                        mutation_key)
                    raise SupervisorError(
                        "record directory replaced during "
                        f"write of {path.name}; landing "
                        "unproven")
                pin_identity = cls._dir_identity(
                    pin["fd"], path.parent)
                cls._record_mutation_classification(
                    durability_box, mutation_key, "landed",
                    dir_identity=pin_identity)
                cls._record_landed_mutation(
                    cls._grant_avenue_of(payload_dict),
                    dir_identity=pin_identity)
            finally:
                if fd is not None:
                    try:
                        os.close(fd)
                    except BaseException:
                        # The landing is already classified;
                        # a close failure must not replace
                        # that outcome.
                        pass
                elif tmp is not None:
                    # The temp open succeeded but an
                    # interrupt preempted recording its
                    # descriptor: the name is known, the
                    # descriptor number is not. Reclaim
                    # it by identity — the temp inode is
                    # referenced process-wide only by that
                    # descriptor (its random name is known
                    # to no other writer) — so the cleanup
                    # strands neither the file nor the fd.
                    try:
                        tmp_identity = cls \
                            ._dest_identity_in_dir(
                                pin["fd"], tmp)
                        if isinstance(tmp_identity, tuple):
                            for name in os.listdir(
                                    "/proc/self/fd"):
                                try:
                                    candidate_fd = int(name)
                                    if candidate_fd \
                                            == pin["fd"]:
                                        continue
                                    stat = os.fstat(
                                        candidate_fd)
                                    if (stat.st_dev,
                                            stat.st_ino) \
                                            == tmp_identity:
                                        os.close(candidate_fd)
                                except BaseException:
                                    continue
                    except BaseException:
                        pass
                if tmp is not None:
                    try:
                        os.unlink(tmp, dir_fd=pin["fd"])
                    except OSError:
                        pass
            if not getattr(cls._dir_fsync_deferred, "depth", 0):
                # _fsync_dir records ``durable`` in the active box
                # at the fsync itself (see there): a sync
                # interrupted before it runs leaves the box false,
                # a completed one leaves it true, and the
                # exception kind never decides durability.
                cls._fsync_dir(path.parent)
                # The fsync made the pinned directory
                # durable; success additionally requires
                # the path to still name that directory.
                # A permanent replacement during the
                # write leaves replay following a
                # directory this write never touched,
                # so reporting success would claim a
                # durability replay does not follow:
                # record the mutation uncertain and
                # fail closed, exactly like an
                # unproven landing.
                if not cls._pin_path_identity_matches(
                        pin, path.parent):
                    cls._downgrade_mutation_to_uncertain(
                        durability_box, mutation_key)
                    cls._record_uncertain_mutation(
                        mutation_key)
                    raise SupervisorError(
                        "record directory replaced during "
                        f"write of {path.name}; durable "
                        "state not at the record path")

        finally:
            if pins_before is not None:
                cls._release_pin_bounded(pin, pins_before)
            if own_box:
                cls._durability_box_local.box = None

    def _persist_state(self, *, clear_quarantine=False, repair_init=False,
                       initialize=False, outcome_box=None):
        try:
            self._persist_state_inner(clear_quarantine=clear_quarantine,
                                      repair_init=repair_init,
                                      initialize=initialize,
                                      outcome_box=outcome_box)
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

        An active durability box (see _write_json_atomic)
        records ``landed`` and ``durable`` at the unlink and
        fsync boundaries, so an interrupt delivered after the
        fsync completed but before this call could return
        still leaves the true classification in shared state.
        The classification is exact: an interrupt around the
        unlink counts landed only when the record is actually
        absent afterwards, and ``durable`` is set inside
        _fsync_dir only when the fsync completed — a sync
        interrupted before it runs is never durable.
        """
        durability_box = type(self)._active_durability_box()
        mutation_key = type(self)._mutation_key("unlink", path)
        # Unlinking the quarantine marker lands the
        # marker-absent grant avenue; unlinking any other
        # record is a denial avenue. The side decides how
        # the landing is recorded (see
        # _record_landed_mutation).
        avenue = "marker_absent" \
            if path == self._quarantine_marker_path else None
        # Pin the record directory before the unlink:
        # the absence is verified inside the pinned
        # directory and the directory fsync below syncs
        # the pinned descriptor, so the unlink and its
        # fsync act on one directory even when the path
        # is replaced between them (see _pin_dir).
        pin = None
        pins_before = None
        try:
            pins_before = type(self)._pin_stack_snapshot()
            pin = type(self)._pin_dir(path.parent)
            if not type(self)._pin_matches_expected(
                    pin, path.parent):
                # The pin names a directory the decision
                # never inspected: removing a record there
                # (a marker above all) could make an
                # uninspected directory claimable. The
                # landing is uncertain for the inspected
                # directory and neither landed nor durable
                # may be reported (see _write_json_atomic).
                type(self)._record_uncertain_mutation(
                    mutation_key)
                return False, False
            try:
                # Descriptor-relative, like the write
                # rename: a path replaced between the
                # pin and the unlink cannot divert the
                # removal into the replacement
                # directory, where removing a marker
                # could make it claimable while this
                # unlink reports not landed.
                os.unlink(path.name, dir_fd=pin["fd"])
            except FileNotFoundError:
                pass
            except BaseException as exc:
                # A failure around the unlink — interrupt or
                # storage error — counts landed only on
                # positive proof of absence: a stat that
                # raises FileNotFoundError. A stat showing
                # the record still present proves the unlink
                # did not land. A stat failure (EIO) reads
                # as absence to exists() but proves nothing
                # either way: the landing is uncertain, and
                # a denial-side unlink then invalidates
                # earlier grant proof instead of leaving it
                # stale (see _record_uncertain_mutation). A
                # reported storage error keeps the
                # (False, False) return; an interrupt
                # re-raises after recording.
                # Absence is proven inside the pinned
                # directory, where the unlink acted:
                # absence at a replaced path describes
                # some other directory's record.
                landed_proof = False
                in_dir = type(self)._dest_identity_in_dir(
                    pin["fd"], path.name)
                if in_dir is None:
                    landed_proof = True
                    pin_identity = type(self)._dir_identity(
                        pin["fd"], path.parent)
                    type(self)._record_mutation_classification(
                        durability_box, mutation_key, "landed",
                        dir_identity=pin_identity)
                    type(self)._record_landed_mutation(
                        avenue, dir_identity=pin_identity)
                elif in_dir == "unknown":
                    type(self)._record_uncertain_mutation(
                        mutation_key)
                else:
                    # The record is still present: the unlink
                    # provably did not land. Recorded
                    # against this mutation alone so callers
                    # re-deriving uncertainty from a raised
                    # mutation can tell this unlink's proven
                    # non-landing from an interrupt that
                    # preempted another mutation's
                    # classification.
                    type(self)._record_mutation_classification(
                        durability_box, mutation_key, "not_landed")
                if landed_proof and not type(self) \
                        ._pin_path_identity_matches(
                            pin, path.parent):
                    # The absence was proven inside the
                    # pinned directory, but the path no
                    # longer names it: replay follows
                    # the replacement, whose record this
                    # unlink never removed. Exactly like
                    # the post-fsync recheck below, the
                    # landing is uncertain for replay
                    # and neither landed nor durable may
                    # be reported — an error return must
                    # not skip the recheck the success
                    # path performs. The per-mutation
                    # record is downgraded with it: the
                    # landing is a fact about the pinned
                    # directory only, and shared proof
                    # must not count it as denial landed
                    # in the directory replay follows.
                    type(self) \
                        ._downgrade_mutation_to_uncertain(
                            durability_box, mutation_key)
                    type(self)._record_uncertain_mutation(
                        mutation_key)
                    landed_proof = False
                if isinstance(exc, OSError):
                    return landed_proof, False
                raise
            # The unlink returned (or the record was already
            # absent at the path): prove the absence inside
            # the pinned directory before recording the
            # landing. A record still present there means
            # the unlink landed in a replacement directory,
            # not in the directory replay follows — proven
            # not landed here. An unobservable destination
            # proves nothing either way: the landing is
            # uncertain, exactly like an unobservable stat
            # in the failure classification above.
            in_dir = type(self)._dest_identity_in_dir(
                pin["fd"], path.name)
            if in_dir is not None:
                if in_dir == "unknown":
                    type(self)._record_mutation_classification(
                        durability_box, mutation_key, "uncertain")
                    type(self)._record_uncertain_mutation(
                        mutation_key)
                else:
                    type(self)._record_mutation_classification(
                        durability_box, mutation_key, "not_landed")
                return False, False
            # The landing is recorded before the fsync:
            # the fsync's own denial recording (see
            # _record_denial_fsync_completion) covers
            # denial mutations landed in the box, and
            # the absence just proven inside the pinned
            # directory is that landing.
            pin_identity = type(self)._dir_identity(
                pin["fd"], path.parent)
            type(self)._record_mutation_classification(
                durability_box, mutation_key, "landed",
                dir_identity=pin_identity)
            # This unlink's own landing sequence: only
            # a sync completion reaching it persisted
            # the unlink. A completion recorded after
            # the unlink started but before it landed
            # (an earlier mutation's sync sharing this
            # box) persisted the pre-unlink state and
            # proves nothing here, however the box's
            # durable flag stands.
            landing_seq = (durability_box or {}).get(
                "mutation_seq")
            type(self)._record_landed_mutation(
                avenue, dir_identity=pin_identity)
            fsync_failed = False
            try:
                self._fsync_dir(path.parent)
            except SupervisorError:
                fsync_failed = True
            # Landed and durable describe the directory
            # replay follows. The unlink landed in the
            # pinned directory and its fsync synced that
            # descriptor, but a path replaced during
            # the unlink means the visible state is
            # some other directory's: the landing is
            # uncertain for replay and neither landed
            # nor durable may be reported. The
            # uncertain recording revokes grant proofs
            # the avenue landing above may have built;
            # identity-gated folds (_box_sync_proven)
            # already refuse the fsync's durability
            # while the path names another directory.
            if not type(self)._pin_path_identity_matches(
                    pin, path.parent):
                type(self)._downgrade_mutation_to_uncertain(
                    durability_box, mutation_key)
                type(self)._record_uncertain_mutation(
                    mutation_key)
                return False, False
            if fsync_failed:
                # A reported fsync failure leaves durability
                # unproven — unless the box shows a fsync
                # completed for the pinned directory after
                # this unlink landed (for example the
                # failure came from closing the directory
                # descriptor after a completed fsync). A
                # completion recorded before the landing —
                # an earlier mutation's sync sharing this
                # box — persisted the pre-unlink state and
                # proves nothing here, however the box's
                # durable flag stands; nor does a
                # completion stamped for some other
                # directory, or with an unproven identity.
                completion_seq = (
                    (durability_box or {}).get(
                        "durable_mutation_seqs") or {}).get(
                            pin_identity, 0)
                return True, bool(
                    durability_box
                    and durability_box["durable"]
                    and type(self)._identity_proven(pin_identity)
                    and durability_box.get("fsync_dir_identity")
                    == pin_identity
                    and landing_seq is not None
                    and completion_seq >= landing_seq)
            # The fsync synced the pinned descriptor; it
            # counts durable only when the pinned
            # directory's identity is proven — an fsync
            # whose directory identity could not be
            # established proves no durability (see
            # _dir_identity).
            return True, bool(
                type(self)._identity_proven(pin_identity))

        finally:
            if pins_before is not None:
                type(self)._release_pin_bounded(pin, pins_before)

    def _evidence_record_count(self):
        """How many durable evidence records are currently present.

        Sampled inside a pinned directory by lstat: the
        count guards deleting the last evidence record, so
        it must describe one directory's records — a
        path-based count straddling a replacement could
        report a replacement's evidence while the unlink
        it gates removes the pinned directory's last
        record. An unobservable record counts absent,
        exactly like a failed exists(): the guard then
        refuses the deletion and denial rides the marker
        avenue instead.
        """
        cls = type(self)
        pin = None
        pins_before = None
        try:
            pins_before = cls._pin_stack_snapshot()
            try:
                pin = cls._pin_dir(self._state_path.parent)
            except BaseException:
                return 0
            return sum(
                1 for path in (self._init_marker_path,
                               self._quarantine_marker_path,
                               self._commit_record_path,
                               self._state_path)
                if isinstance(
                    cls._dest_identity_in_dir(
                        pin["fd"], path.name), tuple))
        finally:
            if pins_before is not None:
                cls._release_pin_bounded(pin, pins_before)

    def _rollback_write_avenue(self, path, write):
        """Run one rollback write avenue; return its flags.

        Returns ``(restored, durable, landed_visible,
        denial_unknown, attempted)`` for this avenue alone.
        ``attempted`` is set on the same line as the write
        call, so an interrupt delivered before the write
        is attempted never reports the avenue as run. An
        interrupt that preempts the avenue's own
        re-derivation or fold is folded here from the
        durability box; an interrupt that preempts even
        that fold propagates to the caller's per-avenue
        guard, which records denial_unknown and runs the
        remaining avenues — no interrupt inside one
        avenue may skip the rest.
        """
        box = {"landed": False, "durable": False}
        type(self)._durability_box_local.box = box
        attempted = False
        try:
            # Snapshot the destination identity so an
            # interrupt that preempts the write's own
            # classification recording can still be
            # re-derived from the destination state (see
            # _write_landed_by_identity_bound), and the grant
            # proofs so a proven non-landing undoes the
            # revocation an uncertain classification
            # caused. The snapshots run inside the
            # avenue's guard: an interrupt delivered at a
            # snapshot leaves the identity unknown (and
            # the proof snapshot absent, so no revocation
            # is undone on its word) and the write still
            # runs.
            before = (("unknown", ""), "unknown")
            sink = None
            grant_snapshot = None
            try:
                before = type(self)._bound_dest_identity(path)
            except BaseException:
                before = (("unknown", ""), "unknown")
            try:
                sink = type(self)._active_ambiguity_sink()
                grant_snapshot = type(self) \
                    ._snapshot_grant_proofs(sink)
            except BaseException:
                grant_snapshot = None
            try:
                attempted = True; write()
                # A write that returns normally fsynced
                # its file and directory: this denial
                # avenue survives a crash, and no later
                # avenue removes the marker or otherwise
                # undoes it durably — provided the fsync
                # synced the directory the decision
                # pinned and replay still follows. A
                # completion stamped for a replaced
                # directory proves nothing about the
                # pinned one: the avenue landed, its
                # durability is unproven, and the
                # ambiguity reaches the outcome decision
                # instead of a durable claim.
                durable = self._box_sync_proven(box, sink)
                return (True, durable, True,
                        bool(box.get("unknown"))
                        or (bool(box.get("durable"))
                            and not durable), True)
            except SupervisorError:
                # The write's rename landed and its
                # directory fsync failed: denial is
                # visible but not yet durable — unless
                # the box shows the fsync itself
                # completed (the reported failure then
                # came after it, for example closing the
                # directory descriptor). A mixed retry
                # sequence (a reported failure wrapping
                # an interrupt after completion) leaves
                # the box ambiguous: that ambiguity is
                # sticky and must reach the outcome
                # decision.
                durable = self._box_sync_proven(box, sink)
                return (True, durable, True,
                        bool(box.get("unknown"))
                        or (bool(box.get("durable"))
                            and not durable), True)
            except BaseException:
                try:
                    identity_landed = type(self) \
                        ._write_landed_by_identity_bound(
                            before, path)
                except BaseException:
                    identity_landed = None
                landed = type(self)._box_landed(box) \
                    or identity_landed is True
                if landed:
                    durable = self._box_sync_proven(box, sink)
                    return (True, durable,
                            True,
                            bool(box.get("unknown"))
                            or (bool(box.get("durable"))
                                and not durable), True)
                if identity_landed is False:
                    type(self)._restore_grant_proofs(
                        sink, grant_snapshot)
                    return (False, False, False,
                            bool(box.get("unknown")), True)
                return (False, False, False, True, True)
        except BaseException:
            # A further interrupt preempted the avenue's
            # re-derivation or fold: record only what
            # the box itself proves. If even this fold
            # is preempted, the interrupt propagates to
            # the caller's per-avenue guard.
            if box.get("durable"):
                # The completed fsync counts durable
                # only for the directory it synced:
                # proven against the pinned identity
                # replay follows, or the landing is
                # durable-unproven and the ambiguity
                # reaches the outcome decision.
                if self._box_sync_proven(
                        box,
                        type(self)._active_ambiguity_sink()):
                    return (True, True, True,
                            bool(box.get("unknown")),
                            attempted)
                if box.get("landed"):
                    return (True, False, True, True,
                            attempted)
                return (False, False, False, True,
                        attempted)
            if box.get("landed"):
                return (True, False, True,
                        bool(box.get("unknown")), attempted)
            return (False, False, False, True, attempted)
        finally:
            try:
                type(self)._durability_box_local.box = None
            except BaseException:
                pass

    def _rollback_unlink_avenue(self, path):
        """Run one rollback unlink avenue; return its flags.

        Returns ``(restored, durable, landed_visible,
        denial_unknown, attempted, stop_unlinks)`` for
        this avenue alone, with the same interrupt
        discipline as _rollback_write_avenue: the
        avenue's own guard folds what the durability
        box proves, and anything preempting even that
        propagates to the caller's per-avenue guard.
        """
        box = {"landed": False, "durable": False}
        type(self)._durability_box_local.box = box
        attempted = False
        try:
            # Proof snapshot inside the avenue's guard,
            # as in the write avenues: an interrupt at
            # the snapshot leaves it absent and the
            # unlink still runs.
            sink = None
            grant_snapshot = None
            try:
                sink = type(self)._active_ambiguity_sink()
                grant_snapshot = type(self) \
                    ._snapshot_grant_proofs(sink)
            except BaseException:
                grant_snapshot = None
            try:
                attempted = True; count = \
                    self._evidence_record_count()
                if count <= 1:
                    # Never delete the last evidence
                    # record: it already denies claims
                    # by itself.
                    return (False, False, False,
                            bool(box.get("unknown")), True,
                            True)
                landed, durable = self._unlink_record(path)
            except BaseException:
                # Re-derive from destination presence:
                # a record absent now landed its unlink
                # (or already denied by its absence),
                # whatever the interrupted classification
                # recording managed; a record present
                # proves the unlink did not land and
                # undoes its revocation. Presence is
                # sampled bound to its directory: absence
                # at a replaced path is the replacement's
                # record state and proves nothing about
                # the stamped directory's record.
                identity = type(self)._decision_dest_identity(
                    path, sink)
                if type(self)._box_landed(box) \
                        or identity is None:
                    durable = self._box_sync_proven(box, sink)
                    return (True, durable,
                            True,
                            bool(box.get("unknown"))
                            or (bool(box.get("durable"))
                                and not durable), True,
                            durable)
                if identity == "unknown":
                    return (False, False, False, True,
                            True, False)
                type(self)._restore_grant_proofs(
                    sink, grant_snapshot)
                return (False, False, False,
                        bool(box.get("unknown")), True,
                        False)
            # The unlink's fsync sequence may have been
            # ambiguous (an interrupt after completion
            # among reported failures): the denial may
            # already be durable, and no later handler
            # may clear that ambiguity — only a
            # confirming fsync completing after the last
            # mutation settles it.
            denial_unknown = bool(box.get("unknown"))
            if landed:
                # The unlink's own durable return is
                # proven against its pinned directory;
                # the avenue counts it durable only
                # when that directory is the one the
                # decision pinned and replay follows.
                durable = bool(durable) and \
                    self._box_sync_proven(box, sink)
                return (True, durable, True,
                        denial_unknown
                        or (bool(box.get("durable"))
                            and not durable), True, durable)
            if isinstance(
                    type(self)._decision_dest_identity(
                        path, sink), tuple):
                # The record is still present: the
                # unlink provably did not land, so any
                # revocation its uncertain classification
                # caused is undone.
                type(self)._restore_grant_proofs(
                    sink, grant_snapshot)
            return (False, False, False, denial_unknown,
                    True, False)
        except BaseException:
            if box.get("durable"):
                if self._box_sync_proven(
                        box,
                        type(self)._active_ambiguity_sink()):
                    return (True, True, True,
                            bool(box.get("unknown")),
                            attempted, True)
                if box.get("landed"):
                    return (True, False, True, True,
                            attempted, False)
                return (False, False, False, True,
                        attempted, False)
            if box.get("landed"):
                return (True, False, True,
                        bool(box.get("unknown")), attempted,
                        False)
            return (False, False, False, True, attempted,
                    False)
        finally:
            try:
                type(self)._durability_box_local.box = None
            except BaseException:
                pass

    def _rollback_confirm_fsync(self):
        """Confirming directory fsync for visible denial.

        Returns ``(durable, denial_unknown)``: the fsync
        counts only when it actually completed (the box
        records completion at the fsync itself), so an
        interrupt delivered before the fsync runs leaves
        the denial unproven, exactly like a reported
        fsync failure.
        """
        box = {"landed": False, "durable": False,
               "denial_confirmed_visible": True}
        type(self)._durability_box_local.box = box
        # Pin the record directory so the confirming
        # fsync syncs the directory whose denial was
        # just verified visible, even when the path is
        # replaced during the fsync; the completion
        # counts only when the synced directory is
        # the pinned one replay follows.
        pin = None
        pins_before = None
        try:
            pins_before = type(self)._pin_stack_snapshot()
            pin = type(self)._pin_dir(self._state_path.parent)
            try:
                self._fsync_dir(self._state_path.parent)
            except BaseException:
                durable = self._box_sync_proven(
                    box,
                    type(self)._active_ambiguity_sink())
                return (durable,
                        bool(box.get("unknown"))
                        or (bool(box.get("durable"))
                            and not durable))
            durable = self._box_sync_proven(
                box, type(self)._active_ambiguity_sink())
            return (durable,
                    bool(box.get("durable")) and not durable)
        finally:
            if pins_before is not None:
                type(self)._release_pin_bounded(pin, pins_before)
            try:
                type(self)._durability_box_local.box = None
            except BaseException:
                pass
    def _restore_quarantine_visibility(self, detail, attempt_generation,
                                       attempt, committed_attempt,
                                       restore_box=None,
                                       preserve_commit=False):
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

        Returns ``(restored, durable_denial)``: ``restored`` when
        some avenue visibly landed, ``durable_denial`` when the
        denial is proven to survive a crash — an avenue completed
        with its directory fsync (a write that returns normally,
        or a durable unlink), or a confirming directory fsync
        after a re-read shows landed, readable denial. A visible avenue whose
        directory fsync failed is NOT durable denial: replaying
        the last durable directory state could resurrect a
        sealed grantable trio, so callers deciding a post-seal
        reset outcome must treat it as no rollback at all.
        With ``preserve_commit`` the commit record is
        never unlinked: the seal classification is still
        inconclusive, and unlinking the record would
        erase the very evidence the classification
        needs — a durable seal hidden behind a rollback
        whose syncs never persisted. The marker, state,
        and init avenues still re-assert denial
        visibly; only the commit unlink is withheld.

        Each avenue's landing and durability are recorded in
        shared state at the rename and fsync boundaries (see
        _write_json_atomic), so an interrupt delivered after an
        avenue's fsync completed but before its caller could
        record completion still proves durable denial — and
        an interrupt delivered before a sync runs never does:
        only a completed fsync counts durable. The outcome is
        likewise recorded into ``restore_box`` (when supplied)
        on every exit, so an interrupt at this call's return
        boundary cannot skip the caller's seal reassertion.
        """
        self._state = "quarantined"
        self._detail = detail
        # Every restore mutation is denial-side: landed
        # avenues record attempt-wide denial into the
        # decision's outcome box (see
        # _record_landed_mutation), so the fail-closed
        # fallback accounts for rollback mutations too.
        side_local = type(self)._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        side_local.side = "denial"
        restored = False
        durable_denial = False
        denial_unknown = False
        # Whether a denial avenue visibly landed (its rename or
        # unlink took effect), durable or not. A confirming
        # fsync may only promote landed denial to durable
        # denial; denial that merely reads as quarantined
        # because records are unreadable is not landed denial,
        # and fsyncing then would make a possibly sealed grant
        # durable instead.
        landed_visible = False
        # Every avenue runs with a durability box the write
        # updates at its rename and fsync boundaries, and the
        # box is folded in on every outcome — success, known
        # fsync failure, or interrupt. An interrupt delivered
        # after an avenue's directory fsync completed but
        # before its caller could record completion therefore
        # still records durable denial: the completed fsync
        # governs the reset outcome, never the lost return.
        # An interrupt delivered before a sync runs records
        # nothing: the box distinguishes sync-never-ran from
        # sync-completed, and only completion counts durable.
        avenues_attempted = False
        avenues_finished = False
        try:
            # Each avenue runs behind its own guard: the
            # avenue helper folds what its durability box
            # proves, and any interrupt preempting even
            # that fold lands here, records denial_unknown
            # (fail-closed), and the remaining independent
            # avenues still run. An interrupt inside one
            # avenue — at its write, its re-derivation,
            # or its fold — never skips the rest.
            for path, write in (
                    (self._quarantine_marker_path,
                     lambda: self._write_quarantine_marker(
                         detail, generation=attempt_generation,
                         attempt=attempt)),
                    (self._state_path,
                     lambda: self._write_state_record(
                         "quarantined", detail,
                         generation=attempt_generation,
                         attempt=attempt)),
                    (self._init_marker_path,
                     lambda: self._write_init_marker(
                         attempt_generation,
                         attempt=committed_attempt))):
                try:
                    r, d, l, u, a = \
                        self._rollback_write_avenue(path, write)
                    restored, durable_denial, \
                        landed_visible, denial_unknown, \
                        avenues_attempted = (
                            restored or r, durable_denial or d,
                            landed_visible or l,
                            denial_unknown or u,
                            avenues_attempted or a)
                except BaseException:
                    denial_unknown = True
            candidates = [self._state_path] \
                if preserve_commit else \
                [self._commit_record_path, self._state_path]
            try:
                marker_present = self._quarantine_marker_path.exists()
            except BaseException:
                marker_present = False
            if marker_present:
                candidates.append(self._init_marker_path)
            for path in candidates:
                stop_unlinks = False
                try:
                    r, d, l, u, a, stop_unlinks = \
                        self._rollback_unlink_avenue(path)
                    restored, durable_denial, \
                        landed_visible, denial_unknown, \
                        avenues_attempted = (
                            restored or r, durable_denial or d,
                            landed_visible or l,
                            denial_unknown or u,
                            avenues_attempted or a)
                except BaseException:
                    denial_unknown = True
                if stop_unlinks:
                    break
            avenues_finished = True
            # Verify denial from the record itself; if claims would
            # still be grantable (for example a sealed commit landed
            # before the failure and every avenue above was
            # interrupted), retry the two strongest avenues once. An
            # interrupted verification read proves nothing either
            # way, so it also triggers the retry.
            try:
                visible_state, _ = self._load_state()
            except BaseException:
                visible_state = None
            try:
                self._state = "quarantined"; self._detail = detail
            except BaseException:
                pass
            if visible_state != "quarantined":
                try:
                    r, d, l, u, a = self._rollback_write_avenue(
                        self._quarantine_marker_path,
                        lambda: self._write_quarantine_marker(
                            detail,
                            generation=attempt_generation,
                            attempt=attempt))
                    restored, durable_denial, \
                        landed_visible, denial_unknown, \
                        avenues_attempted = (
                            restored or r, durable_denial or d,
                            landed_visible or l,
                            denial_unknown or u,
                            avenues_attempted or a)
                except BaseException:
                    denial_unknown = True
                if not preserve_commit:
                    try:
                        r, d, l, u, a, _stop = \
                            self._rollback_unlink_avenue(
                                self._commit_record_path)
                        restored, durable_denial, \
                            landed_visible, denial_unknown, \
                            avenues_attempted = (
                                restored or r, durable_denial or d,
                                landed_visible or l,
                                denial_unknown or u,
                                avenues_attempted or a)
                    except BaseException:
                        denial_unknown = True
                try:
                    self._state = "quarantined"; self._detail = detail
                except BaseException:
                    pass
                try:
                    visible_state, _ = self._load_state()
                except BaseException:
                    visible_state = None
                try:
                    self._state = "quarantined"; self._detail = detail
                except BaseException:
                    pass
            if visible_state == "quarantined" and landed_visible \
                    and not durable_denial \
                    and not self._records_unreadable:
                # Landed denial is visible and readable but no
                # avenue proved durability. One confirming directory
                # fsync makes the visible directory state — renames
                # whose file contents were fsynced before landing,
                # and unlinks — durable. Only landed, readable
                # denial may be fsynced this way: denial that reads
                # as quarantined merely because a record is
                # unreadable proves nothing about the visible
                # directory state, and fsyncing then could make a
                # sealed grant durable instead.
                try:
                    d, u = self._rollback_confirm_fsync()
                    durable_denial, denial_unknown = (
                        durable_denial or d, denial_unknown or u)
                except BaseException:
                    denial_unknown = True
            return restored, durable_denial
        finally:
            # Record the rollback outcome in shared state on
            # every exit — normal return, or an interrupt at
            # the return boundary itself — so the caller's
            # handler consults the recorded outcome and still
            # runs seal reassertion instead of letting the
            # interrupt skip it. ``durable_denial`` here is
            # proven-only: it is set solely from completed
            # fsyncs (see _fsync_dir), never from an
            # interrupted sync. ``completed`` records that
            # denial avenues actually ran and the avenue
            # loops finished: an exit before any avenue's
            # write was attempted never reports the
            # rollback as completed.
            # A completed denial fsync recorded its
            # proof in the decision's shared outcome at
            # the fsync itself, independent of the
            # per-avenue merges above: an interrupt
            # preempting a merge (or a guard assignment
            # after an interrupted helper return) loses
            # the local fold, never the proof. Fold the
            # shared proof back into the restore outcome
            # here; the decision consults the shared
            # outcome directly as well, so an interrupt
            # preempting even this fold cannot lose it.
            sink = type(self)._active_ambiguity_sink()
            if sink is not None and type(self) \
                    ._denial_fsync_proven(sink):
                restored = True
                durable_denial = True
            if restore_box is not None:
                restore_box.update({
                    "restored": restored,
                    "durable_denial": durable_denial,
                    "denial_unknown": denial_unknown,
                    "completed": avenues_attempted
                    and avenues_finished})
            try:
                side_local.side = previous_side
            except BaseException:
                pass

    def _confirm_seal(self, generation, attempt, seal_box=None,
                      dir_fd=None, publish_guard=None):
        """Classify the seal rename from the commit record.

        Returns "landed" when a sealed commit record bound to
        this attempt is visible, "not_landed" when the visible
        record definitively is not this attempt's seal (unsealed
        attempt record, or a stale record from another attempt —
        both deny claims, durably), and "unknown" when reads
        fail or return anything else. Bounded retries ride out a
        single interrupted read; persistent read failure stays
        "unknown", and the failure decision re-runs this
        classification before deciding: only a confirmed
        "landed" may record a commit, never a guess. The
        classification is recorded into
        ``seal_box`` (when supplied) before every return, so
        an interrupt at this call's return boundary cannot
        lose a classification the re-read already proved.
        A conclusive classification publishes only while
        ``publish_guard`` (when supplied) still holds —
        the pinned directory the reads described is
        still the decision's directory at the record
        path — so a classification read from a
        replacement directory can never be recorded
        into the decision's outcome as this directory's
        seal state; a failed guard leaves the
        classification inconclusive instead.
        """
        classification = "unknown"
        for _ in range(3):
            try:
                status, seen_generation, seen_attempt, sealed = \
                    self._read_commit_record(dir_fd=dir_fd)
            except BaseException:
                continue
            if status == "ok" and seen_generation == generation \
                    and seen_attempt == attempt:
                classification = "landed" if sealed else "not_landed"
                break
            if status == "ok":
                classification = "not_landed"
                break
        if classification != "unknown" \
                and publish_guard is not None:
            try:
                guard_holds = bool(publish_guard())
            except BaseException:
                guard_holds = False
            if not guard_holds:
                classification = "unknown"
        if seal_box is not None:
            # A conclusive classification already
            # recorded in shared state is never
            # overwritten by an inconclusive one: an
            # interrupt at a later call's return must
            # not erase the proof an earlier re-read
            # established (see
            # _classify_seal_with_retries).
            if classification != "unknown" \
                    or seal_box.get("state") not in (
                        "landed", "not_landed"):
                seal_box["state"] = classification
        return classification

    def _seal_commit_record(self, generation, attempt, seal_box=None):
        """Seal the commit record; classify the outcome.

        Returns ``(seal_state, durable, error)``. ``seal_state``
        is "landed" when the seal rename took effect (the write
        returned normally, a confirmation re-read shows this
        attempt's sealed record, or the rename is proven landed
        by positive filesystem proof — after an interrupt at
        the rename boundary, the destination carries the temp
        file's recorded inode AND reads back with exactly the
        sealed record's bytes; inode equality without content
        verification proves nothing, since an unrelated file
        can carry a reused inode number), "not_landed" when
        the seal definitively did not take effect and the
        unsealed record still denies, and "unknown" when the
        rename's effect cannot be confirmed because reads fail
        and no rename proof exists — including a destination
        whose bytes cannot be read, which leaves the seal
        unproven rather than landed-but-unreadable. A landed
        seal is the reset's commit point: from there the
        outcome is decided by durable state, not by fallible
        verification reads. An unproven seal never records a
        commit: the failure decision re-reads the record and
        fails closed while it stays unreadable.

        ``seal_box``, when supplied, is updated in place the
        moment the classification is known — before this
        function returns — so an interrupt delivered as this
        call returns (before the caller can unpack the result)
        cannot leave the caller's handler believing the seal
        was never attempted while the durable record already
        grants. The box enters "unknown" at seal attempt, so
        every interrupt from the attempt onward is decided by
        the post-seal rule, never by a stale "pre_seal".
        """
        if seal_box is not None:
            seal_box["state"] = "unknown"
            seal_box["durable"] = False
            # Bind the seal attempt to the directory
            # its evidence describes — the stamped
            # identity when proven, else the mutation
            # binding, else the inspected identity —
            # recorded now, before any failure path
            # can restamp from the path. Seal
            # classification retries consult this
            # binding, so a replacement taking the
            # path after the attempt can never be
            # adopted as the seal's directory.
            seal_identity = None
            if type(self)._identity_proven(
                    seal_box.get("record_dir_identity")):
                seal_identity = seal_box[
                    "record_dir_identity"]
            elif type(self)._identity_proven(
                    type(self)._expected_dir_identity()):
                seal_identity = type(self) \
                    ._expected_dir_identity()
            elif type(self)._identity_proven(
                    self._inspected_dir_identity):
                seal_identity = self._inspected_dir_identity
            if seal_identity is not None:
                seal_box["seal_dir_identity"] = seal_identity
        # A durability box records the rename boundary
        # exactly: ``landed`` is set when the rename returns,
        # or — for an interrupt at the rename itself — when
        # the destination carries the temp file's recorded
        # inode and reads back with exactly the sealed
        # record's bytes, proving the rename took effect.
        # A rename that failed before landing (or whose
        # landing cannot be positively proven, including a
        # destination whose bytes cannot be read) leaves it
        # false. The classification below therefore
        # distinguishes a proven landed seal (commit point
        # reached; outcome decided by rollback durability)
        # from a seal whose landing is unproven behind
        # failing reads (no commit may be recorded).
        rename_box = {"landed": False, "durable": False}
        if seal_box is not None:
            # Share the rename box into the caller's
            # box before the write runs: the write's
            # fsync stamps durable into it on the
            # fsync's own line, so an interrupt after
            # the sync completed but before this call
            # records the classification still leaves
            # the durable-seal evidence in shared
            # state for the failure decision.
            seal_box["seal_rename_box"] = rename_box
        type(self)._durability_box_local.box = rename_box
        try:
            try:
                self._write_commit_record(generation, attempt=attempt,
                                          sealed=True)
            except BaseException as exc:
                # Bind the attempt to the directory
                # its rename landed in, when the
                # entry binding above could not: the
                # rename box recorded the landing
                # directory at the rename itself, so
                # an attempt whose deciding load
                # could not sample an identity still
                # names the directory its evidence
                # describes. Without this binding a
                # later decision stamp sampled from
                # the path could adopt a replacement
                # as the seal's directory and publish
                # its commit record as this seal's
                # classification.
                if seal_box is not None and not type(self) \
                        ._identity_proven(
                            seal_box.get(
                                "seal_dir_identity")):
                    landing_dir = type(self) \
                        ._box_landing_dir(rename_box)
                    if landing_dir is None and type(self) \
                            ._identity_proven(
                                rename_box.get(
                                    "fsync_dir_identity")):
                        landing_dir = rename_box[
                            "fsync_dir_identity"]
                    if landing_dir is not None:
                        seal_box["seal_dir_identity"] = \
                            landing_dir
                # Pin the record directory before the
                # confirmation reads: the confirming
                # fsync below must sync the directory
                # the confirmation describes. A pin
                # taken only after confirmation could
                # name a replacement that took the path
                # in between — the sync would persist
                # the replacement and report the seal
                # durable for a directory that never
                # held it.
                # Cleanup is registered before the
                # pin is acquired, so no interrupt
                # point exists between acquisition
                # and cleanup registration: an
                # interrupt delivered as _pin_dir
                # returns — after its entry is
                # registered, before the assignment
                # lands — still releases the pin
                # (the finally reclaims the orphaned
                # entry the acquisition registered),
                # and an interrupt during the
                # identity check or the confirmation
                # reads releases it the same way. A
                # stranded pin's descriptor would
                # otherwise be adopted by a later
                # same-thread sync after the path
                # moved.
                pin = None
                pins_before = None
                try:
                    pin_stack = getattr(
                        type(self)._pinned_dir_local,
                        "stack", None)
                    pins_before = list(pin_stack) \
                        if pin_stack else []
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                    return self._seal_recovery_under_pin(
                        pin, generation, attempt,
                        seal_box, rename_box, exc)
                finally:
                    type(self)._release_pin_bounded(
                        pin, pins_before)
            # The seal write fsynced its pinned
            # directory; it counts durable only when
            # that fsync's directory identity is proven
            # and is the directory replay follows.
            durable = self._box_sync_proven(rename_box, None)
            if seal_box is not None:
                seal_box["state"] = "landed"
                seal_box["durable"] = durable
            return "landed", durable, None
        finally:
            type(self)._durability_box_local.box = None

    def _seal_recovery_under_pin(self, pin, generation,
                                 attempt, seal_box,
                                 rename_box, exc):
        """Classify a failed seal write under its recovery pin.

        The pin names the directory the confirmation
        reads describe and the confirming fsync syncs;
        the caller releases it in a finally, so every
        return and interrupt here leaves no pin
        stranded. The pin must name the decision's
        directory — the seal attempt's bound directory
        first, then the stamped identity, the mutation
        binding, and the inspected identity this
        attempt bound its mutations to. A path that
        switched to a replacement before the pin makes
        the pin name the replacement: its commit
        record classifies that directory's seal, never
        this decision's, so the classification stays
        inconclusive instead of publishing the
        replacement's state. An unproven decision
        identity binds nothing and is inconclusive the
        same way.
        """
        decision_identity = None
        if seal_box is not None and type(self) \
                ._identity_proven(
                    seal_box.get("seal_dir_identity")):
            decision_identity = seal_box[
                "seal_dir_identity"]
        elif type(self)._box_landing_dir(
                rename_box) is not None or type(self) \
                ._identity_proven(
                    (rename_box or {}).get(
                        "fsync_dir_identity")):
            # The rename's recorded landing
            # directory binds the attempt when no
            # entry binding could — else the
            # directory its fsync stamped before
            # failing: either names the directory
            # the seal evidence describes, ahead
            # of any stamp a later path sample
            # could have taken.
            decision_identity = type(self) \
                ._box_landing_dir(rename_box)
            if decision_identity is None:
                decision_identity = rename_box[
                    "fsync_dir_identity"]
            if seal_box is not None:
                seal_box["seal_dir_identity"] = \
                    decision_identity
        elif seal_box is not None and type(self) \
                ._identity_proven(
                    seal_box.get(
                        "record_dir_identity")):
            decision_identity = seal_box[
                "record_dir_identity"]
        elif type(self)._identity_proven(
                type(self)._expected_dir_identity()):
            decision_identity = type(self) \
                ._expected_dir_identity()
        elif type(self)._identity_proven(
                self._inspected_dir_identity):
            decision_identity = \
                self._inspected_dir_identity
        pin_identity = type(self)._dir_identity(
            pin["fd"], self._state_path.parent)
        if decision_identity is None \
                or pin_identity != decision_identity:
            if seal_box is not None:
                seal_box["state"] = "unknown"
                seal_box["durable"] = False
            return "unknown", False, exc
        confirmed = self._confirm_seal(
            generation, attempt, seal_box,
            dir_fd=pin["fd"],
            publish_guard=lambda: type(self)
            ._pin_path_identity_matches(
                pin, self._state_path.parent)
            and type(self)._dir_identity(
                pin["fd"],
                self._state_path.parent)
            == decision_identity)
        # The rename box's landed evidence counts
        # only for the directory this pin names:
        # a seal that landed in a directory the
        # path has since left, confirmed absent
        # (or unconfirmable) in the pinned one,
        # joins evidence from two directories —
        # the confirming fsync below would sync
        # the pinned directory and report a seal
        # durable there that it never held.
        pin_identity = type(self)._dir_identity(
            pin["fd"], self._state_path.parent)
        rename_landed_here = type(self) \
            ._box_landed_in_dir(rename_box, pin_identity)
        if confirmed != "landed" \
                and not rename_landed_here:
            if seal_box is not None:
                seal_box["state"] = confirmed
                seal_box["durable"] = False
            return confirmed, False, exc
        # Landed: read-confirmed, or proven by the
        # rename boundary above while reads fail.
        if seal_box is not None:
            seal_box["state"] = "landed"
            seal_box["durable"] = False
        # The seal rename is visible while its directory
        # fsync failed (or an interrupt was delivered
        # from the rename). Attempt one confirming
        # fsync; the commit stands in this boot either
        # way — after a crash the unsealed record may
        # resurrect, which denies claims, never grants
        # them. The fsync counts durable only when it
        # actually completed (recorded in the box at
        # the fsync itself): an interrupt delivered
        # before it runs leaves the seal landed but
        # not durable, exactly like a reported failure.
        box = {"landed": False, "durable": False}
        type(self)._durability_box_local.box = box
        # The pin taken before confirmation
        # governs the confirming fsync: it syncs
        # the directory the confirmation read,
        # and the seal counts durable only when
        # that directory is still the one
        # replay follows.
        try:
            self._fsync_dir(self._state_path.parent)
            durable = self._box_sync_proven(box, None)
        except SupervisorError:
            durable = self._box_sync_proven(box, None)
        except BaseException:
            durable = self._box_sync_proven(box, None)
        finally:
            type(self)._durability_box_local.box = None
        if seal_box is not None:
            seal_box["durable"] = durable
        # When the seal landed through an interrupt,
        # the interrupt itself is the error: if the
        # outcome decision later raises (durable
        # rollback), the interrupt propagates, not a
        # verification error standing in for it. A
        # storage failure (OSError / fsync
        # SupervisorError) needs no such carriage —
        # the verification failure reports it.
        error = None if isinstance(
            exc, (OSError, SupervisorError)) else exc
        return "landed", durable, error

    def _fail_closed_after_unproven_commit(self, generation, attempt,
                                           target_state, target_detail,
                                           outcome_box=None,
                                           denial_unknown=False):
        """Fail a reset closed when commit durability is unproven.

        The sealed trio is visible but its confirming
        directory fsync never completed, so the committed
        state is not proven replay-durable: an earlier
        rollback fsync may in fact have completed (an
        interrupt after fsync completion whose confirming
        retries then fail storage-side leaves completion
        unrecorded), making denial the durable state.
        Reporting success would diverge from reboot replay.

        Denial is therefore re-asserted — quarantine marker,
        then a commit-record unlink while evidence remains —
        and the reset raises (returns False) only once that
        denial is proven durable: a confirming directory
        fsync completed after the denial mutations landed,
        and the durable state is then classified by
        re-reading the disk. A completed fsync alone proves
        nothing about denial: it persists whatever directory
        state was visible at fsync time, which may be the
        sealed grant — when every denial mutation failed
        before landing, or when a re-assertion landed the
        grant trio over an earlier denial mutation — so
        denial counts durable only when a mutation actually
        landed (tracked at the rename/unlink itself) and
        the post-fsync re-read does not verify the sealed
        grant. The accounting is attempt-wide: a denial
        mutation the rollback landed earlier in this reset
        attempt counts like one landed here, because the
        completing fsync persists it too; it stops counting
        when the grant side has since overwritten it,
        proven by a re-read verifying the sealed trio
        visible or by every grant avenue landing after the
        last denial landing.
        Visible-only denial is never enough to raise: when
        every denial fsync cleanly reports failure, denial
        is provably not durable and the earlier durable
        seal governs replay, so the sealed trio is
        re-asserted and the commit stands instead of
        raising over a record replay grants. When a denial
        fsync is ambiguous (an interrupt whose confirming
        retries also fail), completion is indistinguishable
        from non-completion under persistent storage
        failure; the reset then fails closed without
        granting — denial stays visible and the caller
        raises. A verification read that fails (EIO, an
        interrupt, unreadable records) never records a
        commit once a denial mutation has landed: unreadable
        verification fails closed with denial standing. The
        one exception is landing proof: when every grant
        avenue landed after the last denial landing (or a
        re-read verified the trio and no denial has landed
        since), no denial mutation landed in this fallback,
        and the confirming fsync completed, that fsync
        persisted the grant trio — the classification
        resolves as a grant despite the failed reads, and
        ``denial_durable`` is never recorded over a grant
        the fsync just persisted. If
        denial cannot land at all (storage rejecting every
        mutation), the visible sealed trio still grants
        live and the earlier durable seal grants on replay,
        so the commit stands instead of raising over a
        grantable record.
        """
        # Ambiguity recorded by earlier syncs of this same
        # reset decision (the shared outcome box, updated at
        # the fsync itself) carries into this fallback: a
        # retry must never re-derive it from a fresh local.
        self._stamp_record_dir_identity(outcome_box)
        denial_unknown = denial_unknown or bool(
            outcome_box and outcome_box.get("denial_unknown"))
        # A classification left pending by an interrupted
        # earlier invocation of this fallback (a completed
        # fsync over an outstanding denial whose
        # durable-state classification never ran) must
        # complete here: this invocation's confirming
        # fsync persists the current visible state, and
        # the re-read below then classifies exactly that
        # durable state. Until it completes, no path in
        # this fallback may record a commit on seal
        # evidence alone — the pending fsync may have
        # persisted denial.
        classification_pending_entry = bool(
            outcome_box
            and outcome_box.get("denial_classification_pending"))
        denial_box = {"landed": False, "durable": False}
        landed = False
        # The fallback's mutations are denial-side: landings
        # record into the decision's outcome box alongside
        # any denial the rollback landed earlier in this
        # attempt (see _record_landed_mutation).
        side_local = type(self)._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        side_local.side = "denial"
        type(self)._durability_box_local.box = denial_box
        # Whether this fallback's own denial mutations
        # were interrupted. The finally below re-derives
        # uncertainty from these attempts directly, so
        # classification never depends solely on the
        # mutations' own recording having run: an
        # interrupt inside that recording (or no outcome
        # installed as the ambiguity sink) cannot leave
        # stale grant proofs standing over a marker the
        # confirming fsync persisted. A reported storage
        # failure (OSError, SupervisorError) is not
        # re-derived here: the mutation layer classifies
        # reported failures itself — landing, proven
        # non-landing, and uncertainty are recorded in
        # the box at the rename/unlink boundary, and a
        # failure before the rename is attempted (temp
        # creation, temp write) provably never landed.
        # Only an interrupt can preempt that
        # classification, so only interrupts re-derive.
        marker_interrupted = False
        unlink_interrupted = False
        # Grant proofs as they stand before this
        # fallback's own mutations: an uncertain denial
        # mutation revokes them, but destination-state
        # re-derivation proving both mutations did not
        # land undoes that revocation — the proofs
        # described a visible state the mutations
        # provably never disturbed.
        grant_snapshot = type(self)._snapshot_grant_proofs(
            outcome_box)
        try:
            try:
                self._write_quarantine_marker(
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains "
                    "quarantined",
                    generation=generation, attempt=attempt)
            except (OSError, SupervisorError):
                pass
            except BaseException:
                marker_interrupted = True
            landed = bool(denial_box["landed"])
            try:
                if self._evidence_record_count() > 1:
                    unlink_landed, _ = self._unlink_record(
                        self._commit_record_path)
                    landed = landed or unlink_landed
            except (OSError, SupervisorError):
                pass
            except BaseException:
                unlink_interrupted = True
            landed = landed or bool(denial_box["landed"])
            # Confirming fsyncs: denial counts durable only
            # when one completes after the mutations above.
            # Ambiguity is sticky across the attempts (see
            # _fsync_dir); a clean reported failure on every
            # attempt proves this denial was never made
            # durable by these syncs. The record directory
            # is pinned across the attempts so a confirming
            # fsync syncs the directory the mutations above
            # landed in, even when the path is replaced
            # during the fsync.
            pin = None
            pins_before = None
            try:
                pins_before = type(self)._pin_stack_snapshot()
                pin = type(self)._pin_dir(
                    self._state_path.parent)
                pin_identity = type(self)._dir_identity(
                    pin["fd"], self._state_path.parent)
                for _ in range(3):
                    # Skip the confirming fsync only when
                    # a completion provably covers every
                    # landing recorded so far: a bare
                    # durable bit from a sync that
                    # completed before a later landing
                    # (or before an interrupted mutation
                    # whose landing the destination-state
                    # recovery below may still prove)
                    # persisted the pre-landing state and
                    # covers nothing about it.
                    if type(self) \
                            ._box_completion_covers_landings(
                                denial_box, pin_identity) \
                            and not marker_interrupted \
                            and not unlink_interrupted \
                            and not denial_box.get(
                                "uncertain"):
                        break
                    try:
                        self._fsync_dir(self._state_path.parent)
                        break
                    except BaseException:
                        if type(self) \
                                ._box_completion_covers_landings(
                                    denial_box, pin_identity):
                            break
            finally:
                if pins_before is not None:
                    type(self)._release_pin_bounded(pin, pins_before)
        finally:
            # Re-derive this fallback's own mutation
            # outcomes from the destination state before
            # anything else. A mutation's classification
            # recording can itself be preempted — an
            # interrupt at the recording statement leaves
            # a proven non-landing unrecorded — so the
            # box alone cannot settle what landed. The
            # destinations can: nothing in this fallback
            # removes the quarantine marker or rewrites
            # the commit record, so a marker absent now
            # proves its rename never landed, a marker
            # present proves denial standing in the state
            # the confirming fsync persisted, a commit
            # record present proves its unlink never
            # landed, and a commit record absent proves
            # the denial avenue effective. A destination
            # that cannot be observed (stat failure)
            # proves nothing and falls back to the box
            # records. Dismissal stays per mutation: each
            # mutation is excused only by its OWN proven
            # non-landing — its box record, or its
            # destination state — never by the other
            # mutation's. The aggregate ``uncertain``
            # remains as a backstop for classifications
            # recorded without a mutation key, excused
            # only when both destinations prove their
            # mutations did not land.
            cls = type(self)
            # Destination states are sampled bound to
            # their directory: a replacement's marker or
            # commit state excuses no mutation of the
            # stamped directory (see
            # _decision_dest_identity).
            marker_identity = cls._decision_dest_identity(
                self._quarantine_marker_path, outcome_box)
            # Only an observed identity tuple proves the
            # marker present: ``"unknown"`` (a failed
            # stat) proves neither presence nor absence
            # and must never count as visible denial —
            # a proven non-landing excuses the marker
            # mutation regardless of the stat failure,
            # and an unproven one stays unresolved
            # through the uncertainty terms below.
            marker_visible = isinstance(
                marker_identity, tuple)
            commit_identity = cls._decision_dest_identity(
                self._commit_record_path, outcome_box)
            marker_excused = marker_identity is None \
                or cls._mutation_proven_not_landed(
                    denial_box, "write",
                    self._quarantine_marker_path)
            unlink_excused = isinstance(commit_identity, tuple) \
                or cls._mutation_proven_not_landed(
                    denial_box, "unlink",
                    self._commit_record_path)
            marker_state = cls._mutation_recorded_state(
                denial_box, "write",
                self._quarantine_marker_path)
            unlink_state = cls._mutation_recorded_state(
                denial_box, "unlink",
                self._commit_record_path)
            keyless_uncertain = cls._box_uncertain(denial_box) \
                and marker_state is None and unlink_state is None
            marker_unresolved = not marker_excused and bool(
                marker_interrupted
                or marker_state == "uncertain"
                or keyless_uncertain)
            unlink_unresolved = not unlink_excused and bool(
                unlink_interrupted
                or unlink_state == "uncertain"
                or keyless_uncertain)
            # A recorded landing counts unless the
            # destination proves it never landed (marker
            # absent, commit present): an unobservable
            # destination proves nothing either way, so
            # the box record governs there, while a
            # proven non-landing above excuses its
            # mutation even when its stat fails. An
            # unresolved mutation — interrupted, or
            # recorded uncertain, with its destination
            # unobservable — is NOT a landing: it proves
            # neither presence nor absence, so it must
            # never promote to ``landed`` here (a
            # confirming fsync over it would otherwise
            # record durable denial over a state that
            # may grant on replay). Uncertainty instead
            # keeps the classification open below:
            # grant proofs stay revoked, the durable
            # state is classified by re-read, and an
            # unreadable classification stays pending
            # for a retry whose stats can settle it.
            # A recorded landing counts only in the
            # directory it landed in: the ranked state
            # alone drops the landing directory, so a
            # marker rename that landed in a replaced
            # directory would pair with this
            # directory's confirming fsync and record
            # durable denial where the commit record
            # may still stand. The destination terms
            # above are already bound to the stamped
            # directory by _decision_dest_identity.
            fold_identity = outcome_box.get(
                "record_dir_identity") \
                if outcome_box is not None else None
            if not cls._identity_proven(fold_identity):
                fold_identity = \
                    self._current_record_dir_identity()
            landed = bool(
                marker_visible
                or commit_identity is None
                or (cls._mutation_landed_in_dir(
                        denial_box, "write",
                        self._quarantine_marker_path,
                        fold_identity)
                    and marker_identity is not None)
                or (cls._mutation_landed_in_dir(
                        denial_box, "unlink",
                        self._commit_record_path,
                        fold_identity)
                    and not isinstance(commit_identity, tuple)))
            # A landing recovered from destination
            # state — the marker standing, the commit
            # record absent — whose classification an
            # interrupt preempted carries no sequence
            # yet: stamp it one now, at recovery, so
            # only a sync completing after this
            # sequence can prove it durable. A sync
            # that completed before the mutation
            # landed persisted the pre-landing state,
            # however its durable bit stands.
            recovered_landing = bool(
                (marker_visible
                 and marker_state != "landed")
                or (commit_identity is None
                    and unlink_state != "landed"))
            if recovered_landing:
                denial_box["mutation_seq"] = \
                    denial_box.get("mutation_seq", 0) + 1
                denial_box["recovered_landing_seq"] = \
                    denial_box["mutation_seq"]
                # The recovered sequence postdates any
                # completion stamped before recovery:
                # run the confirming fsync again so a
                # completion covering the recovered
                # landing can still prove it durable
                # in this invocation, instead of
                # leaving the proof to a retry.
                if not cls._box_completion_covers_landings(
                        denial_box, fold_identity):
                    recovery_pin = None
                    pins_before = None
                    try:
                        pins_before = \
                            cls._pin_stack_snapshot()
                        try:
                            recovery_pin = cls._pin_dir(
                                self._state_path.parent)
                        except BaseException:
                            recovery_pin = None
                        if recovery_pin is not None:
                            recovery_identity = \
                                cls._dir_identity(
                                    recovery_pin["fd"],
                                    self._state_path.parent)
                            for _ in range(3):
                                if cls \
                                        ._box_completion_covers_landings(
                                            denial_box,
                                            recovery_identity):
                                    break
                                try:
                                    self._fsync_dir(
                                        self._state_path
                                        .parent)
                                    break
                                except BaseException:
                                    if cls \
                                            ._box_completion_covers_landings(
                                                denial_box,
                                                recovery_identity):
                                        break
                    finally:
                        if pins_before is not None:
                            cls._release_pin_bounded(
                                recovery_pin, pins_before)
            unresolved = bool(
                marker_unresolved or unlink_unresolved)
            if not landed and not unresolved:
                cls._restore_grant_proofs(
                    outcome_box, grant_snapshot)
            if landed:
                if outcome_box is not None:
                    outcome_box.update({
                        "denial_landed": True,
                        "grant_overwrite_verified": False,
                        "grant_avenues": set(),
                        "grant_overwrite_landed": False,
                        "grant_fsync_completed": False,
                        "grant_fsync_box": {},
                        "grant_avenues_complete_seq": 0,
                        "grant_verified_box": {},
                    })
            elif unresolved and outcome_box is not None:
                # The mutation may have landed: grant
                # proofs describing the undisturbed trio
                # cannot stand beside it, but no landing
                # is recorded either — uncertainty is
                # recorded as uncertainty, and the
                # classification below decides by
                # re-read or stays pending.
                outcome_box.update({
                    "grant_overwrite_verified": False,
                    "grant_avenues": set(),
                    "grant_avenue_identities": {},
                    "grant_overwrite_landed": False,
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "grant_avenues_complete_seq": 0,
                    "grant_verified_box": {},
                    "denial_unknown": True,
                })
            type(self)._durability_box_local.box = None
            side_local.side = previous_side
            # Denial accounting is attempt-wide: a denial
            # mutation the rollback landed earlier in this
            # reset attempt counts exactly like one landed
            # here, because a completing fsync persists
            # every pending directory change, rollback
            # mutations included. It stops counting when
            # the grant side has since overwritten it —
            # proven either by a re-read verifying the
            # sealed trio visible, or by every grant avenue
            # landing after the last denial landing, which
            # is what a completing fsync then persists.
            # Compute it here, in shared-state terms, before
            # any classification line below runs.
            denial_outstanding = bool(
                outcome_box
                and outcome_box.get("denial_landed")
                and not outcome_box.get(
                    "grant_overwrite_verified")
                and not cls._grant_overwrite_landed(
                    outcome_box))
            # The durability decision requires three
            # identities to agree: the identity the
            # decision pinned, the identity the fsync
            # box synced, and the identity of the
            # directory actually inspected above. The
            # fsync syncs the descriptor it opened,
            # while every stat and read here goes
            # through the path: a directory replaced
            # between the fsync's open and this
            # inspection makes the stats describe a
            # directory the fsync never persisted, and
            # a fsync that opened the replacement
            # persisted a directory the decision never
            # pinned. Either way the landing evidence
            # and the sync evidence describe different
            # directories, so no durability conclusion
            # may join them: the classification stays
            # pending — never denial_durable — until a
            # retry re-derives the mutations in one
            # directory whose identities agree. An
            # unproven identity on any side disagrees
            # the same way, failing closed.
            inspected_identity = \
                self._current_record_dir_identity()
            pinned_identity = outcome_box.get(
                "record_dir_identity") \
                if outcome_box is not None else None
            box_identity = denial_box.get(
                "fsync_dir_identity")
            identity_disagrees = bool(
                not cls._identity_proven(inspected_identity)
                or (outcome_box is not None
                    and not cls._identity_proven(
                        pinned_identity))
                or (cls._identity_proven(pinned_identity)
                    and inspected_identity != pinned_identity)
                or (cls._identity_proven(box_identity)
                    and inspected_identity != box_identity)
                or (cls._identity_proven(pinned_identity)
                    and cls._identity_proven(box_identity)
                    and pinned_identity != box_identity)
                or (denial_box.get("durable")
                    and not cls._identity_proven(
                        box_identity)))
            # Durability is sequence-bound, never the
            # bare durable bit: the completion must
            # reach every landing sequence recorded
            # or recovered in this box, so a sync
            # that completed before a landing — the
            # landing recovered from destination
            # state above included — proves nothing
            # about it.
            if outcome_box is not None:
                sync_proven = bool(
                    denial_box.get("durable")) \
                    and cls._box_dir_matches(
                        outcome_box, denial_box) \
                    and cls._box_completion_covers_landings(
                        denial_box, box_identity) \
                    and inspected_identity == pinned_identity
            else:
                sync_proven = bool(
                    denial_box.get("durable")) \
                    and cls._identity_proven(box_identity) \
                    and cls._box_completion_covers_landings(
                        denial_box, box_identity) \
                    and box_identity == inspected_identity
            # Record the sync facts in shared state on
            # every exit, before any classification line
            # below runs: an interrupt delivered at those
            # lines (or at this call's return) must not
            # lose a completed fsync or its ambiguity. A
            # denial mutation landed by this fallback plus
            # a completed fsync already proves denial
            # durable — the landed marker or commit unlink
            # was the visible state the fsync persisted,
            # and no mutation lands between the fsync and
            # the classification — so that case records
            # ``denial_durable`` here. An earlier attempt
            # denial with no fallback landing is different:
            # the fsync may have persisted the grant trio a
            # re-assertion landed over it, so classifying
            # from fsync completion alone would raise over
            # a durable grant. That case records only
            # ``denial_classification_pending``; the
            # classification below re-reads the durable
            # state, and a retry after an interrupt
            # re-runs it instead of standing on the seal.
            if outcome_box is not None:
                # Never erase an earlier denial fsync's
                # proof: a rollback fsync that completed
                # recorded it in shared state at the
                # fsync itself, and this fallback's
                # fsyncs failing afterwards cannot
                # unpersist the denial that fsync made
                # durable. Only a grant fsync completing
                # over a verified trio supersedes it
                # (see _denial_fsync_proven).
                outcome_box["denial_fsync_completed"] = bool(
                    sync_proven
                    or outcome_box.get(
                        "denial_fsync_completed")
                    or type(self)._denial_fsync_proven(
                        outcome_box))
                if sync_proven and landed:
                    outcome_box["denial_durable"] = True
                    outcome_box["denial_fsync_dir_identity"] = \
                        pinned_identity
                elif sync_proven \
                        and (denial_outstanding or unresolved):
                    # The fsync persisted a state whose
                    # denial content is unproven (an
                    # earlier outstanding denial, or this
                    # fallback's own unresolved mutation):
                    # classification by re-read must
                    # decide, and until it does the
                    # classification stays pending —
                    # never resolved as durable denial on
                    # uncertainty alone.
                    outcome_box[
                        "denial_classification_pending"] = True
                if denial_box.get("unknown"):
                    outcome_box["denial_unknown"] = True
                if identity_disagrees and (
                        landed or unresolved
                        or denial_outstanding
                        or denial_box.get("durable")
                        or classification_pending_entry):
                    # The sync evidence and the landing
                    # evidence describe different
                    # directories (or an unproven one):
                    # record the classification as
                    # pending with ambiguity, here at the
                    # sync boundary, so no later line —
                    # or an interrupt before it — can
                    # resolve it as durable denial. A
                    # denial recorded resolved at the
                    # fsync itself described the pinned
                    # directory; replay follows the
                    # inspected one, so the resolution
                    # reopens here.
                    outcome_box[
                        "denial_classification_pending"] = True
                    outcome_box["denial_unknown"] = True
                    outcome_box["denial_durable"] = False
                    outcome_box["denial_fsync_dir_identity"] = \
                        None
                if not identity_disagrees and type(
                        self)._denial_fsync_proven(
                        outcome_box):
                    # A completed denial fsync (this
                    # fallback's own, or an earlier
                    # rollback fsync whose proof survives
                    # only in shared state) persisted
                    # denial and no grant fsync has
                    # superseded it: record the durable
                    # denial the classification below
                    # must respect. A later grant fsync
                    # completing over a verified trio
                    # clears it again. Under an identity
                    # disagreement the proof describes
                    # the pinned directory while replay
                    # follows the inspected one, so the
                    # pending recording above governs
                    # instead of a resolved denial.
                    outcome_box["denial_durable"] = True
                    outcome_box["denial_fsync_dir_identity"] = \
                        pinned_identity
        denial_ambiguous = bool(denial_box.get("unknown")) \
            or denial_unknown or unresolved
        # Verification, with bounded retries for transient
        # read failures. ``verified`` stays None when reads
        # fail or records are unreadable; ``grant_verified``
        # additionally requires the sealed attempt trio.
        # The load is bound to the directory the
        # confirming fsync synced: it reads
        # descriptor-relative under a pin whose identity
        # must equal every proven expected identity (the
        # decision's stamp and the fsync box's), and the
        # identity the load reports having read must
        # equal them too. A load that read some other
        # directory — the path pointing at a replacement
        # throughout the reads, returning before the
        # final sample below — describes records the
        # sync never persisted, so it classifies
        # nothing: the round retries, and exhaustion
        # leaves the classification pending below.
        verified = None
        grant_verified = False
        load_identity = None
        load_completed = False
        # A directory mismatch observed in any round is
        # sticky for the whole verification: a later
        # round that pins the synced directory but
        # cannot read it does not erase the earlier
        # round's evidence that the path left the
        # synced directory mid-verification. Only a
        # successful verified load in the synced
        # directory clears it (``verified`` below);
        # unreadable rounds never overwrite the
        # recorded mismatch.
        mismatch_seen = False
        expected_identities = [
            identity for identity in
            (pinned_identity, box_identity)
            if type(self)._identity_proven(identity)]
        for _ in range(3):
            # Cleanup is registered before the pin
            # is acquired, so no interrupt point
            # exists between acquisition and cleanup
            # registration: an interrupt delivered
            # as _pin_dir returns — after its entry
            # is registered, before the assignment
            # lands — still releases the pin (the
            # finally reclaims the orphaned entry
            # the acquisition registered) before
            # the round retries, exactly as in seal
            # recovery. A stranded pin's descriptor
            # would otherwise be adopted by a later
            # same-thread sync after the path moved.
            verify_pin = None
            pins_before = None
            try:
                pin_stack = getattr(
                    type(self)._pinned_dir_local,
                    "stack", None)
                pins_before = list(pin_stack) \
                    if pin_stack else []
                try:
                    verify_pin = type(self)._pin_dir(
                        self._state_path.parent)
                except BaseException:
                    # A pin that cannot be acquired
                    # describes no directory; sample
                    # the path it failed on — a
                    # sample naming anything but the
                    # synced directory is
                    # replacement evidence the final
                    # sample must not erase by
                    # finding the path restored.
                    if expected_identities:
                        sampled = self \
                            ._current_record_dir_identity()
                        if any(sampled != identity
                               for identity
                               in expected_identities):
                            mismatch_seen = True
                    continue
                try:
                    pin_identity = type(self)._dir_identity(
                        verify_pin["fd"],
                        self._state_path.parent)
                    if expected_identities and any(
                            pin_identity != identity
                            for identity in expected_identities):
                        load_identity = pin_identity
                        load_completed = True
                        mismatch_seen = True
                        continue
                    try:
                        visible_state, _ = self._load_state(
                            dir_fd=verify_pin["fd"])
                    except TypeError:
                        # A load double that predates the
                        # descriptor-relative form: fall
                        # back to the path form, still
                        # bound by the reported-identity
                        # check below.
                        visible_state, _ = self._load_state()
                    load_identity = self._inspected_dir_identity
                    load_completed = True
                    # Replacement evidence is recorded
                    # before the unreadable skip: a load
                    # that detected the path leaving the
                    # pinned directory mid-read reports
                    # itself unreadable with the pinned
                    # directory as its inspected
                    # identity, so the identity check
                    # below alone would never see the
                    # replacement — and a later sample
                    # finding the path restored must not
                    # resolve the classification as if
                    # the path had never left.
                    if "replaced" in getattr(
                            self, "_unreadable_records",
                            frozenset()) or (
                            expected_identities and any(
                                load_identity != identity
                                for identity
                                in expected_identities)):
                        mismatch_seen = True
                    if self._records_unreadable:
                        continue
                    if expected_identities and any(
                            load_identity != identity
                            for identity in expected_identities):
                        mismatch_seen = True
                        continue
                    verified = visible_state
                    grant_verified = visible_state == target_state \
                        and self._generation == generation \
                        and self._attempt == attempt
                    break
                except BaseException:
                    if "replaced" in getattr(
                            self, "_unreadable_records",
                            frozenset()):
                        mismatch_seen = True
                    continue
            finally:
                type(self)._release_pin_bounded(
                    verify_pin, pins_before)
        # Re-sample the inspected identity after the
        # verification reads: a replacement landing
        # between the finally's inspection and these
        # reads makes the reads describe a directory
        # the confirming fsync never persisted, exactly
        # like a replacement before the inspection. A
        # completed load whose reported identity never
        # bound to the synced directory disagrees the
        # same way, however the path samples now.
        # Recorded replacement evidence disagrees on
        # its own, completed load or not: a pin
        # failure whose sample named a replacement,
        # and a load that raised after setting its
        # "replaced" signal, are replacement evidence
        # the final sample must not erase by finding
        # the path restored — gating the mismatch on
        # a completed load would resolve durable
        # denial over a path observed to have left
        # the synced directory. Only a successful
        # verified load (``verified`` above) clears
        # the recorded mismatch.
        inspected_identity = \
            self._current_record_dir_identity()
        cls = type(self)
        load_disagrees = bool(
            verified is None
            and expected_identities
            and (mismatch_seen
                 or (load_completed
                     and any(load_identity != identity
                             for identity
                             in expected_identities))))
        identity_disagrees = bool(
            identity_disagrees
            or load_disagrees
            or not cls._identity_proven(inspected_identity)
            or (outcome_box is not None
                and not cls._identity_proven(
                    pinned_identity))
            or (cls._identity_proven(pinned_identity)
                and inspected_identity != pinned_identity)
            or (cls._identity_proven(box_identity)
                and inspected_identity != box_identity))
        if outcome_box is not None:
            sync_proven = bool(
                denial_box.get("durable")) \
                and cls._box_dir_matches(
                    outcome_box, denial_box) \
                and cls._box_completion_covers_landings(
                    denial_box, box_identity) \
                and inspected_identity == pinned_identity
        else:
            sync_proven = bool(
                denial_box.get("durable")) \
                and cls._identity_proven(box_identity) \
                and cls._box_completion_covers_landings(
                    denial_box, box_identity) \
                and box_identity == inspected_identity
        if identity_disagrees:
            # No durability conclusion may join sync
            # evidence and landing evidence from
            # different directories: record the
            # classification pending with ambiguity,
            # revoke any grant proof recorded for the
            # directory replay no longer follows, and
            # fail closed. A retry re-stamps an
            # unknown pin, re-derives the mutations,
            # and settles the classification in one
            # directory whose identities agree.
            if outcome_box is not None:
                outcome_box.update({
                    "denial_classification_pending": True,
                    "denial_unknown": True,
                    "denial_durable": False,
                    "denial_fsync_dir_identity": None,
                    "grant_overwrite_verified": False,
                    "grant_avenues": set(),
                    "grant_avenue_identities": {},
                    "grant_overwrite_landed": False,
                    "grant_fsync_completed": False,
                    "grant_fsync_box": {},
                    "grant_avenues_complete_seq": 0,
                    "grant_verified_box": {},
                })
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        if grant_verified and outcome_box is not None:
            # Fresh evidence: this re-read verifies the
            # sealed trio visible now, after any uncertain
            # grant mutation, so grant-uncertainty
            # resolves and the verified overwrite stands
            # again. Recorded before any classification
            # below reads the flags.
            outcome_box.update({
                "grant_overwrite_verified": True,
                "grant_mutation_uncertain": False,
                # Witness the fsync this re-read
                # classifies, in the same update: the
                # confirming fsync completed before the
                # re-read and no mutation lands between
                # them, so this box persisted exactly
                # the trio just verified. Recording the
                # box here — before the grant-completion
                # recording below runs — leaves the
                # proof in shared state even when an
                # interrupt preempts that recording
                # (see _grant_fsync_proven).
                "grant_verified_box": denial_box,
            })
        if sync_proven and (
                landed or unresolved or denial_outstanding
                or classification_pending_entry
                or (outcome_box is not None
                    and outcome_box.get("denial_durable"))):
            # A confirming fsync completed over a landed
            # denial mutation. Classify by the durable
            # state the fsync persisted, re-read above —
            # no mutation has landed since the fsync, so
            # the verified state is the durable state. A
            # verified sealed grant means the fsync
            # persisted the trio a re-assertion landed
            # over the denial mutation: the commit stands,
            # and raising would raise over a record replay
            # grants. Readable denial means the fsync
            # persisted denial: the reset fails, and a
            # failed verification read must never convert
            # that into a recorded commit. Unreadable
            # verification cannot distinguish the two by
            # re-read, so it fails closed with denial
            # standing — unless landing proof settles it:
            # when every grant avenue landed after the
            # last denial landing (or a re-read verified
            # the trio and no denial has landed since),
            # and no denial mutation landed in this
            # fallback, the completed fsync persisted the
            # grant trio, not a denial. Recording durable
            # denial then would report the opposite of
            # the durable outcome, so the classification
            # resolves as a grant even though the
            # verification reads fail. A denial proven
            # durable by an earlier invocation is likewise
            # reclassified here: this fsync may have
            # superseded it with the landed trio.
            if grant_verified:
                if outcome_box is not None:
                    outcome_box["grant_overwrite_verified"] = True
                    # This confirming fsync persisted the
                    # verified trio: record the grant
                    # completion, superseding every older
                    # denial fsync proof, before the
                    # commit guard consults them.
                    type(self)._record_grant_fsync_completion(
                        outcome_box, denial_box)
                return self._record_commit_stands(
                    generation, attempt, target_state,
                    target_detail, outcome_box)
            if verified is None and not landed \
                    and not unresolved \
                    and outcome_box is not None \
                    and not outcome_box.get(
                        "grant_mutation_uncertain") \
                    and (type(self)._grant_overwrite_landed(
                            outcome_box)
                         or outcome_box.get(
                            "grant_overwrite_verified")):
                # Landing-proof grant classification: the
                # grant side visibly overwrote the denial
                # (complete avenues, or a verified trio no
                # denial landing has since cleared), this
                # fallback landed no denial mutation, and
                # the confirming fsync completed — so the
                # durable state the fsync persisted is the
                # grant. ``denial_durable`` may only be
                # recorded when a denial actually landed
                # and persisted, or when grant proof is
                # incomplete; here it is complete.
                # The confirming fsync persisted the
                # grant the avenues landed: record the
                # grant completion so the older denial
                # fsync proof cannot refuse the commit.
                type(self)._record_grant_fsync_completion(
                    outcome_box, denial_box)
                return self._record_commit_stands(
                    generation, attempt, target_state,
                    target_detail, outcome_box)
            if outcome_box is not None:
                if verified is None and unresolved \
                        and not landed:
                    # The fsync completed over a mutation
                    # whose landing is unproven and the
                    # re-read cannot classify the durable
                    # state: recording resolved durable
                    # denial would report denial over a
                    # state that may grant on replay (the
                    # marker write may never have landed
                    # over the sealed trio). The
                    # classification stays pending with
                    # ambiguity recorded, claims deny, and
                    # a retry whose stats and reads
                    # recover settles it.
                    outcome_box[
                        "denial_classification_pending"] = True
                    outcome_box["denial_unknown"] = True
                else:
                    outcome_box["denial_durable"] = True
                    outcome_box["denial_fsync_dir_identity"] = \
                        pinned_identity
                    outcome_box[
                        "denial_classification_pending"] = False
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        if verified is None:
            if landed or unresolved or denial_outstanding:
                # A denial mutation landed — here, or
                # earlier in this attempt during rollback
                # without a verified grant overwrite since —
                # but verification cannot read the record:
                # a completing fsync may have persisted that
                # denial, so fail closed with denial
                # standing, and never record a commit on an
                # unreadable verification.
                self._state = "quarantined"
                self._detail = (
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains "
                    "quarantined")
                return False
            # No denial landed anywhere in the attempt and
            # reads fail: storage is rejecting the denial
            # mutations. The commit stands only when the
            # seal is confirmed landed — the sealed trio
            # and its seal then govern both live claims
            # (once reads recover) and replay. With the
            # seal unconfirmed, the unreadable record may
            # be the unsealed denial, and recording a
            # commit would report success over it; fail
            # closed instead. An unresolved classification
            # likewise blocks standing on the seal: a
            # pending classification's completed fsync
            # may have persisted denial, and unreadable
            # verification cannot classify it away; a
            # denial already proven durable governs
            # replay outright, and no fsync completed
            # here to supersede it.
            if outcome_box is not None \
                    and outcome_box.get("state") == "landed" \
                    and not marker_visible \
                    and not self._classification_unresolved(
                        outcome_box):
                # Standing on the seal additionally
                # requires the marker freshly absent: an
                # uncertain grant-side marker unlink may
                # have left denial visible over the trio
                # the seal governs, and recording success
                # then would report a grant live claims
                # deny. Marker visibility was re-derived
                # in the finally above, after the
                # confirming fsyncs.
                return self._record_commit_stands(
                    generation, attempt, target_state,
                    target_detail, outcome_box)
            # Standing on the seal is refused — the seal
            # is unconfirmed, or the classification is
            # unresolved (a pending classification, or
            # denial proven durable with grant avenues
            # since landed visibly). Re-assert denial
            # visibly so live claims deny in agreement
            # with the durable state replay follows,
            # instead of granting over a visible trio
            # whose durability was never proven.
            self._reassert_denial_visibly(generation, attempt)
            self._state = "quarantined"
            self._detail = (
                "operator reset could not durably clear "
                "quarantine evidence; world remains "
                "quarantined")
            return False
        if verified == "quarantined":
            # Visible denial whose durability is unproven.
            # Raising now would raise over a record replay
            # may grant, so first try to settle the durable
            # state on the grant side: re-assert the sealed
            # trio and fsync it. A completed trio fsync
            # persists the trio over any earlier denial,
            # ambiguous or not, and the commit stands
            # consistently. Clean trio-fsync failures prove
            # nothing was persisted by them; with no denial
            # ambiguity outstanding the earlier durable seal
            # still governs replay and the commit likewise
            # stands. Only when a denial fsync (the
            # rollback's, this denial's, or the trio's) is
            # ambiguous — completion indistinguishable from
            # non-completion under persistent storage
            # failure — does the reset fail closed without
            # granting: denial is re-asserted visibly and
            # the caller raises.
            trio = self._reassert_trio_durably(
                generation, attempt, target_state, target_detail)
            # The trio's mutations and fsyncs are
            # path-based: a replacement during them
            # makes their outcome describe a directory
            # the decision never pinned, so none of
            # the trio outcomes below may resolve the
            # classification. The trio's own fsync box
            # is part of that agreement: a "durable"
            # trio whose grant fsync proof does not
            # hold for the pinned identity, or a
            # "denial_durable" trio whose denial proof
            # does not, synced a directory replay does
            # not follow. Pending, as above.
            inspected_identity = \
                self._current_record_dir_identity()
            trio_box_agrees = True
            if outcome_box is not None:
                if trio == "durable":
                    trio_box_agrees = \
                        cls._grant_fsync_proven(
                            outcome_box) is not None
                elif trio == "denial_durable":
                    trio_box_agrees = \
                        cls._denial_fsync_proven(outcome_box)
            if not trio_box_agrees or not cls._identity_proven(
                    inspected_identity) or (
                    cls._identity_proven(pinned_identity)
                    and inspected_identity
                    != pinned_identity):
                if outcome_box is not None:
                    outcome_box.update({
                        "denial_classification_pending":
                            True,
                        "denial_unknown": True,
                        "denial_durable": False,
                        "denial_fsync_dir_identity": None,
                        "grant_overwrite_verified": False,
                        "grant_avenues": set(),
                        "grant_overwrite_landed": False,
                        "grant_fsync_completed": False,
                        "grant_fsync_box": {},
                        "grant_avenues_complete_seq": 0,
                        "grant_verified_box": {},
                    })
                self._state = "quarantined"
                self._detail = (
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains "
                    "quarantined")
                return False
            if trio == "denial_durable":
                # The trio could not land, but readable
                # denial was fsynced durable in its place:
                # the reset raises over denial that replay
                # also denies. The classification is
                # resolved: denial proven durable.
                if outcome_box is not None:
                    outcome_box["denial_durable"] = True
                    outcome_box["denial_fsync_dir_identity"] = \
                        pinned_identity
                    outcome_box[
                        "denial_classification_pending"] = False
                self._state = "quarantined"
                self._detail = ("operator reset could not durably clear "
                                "quarantine evidence; world remains "
                                "quarantined")
                return False
            if trio == "durable":
                # A completing fsync over the verified
                # trio resolves any pending classification
                # as a durable grant. The completion is
                # recorded with the very box that proves
                # it, never directory-blind.
                if outcome_box is not None:
                    proven_box = type(self) \
                        ._grant_fsync_proven(outcome_box)
                    if proven_box is not None:
                        type(self) \
                            ._record_grant_fsync_completion(
                                outcome_box, proven_box)
                return self._record_commit_stands(
                    generation, attempt, target_state,
                    target_detail, outcome_box)
            if trio in ("denial_visible", "unresolved"):
                # Readable denial stands visibly (the
                # marker removal kept failing), or the
                # trio was never verified visible at all
                # (reads kept failing), while no sync
                # proved either state durable: live
                # claims deny or may deny, whatever
                # replay later does, so success would
                # report a commit over a record the next
                # process may refuse. Fail closed with
                # the divergence recorded — the durable
                # seal may still govern replay, so the
                # classification stays unresolved for a
                # decision retry, and denial is
                # re-asserted visibly to keep live
                # claims denying meanwhile.
                if outcome_box is not None:
                    outcome_box["denial_unknown"] = True
                self._reassert_denial_visibly(generation, attempt)
                self._state = "quarantined"
                self._detail = ("operator reset could not durably clear "
                                "quarantine evidence; world remains "
                                "quarantined")
                return False
            if trio == "clean_failure" \
                    and not denial_ambiguous \
                    and not denial_unknown \
                    and not self._classification_unresolved(
                        outcome_box):
                return self._record_commit_stands(
                    generation, attempt, target_state,
                    target_detail, outcome_box)
            if outcome_box is not None \
                    and outcome_box.get("denial_durable") \
                    and not outcome_box.get(
                        "denial_classification_pending"):
                # Denial was already proven durable and
                # the trio fsyncs cleanly failed, so the
                # durable denial still governs replay
                # while the trio may stand visibly. The
                # classification is resolved — no
                # ambiguity is recorded — so re-assert
                # denial visibly to keep live claims in
                # agreement with replay, and fail.
                self._reassert_denial_visibly(generation, attempt)
                self._state = "quarantined"
                self._detail = ("operator reset could not durably clear "
                                "quarantine evidence; world remains "
                                "quarantined")
                return False
            # Ambiguity is outstanding: record it in shared
            # state before returning, so a retry of this
            # same reset carries it forward instead of
            # re-deriving a clean slate.
            if outcome_box is not None:
                outcome_box["denial_unknown"] = True
            self._reassert_denial_visibly(generation, attempt)
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        if classification_pending_entry:
            # A pending classification survives every
            # non-classifying exit above: this
            # invocation's fsyncs cleanly failed, so the
            # durable state is still whatever the earlier
            # completed fsync persisted, and the visible
            # grant cannot prove replay grants. Fail
            # closed without granting, keeping the
            # pending flag for a decision retry.
            if outcome_box is not None:
                outcome_box["denial_unknown"] = True
            self._reassert_denial_visibly(generation, attempt)
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        if outcome_box is not None \
                and outcome_box.get("grant_mutation_uncertain"):
            # An uncertain grant mutation changed (or may
            # have changed) visibility after the proofs
            # were built, and no re-read since has
            # verified the sealed trio: the visible grant
            # cannot prove replay grants while an earlier
            # durable denial may still govern it. Fail
            # closed without granting, keeping the flag
            # for a decision retry whose re-read can
            # supply the fresh evidence.
            outcome_box["denial_unknown"] = True
            self._reassert_denial_visibly(generation, attempt)
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        # Denial could not land visibly: the sealed trio
        # grants live and its durable seal grants on replay,
        # so the commit stands.
        return self._record_commit_stands(
            generation, attempt, target_state, target_detail,
            outcome_box)

    @classmethod
    def _classification_unresolved(cls, outcome_box):
        """True while durable-state classification is open.

        A pending classification (a completed fsync over
        an outstanding denial whose re-read classification
        was interrupted), a proven durable denial, or a
        completed denial fsync proven from shared state
        (recorded at the fsync itself, so no interrupt
        at a return or merge boundary can lose it) all
        block recording a commit: the durable state may
        deny, and committed=True must never coexist with
        either flag. An uncertain grant mutation is
        tracked separately (``grant_mutation_uncertain``):
        it revokes the grant proofs (avenues, verified
        overwrite, fsync completion) and blocks every
        shortcut that records a commit on those proofs,
        but seal-standing rests on the seal's own
        classification, so it is gated by fresh marker
        visibility instead of by this predicate.
        """
        return bool(outcome_box and (
            outcome_box.get("denial_classification_pending")
            or outcome_box.get("denial_durable")
            or cls._denial_fsync_proven(outcome_box))
            and cls._grant_fsync_proven(outcome_box)
            is None)

    @classmethod
    def _commit_recorded(cls, outcome_box):
        """True only for a commit recorded with classification closed."""
        return bool(outcome_box
                    and outcome_box.get("committed")
                    and not cls._classification_unresolved(
                        outcome_box))

    @classmethod
    def _decision_commit_recorded(cls, outcome_box):
        """True only for a recorded commit decision that is recorded.

        A ``decision="commit"`` entry is accepted as a
        commit outcome only while the commit itself is
        recorded with classification closed; a decision
        entry beside an unresolved classification (or
        with no commit recorded) is stale and must be
        re-decided, never accepted on its own.
        """
        return bool(outcome_box
                    and outcome_box.get("decision") == "commit"
                    and cls._commit_recorded(outcome_box))

    def _record_commit_stands(self, generation, attempt,
                              target_state, target_detail,
                              outcome_box):
        """Record the sealed commit as the reset outcome.

        Choke point for every commit recording in the
        decision: recording is refused while the
        durable-state classification is unresolved.
        While a classification is pending, the fallback
        classification runs instead (its confirming
        fsync plus re-read decides grant vs denial);
        callers that already resolved the classification
        clear the pending flag first, so delegation
        cannot loop. Callers recording on grant proofs
        (landing-proof, fsync completion) gate on
        ``grant_mutation_uncertain`` themselves: an
        uncertain grant mutation revokes those proofs,
        so no caller may record on them until a fresh
        re-read verifies the trio. While denial stands proven durable
        with no classification pending, the durable
        state denies and no completed fsync has
        superseded it, so recording is refused
        outright: denial is re-asserted visibly so live
        claims agree with replay, and the reset fails.
        ``committed=True`` must never coexist with
        either unresolved flag.
        """
        if outcome_box is not None \
                and type(self)._identity_proven(
                    outcome_box.get("record_dir_identity")) \
                and self._current_record_dir_identity() \
                != outcome_box.get("record_dir_identity"):
            # The directory replay follows is no longer
            # the directory this decision pinned: the
            # seal and fsync evidence describe the
            # pinned directory, so no commit may be
            # recorded from them here. The fallback
            # classification re-derives the outcome in
            # the inspected directory and fails closed
            # while the identities disagree.
            return self._fail_closed_after_unproven_commit(
                generation, attempt, target_state,
                target_detail, outcome_box,
                denial_unknown=True)
        if outcome_box is not None \
                and outcome_box.get(
                    "denial_classification_pending"):
            proven_box = type(self)._grant_fsync_proven(
                outcome_box)
            if proven_box is None:
                return self._fail_closed_after_unproven_commit(
                    generation, attempt, target_state,
                    target_detail, outcome_box,
                    denial_unknown=bool(
                        outcome_box.get("denial_unknown")))
            # A grant fsync's completion is proven
            # from shared state — its classification
            # witness was recorded before the grant
            # recording an interrupt preempted — so
            # the pending classification is resolved
            # as a grant: record the completion and
            # fall through to the commit recording.
            type(self)._record_grant_fsync_completion(
                outcome_box, proven_box)
        if outcome_box is not None \
                and (outcome_box.get("denial_durable")
                     or type(self)._denial_fsync_proven(
                         outcome_box)):
            # A completed denial fsync proven from
            # shared state refuses recording exactly
            # like the recorded durable flag: the
            # fsync persisted denial, and no grant
            # fsync completing over a verified trio
            # has superseded it.
            self._reassert_denial_visibly(generation, attempt)
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        self._generation = generation
        self._attempt = attempt
        self._max_generation = max(self._max_generation, generation)
        self._state = target_state
        self._detail = target_detail
        if outcome_box is not None:
            outcome_box["committed"] = True
        return True

    def _run_grant_mutations(self, generation, attempt,
                             target_state, target_detail):
        """Run the sealed-trio grant mutations once.

        The trio writes and the marker unlink are
        grant-side: their landings record grant avenues,
        so a later completing fsync can be classified
        against the trio it actually persisted (see
        _record_landed_mutation). A reported storage
        failure is classified by the mutation layer
        itself — proven non-landing leaves grant proof
        intact, uncertainty already revoked it — so it
        needs nothing here. An interrupt is different:
        it can preempt the mutation's own classification
        recording, so the landing is re-derived from
        the destination identity observed before the
        write (see _write_landed_by_identity_bound): a changed
        identity records the avenue the interrupted
        recording lost, an unchanged identity proves
        the write never landed and leaves proof intact,
        and an unobservable identity records the
        uncertainty that revokes proof until a re-read
        verifies the trio. The marker unlink re-derives
        the same way from marker presence.
        """
        side_local = type(self)._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        side_local.side = "grant"
        try:
            for path, avenue, write in (
                    (self._init_marker_path, "init",
                     lambda: self._write_init_marker(
                         generation, attempt=attempt)),
                    (self._state_path, "state",
                     lambda: self._write_state_record(
                         target_state, target_detail,
                         generation=generation, attempt=attempt)),
                    (self._commit_record_path, "commit",
                     lambda: self._write_commit_record(
                         generation, attempt=attempt, sealed=True))):
                # Snapshots inside the mutation's guard:
                # an interrupt delivered at a snapshot
                # leaves the identity unknown (and the
                # proof snapshot absent, so no revocation
                # is undone on its word) and the write
                # still runs — a snapshot failure must
                # never skip this or the remaining grant
                # mutations.
                before = (("unknown", ""), "unknown")
                sink = None
                snapshot = None
                try:
                    try:
                        before = type(self) \
                            ._bound_dest_identity(path)
                    except BaseException:
                        before = (("unknown", ""), "unknown")
                    try:
                        sink = type(self) \
                            ._active_ambiguity_sink()
                        snapshot = type(self) \
                            ._snapshot_grant_proofs(sink)
                    except BaseException:
                        snapshot = None
                    try:
                        write()
                    except (OSError, SupervisorError,
                            BaseException):
                        # The mutation layer classified a
                        # reported failure itself; an interrupt
                        # may have preempted that recording.
                        # Either way the destination identity
                        # settles the landing: proven landed
                        # records the avenue and undoes any
                        # revocation this mutation's uncertain
                        # classification caused, proven not
                        # landed undoes it without the avenue,
                        # and unobservable identity leaves the
                        # revocation standing (recording the
                        # uncertainty when the mutation layer
                        # could not).
                        try:
                            landed = type(self) \
                                ._write_landed_by_identity_bound(
                                    before, path)
                        except BaseException:
                            landed = None
                        if landed is True:
                            type(self)._restore_grant_proofs(
                                sink, snapshot, avenue,
                                dir_identity=before[0])
                        elif landed is False:
                            type(self)._restore_grant_proofs(
                                sink, snapshot)
                        else:
                            type(self) \
                                ._record_uncertain_mutation()
                except BaseException:
                    # A second interrupt preempted the
                    # mutation's re-derivation or fold:
                    # record the uncertainty (best effort)
                    # and continue with the remaining
                    # mutations.
                    try:
                        type(self)._record_uncertain_mutation()
                    except BaseException:
                        pass
            for _ in range(2):
                # Pin the record directory for the
                # unlink: the marker-absent avenue is
                # recorded only when the absence is
                # proven inside the pinned directory,
                # and the avenue carries that directory's
                # identity, so an unlink landing in a
                # replacement directory never completes
                # the grant avenue set for the directory
                # the decision stamped (see
                # _grant_avenues_proof).
                pin = None
                pins_before = None
                try:
                    pins_before = \
                        type(self)._pin_stack_snapshot()
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                    # Descriptor-relative: the removal
                    # cannot land in a replacement
                    # directory (see _unlink_record).
                    os.unlink(
                        self._quarantine_marker_path.name,
                        dir_fd=pin["fd"])
                    in_dir = type(self) \
                        ._dest_identity_in_dir(
                            pin["fd"],
                            self._quarantine_marker_path.name)
                    if in_dir is None:
                        type(self)._record_landed_mutation(
                            "marker_absent",
                            dir_identity=type(self)
                            ._dir_identity(
                                pin["fd"],
                                self._state_path.parent))
                        break
                    if in_dir == "unknown":
                        type(self) \
                            ._record_uncertain_mutation()
                    # A marker still present in the
                    # pinned directory proves the unlink
                    # did not land there: the retry may
                    # still remove it.
                except FileNotFoundError:
                    # The marker is provably absent, but
                    # recording that avenue can itself be
                    # interrupted, and an exception raised
                    # inside this handler is not caught by
                    # the adjacent BaseException handler:
                    # guard the recording, and on failure
                    # record the uncertainty and let the
                    # loop retry the unlink and its
                    # recording instead of escaping. The
                    # absence must also hold inside the
                    # pinned directory: absence at a
                    # replaced path proves nothing about
                    # the pinned directory's marker.
                    try:
                        in_dir = type(self) \
                            ._dest_identity_in_dir(
                                pin["fd"],
                                self._quarantine_marker_path
                                .name)
                        if in_dir is None:
                            type(self) \
                                ._record_landed_mutation(
                                    "marker_absent",
                                    dir_identity=type(self)
                                    ._dir_identity(
                                        pin["fd"],
                                        self._state_path
                                        .parent))
                            break
                        if in_dir == "unknown":
                            type(self) \
                                ._record_uncertain_mutation()
                    except BaseException:
                        try:
                            type(self) \
                                ._record_uncertain_mutation()
                        except BaseException:
                            pass
                except BaseException:
                    try:
                        # Re-derive inside the pinned
                        # directory: absence at a replaced
                        # path is some other directory's
                        # marker state and never completes
                        # this avenue.
                        identity = type(self) \
                            ._dest_identity_in_dir(
                                pin["fd"],
                                self._quarantine_marker_path
                                .name)
                        if identity is None:
                            type(self)._record_landed_mutation(
                                "marker_absent",
                                dir_identity=type(self)
                                ._dir_identity(
                                    pin["fd"],
                                    self._state_path.parent))
                            break
                        if identity == "unknown":
                            type(self) \
                                ._record_uncertain_mutation()
                        # A marker still present proves the
                        # unlink did not land: grant proof
                        # built before it stands, and the
                        # retry may still remove it.
                    except BaseException:
                        try:
                            type(self) \
                                ._record_uncertain_mutation()
                        except BaseException:
                            pass
                finally:
                    if pins_before is not None:
                        type(self)._release_pin_bounded(pin, pins_before)
        finally:
            side_local.side = previous_side

    def _reassert_trio_durably(self, generation, attempt,
                               target_state, target_detail):
        """Rewrite the sealed trio and fsync it; classify the sync.

        Mutations land with directory fsyncs deferred, and
        no directory fsync runs until a re-read verifies
        the sealed trio visible (the same discipline as
        _reassert_sealed_commit): a write that fails
        part-way must never let a completing fsync persist
        a partial trio behind a commit reported as
        standing. Returns "durable" when the verified
        trio's fsync completes, "clean_failure" when
        the trio stood visible and every sync attempt
        cleanly reports failure (proving these syncs
        persisted nothing, so the pre-existing durable
        state still governs replay and live claims
        agree with it), "denial_durable" when the trio
        cannot land but readable denial is fsynced
        durable instead, "denial_visible" when the
        rounds exhaust with readable denial standing
        visibly but unproven durable (live claims deny
        while the durable seal may govern replay, so
        no commit may stand), "unresolved" when the
        rounds exhaust without the trio ever verified
        visible (reads failing: visibility unproven
        either way, so no commit may stand on a clean
        failure that never observed the trio), and
        "ambiguous" when an interrupt leaves completion
        indistinguishable from non-completion. When
        reads fail, no fsync runs against the
        unverified directory state and the mutations
        retry. Verification reads are
        descriptor-relative under a pin taken before
        them, and the confirming fsync syncs that same
        pin: a pathname read could verify one
        directory's trio while the fsync persists
        another's.
        """
        deferred = type(self)._dir_fsync_deferred
        ambiguous = False
        denial_visible = False
        for _round in range(3):
            deferred.depth = getattr(deferred, "depth", 0) + 1
            try:
                self._run_grant_mutations(
                    generation, attempt, target_state,
                    target_detail)
            finally:
                deferred.depth -= 1
            pin = None
            pins_before = None
            try:
                pins_before = type(self)._pin_stack_snapshot()
                try:
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                except BaseException:
                    continue
                try:
                    visible_state, _ = self._load_state(
                        dir_fd=pin["fd"])
                except BaseException:
                    visible_state = None
                if visible_state == target_state \
                    and self._generation == generation \
                    and self._attempt == attempt \
                    and not self._records_unreadable:
                    # Proven grant overwrite (see
                    # _reassert_sealed_commit): record it in
                    # the decision's shared box. The re-read
                    # is fresh evidence after any uncertain
                    # grant mutation, so it also clears that
                    # uncertainty.
                    sink = type(self)._active_ambiguity_sink()
                    if sink is not None:
                        sink.update({
                            "grant_overwrite_verified": True,
                            "grant_mutation_uncertain": False,
                        })
                    box = {"landed": False, "durable": False}
                    # The fsync box is shared into the outcome
                    # before the fsync runs: _fsync_dir records
                    # completion into it at the fsync itself,
                    # so the completion fact lives in shared
                    # state the moment it is established, not
                    # in a later statement an interrupt can
                    # preempt. The finally below then folds
                    # the completion into the outcome flags
                    # before anything else runs, and the
                    # caller's exception handler consults the
                    # shared box directly (see
                    # _reassert_recorded).
                    if sink is not None:
                        sink["grant_fsync_box"] = box
                    type(self)._durability_box_local.box = box
                    # The round's pin governs the trio
                    # fsync: it syncs the directory the
                    # re-read just verified, even when
                    # the path is replaced during the
                    # fsync.
                    try:
                        for _ in range(3):
                            try:
                                self._fsync_dir(self._state_path.parent)
                                break
                            except BaseException:
                                if box["durable"]:
                                    break
                    finally:
                        if box["durable"] and sink is not None:
                            # The completing fsync persisted the
                            # verified trio: any pending
                            # classification resolves as a
                            # durable grant, and an earlier
                            # proven denial is superseded.
                            # Recorded here, at the fsync
                            # boundary, so no interruptible
                            # statement stands between the
                            # completed fsync and its record.
                            type(self) \
                                ._record_grant_fsync_completion(
                                    sink, box)
                        type(self)._durability_box_local.box = None
                    # "durable" requires the fsync to have
                    # synced the pinned directory replay
                    # follows: a completion stamped for a
                    # replaced directory persisted some
                    # other directory's state, so the trio's
                    # durability is unproven — ambiguous,
                    # never a clean failure (these syncs
                    # may have persisted the trio in the
                    # directory they reached) and never
                    # durable.
                    if self._box_sync_proven(box, sink):
                        return "durable"
                    if box["durable"] or box.get("unknown"):
                        return "ambiguous"
                    return "clean_failure"
                if visible_state == "quarantined" \
                        and not self._records_unreadable:
                    denial_visible = True
                    # The trio did not land (a write failed);
                    # readable denial stands instead. A
                    # completed fsync now proves that denial
                    # durable, and the caller raises over it
                    # consistently; an uncompleted one retries
                    # the mutations. The re-read just verified
                    # visible denial, so the box carries that
                    # confirmation into the fsync: its
                    # completion records durable denial in
                    # shared state at the fsync itself.
                    box = {"landed": False, "durable": False,
                           "denial_confirmed_visible": True}
                    type(self)._durability_box_local.box = box
                    # The round's pin governs the denial
                    # fsync: it syncs the directory whose
                    # denial was just verified visible; a
                    # completion for a replaced directory
                    # proves no denial here and retries as
                    # ambiguous.
                    try:
                        self._fsync_dir(self._state_path.parent)
                        if self._box_sync_proven(
                                box,
                                type(self)
                                ._active_ambiguity_sink()):
                            return "denial_durable"
                        ambiguous = True
                        continue
                    except BaseException:
                        if self._box_sync_proven(
                                box,
                                type(self)
                                ._active_ambiguity_sink()):
                            return "denial_durable"
                        if box.get("unknown") \
                                or box["durable"]:
                            ambiguous = True
                        continue
                    finally:
                        type(self)._durability_box_local.box = None
                # Reads fail: visibility is unproven either
                # way. Retry the mutations and reads; no fsync
                # runs against an unverified directory state.
            finally:
                if pins_before is not None:
                    type(self)._release_pin_bounded(pin, pins_before)
        if denial_visible:
            # The rounds exhausted with readable denial
            # standing (the marker removal kept
            # failing) and no sync proved it durable:
            # the visible state denies while the
            # durable seal may still govern replay.
            # That divergence is not a clean failure —
            # a clean failure means the trio stood
            # visible and only its syncs failed, so
            # the durable seal and live claims agree.
            # Here success would report a commit over
            # a record the next process denies.
            return "denial_visible"
        if ambiguous:
            return "ambiguous"
        # Reads failing does not by itself leave
        # visibility unproven: a complete identity-
        # bound grant-avenue landing proof with the
        # marker proven absent in the stamped
        # directory proves the trio stands visible
        # without a re-read, and no sync ran against
        # it — the durable seal still governs replay
        # and live claims agree with it. That is a
        # clean failure. A marker standing (or
        # unobservable) in the stamped directory
        # proves the opposite and stays unresolved.
        sink = type(self)._active_ambiguity_sink()
        if sink is not None:
            self._stamp_record_dir_identity(sink)
            avenues_complete, _seq = type(self) \
                ._grant_avenues_proof(sink)
            if avenues_complete and type(self) \
                    ._decision_dest_identity(
                        self._quarantine_marker_path,
                        sink) is None:
                return "clean_failure"
        # The rounds exhausted without the trio ever
        # verified visible and without readable denial:
        # reads kept failing, so visibility is unproven
        # either way and no sync ran against the
        # unverified state. That is not a clean failure
        # — a clean failure means the trio stood
        # visible and only its syncs failed, so the
        # durable seal and live claims agree. Here the
        # marker may stand over the trio the reads
        # cannot see, and a commit would report success
        # over a record the next process denies.
        return "unresolved"

    def _reassert_denial_visibly(self, generation, attempt):
        """Best-effort visible denial after an ambiguous trio fsync."""
        side_local = type(self)._mutation_side_local
        previous_side = getattr(side_local, "side", None)
        side_local.side = "denial"
        try:
            try:
                self._write_quarantine_marker(
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains quarantined",
                    generation=generation, attempt=attempt)
            except BaseException:
                pass
            try:
                if self._evidence_record_count() > 1:
                    self._unlink_record(self._commit_record_path)
            except BaseException:
                pass
        finally:
            side_local.side = previous_side

    def _sealed_trio_verified(self, generation, attempt,
                              target_state, outcome_box=None):
        """Whether the sealed trio stands verified visible.

        Positive evidence only, sampled descriptor-
        relative under a pin: the commit record present,
        readable, sealed, and bound to this generation
        and attempt; the init and state records agreeing
        with it (the state record carrying the target
        state); the quarantine marker absent; and the
        pinned directory still the one at the record
        path (and the decision's stamped directory, when
        one is stamped). A missing or unreadable commit
        record — a rollback unlink re-assertion could
        not repair — verifies nothing, however absent
        the marker reads.
        """
        pin = None
        pins_before = None
        try:
            pins_before = type(self)._pin_stack_snapshot()
            try:
                pin = type(self)._pin_dir(
                    self._state_path.parent)
            except BaseException:
                return False
            pin_identity = type(self)._dir_identity(
                pin["fd"], self._state_path.parent)
            if not type(self)._identity_proven(pin_identity):
                return False
            if not type(self)._pin_path_identity_matches(
                    pin, self._state_path.parent):
                return False
            if outcome_box is not None:
                stamped = outcome_box.get(
                    "record_dir_identity")
                if type(self)._identity_proven(stamped) \
                        and stamped != pin_identity:
                    return False
            commit_status, commit_generation, \
                commit_attempt, commit_sealed = \
                self._read_commit_record(dir_fd=pin["fd"])
            if commit_status != "ok" or not commit_sealed \
                    or commit_generation != generation \
                    or commit_attempt != attempt:
                return False
            init_status, init_generation, init_attempt = \
                self._read_init_marker(dir_fd=pin["fd"])
            if init_status != "ok" \
                    or init_generation != generation \
                    or init_attempt != attempt:
                return False
            state_status, raw, state_generation, \
                state_attempt = self._read_state_record(
                    dir_fd=pin["fd"])
            if state_status != "ok" \
                    or state_generation != generation \
                    or state_attempt != attempt \
                    or raw.get("state") != target_state:
                return False
            marker_status, _detail, _generation = \
                self._read_quarantine_marker(dir_fd=pin["fd"])
            return marker_status == "absent"
        except BaseException:
            return False
        finally:
            if pins_before is not None:
                type(self)._release_pin_bounded(pin, pins_before)

    def _sealed_trio_landing_proven(self, generation, attempt,
                                    outcome_box=None):
        """Whether landing proof verifies the sealed trio.

        The reads-fail counterpart of
        _sealed_trio_verified: every grant avenue
        landed in the decision's stamped directory
        (avenue recordings bind generation and attempt,
        so the commit avenue is this attempt's sealed
        commit), the quarantine marker is proven
        absent there, and the commit record is proven
        present there. A rollback commit unlink that
        re-assertion could not repair fails both the
        avenue proof and the presence check, so this
        never stands in for a missing commit record.
        """
        if outcome_box is None:
            return False
        self._stamp_record_dir_identity(outcome_box)
        avenues_complete, _seq = type(self) \
            ._grant_avenues_proof(outcome_box)
        if not avenues_complete:
            return False
        if type(self)._decision_dest_identity(
                self._quarantine_marker_path,
                outcome_box) is not None:
            return False
        return isinstance(
            type(self)._decision_dest_identity(
                self._commit_record_path, outcome_box),
            tuple)

    def _reassert_sealed_commit(self, generation, attempt,
                                target_state, target_detail,
                                outcome_box=None, denial_unknown=False):
        """Best-effort: make the committed sealed trio visible again.

        Used when a post-seal rollback could not be made
        durable, so the commit stands as the reset outcome: a
        rollback that landed visibly but whose directory fsyncs
        failed must not leave live claims denying over a reset
        reported successful. Rewriting the attempt trio and
        unlinking the marker re-asserts the commit; every step
        is best-effort because the outcome is already decided —
        no failure here may convert the committed reset back
        into a raise.

        Returns True when the commit stands (the sealed trio
        is visible and its confirming fsync completes, or the
        seal is confirmed landed and no denial fsync is
        ambiguous). Returns False when a readable re-read
        shows denial and a directory fsync succeeds, proving
        the denial durable after all — for example the seal
        never landed and the fsynced unsealed record is the
        visible denial — and when the trio is never verified
        visible while the seal itself is unconfirmed (commit
        reads fail): recording a commit then would report
        success over a record that may be the unsealed
        denial. In both False cases the caller raises,
        keeping reset outcome and grant outcome in agreement.

        Every re-assertion mutation lands with its directory
        fsync deferred, and no directory fsync is attempted
        until a re-read verifies the sealed trio visible: a
        directory fsync persists every pending directory
        change, so fsyncing after an early re-assertion write
        (for example the init rewrite) would make a
        still-visible partial rollback durable, and the
        remaining mutations landing visibly afterwards would
        mask that durable denial behind a reported success
        whose reboot replay denies. With fsyncs deferred, a
        successful fsync can only persist the verified sealed
        trio, and a failed one leaves the pre-re-assertion
        durable state — the fsynced seal — untouched. When
        reads fail, no fsync is attempted at all: fsyncing an
        unverified directory state could persist the partial
        rollback the reads cannot see.
        """
        deferred = type(self)._dir_fsync_deferred
        # Ambiguity recorded by earlier syncs of this same
        # reset decision (the shared outcome box, updated at
        # the fsync itself) carries into every round and
        # every retry; a fresh local must never lose it.
        self._stamp_record_dir_identity(outcome_box)
        denial_unknown = denial_unknown or bool(
            outcome_box and outcome_box.get("denial_unknown"))
        for _round in range(3):
            deferred.depth = getattr(deferred, "depth", 0) + 1
            try:
                self._run_grant_mutations(
                    generation, attempt, target_state,
                    target_detail)
            finally:
                deferred.depth -= 1
            pin = None
            pins_before = None
            try:
                pins_before = type(self)._pin_stack_snapshot()
                try:
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                except BaseException:
                    continue
                try:
                    visible_state, _ = self._load_state(
                        dir_fd=pin["fd"])
                except BaseException:
                    visible_state = None
                if visible_state == target_state \
                        and self._generation == generation \
                        and self._attempt == attempt \
                        and not self._records_unreadable:
                    # The re-read verifies the sealed trio
                    # visible: record the proven grant overwrite
                    # in shared state, so attempt-wide denial
                    # accounting stops charging denial mutations
                    # landed before this verification (a denial
                    # landing after it clears the flag again).
                    # The re-read is fresh evidence after any
                    # uncertain grant mutation, so it also
                    # clears that uncertainty.
                    if outcome_box is not None:
                        outcome_box.update({
                            "grant_overwrite_verified": True,
                            "grant_mutation_uncertain": False,
                        })
                    # The sealed trio is verified visible; only now
                    # may a directory fsync run, so its success
                    # persists the grant. Success requires that
                    # fsync to actually complete (recorded in the
                    # box at the fsync itself): a visible trio whose
                    # confirming fsync fails is not replay-durable
                    # — an earlier rollback fsync may have completed
                    # and made denial the durable state — so
                    # reporting success would diverge from reboot
                    # replay. On an unproven fsync the commit fails
                    # closed instead: denial is re-asserted visibly
                    # and the caller raises, so live claims deny
                    # and replay follows the denial whenever its
                    # fsync (or the earlier rollback fsync) in fact
                    # completed.
                    box = {"landed": False, "durable": False}
                    # The fsync box is shared into the outcome
                    # before the fsync runs: _fsync_dir records
                    # completion into it at the fsync itself,
                    # so the completion fact lives in shared
                    # state the moment it is established, not
                    # in a later statement an interrupt can
                    # preempt. The finally below folds the
                    # completion into the outcome flags before
                    # anything else runs, and the caller's
                    # exception handler consults the shared
                    # box directly (see _reassert_recorded).
                    if outcome_box is not None:
                        outcome_box["grant_fsync_box"] = box
                    type(self)._durability_box_local.box = box
                    # The round's pin governs the trio
                    # fsync: it syncs the directory the
                    # re-read just verified, even when
                    # the path is replaced during the
                    # fsync.
                    try:
                        for _ in range(3):
                            try:
                                self._fsync_dir(self._state_path.parent)
                                break
                            except BaseException:
                                if box["durable"]:
                                    break
                    finally:
                        if box["durable"] and outcome_box is not None:
                            # The completing fsync persisted the
                            # verified trio: any pending
                            # classification resolves as a
                            # durable grant, and an earlier
                            # proven denial is superseded.
                            # Recorded here, at the fsync
                            # boundary, so no interruptible
                            # statement stands between the
                            # completed fsync and its record.
                            type(self) \
                                ._record_grant_fsync_completion(
                                    outcome_box, box)
                        type(self)._durability_box_local.box = None
                    # Without a completed fsync, the commit may
                    # stand on the seal alone only when the seal
                    # is confirmed landed and no denial fsync is
                    # ambiguous; an unconfirmed seal (commit
                    # reads failing) settles nothing, so the
                    # fail-closed fallback classifies the synced
                    # state by re-reading instead. A pending
                    # denial classification (a completed fallback
                    # fsync over an outstanding attempt denial
                    # whose durable-state classification was
                    # interrupted) likewise routes to the
                    # fallback: standing on the seal would skip
                    # the re-read that decides grant vs denial.
                    seal_confirmed = outcome_box is not None \
                        and outcome_box.get("state") == "landed"
                    classification_unresolved = \
                        self._classification_unresolved(outcome_box)
                    # A completed fsync counts only when it
                    # synced the pinned directory replay
                    # follows: a completion stamped for a
                    # replaced directory persisted some
                    # other directory's state, so the trio's
                    # durability is unproven and the commit
                    # may not stand on it — nor on the seal
                    # alone while the directory at the path
                    # is not the pinned one. Both cases
                    # route to the fallback classification.
                    fsync_proven = self._box_sync_proven(
                        box, outcome_box)
                    inspected_agrees = outcome_box is None \
                        or not type(self)._identity_proven(
                            outcome_box.get(
                                "record_dir_identity")) \
                        or self._current_record_dir_identity() \
                        == outcome_box.get("record_dir_identity")
                    if not fsync_proven and (denial_unknown
                                                or box.get("unknown")
                                                or classification_unresolved
                                                or not seal_confirmed
                                                or box["durable"]
                                                or not inspected_agrees):
                        return self._fail_closed_after_unproven_commit(
                            generation, attempt, target_state,
                            target_detail, outcome_box,
                            denial_unknown=bool(
                                denial_unknown or box.get("unknown")
                                or box["durable"]))
                    if fsync_proven and outcome_box is not None:
                        # The completing fsync persisted the
                        # verified trio: any pending
                        # classification resolves as a durable
                        # grant, and an earlier proven denial
                        # is superseded by the fsynced trio.
                        type(self)._record_grant_fsync_completion(
                            outcome_box, box)
                    elif outcome_box is not None:
                        # Standing on the seal beside a grant
                        # fsync proven from shared state (an
                        # earlier fallback fsync whose grant
                        # recording was preempted): record
                        # that completion so no stale denial
                        # flag stands beside the commit.
                        proven_box = type(self) \
                            ._grant_fsync_proven(outcome_box)
                        if proven_box is not None:
                            type(self) \
                                ._record_grant_fsync_completion(
                                    outcome_box, proven_box)
                    self._generation = generation
                    self._attempt = attempt
                    self._max_generation = max(
                        self._max_generation, generation)
                    self._state = target_state
                    self._detail = target_detail
                    # Record the committed outcome in shared state
                    # before returning: an interrupt at this call's
                    # return boundary must not leave the caller
                    # believing the commit never stood.
                    if outcome_box is not None:
                        outcome_box["committed"] = True
                    return True
                if visible_state == "quarantined" \
                        and not self._records_unreadable:
                    # Denial is readable. A completed fsync now
                    # proves it durable and the caller raises; an
                    # uncompleted one retries the mutations, whose
                    # landing was evidently incomplete. Completion
                    # is recorded in the box at the fsync itself:
                    # an interrupt delivered before the fsync runs
                    # proves nothing and retries, exactly like a
                    # reported fsync failure, while an interrupt
                    # at or after completion proves durable denial
                    # like a clean return. The re-read just
                    # verified visible denial, so the box carries
                    # that confirmation into the fsync: its
                    # completion records durable denial in shared
                    # state at the fsync itself, before the
                    # outcome assignments below can be preempted.
                    box = {"landed": False, "durable": False,
                           "denial_confirmed_visible": True}
                    type(self)._durability_box_local.box = box
                    # The round's pin governs the denial
                    # fsync: it syncs the directory whose
                    # denial was just verified visible;
                    # the completion proves durable denial
                    # only when the synced directory is
                    # the pinned one replay follows — a
                    # fsync of a replaced directory proves
                    # nothing here and retries as
                    # ambiguous.
                    try:
                        self._fsync_dir(self._state_path.parent)
                        if self._box_sync_proven(box, outcome_box):
                            if outcome_box is not None:
                                outcome_box["denial_durable"] = True
                                outcome_box[
                                    "denial_fsync_dir_identity"] = \
                                    outcome_box.get(
                                        "record_dir_identity")
                                outcome_box[
                                    "denial_classification_pending"] = False
                            return False
                        denial_unknown = True
                        if outcome_box is not None:
                            outcome_box["denial_unknown"] = True
                        continue
                    except SupervisorError:
                        if self._box_sync_proven(box, outcome_box):
                            if outcome_box is not None:
                                outcome_box["denial_durable"] = True
                                outcome_box[
                                    "denial_fsync_dir_identity"] = \
                                    outcome_box.get(
                                        "record_dir_identity")
                                outcome_box[
                                    "denial_classification_pending"] = False
                            return False
                        if box.get("unknown") or box["durable"]:
                            # Syncing visible denial was ambiguous:
                            # that fsync may have completed and
                            # made denial the durable state. The
                            # ambiguity is sticky across rounds —
                            # a later round may report success
                            # only after a confirming fsync
                            # completes over the verified trio —
                            # and across retries of this same
                            # reset, so it is recorded in shared
                            # state, not only in this frame.
                            denial_unknown = True
                            if outcome_box is not None:
                                outcome_box["denial_unknown"] = True
                        continue
                    except BaseException:
                        if self._box_sync_proven(box, outcome_box):
                            if outcome_box is not None:
                                outcome_box["denial_durable"] = True
                                outcome_box[
                                    "denial_fsync_dir_identity"] = \
                                    outcome_box.get(
                                        "record_dir_identity")
                                outcome_box[
                                    "denial_classification_pending"] = False
                            return False
                        if box.get("unknown") or box["durable"]:
                            denial_unknown = True
                            if outcome_box is not None:
                                outcome_box["denial_unknown"] = True
                        continue
                    finally:
                        type(self)._durability_box_local.box = None
                # Reads fail (or the re-read was interrupted):
                # visibility is unproven either way. Retry the
                # mutations and reads; no fsync runs against an
                # unverified directory state.
            finally:
                if pins_before is not None:
                    type(self)._release_pin_bounded(pin, pins_before)
        if denial_unknown \
                or self._classification_unresolved(outcome_box):
            # Rounds exhausted with an ambiguous denial fsync
            # outstanding, or with a denial classification
            # still unresolved (pending from an interrupted
            # fallback classification, or denial already
            # proven durable): a rollback (or denial-sync)
            # fsync may have completed, so replay may deny
            # while the trio was never verified durable.
            # Standing on the landed seal here would record
            # a commit beside the unresolved flag; fail
            # closed through the fallback classification
            # instead, whose confirming fsync and re-read
            # decide grant vs denial.
            return self._fail_closed_after_unproven_commit(
                generation, attempt, target_state,
                target_detail, outcome_box,
                denial_unknown=denial_unknown)
        # Standing on the seal requires the trio itself
        # verified visible, sampled bound to its
        # directory: marker absence alone proves
        # nothing — a rollback commit unlink that
        # re-assertion could not repair leaves the
        # marker absent and the commit record missing,
        # and a fresh process denies on the missing
        # record however landed the seal once was.
        trio_verified = self._sealed_trio_verified(
            generation, attempt, target_state, outcome_box) \
            or self._sealed_trio_landing_proven(
                generation, attempt, outcome_box)
        if not trio_verified:
            # Rounds exhausted without the trio verified
            # visible: denial may still stand (an
            # uncertain grant-side marker unlink left
            # the marker over the trio), a rollback
            # landing may stand unrepaired (the commit
            # record missing), or reads may simply keep
            # failing. Standing on the seal would
            # report success while live claims deny.
            # The fallback classification decides by
            # the durable state instead (its fsync
            # persists the visible state, and its
            # re-read classifies exactly that state).
            return self._fail_closed_after_unproven_commit(
                generation, attempt, target_state,
                target_detail, outcome_box,
                denial_unknown=denial_unknown)
        if outcome_box is not None:
            # The verified trio is itself the seal
            # classification: a sealed, agreeing trio
            # visible in the stamped directory proves
            # the seal rename landed there.
            outcome_box["state"] = "landed"
        if outcome_box is None \
                or outcome_box.get("state") != "landed":
            # Rounds exhausted without ever verifying the
            # sealed trio visible (reads fail) and without a
            # confirmed landed seal: the unreadable commit
            # record may be the unsealed denial, so
            # recording a commit would report success over
            # it while live claims deny. Fail closed; the
            # caller raises. A confirmed landed seal is the
            # one case where unreadable re-reads still leave
            # the commit standing (the seal governs replay,
            # and live claims grant once reads recover).
            self._state = "quarantined"
            self._detail = ("operator reset could not durably clear "
                            "quarantine evidence; world remains "
                            "quarantined")
            return False
        if outcome_box is not None:
            # A grant fsync proven from shared state
            # (an earlier fallback fsync whose grant
            # recording was preempted) supersedes any
            # stale denial flag beside this commit.
            proven_box = type(self)._grant_fsync_proven(
                outcome_box)
            if proven_box is not None:
                type(self)._record_grant_fsync_completion(
                    outcome_box, proven_box)
        self._generation = generation
        self._attempt = attempt
        self._max_generation = max(self._max_generation, generation)
        self._state = target_state
        self._detail = target_detail
        if outcome_box is not None:
            outcome_box["committed"] = True
        return True

    def _reassert_recorded(self, generation, attempt,
                           target_state, target_detail,
                           outcome_box=None, denial_unknown=False):
        """Re-assert the sealed commit, deciding by recorded outcome.

        _reassert_sealed_commit records its outcome in
        ``outcome_box`` before returning (``committed`` when
        the commit stands, ``denial_durable`` when it proves
        denial durable). An interrupt at its return boundary
        therefore still decides by the recorded outcome
        instead of propagating past the caller's outcome rule.
        An interrupt delivered before re-assertion records
        anything (at its entry lines) retries the idempotent
        re-assertion instead of abandoning the commit over a
        visible-but-undurable rollback whose durable replay
        grants.
        """
        self._stamp_record_dir_identity(outcome_box)
        pending = None
        for _ in range(3):
            try:
                # Re-read the shared ambiguity flag on every
                # attempt: an interrupted attempt may have
                # recorded ambiguity (at its fsync itself)
                # that the original argument predates, and
                # the retry must carry it forward until a
                # confirming fsync completes.
                carried = denial_unknown or bool(
                    outcome_box
                    and outcome_box.get("denial_unknown"))
                result = self._reassert_sealed_commit(
                    generation, attempt, target_state, target_detail,
                    outcome_box, denial_unknown=carried)
                if result and outcome_box is not None \
                        and type(self)._identity_proven(
                            outcome_box.get(
                                "record_dir_identity")) \
                        and self._current_record_dir_identity() \
                        != outcome_box.get(
                            "record_dir_identity"):
                    # The directory replay follows is no
                    # longer the pinned one: the recorded
                    # commit describes the pinned
                    # directory, so it cannot stand here.
                    # Clear the recording and let the
                    # fallback classification decide in
                    # the inspected directory.
                    outcome_box["committed"] = False
                    return self._fail_closed_after_unproven_commit(
                        generation, attempt, target_state,
                        target_detail, outcome_box,
                        denial_unknown=True)
                if result and outcome_box is not None \
                        and not self._commit_recorded(outcome_box):
                    # A success return is a commit only
                    # when the commit is recorded with
                    # classification closed. Beside a
                    # pending classification it is never a
                    # recorded commit: clear the recording
                    # and let the fallback classification
                    # decide. Beside a denial already
                    # proven durable (no classification
                    # pending) the durable state denies,
                    # so the success cannot stand: clear
                    # the recording and fail.
                    outcome_box["committed"] = False
                    if outcome_box.get("denial_durable") \
                            and not outcome_box.get(
                                "denial_classification_pending"):
                        return False
                    return self._fail_closed_after_unproven_commit(
                        generation, attempt, target_state,
                        target_detail, outcome_box,
                        denial_unknown=carried)
                return result
            except BaseException as exc:
                if outcome_box is not None:
                    if type(self)._identity_proven(
                            outcome_box.get(
                                "record_dir_identity")) \
                            and self._current_record_dir_identity() \
                            != outcome_box.get(
                                "record_dir_identity"):
                        # The directory replay follows
                        # is no longer the pinned one:
                        # a commit recorded for the
                        # pinned directory — however
                        # completely — cannot stand
                        # here, on the interrupt path
                        # exactly as on normal return.
                        # Clear the recording and let
                        # the fallback classification
                        # decide in the inspected
                        # directory.
                        outcome_box["committed"] = False
                        return self \
                            ._fail_closed_after_unproven_commit(
                                generation, attempt,
                                target_state, target_detail,
                                outcome_box,
                                denial_unknown=True)
                    if self._commit_recorded(outcome_box):
                        return True
                    grant_box = type(self) \
                        ._grant_fsync_proven(outcome_box)
                    if grant_box is not None \
                            and type(self)._identity_proven(
                                outcome_box.get(
                                    "record_dir_identity")) \
                            and self._current_record_dir_identity() \
                            != outcome_box.get(
                                "record_dir_identity"):
                        # The grant fsync persisted the
                        # pinned directory, but replay now
                        # follows a replacement: the
                        # commit cannot be recorded from
                        # the pinned directory's proof.
                        # The fallback classification
                        # decides in the inspected
                        # directory instead.
                        outcome_box["committed"] = False
                        return self \
                            ._fail_closed_after_unproven_commit(
                                generation, attempt,
                                target_state, target_detail,
                                outcome_box,
                                denial_unknown=True)
                    if grant_box is not None:
                        # A grant fsync completed over the
                        # verified trio — recorded into
                        # shared state at the fsync itself —
                        # but an interrupt preempted the
                        # commit recording. The durable
                        # state is the grant trio, so any
                        # denial flag still standing is
                        # stale: supersede it and record
                        # the commit exactly as the success
                        # path would have.
                        type(self) \
                            ._record_grant_fsync_completion(
                                outcome_box, grant_box)
                        self._generation = generation
                        self._attempt = attempt
                        self._max_generation = max(
                            self._max_generation, generation)
                        self._state = target_state
                        self._detail = target_detail
                        outcome_box["committed"] = True
                        return True
                    if outcome_box.get("committed"):
                        # Recorded beside an unresolved
                        # classification: not a commit.
                        # Clear it and retry; re-assertion
                        # routes to the fallback
                        # classification.
                        outcome_box["committed"] = False
                    elif outcome_box.get("denial_durable"):
                        return False
                pending = exc
        raise pending

    def _decide_reset_failure(self, outcome_box):
        """Decide a failed reset's outcome by durable state.

        Returns True when the sealed commit stands (reset
        reports success) and False when the failure must
        propagate (claims deny). The decision is recorded in
        ``outcome_box["decision"]`` before returning, and the
        method is idempotent — restore and re-assertion may
        run again — so a caller whose decision attempt was
        interrupted (including inside the failure handler
        itself) can simply run it again instead of raising
        over a record whose durable state may grant.

        The outcome box doubles as the decision's ambiguity
        sink for the whole decision: _fsync_dir records
        fsync ambiguity into it at the fsync itself and
        clears it on completion, so ambiguity survives every
        interrupted return and every retry of this same
        reset until a confirming fsync completes.
        """
        sink_local = type(self)._ambiguity_sink_local
        previous_sink = getattr(sink_local, "box", None)
        sink_local.box = outcome_box
        self._stamp_record_dir_identity(outcome_box)
        outcome_box.setdefault("denial_unknown_dirs", set())
        outcome_box.setdefault("denial_landed", False)
        outcome_box.setdefault("grant_overwrite_verified", False)
        outcome_box.setdefault("grant_avenues", set())
        outcome_box.setdefault("grant_overwrite_landed", False)
        outcome_box.setdefault("grant_fsync_completed", False)
        outcome_box.setdefault("denial_fsync_completed", False)
        outcome_box.setdefault("grant_mutation_uncertain", False)
        outcome_box.setdefault("grant_event_seq", 0)
        outcome_box.setdefault("grant_avenues_complete_seq", 0)
        outcome_box.setdefault("grant_verified_box", {})
        outcome_box["denial_unknown"] = bool(
            outcome_box.get("denial_unknown")
            or outcome_box["denial_unknown_dirs"])
        try:
            return self._decide_reset_failure_inner(outcome_box)
        finally:
            sink_local.box = previous_sink

    def _classify_seal_with_retries(self, outcome_box,
                                    generation, attempt):
        """Classify the seal, retrying inconclusive checks.

        The rename box shared at seal time is consulted
        first: its fsync stamped durable on the fsync's
        own line, so a durable landed seal is proven
        even when an interrupt preempted every
        classification statement after the sync. That
        proof samples directory identity, and a
        transient sampling failure (a stat error, an
        interrupt converted to an unknown identity)
        must not settle the classification as unknown
        while rollback is about to erase the evidence:
        inconclusive rounds retry — resampling the
        proof and re-reading the commit record
        descriptor-relative under a fresh pin — until
        the classification is conclusive or the rounds
        exhaust. Only exhaustion leaves "unknown".
        """
        rename_box = outcome_box.get("seal_rename_box")
        # The seal attempt's own bound directory
        # governs seal classification: the decision
        # stamp may legitimately name the directory
        # replay follows for denial avenues, but the
        # seal's evidence describes the directory
        # the attempt bound, and only that
        # directory's commit record may classify it.
        stamped = outcome_box.get("seal_dir_identity")
        if not type(self)._identity_proven(stamped) \
                and rename_box is not None:
            # A seal attempt ran with a shared
            # rename box but bound no directory at
            # entry (its deciding load could not
            # sample an identity): the attempt's
            # own evidence — the directory its
            # rename landed in, else the directory
            # its fsync synced — is the only
            # directory its classification may
            # describe. A decision stamp sampled
            # from the path after the attempt never
            # becomes seal evidence for an attempt
            # it did not bind: it could name a
            # replacement whose commit record
            # classifies that directory's seal, not
            # this one. With neither record proven
            # the classification stays inconclusive.
            stamped = type(self)._box_landing_dir(
                rename_box)
            if stamped is None and type(self) \
                    ._identity_proven(
                        rename_box.get(
                            "fsync_dir_identity")):
                stamped = rename_box[
                    "fsync_dir_identity"]
            if stamped is not None:
                outcome_box["seal_dir_identity"] = stamped
        if not type(self)._identity_proven(stamped) \
                and rename_box is None:
            stamped = outcome_box.get(
                "record_dir_identity")
        if not type(self)._identity_proven(stamped) \
                and rename_box is None:
            # The stamp's sampling failed transiently
            # (a stat error at decision entry): recover
            # it from evidence already bound to the
            # decision — the identity the deciding
            # load inspected — never from a fresh path
            # sample, which could name a replacement
            # the decision never inspected. With no
            # bound evidence the stamp stays unproven
            # and every round below stays inconclusive.
            recovered = None
            if type(self)._identity_proven(
                    self._inspected_dir_identity):
                recovered = self._inspected_dir_identity
            if recovered is not None:
                outcome_box["record_dir_identity"] = \
                    recovered
                stamped = recovered
        for _round in range(3):
            # A conclusive classification recorded in
            # shared state is authoritative: a round
            # that recorded "landed" or "not_landed"
            # and was then interrupted before its
            # caller received the result must not be
            # substituted with "unknown" here — the
            # durable record already decided, and
            # raising over it would diverge from
            # replay. Conclusive states publish only
            # under the identity guard below, so the
            # recorded state always describes the
            # decision's directory.
            recorded = outcome_box.get("state")
            if recorded in ("landed", "not_landed"):
                return recorded
            if rename_box is not None \
                    and type(self)._box_landed(rename_box) \
                    and self._box_sync_proven(
                        rename_box, outcome_box):
                outcome_box["state"] = "landed"
                outcome_box["durable"] = True
                return "landed"
            # Cleanup is registered before the pin
            # is acquired, so no interrupt point
            # exists between acquisition and cleanup
            # registration: an interrupt delivered
            # as _pin_dir returns — after its entry
            # is registered, before the assignment
            # lands — still releases the pin (the
            # finally reclaims the orphaned entry
            # the acquisition registered) before
            # the round retries, exactly as in seal
            # recovery. A stranded pin's descriptor
            # would otherwise be adopted by a later
            # same-thread sync after the path moved.
            pin = None
            pins_before = None
            try:
                pin_stack = getattr(
                    type(self)._pinned_dir_local,
                    "stack", None)
                pins_before = list(pin_stack) \
                    if pin_stack else []
                try:
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                except BaseException:
                    continue
                try:
                    pin_identity = type(self) \
                        ._dir_identity(
                            pin["fd"],
                            self._state_path.parent)
                    if not type(self)._identity_proven(
                            stamped) \
                            or pin_identity != stamped:
                        # The pin names a replacement
                        # — or the decision's stamped
                        # identity is unproven, so no
                        # pin can be shown to name the
                        # decision's directory at
                        # all: its commit record
                        # classifies some other
                        # directory's seal, never this
                        # decision's. Inconclusive;
                        # retry. A later decision
                        # attempt re-stamps while the
                        # stamp stays unknown.
                        continue
                    seal_state = self._confirm_seal(
                        generation, attempt, outcome_box,
                        dir_fd=pin["fd"],
                        publish_guard=lambda: type(self)
                        ._pin_path_identity_matches(
                            pin, self._state_path.parent)
                        and type(self)._dir_identity(
                            pin["fd"],
                            self._state_path.parent)
                        == stamped)
                except BaseException:
                    recorded = outcome_box.get("state")
                    if recorded in ("landed",
                                    "not_landed"):
                        return recorded
                    seal_state = "unknown"
            finally:
                type(self)._release_pin_bounded(
                    pin, pins_before)
            if seal_state != "unknown":
                return seal_state
        recorded = outcome_box.get("state")
        if recorded in ("landed", "not_landed"):
            return recorded
        return "unknown"

    def _decide_reset_failure_inner(self, outcome_box):
        seal_state = outcome_box["state"]
        new_generation = outcome_box["generation"]
        attempt = outcome_box["attempt"]
        committed_generation = outcome_box["committed_generation"]
        committed_attempt = outcome_box["committed_attempt"]
        target_state = outcome_box["target_state"]
        target_detail = outcome_box["target_detail"]
        self._generation = committed_generation
        self._attempt = committed_attempt
        self._max_generation = max(self._max_generation,
                                   new_generation)
        # The rollback outcome is recorded in shared state
        # before restore returns: an interrupt at restore's
        # return boundary must not skip the post-seal rule
        # below (seal reassertion), so the decision consults
        # the recorded outcome whenever the call itself is
        # interrupted. The recorded durable_denial is
        # proven-only — set solely from completed fsyncs — so
        # consulting it after an interrupt is exact.
        seal_inconclusive = False
        if seal_state == "unknown":
            # Classify the seal before any rollback
            # mutation runs: rollback unlinks the
            # commit record, and a seal classified only
            # afterwards reads as missing — hiding a
            # durable seal the rollback's own failed
            # syncs never persisted over, so the
            # decision would raise over the trio
            # replay grants. Inconclusive checks retry
            # (see _classify_seal_with_retries); a
            # classification still inconclusive after
            # the retries preserves the commit record
            # through rollback, so the evidence the
            # classification needs is never erased
            # while it is still needed.
            seal_state = self._classify_seal_with_retries(
                outcome_box, new_generation, attempt)
            seal_inconclusive = seal_state == "unknown"
            if seal_inconclusive:
                outcome_box[
                    "seal_classification_inconclusive"] = True
                outcome_box["denial_unknown"] = True
        restore_box = {"restored": False,
                       "durable_denial": False,
                       "denial_unknown": False,
                       "completed": False}
        try:
            _restored, durable_denial = \
                self._restore_quarantine_visibility(
                    "operator reset could not durably clear "
                    "quarantine evidence; world remains "
                    "quarantined",
                    new_generation, attempt, committed_attempt,
                    restore_box,
                    preserve_commit=seal_inconclusive)
        except BaseException:
            _restored = restore_box["restored"]
            durable_denial = restore_box["durable_denial"]
        # A completed rollback fsync recorded its
        # proof in this shared outcome at the fsync
        # itself, so the decision consults it
        # directly: an interrupt preempting the
        # restore caller's tuple merge, its guard
        # assignment, or its outcome fold loses only
        # the local fold, never the proof. The
        # caller merge remains as belt-and-braces;
        # the decision never depends on it.
        if type(self)._denial_fsync_proven(outcome_box):
            durable_denial = True
            outcome_box["denial_durable"] = True
            outcome_box["denial_fsync_dir_identity"] = \
                outcome_box.get("record_dir_identity")
        # Restore's recorded durable_denial is trusted
        # only while shared proof confirms it for the
        # directory replay follows: the denial fsync
        # proof must hold for the pinned identity, and
        # the directory now at the record path must
        # still be that directory. A restore fold
        # claiming durability from a fsync of a
        # replaced directory — or a replacement
        # landing after restore — leaves the rollback
        # unproven, and the post-seal rule below
        # re-asserts the commit instead of raising
        # over a record replay may grant.
        if durable_denial and not (
                type(self)._denial_fsync_proven(outcome_box)
                and self._current_record_dir_identity()
                == outcome_box.get("record_dir_identity")):
            durable_denial = False
            outcome_box["denial_unknown"] = True
        if restore_box["denial_unknown"]:
            # Fold restore's ambiguity into shared state:
            # retries of this decision re-read it from the
            # outcome box (the fsync sink already recorded
            # it there at each ambiguous sync; this fold
            # keeps the two in agreement on every path).
            outcome_box["denial_unknown"] = True
        if seal_state == "unknown":
            # The seal rename's effect was never classified
            # (commit reads failed at seal time). Re-read
            # the commit record now: only a confirmed landed
            # seal may enter the post-seal rule below. If
            # reads still fail, the seal stays unproven and
            # the failure propagates — an unreadable commit
            # record must never yield a recorded commit,
            # because the record may be the unsealed denial
            # the failed rename left behind.
            seal_state = self._classify_seal_with_retries(
                outcome_box, new_generation, attempt)
            if seal_state == "unknown":
                # Still inconclusive after retries with
                # the commit record preserved: the
                # evidence survives for a later decision
                # retry, and this decision fails closed
                # without guessing either way.
                outcome_box["denial_unknown"] = True
        if seal_state == "landed" and not durable_denial:
            # Post-seal outcome rule: the rollback denial is
            # not proven durable — storage rejected the
            # restore mutations, or every restore directory
            # fsync failed, so replaying the last durable
            # directory state could resurrect the sealed trio.
            # The sealed commit is then the durable outcome:
            # it stands, its visibility is re-asserted over
            # any visible-but-undurable rollback, and reset
            # reports success. Raising here would raise over
            # a record claims may grant. The re-assertion
            # returns False only when it proves denial durable
            # after all (a readable denial plus a completed
            # directory fsync) or when the trio can never be
            # verified while the seal stays unconfirmed, in
            # which cases the failure propagates consistently
            # below.
            if self._reassert_recorded(
                    new_generation, attempt,
                    target_state, target_detail, outcome_box,
                    denial_unknown=bool(
                        outcome_box.get("denial_unknown"))) \
                    and self._commit_recorded(outcome_box):
                # A commit decision is recorded only for
                # a commit recorded with classification
                # closed; a success return without that
                # recording falls through to the raise
                # decision instead of being accepted.
                outcome_box["decision"] = "commit"
                return True
        if seal_state in ("pre_seal", "not_landed") \
                and not durable_denial:
            # Pre-commit safety net: a sealed, agreeing
            # attempt trio can only be visible if a seal rename
            # landed despite the classification; if restore
            # could not re-deny it durably, the commit stands
            # rather than raising over a grantable record. An
            # unreadable re-read proves nothing, but pre-seal
            # the durable record (marker asserted, or the
            # fsynced unsealed commit) already denies, so the
            # failure propagates.
            try:
                visible_state, _ = self._load_state()
            except BaseException:
                visible_state = None
            if visible_state == target_state \
                    and self._generation == new_generation \
                    and self._attempt == attempt \
                    and not self._records_unreadable:
                # The read just proved the seal rename
                # landed (a sealed, agreeing trio is
                # visible): record the classification so
                # re-assertion's seal gate sees the same
                # evidence.
                outcome_box["state"] = "landed"
                if self._reassert_recorded(
                        new_generation, attempt,
                        target_state, target_detail, outcome_box,
                        denial_unknown=bool(
                            outcome_box.get("denial_unknown"))) \
                        and self._commit_recorded(outcome_box):
                    outcome_box["decision"] = "commit"
                    return True
        self._state = "quarantined"
        self._detail = ("operator reset could not durably clear "
                        "quarantine evidence; world remains "
                        "quarantined")
        outcome_box["decision"] = "raise"
        return False

    def _persist_state_inner(self, *, clear_quarantine=False,
                             repair_init=False, initialize=False,
                             outcome_box=None):
        # Bind this step's mutations to the directory the
        # deciding load inspected: a pin naming any other
        # directory fails closed (see _pin_matches_expected).
        # The reset failure decision clears the binding
        # before it runs — its denial avenues must land in
        # the directory replay follows now, under the
        # decision's stamped-identity folds.
        local = type(self)._expected_dir_identity_local
        previous = getattr(local, "identity", None)
        local.identity = self._inspected_dir_identity
        try:
            return self._persist_state_inner_body(
                clear_quarantine=clear_quarantine,
                repair_init=repair_init, initialize=initialize,
                outcome_box=outcome_box)
        finally:
            local.identity = previous

    def _persist_state_inner_body(self, *, clear_quarantine=False,
                                  repair_init=False,
                                  initialize=False,
                                  outcome_box=None):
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
            #      rename leaves the unsealed record denying. An
            #      interrupt delivered from the rename itself is
            #      classified by a confirmation re-read; when
            #      reads also fail, the outcome is decided by
            #      rollback durability (below), never by guessing
            #      whether the rename landed.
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
            # reset failure it must deny claims.
            # After the commit point the outcome is decided by
            # durable state, not by fallible verification reads:
            # a post-seal failure (a verification read returning
            # EIO, an interrupt in the final re-read) rolls back
            # only when the rollback denial is proven durable —
            # an avenue completed with its directory fsync, so
            # replaying the last durable directory state still
            # denies. When rollback durability cannot be proven
            # (storage rejecting restore mutations, or every
            # restore directory fsync failing), the sealed commit
            # is the durable outcome: the commit stands, its
            # visibility is re-asserted, and reset reports
            # success. Reset therefore raises exactly when
            # claims deny — live and after reboot replay — and
            # reports success exactly when the sealed commit may
            # grant; it never raises over a grantable record.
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
            # "pre_seal" until the seal is attempted; then the
            # _seal_commit_record classification ("landed",
            # "not_landed", "unknown") decides whether a failure
            # is a pre-commit rollback or a post-commit outcome.
            # The classification lives in a box the seal updates
            # in place before returning: an interrupt delivered
            # as the seal call returns — before the result can
            # be unpacked into a local — must not leave the
            # handler reading a stale "pre_seal" over a durable
            # seal that already grants. The box is the caller's
            # outcome box when one is supplied, and the attempt
            # parameters are recorded into it up front: if this
            # handler itself is interrupted before deciding,
            # the caller (operator_reset) can still run the
            # outcome decision from the recorded state instead
            # of raising over a possibly grantable record.
            seal_box = outcome_box if outcome_box is not None else {}
            seal_box["state"] = "pre_seal"
            seal_box["durable"] = False
            seal_state = "pre_seal"
            seal_box["generation"] = new_generation
            seal_box["attempt"] = attempt
            seal_box["committed_generation"] = committed_generation
            seal_box["committed_attempt"] = committed_attempt
            seal_box["target_state"] = target_state
            seal_box["target_detail"] = target_detail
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
                    # Pin the record directory before
                    # the confirmation read: the read
                    # and the confirming fsync must
                    # describe one directory. A read by
                    # pathname followed by a pin could
                    # confirm the commit in one
                    # directory and sync its
                    # replacement, proceeding past the
                    # durability step on evidence from
                    # two directories.
                    # A pin that cannot even be
                    # acquired — the path gone or
                    # replaced by a non-directory —
                    # confirms nothing about the
                    # original directory, so the
                    # original write error stands:
                    # the pin's own ENOENT/ENOTDIR
                    # must not replace it as the
                    # failure the decision carries.
                    pin = None
                    pins_before = None
                    try:
                        pins_before = \
                            type(self)._pin_stack_snapshot()
                        try:
                            pin = type(self)._pin_dir(
                                self._state_path.parent)
                        except OSError:
                            pin = None
                        if pin is None:
                            raise
                        if not type(self) \
                                ._pin_matches_expected(
                                    pin,
                                    self._state_path.parent):
                            raise
                        commit_status, commit_generation, \
                            commit_attempt, _ = \
                            self._read_commit_record(
                                dir_fd=pin["fd"])
                        if commit_status != "ok" \
                                or commit_generation \
                                != new_generation \
                                or commit_attempt != attempt:
                            raise
                        if not type(self) \
                                ._pin_path_identity_matches(
                                    pin,
                                    self._state_path.parent):
                            raise
                        self._fsync_dir(self._state_path.parent)
                        # The confirming fsync synced
                        # the pinned directory; it
                        # confirms this attempt only
                        # while the record path still
                        # names that directory. A path
                        # replaced during the fsync
                        # leaves the confirmation
                        # describing a directory replay
                        # no longer follows, so the
                        # original write error re-raises
                        # instead of proceeding to the
                        # marker unlink on evidence from
                        # two directories.
                        if not type(self) \
                                ._pin_path_identity_matches(
                                    pin,
                                    self._state_path.parent):
                            raise
                    finally:
                        if pins_before is not None:
                            type(self)._release_pin_bounded(
                                pin, pins_before)
                # Pin the record directory across the
                # marker unlink and its fsync, so the
                # fsync persists the unlink in the
                # directory it landed in even when the
                # path is replaced between them.
                pin = None
                pins_before = None
                try:
                    pins_before = \
                        type(self)._pin_stack_snapshot()
                    pin = type(self)._pin_dir(
                        self._state_path.parent)
                    if not type(self) \
                            ._pin_matches_expected(
                                pin,
                                self._state_path.parent):
                        raise SupervisorError(
                            "record directory replaced "
                            "since inspection; reset "
                            "marker unlink refused")
                    try:
                        # Descriptor-relative (see
                        # _unlink_record): the removal
                        # lands in the pinned directory
                        # even when the path is replaced
                        # before it runs.
                        os.unlink(
                            self._quarantine_marker_path
                            .name,
                            dir_fd=pin["fd"])
                    except FileNotFoundError:
                        pass
                    self._fsync_dir(self._state_path.parent)
                finally:
                    if pins_before is not None:
                        type(self)._release_pin_bounded(pin, pins_before)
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
                # may the commit record become claimable. The box
                # enters "unknown" before the attempt so every
                # interrupt from here on is decided by the
                # post-seal rule.
                seal_box["state"] = "unknown"
                seal_state, _seal_durable, seal_error = \
                    self._seal_commit_record(new_generation, attempt,
                                             seal_box)
                if seal_state == "not_landed":
                    # The seal definitively did not take effect:
                    # the unsealed record denies durably, so the
                    # failure propagates through the pre-commit
                    # rollback path.
                    raise seal_error
                if seal_state == "unknown":
                    # The seal rename's effect cannot be
                    # confirmed because reads fail. Propagate the
                    # seal failure itself into the post-seal
                    # outcome rule below, which decides by
                    # rollback durability.
                    raise seal_error
                # The seal landed. From here the outcome is
                # decided by durable state: the verification
                # re-read may confirm the commit, but its failure
                # — EIO, or an interrupt in the read — must not
                # by itself convert the commit into a raise. A
                # verification failure goes to the post-seal
                # outcome rule in the handler below.
                state, _ = self._load_state()
                if state != self._state \
                        or self._generation != new_generation \
                        or self._attempt != attempt \
                        or self._records_unreadable:
                    if seal_error is not None:
                        # The seal landed through an interrupt:
                        # carry the interrupt itself into the
                        # outcome decision, so a decision to
                        # raise propagates it unchanged.
                        raise seal_error
                    raise SupervisorError(
                        "operator reset commit could not be verified "
                        "under the host lock")
                # The sealed commit is verified. Record the
                # committed outcome in shared state before this
                # call returns, so an interrupt delivered at
                # any return boundary above the caller — this
                # function's, _persist_state's, _transition's —
                # still reports the committed reset instead of
                # raising over the grantable record. The
                # recording is refused beside an unresolved
                # denial classification (committed=True must
                # never coexist with one): that case enters
                # the durable-state decision below instead.
                if self._classification_unresolved(outcome_box):
                    raise SupervisorError(
                        "operator reset commit verified beside an "
                        "unresolved denial classification")
                if outcome_box is not None:
                    outcome_box["committed"] = True
            except BaseException:
                # Decide the outcome by durable state, retrying
                # the decision itself past single interrupts:
                # an interrupt inside this handler — at its
                # first lines, during restore, before
                # re-assertion — must not abandon the decision
                # and raise over a record whose durable state
                # may grant. The decision records itself in
                # the outcome box; if this handler is
                # interrupted before any decision is recorded,
                # operator_reset runs the same decision from
                # the recorded attempt state. The inspected-
                # identity binding ends here: denial avenues
                # must land in the directory replay follows
                # now, governed by the decision's stamped
                # identity folds, not by the identity the
                # failed attempt inspected.
                type(self)._expected_dir_identity_local.identity \
                    = None
                if self._run_reset_decision(seal_box):
                    # The commit was already verified (or the
                    # decision found it stands) and recorded in
                    # shared state; an interrupt arriving after
                    # that recording must not roll it back.
                    return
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
        # Carry the scanned generation into every rewrite: a
        # malformed record's parseable generation (for example a
        # malformed state at generation 9 beside a valid
        # generation-0 commit) entered _max_generation at load,
        # and rewriting the state at the committed generation
        # during quarantine persistence would erase it, letting
        # the next reset reuse generation 1 instead of advancing
        # past 9. A claim-path rewrite therefore never decreases
        # the generation any record carries. In a grantable trio
        # the scan maximum equals the committed generation, so
        # leased/running/idle transitions are unaffected.
        generation = max(self._generation, self._max_generation)
        # An unreadable record's generation is hidden from the
        # scan (a transient EIO on a generation-9 state record
        # scans as generation 0), so rewriting that record here
        # would erase the hidden generation and let the next
        # reset reuse it. Never rewrite a record the last load
        # could not read: denial is asserted through the
        # records that are readable (the quarantine marker,
        # when it can be read), and the unreadable record
        # itself keeps failing closed until reads recover,
        # when its preserved generation re-enters the scan.
        unreadable = getattr(self, "_unreadable_records", None)
        if unreadable is None:
            # No load has classified the records yet; if the
            # coarse flag says unreadable, preserve every
            # record rather than guess which one hides a
            # generation.
            unreadable = frozenset(
                ("init", "quarantine", "commit", "state")) \
                if getattr(self, "_records_unreadable", False) \
                else frozenset()
        if "init" not in unreadable and (
                repair_init or not self._init_marker_path.exists()):
            # repair_init is operator-reset only: a corrupt init marker
            # otherwise reports quarantined forever with no repair path.
            self._write_init_marker(generation)
        if self._state == "quarantined" and "quarantine" not in unreadable:
            self._write_quarantine_marker(self._detail,
                                          generation=generation)
        if "state" not in unreadable:
            self._write_state_record(self._state, self._detail,
                                     generation=generation)

    def _transition(self, state, detail, *, clear_quarantine=False,
                    repair_init=False, outcome_box=None):
        self._state = state
        self._detail = detail
        try:
            self._persist_state(clear_quarantine=clear_quarantine,
                                repair_init=repair_init,
                                outcome_box=outcome_box)
        except SupervisorError:
            raise
        except OSError as exc:
            raise SupervisorError(
                f"supervisor state could not be persisted: {exc}") from exc

    def _release_lock_retry(self, token):
        """Release the flock, retrying past the helper's own boundaries.

        _release_lock already retries release entry/return
        interrupts; this wrapper additionally retries an
        interrupt delivered at _release_lock's own entry or
        return boundary, so callers in guard-critical regions
        need no bare try of their own around the call.

        Returns True when this token's hold is fully
        released (or was never this token's to release).
        False means the retry budgets expired with the hold
        still registered — descriptor identity verification
        keeps failing — and the caller must surface the
        incomplete release distinctly instead of reporting
        success with the flock held.
        """
        for _ in range(2):
            try:
                if self._release_lock(token):
                    return True
            except BaseException:
                pass
        return not self._lock.owns(token)

    def _run_reset_decision(self, outcome_box):
        """Run the reset failure decision, retrying past interrupts.

        Returns True when the commit stands. The decision
        records itself in the outcome box; an interrupt
        delivered before any decision is recorded retries the
        idempotent decision instead of abandoning it.
        """
        for _ in range(3):
            try:
                if self._classification_unresolved(outcome_box) \
                        and (outcome_box.get("committed")
                             or outcome_box.get("decision")
                             == "commit"):
                    # A commit recorded beside an unresolved
                    # classification is not a commit: clear
                    # the stale recording and let the
                    # decision classify the durable state.
                    outcome_box["committed"] = False
                    outcome_box.pop("decision", None)
                if self._commit_recorded(outcome_box) \
                        or self._decision_commit_recorded(outcome_box):
                    return True
                if self._decide_reset_failure(outcome_box):
                    return True
                return False
            except BaseException:
                if self._commit_recorded(outcome_box) \
                        or self._decision_commit_recorded(outcome_box):
                    return True
                if outcome_box.get("decision") == "raise":
                    return False
        return bool(self._commit_recorded(outcome_box)
                    or self._decision_commit_recorded(outcome_box))

    def _reset_finally_guard(self, outcome_box, token, token_box,
                             result):
        """Last-resort reset outcome guard, run from operator_reset's finally.

        If no result was produced, run any unrecorded
        durable-state decision under the flock, free the
        flock, and report the committed outcome when the
        commit stands; a decided raise (or a pre-decision
        failure) re-raises the propagating exception
        unchanged. An interrupt that escapes operator_reset's
        handler entirely therefore still cannot strand the
        flock or raise over a grantable record.
        """
        if result is not None:
            return result
        _HostLock._token_box_local.box = None
        held_token = token if token is not None \
            else _box_token(token_box)
        if not self._commit_recorded(outcome_box) \
                and outcome_box.get("decision") != "raise" \
                and "generation" in outcome_box \
                and held_token is not None:
            self._run_reset_decision(outcome_box)
        released = True
        if held_token is not None:
            released = self._release_lock_retry(held_token)
        released = released and not self._lock.held
        if self._commit_recorded(outcome_box) \
                or self._decision_commit_recorded(outcome_box):
            if not released:
                # The reset committed but the flock could
                # not be verifiably released: surface the
                # incomplete release distinctly instead of
                # reporting success with the flock held.
                # Record the incomplete release so lock
                # observations retry it independently of
                # token liveness, and drop this frame's
                # token references first: a caller retaining
                # the exception must not pin the token (and
                # the flock) alive through its traceback.
                self._lock.mark_release_incomplete(held_token)
                token = None
                held_token = None
                raise ReleaseIncompleteError(
                    "operator reset committed but the flock "
                    "could not be released (descriptor "
                    "identity verification failing); hold "
                    "registration retained for reap") from None
            return {"state": self._state,
                    "detail": self._detail,
                    "lock_held": self._lock.held}
        # sys.exception() exists only on Python 3.11+; the
        # package supports 3.10, where exc_info is the
        # equivalent source for the propagating exception.
        propagating = sys.exception() if hasattr(sys, "exception") \
            else sys.exc_info()[1]
        if propagating is not None:
            if self._lock.held:
                self._lock.mark_release_incomplete(held_token)
            token = None
            held_token = None
            raise propagating
        return {"state": self._state,
                "detail": self._detail,
                "lock_held": self._lock.held}

    def _release_lock(self, token):
        """Release the flock, retrying past single interrupts.

        ``_HostLock.release`` is itself retry-safe once its
        body runs, but an interrupt delivered at the call
        boundary never enters the body. Every supervisor
        release path therefore retries until this token's
        hold is verifiably released, so no single interrupt
        — at release entry, at the unlock, or at the close
        — can leave a committed or abandoned path returning
        with the flock held. A stale token owns nothing and
        completes immediately.

        Returns False when the retry budget expires with
        the hold still registered to this token: descriptor
        identity verification keeps failing (for example
        persistent EIO), the descriptor was never verifiably
        closed, and the flock stays held. The registration
        is retained — a later release retry, token-death
        reaping, or observation-driven reaping of a
        recorded incomplete release frees it once identity
        checks succeed — but callers must not report
        ordinary success over an incomplete release.
        """
        for _ in range(3):
            try:
                self._lock.release(token)
            except BaseException:
                pass
            if not self._lock.owns(token):
                return True
        return not self._lock.owns(token)

    def status(self):
        with self._mutex:
            self._drain_reap_pending()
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
            self._drain_reap_pending()
            if self._lock.held:
                raise LeaseUnavailable("this supervisor already holds a lease")
            # The flock serializes cooperating contenders; persisted state
            # is only trusted when read under it. The token box is
            # filled inside acquire() before it returns, so an
            # interrupt between the flock succeeding and the
            # assignment below still leaves the cleanup handler
            # the token it needs to release the flock. The guard
            # covers the whole handoff through Lease
            # construction: the lease is built inside it and
            # recorded in shared state (the ``lease`` local the
            # handler consults) before any return, so an
            # interrupt during construction releases the flock,
            # and an interrupt at this call's return boundary
            # drops the lease and its token with it, abandoning
            # the hold (see _HostLock._token_died).
            token_box = {}
            _HostLock._token_box_local.box = token_box
            token = None
            lease = None
            try:
                token = self._lock.acquire()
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
                if not type(self)._identity_proven(
                        self._inspected_dir_identity):
                    # The load read a grantable trio but
                    # could not prove which directory it
                    # read: a grant mutation could land in
                    # a directory no inspection ever saw.
                    # Deny, durably, like any other
                    # unproven state.
                    self._transition(
                        "quarantined",
                        "record directory identity unproven "
                        "at lease grant; failing closed")
                    raise QuarantinedError(
                        "record directory identity unproven; "
                        "failing closed")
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
                lease = Lease(self, inspection, binding, token)
                # Pending-slot delivery (see _HostLock.acquire):
                # an interrupt at this return event bypasses
                # the handler below, so no strong lease/token
                # reference may remain in this frame's locals
                # for a retained traceback to pin.
                self._pending_lease = lease
                lease = None
                token = None
                return self._take_pending_lease()
            except BaseException:
                _HostLock._token_box_local.box = None
                held_token = token if token is not None \
                    else _box_token(token_box)
                if held_token is not None:
                    self._release_lock(held_token)
                # Drop strong lease/token references from this
                # frame before propagating, so a traceback the
                # caller retains cannot pin an undelivered
                # lease's flock alive.
                lease = None
                token = None
                self._pending_lease = None
                raise
            _HostLock._token_box_local.box = None

    def _take_pending_lease(self):
        lease = self._pending_lease
        self._pending_lease = None
        return lease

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
        outcome_box = {"committed": False}
        token_box = {}
        try:
            return self._operator_reset_body(
                note, outcome_box, token_box)
        except BaseException as body_error:
            # Cross-frame outermost guard: an interrupt
            # delivered at the body's finally lines (its
            # try line included, which its own handler
            # does not cover) escapes every handler in
            # that frame. This wrapper frame's handler
            # still catches it: a verified commit
            # recorded in shared state reports success
            # instead of raising over grantable records;
            # anything else re-raises unchanged. The
            # whole outcome decision — the recorded-
            # outcome read, the branch on it, the release,
            # and the return — runs inside one protected
            # loop: an interrupt delivered at any of those
            # lines is absorbed and the recorded outcome
            # re-read, so a recorded commit always returns
            # success with the flock released, and no
            # branch line sits outside the protection. An
            # interrupt before any commit is recorded
            # re-raises the body's error unchanged — the
            # loop reaches that decision on its first
            # uninterrupted read. A committed reset whose
            # flock cannot be verifiably released raises
            # ReleaseIncompleteError instead of success.
            committed = False
            while True:
                try:
                    committed = bool(
                        self._commit_recorded(outcome_box)
                        or self._decision_commit_recorded(outcome_box))
                    if not committed:
                        held_token = _box_token(token_box)
                        if held_token is not None:
                            self._release_lock_retry(held_token)
                        if self._lock.held:
                            self._lock.mark_release_incomplete(held_token)
                        held_token = None
                        raise body_error
                    _HostLock._token_box_local.box = None
                    held_token = _box_token(token_box)
                    released = held_token is None or \
                        self._release_lock_retry(held_token)
                    released = released and not self._lock.held
                    if not released:
                        # Record the incomplete release for
                        # observation-driven reaping, and
                        # drop token references before
                        # raising so a retained traceback
                        # cannot pin the token alive.
                        self._lock.mark_release_incomplete(held_token)
                        held_token = None
                        body_error = None
                        raise ReleaseIncompleteError(
                            "operator reset committed but the "
                            "flock could not be released "
                            "(descriptor identity verification "
                            "failing); hold registration "
                            "retained for reap") from None
                    return {"state": self._state,
                            "detail": self._detail,
                            "lock_held": self._lock.held}
                except ReleaseIncompleteError:
                    held_token = None
                    body_error = None
                    raise
                except BaseException:
                    # Re-read the recorded outcome inside the
                    # handler: an interrupt delivered at the
                    # read above must not lose a commit the
                    # shared state already recorded.
                    try:
                        committed = bool(
                            self._commit_recorded(outcome_box)
                            or self._decision_commit_recorded(
                                outcome_box))
                    except BaseException:
                        continue
                    if committed:
                        # Commit recorded: absorb and retry
                        # the release/return until it lands.
                        continue
                    raise

    def _operator_reset_body(self, note, outcome_box, token_box):
        with self._mutex:
            if self._lock.held:
                raise SupervisorError("cannot reset while this supervisor holds a lease")
            # The token box is filled inside acquire() before it
            # returns, and the outcome box is filled inside the
            # reset persistence before it returns: an interrupt
            # at either return boundary must neither strand the
            # flock nor convert a committed reset into a raise.
            _HostLock._token_box_local.box = token_box
            token = None
            result = None
            try:
              token = self._lock.acquire()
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
                  clear_quarantine=True, repair_init=True,
                  outcome_box=outcome_box)
              # The reset committed under the flock.
              # Post-commit reporting is best-effort and runs
              # inside this guard: an interrupt or read
              # failure in the release or the status re-read
              # after unlock must not convert a committed
              # reset into a raise over a grantable record.
              # The release retries past single interrupts
              # (entry, unlock, close) so the flock is freed
              # before the outcome is reported — a committed
              # reset never returns with the flock still
              # held — and the handler below reports the
              # committed outcome from in-memory state.
              _HostLock._token_box_local.box = None
              if not self._release_lock_retry(token):
                  # Committed, but the flock is still held:
                  # descriptor identity verification keeps
                  # failing. Surface the incomplete release
                  # distinctly; the handler below re-checks
                  # it on the same rule. Record the
                  # incomplete release for observation-driven
                  # reaping and drop the token reference
                  # first, so a retained traceback cannot
                  # pin the token alive.
                  self._lock.mark_release_incomplete(token)
                  token = None
                  raise ReleaseIncompleteError(
                      "operator reset committed but the flock "
                      "could not be released (descriptor "
                      "identity verification failing); hold "
                      "registration retained for reap") from None
              result = self.status()
              return result
            except BaseException:
              _HostLock._token_box_local.box = None
              held_token = token if token is not None \
                  else _box_token(token_box)
              if not self._commit_recorded(outcome_box) \
                      and outcome_box.get("decision") != "raise" \
                      and "generation" in outcome_box \
                      and held_token is not None:
                  # The reset persistence was interrupted
                  # before its failure decision was recorded
                  # (for example inside its handler): run the
                  # same durable-state decision here, under
                  # the flock, from the recorded attempt
                  # state, instead of raising over a record
                  # whose durable state may grant.
                  self._run_reset_decision(outcome_box)
              released = True
              if held_token is not None:
                  # The flock must be free before any outcome
                  # is reported from this handler.
                  released = self._release_lock_retry(held_token)
              # A token dropped while scrubbing (above)
              # leaves held_token None here; the lock's own
              # report decides: a registration still held
              # after the release attempt (and its reap)
              # is an incomplete release, never a success.
              released = released and not self._lock.held
              if self._commit_recorded(outcome_box) \
                      or self._decision_commit_recorded(outcome_box):
                  if not released:
                      # Committed, but the flock could not
                      # be verifiably released: surface the
                      # incomplete release distinctly instead
                      # of reporting success with the flock
                      # held. Record it for
                      # observation-driven reaping and drop
                      # token references first.
                      self._lock.mark_release_incomplete(held_token)
                      token = None
                      held_token = None
                      raise ReleaseIncompleteError(
                          "operator reset committed but the "
                          "flock could not be released "
                          "(descriptor identity verification "
                          "failing); hold registration "
                          "retained for reap") from None
                  # The reset committed durably and the outcome
                  # was recorded in shared state before the
                  # interrupted call returned: report the
                  # committed reset from in-memory state
                  # instead of raising over the grantable
                  # record.
                  result = {"state": self._state,
                            "detail": self._detail,
                            "lock_held": self._lock.held}
                  return result
              # The failure propagates: if the flock is
              # still held (release budgets expired), record
              # the incomplete release so observations reap
              # it without waiting for the token to die, and
              # drop token references so the retained
              # traceback cannot pin it alive.
              if self._lock.held:
                  self._lock.mark_release_incomplete(held_token)
              token = None
              held_token = None
              raise
            finally:
              try:
                  return self._reset_finally_guard(
                      outcome_box, token, token_box, result)
              except BaseException:
                  # An interrupt at the guard's entry must
                  # not convert a verified commit into a
                  # raise over grantable records: release
                  # the flock and report the recorded
                  # committed outcome.
                  if self._commit_recorded(outcome_box) \
                          or self._decision_commit_recorded(outcome_box):
                      held_token = _box_token(token_box)
                      released = held_token is None or \
                          self._release_lock_retry(held_token)
                      released = released and not self._lock.held
                      if not released:
                          self._lock.mark_release_incomplete(held_token if held_token is not None else token)
                          token = None
                          held_token = None
                          raise ReleaseIncompleteError(
                              "operator reset committed but "
                              "the flock could not be released "
                              "(descriptor identity "
                              "verification failing); hold "
                              "registration retained for reap") \
                              from None
                      return {"state": self._state,
                              "detail": self._detail,
                              "lock_held": self._lock.held}
                  if self._lock.held:
                      self._lock.mark_release_incomplete(held_token if held_token is not None else token)
                  token = None
                  held_token = None
                  raise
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
            self._release_lock(lease._lock_token)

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
        """Snapshot an exact Fraction as a new built-in Fraction.

        Only an exact ``Fraction`` (``type(value) is Fraction``)
        is accepted. A subclass is refused outright: even
        Fraction's own property getters resolve the backing
        ``_numerator`` attribute dynamically, so a subclass
        overriding that attribute can make the base getter
        return a value the stored slots do not hold — no read
        through caller-controlled storage can be trusted. For
        an exact Fraction the numerator and denominator are
        read once, validated as exact ints, and rebuilt into a
        NEW Fraction: the snapshot never aliases the caller's
        object, so mutating the caller's Fraction afterwards
        (for example rewriting its numerator inside the runner)
        cannot move a deadline that was already validated.
        Every later comparison is then total exact rational
        arithmetic on supervisor-owned ints that cannot raise
        or lie.
        """
        if type(value) is not Fraction:
            raise ValueError("value is not an exact Fraction")
        try:
            numerator = value.numerator
            denominator = value.denominator
        except Exception as exc:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly") from exc
        if type(numerator) is not int or type(denominator) is not int \
                or denominator == 0:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly")
        try:
            snapshot = Fraction(numerator, denominator)
        except (ValueError, ZeroDivisionError, TypeError) as exc:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly") from exc
        if snapshot is value or snapshot.numerator * denominator \
                != numerator * snapshot.denominator:
            raise ValueError(
                "Fraction timeout could not be snapshotted exactly")
        return snapshot

    @staticmethod
    def _validate_timeout(timeout_seconds, bound_timeout):
        """Return the effective timeout as an exact Fraction.

        The timeout is preserved exactly end to end: an integer
        timeout becomes Fraction(int) with no float conversion, so
        a deadline such as 2**53 + 3 is never rounded up to
        2**53 + 4 before comparison, and equality at the exact
        deadline breaches. A float timeout becomes Fraction(float),
        which is exact for binary floats. A Fraction timeout
        must be an exact Fraction and is snapshotted to a new
        built-in Fraction (see _canonical_fraction) before any
        comparison: a subclass — whose comparisons or backing
        storage can lie or raise — is refused outright, and the
        snapshot never aliases the caller's object, so a
        deadline cannot move after validation. When the grant
        bound a plan timeout, a run-time timeout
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
                 expected_frame_advance, extra_args=(), extra_kwargs=None,
                 invocation=object()):
        # Escape guard (r62-14): every boundary
        # of the run — the initial mutex exit,
        # the locals between the mutex and the
        # runner guard, the post-run clock
        # locals — sits inside this wrapper. An
        # interrupt at any of them used to exit
        # with the flock held: the lease is
        # consumed and started, so close()
        # returns without releasing and a
        # cooperating contender cannot recover
        # the persisted running record. Any
        # escape releases the flock
        # ownership-checked and boundary-retried
        # before re-raising; the inner paths
        # that already released make it a
        # no-op.
        # The invocation token is created
        # inside the guarded region
        # (r64-2), and the guard is the
        # first statement (r65-1): an
        # interrupt at the token local's
        # own initialization used to
        # escape before the guard
        # existed, stranding the flock
        # behind an unused lease. The
        # token local arrives bound to
        # a unique default sentinel, so
        # a faulted creation leaves a
        # token no lease stamp can
        # equal, and the guard's
        # unclaimed-lease branch still
        # stamps, consumes, and
        # releases.
        try:
            invocation = object()
            return self._execute_inner(
                lease, run_episode,
                timeout_seconds=timeout_seconds,
                expected_ticks=expected_ticks,
                expected_frame_advance=
                expected_frame_advance,
                extra_args=extra_args,
                extra_kwargs=extra_kwargs,
                invocation=invocation)
        except BaseException:
            for _ in range(8):
                try:
                    # Only the invocation that
                    # claimed the lease may
                    # release its flock (r63-1):
                    # a second run() rejected as
                    # consumed shares the lease
                    # token, and releasing on the
                    # token alone freed the flock
                    # under the active runner.
                    # The identity check and the
                    # release now run under the
                    # supervisor mutex (r64-1):
                    # the check used to pass
                    # outside the mutex, a second
                    # invocation could claim and
                    # start running in the gap,
                    # and the resumed guard then
                    # released on the shared token
                    # under the active runner.
                    # Under the mutex the claim
                    # cannot change between the
                    # check and the release.
                    with self._mutex:
                        if lease._run_invocation \
                                is None \
                                and not lease._consumed:
                            # The escape beat the
                            # invocation stamp
                            # (r64-2): no invocation
                            # claimed the lease, so
                            # this guard claims it —
                            # stamp and consume in
                            # the same critical
                            # section — and releases
                            # below. The unclaimed
                            # test runs first
                            # (r65-1): a faulted
                            # token creation used
                            # to leave the local
                            # equal to the lease's
                            # empty stamp, and the
                            # identity branch then
                            # skipped the stamp and
                            # consume. The flock
                            # used to strand behind
                            # an unused lease no
                            # contender could
                            # recover.
                            lease._run_invocation = \
                                invocation
                            lease._consumed = True
                        elif lease._run_invocation \
                                is invocation:
                            pass
                        else:
                            break
                        if not self._lock.owns(
                                lease._lock_token):
                            break
                        if self._release_lock_retry(
                                lease._lock_token):
                            break
                        self._lock.mark_release_incomplete(
                            lease._lock_token)
                        break
                except BaseException:
                    continue
            raise

    def _execute_inner(self, lease, run_episode, *, timeout_seconds, expected_ticks,
                 expected_frame_advance, extra_args=(), extra_kwargs=None,
                 invocation=None):
        with self._mutex:
            if lease._consumed:
                raise SupervisorError("this lease has already been used")
            # Claim the lease for this invocation
            # (r63-1) as the first act after the
            # consumed check, still under the
            # mutex: the escape guard releases
            # the flock only for the stamped
            # invocation, so a rejected second
            # run() can never free the flock
            # under the runner that claimed it.
            lease._run_invocation = invocation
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
                self._release_lock(lease._lock_token)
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
        released = False
        try:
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
                    # The result is recorded (r62-15):
                    # an incomplete release on the
                    # success path must surface
                    # distinctly instead of reporting
                    # success with the flock held.
                    released = self._release_lock(
                        lease._lock_token)
                if failure is not None:
                    raise failure
                outcome = result
            if not released:
                self._lock.mark_release_incomplete(lease._lock_token)
                raise ReleaseIncompleteError(
                    "run completed but the flock "
                    "could not be released "
                    "(descriptor identity "
                    "verification failing); hold "
                    "registration retained for "
                    "reap") from None
            return outcome
        except BaseException:
            # An interrupt at the mutex boundary
            # itself — before the release finally
            # above is ever entered — used to exit
            # the run with the flock retained
            # (r61-22): the lease is consumed and
            # started, so Lease.close() returns
            # without releasing, and the live
            # process blocks a cooperating
            # contender from recovering the
            # persisted running record. Release
            # here, ownership-checked and
            # boundary-retried; an incomplete
            # release is recorded for reaping
            # instead of being stranded.
            for _ in range(8):
                try:
                    # The identity check and
                    # release run under the
                    # supervisor mutex
                    # (r64-1), as in the
                    # escape guard: the
                    # claim cannot change
                    # between them.
                    with self._mutex:
                        if lease._run_invocation \
                                is not invocation:
                            break
                        if not self._lock.owns(
                                lease._lock_token):
                            break
                        if self._release_lock_retry(
                                lease._lock_token):
                            break
                        self._lock.mark_release_incomplete(lease._lock_token)
                        break
                except BaseException:
                    continue
            raise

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

    def _reap_unclaimed_run(self, lease):
        # Reap a run escape that beat the
        # _execute guard (r65-1): the public
        # Lease.run parser and dispatch run
        # before _execute arms its guard, so
        # an interrupt there used to strand
        # the flock behind an unconsumed,
        # unmarked lease no observation
        # could reap. A lease no invocation
        # claimed is claimed here — stamp
        # and consume under the mutex — and
        # its flock released ownership-
        # checked; a lease a real invocation
        # claimed (or already consumed) is
        # that invocation's to release, so
        # this is a no-op for it. Bounded
        # and never raising. The lease is
        # recorded in the reap-pending set
        # before the first attempt
        # (r67-1): retry exhaustion used
        # to strand the flock unmarked
        # with no observation left to
        # reap it — run() had already
        # raised, close() found the lease
        # consumed, and the next acquire
        # refused behind the held lock.
        # Terminal outcomes discard the
        # lease from the set; exhaustion
        # leaves it for the drain that
        # status() and acquire_lease()
        # run on entry.
        registered = self._reap_register(lease)
        for _ in range(8):
            try:
                with self._mutex:
                    # The reaper's claim is a
                    # single stable stamp
                    # (r66-1): a fresh token
                    # per attempt read as a
                    # real invocation's claim
                    # on retry, so an
                    # interrupt between the
                    # stamp and the release
                    # stranded the flock
                    # behind a lease no
                    # runner would ever
                    # release. The reaping
                    # stamp is retryable
                    # state: a retry that
                    # finds it resumes the
                    # release instead of
                    # standing down, and a
                    # proven release replaces
                    # it with a terminal
                    # token.
                    if lease._run_invocation \
                            is Lease._REAPING:
                        pass
                    elif lease._run_invocation \
                            is not None \
                            or lease._consumed:
                        self._reap_pending.discard(
                            lease)
                        return
                    else:
                        lease._run_invocation = \
                            Lease._REAPING
                    lease._consumed = True
                    if not self._lock.owns(
                            lease._lock_token):
                        lease._run_invocation = \
                            object()
                        self._reap_pending.discard(
                            lease)
                        return
                    if self._release_lock_retry(
                            lease._lock_token):
                        lease._run_invocation = \
                            object()
                        self._reap_pending.discard(
                            lease)
                        return
                    marked = \
                        self._lock.mark_release_incomplete(
                            lease._lock_token)
                    if marked or registered:
                        # The recovery
                        # reference is
                        # confirmed in at
                        # least one channel
                        # (r68-2): the mark
                        # lets every lock
                        # observation reap,
                        # and a confirmed
                        # registration lets
                        # the drain re-run
                        # this reaper. An
                        # unconfirmed mark
                        # with no confirmed
                        # registration keeps
                        # the pending entry:
                        # discarding it was
                        # the last reference.
                        self._reap_pending.discard(
                            lease)
                    return
            except BaseException:
                continue
        # Claim exhaustion (r68-1): the
        # registration written before
        # the first attempt is the
        # recovery reference, and the
        # drain re-runs this reaper
        # from it. With no confirmed
        # registration, one last mark
        # attempt runs: the reaping
        # stamp may already stand, and
        # a confirmed mark lets lock
        # observations reap the hold.
        if not registered:
            try:
                self._lock.mark_release_incomplete(
                    lease._lock_token)
            except BaseException:
                pass

    def _reap_register(self, lease):
        # Register a lease for reap
        # recovery before the first
        # claim attempt (r68-1), with
        # read-back proof: the set add
        # used to exhaust silently, and
        # a claim loop that then set
        # the reaping stamp and
        # exhausted left the lease in
        # no channel the drain could
        # find. Registration writes
        # two channels — the pending
        # set and a plain attribute —
        # and reports True only when
        # one reads back holding this
        # lease.
        confirmed = False
        for _ in range(8):
            try:
                self._reap_pending.add(lease)
                if lease in self._reap_pending:
                    confirmed = True
                    break
            except BaseException:
                continue
        for _ in range(8):
            try:
                self._reap_last_lease = lease
                if self._reap_last_lease is lease:
                    confirmed = True
                    break
            except BaseException:
                continue
        return confirmed

    def _drain_reap_pending(self):
        # Re-run the reaper for every lease
        # whose reaping exhausted its
        # retries (r67-1): status() and
        # acquire_lease() call this on
        # entry, so a stranded flock is
        # released (or marked incomplete)
        # by the next supervisor
        # observation instead of refusing
        # every later lease forever.
        # Bounded and never raising.
        for _ in range(8):
            try:
                pending = list(
                    self._reap_pending)
                break
            except BaseException:
                continue
        else:
            return
        # The attribute channel (r68-1):
        # a lease whose set registration
        # exhausted is still drained
        # while its reaping stamp
        # stands.
        for _ in range(8):
            try:
                last = self._reap_last_lease
                if last is not None \
                        and last._run_invocation \
                        is Lease._REAPING \
                        and last not in pending:
                    pending.append(last)
                break
            except BaseException:
                continue
        for lease in pending:
            try:
                self._reap_unclaimed_run(lease)
            except BaseException:
                continue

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
                self._release_lock(lease._lock_token)
                return
            lease._consumed = True
            if self._state == "leased" and self._lock.owns(lease._lock_token):
                # No run started, so this supervisor mutated nothing.
                try:
                    self._transition("idle", "lease released without running")
                finally:
                    self._release_lock(lease._lock_token)


class Lease:
    """One granted lease. Runs the gated episode exactly once."""

    # The public-run reaper's claim stamp
    # (r66-1): one stable object, so a
    # reaper retry recognizes its own
    # interrupted claim and resumes the
    # release instead of reading the
    # stamp as a real invocation's.
    _REAPING = object()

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
        # The run invocation that legitimately
        # claimed this lease (r63-1): the flock
        # token identifies the lease, not the
        # invocation, so the run escape guard
        # keys its release on this stamp — a
        # second run() rejected as consumed
        # must never release the active
        # runner's flock.
        self._run_invocation = None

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
        # the lease and flock stranded. The parse and dispatch run
        # inside a guard (r65-1): an interrupt at a parser local or
        # at the dispatch boundary used to escape before _execute
        # armed its own guard, stranding the flock behind an
        # unclaimed lease. The guard reaps only a lease no
        # invocation claimed; a claimed lease's own _execute guard
        # owns its release.
        try:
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
        except BaseException:
            self._supervisor._reap_unclaimed_run(self)
            raise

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
