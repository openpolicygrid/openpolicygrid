# T08 · Specify what a controller can observe

**Accountable:** Policy SDK lead · **Wave:** 2 · **Requires:** T05  
**Workstation:** Stdlib/Linux; no native agent or external model required  
**Exclusive write scope** (repository-relative; proposed if absent): docs/contracts/observability.md; tests/test_scoped_observation_examples.py  
**Read first:** opg/policy_wire.py; opg/policy_input.py; CARLA_OBSERVATION.md; POLICY_RASTER.md

## Implementation decision and sequence

Define separate surfaces: research truth/trace (private); role-scoped numeric state for decisions (ego/nearby/road); visual human schematic (presentation, must not enter agent stream); optional future sensor payload (disabled). State coordinates m, radians, m/s; v1 nearby rule is range ≤22 m under existing projection, not line-of-sight. Missing peer means not observed, never clear road. Native frame metadata is not a v1 policy field. Keep vector mask ordering from policy_input; raster is a sketch, not a camera. State-only pilot is a deliberate common denominator.

## Verification

Run `python3 -m unittest discover -s tests -p test_policy_input.py` and test_carla_observation.py; new contract fixtures for exactly-at-radius, outside, invalid field, equal poses otherwise.

**Merge evidence:** One public schema example per role lists coordinate frame, missing-value semantics and restricted data. No raw actor IDs, unrestricted world or hidden goals in policy requests.

**Do not proceed / out of scope:** RGB/LiDAR, learned pose estimates and occlusion require separate capability/version/calibration gates.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
