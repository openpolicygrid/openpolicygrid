# Pilot consent and retention rules (pre-human gate)

**Task:** T14 · Define consent and discard rules before human use
**Status:** Rules defined and dry-run verified with synthetic fixtures only.
No human session has run under these rules, no recruitment has occurred, and
the T03 study rollout remains blocked. T15 owns any future pilot design.
This document is an operational rule set, not institutional approval, not
legal advice, and not a promise that any particular law is satisfied.
Organizational research/ethics review is a gate before human use whenever
it applies to the operator's organization; sessions must not start until
that review question is answered in writing by the operator.

**Executable specification:** `tests/test_pilot_export_allowlist.py`
enumerates the exact derived-export fields, dry-runs the four consent
scenarios in §8 with synthetic data, and fails if a seeded fake secret
appears in any export byte stream. If this document and the test disagree,
the work is not done: fix one of them before any human use.

## 1. Defaults

- **Local-only by default.** Captures stay on the private operator
  workstation in owner-private directories (mode `0700` directories,
  `0600` files, matching the existing seat-file and handoff handling).
  Nothing is uploaded, synced, or sent by the preview tooling.
- **Raw participant traces are never published by default** and are never
  part of a derived export (§5). Sharing anything requires the separate
  derived-results consent in §3.
- **No implicit consent.** Joining a room, accepting a seat invite, or
  completing a trial never implies consent to share data. The seat invite
  is an admission secret, not a consent record (§6).
- **Synthetic first.** Every rule below is exercised with synthetic
  fixtures before any human session. Scripted-controller results are
  reported as scripted results, never as human evidence.

## 2. What a participant is told before joining

Before a seat is offered, the operator gives the participant, in plain
language, all of the following. A session must not start if any item is
missing or still a placeholder.

1. **Purpose.** What the session is for (for example: comparing two
   controllers from a saved starting state on a kinematic crossing), what
   it is not for (not a driving test, not a safety evaluation of the
   participant), and that the backend is a kinematic preview, not physics.
2. **Data types recorded.** Exactly: control inputs per tick (car
   steer/throttle/brake or walker direction/speed), tick timings, actor
   poses (x, y, yaw, speed for both roles), goal/completion outcomes, and
   session state transitions (join, leave, lease expiry, stop reason).
   No audio, no video, no keystrokes outside the control inputs, no
   location, no device identifiers.
3. **Observation scope.** What each seat can observe during the trial (the
   room's actor-scoped observation: own pose, the other role's pose when
   in scope, road geometry, tick), and that the recording contains both
   roles' poses and inputs for the whole trial.
4. **How to leave.** Closing the seat client or letting the 5-second
   lease expire ends participation; in a strict paired trial the trial
   aborts and is recorded as interrupted. Leaving needs no reason and has
   no penalty.
5. **Retention deadline.** The exact deadlines in §7, stated as dates
   computed from the session date, including the backup horizon.
6. **Contact channel.** A working channel the participant can use to ask
   questions, withdraw, or request deletion:
   `CONTACT_CHANNEL: <operator must fill in a monitored address before
   any human session; sessions must not start while this placeholder
   remains>`.
7. **The two separate choices** in §3, and the right to decline either
   or both.

## 3. Two separate consents

Consent is recorded as two independent yes/no choices. Neither defaults
to yes, and pre-ticked or bundled consent is invalid under these rules.

- **Consent A — participate.** Permission to run the trial and record the
  data types in §2 for local analysis. Declining means no trial and no
  recording.
- **Consent B — share derived results.** Permission to include the
  session's derived export (§5, allowlisted fields only) in a named
  sharing scope (for example: a private research handoff to a named
  second investigator, or a public report). The scope is stated when
  consent is asked; a new scope needs a new consent.

A participant may complete a short trial with Consent A only. In that
case the session runs, local analysis may proceed, and **no derived
export may be created for sharing** (§5 export gate). Consent B may be
asked after the trial; declining it changes nothing about the completed
trial.

Consent records are operator-private, stored separately from session
data, and referenced by opaque session ID (§4) only. A consent record
contains: opaque session ID, Consent A (yes/no, timestamp), Consent B
(yes/no, timestamp, sharing scope if yes), revocation state (§7), and
the retention deadlines (§7). It contains no participant name in any
artifact that leaves the operator workstation.

## 4. Opaque session IDs and artifact naming

