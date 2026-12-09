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
    clients among the detected tick owners;
  - a consistent tick/snapshot frame pair;
  - substepping compatible with the fixed 0.05 s step (when substepping
    is enabled: `0 < max_substep_delta_time <= 0.05` and
    `max_substep_delta_time * max_substeps >= 0.05`).
- The supervisor snapshots the settings subset (synchronous mode, fixed
  delta, substepping fields) and the client/world/map handle
  fingerprints. Immediately before the run it re-inspects and requires
  the same handles and settings; drift between lease and run refuses the
  run before mutation.
- During the run, the gated engine enforces unit frame increments and
  tick/snapshot agreement per tick. The supervisor additionally hands
  the runner a `FrameGuard` for the same checks at the lease boundary,
  and after the run it verifies the total frame advance against the
  episode result (`priming_native_frame` + executed ticks) or an
  explicit expected advance.
- After the run, cleanup is *verified*, not assumed: settings must equal
  the pre-run snapshot, handles must be unchanged, no foreign tick
  owners may be present, and the frame pair must be consistent with the
  exact expected advance. Only then is the world released.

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
  grants no clock authority.

## 3. State machine

States persist in a JSON state file beside the lock (atomic replace,
fsync), so quarantine survives process death.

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

- **Timeout.** The runner raises `TimeoutError`, or returns after its
  deadline. A hard process timeout cannot prove the world was restored,
  so a late result is not trusted either. No automatic retry follows.
- **Verification failure.** Settings not restored, handles changed,
  foreign tick owners present, tick/snapshot mismatch, or a frame
  advance that does not match the episode (a foreign tick may have
  advanced the world). This covers uncertain teardown: a runner failure
  whose cleanup cannot be verified quarantines; a runner failure whose
  cleanup *is* verified against the snapshot returns the world to idle
  and propagates the failure.
- **Crash or hard kill.** A supervisor that starts and finds a persisted
  leased/running/cleaned state with the host lock free knows the
  previous holder died mid-lease; it quarantines the world instead of
  assuming restoration. If the lock is held, a cooperating lease is
  legitimately in progress and the newcomer is simply refused.
- **Unreadable state.** A corrupt state file fails closed into
  quarantine.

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
   settings are the intended pre-run settings (restore them by hand if
   a dead run left the synchronous clock applied); confirm the world is
   the dedicated world the next lease will use.
2. Call `operator_reset` with a nonempty note recording the
   reinspection. The supervisor takes the host lock, re-reads persisted
   state, and re-runs every inspection. If any foreign tick owner is
   present, the frame pair is inconsistent, or substepping is
   incompatible, the reset is refused and the world stays quarantined.
3. On success the state returns to idle with the reset note recorded,
   and the next lease proceeds through the normal inspection path.

Reset destroys nothing and changes no settings; it records that a human
reinspected the world and that machine inspection agrees the world is
again dedicated and consistent.

## 5. Hard timeouts and the external worker

The supervisor enforces its deadline cooperatively: it measures the run
against `timeout_seconds` and quarantines on overrun, but it cannot
preempt a hung in-process runner. Hard process timeout enforcement
belongs to the external worker wrapper on the host (for example a
service manager timeout that kills the worker process). The contract
between the two is the persisted state: a killed worker leaves
`running` on disk, the next supervisor quarantines the world, and lease
reuse waits for operator reinspection. A hard timeout therefore never
silently returns a possibly-dirty world to service, and no code path
retries the episode automatically.

## 6. Verification status

Verified with fakes (`tests/test_native_supervisor.py`, 22 tests):
simultaneous claim with exactly one winner and no concurrent episodes;
live lock never stolen; foreign tick owners and incompatible substepping
refused before mutation; handle drift refused; foreign frame increment
and frame-advance mismatch quarantine; timeout and late return
quarantine with subsequent claims denied and no retry; uncertain
teardown quarantines; runner failure with verified cleanup returns to
idle; operator reset re-enables leasing and refuses while foreign
owners remain; interrupted-lease and corrupt-state startup quarantine;
quarantine persists across supervisor instances.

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
