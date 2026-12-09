# T14 · Define consent and discard rules before human use

**Accountable:** Pilot steward · **Wave:** 1 · **Requires:** T03, T04  
**Workstation:** Private operator workstation; humans only after consent  
**Exclusive write scope** (repository-relative; proposed if absent): docs/pilot/consent-and-retention.md; tests/test_pilot_export_allowlist.py  
**Read first:** CAPTURED_POLICY_HANDOFF.md; PREVIEW_SUPPORT.md; existing seat-file handling

## Implementation decision and sequence

Default to local-only captures. Give purpose, data types (inputs, timings, poses), observation scope, how to leave, retention deadline and a contact channel before joining. Separate consent to participate from sharing derived results; raw participant traces never published by default. No names, voices, location or account identifiers in artifact names. Let operator reference an opaque session ID, delete raw+derived data in scope and mark revocations. Use a release-allowlist fixture rather than trusting filename scrubbing. Organizational research/ethics review is a gate when applicable.

## Verification

Dry-run consent decline, opt-in without export, withdrawal before release and deletion across storage plus backups on stated TTL. New unit test enumerates exact derived fields; seeded fake secret must not appear.

**Merge evidence:** A participant can complete a short trial without agreeing to public data; storage owner can identify retention/backup horizon and confirm deletion status.

**Do not proceed / out of scope:** No recruitment, institutional approval claim, legal promise or public release based on implicit consent.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
