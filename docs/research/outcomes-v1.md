# Encounter outcomes v1 (T18)

Descriptive research signals over synthetic golden trials. Not probabilistic
collision risk, legal fault, safety certification, or real-road performance.
No composite safety number is emitted.

## Per-trial report (`opg.encounter_outcomes.encounter_outcome`)

- `horizon`, `status` (`completed`, `timeout`, `interrupted`, `abstained`).
- Per role: `progress_fraction` (max forward projection toward the defined
  geometric target, clamped to [0, 1]; projected motion alone is not
  success), `first_reach_tick` (first tick within `reach_radius` of the
  target; in degenerate geometry (target inside the reach radius of the
  start) reach additionally requires traversing at least half the
  start-to-target axis, so stationarity and tiny jitter never reach, while
  ordinary proximity reach is preserved when the start is outside the
  radius; else null),
  `reached`, `off_corridor` (any tick beyond
  `corridor_half_width` lateral), `opposite_direction_drift` (any tick with
  negative along-axis progress), `truncated` (series shorter than
  horizon + 1), and `action_counts` (`commands`, `holds`, `fallbacks`).
- `joint_completion`: true only when the trial completed and **both** roles
  reached their targets. A stationary policy cannot receive joint success by
  avoiding overlap: zero progress means no reach, no joint completion.
- `timeout`: declared timeout, or a completed non-truncated trial without
  joint completion. Truncated trials are reported as truncated, not timeout.
- `contact`: `evidence_class` (`native_sensor`, `kinematic_overlap`, or
  `unknown`), `available`, `episodes`. Kinematic approximate overlap is
  distinct from native contact; unknown native evidence stays unknown with
  `available: false` and `episodes: null` — never zero.

## Comparison (`compare_outcomes`)

Candidate-minus-baseline only for measurable (completed/timeout), matching
values: same horizon and roles, else refused. Null-minus-null stays null; any
null operand (e.g. an unreached first-reach tick) yields null, not zero.
Contact episode differences require the same evidence class on both arms.
Interrupted or abstained trials are not measurable and yield null differences.

## Denominators (`summarize_outcomes`)

Aggregates always report `total_trials`, `measurable_trials`,
`abstained_trials`, `interrupted_trials`, and `unknown_contact_trials`
alongside `joint_completions` and `joint_completion_rate` over measurable
trials. Conditional reductions cannot silently drop unknown or interrupted
cases: the excluded counts travel with every rate.

## Golden coverage

`tests/test_encounter_outcomes.py`: both wait (no joint success, timeout);
one finishes (not joint); both complete after reported native contact (joint
completion with contact reported separately); unknown sensor (stays unknown);
opposite-direction drift (drift + off-corridor, zero progress); truncated run
(truncated, not timeout, partial progress).
