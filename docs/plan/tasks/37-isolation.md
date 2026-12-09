# T37 · Prove multi-user boundaries before external access

**Accountable:** Security reviewer · **Wave:** 12 · **Requires:** T31, T32, T33, T34, T36  
**Workstation:** Isolated test environment; synthetic clients only  
**Exclusive write scope** (repository-relative; proposed if absent): docs/ops/arena-boundaries.md; tests/arena/test_role_boundaries.py  
**Read first:** LOOPBACK.md; SEAT_INVITES.md; POLICY_STDIO.md; T31–T36

## Implementation decision and sequence

Draw trust boundaries: internet clients, TLS/auth edge, control registry, one private worker/room, native simulator, storage. Remote policies run on participants' machines, not ours. Service cannot accept commands, model archives or URLs to execute/fetch; allow only bounded numeric role actions. Use least-privilege identities between tiers; one room cannot read another room's trace or credentials; no secrets in logs/CI on public contributions. Add readiness checklist for request/body/rate caps, stable error shapes, per-room ceilings and rapid disable. Request an independent defensive review before removing invite-only gate.

## Verification

New test_role_boundaries.py using expected allow/deny matrix of authenticated identities, resources, roles and revoked invitations; check no public RPC/listener or raw trace downloads. Document reviewer/receipt without sensitive config.

**Merge evidence:** All cross-role/cross-room accesses denied, legitimate own-role observations/actions work, invalid requests do not mutate state; unresolved high-impact findings block launch.

**Do not proceed / out of scope:** No offensive testing instructions, arbitrary uploads or claim that seat admission is an OS sandbox.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
