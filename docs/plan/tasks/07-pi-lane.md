# T07 · Run trusted ARM jobs without coupling accounts

**Accountable:** Build coordinator · **Wave:** 1 · **Requires:** T01  
**Workstation:** Pi/Linux ARM64 operator-owned; Linux local fallback  
**Exclusive write scope** (repository-relative; proposed if absent): docs/contributing/pi-work-order.md; tools/work_orders/FORMAT.md  
**Read first:** PORTABLE.md; existing private worker settings if owner grants access; upstream U7

## Implementation decision and sequence

Dispatch explicit work orders: {id, reviewed base SHA or snapshot digest, task ID, owned paths, allowed checks, deadline, result branch}. A powered-on, operator-enabled worker claims one ID using a unique branch or durable queue lease; repeated delivery returns the prior result instead of re-running. Use clean worktrees, a maximum of one live job initially, graceful stop on offline/limits. Merge by PR or operator-exported patch, never by copying account credentials. Hosted CI handles public PRs; Pi accepts only pre-reviewed trusted revisions. Native GPU tasks route elsewhere.

## Verification

Dry-run one harmless digest/build work order twice; power-off/absence yields queued, not done. Compare returned inventory to T01. Verify acceptance reports task ID and base, not account identity.

**Merge evidence:** One idempotent demonstration or marked unavailable; release can use equivalent trusted local ARM verification with honest provenance.

**Do not proceed / out of scope:** No public PR-triggered self-hosted jobs, token sharing, auto-account switching, uncontrolled polling loop or assumptions about subscriptions.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
