# Work-order format (trusted ARM / local-fallback lane)

This file defines the records exchanged between an operator (dispatcher) and a
trusted worker: an operator-owned Pi/Linux ARM64 machine, or the Linux local
fallback. It is a format specification, not a task-execution platform: queue,
claim, and result are plain files plus Git branches, per upstream U7
(Git worktrees and ordinary PR review; hosted disposable CI for public
changes).

Records never carry account identity, credentials, or tokens. A result
reports the work-order ID, task ID, and reviewed base — nothing about which
account or machine produced it beyond the provenance the operator records
separately.

## Work-order record (`<id>.order.json`)

One JSON object, written by the operator before dispatch:

| Field | Meaning |
|---|---|
| `id` | Unique work-order ID (e.g. `WO-0001`). Never reused for different work. |
| `task` | Plan task ID the order serves (e.g. `T07`). |
| `base` | Reviewed base commit SHA, or a snapshot digest when no commit exists. The worker must refuse any base it cannot verify as the reviewed one. |
| `owned_paths` | Repository-relative paths the job may write. Writes outside this set fail the order. |
| `allowed_checks` | Named checks the worker may run (e.g. `t01-inventory-digest`, `portable-build`). The worker runs nothing else. |
| `deadline` | ISO-8601 UTC deadline. An order past deadline is expired, not run late. |
| `result_branch` | Branch the result is delivered on (unique per order, or a durable queue lease name). |

## Claim (lease)

A powered-on, operator-enabled worker claims one order by creating
`<id>.lease` (or the equivalent branch/queue lease) before starting work.

- At most **one live job** per worker initially.
- A live (unexpired) lease means the order is claimed; another delivery of
  the same order does not start a second run.
- An expired lease with no result returns the order to `queued`.
- The worker works in a clean worktree at `base`; it never edits a shared
  checkout.

## Result record (`<id>.result.json`)

Written once, when the job finishes. Fields:

| Field | Meaning |
|---|---|
| `id`, `task`, `base` | Copied from the order. These identify the work; no account identity is recorded. |
| `status` | `done` or `failed`. Absence of a result record means the order is not done. |
| `result_branch` | Branch carrying the produced change, if any. |
| check outputs | One entry per allowed check actually run (e.g. `inventory_files`, `inventory_sha256`, `archive_sha256`), with exact values, never summaries of unrun checks. |

## States and idempotency

- `queued` — order exists, no live lease, no result. Worker absence
  (powered off, offline, not operator-enabled) leaves orders here: queued,
  never done.
- `claimed` / running — a live lease exists.
- `done` / `failed` — a result record exists.
- `expired` — deadline passed before completion; the operator reissues
  under a new ID if the work is still wanted.

**Repeated delivery is idempotent:** delivering an order whose result
record already exists returns the prior result and does not re-run the
job. Re-running requires a new work-order ID.

## Trust boundaries

- The worker accepts only pre-reviewed trusted revisions (`base` must match
  what the operator reviewed). Public or untrusted PRs never run on the
  Pi lane; hosted CI handles public PRs.
- Results merge by PR or operator-exported patch. Account credentials are
  never copied to the worker or between accounts; no token sharing, no
  auto-account switching, no public PR-triggered self-hosted jobs.
- Native GPU tasks route to the physics host lane, not here.
- The worker stops gracefully on offline/limit signals and leaves the
  order `queued` or `failed` with a result record — never silently done.
