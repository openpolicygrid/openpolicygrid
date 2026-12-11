# Native world ownership: lease, quarantine, and operator reset

**Status: implemented and fake-verified; host evidence NOT RUN.** No
dedicated GPU host exists for this project today (T02,
[host-candidate.md](host-candidate.md)), so nothing in this document has
been exercised against a real CARLA server. The supervisor in
`opg/native_supervisor.py` and its tests run entirely against injected
fakes. Real-host verification is T24 work on an owner-approved host.

This document defines how one native run owns the simulator clock, what
the host lock does and does not prove, and how a world that may not have
been restored is kept out of service until an operator reinspects it.

## 0. Supervisor process and cancellation contract

The fresh-process worker is the supported embedding boundary. Its entry
point blocks `SIGINT` and `SIGTERM` before it creates helper threads or
acquires collector resources, then starts one synchronous `sigwait`
consumer. `run_once`, `initialize`, and `inspect_state` establish the same
contract before launching a worker. The first public entry must run on
the host main thread, which establishes the process-wide mask and the
signal consumer. A background-thread call made before that establishment
is refused because it cannot establish the mask for the main thread;
after main-thread establishment, background callers inherit the blocked
mask and may enter through the same consumer. Embedders that cannot
establish the contract on the main thread first must use a separate
supervisor process. Startup is ready once that consumer
thread has started; callers must treat a worker launch as not ready until
the request/reply protocol has completed its startup handshake (a valid
terminal reply or a bounded worker failure).

The mask stays in place for the supervisor process lifetime. Every thread
created by the worker inherits it, including acquisition helpers and the
signal consumer. The worker's Python `SIGINT` disposition and default
`SIGTERM` disposition are retained, but both signals are blocked, so
process-directed delivery cannot inject `KeyboardInterrupt` or terminate
the supervisor. The fresh worker enters Python with the caller's blocked
mask inherited across `exec`; it establishes the router before parsing or
executing a workload. Workloads therefore run under this blocked signal
contract and must use the supervisor cancellation path. An embedder that
cannot guarantee the mask across all of its threads must run the supervisor
in a separate process and forward cancellation explicitly.

The worker checks its cancellation latch after reading the request, before
execution, and before publishing the reply. A latched cancellation exits
without a success reply. Reply publication is atomic against the latch
(R16A-1): the consumer sets the latch only while holding the publish
lock; the publisher checks the latch under that lock before each chunk,
writes non-final chunks with the lock released (a latch set during a
blocked non-final write suppresses the remainder and the worker exits 4,
so the parent discards any partial bytes), and writes the final chunk
while holding the lock, exiting 0 without releasing it. Latch-set is
therefore lock-ordered against publication: a signal delivered during
the final write is observed only after publication completes, and parent
acceptance additionally requires the worker to have exited 0 — a
complete reply from a worker that exited 4 is discarded. The consumer
latches cancellation and writes to a nonblocking wake pipe
watched by the collector. Orphan sweeps check the latch between residual
rounds and abort on cancellation; the collector observes the latch
before its entry sweep and bounds that sweep with a short deadline,
checking the latch between registry entries, so a registry backlog
cannot delay cancellation observation past the bound below. Registry
lock acquisitions are deadline-timed throughout: the lock is held only
to snapshot or retire entries, never across an entry's scan, a caller's
deadline starts before registration, and a registration that cannot
take the lock in time is deferred to a pending slot merged by the next
sweep rather than blocking the caller or dropping the obligation.
Deferred registrations merge in slices (R17A-2): each merged item
checks the sweep deadline and the cancellation latch, registry
membership is O(1), both locks are acquired with timeouts tied to
the sweep budget, and per-entry work — pidfd acquisition, reap
attempts, and group scans — is deadline-bounded, so a backlog
yields at the sweep deadline instead of draining whole. A bounded
wait checks its remaining budget before any synchronous reap
attempt, and a registration contended past its budget defers
rather than blocking its caller (R17B-5). The
collector checks that latch at its safe
points and polls its selector at intervals no longer than 100 ms. The
specified cancellation-request observation bound is **1 second** from
process-directed signal delivery, allowing the selector interval plus
scheduler delay. Repeated signals may coalesce. Once observed, shutdown
uses the normal collector cleanup and outcome-publication path; that path
must not restore the signal mask. This bound describes observation of the
request, not a hard real-time bound on OS scheduling or on completion of
kernel operations.

Worker signaling follows the same ownership discipline. A pidfd may be
signaled only when it is bound to a trustworthy original-child identity:
the launch helper opens and validates the child's pidfd, captures its procfs
identity, verifies that it is still this process's child, and checks the
anonymous standard-stream pipes owned by the returned `Popen` object. These
checks prevent a same-parent replacement process at a recycled numeric PID
from being adopted as the launched worker. The only leader incarnation
proof is a pidfd opened at launch — or established later by the same
Popen pipe-binding proof — and held continuously (R17B-1): a reopened
(pid, starttime, sid, pgid) tuple is not proof, because a same-tick
replacement shares it, so an entry whose held pidfd is gone enters
reaped/unknown mode and never reaps, refreshes bounds, or trusts live
scans from a tuple reopen. Children without pipes get no fresh
identity from parentage and live state alone. A fallback pidfd
acquired after its caller's deadline is closed by the acquiring
helper and never published into an abandoned slot (R17B-7). A member descriptor becomes eligible for
signaling only after its fdinfo identity and pid-namespace checks pass. A
reaped-leader sweep also requires retained incarnation evidence before it
signals a member: a member recorded during a live-leader scan whose
leader incarnation was verified on both sides of the member read (a pass
that loses the leader incarnation records and signals nothing), one
that predates a verified replacement ceiling, or one started strictly
before the tick bound captured while the original leader incarnation
was verified through its pidfd — starttime match and unreaped-child
proof on both sides of the tick sample, so the bound can never be
refreshed against a replacement and a same-tick start is ambiguous,
never admitted. Unbound members are left alone.
Retirement requires proven clear (R16A-2, R17A-1, R19A, R20A): the
clear proof is taken only under a freeze-stabilized session, never
from scan pairs alone — same-tick PID reuse and setpgid membership
trading defeat any finite sequence of non-simultaneous reads.
Classification precedes every signal: each enumerated member is
classified admissible/incarnation-bound (SIGSTOP authorized),
ambiguous (pinned and witness-tracked, never signaled), or proven
non-member (never pinned or signaled; replacement-session members
whose parent chain reaches a still-verified replacement leader
through members started at or after its ceiling, and the replacement
leader itself). Pre-leader members are classified like any other —
in the group, or outside it while the group exists, they are
ambiguous and block clear. A member counts as stopped only when
every thread of its group is stopped: a `Z` thread-group leader
with runnable sibling threads is live, is stopped through the
group, and blocks clear. Stability requires the classified
stop/watch sets to match the frozen sets across a fresh complete
enumeration with identities unchanged, and the snapshot brackets
its two enumerations with run-witness checks — per-thread
context-switch totals, CPU totals, and nanosecond schedstat
runtime that change whenever a thread runs, including a run
that neither switches out nor crosses a clock tick — so a
member resumed by an external helper to trade groups or fork
inside the window fails the proof closed even when every state
sample reads stopped. An all-zero schedstat triple on a
running thread is not a valid sample — a thread that stays
on-CPU across the window reports no switches and no runtime
delta — so it invalidates the witness instead of proving
stillness (R22A-1). A member that died inside the window is
witness-checked like any other: its changed witness invalidates
the proof, because it may have forked after the saved listing.
Thread and witness walks require a stable task list; a thread
that vanishes mid-walk makes the result unknown, never dead.
Bound outside members are stopped, not merely watched, and
pre-leader members outside the group are witness-tracked even
when a scan samples the group empty — only the
witness-validated snapshot may clear them, and a pre-leader
member outside a group the snapshot proves present blocks
clear. Stop and kill authorization are revalidated at delivery
time — membership is re-proven after the task walk and after
the final witness sample, so a member that resumed and left
the group inside either window is never signaled on stale
evidence (R22A-5, R22A-6) — and the clear decision is
re-proven by a final witness-validated snapshot before it is
accepted. SIGCONT is owed only to members the freeze actually
stopped — the debt is recorded before the stop is delivered
and only after a fresh stopped recheck, so an external stop
is never undone and an interrupted stop is never stranded —
never to pre-stopped processes or unverified pins; a pin
refresh that fails transiently retains the entry and its
resume debt for the next round instead of discarding them
(R22A-7). Every walk — task lists, freeze signatures,
snapshot sets, classification loops, teardown sets, and the
claim-release drain — checkpoints cancellation at every item,
including the first, and a freeze remainder transfers to the
pending-close queue as one deferred dict, never as a copied
remainder (R22A-2). Resumes and descriptor closes are sliced
on the same deadline/latch discipline as every other walk,
with ownership of the remainder retained in pending lists
drained by later slices; pending items are peeked, never
popped before processing, so an interruption at dequeue
cannot lose a resume debt (R22A-8).
When a delivery-moment membership check detects a move and
the immediate SIGCONT fails or is interrupted, the freeze entry
keeps its stop debt; teardown retries resume until SIGCONT is
accepted or the pidfd proves the incarnation gone (R23A-9).
Procfs task and session directory names are read incrementally
with a deadline/cancellation check per entry, and task-set
stability comparison is likewise checkpointed (R23A-2).
Deferred claim releases remain queued until their tokenized
commit; replay finishes a zero-depth tombstone, and a direct
release is applied or queued before unrelated drain work begins
(R23A-3/4/5).
Any runnable task sampled in state `R` invalidates the run
witness, even when its prior nonzero schedstat value has not
yet been updated (R23A-1). A failed post-SIGSTOP membership
read now triggers an immediate undo attempt; if SIGCONT fails,
the freeze entry retains the resume debt for teardown (R23A-7/9).
The final membership-to-SIGKILL delivery gap remains open:
procfs membership and pidfd signaling are separate kernel
operations, so a member can leave the target group between
them (R23A-8).
Reap-only scans first verify that procfs belongs to the caller's
PID namespace by namespace inode, never by numeric coincidence.
Expiry at any point — including during retirement's descriptor
cleanup, whose commit rechecks the deadline — retains the entry.
Registry pidfd ownership is description-bound: a store-time
witness duplicate lets `kcmp` prove a later dup still names the
recorded open file description (immune to anonymous-inode
`(st_dev, st_ino)` collisions and to same-tuple pidfd swaps).
Tuple and fdinfo agreement alone never authorizes a kill, reap,
or bound refresh: without a witness proof, authorization
requires the pipe-bound incarnation proof a same-tuple
replacement cannot satisfy, and when `kcmp` is unavailable the
pin is retained unclosed rather than orphaned. Publication is
slot-proven: a fresh or parked descriptor publishes only after
the current slot proof succeeds; an inconclusive recheck of a
parked proof remains queued. A reaped pidfd also needs its
historical witness and saved live provenance, not fresh evidence
captured after reaping (R23B-2/3). Same-number replay applies
all obligation fields instead of treating a numeric match as a
complete duplicate (R23B-6/7). A same-number republish never
replaces sound evidence with evidence for a different description,
and a duplicate number is disposed only under the same proof
(R22B-1, R22B-3, R22B-4, R22B-5). Obligation fields (identity,
reap identity, bound, exit status) store before the pidfd
publishes, and publication is deadline-rechecked after the
final proof and again before the reap identity writes, so a
proof that crosses expiry publishes nothing (R22B-15). The
close path uses at most one free descriptor slot at a time
and re-proves the number names the verified description —
deadline check, then `kcmp` against a private dup, then the
close — and a close interrupted before the syscall retries
only under a fresh description proof, so a post-kernel
recycle is never closed and a pre-kernel interrupt never
leaks the pin (R22B-12). One residual window is inherent:
between the final `kcmp` and the `close` syscall itself
there is no atomic compare-and-close, so a recycle landing
in that back-to-back pair under the registry lock cannot be
detected (R22B-10). Missing description evidence is repaired
whenever the descriptor can prove itself again, fingerprint
or not: repair dups first and binds the dup by its own
fdinfo Pid, waitid, and pipe readlinks, so a slot swapped
after the proof never certifies its replacement (R22B-2);
the launch pipe binding is cached at registration, so repair
survives the collector closing the `Popen` streams, and a
zombie or reaped pin repairs from its saved live proof plus
recorded exit status (R22B-14). With one free slot, repair
runs before any work dup and verification can spend the
witness slot itself, so every retry makes progress instead
of stalling on EMFILE (R22B-13). A stale fdinfo sample never
orphans a pin: ownership sandwiches fdinfo reads against
`kcmp` and treats inconsistent samples as unknown, never
foreign (R22B-11).
Fresh publication performs a post-store proof, parked
publication rejects inconclusive rechecks, and one-slot
verification uses the store-time witness itself as the work
fd. These checks close the reported stale-publication,
verify-to-dup, and verify-to-signal cases (R23B-1/2/4/5).
The final kcmp-to-close race remains open: Linux has no
compare-and-close operation, so an external fd-table recycle
between the comparison and close cannot be detected (R23B-10).
Merge applies obligation fields on numeric twins, keeps items
queued through disposal, and acknowledges only after an
idempotent ownership callback returns (R23B-6/7/8/9). Close
and recovery retain ownership on inconclusive proof, preserve
private-fd cleanup ownership, and retry deadline-bound repair
and startup settlement (R23B-11/12/13/14/15/16/17/19/20).
Successful-exit consuming waits receive the same absolute
cutoff as finalization (R23B-18).
Handoff callbacks are ownership stores and may be retried if
interrupted before returning; they must remain idempotent. The
ack mark follows successful callback return, so a pre-callback
interrupt cannot strand the transfer (R23B-9). Parked handoffs carry park-time
description evidence re-bound by `kcmp` at merge, and merge
restoration is commit-aware: items are peeked until their
commit point, the commit mark lands after disposal closes,
a restored item's witness is never closed before its apply
succeeds, and an item whose fd already transferred is never
restored for a stale second publication (R22B-6, R22B-7,
R22B-8). A merge that reaps and closes before
the producer resumes therefore cannot leave the producer
registering a recycled number.
An ambiguous member — present but not admitted for signaling — is never
signaled and blocks retirement.
The entry persists, with bounded retries, until the group is proven
clear or sound non-member evidence arrives.
Reaping follows the same incarnation discipline (R16B-1, R17B-1): a
retained `Popen` is reaped only through its held pidfd, never by
numeric `waitpid`/`poll()` on an unproven incarnation, so a competing
reaper plus PID reuse cannot make the sweep consume a replacement
child's status; when the incarnation is lost the obligation is
retained instead. A worker that exits after its pipe provenance was
proven keeps its launch pidfd as a reap-only obligation, and sweeps
reap the genuine zombie through `P_PIDFD` without needing the pipe
binding a zombie can no longer prove (R17B-2); a zombie whose
provenance was never pipe-bound — indistinguishable from a
replacement left by a competing reap before the pidfd opened — is
never adopted, and the obligation is retained without consuming any
status (R18B-1). A competing reap — a populated `returncode` or
`ECHILD` through the held pidfd — registers the group obligation
regardless of who reaped and retries descendant cleanup in reaped
mode from saved proof, never live-leader mode (R17B-3); proven launch
identity and bound are irrevocable at registration, so a reaped-mode
recheck cannot downgrade them (R18B-3). When pidfd `ECHILD` proves
that the original child was consumed, the stale `Popen.returncode`
is made non-`None` at reaped-mode marking, reaped-mode registration,
and retirement, so its destructor cannot run a numeric wait against
a replacement child (R18B-2). One per-entry claim serializes sweeps,
direct reaps, and retirement, and each reap runs through a dup of
the registry pidfd, so the handle stays valid across both waits and
is never closed under a concurrent reaper (R18B-6). Deferred claim
releases are token-committed: each queued release carries a token,
the claim depth derives from the set of applied tokens, and
applying a token is the single commit step — an interruption at
dequeue loses no release, and a restored release reapplies as a
no-op instead of dropping a second level (R22A-3). Retirement
validates its registry-index slot before the final deadline
check, so no index rebuild can land after expiry (R22A-4).
Collector bounded cleanup starts no consuming wait after its
deadline (R22B-16), and member pidfd startup is deadline-gated
at publication with settlement that abandons and closes the
slot on any interruption, so a helper scheduled after expiry
never publishes (R22B-17, R22B-18).
The tick bound is captured while the held pidfd still proves an
unreaped leader, before the collector reaps, refreshed through the
held pidfd immediately before every reap attempt that consumes the
leader's status, and the registry keeps that saved bound even when
the leader was reaped first (R17B-4, R18B-4). One original deadline
governs registration, sweeps, final scans, retirement, bound
refresh, and helper pidfd acquisition; a descriptor published after
its deadline is closed unused (R18B-5).
The launch pidfd has a single owner across the collector handoff
(R16B-6, R17B-6): ownership transfers only once the collector's
cleanup finally is armed — the launcher retains ownership and
teardown duty until then — and setup exceptions after transfer close
the pidfd exactly once. Owned descriptors close under single-owner
clear-before-close discipline (R17B-8): the owner slot is cleared,
the descriptor is closed once, and a close error is treated as
closed (Linux releases the descriptor even when close reports an
error); `(st_dev, st_ino, st_mode)` metadata is not ownership proof
and never authorizes a retry-close against a recycled number.
Registry ownership transfers at the moment registration stores or parks
the descriptor; the transfer callback clears the caller's slot at that
point, before any later failable step. A parked item has one owner even
if a sweep merges and consumes it before the registering call resumes
(R18B-7, R19B-3). Launch proof and its tick bound are monotonic: a failed
late bound refresh cannot erase an earlier saved bound, and a competing
reap after pipe provenance was established retains the pidfd and proof
for reaped-mode cleanup (R19B-1). Registry reap and signal operations
claim the entry before validating and duplicating its pidfd; an external
close cannot race between validation and the dup and redirect an
operation to a replacement descriptor (R19B-2).