- Every session gets an opaque ID of the form `opg-pilot-<32 lowercase
  hex characters>` (128 bits from the operating system's random source),
  generated locally at session creation.
- Artifact names, directory names, export file names, and ledger entries
  use only the opaque ID and fixed vocabulary from §5. **No names,
  voices, location, account identifiers, email addresses, or free-text
  participant labels may appear in artifact names or export fields.**
- Arm labels in derived exports are operator-assigned neutral labels
  matching the plan label pattern (`[A-Za-z0-9][A-Za-z0-9_.-]{0,47}`),
  chosen from neutral vocabulary (for example `baseline-a`,
  `candidate-b`). Participant-supplied text is never used as a label:
  the handoff format itself warns that human-supplied labels may be
  sensitive.
- The mapping from opaque ID to any real-world identity, if the operator
  keeps one at all, lives only in the operator-private consent record,
  never in session directories or exports.

## 5. Derived export allowlist (release gate)

A derived export may be created **only** when all of the following hold:
Consent B = yes for the named sharing scope; the session is not revoked
(§7); and the export is built by allowlist projection, never by copying
session files and scrubbing names afterwards.

The only exportable artifact is the private derived-only handoff already
implemented by `opg/captured_policy_handoff.py`, containing exactly
these four files and no others:

| File | Content (allowlisted fields) |
| --- | --- |
| `scenario.json` | `schema`, `backend`, `step_seconds`, `seed`, `horizon_ticks`, `road.{center_y,crossing_half_width,crossing_x,half_width}`, `initial.{car,walker}.{x,y,yaw,speed}`, `goals.{car_x,walker_y}`, `source.{kind,tick}` |
| `plan.json` | `schema`, `scenario_sha256`, `seed`, `horizon_ticks`, `role`, `fixed_opposite_policy`, `wire_schema`, `runner`, `arms.{baseline,candidate}` (neutral labels only, §4) |
| `comparison-summary.json` | `schema`, `capture.{source_tick,trace_sha256,frame_sha256,scenario_sha256}`, `plan_sha256`, `role`, `seed`, `horizon_ticks`, `fixed_opposite_policy`, `arm_file_sha256.{baseline,candidate}`, per-arm `{label,steps,abstentions,metrics}`, `candidate_minus_baseline`, `limits` (six fixed limit strings). Per-arm `metrics` is exactly: `progress.{car,walker}.{goal_reached,completion_time_s,timed_out,axis_progress_fraction}`, `dual_completion`, `approximate_overlap_episodes`, `minimum_signed_point_to_car_box_clearance_m`, `conflict_zone_center_cooccupancy_ticks`, `physics_contact` |
| `captured-policy-handoff.json` | `schema`, `files.{scenario.json,plan.json,comparison-summary.json}` (SHA-256 per file), `capture` (same four anchors), `plan_sha256`, `arm_file_sha256`, `limits` |

`tests/test_pilot_export_allowlist.py` enumerates every leaf field path
of these four files plus the sanitized support summary and asserts the
sets match exactly; any new field in the real handoff code fails the
test until this allowlist is deliberately updated and re-reviewed.

**Never exportable:** the raw trace (`trace.jsonl`), capture ticket,
receipt, termination file, case source files, seat-invite files or
tokens, controller code or models, process logs, machine paths,
credentials, participant names or contact details, consent records, and
free-text notes. Digests (`trace_sha256`, `frame_sha256`,
`arm_file_sha256`) are unsigned anchors for local consistency; they are
not proof of identity and must not be presented as authenticity.

**Support summaries** (`opg/preview_support.py`) are a separate,
narrower surface: exactly `schema`, `status`, `recording`,
`termination`, `recorded_ticks`, `capture`, `case`, with fixed state
vocabulary. A support summary may be shared for troubleshooting only
with Consent B; the whole session directory must never be copied for
support.

Even allowlisted derived data can be sensitive: a derived starting pose
and timing describe one recorded moment. Derived exports stay private
unless Consent B names a public scope, and reports must carry the
handoff's limit statements (one kinematic start; not human-response or
road-safety evidence; controller identity is declared labels, not
authentication).

## 6. Seat invites are secrets, not consent

Seat-invite files (`opg/seat_invites.py`, `opg/seat_file.py`) hold
single-use 64-hex admission tokens in owner-private files. Rules:

- Invite tokens never appear in session artifacts, exports, logs,
  support summaries, or consent records. The loader returns only the
  requested role's token and discloses nothing else; operators must not
  copy invite files into session directories.
- Accepting an invite is admission, not consent. Consent A/B (§3) is
  obtained and recorded separately, before the trial starts.
- A consumed or expired invite is dead; re-admission needs a fresh
  invite and a fresh consent check.

## 7. Retention, withdrawal, and deletion

Deadlines are computed from the session date and told to the participant
before joining (§2). The storage owner is the operator role accountable
for these deadlines; the owner must be able to state, for any opaque
session ID, the retention deadline, the backup horizon, and the current
deletion status.

| Data class | Retention rule |
| --- | --- |
| Raw session data (trace, ticket, receipt, termination, case sources) | Delete no later than **30 days** after the session date (`RAW_TTL_DAYS = 30`), or immediately on withdrawal, whichever is earlier |
| Derived export (private handoff, Consent B = yes) | May be retained for the named sharing scope; revocable until release (§7.1). If Consent B = no, no shareable export is created; any locally built handoff is treated as raw data and deleted on the raw deadline |
| Consent record | Retained while any session data exists, plus until the backup horizon passes; then reduced to the deletion receipt (§7.2) |
| Backups / snapshots / synced copies | Deletion propagates on the backup rotation; every backup copy expires no later than **35 days** after the deletion date (`BACKUP_HORIZON_DAYS = 35`). A deletion is not "complete" until this horizon passes |
| Support summaries already shared | Treated as released derived data (§7.1); the operator records what was shared, with whom, and when, by opaque ID |

