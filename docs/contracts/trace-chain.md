# Evidence chain: trace bytes to derived handoff

Contract for how a strict paired recording becomes a comparison input and
then a derived handoff, without inventing a new trace format. Each link
names its existing verifier; a chain is only as strong as its first broken
link. Enforced by `tests/test_evidence_chain_matrix.py` on top of
`tests/test_trace_audit.py` and `tests/test_trial_audit.py`. Termination
eligibility (which endings may enter the chain at all) is governed by
[exit-matrix.md](exit-matrix.md); tick application order by
[tick-order.md](tick-order.md).

## The chain

```
trace bytes ──▶ trace_sha256 ──▶ clean-stop receipt ──▶ termination sidecar
     │                                                        │
     └────────────── ticket / frame ◀─────────────────────────┘
                          │
                          ▼
                   derived scenario ──▶ comparison plan ──▶ two arms
                                                                │
                                                                ▼
                                                       derived handoff
```

| Link | Transition | Existing verifier | Included fields | Excluded / never carried |
| --- | --- | --- | --- | --- |
| L1 | trace bytes → structural audit + `trace_sha256` | `opg.trace_audit.audit`, `opg.trial_audit.audit_trial` | every raw byte (manifest + frame lines) feeds the byte hash; audit checks manifest schema/backend/road, consecutive ticks, actor identity/roles, applied action validity, source rules (`command`/`hold`/`fallback`), timing bounds | the report exposes aggregate counts, statuses, and bounded finding details, not raw actor IDs, actions, or local paths |
| L2 | digest → clean-stop receipt | `opg.receipt.verify_receipt` (`matches_local_clean_stop`) | `receipt_schema`, `kind`, `trace_sha256`, `ticks` (contiguous tick count re-derived from the bytes) | actor IDs, actions, lease tokens, seat invites, file paths |
| L3 | receipt + trace → termination sidecar | `opg.termination_verify.verify_termination` (`matches_local_termination`) | `termination_schema`, `kind`, `stage`, `reason`, `last_tick`, `trace_sha256`; re-runs L2 and the trial audit and requires all three to agree on digest and tick count | actor IDs, lease tokens (failure-shell hygiene, T10), stop source, strict-mode proof |
| L4 | ticket → captured frame | `opg.capture_resolve.load_ticket`, `resolve_capture` | ticket `schema`, `recording_id`, `tick`, `frame_sha256`; binds `recording_id` to the trace manifest and `frame_sha256` to the exact bytes of the frame line at that tick; requires both roles' commands applied by then | seat invites, session capabilities, observation receipts, private pipe content |
| L5 | frame → derived scenario | `opg.capture_resolve._resolve_capture`, `opg.policy_plan.scenario_digest` | scenario manifest: `schema`, `backend`, `step_seconds`, `seed`, `horizon_ticks`, `road`, `initial` poses, `goals`, `source` (`kind=kinematic_trace_state`, capture tick) | actor IDs, applied actions after the capture tick, tokens, invites, trace bytes |
| L6 | scenario → comparison plan | `opg.policy_plan.build_plan` / `validate_plan` / `plan_digest` | `schema`, `scenario_sha256`, `seed`, `horizon_ticks`, `role`, `fixed_opposite_policy`, `wire_schema`, `runner`, arm labels | participant identity (labels are operator declarations), trace content |
| L7 | plan → two arms | `opg.policy_compare.compare_arms`, `opg.captured_policy_compare.compare_captured_policies` | each arm's `plan_sha256`, declared arm name/label, step count, bounded metrics; deltas computed only when both arms are complete | a missing arm is never scored or imputed; arm files are bound by hash, not embedded upstream |
| L8 | arms → derived handoff | `opg.captured_policy_handoff.make_captured_policy_handoff` / `verify_captured_policy_handoff` | exactly four files (`scenario.json`, `plan.json`, `comparison-summary.json`, manifest); manifest carries per-file SHA-256, capture anchors (`source_tick`, `trace_sha256`, `frame_sha256`, `scenario_sha256`), `plan_sha256`, arm file hashes, limits | source trace/ticket/receipt/termination bytes, arm file contents, actor IDs, tokens, invites, recording IDs, paths |

The captured case (`opg.captured_policy_case`) is the L4–L6 bundle: it
copies the four source artifacts into an owner-private directory, derives
scenario and plan, and its manifest binds every file by SHA-256.
`verify_captured_policy_case` re-derives scenario and plan from the copied
sources and refuses any byte that does not reproduce.

## Two kinds of digest

- **Byte hash** (`trace_sha256`, `frame_sha256`, per-file manifest hashes):
  SHA-256 over exact bytes. Any byte change — including whitespace or key
  order — changes it. It proves *these bytes*, nothing about meaning.
- **Canonical semantic digest** (`scenario_sha256`, `plan_sha256`):
  SHA-256 over canonical JSON (sorted keys, compact separators, NaN
  refused) of a validated object. Reformatting the JSON file does not
  change it; changing a pose, goal, label, or horizon does.

The two are never interchangeable: a matching semantic digest does not
prove the trace bytes, and a matching byte hash does not prove the
derived scenario was computed correctly — re-derivation does that.

## First broken link

Verification walks L1→L8 in order and stops at the first failure; later
links are not evaluated and no metrics are produced. The matrix fixtures
pin one break per boundary:

| Fixture | Tamper | First broken link | Expected reason |
| --- | --- | --- | --- |
| valid | none | — (all links pass) | case, comparison, and handoff verify |
| one_byte_changed | one byte changed in the captured frame line; receipt and termination re-issued over the changed bytes | L4 ticket/frame | `Capture frame digest does not match the ticket` |
| source_toggled | tick-1 applied `source` changed from `command` to `fallback`; receipt and termination re-issued | L1 trial audit | `invalid_trace` (fallback payload invalid; first-tick pair not established; termination verifier: trace does not establish the declared stage) |
| terminal_frame_deleted | last frame line removed; receipt re-issued for the truncated trace, termination kept | L3 termination | `Termination sidecar does not match the trace and receipt` |
| foreign_receipt | receipt copied from another session | L2 receipt | `does_not_match` (`sha256_matches` false) |

In every broken fixture the case directory is absent and no comparison or
handoff output exists: a broken link produces no downstream numbers that
could look plausible.

## Integrity, provenance, authentication

- **Integrity** — bytes and derived objects match their digests and
  re-derivation. This chain proves integrity of the local artifacts.
- **Provenance claim** — fields such as arm labels, `termination_reason`,
  and `counterpart_scope` are operator declarations recorded in unsigned
  files. The chain binds them to the artifacts; it does not make them
  true.
- **Authentication** — none. Every digest here is unsigned. Digest
  equality is never proof of author identity, participant identity, or
  consent, and a verified chain does not prove strict mode was enabled,
  why a controller stopped, recording completeness, or physical accuracy.
  Verifier outputs carry these limits explicitly (`unverified_unsigned`,
  `declared_labels_not_authentication`, and peers).

## Prohibited inclusions

Seat invites, session capabilities, lease tokens, observation receipts,
and private pipe content must never enter any link's artifacts. Tickets
bind by `recording_id` and frame hash only; handoff manifests carry
digests and declared labels only. The matrix test seeds actor IDs and
tokens from the live room and asserts their absence from case and
handoff bytes.