An fdinfo read failure, including `ENOENT`, is unknown ownership state,
not proof that the descriptor is closed. The registry retains the pidfd
and retries. Registry pidfd ownership also records the open-file
description's device and inode when it stores the descriptor; `Pid: -1`
alone does not authorize use or close of a reaped pidfd. Closing is
description-bound: if Linux reports an error after releasing the
number, the registry discharges that ownership and never retries
against a recycled fd number; a retry happens only when a fresh
`kcmp` proof shows the number still names the verified description
(R18B-8, R19B-5, R19B-6, R22B-12). Helper acquisition that cannot start
within its original budget defers without running inline, and fallback
signaling rechecks the deadline after identity verification before it
signals (R19B-4).
If group cleanup is incomplete, the orphan registry entry and its identity
are retained for a later sweep even after the leader is reaped. Sweeping
continues to reap retained leaders after cancellation; cancellation
bounds residual cleanup retries, not the initial reap attempt. A caller's
bounded wait gives its registry sweep the same monotonic deadline, so
unrelated cleanup cannot extend that wait. Acceptance reads only the
collector-verified immutable exit-status snapshot (R17B-9): the
mutable `Popen.returncode` is never re-read after verification,
because a concurrent `poll()` whose `ECHILD` handler lands after
verification can overwrite it with a synthesized zero.

## 1. Ownership model

There is exactly one tick owner per native episode: the gated run
(`opg.carla_session.run_carla_session`, driven through `opg carla-run`)
executing under a lease from `opg.native_supervisor.NativeSupervisor`.
The supervisor is an external wrapper around that run. It is not a second
simulation loop: it never calls `world.tick`, never spawns or destroys
actors, and never changes world settings. The gated engine remains the
only component that applies the synchronous clock, ticks, and restores
settings.

Ownership is established by inspection, not by assertion:

- The supervisor acquires a host-local exclusive lock **before any
  mutation** (see §2).
- Read-only inspections, injected as callables so fakes can drive the
  logic, must then show a dedicated world under operator control:
  - no TrafficManager or ScenarioRunner auto-ticker and no unowned
    clients among the tick owners the inspection callback reports;
  - a consistent tick/snapshot frame pair;
  - substepping compatible with the fixed 0.05 s step (when substepping
    is enabled: `0 < max_substep_delta_time <= 0.05` and
    `max_substep_delta_time * max_substeps >= 0.05`).

  **Owner-absence is unproven until host inspection wiring exists.** The
  tick-owner inspection is a callback that reports what operator wiring
  detects; this card contains no real CARLA enumeration of clients,
  TrafficManager instances, or ScenarioRunner instances. An empty
  report therefore means "nothing was reported", not "nothing exists".
  Real enumeration is T24 host-qualification work, and native execution
  remains blocked until it exists and is qualified on a host.
- The supervisor snapshots the clock-related settings subset
  (synchronous mode, fixed delta, substepping fields) and the
  client/world/map handle fingerprints. Immediately before the run it
  re-inspects and requires the same handles and settings subset; drift
  between lease and run refuses the run before mutation. Settings
  outside the snapshotted subset are **not** verified by the
  supervisor: no claim is made that every world setting was restored,
  only that the snapshotted clock-related subset matches its pre-run
  values.
- The expected native tick count is **bound at lease grant time** from
  a validated episode plan (or its horizon): plan horizon plus the one
  priming tick the gated episode executes first. It is persisted with
  the leased state. No run-time declaration can shrink it — a
  supplied count that differs from the bound count (zero, short, or
  long) refuses the run before mutation, and an omitted count simply
  uses the bound value. The expected count never comes from the
  runner's own result: runner-supplied evidence cannot certify itself.
  Plan identity is bound the same way: under a plan grant the run's
  result must echo the grant-bound `plan_sha256` (a plan mutated after
  grant, even at the same horizon, quarantines), the run-time timeout
  may not exceed the plan timeout bound at grant time, and under a
  horizon-only grant a result carrying a `plan_sha256` quarantines
  because no grant-bound digest exists to verify it against.
- During the run, the gated engine enforces unit frame increments and
  tick/snapshot agreement per tick. The supervisor additionally hands
  the runner a `FrameGuard` that the runner **must call once per native
  tick** with the tick/snapshot frame pair observed at the runner
  boundary. Guard failures **latch**: the first mismatched, duplicate,
  non-unit, or malformed observation records a permanent failure that
  later observations and post-run verification cannot clear, so a
  runner that catches the guard's exception and returns normally
  still quarantines the world. After the run the supervisor requires
  the guard's observation count and the total frame advance to equal
  the grant-bound count exactly. A runner that never calls the guard,
  calls it fewer times than the bound ticks, or advances the frame by
  a different count quarantines the world.
- After the run, cleanup is *verified*, not assumed: the snapshotted
  clock-related settings subset must equal its pre-run values, handles
  must be unchanged, no foreign tick owners may be reported, the
  frame pair must be consistent with the exact bound advance and a
  complete per-tick guard record, the result must echo the
  grant-bound plan digest under a plan grant, and the runner must
  confirm teardown — a success result must carry `cleanup_status ==
  "complete"`, and a runner-reported teardown failure
  (`EpisodeCleanupError`, including renamed subclasses) quarantines
  regardless of inspections, because matching settings, handles, and
  frames cannot prove owned actors were destroyed. Only then is the
  world released. A runner failure returns the world to idle only
  when the failure itself carries positive teardown confirmation
  (`cleanup_error is False` or `cleanup_status == "complete"`) *and*
  cleanup verifies against the snapshot; a plain exception supplies
  no teardown evidence and quarantines. Runners that fail after
  confirming teardown must attach that confirmation to the failure —
  discarding it on re-raise quarantines the world.

Sole tick ownership is never inferred from a token, a lock record, or a
port number. The runner's loopback-only contract (`127.0.0.1`, see
`CARLA_RUN.md`) is unchanged; the supervisor opens no network connection
and makes no public-port assumption.

## 2. The host lock: semantics and limits

The lock is a nonblocking exclusive `flock` on a host-local file
(mode `0600`), held for the whole lease. Its guarantees are narrow and
must be quoted narrowly:

- **It serializes cooperating contenders.** Two supervisor processes on
  the same host cannot both hold a lease; exactly one wins a
  simultaneous claim. A live lock is never stolen: a contender that
  finds the lock held is refused (`LeaseUnavailable`) and the holder
  proceeds undisturbed.
- **It proves nothing about external clients.** A non-cooperating
  process, a second CARLA client, a TrafficManager, or a ScenarioRunner
  instance can still tick the world. That is why lease granting requires
  the tick-owner inspection above and why frame continuity is verified
  during and after the run. The lock prevents cooperating rivals; it
  does not prove absence of external clients.
- **It is host-local.** `flock` semantics require a local filesystem.
  The lock and state files must live on the simulator host's local disk,
  not on NFS or a shared volume, and every cooperating worker on that
  host must use the same lock path.
- The lock file is created once and never unlinked (unlinking would let
  a rival lock a fresh inode while the holder keeps the old one). The
  holder record written into it (pid, schema) is informational only and
  grants no clock authority. The lock file is prior-use evidence by
  **existence**, not by size or content: a lock file present before
  initialization — even size-zero or partial, as a holder interrupted
  between creating the file and writing its record leaves it — refuses
  fresh initialization. Only an initialization whose own lock
  acquisition created the file (`O_EXCL`) may treat the directory as
  fresh, so a competitor that created the file, died mid-record, and
  released the flock between a newcomer's evidence check and its lock
  acquisition still counts as prior use. One `BaseException`
  cleanup guard covers the whole acquisition, from before the
  `flock` call through the token return: the hold is
  registered before the holder record is written, and an
  interrupt after `flock()` succeeds — at holder
  registration, at the holder-record fsync, or on the
  token-return line itself — releases the flock and closes
  the descriptor instead of stranding a lock the supervisor
  reports as not held; `held` always reflects the true flock
  state. The holder-record serialization itself
  (`os.getpid`, JSON encoding) runs inside the same guard, so
  an interrupt delivered before any record byte is written
  releases the flock exactly like one at the fsync. The token
  is also recorded in shared state inside `acquire()` before
  it returns, so a caller interrupted between the flock
  succeeding and its own assignment still has the token its
  cleanup handler needs to release the flock. The lock holds
  its token only weakly — the token's owner (the caller that
  received it, or the lease it was handed to) holds the
  strong reference — so a token that never reaches an owner
  (an interrupt at `acquire()`'s return boundary, a handoff
  interrupted between flock success and lease construction,
  an owner dropping the token without releasing) abandons
  the hold: the flock is unlocked and the descriptor closed
  instead of stranding behind a caller that never received
  the token. Every lock-holding path — fresh initialization,
  interrupted-lease recovery, lease grant, operator reset —
  enters its cleanup guard before acquiring and records the
  token or lease in shared state before any return, so no
  single interrupt boundary between flock success and caller
  receipt can leak the flock.
- **Release is ownership-checked.** Each acquisition returns an opaque
  token and only the lease holding the current token can release the
  flock. Closing a refused or superseded lease after a newer lease was
  granted on the same supervisor is a no-op for the lock; it can never
  free the newer lease's hold. The run-started flag is set under the
  same mutex `close()` takes, before the runner is invoked, so a
  `close()` racing run start cannot drop the flock ahead of the
  runner: the runner only ever enters with its lease's flock held.
  Release is idempotent and retry-safe under interrupt: the
  unlock and close each retry past an interrupt at any single
  boundary, the hold is unregistered only once the descriptor
  is recorded closed, and supervisor release paths retry the
  release itself until the lock reports free — an interrupt
  on entry to `release()` after a verified reset therefore
  still frees the flock before the reset reports, and a
  committed reset never returns ordinary success with the
  flock held. If the retry budgets expire with the hold
  still registered — descriptor identity verification
  keeps failing, for example persistent `EIO` from
  `fstat`, so the owned descriptor was never verifiably
  closed — the reset raises `ReleaseIncompleteError`
  instead: the commit stands durably, but reporting
  success would claim the world claimable while contenders
  stay blocked. The registration is retained, `held` stays
  truthful, and the supervisor records the incomplete
  release on the lock: every later lock observation then
  retries the release independently of token liveness, so
  once identity checks succeed the flock is reaped even
  while the caller retains the exception — whose traceback
  frames reference the token and would otherwise pin it
  alive past recovery. The raise sites also drop their
  token references before raising, so the retained
  traceback holds no token in the first place. The
  close is description-checked, not merely inode-checked:
  at acquire time the supervisor records a sentinel on the
  lock descriptor — its (device, inode), a 16-byte random
  content token written into the lock file while the flock
  is held (128-bit entropy; a replacement hold overwrites
  it with its own draw, so two acquires collide with
  probability ~2**-128 per pair), a distinctive file
  position beyond EOF (an `lseek` there does not extend the
  file; the offset is randomized per acquire over a
  `0x1000` stride but bounded below 2**43, because ext4
  bounds seeks on extent-mapped 4 KiB-block files to
  roughly 16 TiB and an offset range reaching ~1 EiB would
  make nearly every acquire fail with `EINVAL` there), and
  its `F_GETFL` flags —
  and release verifies all of them (the token by `pread`,
  which does not move the position it helps verify) before
  unlocking or closing. A descriptor number reused by a replacement
  open description of the same inode (fresh position, its
  own content token, its own flock) therefore counts the
  original hold already closed and is never unlocked or
  closed by the retry, so the replacement owner's flock
  survives. Only `EBADF`, or a verified description change,
  counts as closed: a verification failure such as `EIO`
  from `fstat` proves nothing, the registration is
  retained, and release retries until the owned descriptor
  is verifiably closed — `held` never reports false while
  the owned descriptor remains open. One bound remains: a
  same-process description that deliberately reproduces the
  full sentinel — content token, position, and flags — on
  the reused number is indistinguishable from the original;
  that requires trusted in-process code acting against the
  supervisor and is inside the operator-trust boundary, not
  a supervisor guarantee.

## 3. State machine

States persist beside the lock (atomic replace, fsync), so quarantine
survives process death. Four files carry the durable record:

- an **initialization marker** (`<state>.init.json`), written first when
  a fresh directory is explicitly initialized;
- a **quarantine marker** (`<state>.quarantine.json`), written whenever
  the world enters quarantine and cleared only by operator reset (§4);
- a **reset commit record** (`<state>.commit.json`), written by
  initialization (sealed) and by operator reset (written unsealed and
  fsynced while the quarantine marker is still asserted, sealed only
  after the marker unlink is fsynced); claims require a sealed record
  whose generation and reset-attempt nonce agree with the state file
  and the initialization marker;
- the **state file** itself (`<state>.json`).

The lock file's holder record is a fifth piece of prior-use evidence.
Deleting the state file therefore never returns the world to idle:
after initialization a missing state file fails closed into
quarantine, the quarantine marker outranks any state-file content, a
corrupt marker fails closed, and a state file that initialization
never wrote is not trusted. Re-initialization after evidence loss
requires an operator reset. Only a directory with no evidence at all
— no markers, no state file, no lock file — is fresh, and it becomes
idle only through explicit initialization that writes the markers
first. (Deleting every evidence file including the lock file is
indistinguishable from a fresh directory; the evidence files live on
the operator-controlled host disk beside the lock, and that residual
is an operator-trust boundary, not a supervisor guarantee.)

```
idle ──acquire──▶ leased ──run──▶ running ──verified cleanup──▶ cleaned ──▶ idle
  ▲                  │                │
  │                  │                ├── timeout ──────────────┐
  │                  │                ├── verification failure ─┤
  │                  │                └── crash / hard kill ────┤
  │                  │                                          ▼
  └──── operator reset (fresh reinspection) ──────────── quarantined
```

- **idle** — no lease; the world may be claimed.
- **leased** — lock held, inspections passed, no run started. Releasing
  an unused lease returns to idle; nothing was mutated.
- **running** — the gated run is executing under the lease.
- **cleaned** — transient: post-run verification passed; the lease is
  released and the state settles to idle.
- **quarantined** — the world's restoration is unproven. All claims are
  denied (`QuarantinedError`) until operator reset (§4).

Transitions to quarantine:

