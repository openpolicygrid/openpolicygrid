# T02 · Select a compatible native simulator host

**Accountable:** Native runtime lead · **Wave:** 0 · **Requires:** none  
**Workstation:** Approved dedicated Linux x86-64 GPU host for execution; desk audit possible elsewhere  
**Exclusive write scope** (repository-relative; proposed if absent): docs/native/host-candidate.md  
**Read first:** CARLA_ACCEPTANCE.md; CARLA_RUN.md; upstream registry U1/U2

## Implementation decision and sequence

Propose 0.9.16 client and matching server as a bounded feasibility baseline for the existing adapter, not a forever dependency. Check OS/architecture, compatible Python wheel, GPU driver/VRAM, free disk, local loopback ports and exclusive ownership. Record image/package digest, client distribution hash, Python version and driver. Record a separate UE5/1.x migration question; no dual support in the pilot. A host marked unavailable is a valid planning result but cannot unlock native execution.

## Verification

Desk: compare the [release package](https://github.com/carla-simulator/carla/releases/tag/0.9.16) and [quick start](https://carla.readthedocs.io/en/0.9.16/start_quickstart/). On approved host only, record local GPU/driver and exact client/server build reported by preflight.

**Merge evidence:** Redacted capability receipt says available AND compatible AND operator-authorized, or explicitly blocked with missing requirement. No build guessed from tags alone.

**Do not proceed / out of scope:** No GPU spend, rentals, installations or downloads on behalf of an operator without permission. Pi is not a native simulator host.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
