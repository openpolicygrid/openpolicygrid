# Pi work orders: trusted ARM jobs without coupling accounts

How an operator dispatches bounded, pre-reviewed jobs to an operator-owned
Pi/Linux ARM64 worker — or to the Linux local fallback — and gets
reviewable results back. The record format is specified in
[tools/work_orders/FORMAT.md](../../tools/work_orders/FORMAT.md). This lane
exists so ARM verification does not depend on any particular account,
subscription, or hosted runner: evidence is tied to a reviewed base
revision and a task ID, not to who ran it.

## Procedure

1. **Dispatch.** The operator writes one work-order record per job
   (`<id>.order.json`): unique ID, task ID, reviewed base SHA (or snapshot
   digest), owned paths, allowed checks, deadline, result branch. Only
   pre-reviewed trusted revisions are dispatched to the Pi lane; public
   PRs go to hosted CI, never to the Pi.
2. **Claim.** A powered-on, operator-enabled worker claims one order with
   a lease (lease file or unique branch), at most one live job initially.
   It creates a clean worktree at the reviewed base and refuses any base
   it cannot verify.
3. **Run.** The worker runs only the allowed checks, writes only within
   the owned paths, and stops gracefully on offline/limit signals.
4. **Return.** The worker writes one result record (`<id>.result.json`)
   reporting the order ID, task ID, base, status, result branch, and the
   exact outputs of the checks it ran. The change itself is delivered on
   the result branch and merged by PR or operator-exported patch.
   Credentials are never copied to the worker or between accounts.
5. **Redelivery.** Delivering the same order again returns the prior
   result; it does not re-run. New work gets a new ID. If the worker is
   off or absent, orders stay `queued` — absence never reads as done.

Native GPU work does not belong on this lane; it routes to the physics
host. There are no public PR-triggered self-hosted jobs, no token
sharing, no auto-account switching, and no uncontrolled polling loop:
the operator enables the worker and dispatches explicitly.

## Local-fallback dry run (executed 2026-12-08)

The card's verification was dry-run on the Linux local fallback
(x86_64, Python 3.12.3) with a throwaway queue worker implementing the
FORMAT.md semantics (lease claim, base refusal, idempotent redelivery).
The worker script was scratch tooling for the demonstration and is not
committed; the committed artifacts are this document and FORMAT.md.

Orders used: `WO-0001` (digest + portable build at base
`729c849361b89388fab8581ec97c3824b7505e4f`, task `T07`) and `WO-0002`
(same base, held back to simulate worker absence).

Results, as observed:

- First delivery: `WO-0001: done`. Result record:
  `inventory_files: 347`,
  `inventory_sha256: 97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4`,
  `archive_sha256: d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b`,
  with `id`, `task`, `base`, and `result_branch` as dispatched.
- Inventory comparison to T01: the returned inventory (347 files,
  `97d9b01b…`) matches the T01 source receipt exactly; the archive
  digest matches the recorded portable build.
- Second delivery of `WO-0001`: `prior result returned (idempotent,
  not re-run)` — the job did not execute again.
- Worker absence: with `WO-0002` queued and no worker run, no result
  record exists for it — queued, not done.
- Unreviewed base: an order naming a non-reviewed base was refused
  before any check ran.
- Identity check: the result record contains the task ID and base and
  no account identity (checked against the local username/hostname:
  no match).

## ARM evidence: NOT RUN

No ARM64 hardware or Raspberry Pi was available for this task, so no ARM
result is claimed. The demonstration above is x86_64 local-fallback
evidence only, with that provenance. On a real Pi/Linux ARM64 worker,
the same orders produce ARM evidence by running, from a clean worktree
at the reviewed base:

```sh
uname -m   # expect aarch64
python3 -m unittest discover -s tests -p test_portable_build.py -v
python3 tools/build_portable.py openpolicygrid.pyz
python3 openpolicygrid.pyz --version
```

and returning the result record with the ARM inventory/archive digests
for comparison against T01. Until that run exists, ARM verification for
the release remains outstanding; the release may instead use equivalent
trusted local ARM verification with honest provenance, per the card's
merge evidence.
