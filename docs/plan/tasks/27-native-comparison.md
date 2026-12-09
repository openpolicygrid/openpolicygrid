# T27 · Compare fresh native arms without cross-backend fiction

**Accountable:** Research integrator · **Wave:** 6 · **Requires:** T17, T23, T24, T25  
**Workstation:** Native host for episodes; offline verifier on Linux  
**Exclusive write scope** (repository-relative; proposed if absent): opg/native_pair_profile.py; tests/test_native_pair_profile.py; docs/native/comparability.md  
**Read first:** opg/carla_compare.py; CARLA_COMPARE.md; opg/carla_episode_check.py

## Implementation decision and sequence

Use the existing native comparator's planar/yaw/speed start checks plus a new versioned comparison envelope binding host profile, map/OpenDRIVE+anchor, blueprint attributes, post-prime state, scenario, controller digests/revisions, opposite policy configuration and sensor protocol. Set tolerances pre-outcome; unknown z, velocity or hidden state cannot be claimed reconstructed. If extracting a native encounter, use only new captures with a native initialization receipt and explicit allowed prehistory; otherwise call it a matched predefined native start. A kinematic ticket cannot initialize a native counterfactual. Reset world/actors/controllers per arm and counterbalance arm order; record repeats and divergences.

## Verification

Existing `python3 -m unittest discover -s tests -p test_carla_compare.py`; new fixtures for mismatched profile, wrapped angle, velocity beyond boundary, different absolute frame but same local sequence, unknown contact. Repeat one pair in reverse order on native host.

**Merge evidence:** Noncomparable arms emit reasons/no differences. Matched arms report scoped outcome deltas and limitations, with spread over repeats, not bit-identical native determinism.

**Do not proceed / out of scope:** No causal human counterfactual, reference trajectory splicing or equivalence between native and toy results.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
