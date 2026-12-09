# T04 · Record reuse and redistribution boundaries

**Accountable:** Release counsel liaison · **Wave:** 0 · **Requires:** none  
**Workstation:** Read-only source and upstream review  
**Exclusive write scope** (repository-relative; proposed if absent): docs/release/third-party-inventory.tsv  
**Read first:** pyproject.toml; existing README and LICENSE if present; 03-UPSTREAM.md

## Implementation decision and sequence

Inventory each shipped dependency, example, asset, data file and external service separately. Columns: component, purpose, integrated/link-only, exact upstream commit/release, license evidence URL + text checksum, obligations, redistribution decision, reviewer. Keep packaged preview stdlib-only unless separately justified. CARLA engine, Unreal terms, maps and sample meshes are not cleared by an MIT code license. A URL is not permission to bundle. ScenarioRunner is optional; do not vendor its tree. Record upstream version and license again at release.

## Verification

From a clean build list archive members with `python3 -m zipfile -l path/to/openpolicygrid.pyz` (new build per PORTABLE.md); match every non-project entry to a reviewed inventory line.

**Merge evidence:** Each shipped file category has an origin and decision; unknowns are explicitly excluded from publication. Candidate upstreams identified separately.

**Do not proceed / out of scope:** Do not relicense external assets or publish synthetic/private fixtures of unclear provenance.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
