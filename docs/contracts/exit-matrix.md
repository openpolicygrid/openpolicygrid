# Strict trial exit matrix

Contract for separating normal endings from broken trials in the strict
paired room (`--paired-start --strict-paired-continuity`). Frozen against
the T05 room v1 contract; enforced by `tests/test_strict_exit_matrix.py`
plus `tests/test_trial_continuity.py` and `tests/test_termination_verify.py`.

## State model

```
waiting ──both seats ready──▶ armed ──tick 1 applied──▶ running
   ▲                            │                          │
   └── seat change clears ──────┘                          ├─▶ clean_ended
       both ready actions                                  └─▶ interrupted
waiting/armed ──operator stop──▶ never_started
any state ──death before termination publication / evidence failure──▶ broken
```

- **waiting**: staging at tick 0, at least one seat not ready.
- **armed**: staging at tick 0, both seats have staged ready actions.
- **running**: tick 1 applied; both original controllers hold live leases.
- **clean_ended**: a started trial that shuts down successfully without a
  recorded interruption, evidenced by termination `stage=started` and
  `reason=graceful_stop`. The strict server has no paired-room deadline
  transition. The paired launcher can initiate the graceful stop at its
  `--seconds` deadline or on signal and reports that separately as
  `stop_reason=timeout` or `stop_reason=signal` in `paired-room.json`;
  the sidecar itself carries no stop-source or final-lease evidence.
- **interrupted**: started trial stopped by `actor_left` or
  `lease_expired`. There is no transition from interrupted to publishable:
  joins are refused, capture returns 503, ticks stay frozen, and the
  interrupted run never becomes a comparison input.
- **never_started**: staging stopped with `graceful_stop` at tick 0.
- **broken**: the ending cannot be evidenced (death before termination
  publication, missing or mismatched receipt). Broken is not a trial
  outcome. A refused output destination is a refused attempt, not a
  broken trial.

## Eligibility rule

A recording may become a policy case (a comparison input) only when all
three hold: (1) verified trace binding — receipt and termination sidecar
agree with the exact trace bytes and last tick
(`matches_local_termination`); (2) a clean strict end — stage `started`,
reason `graceful_stop`; (3) a qualifying capture ticket for an eligible
frame. A successful launcher exit alone proves none of these. A truncated
trace is never relabelled complete, and a missing participant is never
filled with a silent scripted replacement.

## Decision table

Runtime evidence is what the pinned code actually emits or exposes.
Operator classification is the matrix label used to choose the next
action; classifications are not runtime reason values unless the runtime
evidence column says so. The only termination `reason` values emitted by
the strict runtime are `graceful_stop`, `actor_left`, and
`lease_expired`.

| Row | Ending | Terminal state | Runtime evidence | Operator classification | Publishable | Next operator action |
| --- | --- | --- | --- | --- | --- | --- |
| missing_ready | One seat never readies | waiting | `/trial-status.ready` is not true for both roles | `awaiting_both_ready` | no | Wait for the second seat's ready action, or stop the staging room |
| seat_change_before_start | Seat leaves or lease lapses at tick 0 | waiting | `/trial-status.ready` resets to false for both roles | `ready_cleared_seat_change` | no | Re-admit under normal rules and collect fresh ready actions from both seats |
| started_graceful_stop | Started trial stops gracefully (operator signal or launcher `--seconds` deadline) with no recorded interruption | clean_ended | termination `stage=started`, `reason=graceful_stop`; launcher summary may add `stop_reason=timeout` or `stop_reason=signal` | `started_graceful_stop` | yes, with qualifying capture | Verify receipt + sidecar, then build the case |
| operator_stop_staging | Graceful stop before tick 1 (operator signal or launcher timeout during staging) | never_started | termination `stage=staging`, `reason=graceful_stop`, `last_tick=0` | `operator_stop_staging` | no | Discard as a trial; rerun staging when both controllers are present |
| process_death | Engine/process dies or cleanup fails before termination publication | broken | no termination sidecar is published | `cleanup_failed_no_termination` | no | Keep any diagnostic trace privately; rerun the trial from staging |
| lease_expiry_after_start | A 5 s lease expires after tick 1 | interrupted | termination `stage=started`, `reason=lease_expired` | `lease_expiry_after_start` | no | Keep the verified recording for inspection; rerun the trial |
| actor_left_after_start | Authenticated leave after tick 1 | interrupted | termination `stage=started`, `reason=actor_left` | `actor_left_after_start` | no | Keep the verified recording for inspection; rerun the trial |
| missing_receipt | Receipt or sidecar file absent | broken | verifier API raises `OSError`; CLI reports `status=unavailable` | `evidence_unavailable` | no | Restore the missing evidence file or rerun; do not hand-write a receipt |
| mismatched_receipt | Receipt/sidecar disagree with trace bytes or ticks | broken | verifier raises `TerminationVerificationError`; CLI reports `status=invalid` | `receipt_trace_mismatch` | no | Treat the bundle as untrusted; rerun the trial |
| output_already_existing | Termination or case destination exists | refused attempt (recording state unchanged) | `TrialEndError: Termination destination already exists.` or case-builder refusal | `destination_exists` | attempt: no (recording may still be eligible at a fresh path) | Choose a new output path; never overwrite the existing artifact |
| clean_ended_no_capture | Clean end, launcher observed no eligible capture frame | clean_ended | launcher `capture_status=no_eligible_frame_observed`; capture-policy-room `status=no_eligible_capture`; case builder skipped | `no_qualifying_capture` | no | Keep the recording; rerun if a capture is required |
| invalid_capture_ticket | Clean verified end, but capture ticket missing, mismatched, or invalid when passed to the case builder | clean_ended | termination verifies; case builder rejects the ticket | `invalid_capture_ticket` | no | Keep the recording and ticket for review; do not hand-write a ticket |
| clean_ended_eligible | Clean end with qualifying capture | clean_ended | termination `stage=started`, `reason=graceful_stop`, verified capture ticket, fresh output path | `clean_ended_eligible` | yes | Build the case and verify it before any comparison |

A process that dies after the termination sidecar has been published is
not the `process_death` row: classify that recording by its published
evidence through the verifier rows above.

## Failure-shell hygiene

Termination sidecars, receipts, and verification errors carry no actor
IDs or lease tokens. The sidecar contains only schema, kind, stage,
reason, last tick, and the trace digest. Operators must not paste tokens
into failure reports; the matrix tests assert their absence.

## Limits

Termination files are unsigned. A verified match establishes internal
agreement between trace, receipt, and sidecar — not that strict mode was
enabled, why a controller stopped, or that the trial was valid or safe
(see STRICT_TRIAL.md). Reasons are reported metadata. The process-death
test injects an engine-close failure inside `serve()`; it does not kill
a live operating-system process.
