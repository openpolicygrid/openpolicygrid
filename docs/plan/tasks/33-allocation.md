# T33 · Allocate one authoritative owner per room

**Accountable:** Control-plane lead · **Wave:** 10 · **Requires:** T30  
**Workstation:** Hosted pilot isolated test services; CPU room first  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_registry/; tests/arena/test_registry.py  
**Read first:** If native is enabled, T22 world lease model; existing loopback server lifecycle; T30 pilot decision

## Implementation decision and sequence

Prefer one deployment/one protected room first; introduce database lease only when distinguishing multiple workers. Registry fields room_id, backend_profile, owner_id, fencing_epoch, state, expires_at, participant slots and revision. Claim increments epoch in one transaction; writes for an older epoch cannot publish completion. States requested→provisioning→waiting→running→draining→archived/failed. Native owner loss sends host to quarantine, not immediate reassignment. Duplicate request with same idempotency key returns same room. Prohibit cross-room ownership; cost/concurrency cap enforced before provisioning.

## Verification

New test_registry.py in tests/arena: duplicate create, two claims, expiry during run, stale epoch finish, drain while waiting and full capacity.

**Merge evidence:** With two synthetic contenders exactly one can publish room state; native owner death produces no success and no new lease until cleaned. A full queue returns a structured capacity response.

**Do not proceed / out of scope:** No always-on world migration, multi-region consistency or handing an active room to a replacement ticker.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
