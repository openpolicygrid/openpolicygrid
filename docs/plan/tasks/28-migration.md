# T28 · Decide simulator support and ScenarioRunner boundary

**Accountable:** Principal reviewer · **Wave:** 5 · **Requires:** T04, T24  
**Workstation:** Read-only architecture review; second host only if authorized  
**Exclusive write scope** (repository-relative; proposed if absent): docs/adr/native-backend-policy.md  
**Read first:** CARLA_ACCEPTANCE.md; 03-UPSTREAM.md U1/U2; T24 qualification receipt

## Implementation decision and sequence

Keep a versioned backend profile instead of 'any CARLA'. Freeze 0.9.16 as a limited qualified profile only if T24 passes. Evaluate 1.x on separate non-production track: check client wheel, transforms, actor control semantics, clock/settings restoration, callbacks, assets rights, performance and supported hardware. ScenarioRunner is a scenario/criteria ecosystem, not the owner of live ticks. For future imported scenarios use a pinned matching reader/export offline; reject unsupported actions/controllers instead of silently executing them. No new adapter until native evidence or actual demand changes the decision.

## Verification

Reviewer completes one compatibility matrix keyed by exact releases against T21–T27; require the identical qualification suite on any new profile. Compare explicit [CARLA releases](https://github.com/carla-simulator/carla/releases) and [ScenarioRunner compatibility](https://github.com/carla-simulator/scenario_runner).

**Merge evidence:** An ADR names supported/experimental/rejected profiles, evidence references, sunset trigger and maintainer; no testing done is written 'not tested'.

**Do not proceed / out of scope:** No UE5 promises or automatic latest upgrades; defer ScenarioRunner imports if they require another tick owner or unverified redistributed maps.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
