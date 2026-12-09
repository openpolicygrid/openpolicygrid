# T39 · Select and bound deployment topology and costs

**Accountable:** Site reliability lead · **Wave:** 13 · **Requires:** T30, T33, T35, T37, T38  
**Workstation:** Planning offline; private staging on approved resources only  
**Exclusive write scope** (repository-relative; proposed if absent): deploy/pilot/; docs/ops/deployment-budget.md; tests/arena/test_deployment_policy.py  
**Read first:** T30 go/no-go and spending cap; T02, T22 and T28 additionally for native deployment

## Implementation decision and sequence

Options: A local trusted CPU (default); B private lab GPU with adjacent native worker, no internet simulator ports; C protected cloud edge with private CPU rooms and optional dedicated GPU pool. Use smallest authorized one; single region, no Kubernetes requirement. Supply explicit infra manifest with pinned images, TLS-only ingress, non-root worker where supported, private storage, max active rooms (start 1), idle shutdown, disk cap, graceful drain and restore. Budget equation per completed valid pair=(GPU-hour×billed hours+CPU+storage+egress)/valid pairs. Record zero-valid denominator as undefined, not zero cost. One human accountable for room/region cap and emergency stop.

## Verification

New test_deployment_policy.py: only edge reachable, max rooms enforcement, no native co-tenancy, private storage, no plaintext secrets in manifest. Estimate from actual pilot measurements and operator-provided rates.

**Merge evidence:** A documented rollback, financing cap and measured capacity exist before nonlocal sessions; over-budget prevention tested with mock scheduler. No money spent by plan execution alone.

**Do not proceed / out of scope:** No public deployment, DNS changes, paid services, managed identity tenant or cloud account provisioning without explicit separate authority.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
