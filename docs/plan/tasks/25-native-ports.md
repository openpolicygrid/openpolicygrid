# T25 · Adapt two independent policies to the guarded native runner

**Accountable:** Native SDK integrator · **Wave:** 5 · **Requires:** T12, T24  
**Workstation:** Private POSIX host; matching native qualification  
**Exclusive write scope** (repository-relative; proposed if absent): opg/native_policy_pair.py; tests/test_native_policy_pair.py; docs/native/policy-pair.md  
**Read first:** opg/carla_episode.py; opg/carla_observation.py; opg/policy_wire.py; CARLA_POLICIES.md

## Implementation decision and sequence

Reuse role projection and existing private wire framing; neither CARLA nor server executes model code. Explicitly map one caller-owned channel per role to role-scoped frame n, collect both replies with a shared absolute monotonic deadline, validate identifiers and input bounds, then batch actions once and tick once. Concurrent exchange avoids bias from sequential per-agent time allowances. Use fresh per-episode controller processes or documented reset acknowledgment external to v1 wire. For benchmark mode any miss invalidates arm; no implicit hold. Opposite policy receives no early look at other policy action. Record applied actions and timing class.

## Verification

New test_native_policy_pair.py (unittest discovery) with fast/slow swapped roles, wrong reply ID, absent peer, JSON overflow and deterministic equal start; native smoke after T24. Also test_policy_wire.py.

**Merge evidence:** Swapping the slow process's role yields same fairness classification. No IDs leak; one expired response produces no successful native pair. Native run evidence before SDK is called native-ready.

**Do not proceed / out of scope:** Keep current v1 stdio payload backward compatible; don't run other people's uploaded code, call the cloud from the tick owner, or equate local state with camera input.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
