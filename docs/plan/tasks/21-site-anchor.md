# T21 · Survey one native-map crossing before using coordinates

**Accountable:** Native map lead · **Wave:** 1 · **Requires:** T02, T04  
**Workstation:** Authorized dedicated native GPU host only for survey  
**Exclusive write scope** (repository-relative; proposed if absent): docs/native/map-survey.md; native/fixtures/anchor-schema.json  
**Read first:** CARLA_PLAN.md; CARLA_PREFLIGHT.md; CARLA_OBSERVATION.md; upstream U1

## Implementation decision and sequence

Choose one existing unsignalized crossing aligned with the current projection (+x road,+y walker); inspect actual road, sidewalks, curb, both goal corridors, spawn occupancy and elevation. Record loaded map ID/OpenDRIVE content digest, exact blueprints and allowed attributes, both spawn transforms including z/pitch/roll/yaw, road widths, crossing frame origin/axes and tolerance. Exclude unsuitable geometry instead of silently rotating it: v1 projection translates origin only. Record who reviewed native placements as a role, not an account. Do not redistribute map/meshes. Add new schema sidecar referencing existing compiled CARLA plan hash.

## Verification

Run `python3 -m unittest discover -s tests -p test_carla_plan.py`; on host validate plan via `python3 -m opg carla-prepare episode-plan.json --inspect-local --port 2000 --timeout 3` and separately inspect walkable clearance; record both outcomes.

**Merge evidence:** One reproducible map/build/anchor fingerprint; correct local/native round-trip for hand-surveyed points; actual spawn clearance/ground confirmation separate from metadata.

**Do not proceed / out of scope:** Block native work on unknown coordinates, mismatched map, nonaligned axis, unavailable licensed assets or substitutes copied from a different map.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
