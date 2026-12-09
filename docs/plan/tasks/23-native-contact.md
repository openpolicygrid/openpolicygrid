# T23 · Make native contact evidence explicit and honest

**Accountable:** Native evidence lead · **Wave:** 3 · **Requires:** T08, T21, T22  
**Workstation:** Fake adapter locally; physical sensor check on dedicated native host  
**Exclusive write scope** (repository-relative; proposed if absent): opg/native_contact_evidence.py; tests/test_native_contact_evidence.py; docs/native/contact-calibration.md  
**Read first:** opg/carla_engine.py::_collect_contacts and contact_status; opg/carla_episode.py; CARLA_EPISODE_CHECK.md; upstream U1

## Implementation decision and sequence

Current engine can collect collision callbacks; current episode report says contact_evidence=not_assessed and has no reliable end-of-frame callback watermark. Implement a versioned additive sidecar with source native frame, collection frame, ordered role pair, callback category, delayed/duplicate counts, drop/invalid/pending diagnostics and collection interval. Preserve observed positive contact even under partial coverage; separate coverage flag prevents false clean labels. Remove native IDs from shareable output. Correlate duplicate callbacks by role pair and frame for an event-present indicator; never infer number of unique impacts from callbacks. Bounded drain after final scored tick; no extra scored frames. No signal is 'none observed in window', not 'no contact'.

## Verification

Fake tests: late callback following subsequent frame, double sensor reports, unknown actor, overflow and tail pending. Native controls in simulation only: supervised geometric crossing fixture expected to register contact, separated motion control; log frame evidence plus known observer limits. Run test_native_contact_evidence.py by unittest discovery.

**Merge evidence:** In native evidence an expected controlled contact produces a matching actor-pair event, a separated fixture has no observed pair event, and data loss/inconclusive flags are visible. Neither proves completeness.

**Do not proceed / out of scope:** If callbacks cannot be associated with roles/window or calibration fails, keep native contact endpoint unavailable. Do not reinterpret 2-D separation as sensor evidence.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