- **Timeout.** The runner raises `TimeoutError`, or returns at or
  after its deadline (`elapsed >= timeout`, matching the gated
  session's own expiry comparison). A hard process timeout cannot
  prove the world was restored, so a late result is not trusted
  either. No automatic retry follows.
- **Clock fault.** Clock readings are validated like the gated
  session's: a start reading that raises or is non-finite refuses
  before invocation (the runner never executes; the persisted
  `running` record quarantines the next claim), and a post-run
  reading that raises, is non-finite, or runs backwards
  (`elapsed < 0`) quarantines with a persisted `run clock fault`
  detail — distinct from a hard timeout, because deadline
  compliance is unproven through the clock itself, not through a
  long run. Elapsed time and the deadline are computed exactly:
  integer readings and integer timeouts are never rounded through
  float (elapsed arithmetic is exact rational arithmetic, and an
  integer `timeout_seconds` is preserved exactly through
  validation), so at magnitudes past 2**53 a one-second backward
  step or deadline breach cannot be rounded into an elapsed time
  of zero, and equality at the exact deadline breaches. A
  `Fraction` timeout must be an exact `Fraction` and is
  snapshotted into a new built-in `Fraction` from its numerator
  and denominator before any comparison. A `Fraction` subclass
  is refused outright at validation — its comparisons and its
  backing storage are caller-controlled (even `Fraction`'s own
  getters resolve the backing attribute dynamically, so an
  overridden backing attribute can misreport the stored
  value), and no snapshot read through it can be trusted. The
  snapshot never aliases the caller's object, so mutating the
  caller's `Fraction` after validation — for example rewriting
  its numerator inside the runner — cannot move a deadline
  that was already validated; the deadline comparison itself
  is additionally guarded so any comparison exception
  quarantines and releases like a clock fault. The flock is
  released on every clock-fault path. The run's final
  mutex block is boundary-guarded (r61-22): an
  interrupt delivered just before the block begins
  never entered its release finally, and the
  consumed, started lease's `close()` returns
  without releasing, so the live process retained
  the flock and blocked a cooperating contender
  from recovering the persisted `running` record;
  an escape at that boundary now releases through
  the ownership-checked, boundary-retried release
  and records an incomplete release for reaping
  instead of stranding the hold. The guard wraps
  the whole run (r62-14): the initial mutex exit
  and the post-run locals sit inside the same
  escape release, so no started run exits holding
  its flock, and a normal run whose release is
  incomplete surfaces ReleaseIncompleteError
  instead of reporting success (r62-15). The
  escape release is scoped to the run invocation
  that stamped the lease (r63-1): a second
  `run()` rejected while the first is active
  shares the lease token but not the invocation,
  so its escape guard cannot release the active
  runner's flock. Incomplete-release marking is
  likewise token-scoped (r63-2): an old run's
  cleanup marks only the registration its own
  token still owns, never a newer lease
  registered under the same number.
- **Verification failure.** Snapshotted settings subset not restored,
  handles changed, foreign tick owners reported, tick/snapshot
  mismatch, a frame advance or guard record that does not match the
  grant-bound tick count, a result plan digest that does not match
  the grant-bound plan, a latched guard failure, an unconfirmed
  cleanup status, or a runner-reported teardown failure
  (`EpisodeCleanupError`) — the last quarantines even when every
  inspection matches, because inspections cannot prove actor
  destruction. This covers uncertain teardown: a runner failure whose
  cleanup cannot be verified quarantines, and so does a plain runner
  exception, which supplies no teardown evidence at all; only a
  runner failure carrying positive teardown confirmation
  (`cleanup_error is False` or `cleanup_status == "complete"`) whose
  cleanup also verifies against the snapshot returns the world to
  idle and propagates the failure.
- **Crash or hard kill.** A supervisor that starts and finds a persisted
  leased/running/cleaned state with the host lock free knows the
  previous holder died mid-lease; it quarantines the world instead of
  assuming restoration. Recovery re-reads the state **under the host
  lock** before acting, so a rival that completed a verified cleanup
  between the newcomer's first read and its lock acquisition keeps
  its idle result — startup recovery never overwrites a completed
  cleanup with quarantine. If the lock is held, a cooperating lease
  is legitimately in progress and the newcomer is simply refused.
- **Unreadable or missing evidence.** A corrupt state file or marker
  fails closed into quarantine, as does a state file missing after
  initialization or present without an initialization marker. Deleting
  files is never a path back to idle.
- **Persistence failure.** Every state transition is fsynced (file
  and directory). Each mutation pins the record directory with an
  open descriptor before it lands, acts through that descriptor
  (temp creation, rename, and unlink are descriptor-relative, so a
  replaced path cannot divert the mutation into the replacement
  directory), verifies its landing inside the pinned directory,
  and fsyncs the pinned descriptor, so a directory replaced
  between the mutation and its fsync can never make the fsync
  persist a different directory while the step reports durable.
  A step also reports success only while the record path still
  names the pinned directory: a permanent replacement fails the
  step closed instead of claiming a durability replay does not
  follow. Mutations additionally bind to the directory the
  deciding load inspected — the load samples the directory
  identity before and after its reads and fails closed when
  they disagree, and a pin naming any other directory refuses
  the mutation — so a replacement landing between the
  inspection reads and the mutation can never receive a lease
  (or any inspected decision) on state no load ever read.
  Grant avenues and landing re-derivations carry the identity
  of the directory they landed in for the same reason:
  avenues split across a replacement complete nothing for
  either directory, and a destination identity sampled in a
  replacement proves no landing in the pinned directory.
  Durability proofs likewise count only when the
  fsync's directory identity, the decision's pinned identity, and
  the inspected directory's identity all agree. A sync completion
  is also bound to the mutations it followed: each attempt binds
  the mutation sequence it covers before its syscall runs, so a
  landing recorded after the sync started — even one landing
  between the syscall's return and any later sampling — is never
  stamped as covered by a sync that persisted the pre-landing
  state, and a mutation sharing a durability box with an earlier
  one can never inherit the earlier mutation's sync — an unlink
  whose own syncs failed. When an interrupt preempts a
  completion's publication and every confirming retry then fails,
  the recovery publication stamps that same start-bound
  sequence, and it settles only the ambiguity the completion
  covers: an interrupted newer attempt that may have persisted
  a landing past the covered sequence keeps the directory's
  ambiguity recorded in the box and the shared sink, with the
  classification pending, instead of vanishing beside the older
  completion's proof. The fsync runs in a worker thread that
  stamps the completion holder with the attempt's bound
  sequences the moment the syscall returns; interrupts are
  delivered to the calling thread, never to the worker, so
  no interrupt point exists between the syscall's return and
  the stamp — an interrupt on entry to the stamp, between
  its stores, or at the retry loop's own header finds the
  start-bound proof already recorded, and recovery keys on
  The worker fsyncs its own dup'd descriptor and
  closes it itself, so the descriptor's lifetime is
  bound to the worker's completion: no caller-side
  close can hand the delayed syscall a closed or
  reused fd, however the harvest is interrupted.
  The worker owns its thread lifecycle: launch goes
  through the native thread starter with a bootstrap
  wrapper whose first actions claim the target and
  set a launched marker, and whose finally always
  records the outcome and sets the completion event,
  so a bootstrap failure at any point still leaves a
  terminal outcome. The claim decision retries until
  it lands — an interrupt at the claim-lock entry or
  at the marker set re-derives the same atomic
  decision instead of exiting with no claim taken —
  and the outcome store and completion set retry the
  same way, so no bootstrap exit can strand the
  harvest on a signal no thread will set. Those
  retries are bounded: a persistent fault in the
  claim lock, the marker, the outcome store, or the
  completion set — an OSError that never clears, or
  interrupts past the bound — fails the claim closed
  with a recorded OSError outcome instead of
  spinning the wrapper forever, the outcome store
  falls back to a plain-attribute record the harvest
  also consults, and a completion set that cannot
  land is replaced by the owner's terminal flag,
  which the harvest settles on (re-checking a
  failed claim under the claim lock, so a bootstrap
  claiming concurrently is never settled under).
  Done alone never settles a worker entry: a failed
  claim signals done before a concurrent bootstrap's
  claim lands, so the terminal flags are the settle
  witness and the re-check observes the claim.
  Claim publication is a single store of the
  bootstrap's token (r61-20), and ownership is
  derived from the token's identity after every
  fault: an interrupt between the claim store and
  a separate owner store used to leave a claimed
  worker with no responsible bootstrap and no
  terminal flag, permanently leaking its
  duplicate. Harvest-side claim-lock acquisition
  is timed and bounded (r61-19): a bootstrap
  paused inside its claim section holds the lock,
  and a blocking acquire in the harvest's close
  path stranded the call past its cycle bound —
  the retry count advanced only on exceptions,
  never on a blocked acquisition — so timed-out
  attempts count toward the bound and the
  plain-read fallback or leak posture decides.
  Acquisitions are recorded per thread the
  moment they land (r62-11): a timed acquire
  interrupted before returning used to retry
  against its own hold and strand the lock,
  so the hold record adopts the landed
  acquisition and the release drains it; the
  launch-refusal path takes the same bounded
  lock (r62-12) and leaves an ambiguous
  launch for the next re-drive instead of
  blocking the harvest cycle. Claim-lock
  release drains until ownership is proven gone
  (r63-11): the hold record clears only after
  release succeeds or reports not-owned, and the
  bootstrap arms its release finally before
  acquiring, so a handoff interrupt cannot strand
  the RLock. A timed-acquire interrupt the
  bounded acquire retries past is recorded as a
  claim-lock fault and folded into the outcome
  after the target runs (r63-12), so a cancelled
  fsync never reports clean evidence.
  Compatibility claim-lock ownership is a token
  discipline (r69): the ownership mutex
  serializes every compatibility-lock operation,
  and ownership is proven only by a token minted
  inside that mutex. Every acquire path — timed,
  enter-only, recursive — appends a pending token
  (verified by read-back; exhaustion attempts no
  acquire at all) before the acquire call, so a
  landing-then-raising acquire is never
  unrecorded: a timed fault adopts the token as
  held, an enter-only fault resolves it against
  a level account, and a clean success converts
  it to held in the same critical section.
  Resolution never counts releases against an
  assumed landing: an upper-bound level account
  starts at one, clean releases decrement it,
  probe acquisitions increment it, and the token
  frees only when the account reaches zero or a
  witness proves the lock free. The foreign
  acquire call itself runs outside the mutex
  with the pending token standing, so a paused
  foreign entry cannot strand the mutex; a
  foreign thread's token resolves by probe or
  witness only, never by an exit or release
  from this thread, which could steal the
  owner's landed level on a lock whose release
  is not owner-enforced — and a conversion
  verifies the token still stands, so a token
  another thread's resolution already freed
  fails closed instead of converting. The witness
  thread is joined inside the critical section
  (never timed out past it), releases only its
  own levels, and its unknown verdict is
  evidence in neither direction — token absence
  under the mutex is the only nonownership
  proof, and an unreadable token snapshot fails
  closed toward the drain instead of
  authorizing a foreign release. Release drains
  only the calling thread's tokens, and the
  hold record is a mirror of held tokens, never
  an authority: a stale record cannot authorize
  entry while another thread's token stands.
  This removes the witness/probe inference
  class — handoff windows, outlived witnesses,
  balancing miscounts, stale-record entry — by
  construction: no observation of the foreign
  lock happens outside the mutex, and every
  foreign state that cannot be observed
  atomically resolves to unknown and fails
  closed (a bounded leak, never a release).
  Descriptor closes raise the stamp generation
  floor before identity capture (r69): any path
  that can arm a close first stores a floor
  above every prior proof generation and
  verifies it by read-back, so an
  identity-unavailable close aborts before
  arming instead of consuming its marker with
  an old proof intact. Capture processes every
  matching stamp record — a direct sentinel hit
  never starves later records — and a faulted
  record read is unknown, hence reachable,
  never absent: a restored-mark read fault
  cannot hide an orphan. Reclaim channels claim
  before closing (r69): a stamp-record slot or
  pending-guard entry is cleared and verified
  before its child close runs, so a finish gate
  can never re-enter the reclaim it is already
  running, and an unlanded child re-publishes
  its entry. Receipt-free pending guards have a
  capture consumer: capture on a description
  closes pending guards whose identity matches
  it (or whose number is proven gone) through
  their own receipts. Guard-box reads are
  strict: an exhausted read is unknown, never
  empty, so acquisition never overwrites a live
  boxed entry, adoption requires a matched
  entry, and a boxed slot whose final recovery
  claims nothing is published before the close
  returns. The reaper registers on independent
  channels (r69): an append-only list and the
  pending set confirm separately, a lease whose
  registration exhausts on every channel is
  never claimed, the drain reads each channel
  on its own proof, and a discard keeps
  whichever channel still holds the only
  reference — set-only registration survives
  until the attribute channel confirms. The claim
  loop and dispatch run inside one terminal
  guarantee (r63-13) whose locals are
  pre-initialized, with a thread-entry backstop
  that stamps the terminal outcome from the
  recorded token if the body's finally itself
  faults, so a claimed bootstrap cannot exit
  with the token published and no terminal
  flags. A failed duplicate bootstrap publishes
  its terminal outcome under the claim lock when
  reachable, and its plain-store fallback
  re-checks for a landed claim after every store
  and rolls back its cancellation and stored
  error if an owner landed (r63-14), so a
  duplicate never signals done while the real
  owner is still running. The
  claim store itself re-checks the cancellation: a
  plain-store cancellation (the failed-claim
  fallback whose lock entry faulted) that completes
  while a bootstrap is mid-claim-section — after
  its cancelled check, before its claim store —
  has already stamped a terminal outcome on the
  strength of the claim not yet landed, so the
  bootstrap un-claims and takes the cancelled exit
  instead of running the fsync under a proof the
  re-check and the duplicate close rely on; a
  cancellation store landing after that re-check
  observes the landed claim and defers to its
  owner. The
  fallback record and the flag stores themselves
  retry past finite interrupts, and a failed claim
  re-checks for a landed claim before signaling, so
  no single interrupt at a plain store loses the
  outcome or the witness. Main-thread outcome
  records follow the same discipline: every reader
  resolves the error from the outcome dict, the
  worker's fallback, or the entry's plain field, an
  interrupted store in the worker re-raises the
  syscall's own outcome for the bounded store to
  record instead of replacing it with the store
  fault, and a settled worker with neither a
  completion nor a recorded error classifies its
  lost outcome — ambiguity for a claimed worker,
  a plain failure for an unclaimed one — instead
  of publishing inline over an empty completion
  holder. No started-wait, limbo entry,
  ident, or thread-state query is ever consulted to
  infer whether a thread exists. Launch state is a
  single field: an interrupt before launch is
  entered re-drives provably, an interrupt during
  launch re-drives safely because the bootstrap
  claim is atomic — exactly one wrapper runs the
  fsync, duplicates exit without touching it — and
  a confirmed creation refusal, a RuntimeError from
  the native launch, cancels the claim and records
  the refusal in that same field, so an interrupt
  on the refusal recording itself cannot strand it;
  after an ambiguous attempt the refusal first
  waits for the launched marker, and only a marker
  that never arrives cancels the claim, a late
  bootstrap then skipping the target so the attempt
  fails closed as a plain EAGAIN failure. The
  syscall never runs inline on the calling thread,
  where an interrupt at its return would lose a
  returned fsync's proof; a descriptor that cannot
  be dup'd fails the attempt the same way, and a
  dup whose registration an interrupt preempts is
  recovered from its reserved slot instead of
  leaking (r63-6): the duplicate number is
  reserved before the dup runs — a `/dev/null`
  placeholder occupies the slot, the slot is
  recorded in the entry, and `dup2` replaces the
  placeholder atomically — so ownership is
  proven by construction rather than by a
  snapshot scan, which could only prove a shared
  description that a foreign alias dup'ed after
  the snapshot also has. Adoption probes the
  recorded slot (identity, flags, and the
  sentinel when stamped) and claims only that
  slot; an unstamped slot is therefore
  adoptable, while a foreign pin or alias opened
  in the window is never claimed. The guard
  duplicate and the fallback restore handle use
  the same reserved-slot `dup2`, and a boxed
  guard slot is consulted before any new
  reservation and recovered or closed as a
  placeholder instead of being overwritten
  (r63-8). Slot reservation, `dup2`, and
  adoption retries are bounded: a persistently
  faulted `dup2` fails the attempt closed as a
  plain OSError outcome, and an unproven slot
  is closed as a placeholder rather than
  claimed. Reclaim windows remain cross-thread
  safe (r55-1): the slot reservation, `dup2`,
  and adoption windows — and the setup open that
  precedes them — run under a process-wide
  reclaim lock that pin opens also take, so no
  supervisor descriptor opens inside a reclaim
  window. The setup reclaim claims nothing from
  its snapshot diff (r62-5): the lock serializes
  supervisor opens, but an ordinary same-process
  open outside the lock can match the sampled
  identity and flags inside the window, and no
  generation evidence distinguishes it from this
  call's descriptor, so a setup descriptor whose
  registration an interrupt preempted leaks
  bounded instead of closing a descriptor it
  cannot prove it owns. A snapshot whose
  validation faulted on a live descriptor —
  including EINTR exhaustion, which used to omit
  the live descriptor and report a complete
  snapshot (r63-7) — is partial (r62-6):
  adoption requires completeness on both sides,
  while the direct slot path still proceeds. Close retries are
  description-verified (r56-1/3/5, strengthened
  r57-1): every bounded close retry — reclaim
  closes, the worker's and harvest's duplicate
  closes, and the setup directory close — retries
  only while verification proves the number still
  names the owned open description, so an
  interrupt delivered after a close landed never
  retries against a number a rival has reused.
  Verification is by kcmp against a guard
  duplicate held across the close, because the
  (device, inode, flags, offset) tuple alone
  cannot tell two independent opens of one
  directory apart — a rival pin or setup open
  shares the tuple exactly — and because a
  shared-description offset move (a stamp or
  restore) otherwise reads as a different
  description and leaks the close. The tuple
  remains the fallback when no guard can be
  proven, with bounded capture and verification
  retries; a verification that itself faults
  proves nothing and the retry leaks instead of
  closing blind (r57-2/3). The fallback tuple
  is generation-bearing (r61-11): identity
  capture, stamp, close, and restore all run
  inside the reclaim lock (r63-3), so the
  resting offset is never sampled before the
  lock from another operation's temporary
  sentinel and restored as the original. Before
  closing, the fallback stamps a randomized
  nonzero offset sentinel on the description
  and verifies the stamp landed, so a retry
  proves this description by its sentinel — an
  independent reopen of the same directory at
  the freed number sits at offset 0 and
  mismatches, where the bare tuple matched it
  exactly and the retry closed the rival. The
  stamp proof — identity, original offset,
  sentinel, and stamped identity — is recorded
  in the caller's receipt before the stamp
  lseek (r63-4), so a re-entry after an
  interrupt at any boundary past the stamp can
  prove the descriptor is still its own and
  reclaim it instead of leaking behind a started
  receipt, while an unproven stamp restores the
  offset and clears the recorded proof. When
  the stamp cannot be proven (an unseekable
  descriptor, a persistent stamp fault, or
  receipt-store exhaustion), a faulted attempt
  leaks instead of retrying on the bare tuple.
  The stamp is offset-safe on shared
  descriptions (r62-1): it is proven only with
  a restore handle held — reserved by slot
  `dup2` and recorded in the receipt before the
  `dup2` runs (r63-5/6) — through which the
  original offset is restored on every outcome.
  The handle closes verified through its own
  receipt in the fallback's finally, and a
  re-entry reclaims the recorded handle instead
  of discarding its known number after a
  one-shot close fault, so a worker's dup of a
  borrowed pin never leaves the pin at the
  sentinel. The kcmp probe
  self-tests on the caller's witness
  descriptor (r62-8/9) and allocates no pipe
  pair for a scan to misclaim or a boundary
  interrupt to leak. Caller
  re-entries replay a close receipt (r61-12):
  the verified close stamps the caller's
  receipt started before its first attempt
  and the outcome before returning, so an
  interrupt between the helper's return and
  the caller's closed-marking replays the
  recorded outcome instead of capturing a
  fresh guard — a guard duped from a reused
  number proves the rival's description and
  would close it. A re-entry with no landed
  proof leaks unless the number is provably
  gone, and receipt read or started-stamp
  exhaustion fails closed the same way
  (r62-2): no close proceeds without a
  durable started marker. Interrupts the
  capture, guard-scan, guard-dup, verification,
  and probe helpers absorb are noted into the
  close's recorded interrupt (r58-1) — a faulted
  helper proves nothing, but its interrupt still
  propagates instead of letting a cancelled
  call report clean evidence — and proven extra
  guards close through the same verified path
  instead of a single-shot close. The noting
  machinery itself retries bounded and never
  raises (r59-1): an interrupt delivered inside
  the note store, the take, the scan iteration,
  a capture return, or the kcmp syscall call
  notes and re-derives instead of escaping the
  close and leaking its guard — the take's
  captured note is sticky across its retries,
  so a clear that lands and then faults cannot
  reset it away (r60-1), the take and peek
  note faults raised inside themselves, so an
  interrupt at the take's clear or return with
  the store empty is captured and returned
  instead of swallowed, and the close's entry
  clear discards only the note predating the
  close, re-noting interrupts the clear itself
  raised (r61-1), and guard acquisition
  itself retries escapes bounded, so a probe
  or lock-boundary escape cannot abort the
  close before any close attempt (r60-3) —
  with the proven guard boxed the moment its
  number is known and recovered across return
  and lock-release boundaries, so a retry
  adopts the landed dup instead of leaking it
  and re-duping (r61-3) — and a verdict
  syscall answering EINTR, EAGAIN, or EPERM is
  unverifiable — the close leaks fail-closed
  with its guard closed rather than retrying
  blind. The kcmp
  probe caches unavailability only on a
  definitive answer (r58-2, extended r59-2): a
  transient pipe EMFILE, EINTR (r60-2), or
  ENOMEM (r61-2), a
  probe interrupt, a
  transient syscall errno (EINTR/EAGAIN), or a
  transient libc load failure (descriptor or
  memory exhaustion included) leaves it
  unprobed for the next close instead of
  demoting every later close to tuple
  verification forever, and guard acquisition
  retries a transient probe answer bounded
  before degrading its own close to the tuple. The guard closes
  through the same verified path one level deep
  and the deepest guard single-attempt, so no
  level retries a close it cannot verify; the
  setup slot is drained before its closes so a
  re-entered closing step cannot re-close
  recorded numbers. A sentinel stamp
  whose registration an interrupt preempts still
  restores the saved offset once the entry is
  terminal (r56-2), so a faulted stamp never
  leaves the sentinel offset on a caller's pin;
  the restore retries to the same bound as every
  other cleanup here and notes its interrupts as
  attempt interrupts instead of swallowing them
  (r57-4), and the stamp notes its own
  interrupts the same way (r58-1). A restore
  that exhausts its bound records the stranded
  sentinel (r58-3), so the next stamp on that
  descriptor restores the original offset the
  sentinel displaced instead of saving the
  sentinel itself as its restore target and
  making the pollution permanent, and a
  cancelled call never reports clean evidence.
  The registration itself is hardened the same
  way (r59-3): the stamp records its candidate
  sentinel before the stamp lseek lands, the
  exhaustion read retries bounded and notes
  its interrupts, and the registry insert
  retries bounded with preallocated
  plain-attribute fallback slots for a
  persistent insert fault, so no single
  faulted registration step loses the record
  and a second descriptor stranding cannot
  overwrite the first one's record before its
  next stamp consumes it; each store
  supersedes the other per descriptor, and
  the stamp prefers a slot record naming the
  offset actually on the description, so a
  stale dict record can never shadow the
  current stranded record (r60-4); slots are
  never evicted while their descriptor lives
  (r61-21) — any eviction of a live record,
  fixed-slot or oldest-first, loses that
  owner's recovery record and its next stamp
  saves the stranded sentinel as its restore
  target — so the slot list grows when every
  slot is occupied, reusing only a slot whose
  descriptor is provably gone (EBADF) when
  growth itself faults; and a stamp that
  finds no record but a nonzero offset on a
  directory descriptor restores to 0, the
  pre-stamp offset of every directory
  descriptor here, so a record lost past
  every registration bound still cannot make
  the sentinel permanent. A landed verified close removes
  exactly the registry entry it snapshotted at
  entry (r59-4), so entries for dead
  descriptions do not accumulate until a later
  stamp reuses the number, while a leaked close
  keeps its entry and a fresh entry registered
  for a reused number is never removed by an
  older close. Pin release closes are
  verified on the same terms (r57-5) and
  tombstone before removal (r63-15/16): the pin
  entry pre-installs its close receipt and
  closing flag, unpin obtains the receipt and
  descriptor bounded — failing closed with the
  entry untouched — tombstones the entry in
  place, closes verified through the receipt
  while still stacked, and removes the entry
  only after the receipt is terminal (landed or
  started). Lookup skips tombstoned entries, so
  a closed number is never handed out as a live
  pin; an interrupt after the tombstone leaves
  descriptor and receipt reachable for the
  bounded retry or orphan release, and
  receipt-install exhaustion cannot strand a
  close on `None`. The pin-acquisition rollback
  routes through the same tombstone unpin: an
  unproven removal leaves a non-adoptable
  tombstone whose receipt is terminal, and the
  orphan release only removes it. The worker's duplicate close records
  the helper's noted interrupt as its outcome
  (r61-18): discarding it let the bootstrap
  record no error and the harvest publish a
  clean result for a cancelled call. A failed
  descriptor listing marks the snapshot unknown
  (r61-16), never empty: an empty snapshot made
  every descriptor look new and adoption could
  claim a pre-existing independent open, so an
  unknown snapshot retries bounded and fails
  the attempt closed. The setup open and its
  registration share one guarded region
  (r63-9/10): the descriptor and append state
  are initialized before the try, so an interrupt
  after `os.open` assigned the number but before
  the append still reaches cleanup owning that
  number. An escape with the descriptor assigned
  registers it bounded or closes it through the
  drain receipt installed in the setup slot, and
  append exhaustion uses the same receipt path,
  so one descriptor never sits on two independent
  close paths and the drain cannot close a rival
  that reused the number. The setup reclaim still
  decides inside its lock window (r61-13): the
  decision retries bounded under the lock, the
  snapshot refreshes at every attempt window so a
  pin opened between windows predates the decision
  diff, and closing never rescans a stale snapshot
  — an undecided reclaim leaks bounded instead of
  claiming a later supervisor's pin. The
  borrowed-pin marker is recorded inside the setup
  open before it returns (r61-14), so no split
  assignment can enter closing with a pin number
  and no borrowed marker. The kcmp probe's pipe pair
  is acquired under the reclaim lock against a
  pre-pipe snapshot (r61-17): an interrupt
  after the syscall allocated both ends but
  before the assignment received them re-derives
  the pair from the snapshot diff — claimed
  only when exactly two new FIFO descriptors
  appeared — instead of leaking both numbers on
  every reprobe, and the pair closes in a
  finally so no escape between assignment and
  cleanup leaks it. Each unpin in a release
  is isolated (r57-6): one faulting orphan cannot
  abort the release and strand every later orphan
  across the bounded retries; the first noted
  interrupt propagates after every reclaim was
  attempted.
  The caller harvests the
  worker through its terminal flags, absorbing
  interrupts while it waits: the outcome is
  classified and the minimal evidence published
  before the entry is marked resolved, and the
  duplicate is marked closed only after its close
  returns, an interrupted close retrying. Every
  operation in the harvest wait is bounded — a
  persistently faulted worker construction, thread
  start, done read or wait, or claim-lock re-check
  fails the attempt closed instead of spinning —
  and a bootstrap whose flag stores persistently
  faulted settles through a bounded witness
  fallback: a recorded outcome, a completion, or a
  set done witnesses the finished bootstrap, and
  past the bound the harvest settles with ambiguity
  noted and the duplicate leaked, never closing it
  under a possibly live owner. The total wait is
  bounded on the same terms: a claimed worker
  whose fsync syscall never returns produces no
  witness at all, so past the cycle bound with no
  terminal outcome the harvest settles fail-closed
  the same way instead of stranding on a signal no
  thread will set, and the bounded attempt
  sequence retries — a late completion from the
  abandoned owner stamps only its own attempt's
  bound sequence, and publication selects the
  widest-coverage completion (sequence, then
  event), so the retry's stamp supersedes the
  late one however the appends order. The
  claimed bound counts claimed cycles only and
  governs the syscall wait, while an unclaimed
  bootstrap's claim or cancellation normally
  settles the harvest through the flags once its
  bounded claim section runs; a total bound
  counts every cycle beside it, because a
  bootstrap that dies without a terminal outcome
  — a persistent fault in the claim loop's
  handler reads or in the failed-claim
  cancellation store — never claims and never
  cancels, and counting claimed cycles only
  would strand the harvest on it forever. Past
  the total bound the forced settle's close
  cancels a still-pending claim under the claim
  lock before closing, so a live bootstrap
  arriving later observes the cancellation and
  never runs the target.
  Every duplicate
  close — at a non-terminal settle or in the
  closing stage — first cancels the claim under
  the claim lock, so a bootstrap still pending its
  claim is either observed claiming and leaks the
  duplicate to its owner or observes the
  cancellation and never runs the fsync on a
  descriptor number a later attempt reused; a
  cancellation that cannot be proven under the
  lock leaks instead of closing. The whole
  sync runs as an explicit stage machine — setup,
  attempts, settling, closing — inside one
  iterative loop whose substates re-enter on any
  interrupt, so finite interrupts at harvest,
  publication, or cleanup entries cannot exhaust a
  fixed stack of layers or recurse, and every
  cleanup helper is defined before the first
  fallible setup step, so a setup failure closes
  the descriptor and propagates its own interrupt
  unmasked. Re-drives of an existing substate are
  bounded beside the substates' own counters: an
  interrupt escaping a substate before its progress
  marker lands re-enters it with its internal
  counters reset, so a persistent fault at that
  line would reset every internal bound and strand
  the sync; finite escapes still re-drive and
  recover, and past the re-drive bound the attempt
  fails into the bounded sequence instead. The
  re-drive count is keyed to the (attempt,
  substate) it re-drives: escapes spent in an
  earlier substate reset only that substate's
  internal counters, and escapes spent in an
  earlier attempt must not consume a later
  substate's or attempt's budget, or a healthy
  attempt fails on its first finite escape before
  its completed worker is harvested. Each
  (attempt, substate) still bounds at the same
  count and attempts remain bounded, so the
  keying cannot reopen an unbounded re-entry,
  and an interrupt struck at the keying itself
  leaves the stage loop for the bounded safety
  net rather than skipping or double-counting
  the bound into a loop. Every
  retry in the machine is bounded:
  a recorder that raises on every call gives up
  its obligation (the box proof stamped by the
  minimal publication already proves denial through
  the box scan, so no ambiguity is manufactured
  after the known outcome), a persistently faulted
  settling or closing stage finishes with the
  interrupt noted, and a close interrupted past
  its bound leaks its descriptor — never reused
  while open, so no later close can hit a wrong
  descriptor — instead of spinning the sync
  forever. Persistent faults therefore terminate
  fail-closed everywhere finite interrupts retry.
  Interrupts classify by phase: while an attempt's
  outcome is unknown or ambiguous they classify
  ambiguity, and the phase settles in the harvest
  the moment a clean outcome — a stamped proof or
  a plain failure — is classified, before the
  inline recorder runs; later interrupts, at the
  loop-to-publication transition or inside
  publication itself, propagate without
  manufacturing ambiguity or stamping an unbounded
  marker past a completed attempt, because no
  syscall is in flight that they could have
  persisted. The minimal evidence — ambiguity
  flags when an attempt interrupt is noted, proof
  flags when a harvest classifies — is published
  incrementally through direct assignments and
  stamp merges, with no sampled read before the
  flags, so it stands in shared state even if every
  later publication step is itself interrupted;
  the settled publication then retries harvest,
  minimal evidence, and the completion recorder
  until it completes, never exhausting into a bare
  exit that discards known ambiguity or a holder's
  proof. Recorder completion is explicit evidence,
  never covered-list identity against a snapshot:
  the recorder stamps the call's token as its final
  action, inside the proof update or before a
  no-op return, so a recording interrupted at its
  return is told apart from a preempted update by
  the token's presence, a no-op recording
  terminates, and stale coverage is never mistaken
  for a landed update.
  A completion likewise settles unbounded
  ambiguity that arose before its attempt started —
  an attempt that started after the marker arose
  bound its coverage past every landing the
  ambiguous attempt may have persisted — publishing
  that proof without re-dating the marker past it;
  only ambiguity arising after the completing
  attempt started keeps the classification pending
  beside the proof. Publishing an older
  completion likewise never closes a newer landing's
  classification: the pending flag is recorded before the
  completion recorder runs, and the recorder preserves it
  in the same update as the proof whenever a landing or
  ambiguity past the covered sequence stands, so an
  interrupt at the recorder's return leaves proof,
  ambiguity, and pending classification coexisting.
  Ambiguity whose sequence reach could not even be sampled
  is unbounded: it is event-stamped past the completions it
  stands against, and the recorder keeps the classification
  pending beside a proof it postdates however the current
  sequence compares to the covered one, while a completion
  whose attempt started after the marker arose settles it.
  The marker recording itself can be preempted — at noting
  time and again at the publication's re-stamp — so the
  recorder also preserves the pending flag whenever the
  minimal publication retained ambiguity for the synced
  directory: the publication clears its unknown flags
  exactly when its completion settles the ambiguity, so a
  retained unknown at recording time always postdates the
  proof's coverage and the ambiguity readers never split
  (pending resolved beside unknown standing).
  The aggregate fallback attributes a landing by its own
  sequence and directory entries: a retry's sequenced
  landing credits even when the prior attempt's not_landed
  record still stands in place of the preempted record
  replacement, and neither the box's whole sequence nor a
  separate record vetoes it — a landed record carrying no
  sequence entry is explicitly unsequenced, no completion
  can be shown to reach it, and it stays pending beside
  the sequenced landing's proof instead of discarding it.
  The binding covers landings recovered from destination
  evidence rather than from a mutation's own completion: a
  landing whose classification an interrupt preempted is
  sequenced when the fallback recovers it, and only a
  completion recorded after that sequence — never the bare
  durable bit an earlier sync left behind — proves it durable.
  The completion publishes its durable bit and its sequence
  stamp in one update, so no interrupt point exists between
  the two: a box whose durable bit stands without a stamp
  beside recorded landing sequences proves no coverage at
  all, and only a box with no sequence evidence keeps the
  legacy reading that its recorded landings preceded its
  sync.
  A landing also counts only in the directory it landed in: a
  write whose rename landed in one directory and then raised
  rechecks the record path before recording, and a mismatch
  downgrades the mutation to uncertain instead of pairing the
  foreign landing with a later sync of the directory replay
  follows. A load that finds the record directory replaced
  mid-read reports the records unreadable, distinct from a
  readable denial, so no caller credits durable denial from
  a load that never read the directory it denies over.
  Seal classification is guarded the same way: a retry round
  whose pin names a replacement publishes nothing, a conclusive
  classification is written only while the record path still
  names the decision's directory, and a classification already
  recorded in shared state survives an interrupt that
  preempts its delivery — the retry helper reads the recorded
  state instead of substituting an unknown. Seal recovery
  applies the same binding before it reads: its pin must
  equal the decision's directory — the stamped identity,
  else the inspected identity the attempt bound its
  mutations to — so a path that switched to a replacement
  before the pin leaves the classification inconclusive
  instead of publishing the replacement's commit record as
  this decision's seal state. An unproven stamped identity
  publishes nothing either; it is recovered only from
  evidence already bound to the decision (the rename box's
  synced identity, else the inspected identity), never from
  a fresh path sample that could name a replacement. An
  attempt whose deciding load could not sample an identity
  binds no directory at entry, so its classification derives
  from the attempt's own evidence instead: the directory its
  seal rename recorded landing in — recorded at the rename
  itself, before any fsync could fail unstamped — else the
  directory its fsync stamped. A decision stamp sampled from
  the path after such an attempt never becomes its seal
  evidence, and with neither record proven the classification
  stays inconclusive rather than publishing a replacement's
  older commit as this seal's not-landed. An
  interrupted re-assertion likewise applies the
  current-directory check before accepting a commit recorded
  before the replacement, and pre-seal commit recovery pins
  the directory before its confirmation read, syncs only
  the pinned descriptor, and rechecks the path after the
  confirming fsync — a replacement landing during the fsync
  re-raises the original write error instead of proceeding
  to the marker unlink on evidence from two directories.
  Error returns perform the same
  directory-identity recheck as success returns: an unlink that
  landed in the pinned directory but reported an error after
  the path was replaced reports not landed for the directory
  replay follows. Seal recovery pins the record directory
  before its confirmation reads, so its confirming sync
  persists the directory the confirmation described, never a
  replacement that took the path in between; the pin's
  cleanup is registered before the pin is acquired, so an
  interrupt delivered as the acquisition returns — after the
  pin entry is registered, before the caller's cleanup could
  be entered — still releases the pin instead of stranding a
  descriptor a later same-thread sync would adopt after the
  path moved. The pre-acquisition pin snapshot is taken
  inside that same guard at every pin site: an interrupt
  at the snapshot releases nothing (no acquisition
  followed it, and no pin held before it is reclaimed as
  an orphan) and still clears any thread-local durability
  box the caller installed before the snapshot — a
  standalone write's temporary box, the rollback
  confirmation's box — instead of stranding it for the
  next same-thread write to adopt as caller-owned. The
  cleanup's snapshot slot starts empty and fills inside
  the guard, so the cleanup can tell "snapshot never
  completed" from "snapshot completed, acquisition
  interrupted" exactly. Every pin caller registers its cleanup the
  same way — the atomic write, the record unlink, the
  evidence count, rollback and fallback confirmation and
  recovery, the grant mutations, trio and sealed
  re-assertion and verification, both pre-seal pin sites,
  seal classification retries, and the fallback's
  verification rounds all snapshot the pin stack before
  acquiring and reclaim the orphaned entry an interrupted
  acquisition registered, so no acquisition return
  boundary anywhere strands a descriptor. Pin release
  is bounded-retry the same way (r55-2): an interrupt
  delivered as the release call is entered retries
  until the release lands (then propagates), and a
  release reclaims every orphaned entry absent from
  its snapshot, so repeated release-entry faults
  cannot grow the pin stack or strand a stale pin
  for a later sync to adopt. A pin's descriptor
  closes only when its release actually removed
  the entry (r56-4): a release retry after an
  interrupt that followed a completed unpin never
  closes the number again, and removal faults past
  the bound raise into the bounded release retry
  with the entry still on the stack and its
  descriptor still open — never stranded closed
  for a later sync to adopt after reuse. Reset outcome
  decisions classify the seal before any rollback mutation
  runs — rollback unlinks the commit record, and a durable
  seal classified only afterwards would read as missing — and
  the seal's rename box is shared into the decision before the
  seal write runs, so a sync that completed before an
  interrupt preempted the classification still proves the
  durable seal. Completion binding is per mutation, not
  per box entry: an unlink counts durable only when a
  completion recorded for its pinned directory reaches
  the unlink's own landing sequence — a sync that
  completed after the unlink started but before it
  landed persisted the pre-unlink state and proves
  nothing — and an identity sampling failure swallowed
  as unknown leaves durability unproven rather than
  zeroing the comparison into a pass. A landing whose
  directory-identity recheck fails is downgraded in
  shared state to uncertain, the one case where
  uncertainty overrides a recorded landing: the landing
  is a fact about the pinned directory only, so no later
  sync of a replacement directory may count it as
  denial made durable there, and covered-denial and
  sync proofs count a landing only in the directory it
  landed in. The fallback's verification load is bound to
  the directory its confirming fsync synced: the load reads
  descriptor-relative under a pin whose identity must equal
  the stamped and synced identities, and the identity the
  load reports having read must equal them too, so a load
  that read a replacement throughout — the path returning
  to the synced directory before the final sample — pairs
  no foreign marker with the sync; the round retries, and
  exhaustion leaves the classification pending with
  ambiguity recorded, never durable denial. A mismatch
  observed in any verification round is sticky for the
  whole verification: a later round that pins the synced
  directory but cannot read it does not erase the earlier
  round's evidence that the path left the synced
  directory, and only a successful verified load in the
  synced directory clears it. A replacement the pinned load
  itself detects — the path leaving the pinned directory
  between its reads and its post-read sample, then returning
  before the round ends — counts the same way: the load
  reports itself unreadable with the pinned directory as its
  inspected identity, so the replacement is recorded from
  the load's own replaced signal before the unreadable round
  is skipped, never dropped for the final sample to resolve
  as durable denial. Recorded replacement evidence counts
  even when no verification load completes: a pin failure
  whose sample named a replacement — the path restored
  before later rounds fail without sampling a mismatch —
  and a load that raised after setting its replaced signal
  both keep the classification pending, because gating the
  mismatch on a completed load would resolve durable denial
  over a path observed to have left the synced directory.
  The decision stamp likewise
  derives from evidence bound to the decision — the seal
  attempt's bound directory, the mutation binding, the
  inspected identity, the seal rename's recorded landing
  directory — before any fresh path sample, and
  the seal attempt records its bound directory when it
  runs (from its rename's landing record when no entry
  binding could be sampled), so failure-decision entry can
  never adopt a replacement as the seal's directory. A pre-seal
  recovery whose pin cannot even be acquired — the path
  gone or replaced by a non-directory — confirms nothing
  and re-raises the original write error. Confirmation
  reads are descriptor-relative
  under the pin that governs their confirming sync —
  seal recovery, trio re-assertion, and sealed-commit
  re-assertion all pin before they read and read
  through the pinned descriptor, and a load whose path
  no longer names the pinned directory fails closed as
  replaced — so verification evidence and sync evidence
  can never describe two different directories. Seal
  classification before rollback retries bounded rounds
  of rename-box proof and pinned confirmation, so a
  transient stat error or interrupt converted to
  unknown cannot hide a durable seal behind rollback;
  while classification stays inconclusive after the
  retries, rollback preserves the commit record (the
  marker, state, and init denial avenues still run) and
  the decision reclassifies before deciding.
  Re-assertion that exhausts its rounds with
  readable denial still standing visibly (the marker removal
  kept failing) never records a commit: success requires a
  claimable record, so the reset fails closed with the
  divergence recorded for a decision retry. Exhaustion
  with every trio read failing is likewise unresolved,
  never a clean failure, unless identity-bound landing
  proof is complete and the marker is proven absent in
  the stamped directory; and the sealed-commit
  exhaustion shortcut commits only when the trio is
  verified — by pinned reads, or by complete landing
  proof with the commit record proven present — so a
  rollback commit unlink that re-assertion could not
  repair never records a commit over a missing commit
  record. Record payloads
  are written whole or not at all (a short write is completed
  or raised, never fsynced and renamed as a truncated record,
  and the lock sentinel is written the same way so a short
  write cannot strand the flock), record reads are
  nonblocking regular-file reads (a FIFO, device, or symlink
  at a record name classifies corrupt instead of blocking
  the load or reading another file's bytes), and directory
  opens are nonblocking and directory-only, so a non-directory
  at the record path fails closed instead of wedging a pin
  or an fsync. A failed fsync is
  never treated as durable: the
  transition raises, the lock is released, and the persisted record
  still shows an interrupted lease or quarantine, so the next claim
  fails closed. The flock is released on every failure path —
  including a failure entering `running` and a failure writing the
  lock holder record — so a persistence failure can never strand the
  lock, and `close()` can always free a lease whose run never
  started. Reset is generation-bound, attempt-bound, and
  commit-record-gated: claims require the state record, the
  initialization marker, and a separate sealed reset commit
  record to all carry the same generation and the same
  reset-attempt nonce with no quarantine marker present. Each
  reset attempt mints a fresh nonce and advances the generation
  past every generation any JSON-parseable record carries as a
  valid nonnegative integer — the state record is always read
  for the scan even when another record is corrupt, and an
  otherwise malformed record (invalid state value, wrong
  schema, malformed nonce) still contributes its parseable
  generation, so a malformed record naming generation 9 forces
  the next attempt past 9, never back to 1; content that does
  not parse as JSON contributes no generation (and the fresh
  nonce still prevents any stale commit from validating the
  attempt). If any record is unreadable — a transient read
  error such as EIO, as opposed to corrupt content — reset
  refuses outright rather than guess a generation, so a stale
  commit record can never validate a later attempt. Reset
  asserts the quarantine marker, advances the initialization
  marker, writes a quarantined state record, writes the idle
  record under the attempt generation and nonce (visible but
  non-claimable: the marker is present and the commit record
  still carries the previous generation and nonce), writes and
  fsyncs the commit record unsealed while the marker is still
  asserted — so a commit fsync failure denies claims with no
  restore needed; if the commit rename is visible but its fsync
  failed, durability is confirmed with one more fsync, and only
  a commit record matching this attempt's generation and nonce
  may be so confirmed — then unlinks the marker and fsyncs the
  directory, verifies the attempt trio by re-read under the
  flock, and only then seals the commit record. Because claims
  require a sealed commit, the commit is not claimable until
  the unlink's fsync has succeeded: a directory-fsync failure
  on the marker unlink leaves an unsealed commit record that
  denies claims in the same boot even when every restore write
  and unlink also fails, and a crash before the unlink fsync
  can only resurrect the marker, which also denies. The seal
  rename is the commit point: a seal confirmed visible by
  re-read commits the reset in the same boot even if its
  directory fsync fails (a confirming fsync is attempted
  first); after a crash the unsealed record may resurrect,
  which denies claims — reboot denial after a seal fsync
  failure is bounded by storage behavior, never a grant. On
  any failure before the seal lands — including
  `KeyboardInterrupt` or `SystemExit` anywhere in the commit
  region, for example during the verification read after the
  marker unlink — non-claimable visibility is restored through
  independent avenues before the flock is released and the
  failure re-raised, each avenue attempted even when another
  raises a raw `OSError` or is itself interrupted: the
  quarantine marker, a quarantined state record, the init
  marker rewritten at the attempt generation with the committed
  nonce (which disagrees with both the committed and the
  attempt trio), and record unlinks that stop as soon as one
  lands durably and never remove the last evidence record (any
  single remaining record already denies claims by itself,
  while a record-free directory could read as fresh; restore
  re-reads the record afterwards and retries the marker and
  commit unlink if claims would still be grantable). Restore
  never writes a commit record and never rewrites the init
  marker onto the committed generation and nonce, so it cannot
  manufacture the missing evidence for a claimable trio. After
  the commit point the outcome is decided by durable state,
  not by fallible verification reads. An interrupt delivered
  from the seal rename itself is classified by a confirmation
  re-read (sealed for this attempt: landed; unsealed or stale:
  not landed; reads failing: unconfirmable) and by the rename
  boundary itself, recorded in shared state at the rename:
  positive filesystem proof — after an interrupt at the
  rename, the destination carrying the temp file's recorded
  (device, inode) AND reading back with exactly the sealed
  record's bytes — proves the rename landed even while
  commit-record reads fail, so a proven landed seal reaches
  the commit point and its outcome is decided by rollback
  durability. Inode equality without content verification
  proves nothing: an unrelated file can carry a reused
  inode number, so a destination whose bytes cannot be
  read leaves the landing unproven and the reset fails
  closed — there is no landed-but-unreadable
  classification, because identity without content cannot
  distinguish the rename landing from an inode-number
  coincidence. A missing temp file proves nothing (another
  writer may have removed it, and a stat failure reads as
  absence), and any stat error leaves the landing unproven.
  A rename that failed before landing leaves no such proof; with
  reads still failing the seal is unproven, the failure
  decision re-reads the commit record before deciding, and
  while it stays unreadable the reset fails closed — an
  unreadable commit record never yields a recorded commit,
  because the record may be the unsealed denial the failed
  rename left behind. The classification is recorded in
  place before the seal call
  returns, so an interrupt delivered at the call's return
  boundary — after the seal is durable, before the caller can
  unpack the result — is still decided by the post-seal rule
  rather than raising over the grantable record. A post-seal
  failure — a verification read returning EIO through the
  final in-lock re-read, an interrupt in that re-read, or a
  seal whose effect is unconfirmable — rolls back only when
  the rollback denial is proven durable: a restore avenue
  completed with its directory fsync (or a confirming fsync
  after a re-read shows landed, readable denial), so
  replaying the last durable directory state still denies.
  Each avenue records its landing and durability in shared
  state at the rename and fsync boundaries themselves, so an
  interrupt delivered after a rollback fsync completed but
  before its caller could record completion still counts the
  denial durable — the completed fsync governs the outcome,
  never the lost return. The recording is exact, never
  inferred from the kind of exception a sync raised:
  durability is recorded inside the directory fsync itself,
  immediately after the fsync completes, so an interrupt
  delivered before a rollback sync runs — sync-never-ran —
  leaves durability unproven exactly like a reported fsync
  failure, and only an interrupt at or after actual fsync
  completion counts the denial durable. Landing is likewise
  classified by positive filesystem proof (the destination
  carrying the temp file's recorded inode and reading back
  with exactly the payload's bytes proves the rename landed;
  a stat raising `FileNotFoundError` proves the
  unlink landed — absence inferred from a failed stat proves
  nothing), so an interrupt delivered before a mutation runs
  never counts as landed. The same recording covers every
  helper handoff in the reset paths: the seal classification,
  the rollback outcome, the re-assertion outcome, and the
  reset transition's own outcome are each recorded in shared
  state before the producing call returns, and the outcome
  decision itself is recorded and idempotent — so an
  interrupt at any return boundary (the rollback helper
  returning its outcome, the seal confirmation, the
  re-assertion, the persistence call, the transition), or
  inside the failure handler before it decides, still runs
  the durable-state decision (rollback, then seal
  re-assertion when rollback durability is unproven) instead
  of raising over the grantable record. An interrupt at the
  re-assertion fsync counts as proof of durable denial only
  when that fsync actually completed, by the same recording.
  When rollback durability cannot be proven — storage
  rejecting every restore mutation, or restore renames and
  unlinks landing visibly while every restore directory fsync
  fails — the sealed commit is the durable outcome: the
  commit stands, its sealed visibility is re-asserted over
  any visible-but-undurable rollback, and reset reports
  success. Re-assertion lands every mutation with its
  directory fsync deferred and fsyncs only after a re-read
  verifies the sealed trio visible, because a directory
  fsync persists every pending directory change: fsyncing
  after an early re-assertion write would make a
  still-visible partial rollback durable, and the remaining
  mutations landing visibly afterwards would mask that
  durable denial behind a reported success whose reboot
  replay denies. With fsyncs deferred, a successful fsync
  can only persist the verified sealed trio, a failed one
  leaves the fsynced seal in place, and no fsync runs at all
  while reads fail. Fsync ambiguity is sticky: a retry
  sequence is classified by every attempt, never by its
  first exception alone, so a mixed sequence (a reported
  failure, then an interrupt after the fsync completed,
  then a reported failure) stays ambiguous until a
  confirming fsync completes after the last mutation; no
  rollback, unlink, or re-assertion handler may clear the
  ambiguity except that confirming fsync. Ambiguity lives
  in the reset decision's shared outcome box, recorded by
  the directory fsync itself on the same line that records
  the sync ambiguous, keyed by directory identity
  ((device, inode) of the directory): a completing fsync
  clears only its own directory's ambiguity, because it
  persists only that directory's pending changes, so an
  unrelated directory's fsync on the same thread can never
  settle the state directory's ambiguity. When the
  directory identity cannot be read (fstat fails), the
  identity is unknown, never a path-based guess — two
  different directories at the same path would share a
  path key: ambiguity recorded under an unknown identity
  blocks later success claims for the path, a completing
  fsync with an unknown identity clears nothing (the
  directory at the path may have been replaced since the
  ambiguous sync), and only a completing fsync with a
  proven identity settles ambiguity, so an identity
  failure fails closed instead of clearing on a guess. An interrupted
  return — at a classification line, at a helper's return
  boundary — cannot discard it, and every retry of the
  same reset (rollback, re-assertion, the fail-closed
  fallback) carries it forward until a confirming fsync
  of the state directory completes. Commit recording is likewise
  seal-gated: re-assertion records a commit only on a
  completed fsync over the verified trio, a read-verified
  sealed trio, or a confirmed landed seal; rounds that
  exhaust with reads failing and the seal unconfirmed fail
  closed instead of recording success over a possibly
  unsealed record. A reported
  success requires the re-assertion fsync to actually
  complete whenever durability is ambiguous — an
  interrupt-ambiguous rollback or confirming fsync (an
  interrupt whose confirming retries also fail) may have
  completed and made denial the durable state, so an
  unproven confirming fsync fails the reset closed: denial
  is re-asserted and reset raises, keeping live claims and
  reboot replay in agreement. The fail-closed path raises
  only on proven denial: it re-asserts denial and raises
  once a confirming fsync completes after the denial
  mutations land and the durable state is classified by
  re-reading the disk. A completed fsync alone proves
  nothing about denial — it persists whatever directory
  state was visible at fsync time, which may be the
  sealed grant: when every denial mutation failed before
  landing, or when re-assertion landed the grant trio
  over an earlier denial mutation, the fsync persisted
  the grant instead — so denial counts durable only when
  a mutation actually landed (tracked at the
  rename/unlink boundary) and the post-fsync re-read
  does not verify the sealed grant: a sealed grant found
  standing keeps the commit, readable denial raises, and
  unreadable verification fails closed. The accounting
  is attempt-wide: a denial mutation the rollback landed
  earlier in the same reset attempt counts like one
  landed in the fallback, because the completing fsync
  persists it too; it stops counting when the grant side
  has since overwritten it, proven by a re-read
  verifying the sealed trio visible or by every grant
  avenue (init, state, sealed commit, marker absent)
  landing after the last denial landing. An avenue is
  recorded only on positive landing proof — the
  rename's return, or inode-plus-content proof after
  an interrupt; the marker-absent avenue only on a
  completed unlink or a proven-absent marker — and
  only for a record carrying the attempt's generation
  and nonce, so a stale or foreign rewrite can never
  complete the avenue set falsely; an avenue that
  cannot be proven landed (a rejected write, an
  interrupted unlink whose absence cannot be proven)
  leaves the set incomplete, and incomplete avenues
  are unproven, never an overwrite. A denial-side
  mutation whose landing is uncertain — attempted
  under interrupt or storage error, with neither
  positive landing proof nor proof it did not land
  (a surviving temp link after a rename, a record
  still present after an unlink) — invalidates every
  earlier grant proof, because it may have replaced
  the visible state those proofs described; only a
  mutation proven not landed leaves grant proof
  intact. It never counts as a landing for durable
  resolution, though: in the fallback, an unresolved
  mutation (interrupted, or recorded uncertain, with
  its destination unobservable) keeps the
  classification open — grant proofs stay revoked,
  the durable state is classified by re-read, and
  an unreadable classification stays pending with
  ambiguity recorded instead of resolving as durable
  denial over a state that may grant on replay. The durability box, however, records the
  uncertainty alone — never a landing: an
  uncertain-only box proves no durable denial after
  a confirming fsync, however the fsync completed,
  because only a per-mutation landed classification
  (or visible denial verified before the fsync)
  proves the fsync persisted denial. Consumers
  re-derive the uncertain mutation's landing from
  its destination state instead of promoting the
  uncertainty. The invalidation is interrupt-atomic: it
  lands as a single update swapping in the
  invalidated proof state, so no interrupt point
  exists between "mutation uncertain" and "proofs
  invalid", and the durability box is marked on
  every uncertain recording, sink or no sink. The
  fail-closed fallback additionally re-derives
  uncertainty from its own interrupted denial
  mutations and from quarantine-marker visibility
  after its confirming fsyncs, so classification
  never depends solely on a mutation's own recording
  having run — an interrupt inside that recording
  still fails closed over the synced marker. Landing
  classification is recorded per mutation — operation,
  target record, and attempt — and an interrupted
  mutation is excused only by its own proven
  non-landing: the fallback's marker write and commit
  unlink share one durability box, and a box-wide
  non-landing fact would let the marker's proven
  non-landing mask a commit unlink that landed under
  interrupt before its landing was recorded, letting
  the confirming fsync persist the missing commit
  record while stale grant proofs record a commit
  replay denies. Facts that only widen (some mutation
  landed, some fsync ambiguous) remain box-wide; the
  narrowing fact — proven not landed — never crosses
  mutations. A classification recording can itself be
  preempted — an interrupt at the recording statement
  leaves a proven non-landing unrecorded — so no
  consumer treats a missing record as proof either
  way: every consumer re-derives the landing from the
  destination state the mutation produced before its
  recording ran. The fallback reads its destinations
  directly (a marker absent proves its rename never
  landed, a commit record present proves its unlink
  never landed, and the converse presences prove the
  landings); the rollback avenues and the grant trio
  mutations snapshot each destination's identity
  before the write, and a changed identity afterwards
  proves the rename landed while an unchanged one
  proves it did not. A revocation an uncertain
  classification caused is undone from a pre-mutation
  snapshot only when that same mutation is then
  proven landed (as its grant avenue) or proven not
  landed; a destination that cannot be observed
  leaves the revocation standing and the outcome
  fails closed. A proven non-landing therefore
  survives an interrupt at its recording, and a
  completed fsync over an unchanged sealed grant is
  never recorded as durable denial. A failed
  destination stat is an unobserved destination, not
  a presence: it proves neither that the quarantine
  marker stands nor that it is absent, so it never
  counts as visible denial on its own — a mutation
  with its own proven non-landing stays excused
  however its destination stat fails, and only an
  observed identity, a recorded landing the
  destination does not contradict, or unresolved
  uncertainty counts as landed denial. The
  pre-write identity snapshots are taken inside each
  avenue's and mutation's own guard: an interrupt
  delivered at a snapshot leaves the identity
  unknown and the write still runs, so a snapshot
  failure never skips the remaining independent
  rollback avenues or grant mutations, and the
  recorded rollback outcome reports completion only
  when denial avenues actually ran. Each rollback
  avenue additionally runs behind its own guard: an
  interrupt that preempts an avenue's re-derivation
  or fold — and a further interrupt that preempts
  even that fold — records denial_unknown and the
  remaining avenues still run, so no sequence of
  interrupts inside one avenue skips the rest. An
  avenue counts as attempted only once its write or
  unlink is actually attempted, and the recorded
  outcome reports completion only when at least one
  avenue was attempted and the avenue loops
  finished. The grant marker unlink's
  proven-absence recording is likewise guarded: an
  interrupt while recording the marker-absent
  avenue inside its FileNotFoundError handler
  records uncertainty and the unlink loop retries
  instead of escaping.
  Grant-side uncertainty is symmetric: an unproven
  grant mutation revokes the grant proofs built
  before it (avenues, verified overwrite, completed
  fsync) and blocks every proof-based shortcut —
  landing-proof classification, fsync-completion
  recovery — until a fresh re-read verifies the
  sealed trio visible; seal-standing, which rests
  on the seal's own classification, additionally
  requires the quarantine marker freshly absent, so
  an uncertain marker unlink cannot leave denial
  visible over a reported success. A grant fsync's completion is recorded in
  the shared outcome at the fsync itself, superseding
  any stale denial flag in the same step, so an
  interrupt between the completed fsync and the
  commit recording cannot report failure over the
  durable grant trio. A denial fsync's completion
  is recorded the same way, symmetrically: when a
  directory fsync completes over denial — a denial
  mutation landed in its durability box, or the
  caller verified visible denial before a confirming
  fsync — the shared outcome records the completed
  denial fsync, the mutations it covered, and
  durable denial at the fsync itself, before any
  helper return or caller merge. The reset decision
  and the fail-closed fallback consult that shared
  proof directly, so an interrupt preempting the
  rollback caller's tuple merge, its guard
  assignment after an interrupted helper return, or
  the helper's recovery fold cannot lose a
  completed rollback fsync: the durable denial
  governs unless a later grant fsync completes over
  a verified trio and supersedes it. A grant
  rewrite merely landing visibly after the denial
  fsync does not supersede it, and a later fsync
  failing never erases the recorded proof — replay
  follows the completed denial fsync until a grant
  fsync completes. Denial fsync boxes accumulate
  append-only in the shared outcome, so a later
  fsync's box can never replace an earlier box that
  alone carries a completed denial fsync's proof
  (its recording preempted) before that later fsync
  even runs. Supersession is symmetric and total:
  a grant fsync completing over the grant — a
  verified trio, or complete grant avenues with no
  denial mutation landed since, as the fallback's
  grant classifications establish — records the
  grant completion in the same step that clears
  every denial completion proof it supersedes (the
  recorded fields and every retained denial fsync
  box), so the commit guard can never resurrect a
  stale denial proof over the grant the fsync just
  persisted, and a later denial landing clearing
  the grant proofs cannot resurrect it either:
  replay follows the grant fsync until a new
  denial fsync completes. The fallback's confirming
  fsync runs denial-side, so its box is never the
  grant box: its grant classification is witnessed
  in shared state before the grant recording runs —
  a re-read verifying the trio records the very box
  it classified, and complete grant avenues are
  ordered against the fsync by a grant-event
  sequence bound at the fsync attempt's start and
  stamped into the box with its completion, so
  avenues landing only after the fsync started can
  never borrow its completion. Every fsync box also
  carries the identity of the directory it synced,
  sampled from the open descriptor, and the
  decision's outcome carries the record directory's
  identity: grant and denial proofs alike accept
  only boxes whose proven directory identity
  matches the record directory's, so a same-thread
  fsync of an unrelated directory mints no proof
  and supersedes none — it persisted some other
  directory's state. Completion is per directory
  identity within a box as well: stamping a new
  identity invalidates the previous identity's
  durable bit, and the fsync's error path records
  a completion only when that call's own sync
  succeeded, so a record-directory fsync failing
  on every attempt inherits nothing from an
  unrelated directory's earlier completion. The
  fallback's durability decision additionally
  requires the directory it inspected through the
  path to be the pinned, synced directory: a
  record path replaced between the fsync's open
  and the fallback's stats — or before the fsync
  opens it — leaves sync evidence and landing
  evidence describing different directories, so
  the classification stays pending with ambiguity
  recorded, never resolved as durable denial,
  until a retry re-derives the mutations in one
  directory whose identities agree. An interrupt preempting
  the grant recording therefore cannot lose the
  completed grant fsync: recovery proves it from
  the witness, records the completion, and the
  commit stands exactly as the success path would
  have recorded it. An unreadable
  verification with attempt-wide denial outstanding fails
  closed the same way — the fsync may have persisted that
  denial, and no commit is recorded on a guess. The sync
  facts are recorded in shared state on every exit from
  the denial syncs — a fallback-landed denial plus a
  completed fsync whose pinned, box, and inspected
  identities agree records denial durable immediately,
  since the landed mutation was the visible state the
  fsync persisted, while an outstanding earlier denial
  records a pending classification — so an interrupt at
  the classification lines cannot lose a completed
  denial fsync or its ambiguity, and a retry re-runs the
  durable-state classification instead of standing on
  the seal. An unresolved classification — a pending
  classification, or denial already proven durable —
  blocks every commit recording until it resolves:
  re-assertion routes to the fallback classification (a
  confirming fsync over the current visible state, then
  the classification of exactly that durable state)
  instead of standing on the landed seal when its
  rounds exhaust, the commit-recording choke point
  delegates to that classification while a
  classification is pending and refuses outright while
  denial stands proven durable with none pending
  (re-asserting denial visibly so live claims agree
  with replay), a re-assertion success return counts
  only when the commit is recorded with classification
  closed, and a commit recorded beside a pending flag
  or a proven durable denial is treated as no commit at
  all — cleared, with the decision re-run — so
  `committed` never coexists with an unresolved
  classification, and a recorded `decision="commit"` is
  accepted only while that recorded commit stands. The
  classification resolves only by evidence: a verified
  sealed grant after a completing fsync (including a
  trio fsync over the re-verified trio) stands the
  commit and clears the flag; so does landing proof
  under unreadable verification — every grant avenue
  landed after the last denial landing (or a verified
  trio no denial landing has since cleared), no denial
  mutation landed in the fallback, and the confirming
  fsync completed, so the fsync persisted the grant and
  durable denial is never recorded over it, including
  when the fsync supersedes a denial proven durable by
  an earlier invocation; readable denial, or unreadable
  verification over outstanding denial without complete
  grant proof, fails the reset closed. Visible-only denial whose
  fsyncs cleanly
  report failure is provably not durable, so the sealed
  trio is re-asserted durably and the commit stands
  instead of raising over a record replay grants. That
  re-assertion verifies the trio visible by re-read
  before any fsync, so a trio write that fails part-way
  can never let a completing fsync persist a partial
  trio; readable denial left standing by a failed trio
  write is fsynced durable instead, and the reset raises
  over denial replay also denies. A
  verification read that fails (EIO, an interrupt,
  unreadable records) never records a commit once a denial
  mutation has landed — unreadable verification fails
  closed with denial standing, and durable denial raises
  whatever verification returns. One bound remains: an
  ambiguous fsync under persistent storage failure is
  indistinguishable completed-from-not, so the reset fails
  closed without granting (denial visible, caller raises)
  and replay follows whichever fsync actually completed;
  no outcome can be proven consistent in that window. A
  cleanly reported fsync failure instead proves
  non-completion, so the fsynced seal governs replay and
  the commit stands. The reset outcome guard also runs in a
  wrapper frame around the reset body, so an interrupt
  delivered at the body's finally lines themselves — which
  no handler in that frame covers — still reports a
  verified committed reset instead of raising over it; the
  wrapper's whole outcome decision — the recorded-outcome
  read, the branch on it, the release, and the return —
  runs inside one protected loop, re-reading the recorded
  outcome in the handler so an interrupt at any of those
  lines is absorbed and a recorded commit always returns
  success with the flock released (or raises
  `ReleaseIncompleteError` when the flock cannot be
  verifiably released).
  Post-commit reporting is likewise best-effort: an
  interrupt in the status re-read after unlock reports the
  committed outcome instead of raising over the sealed
  record. Reset therefore raises exactly when claims deny —
  live and after reboot replay — and reports success exactly
  when the sealed commit may grant; reset never raises over
  a grantable record. A denied claim's quarantine persistence
  carries the scanned generation into its rewrites, so it can
  never erase a malformed record's generation and let a later
  reset reuse it: a malformed generation-9 state refused at
  claim time still forces the next reset to generation 10.
  The same preservation holds when the generation is hidden
  by a transient read error instead of malformed content:
  claim-path persistence never rewrites a record the last
  load could not read, asserting denial through the readable
  records only, so an EIO-hidden generation-9 state also
  survives the denial and forces the next reset to
  generation 10 once reads recover. A
  failed reset
  never reopens claims — in particular, repairing a corrupt
  initialization marker cannot combine with a stale idle state
  file into a claimable world before the reset completes
  durably, and an idle record whose generation or nonce the
  sealed commit record has not committed fails closed.

Pre-mutation refusals (foreign tick owners, incompatible substepping,
frame-pair mismatch, handle or settings drift before the run) are not
quarantine: nothing was mutated by the supervisor, so the world returns
to idle and the lease is refused (`LeaseRefused`).

The supervisor never destroys foreign actors — not on refusal, not on
quarantine, not on reset. Removing a foreign client is an operator act
outside the supervisor, after which a reset may succeed.

## 4. Operator reset procedure

Quarantine is cleared only by `NativeSupervisor.operator_reset(note)`,
an explicit host operator action. There is no token and no automatic
path back to idle.

1. Inspect the world by operator means: confirm no foreign clients,
   TrafficManager, or ScenarioRunner instances are attached; confirm
   settings are the intended pre-run settings — including settings
   outside the supervisor's snapshotted clock-related subset, which
   the supervisor does not verify (restore them by hand if a dead run
   left the synchronous clock applied); confirm the world is the
   dedicated world the next lease will use.
2. Call `operator_reset` with a nonempty note recording the
   reinspection. The supervisor takes the host lock, re-reads persisted
   evidence, and re-runs every inspection. If any foreign tick owner is
   reported, the frame pair is inconsistent, or substepping is
   incompatible, the reset is refused and the world stays quarantined.
3. On success the state returns to idle with the reset note recorded,
   the quarantine marker is cleared (the only path that clears it),
   and corrupt evidence is **repaired**: the initialization marker is
   rewritten and the state file replaced, so a completed reset
   actually re-enables claims instead of leaving a corrupt marker
   reporting quarantined forever. The write order is
   generation- and attempt-bound (directory fsync after every
   step): assert the quarantine marker, advance the init marker,
   write a quarantined state record, write idle under the attempt
   generation and nonce, write and fsync the reset commit record
   unsealed while the marker is still asserted, unlink the
   quarantine marker and fsync, verify the attempt trio by
   re-read under the flock, and seal the commit record as the
   commit point. A reset that fails before the seal lands —
   including at the marker unlink's fsync with every restore
   write and unlink also failing, or an interrupt during
   pre-seal verification — leaves the world quarantined rather
   than briefly claimable, because
   claims require a sealed commit record agreeing with the state
   and init records on generation and attempt nonce with no
   marker present, the unsealed record denies on its own, and
   restore re-denies through independent avenues without ever
   removing the last evidence record. If any record is
   unreadable (a transient read error), the reset is refused
   before any write: generations are never reused on a guess,
   and the generation scan counts any parseable generation even
   in an otherwise malformed record.
   The next lease proceeds through the normal inspection path.

Reset destroys nothing and changes no settings; it records that a human
reinspected the world and that machine inspection agrees the world is
again dedicated and consistent.

## 5. Hard timeouts and the external worker

The supervisor enforces its deadline cooperatively: it measures the run
against `timeout_seconds` and quarantines on overrun (elapsed at or
past the deadline, matching the gated session's `>=` expiry), but it
cannot preempt a hung in-process runner. Hard process timeout enforcement
belongs to the external worker wrapper on the host (for example a
service manager timeout that kills the worker process). The contract
between the two is the persisted state: a killed worker leaves
`running` on disk, the next supervisor quarantines the world, and lease
reuse waits for operator reinspection. A hard timeout therefore never
silently returns a possibly-dirty world to service, and no code path
retries the episode automatically.

The launcher binds the worker's pidfd and procfs identity in the masked
handoff that creates the `Popen` child. If either proof is unavailable,
launch fails closed: the private child is killed and reaped, its pending
pidfd is closed, and no reply can be accepted. Collection receives this
captured identity and cannot replace a missing launch identity with a
later lookup by numeric PID. Tests that replace `Popen` must therefore
provide a real identity-bearing child (or explicitly exercise the refusal
path); a PID-less mock does not model a worker eligible for collection.

## 6. Verification status

Verified with fakes (`tests/test_native_supervisor.py`, 139 tests):
simultaneous claim with exactly one winner and no concurrent episodes;
live lock never stolen; foreign tick owners and incompatible substepping
refused before mutation; handle drift refused; foreign frame increment
and frame-advance mismatch quarantine; untouched guard, incomplete
guard record, and grant-bound tick-count mismatch quarantine; zero,
short, and long run-time tick declarations refused before mutation
while an omitted count uses the grant-bound value and releases the
lease; malformed run calls (oversized, non-finite, or boolean
timeouts, misspelled keywords, extra positional arguments, a
duplicate runner argument given positionally and by keyword) refuse
without stranding the lease or the flock, while the keyword-only
runner form runs clean; closing a stale lease cannot release a
newer lease's flock, and a `close()` racing run start cannot drop
the flock ahead of the runner; a clock failure after invocation
quarantines and releases, and before invocation releases with the
next claim quarantined; a return at exactly the deadline
quarantines while one just under it cleans; a caught duplicate-frame
guard mismatch latches and quarantines; a result echoing a mutated
plan digest, omitting the digest under a plan grant, or carrying a
digest under a horizon-only grant quarantines; a run-time timeout
above the grant-bound plan timeout refuses before mutation and an
overrun beyond the plan timeout quarantines; timeout and late return
quarantine with subsequent claims denied and no retry; uncertain
teardown quarantines; `EpisodeCleanupError` after a full bound run
quarantines despite matching inspections, as do a renamed
`EpisodeCleanupError` subclass and a plain runner exception with no
teardown evidence; only a runner failure carrying positive teardown
confirmation with verified cleanup returns to idle; an unconfirmed
cleanup status quarantines; `close()` during a run preserves the
flock until verification; operator reset re-enables leasing, refuses
while foreign owners remain, and repairs a corrupt initialization
marker so claims succeed again; directory fsync failures fail closed
(transition raises, next claim quarantines; a reset that cannot
durably clear evidence keeps quarantine); a fsync failure entering
`running` or writing the lock holder record releases the flock
instead of stranding it, and a reset fsync failure after the
init-marker repair or after the marker unlink keeps quarantine, as
does a combined unlink-fsync failure with every restore write
failing; a `KeyboardInterrupt` at the post-unlink verification
read or during a restore avenue still denies claims, an unlink
fsync failure with every restore write and unlink frozen denies
through the unsealed commit record, a seal fsync failure commits
consistently in the same boot, a post-seal interrupt rolls back
only when the rollback denial is proven durable and otherwise
the commit stands — including transient EIO through the final
verification read with restore frozen, restore directory fsyncs
failing after a successful seal fsync (reboot replay of the
last durable directory state grants consistently with the
reported success, and denies when the rollback fsyncs succeed),
an interrupt delivered from the seal rename itself, and an
interrupt in the post-unlock status read — across an adversarial
matrix of post-seal interrupt points and restore storage modes
asserting reset outcome matches grant outcome live and after
reboot replay (never a raise over a grantable record) —
including an interrupt delivered at the seal call's return
with restore frozen and verification reads returning EIO,
the sequence where rollback directory fsyncs all fail
but a re-assertion directory fsync succeeds, which must
persist the verified sealed trio rather than the partial
rollback, an interrupt delivered after the first rollback
directory fsync completes but before its completion is
recorded (the durable denial governs: reset raises and
reboot replay denies), and an interrupt at the reset
transition's return boundary after persistence completes
(the committed reset is reported, live and after replay),
a mixed EIO/interrupt/EIO rollback fsync sequence whose
ambiguity stays sticky until a confirming fsync completes,
visible-only denial with cleanly failing fsyncs standing
down for a durably re-asserted trio, a verification EIO
after durable denial never recording a commit, an
interrupt at the wrapper handler's own outcome check
reporting the recorded commit, a release `fstat` EIO
retaining the lock registration until the descriptor is
verifiably closed, a same-inode replacement
description keeping its flock across the original hold's
close retry, a rollback-landed marker persisted by the
fallback fsync under EIO verification raising instead of
committing (with the no-rollback-denial control still
committing), an unrelated directory fsync leaving
state-directory ambiguity intact through the re-assertion
retry, a fallback fsync completing over a re-asserted
grant trio reporting the commit replay grants (with the
standing-denial control still raising), directory
identity failure preserving ambiguity across a
replacement directory's fsync, a seal rename interrupted
with its temp file removed independently (or its stat
returning EIO, or its inode number reused without the
sealed bytes) staying unproven, a retained `ReleaseIncompleteError` still
reaping once `fstat` recovers, and acquire succeeding
under the modeled ext4 seek bound with the content token
distinguishing a same-position replacement
— restore
never unlinks the last evidence record, a size-zero or
partial lock file (including one raced into existence between
the evidence check and lock acquisition) refuses fresh
initialization, a `KeyboardInterrupt` at the holder-record
fsync, during holder-record serialization, at holder
registration just after `flock()` succeeds, on the
token-return line, or after `acquire()` returns but before
the caller records the token releases the flock for a rival
kernel flock with `held` truthful throughout, a lying or
raising `Fraction` subclass timeout is refused outright and
cannot strand the lease while an exact `Fraction` mutated
inside the runner cannot move its validated deadline, and a
malformed record carrying generation 9 forces the next reset
past 9 even when a denied claim's quarantine persistence
rewrites it first, and the same holds when that generation
is hidden behind transient EIO during the denied claim;
startup recovery re-reads under the lock and adopts a rival's
completed cleanup instead of overwriting it, while a still-interrupted
lease quarantines; quarantine persists across supervisor instances;
deleting the state file (after quarantine or after clean idle),
deleting the quarantine marker, replacing the state file with a
forged idle record, and corrupting either marker all fail closed with
claims denied until operator reset; a fresh directory initializes
with markers first and a state file without an initialization marker
is rejected.

Fix round 64 (Sol R48) closes the invocation, stamp, slot, and
claim-lock handoff windows the R48 verdict named. Run invocation
tokens are created inside the guarded region and claimed and
released under the supervisor mutex, so an interrupted run can
neither strand the flock before publication nor release a second
invocation's hold; the incomplete-release marker is the held
token's own weak reference, stored bounded and honored only while
it names the live hold, so a stale mark cannot reap a newer hold.
Verified closes arm their receipt through a checked store — an
unrecordable arm stops the close instead of letting replay
fresh-close a rival's reopen — and the fallback keeps its stamp
as generation proof through the close at every depth, restoring
the resting offset afterwards through the restore handle or,
at the depth cap, through the descriptor itself while the stamp
still proves it this close's; a faulted close records
not-landed proof from its stamp verdict so replay reclaims
rather than counting an armed resting tuple landed, and a
landed close with no alias left leaves its stranded-stamp
record for the next capture on the description to restore. A stamp displaced by a
later registered stamp on the same description is proven by its
randomized sentinel and reclaimed, a stranded-stamp record drops
only once restoration is proven, published-but-unused restore
slots close through their receipts, and worker, guard, and setup
reservations receipt-close an assigned-but-unadopted slot from
layered finallys so a fault at a handler's first statement cannot
lose the number. Claim-lock releases run through a bounded
release retried as a unit at every handoff, release faults note
into the fsync evidence like acquisition faults, a stale hold
record is refused because ownership derives from the lock
itself, a release frees only a hold the releasing thread
provably owns, and a duplicate bootstrap stamps terminal state
with its own local claim token, never the owner's. A pin
tombstone is terminal only on a landed close receipt, so an
armed-but-unlanded pin close keeps its record for replay.

Fix round 65 (Sol R49) makes every close proof attempt-scoped
and success-consuming. A lease run's parse, dispatch, and
invocation creation all sit inside guards that reap an unclaimed
lease — stamp, consume, and release under the mutex — so no
pre-claim escape strands the flock, and a faulted invocation
creation can no longer match an unclaimed lease's empty stamp.
The fallback keeps its stamp on the description through every
close attempt and retries only against the stamped identity; the
not-landed marker records only at loop exit after a verdict
proves the final attempt did not land, and arming a new attempt
consumes any prior marker, so a proof minted by one attempt
cannot authorize a later attempt's fresh close. At the depth cap,
where no alias survives to restore the offset through, the
resting offset is restored before a single armed attempt under a
recorded pre-restore intent; a faulted attempt there is ambiguous
and never retried, and replay of a pre-restored receipt fails
closed instead of counting the resting tuple landed or
fresh-closing it. Restoration runs only once a close outcome is
proven — landed, or a verdict proved it did not land — and the
restore handle stays published, unclosed, while the outcome is
unproven, so replay's stamped verdict still proves ownership
instead of reading a restored tuple as landed over a live
descriptor. A displaced stamp authorizes reclaim only with
continuity proof (an unarmed receipt, a not-landed marker, or a
kcmp match against the recorded restore handle), never on
registry presence alone, so a later operation's sentinel cannot
authorize closing its descriptor. Stamp records survive a failed
restoration: an unproven stamp keeps its candidate proof and
registry record until a probe proves the stamp landed, the
restoration landed, or the description is gone; a record stays
live until a capture through a surviving alias restores from it,
and registration refuses new stamps at capacity instead of
evicting a record an alias may still capture from. Guard closes run through receipts in
a finally armed before the guard branch, slot receipts are
preallocated before their opens so layered finallys replay one
receipt instead of minting fresh closes, and adoption everywhere
— guard recovery, worker dup adoption and reserve, unadopted
slot cleanup — verifies receipt state strict: a spent slot
(recorded arm, no landing proof) is never adopted or dup2-ed
over, and an unreadable state fails closed. Restore replay
reads strict, replaces a recorded placeholder only after its
close lands, and keeps a live child handle's entry when its
identity is unprovable, reporting the parent unlanded for
reclaim. The harvest claim-lock re-check arms its release
finally before acquiring, a RuntimeError release proves
nonownership before the hold record clears and keeps draining
until the lock is actually free, and recovered ownership and
hold-record faults note into the fsync evidence like
acquisition faults. Residuals unchanged: a bounded leak when
descriptor identity is genuinely unprovable (including a
pre-restored depth-cap close whose outcome faulted), a
foreign dup2 onto a reserved slot out of scope, operator
storage replacement acceptable, and sentinel collision
negligible by randomization.

Fix round 66 (Sol R50) closes the boundary windows the round-65
proofs opened at their own publication edges. The public-run
reaper's claim is one stable stamp, so a reaper retry recognizes
its interrupted claim and resumes the release instead of reading
the stamp as a real invocation's. The guard's proof objects exist
before acquisition runs, acquisition itself runs inside the
cleanup finally, and the guard publishes into the target receipt
in one store the moment it is acquired; an unpublishable guard
never guards a close, an unlanded guard close keeps the whole
close unlanded for replay, and a fresh attempt reclaims a prior
recorded guard before publishing over its entry. Guard cleanup
never heals an in-flight close's stamp: while the target outcome
is unproven — not landed, no not-landed marker — the guard close
and every nested guard or restore-handle close suppress healing
of that sentinel, so the stamp stays as replay's generation
proof instead of the resting tuple reading as landed over a live
descriptor. Replay is non-destructive: an unverifiable verdict, a
pre-restored ambiguity, or an unproven stamp preserves the
restore handle, the guard, and the stamp exactly as recorded and
fails closed, reclaiming children only once the target outcome
is proven, and landing itself gates on the recorded children
reclaiming, so no landed outcome publishes over a live child
whose only record a tombstone removal would discard. The
not-landed marker follows its checked store: an exhausted store
leaves the stamp on the description for replay instead of
restoring without a durable marker. A displaced stamp verdict is
tri-state — continuity proven and restored, number proven not
this close's, or displaced with continuity unproven — and the
unproven case fails closed instead of completing a live target;
continuity through the restore handle requires a live witness,
never a spent slot. Restore adoption gates on the child receipt
before any tuple probe: a landed slot is spent and replacement
reserves a fresh number, an armed slot resolves through its own
replay first, and an unreadable receipt fails closed. Stamp
publication is one generation-bound proof store, proven means
recorded True inside that proof, and the may-have-landed flag
sets before registration so an interrupted candidate retires
instead of abandoning a registry record.
Stamp records are never marked dead on a landed close's say-so —
a surviving alias outside the receipt may still carry the
sentinel — and growth is bounded at registration, which refuses
new stamps when the registry holds only live records. A worker
slot clear that exhausts fails the attempt closed before any
dup2. A receipt-free close publishes its restore handle into
the stamp record, and the next capture that heals the stamp
reclaims it. Compatibility claim-lock releases prove
nonownership through a witness thread that acquires and releases
the lock, never through a same-thread probe a reentrant wrapper
answers by adding a recursive hold. Descriptor identity carries
the per-descriptor flags alongside the description tuple, so an
ordinary dup of a surviving alias onto a just-freed number —
same description, same sentinel, descriptor flags cleared by
dup — proves the owned close landed instead of retrying into
the replacement, in the fallback retry, the guard retry, the
not-landed marker, and the displaced-stamp verdict alike.
Residuals unchanged: a bounded leak when descriptor identity is
genuinely unprovable, a foreign dup2 onto a reserved slot out
of scope, operator storage replacement acceptable, and sentinel
collision negligible by randomization.

Fix round 67 (Sol R51) binds every stamp proof to its attempt
generation: a fresh attempt bumps the generation in one checked
store before any other mutation, the candidate and proven flags
publish inside that single proof object, and no exhausted store
can leave a candidate paired with a prior attempt's proven flag
for replay to inherit. The landed outcome publishes only as
the last store, after the child gate, so no receipt consumer
reads spent over a live child. Every exhausted read is unknown,
never empty or false: a faulted displaced probe proves landing
only for a provably gone number, an exhausted registry lookup
leaves continuity unproven, and an unreadable orphan slot keeps
its record. The displaced witness proves itself a live alias —
its receipt's stamp names the description proven, and its
number still matches that stamp — before any kcmp verdict, a
landed witness proves nothing about the target, and continuity
publishes the not-landed marker before the restoration seek, so
an exhausted confirmation probe never leaves a live descriptor
at the armed resting tuple unmarked. Heal suppression is a set
threaded through every child reclaim, guard acquisition, and
orphan close, unioning instead of replacing, so child replay
cannot heal an outer close's live stamp. Guard publication is
ensured in the cleanup finally on every path, the box clears
only behind a confirmed publication, and an unpublished
unlanded guard publishes into a stamp record tagged with its
target receipt — its own record, or the target's once stamped —
so replay and capture reclaim it instead of the fallback
reporting success over it; record drops reclaim published
orphans first and mark the record restored when a reclaim
fails, keeping it reachable for the next capture. Registry
retirement is a single-store state flip verified by read-back,
and retired records evict at capacity, so an exhausted pop no
longer leaves a candidate registered live. The reaper records
each lease in a reap-pending set before its first attempt, and
status and lease acquisition drain it on entry, so retry
exhaustion no longer strands the flock unmarked. Compatibility
claim-lock ownership derives from the lock itself — a witness
proving it free, else a recursive probe distinguishing this
thread's hold from another's — an acquisition that landed and
then raised is adopted instead of undercounted, the release
drain ends only on witness or probe proof, and the witness
falls through to its own release attempts on any acquisition
fault, so it never returns while holding. The guard captures
its descriptor-flags baseline at acquisition, independently of
the full identity capture; a missing baseline stops the retry
instead of proceeding on kcmp alone, and the not-landed marker
requires a conclusive flags verification against that baseline,
withholding the marker when the reads fault.

Fix round 68 (Sol R52) closes the boundary windows each proof
mechanism opened at its own publication edge. Recovery
references are pending-first: reap registration writes a
verified attribute channel beside the pending set before the
first claim attempt, the incomplete-release mark reports
read-back proof and an unconfirmed mark keeps the
registration, an enter-only claim-lock acquisition records a
pending intent before entering, and an unpublished guard
publishes through verified channels ending in a preallocated
pending list the finish gate and replay consult. Stamp
lookups go through one accessor over the stamp registry — the
drop and finish gate no longer consult the worker-dup registry
— and every scan and read is tri-state: an exhausted orphan
scan, registry read, or receipt state is unknown, never empty
or landed, and completeness flags set only after the record
they describe is evaluated. A capture scan processes every
record naming the description, and a record holding an orphan
slot stays reachable whether or not its restored mark landed.
Heal suppression rides in the receipt itself, unioned at every
entry, so a nested cleanup that drops the parameter still
cannot heal a live outer stamp; a spent placeholder restore
entry clears behind its landed cleanup, and the restored
shortcut requires the witness stamp to name the description
before it proves landing. A stamp attempt stores its
generation floor before its proof, retiring every older proof
in the receipt state, and an unlandable floor aborts the
attempt before any marker is consumed or close armed. Guard
cleanup exhaustion reports unlanded, the box clears only
behind a landed close or a confirmed publication, and the
cleanup finally publishes only a cleanly read,
identity-verified receipt. Compatibility claim-lock ownership
is one atomic observation under an ownership mutex: witness,
probe, and hold record judge the same lock state, the probe
reconciles a landed-then-raised acquire through a balanced
release before retrying, a held lock with this thread recorded
proves the hold on nonrecursive locks, and the witness
releases only a hold its own acquire proved, retrying past
any finite fault count instead of terminating while owning.

**NOT RUN — host evidence pending.** The following require an
owner-approved dedicated GPU host (T02) and are T24 qualification work,
not established by this card:

- Real CARLA inspection wiring against a live server (settings, frame,
  and handle helpers in `opg/native_supervisor.py` are duck-typed and
  unexercised against a server; tick-owner detection on a real host —
  including how TrafficManager/ScenarioRunner presence and unowned
  clients are enumerated — is operator wiring that does not exist yet).
- Two-process contention against a real server, foreign-client tick
  injection, and hard-kill recovery on the host.
- Any claim that the lock, inspections, and frame checks together
  establish sole tick ownership on a real deployment.

Until that host work runs, native execution remains blocked and this
supervisor is a fake-verified lease core awaiting its host.

- Delivery and durability classification are interrupt-exact at return boundaries: tokens and leases are delivered through pending slots with frame locals cleared, so a retained traceback cannot pin an undelivered flock; descriptor release verifies the open-description sentinel (inode, 16-byte content token, bounded sentinel file position, `F_GETFL` flags) before closing, so a retry never closes or unlocks a same-inode replacement description, an `EIO` identity check retains the registration until the owned descriptor is verifiably closed, and a recorded incomplete release is reaped by later lock observations even while the caller retains its exception; directory-fsync durability is recorded by a confirming retry fsync, so an interrupt after a completed sync is never misclassified as undurable, and fsync ambiguity is sticky across mixed retry sequences, keyed by directory identity, until a confirming fsync of the same directory completes; seal landing requires positive inode-plus-content proof (a missing temp file, a failed stat, or an unreadable destination proves nothing); the fail-closed reset path raises only on proven-durable denial classified against the durable state, accounting for denial landed anywhere in the attempt and for grant avenues (attempt-bound, positively proven landings only) landed over it, an unresolved denial classification (pending, or denial already proven durable) blocks every commit recording until the fallback classification completes it — the recording choke point delegates while pending and refuses outright over proven denial, and a commit decision is accepted only with the commit recorded classification-closed — a completed fsync over complete grant avenues with no fallback denial landing classifies as a grant even when verification reads fail (durable denial is never recorded over a grant the fsync persisted), a failed verification read otherwise never records a commit over landed denial, and the wrapper's recorded-commit return absorbs interrupts at its own outcome check; a verified reset reports its recorded success even if final reporting is interrupted; and reset failure reporting works on Python 3.10 (no `sys.exception()`).

## 7. Redesign round 1: fresh-process worker substrate (tickets 1–3)

Status: implemented and isolated. The process-per-lease redesign
adopted 2026-12-10 replaces the in-process ownership core of
sections 1–6. Round 1 builds the substrate — fresh-interpreter
launcher, bounded raw-descriptor flock ownership, and
single-record persistence/recovery — alongside the legacy path.
Entry points switch and the legacy machinery is deleted in ticket
7; the domain checks move into the worker in ticket 4, reset in
ticket 5, and legacy cutover in ticket 6. Until then the worker
path (`NativeSupervisor.run_once`, `NativeSupervisor.initialize`,
`NativeSupervisor.inspect_state`) is not wired to production
callers, and sections 1–6 remain the shipped contract. Nothing in
this section is host evidence; T24 still owns real-host inspection
and qualification.

### 7.1 One fresh interpreter per operation

Each operation — lease attempt, initialization, or state
inspection — runs in one short-lived worker process
(`python -m opg.native_supervisor --worker`). The parent launches
and waits; it holds no lease descriptor and never writes state.
The request is a bounded JSON object (64 KiB) carrying paths, a
worker-side provider factory selector (`module:attr`), JSON config
value data, and the lease binding values. The worker validates
the request completely before any mutation — paths are bounded,
NUL-free file paths whose raw final components name files (a
trailing slash or `/.`/`/..` final component is refused, never
normalized away), every derived name (state, legacy markers,
publication temps) fits the filesystem name bound before
anything is created, lock and state name different files
(publication replaces the state pathname, so a state path naming
the lock inode is rejected), config numbers are finite, numeric
binding fields are range-checked without float conversion (a
huge JSON integer is refused, never an escaping overflow), and
the plan digest is an exact 64-character lowercase hex string.
Configured paths are then canonicalized to absolute form by
descriptor-relative directory traversal, including manual,
component-wise symlink expansion (bounded to 40 links); the final
component is preserved verbatim. This rejects kernel-invalid
traversal even when a symlink target contains a regular-file
component followed by `..`. The resolver closes its temporary
directory descriptors before provider code runs. Canonicalization
completes before any factory code runs, so a factory that changes the
worker's working directory cannot redirect relative ownership
paths. The worker then resolves and constructs providers
locally (import and construction are mutation-free and complete
before the first lease-owned open), and only then pins
directories and opens the flock. Arbitrary closures, live
clients, and lock descriptors never cross the boundary.

The child's inherited descriptor set is exactly its standard
streams (pipes created by the parent): `close_fds` is on, no
descriptors are passed, and every worker open is `CLOEXEC`. The
reply is a bounded JSON object on stdout, usable only after
confirmed worker exit with status 0 and strict result validation:
each operation's outcome must carry the exact state, result, and
runner facts that operation can produce. A malformed success
reply (for example an `initialize` reply claiming `completed`
with `running` state) and a self-contradictory failure reply (a
`refused` or `unavailable` outcome claiming the runner was
invoked, or a `quarantined` denial that disagrees with its
runner facts) are unknown outcomes, never definitive results.
Reply collection enforces the 64 KiB cap during capture — stdout
past the cap kills the worker, and stderr is drained and
discarded past the cap so a flooding worker can neither exhaust
parent memory nor block on a full pipe. All post-launch
collection setup (selector and pipe registration)
is covered by cleanup: any exception after the process starts
signals verified identities, attempts bounded reaping, closes all three parent pipes, and
reports an unknown outcome. A single selector loop writes nonblocking stdin while draining stdout
and stderr; there is no writer thread, thread-start fd-reuse window, or
writer join. T22 samples an absolute `CLOCK_MONOTONIC` deadline immediately before `Popen` on stock Linux; process creation and collector setup consume the worker budget. A worker outcome is eligible for acceptance only when the parent observes pidfd exit readiness and then samples the same clock strictly before the deadline, with no timer expiry reported in that poll batch. If timer expiry wins, both descriptors are ready in the same batch, or the post-readiness clock sample reaches or exceeds the deadline before timely exit has been established, T22 records `outcome unknown`. The two-second finalization cutoff is anchored to that timely-latch sample, before reaping. EOF is accepted only after a clock sample strictly before the cutoff; timer readiness in the EOF batch or a sample at/after cutoff rejects the reply.

`P-deadline-reject` is preserved. A worker that exits at or after the deadline cannot produce an accepted outcome. `P-deadline-accept` is weakened. A worker that exited before the deadline can produce `outcome unknown` if the parent fails to establish timely exit before the deadline. This is an availability cost and can require a reset cycle. Durable state is inspected before any retry, interrupted leases are quarantined for explicit reset, and an unknown outcome cannot authorize a grant. The leader identity `(pid, starttime, session, pgid)` is captured at launch. Exit probes use `waitid(WNOWAIT)` so the leader remains unreaped and pins its PID/PGID through cleanup and the publication decision; exit status is captured at the readiness latch and verified again at reap. Before signaling, cleanup requires `/proc/self/ns/pid` and the leader and member `/proc/<pid>/ns/pid` links to have the same namespace inode, and verifies each member against its pidfd `Pid:` field and a fresh stat read. Any unverifiable identity disables group signaling and permits only a leader pidfd attempt with an unknown outcome. Numeric PID signaling is never used after identity pinning. Cleanup stops verified live members through pidfds, confirms each is stopped (`T`/`Z`/gone), and rescans until no new live members appear (up to eight rounds); residual live members re-enter pin, stop, verify, and kill cleanup. Only a clean final scan completes. An incomplete scan or residual live member is unknown and retained in the orphan registry as a group cleanup obligation; sweeps retry that cleanup and remove the entry only after the group is clear and the leader is reaped. A third party sending SIGCONT during cleanup is outside this fault model. Popen launch, timerfd/pidfd acquisition, and owned-fd close work run in helper threads so main-thread signal exceptions cannot split a syscall from publishing its ownership. One lock guards orphan registration and sweeping. Workers that outlast the bounded wait are reaped opportunistically by later sweeps, not guaranteed immediate reaping. Empty selector chunks are intermediate waits until timer readiness or an absolute-deadline clock sample establishes expiry. A descendant holding stdout past finalization prevents acceptance of a partial reply. An incomplete stdin write makes every reply unknown; transient `BlockingIOError` retries the remaining request, while a broken pipe closes stdin. On timeout, writing stops and parent pipes close. A
missing, malformed, or
interrupted reply — nonzero exit, timeout kill, oversized or
invalid output, an interrupted collection, a reply too deeply
nested to parse — is an unknown outcome whenever the operation
could have started; durable state under a fresh flock inspection
is then the only authority, and the request is never replayed
automatically. A launch failure before the process started is a
refusal.

From before the first lease-owned open through process exit, the
worker prohibits every Python-level process-creation and
process-replacement route that could retain the descriptor
table past worker exit or replace the worker: a forked
descendant (including a `subprocess.Popen` `preexec_fn` child
that never reaches exec) would keep the flock's open file
description alive past worker exit, and an exec would inherit
the reply channel and could forge the worker's reply even
though `CLOEXEC` releases the flock at exec. The guard refuses
`os`/`posix` fork, `forkpty`, `posix_spawn`/`posix_spawnp`,
`system`, `popen`, the `spawn*` and `exec*` families,
`subprocess.Popen` itself (covering `run`/`call`/
`check_output` and spawn-based multiprocessing at `Process`
start), both `_posixsubprocess.fork_exec` and the cached
`subprocess._fork_exec` alias,
pty spawn routes, and fork/forkserver multiprocessing contexts
(including the default context). The coverage boundary is
stated honestly: the guard is Python-level regression coverage
for Python-reachable routes only. Native code — ctypes,
extension modules, provider native libraries — can still call
`fork`/`clone` beneath it; closing those routes is the ticket
4/T24 production process-creation audit, and no claim is made
here that the Python guard covers them. Parent death, a broken
reply channel, and timeout reporting confer no authority to
write state. A live hung
worker retains ownership; the external hard-timeout boundary of
section 5 can kill it.

### 7.2 Bounded raw descriptors and the stable flock

The worker pins the lock and state directories (one pin when the
configured directories resolve to the same directory identity —
strict resolution checks each traversed parent component before
processing the next, requires every configured parent path to be
lookup-valid before mutation, and follows symlinks and `..` through
the filesystem. A regular file or missing component followed by
another component (including `..`) fails as kernel lookup would;
the path is never lexically collapsed, so `D/alias/../state` pins the
directory the pathname actually names), verifies each pinned
identity against its pathname, and opens the stable regular lock
inode descriptor-relative with `CLOEXEC` and `O_NOFOLLOW`, takes
the exclusive `flock` (nonblocking: a held flock reports
unavailable), and retains the raw descriptor until process exit.
There is no duplication, transfer, explicit unlock, or close
wrapper anywhere in the worker path; kernel teardown at exit is
the only release. The lock inode is never unlinked or replaced,
across initialization, runs, and (later) reset and migration.
Path identities — both directories, the lock inode, and the
state record — are re-verified with no-follow probes of the full
configured paths (never stats relative to a pinned directory fd,
which would keep confirming a directory moved aside and
replaced, and never symlink-following stats) after recovery
fsyncs, before and after every publication, and immediately
before runner entry; a detected identity change or unsafe file
type fails closed before any grant or runner entry.

Retained handles are raw integers with no finalizers. No errno
from a failed open proves that no descriptor was allocated — a
fault between allocation and return can raise any errno,
including `ENOENT` or `EEXIST`, after a real open — so the
worker never classifies open failures by errno. Existence and
type decisions (lock presence, state presence and type,
directory pinning, stale publication temps) are made with
`lstat` probes, which allocate no descriptor and whose failures
are unambiguous. Any exception from an actual open — any errno,
any interrupt, any non-integer result — ends the operation as
an unknown outcome and the worker exits: no second open, no
search by number, no retry, no cleanup close, no further world
action. A race between a probe and its open surfaces as an open
exception and fails closed the same way; successors judge the
durable evidence afresh. Initialization decides lock creation
from the probe: a probe-proven absent inode proceeds to
exclusive creation, and a rival creation racing the probe ends
the operation unknown rather than falling back.

Published per-operation open budgets (counting every substrate
open the worker attempts from the first lease-owned open;
configured paths are canonicalized to absolute form by a
short-lived descriptor-relative resolver before provider factory
imports and construction; those resolver descriptors close before
the first lease-owned pin and are outside the operation open budget —
interpreter startup opens precede the first pin too, and the
inherited standard streams are not worker opens, so all three
are outside the budget; `lstat` identity and existence probes
attempt no opens; opens a provider itself performs inside the
episode are provider behavior under the ticket 4 audit, not
substrate opens):

| Operation | Bound | Accounting |
|---|---|---|
| run | 8 | 2 directory pins (1 shared) + 1 lock + 1 authoritative read + up to 4 publication temps (`leased → running → cleaned → idle`) |
| initialize | 6 | 2 pins (1 shared) + 1 lock open (existence decided by `lstat` probes, which attempt no opens); fresh branch: exclusive create + 1 temp (4 split, 3 shared); preexisting branch + 1 read (4 split, 3 shared); post-creation evidence refusal that neutralizes a grantable orphan + 1 read + 1 quarantine temp (5 split, 4 shared); pre-creation evidence refusal attempts only the pins |
| inspect | 4 | 2 pins (1 shared) + 1 lock + 1 read |
| migration (ticket 6, reserved) | 8 | 2 pins + 1 lock + up to 4 legacy reads + 1 temp |

Shorter run branches: unavailable flock = pins + lock; denied
state = pins + lock + read + at most 1 quarantine temp;
running-publication failure = pins + lock + read + 2 temps with
the runner never invoked; quarantine after runner failure or a
runner-entry refusal = pins + lock + read + 3 temps (`leased`,
`running`, `quarantined`).

### 7.3 One authoritative state record

Explicit initialization and every transition publish one
versioned record (`opg.native-supervisor-state.v2`) at the
configured state path. The record carries exactly: schema,
state (`idle`, `leased`, `running`, `cleaned`, `quarantined`), a
bounded diagnostic detail, the lease binding (required exactly
on `leased`/`running`/`cleaned`: plan digest, horizon ticks,
expected ticks = horizon + priming tick, timeout), and a reset
correlation (only on `idle`; written by ticket 5). Validation —
bounded input, strict JSON with duplicate fields rejected at
every level, exact fields, exact types and values (the integer
2 is not the float 2.0; the plan digest must fullmatch 64
lowercase hex characters, trailing newline included in the
rejection), allowed combinations, supported version — completes
before any grant. Normal workers consult only this pathname;
legacy siblings and temp files supply no substitute state.

Publication under the flock: pre-replace identity verification
of both directories, the lock inode, and the state entry
against the exact predecessor this worker read (or its continued
absence for fresh `idle`), exclusive same-directory temp,
complete write, synchronous temp `fsync`, the same identity and
predecessor recheck immediately before atomic replace,
synchronous state-directory `fsync`, then post-replace identity
confirmation. A replaced predecessor is never overwritten.
Failures before replace is attempted (temp creation, write,
temp fsync, identity or predecessor recheck) have a known
no-effect result on the authoritative pathname: before runner
entry they are a definitive refusal, after runner entry the
outcome is unknown. Failures from replace onward are uncertain
storage results reported as an unknown outcome — the reply never
asserts a state (such as `idle` or `quarantined`) whose
publication did not confirm. Temp pathname cleanup under the
same flock is best-effort and carries no authority.

Once the runner has been entered, no exception type — including
a provider's `LeaseRefused` — proves the world unmutated or
cleanup complete, so a runner-entry refusal preserves a denying
record exactly like any other runner failure; only positive
cleanup verification publishes `cleaned` and then `idle`. A
definitive pre-mutation refusal that may restore `idle` is
provable only before runner entry (ticket 4's domain checks),
never from inside the runner.

Recovery replays the single record under a newly acquired flock.
Before granting on a visible `idle`, the worker fsyncs the exact
pinned record and its directory and confirms path identity —
covering an `idle` left visible by an interrupted replace or
directory sync. A failed check refuses the grant. A recovered
`leased`, `running`, or `cleaned` denies and requires explicit
reset; the worker records quarantine under the flock. A
quarantine publication that fails before replace leaves the
predecessor record denying, so the denial is definite; an
uncertain quarantine publication (replace attempted, including
a state-directory fsync failure after a successful replace) is
reported as an unknown outcome, never hidden behind a definite
denial, and the runner is never entered. Missing, corrupt,
unsupported, or unreadable state denies without being
rewritten; out-of-range or unconvertible numeric fields (for
example a `timeout_seconds` of 10^400) are corrupt evidence on
the same path, never an escaping conversion error.

Only explicit initialization creates fresh `idle`: it requires
exclusive creation of the lock inode, durable lock-directory
evidence, and absence of authoritative or legacy evidence,
probed no-follow so that any existing entry — including a
dangling symlink at the authoritative or any legacy pathname —
blocks fresh initialization. Freshness is proven before the
lock inode is created: when no lock entry exists, evidence is
probed first and any presence refuses initialization without
creating the inode, so a refused initialization can never pair
a new lock with an orphaned record and make it grantable.
Evidence is re-probed under the flock after creation; evidence
appearing in between (a rival flock winner or a
non-cooperating writer) refuses initialization and is
neutralized first — a grantable orphan `idle` is quarantined
under the flock, or, if that publication fails before replace,
the just-created lock inode is removed and the removal made
durable — while absent, corrupt, unsupported, or non-`idle`
evidence already denies with the lock in place and is left
unrewritten. Normal run and inspect operations never create a
lock inode; a preexisting inode, including an empty one, makes
missing state a denial.

### 7.4 Crash-prefix successor decisions (implemented boundaries)

Process-kill and fault-injection tests exercise worker death;
host-crash outcomes follow the stated filesystem premises
(atomic same-directory replace, fsync ordering) and are modeled,
not crash-tested. Every implemented publication runs the same
prefix sequence:

1. **temp creation** — exclusive temp open in the pinned state
   directory.
2. **temp write** — complete record bytes written to the temp.
3. **temp fsync** — the temp is made durable; it is not yet
   installed and carries no authority.
4. **pre-replace identity** — directories, lock inode, and the
   state entry are re-verified; the entry must still be the
   exact predecessor read (or still absent for fresh `idle`).
5. **replace with uncertain effect** — atomic rename of the
   temp onto the state pathname; a failure here may or may not
   have installed the new record.
6. **directory fsync** — the state directory entry is made
   durable; until it succeeds, a host crash may recover the old
   entry, the new entry, or no valid entry.
7. **post-replace identity** — the configured paths are
   re-verified against the installed record.
8. **reply loss** — the record is durable; only the reply or
   process exit is outstanding, and the live flock still
   excludes rivals until exit.

For every prefix, the successor re-acquires the flock, validates
the visible record strictly, and establishes durability (fsync
of the exact record and its directory, then identity
confirmation) before any grant. Absent, corrupt, unsupported,
unreadable, or identity-mismatched evidence always denies and
is never rewritten by a run. The table gives, per publication
and prefix, the visible authority after worker death, the
crash-recovered authority after a host crash, and the only
allowed successor action.

**Lock-inode creation (initialization preamble).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| Before lock-inode creation, no evidence | No lock, no state | Same | Run/inspect deny; explicit initialization may proceed only after proving freshness. |
| Before lock-inode creation, evidence present (orphaned record or legacy entry, no lock) | Evidence present, no lock | Same | Run/inspect deny (no lock inode); initialization refuses at the pre-creation probe and creates no lock, so the orphan can never become grantable through a cooperating operation. |
| Inode created, lock-directory fsync outstanding | Lock present; state absent (freshness was proven before creation; state can be present only if a non-cooperating writer inserted it after the probe) | Inode may be lost (back to before-creation, where the pre-creation probe re-judges any evidence) or present with absent state | Present lock + absent state denies run and re-initialization; lost inode returns to the rows above. |
| Lock-directory fsync done, before first publication | Lock present (durable), state absent | Same | Denies; the first `idle` publication below governs from temp creation on. |
| Evidence re-probe after creation finds evidence (rival flock winner or non-cooperating insertion between probe and flock) | Lock present; evidence as found | Same | Initialization refuses. A grantable orphan `idle` is quarantined under the flock (or the just-created inode is removed durably if quarantine fails before replace), so successors deny; absent/corrupt/unsupported/non-`idle` evidence already denies unrewritten. Death before neutralization completes is governed by the quarantine-publication rows below; a cooperating rival could have granted in the creation-to-flock window only on evidence a non-cooperating writer inserted after the freshness probe, outside the operator-controlled-directory premise. |

**Fresh `idle` publication (initialization; predecessor: absent).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | State absent (temp inert) | State absent | Deny; preexisting lock makes missing state a denial, never a fresh grant. |
| pre-replace identity | State absent, or an external entry that failed the recheck | Same | Deny; an external entry is judged on its own validity and never overwritten by initialization. |
| replace with uncertain effect | Absent or valid `idle` | Absent, `idle`, or invalid entry | Absent/invalid denies; valid `idle` grants only after durability establishment under flock. |
| directory fsync | Valid `idle` | Absent, `idle`, or invalid entry | Same as replace row until the successor establishes durability itself. |
| post-replace identity / reply loss | Durable valid `idle` | Durable valid `idle` | Grant after durability establishment and predecessor exit; identity failure at the successor fails closed. |

**`idle → leased` (grant; predecessor: validated durable `idle`).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | Old `idle` | Old `idle` | May grant after durability establishment; no mutation was authorized and the runner was never entered. |
| pre-replace identity | Old `idle`, or a replacement entry | Same | Old `idle` as above; a replacement entry is judged on its own validity, never overwritten. |
| replace with uncertain effect | Old `idle` or `leased` | `idle`, `leased`, or invalid entry | `idle` may grant after durability establishment; `leased` denies and may be recorded as quarantine; invalid denies. |
| directory fsync | `leased` | `idle`, `leased`, or invalid entry | Same as replace row. |
| post-replace identity / reply loss | Durable `leased` | Durable `leased` | Deny; explicit reset required (ticket 5). |

**`leased → running` (predecessor: `leased`; includes death before runner entry).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | `leased` | `leased` | Deny; runner never entered, but `leased` is a denying state. |
| pre-replace identity | `leased`, or a replacement entry | Same | Deny; replacement judged on its own validity. |
| replace with uncertain effect | `leased` or `running` | Either, or invalid entry | Deny in all cases; the runner is entered only after a successful publication and the pre-entry identity gate. |
| directory fsync | `running` | `leased`, `running`, or invalid entry | Deny in all cases. |
| post-replace identity / reply loss | Durable `running` | Durable `running` | Deny; mutation may or may not have occurred, so the episode is never replayed. |

**`running → cleaned` (predecessor: `running`; published only after positive cleanup verification by the live worker).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | `running` | `running` | Deny; verification evidence died with the predecessor and cannot be inherited. |
| pre-replace identity | `running`, or a replacement entry | Same | Deny. |
| replace with uncertain effect | `running` or `cleaned` | Either, or invalid entry | Deny in all cases; `cleaned` on restart is a denying state, not a grant. |
| directory fsync | `cleaned` | `running`, `cleaned`, or invalid entry | Deny in all cases. |
| post-replace identity / reply loss | Durable `cleaned` | Durable `cleaned` | Deny; only the live verified worker may continue to `idle`. |

**`cleaned → idle` (predecessor: `cleaned`).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | `cleaned` | `cleaned` | Deny. |
| pre-replace identity | `cleaned`, or a replacement entry | Same | Deny; replacement judged on its own validity. |
| replace with uncertain effect | `cleaned` or valid `idle` | Either, or invalid entry | `cleaned`/invalid denies; valid `idle` grants only after durability establishment and predecessor flock release. |
| directory fsync | Valid `idle` | `cleaned`, `idle`, or invalid entry | Same as replace row. |
| post-replace identity / reply loss | Durable valid `idle` | Durable valid `idle` | Grant after durability establishment; reply loss does not replay the episode. |

**Quarantine publication — recovery of an interrupted lease (`leased`/`running`/`cleaned → quarantined`) and runner-failure quarantine (`running → quarantined`, including runner-entry refusal and unverified cleanup).**

| Prefix | Visible | Crash-recovered | Successor action |
|---|---|---|---|
| temp creation / temp write / temp fsync | Predecessor denying record | Same | Deny; a failed quarantine write never makes the predecessor grantable. |
| pre-replace identity | Predecessor, or a replacement entry (e.g. an unsupported record swapped in after the read) | Same | Deny; the replacement is preserved unrewritten — quarantine never overwrites a predecessor it did not read. |
| replace with uncertain effect | Predecessor or `quarantined` | Either, or invalid entry | Deny in all cases; the publishing worker reports the publication as uncertain, never as an asserted `quarantined`. |
| directory fsync | `quarantined` | Predecessor, `quarantined`, or invalid entry | Deny in all cases. |
| post-replace identity / reply loss | Durable `quarantined` | Durable `quarantined` | Deny; explicit reset required (ticket 5); the episode is never replayed. |

**Recovery and successor interruption.**

| Boundary | Successor decision |
|---|---|
| recovery fsync failure (record or directory fsync, or identity confirmation, fails while establishing an `idle` grant) | Grant refused; the record is unchanged; the next worker repeats locked inspection and durability establishment. |
| Successor interrupted during validation or durability establishment | No grant or mutation by that successor; the next worker repeats locked inspection. |
| Directory or lock-entry identity lost at any re-verification | The live worker refuses before granting or entering the runner; successors re-pin the configured paths and judge what they name, failing closed on mismatch. |

Reset (ticket 5), legacy cutover (ticket 6), the entry-point
switch and legacy deletion (ticket 7), and the final sign-off
(ticket 8) extend this table with their own publications.
