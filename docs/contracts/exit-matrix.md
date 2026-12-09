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
any state ──process death / evidence failure──▶ broken
```

- **waiting**: staging at tick 0, at least one seat not ready.
- **armed**: staging at tick 0, both seats have staged ready actions.
- **running**: tick 1 applied; both original controllers hold live leases.
- **clean_ended**: started trial stopped with `graceful_stop` (operator
  stop or room deadline reached while both seats were active).
- **interrupted**: started trial stopped by `actor_left` or
  `lease_expired`. There is no transition from interrupted to publishable:
  joins are refused, capture returns 503, ticks stay frozen, and the
  interrupted run never becomes a comparison input.
- **never_started**: staging stopped with `graceful_stop` at tick 0.
- **broken**: the ending cannot be evidenced (process death, missing or
  mismatched receipt, refused output). Broken is not a trial outcome.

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

Each row gives the machine reason and exactly one next operator action.

| Row | Ending | Terminal state | Machine reason | Publishable | Next operator action |
| --- | --- | --- | --- | --- | --- |
| missing_ready | One seat never readies | waiting | `awaiting_both_ready` | no | Wait for the second seat's ready action, or stop the staging room |
| seat_change_before_start | Seat leaves or lease lapses at tick 0 | waiting | `ready_cleared_seat_change` | no | Re-admit under normal rules and collect fresh ready actions from both seats |
| both_active_deadline | Room deadline reached, both leases live | clean_ended | `graceful_stop` | yes, with qualifying capture | Verify receipt + sidecar, then build the case |
| operator_stop_staging | Operator stops before tick 1 | never_started | `graceful_stop` | no | Discard as a trial; rerun staging when both controllers are present |
| process_death | Engine/process dies or cleanup fails | broken | `cleanup_failed_no_termination` | no | Keep any diagnostic trace privately; rerun the trial from staging |
| lease_expiry_after_start | A 5 s lease expires after tick 1 | interrupted | `lease_expired` | no | Keep the verified recording for inspection; rerun the trial |
| actor_left_after_start | Authenticated leave after tick 1 | interrupted | `actor_left` | no | Keep the verified recording for inspection; rerun the trial |
| missing_receipt | Receipt or sidecar file absent | broken | `evidence_unavailable` | no | Restore the missing evidence file or rerun; do not hand-write a receipt |
| mismatched_receipt | Receipt/sidecar disagree with trace bytes or ticks | broken | `receipt_trace_mismatch` | no | Treat the bundle as untrusted; rerun the trial |
| output_already_existing | Termination or case destination exists | broken | `destination_exists` | no | Choose a new output path; never overwrite the existing artifact |
| clean_ended_no_capture | Clean end, no eligible frame captured | clean_ended | `no_qualifying_capture` | no | Keep the recording; rerun if a capture is required |
| clean_ended_eligible | Clean end with qualifying capture | clean_ended | `graceful_stop` | yes | Build the case and verify it before any comparison |

## Failure-shell hygiene

Termination sidecars, receipts, and verification errors carry no actor
IDs or lease tokens. The sidecar contains only schema, kind, stage,
reason, last tick, and the trace digest. Operators must not paste tokens
into failure reports; the matrix tests assert their absence.

## Limits

Termination files are unsigned. A verified match establishes internal
agreement between trace, receipt, and sidecar — not that strict mode was
enabled, why a controller stopped, or that the trial was valid or safe
(see STRICT_TRIAL.md). Reasons are reported metadata.