### 7.1 Withdrawal and revocation

- **Before release:** a participant may withdraw at any time via the
  contact channel (§2). The operator marks the session **revoked** in
  the consent record (opaque ID, timestamp, scope: raw + derived), the
  export gate (§5) refuses revoked sessions, and raw + derived data in
  scope are deleted under §7.2. Withdrawal needs no reason.
- **After release:** revocation stops all future distribution and
  triggers deletion of operator-held copies under §7.2. Copies already
  shared with named recipients cannot be recalled by the operator; the
  operator notifies named recipients of the revocation and records that
  notification. This limit is stated to the participant before Consent
  B is asked. No stronger promise is made.
- Revocation state is checked at export time, at sharing time, and
  before any report is generated. A revoked session contributes no data
  to any later analysis or report.

### 7.2 Deletion procedure and confirmation

For a deletion (deadline, withdrawal, or operator decision), the
storage owner:

1. Inventories every location for the opaque ID: session directory,
   case directory, handoff directory, support-summary copies, temporary
   copies, and backup/snapshot sets that contain them.
2. Deletes raw + derived data in scope from active storage, then
   verifies absence by scanning the inventoried locations for the
   opaque ID and the session's artifact names.
3. Records a deletion receipt containing only: opaque session ID, scope
   deleted (raw / derived / both), deletion date, backup horizon date
   (deletion date + 35 days), verification method, and status.
4. Reports status honestly in three states: `active_deleted` (gone
   from active storage, backups pending), `backup_pending` (with the
   horizon date), and `fully_expired` (horizon passed, no copy
   remains in any inventoried location). "Deleted" without a state is
   not a confirmation.
5. On request, confirms the status and horizon date to the participant
   through the contact channel.

Deletion of files is ordinary filesystem deletion on the operator
workstation; these rules do not claim forensic erasure of storage
media. Operators with stricter organizational requirements apply those
in addition, and say so in the pre-join disclosure (§2).

## 8. Dry-run scenarios (synthetic verification)

`tests/test_pilot_export_allowlist.py` dry-runs all four scenarios with
synthetic fixtures and a fake clock. No human data is involved.

1. **Consent decline.** Consent A = no: no trial starts, no session
   data is created, no export is possible.
2. **Opt-in without export.** Consent A = yes, Consent B = no: a short
   synthetic trial completes, local derived computation works, and the
   export gate refuses to produce a shareable export. This is the
   "complete a trial without agreeing to public data" path.
3. **Withdrawal before release.** Consent A = B = yes, then withdrawal:
   the session is marked revoked, the export gate refuses, raw +
   derived data are deleted from active storage, and the deletion
   receipt shows `backup_pending` with the correct horizon date.
4. **Deletion across storage and backups on TTL.** Raw data reaches
   the 30-day deadline and is deleted; backup copies remain visible as
   `backup_pending` until day 35 after deletion, then the status
   becomes `fully_expired` and no copy remains in any inventoried
   location.

The test also seeds a fake secret and identifying strings (participant
name, voice transcript, location, account ID, seat token) into the raw
synthetic session and asserts none of them appear in any export byte
stream, file name, support summary, consent record export view, or
deletion receipt.

## 9. Gates that remain closed

- **No recruitment** under this document. Recruitment, eligibility, and
  pilot session design belong to T15 and to the operator's ethics
  review (§1 gate).
- **No institutional approval claim.** Nothing here asserts that any
  ethics board, university, or regulator has approved human use.
- **No legal promise.** Retention and deletion rules are operational
  commitments of the operator, stated with their limits (§7.1, §7.2).
- **No public release on implicit consent.** Public sharing requires
  Consent B naming a public scope, a non-revoked session, and the §5
  allowlist, in that order.
- **T03 rollout remains blocked** for its own reasons (held-out
  independence unresolved). These consent rules do not unblock it, and
  human data must never be pooled with the T03 synthetic trials.

## 10. Operator pre-flight checklist (before any human session)

1. Ethics-review question answered in writing (§1).
2. `CONTACT_CHANNEL` filled with a monitored address (§2).
3. Disclosure text (§2) prepared with session-date retention deadlines.
4. Consent record store ready, separate from session directories (§3).
5. Opaque-ID generation and neutral label vocabulary ready (§4).
6. Export gate verified: `python3 -m unittest discover -s tests -p
   test_pilot_export_allowlist.py -v` passes with a nonzero test count.
7. Storage inventory and backup rotation known well enough to honor
   §7.2, with the 30-day and 35-day horizons computable per session.
8. Seat invites generated fresh; invite files owner-private and outside
   session directories (§6).
