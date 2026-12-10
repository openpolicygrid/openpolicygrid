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
enumerates the exact derived-export fields and types from the actual
production handoff and support outputs, dry-runs the consent scenarios
in §8 against a real short synthetic strict-room trial, and fails if a
seeded fake identifier appears in any emitted export, support output
(including the support summary's stdout bytes), or deletion-receipt
filename or byte stream — receipts are enumerated, every emitted
receipt file is scanned, never just one known path. If this document
and the test disagree, the work is not done: fix one of them before
any human use.

## 1. Defaults

- **Local-only by default.** Captures stay on the private operator
  workstation in owner-private directories (mode `0700` directories,
  with file modes verified at `0600` under §6 before any copy or
  backup). Nothing is uploaded, synced, or sent by the preview
  tooling.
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
2. **Data types recorded.** Exactly what the trace and evidence files
   retain: per-tick frames with both actors' poses (x, y, yaw, speed),
   road geometry, events and overrun counts; the applied controls for
   each actor (action values, source, role, mode, and timing fields such
   as `enqueue_to_apply_ms` and `accepted_after_tick`); pseudonymous
   room-generated actor IDs keying the applied map and actor entries; a
   pseudonymous `recording_id` in the trace header and capture ticket;
   goal/completion outcomes; and session state transitions (join, leave,
   lease expiry, stop reason). No audio, no video, no keystrokes outside
   the control inputs, no location, no device identifiers, no names.
3. **Observation scope — two different views.** A seated participant's
   controller feed is the actor-scoped `/observation` response: own pose,
   the other role's pose only when within the 22 m scope, road geometry,
   and tick. Separately, the browser's spectator view polls `/world`,
   which returns the broader room snapshot (all actors in the current
   frame, road, tick) to permitted local same-origin requests without a
   seat token. The spectator view is not controller input, and the
   operator must not feed it to a study controller. The participant is
   told both facts, and that the recording contains both roles' poses
   and applied inputs for the whole trial. Spectating is only possible
   while the room is running: once the room stops, `/world` answers
   `503` ("Simulation stopped") for as long as the stopped handler
   remains reachable, and no live view is available.
4. **How to leave.** The browser's **Leave to spectate** control releases
   the seat; closing the seat client or letting the 5-second lease
   expire has the same effect. During staging, a departure or detected
   lease expiry clears both seats' ready actions and the trial does not
   start; the room itself keeps running, so a browser participant who
   leaves during staging may continue watching as a spectator via
   `/world` (§2 item 3). After tick 1 in a strict paired trial, a
   departure or detected lease expiry interrupts the trial: the room
   stops, the recording is marked interrupted, no capture or case is
   produced, and spectating ends with the room — `/world` returns `503`
   while the stopped handler remains reachable, so a participant who
   leaves after the start cannot keep watching the stopped trial.
   Leaving needs no reason and has no penalty.
5. **Retention deadline.** The exact deadlines in §7, stated as dates
   computed from the session date, including the backup horizon.
6. **Contact channel.** A working channel the participant can use to ask
   questions, withdraw, or request deletion:
   `CONTACT_CHANNEL: <operator must fill in a monitored address before
   any human session; sessions must not start while this placeholder
   remains>`.
7. **The two separate choices** in §3, and the right to decline either
   or both.

## 3. Two separate consents, recorded per seat

Consent is recorded per seat as two independent yes/no choices. Neither
defaults to yes, and pre-ticked or bundled consent is invalid under
these rules.

- **Consent A — participate.** Permission to run the trial and record
  the data types in §2 for local analysis. **Both seats must give
  Consent A before the trial starts**; if either participant declines,
  no trial runs and no session data is created.
- **Consent B — share derived results.** Permission to include derived
  data from the session (§5, allowlisted fields only) in a named sharing
  scope (for example: a private research handoff to a named second
  investigator, or a public report). Because derived data describes both
  seats' interaction, **both participants must give Consent B for the
  same named scope** before anything derived from both seats may be
  shared. A Consent B "yes" without a named scope is not a valid basis
  for release, and a changed scope needs fresh Consent B from both
  seats for the new scope.

Consent B may be asked before or after the trial; the release decision
is always re-checked at export and sharing time (§5, §7.1). A pair may
complete a short trial with Consent A only. In that case the session
runs, local analysis may proceed, and **no derived export may be created
for sharing** (§5 export gate). Declining Consent B changes nothing
about the completed trial.

Consent records are operator-private, stored separately from session
data, and referenced by opaque session ID (§4) only. A consent record
contains: opaque session ID; per-seat Consent A (yes/no, timestamp),
Consent B (yes/no, timestamp, sharing scope if yes), and revocation
state (§7); started/completion state; **every** release ever made for
the session (each release's scope, recipient IDs, and date — a later
release never overwrites an earlier one, §7.1); and the retention
deadlines (§7). It contains no participant name in any artifact that
leaves the operator workstation. A session ID is single-use: a trial
start is refused for a revoked session ID and for an ID whose trial
already started, and a revoked or started ID is never recycled for a
new session. The start gate re-reads the revocation evidence itself,
not only the persisted per-seat flags: a session whose withdrawal is
still pending (a visible marker without a validated witness and
receipt, §5) is refused before any trial runs, exactly like a
durably revoked one. The evidence is re-read after trial setup,
immediately before the trial runner is invoked, and the session is
marked started only after that runner-boundary check passes — a
marker landing during setup refuses the start
with zero runner calls and the session not started. A marker landing while a trial
runs, or after capture but before the completion gate's final
evidence read (below), discards the uncommitted capture instead
of completing the session: the session stays started and
single-use, never completes, and no capture is bound. Removing
the attempt owner marker from the backup (below) is setup, not
completion: the completion gate re-reads the evidence after the
owner marker is removed, so a withdrawal that becomes visible
at or after the marker removal and before that final evidence
read still discards the uncommitted capture instead of
completing the trial; the backup destination's identity is
then re-verified after that evidence re-read, as the literal
last check before completion is marked, so a backup
substituted during the final evidence read fails closed instead
of completing with a foreign backup bound. The gate's two
observations have explicit cutoffs. The **withdrawal cutoff**
is the final evidence read: a withdrawal landing after that
read does not abort the trial — completion is marked on the
evidence as read — and is instead a post-completion withdrawal
governed by §7 deletion of retained data. The **substitution
cutoff** is the identity sample taken immediately after the
final evidence read: a substitution landing after that sample
is outside the cooperating-writer model, exactly like a
substitution of confirmed evidence after a successful §5
confirmation. Discarding is a scoped abort-discard exception to §5's
pending-evidence deletion ban: abort cleanup may remove only the
in-progress capture created by the current start attempt — its
recording tree, plus the raw backup copy that same attempt just
made when it created one — because that capture was never
consented into retention and discarding it honors the withdrawal
signal. Abort cleanup never removes backups of completed
sessions, completed recordings, or any other session's data;
those are retained data governed by §5. The completion gate
also runs before the raw backup copy is attempted, and a
backup-copy failure routes through the same scoped abort: the
current capture is discarded, the attempt's bindings are
cleared, and a pre-existing backup destination is never
overwritten or removed. When no revocation evidence is
present, a failed backup copy fails closed — the session is
not marked completed and the failure is reported. The
attempt's bindings are cleared even when abort cleanup
itself fails, and the failed removal is reported, so
persisted state never retains pointers to removed trees or
half-cleared bindings. Discarding the backup requires
positive ownership proof: the attempt creates the backup
destination exclusively (creation fails when the
destination already exists, whoever created it and
whenever) and records an attempt owner marker inside it,
and abort cleanup removes the backup only while that
marker proves this attempt created the destination. A
destination created by another writer — including one
created after the attempt's ownership check, when the
copy then fails in its source scan before destination
creation — is preserved whatever the copy failure, as is
a destination substituted for the attempt's afterwards.
Deletion is entry-scoped, and the entry record is
creation-derived, not source-derived: before copying, the
attempt creates every destination entry itself —
directories exclusively, files as exclusive placeholders
the copy then fills through the held placeholder
descriptors, never by reopening the path — and records
an entry, bound to the full signature observed at its
creation (device, inode, link count, size, and
modification and change times) plus, for files, the
content digest of the bytes the attempt wrote, only
when its own creation succeeds. The record is live: it
is updated at each creation, so a failure partway
through precreation discards exactly the entries
created before it. Filled file descriptors and created
directory descriptors stay open through the post-copy
sweep, so no recorded inode can be recycled while the
sweep compares it, and the sweep verifies each
entry's full signature and content digest. A created
directory is held only after the directory opened
for holding is verified to be the directory sampled
immediately after its exclusive creation; a
replacement in between is foreign, never held or
recorded, and fails the copy closed. A failure to
sample the created directory likewise fails the
copy closed before any holding open is attempted,
and the reported error names the sampling failure
itself rather than a later operation's error. Parent-directory
records refresh only through the held parent
descriptor while the path still names the held
inode, so a replaced parent is never recorded as
attempt-owned. On a copy failure, held file and
directory records refresh from their held
descriptors under the same check before cleanup, so
a destination directory whose times the failed copy
itself updated (its final metadata copy runs before
the failure surfaces) remains recognizable as the
attempt's own and discardable. Abort
cleanup removes only those attempt-created entries
(the owner marker included), verifying each entry's
recorded full signature — and, for files, its content
digest — before removing it; the inode number alone
is never trusted as identity, because a deleted
entry's inode can be recycled by a recreated foreign
entry at the same path. An entry replaced after its
creation fails that signature-and-digest comparison —
a recreated entry carries its own creation time, so
its change time and digest differ even when its inode
number was recycled — and is foreign: preserved and
reported. Cleanup verifies every recorded entry
before removing anything, holds verified directories
open so their inodes cannot be recycled while
children are removed, and re-verifies each entry
immediately before its removal — directories by
full-signature equality between the path and the
held descriptor — so an entry replaced between the
verification and removal phases is preserved and
named in the report, never removed and never
silently omitted from it. Removal consumes
ownership: a successfully removed entry leaves the
owned set, so a foreign entry recreated at the
just-removed path is named in the report rather
than skipped as owned, and a failure to remove the
emptied quarantine root likewise names whatever
entries remain instead of surfacing as a bare
not-empty error. File removal is identity-bound
through removal staging, because an unlink by name
after verification would delete a different
regular file substituted in between. A verified
file is renamed — atomically, without replacing
any existing name — from its held parent directory
into an attempt-owned staging directory beside the
quarantine tree, re-verified there against its
recorded identity (device, inode, link count,
size, modification time) and content digest, and
unlinked only on a match. The staging directory
is claimed exclusively with restrictive
permissions, held by descriptor, and written only
by this cleanup; cooperating writers never mutate
its entries, so the staged verify-to-unlink window
is closed within the cooperating-writer model (a
same-uid writer that ignores staging ownership is
outside that model, exactly like a writer that
substitutes confirmed evidence after a successful
§5 confirmation). A mismatch in staging —
including a directory substituted for the verified
file, which the rename moves whole instead of
recursively deleting it on the strength of the
earlier verification — is renamed back without
replacing any existing name and preserved; an
entry whose restore is blocked is preserved in
staging with its staging location named in the
report, never deleted. A genuine deletion failure
still propagates, restoring the entry and then the
tree before the original error is reported. The
staging intent is recorded before the forward
rename, so an interruption landing after the rename
completes still finds the entry mid-staging:
recovery renames it back to its path, and when the
restore itself is interrupted or refused the raised
diagnostic names the staging location where the
entry is preserved; preserved entries and staging
leftovers are likewise named on every exception
exit path, not only in the normal-path report. The
intent is cleared only after the rename-back
outcome is determined, and only a
file-not-found result proves the staged name
absent: a recovery check failing any other way —
including an interruption of the check itself —
names the staging location instead of treating
the entry as restored, and the leftover scan runs
even when recovery is itself interrupted. The
staging candidate is recorded before its open
attempt, so a failed claim open still names
leftovers inside the candidate by pathname. The
staging directory is removed at teardown only
after its pathname is claimed by a no-replace
rename to a teardown-unique name and the renamed
directory still names the claimed directory
identity recorded when the claim was verified —
a substitute directory installed at the staging
pathname, even after teardown's identity sample,
is renamed back, preserved, and reported, never
removed; after a removal the parent directory is
scanned for the claimed identity, so a claimed
directory that survived elsewhere, or a staging
pathname reoccupied after the claim rename, is
likewise named. Reporting on an exception exit
runs after teardown, so a staging pathname
teardown itself preserves — a failed parent
open, exhausted teardown names, or an entry
arriving after recovery — is named in the raised
diagnostic instead of being preserved silently
behind an exception that was already pending.
Teardown records its candidate name before the
claim rename, so an interruption during identity
verification still names the teardown location,
and every descriptor close is attempted even
when teardown is interrupted. After a removal,
both a surviving claimed directory and a
reoccupied staging pathname are probed and
named; a survivor gets one second
identity-verified removal attempt and is
preserved and reported when it cannot be
removed empty. A recorded staging location is
named from its record when the reporting scan
itself cannot observe it: only a file-not-found
result proves a recorded location absent, and a
location whose listing and fallback check both
fail is named in the diagnostic as recorded but
unverified instead of being dropped. Where the
atomic rename is unavailable, the destination
name is claimed by an exclusive placeholder
whose descriptor is closed inside the rename's
cleanup. The claim's identity is sampled from
its held descriptor before the close, and
cleanup removes the placeholder only while it
still names that identity: the placeholder is
moved to an attempt-unique cleanup name and
unlinked only on an identity match there, so a
foreign entry substituted for the placeholder
is renamed back and preserved instead of
deleted. The cleanup name carries a per-attempt
token for every caller, so it is never
predictable from the destination name alone,
and a failure to draw that token after the
claim's existence is verified signals the
destination like any other cleanup failure
instead of escaping unnamed. When the placeholder cannot be
verified away, every stranded location is
recorded and named — including both the
cleanup name and the destination name when a
failed rename-back and a failed claim removal
strand two entries at once, and including a
restore claim stranded by a staged-identity
mismatch restore, which is named by its path
within the restored tree — so a placeholder is
never left behind unreported. A nonempty
foreign directory that replaces such a claim
is named the same way, root and children
alike, by tree-relative path in both the
normal report and the post-teardown
diagnostic, never by a quarantine path the
caller's restore rename would leave stale. Every
raised diagnostic follows the same rule —
including the staged-unlink failure error,
whose stranded claims are named by
tree-relative path within the restored tree —
and a recorded root above the tree still has
its in-tree descendants named relatively. The same
identity-verified cleanup governs the
quarantine claim directory: a failed
quarantine rename whose claim cannot be
removed names the candidate and its claim
location in the failure instead of leaving the
claim behind unnamed. Staged identity checks type-check before
opening and open nonblocking, so a non-regular
entry substituted for a verified file (a FIFO, for
example) takes the mismatch restore path instead
of hanging cleanup on a blocking open. The copy itself fails closed when a fill
or the post-copy sweep observes such a replacement,
so a foreign file renamed over a placeholder is
neither overwritten by the copy nor deleted by the
abort. A
destination entry that already exists at its creation
moment is foreign: a foreign directory — including one
added after the emptiness check at a path the source
also uses — is copied into but never recorded, so abort
cleanup preserves it even when it holds only
attempt-created files at cleanup time; a foreign file at
a source entry's path fails the copy closed instead of
being overwritten. A partial copy's entries may therefore
be discarded, while foreign entries are preserved in
place and reported whenever they were added, including
an entry added to an adopted shell (below) after the
emptiness check; a created directory that still holds
foreign entries is preserved with them. Ownership is
identity-bound: the attempt records the created
directory's identity (its device and inode) at creation,
writes the owner marker through the held directory
descriptor (the descriptor is closed on every exit path,
including early backup failures), and treats the
destination as its own only while the path still names
the recorded identity and the marker token matches — a
destination substituted after the identity is recorded
names a different inode and is preserved even though it
could receive the attempt's token, and emptiness is
verified through the held descriptor immediately before
the marker write, so a destination carrying foreign
content at that point is never adopted. (A content-free
empty shell swapped inside the single
creation-to-identity-record window is indistinguishable
from the attempt's own empty destination; entry-scoped
deletion makes that bound safe, because a foreign entry
added to such a shell afterwards is preserved and
reported, never deleted with the attempt's entries.)
Removal re-verifies the identity immediately before
deleting and removes through a rename quarantine: the
move to the attempt-unique trash name is an atomic
no-replace rename (`renameat2` with
`RENAME_NOREPLACE`, or an exclusively claimed name where
renameat2 is unavailable — including when capability
detection itself fails, as when the loader or the
syscall symbol cannot be resolved), so a pre-existing quarantine
directory — including one a concurrent creator lands at
the candidate name at any moment before the rename — is
never overwritten; a taken candidate moves nothing and
another name is chosen, or the discard fails closed
without renaming. The quarantined tree's identity is
verified again, and its attempt-created entries are
deleted only on a match; on a mismatch the tree is
renamed back and preserved, and a deletion failure
likewise restores the canonical path before the failure
is reported. The restore rename is atomic no-replace
the same way. A failed restore surfaces its own error
naming the tree's actual location (the tree remains at
its quarantine name), and an occupied canonical path —
including one taken after any absence observation —
blocks the restore the same way rather than overwriting
another writer's tree. When a restore succeeds —
including a retry after a transient restore failure —
the failure that prompted it is reported against the
restored tree: the diagnostic names the canonical path
the tree was restored to, never the quarantine name
the pending error was raised under, and no link of
its exception chain resurrects the stale location.
The quarantine path is recognized structurally — by
the error's filename and argument paths, in every
link of its exception chain, however long, and in
its exception notes — as well as in its
rendered text, raw or escaped (repr, bytes, ascii,
or json spellings, uppercase hex included, and
escape spellings of the slash or of segment
characters in any case or mixture, which decode
before the component check), so a
canonical path containing a backslash is rewritten
the same way and the correction itself never fails
on the path's
spelling; path boundaries follow a terminator
whitelist, so sentence punctuation after the path
still corrects while a sibling suffix never does,
and dotdot re-entry spellings normalize to the
restored file they denote, as do dot, dotdot, and
doubled-slash segments anywhere inside the path
prefix. Notes naming the quarantine tree are
rewritten to the restored tree and preserved on
the corrected error, notes from every chain link
included, and a chain correction keeps the outer
staging location it reports beside the link's
restored report. Lexical excursions inside a
spelling are verified against the real prefix
before any rewrite, so an excursion that pops a
prefix segment denotes a different path and never
rewrites; quoted and relative spellings normalize
the same way, spaces and multi-level excursions
included. A path match starts at a true left
boundary and normalizes the whole spelling —
leading excursions and space-bearing segments
included — so an unrelated longer path never
rewrites while an unquoted alias denoting the
tree always does. Space runs and multi-chunk
space-bearing segments normalize as part of the
whole spelling, and a prefix split that does not
denote the tree retries shorter valid prefixes,
so a child repeating a prefix segment still
reports at its restored counterpart. A segment
chunk bearing an escaped slash joins the whole
spelling the same way, the decoded reading
governs the structural verdict, and a decoded
reading that enters the tree and escapes it
vetoes every raw reading, so an escaped
traversal after a space propagates as the
original failure instead of rewriting as its
first segment. Quoted content is judged at the
level it denotes — decoded, rewritten, and
re-encoded — and a quoted span so adjudicated,
rewritten or not, is
not re-judged at the raw level, so a
representation's doubled
backslashes denote the message spelling they
encode and a literal rewritten to a restored
root that itself contains the tree's spelling
survives the remaining passes intact. A
whole-spelling quoted form stands only when
the content it denotes adjudicates clean at
that level: a denoted spelling whose own
decoded reading escapes the tree vetoes the
shallow reading, so a whole-path
representation of an escaped traversal
propagates as the original failure, and the
structured restore probe applies the same
decoded veto. At the denoted level a
whole-spelling literal is adjudicated as that
path, never re-tokenized as prose. A chunk
beginning with an escaped slash is a separate
path start the same way a raw slash is, so
quoted prose carrying an escaped absolute
path rewrites at the denoted level instead of
being read as one space-bearing spelling; a
whole spelling must begin as a path, and one
denoting the quarantine tree takes its
restored counterpart at that level while one
denoting the restored tree stays protected. The
whole-spelling verdict is taken on the decoded
readings, so an escaped spelling of the
restored tree is recognized as that tree
before any space scan can split it at the
escaped slash, and stands protected exactly
as its raw spelling does. The segment tail
separates at an escaped-slash chunk the same
way, so a space-bearing root rewrites its
prefix and leaves the separate spelling
alone, matching the raw-slash analogue.
Separation is classified before the quoted
fast path is accepted — the whole-spelling
verdict on the denoted content decides
first — so a quoted span carrying a
separate path after a space is handled by
the separating passes and the unrelated
spelling is never normalized into the
child. The root prefix is checked on the
decoded readings before any whitespace
rejection, so a restored root whose own
spelling bears a newline or tab stands
protected as the restored tree it denotes.
A snapshot of a sequence subclass retains
the members it pulled, so a one-shot
source the snapshot spent still scans,
collects, and discovers from the retained
members instead of reading as empty.
Retained evidence is monotonic per
iterator: a second wrapper over an
iterator an earlier snapshot spent reuses
the retained members rather than
overwriting them with an empty drain, a
retained prefix the snapshot marked
incomplete makes discovery inconclusive
so the location stays exposed at its
restored counterpart, and member passes
count only passes actually consumed —
the identity probe's iterator is the
first pass's iterator, never a discarded
extra iteration. Collection consults the
retained evidence keyed by the iterator
it obtains, so a nested one-shot wrapper
the scan already drained rebuilds from
its retained members, and the audit's
expected leaves derive from the
pre-rebuild scan, never from the rebuilt
value alone. Both of the probe's
iterators queue as passes in order, so a
reference appearing only on the second
iteration still triggers. Discovery
that raises — acquiring its iterator or
traversing it — is inconclusive, so the
shared location stays exposed at its
restored counterpart. A retained pass is pass
evidence, not the whole collection: the
remaining queued passes still
collect and merge, so an alternating
wrapper rebuilds with every pass's
members, and a live pass retains its
members under its iterator's identity
for the rebuild that follows the scan.
The audit's expected path key takes the
same Path conversion the
rebuild applies, so a stable spelling
Path normalizes satisfies its own
expectation. Discovery probes an exact container once
per identity and charges retained
members to one aggregate
budget; exhausting it is inconclusive,
so locations stay exposed at their
restored counterparts. Identities
discovery records stay pinned for the
discovery, so a generated member freed
after its probe cannot lend its id to
a later allocation, and a cached probe
result stands only for the very object
it probed. Traversal identities stay
pinned the same way — streamed members,
inspected containers and exceptions,
and walked chain links pin their
objects under one aggregate pin cap
with identity-checked dedupe, so a
member or link freed after its
inspection cannot lend its id to a
fresh allocation the traversal would
skip as already seen; exhausting the
pin cap is inconclusive. Location
scans pin their containers the same
way, and a dict pair is captured
once, so a minting pair cannot hide
a reference behind a second access.
Pinning delays __del__, so pins and
retentions release before a clean
verdict stands: a deferred death —
or a finalized object whose __del__
resurrected it — re-runs the
inspection that released it, and
exhausting those rounds is
inconclusive. Death tracking covers
pinned generic objects as well as
__del__-bearing ones, so a cascade
death through state the traversal
never visits re-runs the inspection
too, and references the inspection
frames themselves hold release with
the pins, never at frame exit. An
object that refuses a weakref has
its held state captured instead —
slot values, container members,
and dict entries pinned and
tracked, re-captured at release —
so its death frees only pinned
values and benign slot-only
locations stand; state that cannot
be enumerated stays a possible
death. Capture silences only a
death that runs no code: a
captured object whose type bears
__del__ must also plant a death
sentinel or stand as a possible
death, since its finalizer can
churn inspected state at the
release itself. A sentinel counts
only when the instance dict's
referrers are the owner, the
current stack, and inspection
containers — a dict shared with a
keeper outlives its owner and
observes nothing. A death whose
effective __del__ is present but
non-callable still enters the
finalizer and raises into the
unraisable hook, so the correction
guards that hook for the whole
call and re-asserts it before every
retention drop; a hook replaced
during a release stands as a
possible death. Sentinels are
stripped after the verdict by
C-storage traversal and by the
plant registry, so a sentinel in a
dict held only behind a stream is
still removed, while an entry the
graph planted under a copied
sentinel key is graph state and
stays. Held state is also
snapshotted when an object is
pinned: state that gains, loses,
or hides values by release time —
a payload swapped into a holder
that outlives the release — counts
as a death and re-runs the
inspection. Enumeration reads C
descriptors only — slot member
descriptors, the installed
__dict__ getset, exception C
slots — never the attribute
protocol, and dict values read by
storage iteration rather than key
lookup, so no colliding key's
comparison runs during
enumeration — and collection is
suspended while held state is
re-verified, so re-inspection
itself cannot churn the state it
verifies; a shadowed __dict__
stays a possible death. Release,
when a death could run code,
collects and re-verifies held
state until a collection frees
nothing, so a cycle freed by
the release collection cannot
land a second cycle's mutation
past the verdict. A chain or
notes channel shadowed by a
type-level descriptor, or
served through a __getattr__ or
__getattribute__ override on
the exception class, counts as
naming: benign reads prove
nothing about the next consumer
read, and the C-slot links are
followed directly so a stand-in
cannot hide the real link. A streamed
source whose iterator raises —
acquiring it or traversing it — is
inconclusive too, never exhausted:
partial consumption counts as naming
while members already pulled are
still inspected. Tail
and excursion matching consume atomic
escape units, so a long backslash run
matches in linear time.
Surrogate-pair escapes combine
into the astral character they denote, and a
bytes spelling decodes as bytes so a restored
child keeps its real name; the rewritten bytes
spelling stays a valid literal under the quote
its encoding chooses, and a quoted spelling
rewritten inside longer text escapes the
restored root's quote and any character a
literal must escape — a newline or control
in the restored root takes the fresh repr's
escapes — the same way. The representation is an exposure
like the rendering, formatting is an exposure
too, and malformed notes never trigger
a correction on their own; notes keep their
exact sequence, order and multiplicity included,
stable reads round-trip without gaining copies,
repeated reads merge by the largest
multiplicity any single read reported — passes
merge by multiplicity, so a later pass
reporting two copies carries two notes — and
every rendering of a note is checked. A notes
source endlessly yielding fresh equal values
is bounded by pulls, not by distinct members,
and the snapshot of a sequence subclass is
bounded the same way, so collection always
returns. A
shared location leaf keeps a
single snapshot at every reference across the
trigger, the scan, and the rewrite, a location
shared with the error's arguments stays exposed
in both at its restored counterpart at any
argument position — discovery streams the
arguments over the same span the trigger
streams, and discovery that exhausts its
pull budget is inconclusive, so the location
stays exposed at its restored counterpart
rather than vanishing on a partial scan — a cyclic
location keeps its sibling
paths, an endless location iterator or dict-items
source is read only within a pull bound —
repeating members included — generated
members are charged once with partial chunks
inspected, location rebuilding is linear, and
budget exhaustion is inconclusive — it counts
toward correction, never as proof that no
quarantine reference exists. A failure that names
only a sibling staging location, which the restore
does not rename, propagates as the original exception with
its traceback and cause intact. The correction is
hardened against hostile error shapes: every
exposure is read repeatedly until stable before
correction is decided, so an alternating argument,
filename, rendering, note, or container iteration
cannot pass on one clean read; dispatch is by
exact type and every rendering of a text value is
checked, so an object lying about its class or a
string rendering the quarantine path over clean
stored content cannot hide; partially readable
containers keep the members read before a failure;
a buffer-protocol filename is recognized like a
bytes one; and a chain attribute whose reads raise
is followed conservatively instead of hiding the
context. An exception
subclass whose constructor raises an interrupt for
the corrected message falls back to a plain error
instead of replacing the cleanup failure, cyclic or
deeply nested exception arguments cannot trigger a
correction naming no quarantine reference, a bytes
filename is recognized the same way as a text one, and
placeholder locations naming the quarantine tree
are reported at their restored counterparts, at
any nesting depth and through shared, cyclic, and
iterable containers. The
corrected error is audited after construction —
its rendering, filename, arguments, error parts,
notes, chain, and locations are read repeatedly
and must name the restored tree
and no quarantine form, or a plain error reports
the restore instead. A corrected candidate whose
type overrides an audited exposure, or whose
instance state — slot state included, discovered
from the slot descriptors class creation
installed and read through each descriptor,
never by name, so a subclass attribute cannot
mask a base slot — names the
quarantine tree under a novel attribute, is
rejected for a plain error and its traceback is
cleared, so no planted attribute or frame
resurrects the stale path; a constructor result
that is not an exception is rejected the same
way. Location rebuilding is linear at any depth,
and a rewritten location key colliding with
another key fails closed rather than losing an
entry. A
backup substituted during abort cleanup itself is
therefore preserved, never deleted by pathname on an
earlier token read. A crash during quarantine removal
can leave the attempt-unique trash tree beside the
canonical path; it is never bound as a backup and the
session remains uncompleted.

## 4. Opaque session IDs and artifact naming

- Every session gets an opaque ID of the form `opg-pilot-<32 lowercase
  hex characters>` (128 bits from the operating system's random source),
  generated locally at session creation.
- Artifact names, directory names, export file names, and ledger entries
  use only the opaque ID and fixed vocabulary from §5. **No names,
  voices, location, account identifiers, email addresses, or free-text
  participant labels may appear in artifact names or export fields.**
- Arm labels in pilot derived exports come only from the fixed neutral
  vocabulary **`baseline-a`** and **`candidate-b`**. The production plan
  validator's label pattern (`[A-Za-z0-9][A-Za-z0-9_.-]{0,47}`) is not
  sufficient on its own: it accepts participant-like labels such as
  `Fake-Participant-Name`, which then appear verbatim in `plan.json` and
  `comparison-summary.json`. The pilot gate therefore rejects every
  label outside the fixed vocabulary before any export is built, and
  participant-supplied text is never used as a label. Adding vocabulary
  requires amending this document and the executable specification
  before the session, never during it.
- The mapping from opaque ID to any real-world identity, if the operator
  keeps one at all, lives only in the operator-private consent record,
  never in session directories or exports.

## 5. Derived export allowlist (release gate)

A derived export may be created **only** when all of the following hold:
the session completed a trial; neither seat has revoked (§7); both
seats gave Consent A; both seats gave Consent B for the exact named
sharing scope being requested; arm labels pass the fixed neutral
vocabulary gate (§4); the derived retention deadline (§7) has not
passed; and the export is built by allowlist projection through the
production handoff builder, never by copying session files and
scrubbing names afterwards. Consent and label checks are one gate in
front of the production builder: a build that fails either check never
reaches the builder and produces no artifact. The gate refuses, with
distinct reasons, an incomplete session, a revocation, missing
participation consent, a missing scope, missing share consent from
either seat, a scope mismatch, a label outside the neutral vocabulary,
and a passed derived deadline.

**Each built artifact is bound to its approved scope.** Release
requires an existing, unexpired artifact (a stale inventory pointer to
a deleted artifact refuses) whose bound scope equals the requested
scope. After both seats re-consent to a new scope, releasing an
artifact built for the old scope refuses as an artifact scope
mismatch; the export must be rebuilt under the new scope (replacing
and rebinding the artifact) before release is allowed.

**The handoff is bound to the consented recording and the checked
labels.** The production handoff is built from the consented session's
own capture sources (trace, ticket, receipt, termination) — never
from a second capture taken at build time — and from the exact labels
that passed the vocabulary gate. The builder receives the validated
sources and labels as its only inputs and takes no independent label
parameters, so checked labels and built labels cannot diverge. Before
anything is published, the staged handoff must verify as a complete
production handoff whose plan labels equal the validated labels and
whose `trace_sha256` equals the consented recording's trace digest; a
handoff built from any other recording, or with any other labels,
refuses and publishes nothing. Because the build consumes the raw
sources, a derived export must be built while the raw recording is
still retained; after the raw deadline (§7) a fresh build refuses
rather than substituting another capture.

**Builds are staged, verified, and published atomically.** A build
writes only to an inventoried staging area (plus an inventoried
scratch area for case/arm intermediates) inside the session inventory;
it never copies a finished handoff in from an uninventoried scratch
tree. The pilot release path accepts exactly one artifact shape: the
staged output must be a flat set of regular files containing exactly
the four production handoff files below, pass production verification
(`verify_captured_policy_handoff`), carry the validated labels, and
bind to the consented recording. There is no generic-export fallback:
a nonempty directory without `captured-policy-handoff.json`, the other
three filenames with placeholder contents, or any synthetic placeholder
export refuses before publish, and release applies the same four-file
production verification again. Production temporary directories are
part of the inventory, not an exception: the build wrapper routes
every temporary-directory entry point on the exercised production
path (`tempfile.TemporaryDirectory`, `mkdtemp`, `NamedTemporaryFile`,
and the `TemporaryDirectory` names production modules imported
directly) into the inventoried scratch area by passing an explicit
`dir=` for the whole production build, so the raw
trace/receipt/termination copies that production case verification
makes in a `TemporaryDirectory` — and the publisher's staging
directory — land in inventoried scratch. A process kill mid-build
therefore leaves inventoried scratch that withdrawal and expiry sweep,
never a system-temp orphan outside the inventory. The routing never
mutates the process-global `tempfile.tempdir` or `TMPDIR`: the
routing target is thread-scoped, so a build thread routes only its
own calls, concurrent builds route to their own scratch, and an
unrelated thread observes only the system defaults — it can never
read another session's scratch through `tempfile` or `TMPDIR`.
Routing is fork-safe: an at-fork handler resets the routing target,
the install lock, and the wrapper refcount in every child, so a
child forked inside a routing section starts from system-default
routing (never the parent's scratch), and a child forked while
another thread holds the install lock never blocks on a lock owned
by a thread that does not exist in the child. The handler also
clears the inherited section nesting (each section carries a token
and fork generation), so exiting an inherited section in the child
is a no-op that never restores the parent's scratch target, while
the child's own sections route normally. The handler also clears
the revocation commit guard: a child forked while the parent is
inside a marker commit section does not inherit the guard, so its
first fresh marker write is never refused as reentrant. The same handler resets
every live fixture's consent-lock state (depth and lock reset, and
the inherited flock duplicate closed in the child), so a child
forked inside the consent flock must acquire its own flock before
persisting and never persists lock-free at inherited depth;
exiting an inherited lock section in the child neither persists
nor releases the parent's hold. Closing the child's duplicate is
the correct fork semantics: a flock rides the open file
description shared across fork, so closing the duplicate
preserves a live parent's hold (the child blocks until the parent
releases) while ensuring the child cannot keep the lock alive —
and block on its own acquisition — after the parent dies holding
it. An explicit unlock through the duplicate is never used, since
unlocking the shared description would release the parent's hold.
The same close-the-duplicate reset applies to the build lock.
Registration covers the acquisition window itself: every lock fd
is registered in an in-flight registry immediately after it is
opened — before `flock` and before the inode checks — on both
acquisition paths (build and consent) and in the best-effort
preload, and registration transfers to the build registry or the
fixture's consent fd only after acquisition succeeds. The
open-to-register window itself is closed by a pending-open
record taken before the open: each lock path whose open is in
flight is recorded with the inode it names, and the child's
fork reset sweeps its fd table and closes every fd referencing
a pending lock inode, so a fork after the kernel opens the fd
but before Python registers it inherits a duplicate the reset
still closes. The sweep closes matching descriptors at every
number, including descriptors 0-2 and descriptors at 1024 and
above (without `/proc/self/fd`, the fallback probes every number
below the `RLIMIT_NOFILE` hard limit): with stdin closed the lock
open returns fd 0, and skipping the standard descriptors
would strand the lock exactly like an untracked duplicate
(only fds referencing a pending lock inode are closed, so a
genuine stdin, stdout, or stderr is never touched). A fork anywhere inside that window therefore
inherits a tracked duplicate, which the child's reset closes;
no untracked locked duplicate can strand the lock after the
parent dies and block the child's own acquisition. Fork safety does not depend on hook ordering: every entry
point (temp routing, build lock, consent lock, state load) checks
the pid first and self-resets if the process forked since state
was initialized — a lazy pid-check reset at entry, in addition to
the at-fork handler — so an earlier-registered child hook that
enters routing or a lock before this module's handler runs still
observes system-default routing and fresh locks, and build-lock
entry never reaches an inherited registry mutex before the pid
check. Raw
copies occur only inside the serialized build (build lock held, §5
lock ordering below); routing covers the in-process production
calls where every raw copy on this path is made, and unrelated temp
use outside a build is out of contract and unaffected. The
paired-pack staging directory (`pack_paired_reference`, a separate
entry point from the case/handoff publisher) is exercised under the
same routing and lands in inventoried scratch as well.

Consent, binding, deletion, and clock state are disk state, not
process memory: they are persisted in the pilot tree in receipt-safe
form (opaque IDs, scopes, digests, and dates only — never recording
IDs, actor IDs, seat tokens, or local paths) and guarded by the same
cross-process file lock. Every operation re-reads that disk state
under the lock and writes it back before releasing it, so a
withdrawal in another process binds the publisher, and a fresh
fixture on the same root recovers bindings and journals from disk
alone.

Publishing is a journaled commit serialized against withdrawal.
Locking follows one global order — build lock, then consent flock,
then the temp-routing install lock (a leaf, held only while routing
wrappers install or remove) — so no lock inversion can deadlock a
build against a fixture operation. The revocation flock is a
leaf in the same order: held only during marker
decision+write, never while acquiring the consent or build
locks, and the consent/build holders never take it while
mutating state (they only re-read the marker evidence). The build lock is held for the
whole build; the consent flock is held only for the gate/prepare
phase and again for commit, and the builder runs outside the
consent flock. Withdrawal therefore preempts an in-flight build:
before taking the consent or build lock it durably records a
revocation marker.
The role is validated first (an invalid role creates no marker);
then, under a dedicated revocation flock (the state-directory
flock, never the consent flock, so the marker still lands
while a publisher holds the consent flock), a complete marker
record (session, role, day, checksum) is created and written,
the marker file is fsynced, and its directory is fsynced; only
after that directory fsync succeeds is a durability witness
written and fsynced the same way, and only after the witness
fsync succeeds is a sync receipt written to a temporary file,
fsynced, and renamed into place only after its content sync
succeeded, followed by a directory fsync for the rename inside
the same guarded commit section — so a receipt whose content
sync failed never becomes visible to any reader. Visibility
still precedes directory-sync durability, so a receipt whose
rename directory sync failed is visible but unconfirmed: the
writer re-validates it and retries the directory sync once,
never unlinks a renamed receipt (unlinking would race readers
and could undo a retry that already synced the evidence), and
fails closed leaving the receipt in place if the sync still
fails. No destructive action runs on visibility alone: the
acting reader confirms durability with its own syncs and
only a successful confirmation authorizes destruction, so
a sync failure leaves copies intact. Confirmation follows
a fixed order: verify presence, identity, and content of
the evidence; fsync the evidence files; fsync the state
directory; then re-verify presence, identity, and
content. The first verification is the presence snapshot
itself: the reader opens and holds every evidence file
present at that moment — the marker included — and
records the presence set before any content validation
runs, so a marker removed immediately after a content
validation is still held and its disappearance fails
confirmation; any presence change, appearance or
disappearance, by the final verification fails. The
final verification closes with consecutive identical
presence scans — the second in reverse order, so the
first-checked name is re-checked last — and a closing
directory listing, so a marker appearing (or a witness
disappearing) during the final scan itself, after its
own check already passed, still fails confirmation. The
closing verification re-verifies full identity, not only
presence, and each file is verified interleaved as one
unit — its entry signature, its held descriptor's
identity cross-checked against its path, then its entry
signature again as that file's last observation in the
scan — so a replacement landing inside a file's unit
changes one of its observations. The closing directory
listing binds each evidence name to the inode number
the directory reports for it. Inode zero means unknown
and never matches: a listing entry or a held identity
reporting zero fails confirmation closed, because no
verified inode stands behind the match. Identity is
then re-verified after the listing, since a buffered
listing can supply the old inode while the receipt is
replaced before enumeration finishes. The post-listing
re-verification runs three rotations, each ending with
a different file's interleaved unit, and requires all
three to agree. The whole closing
verification is bracketed by the state directory's own
identity signature (device, inode, modification and
change times), read before the first scan and again as
the literal last observation: any entry created,
removed, or renamed inside the directory during the
bracket changes the directory signature and fails
confirmation. An evidence inode replaced at any point
during closing — including after its own interleaved
unit in the last scan, while another name is being
checked, or during the listing's enumeration — therefore
changes an entry signature, a held-identity cross-check,
a listed inode number, or the directory signature and
fails confirmation, because the replacement inode was
never synced. An in-place rewrite changes a file's own
signature without changing the directory's, so the
bracket alone cannot observe it; the rotations close
that window for rewrites landing during any rotation
before a file's final unit, because a later rotation
re-reads that file and observes the changed signature.
Each file's per-file observation cutoff is its
interleaved unit in the final rotation, and that
cutoff is distinct from confirmation completion: an
in-place rewrite landing after that unit, during the
remaining units of the final rotation and the
directory bracket check that follows, can escape
detection while confirmation is still running,
because the bracket observes entry changes, not
in-place rewrites. The post-confirmation bound
stated below governs only after confirmation
succeeds; it does not cover a rewrite that lands
before confirmation has finished. The normal retry
writer in any case never truncates already-durable
evidence. Restoring the original bytes between
rotations does not by itself defeat the check: the
compared signatures include each file's change and
modification times, so a later rotation rejects the
rewrite whenever either time moved, even when the
bytes and size match again; if both writes leave all
sampled metadata equal, rotation agreement cannot
detect the rewrite. An fstat error during verification fails
confirmation closed. Evidence
paths must be regular files by lstat: a symlink at an
evidence path fails confirmation as pending, and the
comparison binds the directory entry itself through its
lstat signature — the entry's own device, inode, mode,
link count, size, and times, plus its link target where
applicable — so replacing an entry, even with a symlink
to the same inode, changes the signature and fails.
Each synced descriptor is held open across the
whole confirmation, and the reader compares each path's
stat against the held descriptor's fstat signature —
device, inode, link count, size, and modification and
change times. Holding the descriptors open means a
deleted evidence file's inode cannot be reused by a
recreated file while confirmation runs, and the signature
detects a name removed and restored inside the
directory-sync window, even by hardlink to the same
inode: the restored entry was created after the sync
covered the directory, so its durability was never
established and confirmation fails as pending. A required
evidence name absent at any stage fails confirmation;
missing evidence is never skipped. An evidence file
replaced after its fsync — even byte-identically, so
content re-validation still passes — was never itself
synced, and neither was its directory entry, so
confirmation fails as pending and authorizes nothing
until a fresh confirmation syncs the replacement inode
and its directory entry. Confirmation binds identity at
confirmation time; a replacement landing after a
successful confirmation but before the destructive act is
outside the check-then-act window and is
contract-acceptable for cooperating writers that preserve
confirmed evidence — the crash guarantee depends on that
preservation, and a later unlink or replacement can
itself become durable. The witness is itself a complete record carrying the
session, role, and day plus the SHA-256 of the exact marker
bytes it attests and a checksum over all of them; the receipt
carries the session, role, and day plus the SHA-256 of the
exact witness bytes and a checksum over all of them, so
sync success is tracked explicitly. A fsync failure at any step
fails the withdrawal closed (it raises, deletes nothing, and
must be retried) instead of proceeding as if durable. The
durability guarantee is bounded by storage honoring fsync.
Repeat withdrawal is crash-monotonic, including under
overlapping cooperating retries: the retry decision and write
serialize under the revocation flock and re-validate the
evidence state after acquiring it, before any truncation, so a
retry never truncates evidence another writer just made
durable. Each truncation and the receipt rename with its
directory sync runs in a
guarded commit section whose re-validation immediately
precedes the destructive step and which refuses reentrant
same-thread retries: a nested retry that completed before
the section is caught by its re-validation (durable evidence
is only re-synced, and a drifted evidence day restarts the
decision instead of tearing the other writer's records),
and a reentrant retry arriving inside the section fails
closed rather than completing evidence the outer writer
would tear — no truncation proceeds on a validation that
predates another completed retry. If the existing evidence
already validates as durable, the retry only re-syncs it in
place; otherwise it preserves the validated receipt's day
(or witness's, or a complete marker's) instead of stamping
a new day, and rewrites only bytes that actually differ — a
byte-identical marker, witness, or receipt is fsynced in
place, never truncated — so a crash anywhere in the retry
leaves evidence at least as strong as it found it: durable
stays durable, and pending stays pending until the witness
fsync and its renamed receipt land. Reader contract: a visible marker is not yet
durability, and a witness file's mere existence is not
durability either — the witness is read and validated. A marker
whose writer's directory fsync is pending or failed (no
validated witness and receipt) is *pending* — every gate, commit
recheck, and release refuses on it (the safe direction), but no
reader may take destructive or irreversible action on it: no
publish undo destroying copies, no deletion, no persisted
revocation, no notifications, because a storage crash can
still lose the marker entry. That pending-evidence deletion
ban governs retained and completed data — backups, completed
recordings, derived copies, and other sessions' data. The one
scoped exception is aborting an uncommitted capture (§3): when
revocation evidence lands before a trial completes, abort
cleanup may remove only the in-progress capture created by the
current start attempt — its recording tree, plus the raw
backup copy that same attempt just made when it created one —
because that capture was never consented into retention and
discarding it honors the withdrawal signal. The exception
never extends to backups of completed sessions, completed
recordings, or another session's capture. *Durable* means a validated
witness plus its sync receipt: a complete witness record whose
checksum binds the marker content it attests, with a present
marker's actual bytes hashing to the attested digest, and a
validated receipt binding the witness's actual bytes, renamed
into place only after the witness fsync and the receipt's
own content fsync succeeded — an empty, torn, or mismatched
witness or receipt is pending at most, never durable, a
complete witness whose fsync failed (no receipt) stays
pending until a retry re-syncs it, and a receipt whose content
sync failed never became visible at all. *Durable* in this
reader contract is the visibility classification gates refuse
on; destructive actions require the stronger sync-confirmed
form — the acting reader fsyncs the evidence and its directory
itself and re-validates — because a renamed receipt is visible
before its directory entry is durable, and a writer whose
rename directory sync failed leaves the receipt in place
unconfirmed rather than unlinking it. Confirmation is per
seat, including at state load: a seat's revoked flag is
derived on load only from that seat's own sync-confirmed
evidence, consulted seat by seat — one seat's confirmation
never marks another seat revoked, and a seat whose evidence
is visible but unconfirmed loads as not revoked (pending:
gates refuse on it, and no load or persist records it as a
revocation) until its own confirmation syncs succeed. A validated
witness and receipt alone (marker file deleted afterwards) are
durable, because the witness carries the full record and is
created only after the marker entry is durable, so marker
deletion cannot un-revoke the seat. Threat-model bound, stated
honestly: the public checksums detect corruption and tearing;
they are not MACs and cannot authenticate the writer.
Correctly checksummed witness and receipt records fabricated
on their own validate as durable even if the fsync sequence
never ran, and they cannot stop a malicious writer fabricating
all files consistently either. The evidence therefore proves
the writer completed the fsync sequence only against
crash/tear failures among cooperating processes;
fabrication of the witness alone (or of all files) is
excluded from the bound, which is the modeled threat. Destructive actions require a
sync-confirmed durable marker re-read under the consent flock. Withdrawal
then publishes durability under the consent flock: it
re-validates marker, witness, and receipt, allocates the revocation
sequence durably before use (the counter is persisted first, so
a crash can burn a number but never reuse a published one),
and persists the revocation and notifications to disk state
write-ahead, before deleting anything (§7.1). That flock-held
publication — not the witness write under the revocation flock — is what orders
revocation against release confirmation.
Because the marker needs no consent flock, it lands while the builder is
still running and also while a commit holds the flock; the commit
re-reads consent from disk and **rechecks consent at commit**,
and rechecks the marker at every journal phase (after
verification, after each swap-phase journal write, before and
after the binding is applied, and as the final commit-point
check after cleanup, immediately before `derived_built` is
returned), so a withdrawal arriving at any commit phase —
including during post-binding cleanup — aborts the publish
(`refused_revoked`) instead of racing the withdrawal to commit,
and no active copy survives the withdrawal retry or the backup
horizon. A durable marker undoes the publish; a pending marker
refuses with no undo and no deletion (the binding and copies
stand consistent — superseded-copy cleanup already completed
as part of the publish stands, since the publication is
consistent whether the marker later proves durable, in which
case recovery undoes it, or vanishes in a crash, in which case
the publication stands). Undo is all-or-nothing with respect to the
binding: the prior binding is restored only if both superseded
copies are restored intact; if cleanup already destroyed either
one — including exactly one — the publication is removed and
the binding cleared instead of reapplying the prior binding
over mixed copies. Release likewise re-reads consent and the
marker from disk under the flock. Its commit point is a
confirmation persist ordered against withdrawal's flock-held
durability publication by the consent flock itself, with a
monotonic sequence allocated durably before use: the counter
is persisted before the number is assigned, so a crash after
allocation burns the number and no published sequence is ever
reused. The release entry is first persisted unconfirmed with
its sequence; the copy snapshot is rechecked; and as the last
step immediately before the confirmation persist the
revocation state (marker plus validated witness and receipt, pending
counting as preemption) is re-read under the flock — a marker
or witness landing anywhere before that read voids the
release. The one remaining gap (a witness file landing
between that read and the persist) is ordered by the flock:
withdrawal publishes durability only under the flock, which
the release holds throughout, so a confirmation persist that
lands first commits strictly before durable revocation. After
the confirmation persist, release re-verifies the copy
snapshot token before reporting success: a canonical copy
swapped by a writer bypassing the advisory flock after the
last pre-confirmation snapshot voids the release (un-confirms
it and restores the prior released/recipients state) so the
swapped bytes never qualify for recipient notifications. The
void is crash-safe: only after that re-verification passes is
the entry persisted finalized, before `released` returns, and
the next load voids any confirmed-but-unfinalized entry — so a
releaser killed after detecting the swap but before the void
replacement lands still leaves an entry the next load voids,
and withdrawal records preemption rather than a
committed-release notification. A missing `finalized` field
counts as unfinalized: a legacy record persisted after
confirmation but before the finalization flag existed never
proved its re-verification passed, so it voids on load like
any confirmed-but-unfinalized entry; no legacy exception is
honored. A
non-cooperating writer is outside the advisory-lock model;
the post-confirmation check detects the swap before the
release is reported, and a swap landing between that check
and the finalize persist is post-commit tampering caught at
the next verification like any later change. A releaser killed
before confirmation leaves an unconfirmed entry that the next
load voids, and withdrawal records preemption for it rather
than release notifications. Commit-point ordering: a withdrawal whose
durability publishes before a publication or release commit
point wins and the operation refuses; a withdrawal publishing
after the commit point applies to subsequent releases and
triggers deletion and notification of the committed release's
recipients, who are notified as recipients of a release that
committed before the revocation.
The flock rides directory fds, never lock files: the consent
flock is the pilot root directory itself and the build flock is
a dedicated lock directory. External unlink-and-recreate of a
lock file therefore cannot split the lock — a second holder
queues on the same directory flock while the first holder
mutates, so canonical state is never written by two holders
concurrently and there is no check-then-act syscall gap for
lock-file replacement. Canonical replaces and renames run
relative to pinned directory fds, so path-component
replacement cannot redirect them. Holders verify the lock
directory's inode (held fd vs path) at section entry and
immediately before every state-mutating operation — state
replace, journal write and replace, artifact rename or
removal, journal unlink — failing closed if a lock directory
itself was replaced; an unlink gap at `stat` is retried rather
than raised. Honest bound: renaming or replacing the pilot
root directory itself (or recursively deleting a lock
directory) is an operator-level tree replacement outside the
modeled external action (lock-file unlink/recreate); inode
verification detects it at entry and before mutations, and
cooperating holders can never split among themselves. Pilot
operations never sweep the lock files or directories. Recipients and sharing scopes are validated
as opaque IDs before any state mutation: a recording ID, seat
token, actor ID, session ID, token-shaped or path-like value
refuses release (`refused_invalid_recipient`) and can never reach
disk state, a receipt filename, or a notification. Validation is
case-insensitive against known identifier shapes: uppercase
64-hex tokens and uppercase session IDs refuse exactly like
their lowercase forms, while a legitimate 64-character non-hex
opaque ID remains acceptable. Deletion accepts only the fixed
scopes `raw`/`derived`.
The commit writes a publish journal with explicit swap-phase
markers (`prepared`, `derived_swapped`, `backup_swapped`,
`committed`), swaps the replacement artifact and its backup copy,
records the commit, and binds scope and digests to the new bytes —
persisted to disk state — **before** any destructive cleanup of the
superseded copies. Recovery distinguishes pre-swap from post-swap by
those markers, never by byte equality: a byte-identical rebuild
rolls back exactly like a changed one, an untouched backup is never
deleted for matching the replacement digests, and only the
`committed` marker commits. Recovery also covers the no-journal
and malformed-journal cases: a kill before the first journal
replacement (both stage directories and `derived.publish.tmp`
present, no journal) and a journal that fails shape validation
(unparseable, a JSON array, an incomplete committed record) both
recover by sweeping the unjournaled leftovers under the prior
binding, never by crashing before the deletion paths. Journal
binding fields are validated before any binding is persisted or
applied — every field is type-checked before any comparison
(a list-valued label or any non-string label or digest is
malformed, never a crash that stops recovery), labels must be
the fixed neutral vocabulary, digests must cover exactly the
four handoff files with SHA-256 hex values, and the trace digest
must be SHA-256 hex — so a malformed `committed` journal (an
actor ID as a label, a local path as a digest) is quarantined
with the prior binding untouched. Shape alone is not enough: a
`committed` journal commits only if both copies (active artifact
and backup) hash from actual file content to exactly the
journal's digests, pass production verification on both copies,
and the journal's trace digest equals the session's recorded
trace digest (anchored in consent state at trial completion,
never the journal's own claim). Verification covers the same
copies the binding commits: each copy is snapshotted through
pinned fds (directory and file inodes plus digests of the bytes
read), production-verified, and re-snapshotted, and the binding
is re-verified against the snapshot immediately before and
after its persist — a copy replaced during verification of the
other copy never reaches binding persistence with mismatched
bytes, and a publisher killed between persist and
re-verification is repaired by recovery re-verifying the
committed journal. The journal records the prior binding, so
recovery undo works from disk alone. Well-formed but wrong
digests, or a trace digest differing from the session's, roll
back under the prior binding; release likewise verifies
against the session's recorded trace digest, not the recovered
binding's. Recovery and undo ordering is fixed everywhere:
restore the copies first, then restore the journal's recorded
prior binding (or the cleared binding, when undo removes the
publication) and persist it, and only then unlink the journal
— the journal unlink is the last step, because the journal is
the only on-disk record of the prior binding. The prior
binding is persisted only after the restored copies verify
against it and the session's anchored trace digest (both
copies hashing through pinned fds with production
verification); shape validity alone never suffices, and
restored copies that do not verify are removed with the
binding cleared instead of persisting a binding over
unverified bytes. Undo is replay-safe: before restoring
anything it durably marks the journal `undo_started`, and
before each copy's restore it durably marks that copy's
`undo_restoring_<copy>` journal flag, so a kill mid-restore,
after the binding persist, or at the journal unlink replays
into an undo that treats a missing superseded copy as
already restored only when that copy's restoring marker was already
durable and the canonical copy verifies — byte equality alone
never proves restoration, because cleanup destroying a
superseded copy in a byte-identical rebuild leaves the same
absence beside a replacement whose bytes coincide with the
prior digests. A stop after `undo_started` but before a copy's
restoring marker therefore clears the binding when cleanup
destroyed that copy, exactly as the first attempt would have. A binding
application killed after its persist with the copies then
mismatched is therefore repaired as copies plus prior binding
together, never copies restored under the stale persisted
binding; and a crash during durable-marker undo at the journal
unlink leaves the binding already repaired, never stale, with
the journal still present for the next recovery to finish —
and that replay preserves the restored copies and the
repaired binding, completing only the unlink.
Deeply nested journal JSON (a 10,000-level array, which exhausts
the decoder) is treated as malformed, never a crash before
cleanup. The active
artifact, backup, and binding therefore commit or recover together:
a cleanup failure after the swaps leaves the committed binding in
force with the superseded copies inventoried as leftovers, and the
next build, release, or deletion recovers by finishing the cleanup;
an interrupted uncommitted publish rolls back to the superseded
artifact under its old binding. A failed rebuild (builder error,
incomplete file set, label or trace-digest mismatch) removes
staging and scratch and leaves the prior complete artifact intact
and still bound to its scope: partial output is never releasable,
and the prior artifact remains releasable only while consent for
its bound scope currently holds. Release re-verifies completeness
against the recorded file set and digests, the backup copy's
digests, production verification, and the trace binding: a
directory with no handoff files, a missing or extra file, altered
bytes, or a missing backup refuses release.

The only exportable artifact is the private derived-only handoff already
implemented by `opg/captured_policy_handoff.py`, containing exactly
these four files and no others:

| File | Content (allowlisted fields) |
| --- | --- |
| `scenario.json` | `schema`, `backend`, `step_seconds`, `seed`, `horizon_ticks`, `road.{center_y,crossing_half_width,crossing_x,half_width}`, `initial.{car,walker}.{x,y,yaw,speed}`, `goals.{car_x,walker_y}`, `source.{kind,tick}` |
| `plan.json` | `schema`, `scenario_sha256`, `seed`, `horizon_ticks`, `role`, `fixed_opposite_policy`, `wire_schema`, `runner`, `arms.{baseline,candidate}` (neutral labels only, §4) |
| `comparison-summary.json` | `schema`, `capture.{source_tick,trace_sha256,frame_sha256,scenario_sha256}`, `plan_sha256`, `role`, `seed`, `horizon_ticks`, `fixed_opposite_policy`, `arm_file_sha256.{baseline,candidate}`, per-arm `{label,steps,abstentions,metrics}`, `candidate_minus_baseline`, `limits` (six fixed limit strings). Per-arm `metrics` is exactly: `progress.{car,walker}.{goal_reached,completion_time_s,timed_out,axis_progress_fraction}`, `dual_completion`, `approximate_overlap_episodes`, `minimum_signed_point_to_car_box_clearance_m`, `conflict_zone_center_cooccupancy_ticks`, `physics_contact` |
| `captured-policy-handoff.json` | `schema`, `files.{scenario.json,plan.json,comparison-summary.json}` (SHA-256 per file), `capture` (same four anchors), `plan_sha256`, `arm_file_sha256`, `limits` |

`tests/test_pilot_export_allowlist.py` builds the handoff and support
summary through the actual production paths from a synthetic strict-room
trial, enumerates every leaf field path **and JSON type** of the emitted
files (including empty containers), and asserts the sets match exactly;
any new field or type change in the real handoff code fails the test
until this allowlist is deliberately updated and re-reviewed. Field
paths are compared **structurally** (tuples of key segments), never as
flattened dotted strings: a literal key such as `"source.tick"` is a
different path from the nested `source → tick` and fails the allowlist
even when its value matches. Values are constrained as well as keys:
labels must be the fixed neutral vocabulary (§4), digests must be
SHA-256 hex, counts must be integers, and one shared
seeded-identifier set (seeded fakes, real actor IDs, seat tokens,
recording ID) is scanned against emitted filenames and bytes for the
handoff, the support summary (including its stdout bytes), and every
emitted deletion receipt alike.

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
vocabulary. The executable specification checks the actual
`preview_support` result for a synthetic session whose recording
directory also holds seeded private artifacts, and scans the JSON the
support command emits on stdout against the same seeded-identifier
set. A support summary may be shared for troubleshooting only with
Consent B from both seats for that scope; the whole session directory
must never be copied for support.

Even allowlisted derived data can be sensitive: a derived starting pose
and timing describe one recorded moment. Derived exports stay private
unless Consent B names a public scope, and reports must carry the
handoff's limit statements (one kinematic start; not human-response or
road-safety evidence; controller identity is declared labels, not
authentication).

## 6. Seat invites are secrets, not consent

Seat-invite files (`opg/seat_invites.py`, `opg/seat_file.py`) hold
single-use 64-hex admission tokens in owner-private files. Rules:

- Invite tokens never appear in exports, logs, support summaries, or
  consent records. The loader returns only the requested role's token
  and discloses nothing else.
- **Launcher placement is part of the procedure, not an exception.**
  The paired launcher with `--require-invite` creates the sidecar
  `.seat-invites.json` (mode `0600`) inside the recording directory
  (mode `0700`) for the duration of the session and removes it during
  cleanup. The operator must verify the sidecar is absent after every
  session before the recording directory is copied, backed up, or
  inspected for support; a sidecar that remains is a secret-handling
  incident: remove it locally, do not share it, and record the incident
  by opaque ID. Session directories must never be shared while a
  sidecar is present.
- **File modes are verified, not assumed.** The raw server opens the
  trace with the process umask. The paired launcher creates its output
  directory `0700`, but the operator must run human sessions with
  `umask 077` (or an equivalent control) and verify before any copy or
  backup that session directories are `0700` and trace, receipt,
  termination, ticket, and invite files are `0600`. A mode failure
  stops the session setup until corrected.
- Accepting an invite is admission, not consent. Consent A (§3) is
  obtained from both seats and recorded separately before the trial
  starts; Consent B is recorded separately whenever it is asked (§3).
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
| Raw session data (trace, ticket, receipt, termination, case sources and case directory) | Delete no later than **30 days** after the session date (`RAW_TTL_DAYS = 30`), or immediately on withdrawal, whichever is earlier. Raw expiry deletes raw copies only; it does not by itself delete a Consent B derived export |
| Operator-held derived export (private handoff, Consent B = yes from both seats) | Retained only for the named sharing scope and no later than **180 days** after the session date (`DERIVED_TTL_DAYS = 180`), or immediately on withdrawal, whichever is earlier. **After the derived deadline, derived builds and releases refuse**; release additionally requires an existing unexpired artifact bound to the requested scope (§5), never a stale inventory pointer. If Consent B = no, no shareable export is created; any locally built handoff is treated as raw data and deleted on the raw deadline |
| Recipient-held derived copies (after release) | Governed by the named scope agreement with each recipient. Operator deletion cannot recall them (§7.1); the operator records **every release's** recipients by neutral recipient ID together with that release's scope, and notifies all of them on revocation |
| Consent record | Retained while any session data exists, plus until the backup horizon passes; then reduced to the deletion receipt (§7.2) |
| Backups / snapshots / synced copies | Every inventoried backup copy expires no later than **35 days** after its scope's deletion date (`BACKUP_HORIZON_DAYS = 35`). The horizon is fixed by the first deletion of that scope; repeating a deletion or withdrawal never moves it. A deletion is not "complete" until this horizon passes and absence is verified |
| Support summaries already shared | Treated as released derived data (§7.1); the operator records what was shared, with whom, and when, by opaque ID |

### 7.1 Withdrawal and revocation

- **Before release:** either participant may withdraw at any time via
  the contact channel (§2). Withdrawal by one seat revokes the session
  for all shared derived data, because the derived export describes both
  seats. The operator marks that seat **revoked** in the consent record
  (opaque ID, timestamp), the export gate (§5) refuses the session, and
  raw + derived operator-held copies are deleted under §7.2.
  Withdrawal needs no reason. The revocation marker is recorded
  write-ahead — role validated, complete marker record created
  and written, file fsynced, directory fsynced, then the
  durability witness (a complete record binding the exact
  marker bytes by digest and checksum) written and fsynced the
  same way, then the sync receipt (a complete record binding
  the exact witness bytes by digest and checksum) written to
  a temporary file, fsynced, and renamed into place only
  after its content sync succeeded, followed by a directory
  fsync for the rename (durable only after the marker's
  directory fsync succeeds, the witness validates, and the
  synced receipt is in place; a fsync failure at any step —
  including the receipt's content sync, whose unsynced bytes
  never become visible, and the rename's directory sync, which
  leaves the renamed receipt in place unconfirmed and is never
  unlinked by the writer — fails the withdrawal closed for
  retry, destructive readers confirm durability with their own
  syncs before acting, and the
  guarantee is bounded by storage honoring fsync and by the
  crash/tear, cooperating-process threat model in §5) —
  before the consent
  state replacement and before any file is deleted, so
  a crash before the state temp write, after it but before
  replacement, or after replacement all leave the durable
  marker, and every later gate, build commit, and release
  re-reads it: a withdrawal that began never leaves releasable
  consent behind, even if its deletions were interrupted.
  Withdrawal then publishes durability under the consent flock
  (re-validated marker, witness, and receipt, sequence allocated durably
  before use, revocation persisted), which orders it against
  release confirmation (§5). A marker still pending durability
  — including an empty, torn, or mismatched witness or receipt — refuses
  releases and publishes but triggers no deletion or persisted
  revocation until a validated witness and receipt land (§5 reader
  contract). Withdrawal preempts an in-flight build the same
  way (§5).
- **After release:** revocation stops all future distribution and
  triggers deletion of operator-held copies under §7.2. Copies already
  shared with named recipients cannot be recalled by the operator; the
  operator notifies every recipient of **every** committed
  (confirmed and finalized, §5) release the
  session ever made (a second release under a new scope never erases
  the first release's recipients) and records each notification
  (recipient ID, date, that release's scope) in the deletion receipt.
  A release preempted before its confirmation commit point (§5)
  — a pending or durable marker at its final revocation re-read,
  a copy swap caught by its post-confirmation verification, or
  a releaser killed before finalization —
  never reached recipients: it is voided and recorded as a
  preemption notice, not a release notification. A release that
  confirmed and finalized before withdrawal's flock-held
  durability publication stands and its recipients are notified
  as recipients of a committed release. This
  limit is stated to the participant before Consent B is asked. No
  stronger promise is made.
- Revocation state is checked at export time, at sharing time, and
  before any report is generated. A revoked session contributes no data
  to any later analysis or report.

### 7.2 Deletion procedure and confirmation

For a deletion (deadline, withdrawal, or operator decision), the
storage owner:

1. Inventories every location for the opaque ID, separately for the
   raw and derived scopes: session/recording directory, case directory,
   handoff directory, build staging and scratch areas (§5),
   support-summary copies, temporary copies, and the backup/snapshot
   copies of each scope. Staging and scratch copies are derived-scope
   copies: deletion removes them, and no deletion status may report
   expiry while one survives.
2. Deletes the scope in question from active storage, then verifies
   absence by scanning the inventoried active locations for the
   scope's artifact names. The deletion record and its backup
   horizon (deletion date + 35 days) are persisted write-ahead,
   before any file is removed, so a crash mid-deletion cannot lose
   the horizon; the first deletion of a scope fixes its horizon and
   retries return the same horizon, never extending it. A retry
   never returns early: it re-sweeps the scope at its canonical
   derived, backup, scratch, and journal paths — never only at
   inventory pointers, which are empty before the first binding —
   removing any copy that reappeared after the first deletion (a
   late publish, a staging or publish-journal leftover, a restored
   file), and horizon expiry re-sweeps the canonical paths as well,
   so no derived copy survives a withdrawal retry or the horizon.
   Derived expiry and status treat scratch presence alone as
   retained data: an interrupted first build leaving only
   `derived.scratch` (with a raw verification copy) expires at the
   derived deadline, and a scratch replanted after withdrawal
   reports `retained`, never `active_deleted`. Recovery sweeps
   stage directories and `derived.publish.tmp` even when no journal
   exists, and a malformed journal is quarantined by sweeping, never
   a crash before deletion. Deletion handles files and directories
   alike (a leftover journal file cannot abort it), and
   `active_deleted` is reported only when the canonical active
   paths are actually gone. Deletion is serialized with publication
   under the build lock and consent flock (§5): withdrawal during a
   build aborts that build's commit.
3. Records a deletion receipt containing only: opaque session ID, scope
   deleted (raw / derived / raw+derived), deletion date, backup horizon
   date, verification method, status, whether released copies exist
   that cannot be recalled, and any recipient notifications. The
   identifier scan is tied to **every receipt emission**, not to a
   directory layout: the exact bytes recorded at each emission, every
   emitted receipt file, every other file in the pilot tree outside
   the raw recording and its raw backup (so a sibling receipt placed
   outside the receipts directory is scanned too), and the
   notification-bearing receipt objects themselves are all scanned —
   filename and bytes — for seeded identifiers. Placement never
   exempts a receipt from the scan.
4. Reports status honestly in three states: `active_deleted` (active
   copies verified absent at deletion; inventoried backup copies still
   exist), `backup_pending` (a later status check confirms active
   copies remain absent while backup copies await the horizon date),
   and `fully_expired` (**the applicable backup horizon has been
   reached**, backup copies removed, and absence verified in every
   inventoried location). "Deleted" without a state is not a
   confirmation, and `fully_expired` must never be reported from the
   calendar alone without the absence check — nor from absence alone
   before the horizon: a session deleted with an empty backup
   inventory still reports `active_deleted`/`backup_pending` until its
   horizon date arrives.
5. On request, confirms the status and horizon date to the participant
   through the contact channel.

Deletion of files is ordinary filesystem deletion on the operator
workstation; these rules do not claim forensic erasure of storage
media. Operators with stricter organizational requirements apply those
in addition, and say so in the pre-join disclosure (§2).

## 8. Dry-run scenarios (synthetic verification)

`tests/test_pilot_export_allowlist.py` dry-runs these scenarios with
synthetic fixtures and a fake clock. Trial scenarios run a real short
synthetic strict-room trial (two seats, two ticks) through the
production room machinery. No human data is involved.

1. **One-seat decline.** Consent A from one seat only: no trial starts,
   no session directory is created, no export is possible. A start is
   likewise refused for a revoked session ID and for an ID whose trial
   already started; the trial runner is never invoked in any refusal.
2. **Opt-in without export.** Consent A from both seats, Consent B from
   neither: the synthetic trial completes and local recording exists,
   and the export gate refuses to build or release a shareable export.
   This is the "complete a trial without agreeing to public data" path.
3. **Consent B after the trial.** Consent B from both seats for a named
   scope, recorded after completion, allows building and releasing the
   derived export for exactly that scope, through the one
   consent-and-label gate into the real production handoff: consent
   refusal and a non-vocabulary label each stop the build before any
   handoff exists, and the approved build's files verify against the
   §5 allowlist. The approved handoff is built from the consented
   recording itself (its `trace_sha256` equals the consented trial's
   trace digest), and two divergent builds refuse before publishing:
   a builder using a non-vocabulary label despite the validated
   context, and a builder capturing a second trial and building from
   that recording instead. Release is exercised directly: an explicit
   one-seat refusal refuses; one seat re-consenting to a new scope
   refuses; both seats re-consenting to the new scope still refuse
   while the artifact is bound to the old scope; rebuilding under the
   new scope allows release. A missing scope refuses throughout. A
   build attempted after the raw deadline refuses because the
   consented sources are gone.
4. **Withdrawal before release.** Either seat withdraws: the session is
   revoked, the export gate refuses, raw + derived active copies are
   deleted with status `active_deleted`, a later check reports
   `backup_pending`, a repeated withdrawal keeps the original horizon,
   and at the horizon the status becomes `fully_expired` with backup
   copies verified absent. A withdrawal with an empty inventory (no
   trial ever ran) reports `active_deleted` on day 0 and reaches
   `fully_expired` only when the horizon arrives.
5. **Scoped TTL deletion.** At day 30 the raw scope is deleted while a
   Consent B derived export remains for its named scope; at day 180
   (`DERIVED_TTL_DAYS = 180`) the operator-held derived copy is
   deleted. After the derived deadline, fresh derived builds and
   releases refuse, and release refuses a stale inventory pointer
   whose artifact no longer exists.
6. **Withdrawal after release.** Operator-held raw + derived copies are
   deleted, the receipt records that released copies cannot be
   recalled, and a notification is recorded for every named recipient
   of every release — including after two releases under different
   scopes to different recipients. Withdrawal through the real
   production build path reaches `fully_expired` at the horizon with
   no handoff copy surviving in the session or backup inventory,
   staging and scratch included.
7. **Failed rebuild and incomplete artifacts.** A rebuild that fails
   partway leaves the prior complete artifact byte-identical and
   still bound to its scope, with staging and scratch removed;
   release under the new scope refuses as a scope mismatch, and
   release under the prior scope succeeds only after both seats
   re-consent to it. Release refuses a derived directory containing
   no handoff files (for example only an empty subdirectory), a
   directory missing a handoff file, and a directory whose file
   bytes were altered after publishing. Placeholder artifacts refuse
   at build time: the three non-manifest handoff filenames with
   placeholder contents, all four filenames with empty-object
   contents, and a synthetic placeholder export each fail the exact
   four-file production verification and publish nothing.
8. **Publication/withdrawal interleavings and inventoried scratch.**
   An injected cleanup failure on the superseded artifact after the
   publish swaps leaves the replacement bytes bound to the new scope
   (the journaled commit lands first); release under the new scope
   succeeds and recovers the cleanup, removing the leftover and the
   journal. A withdrawal issued while the builder runs aborts the
   publish at the commit-time consent recheck: no active copy
   survives the withdrawal retry or the backup horizon, and a copy
   planted after the first deletion is removed by the retry with the
   horizon unmoved. During a real production build, every temporary
   directory the production code creates is recorded and lands inside
   the inventoried scratch area (never system temp), and a simulated
   kill leftover holding raw trace bytes in that temp area is swept
   by withdrawal before `fully_expired`.
9. **Concurrency, crash recovery, and canonical sweeps.** Temp
   routing is explicit-dir and thread-scoped: concurrent sections
   land their temp directories in their own scratch while an
   unrelated thread keeps the system defaults (`tempfile.tempdir`
   and `TMPDIR` are never mutated), a routing section that calls
   back into the fixture during a build cannot deadlock against the
   build/consent lock order, and during a real production build an
   unrelated thread's temp directory stays outside the session
   scratch; two fixtures building concurrently on one root keep
   every production temp directory in its own session's scratch,
   and the paired-pack staging directory lands in inventoried
   scratch too. Routing is fork-safe: a child forked inside a
   routing section gets system-default routing (not the parent's
   scratch) while its own section still routes to its own scratch,
   exiting inherited nested sections in the child never restores
   the parent's scratch, a child forked while another thread holds
   the install lock completes its first routing section without
   hanging, and a child forked inside the consent flock blocks
   until it acquires its own flock instead of persisting at
   inherited depth. The child's inherited flock duplicate is
   closed at fork: while the parent lives the child blocks
   (closing the duplicate preserves the parent's hold), and
   when a parent dies holding the flock the child acquires
   instead of keeping the lock alive and blocking on itself.
   The same holds for a fork inside the acquisition window
   itself — after the lock fd is opened but before `flock` and
   the inode checks complete, on the consent path, the build
   path, and the preload: the in-flight registration makes the
   duplicate tracked, the child's reset closes it, and the
   child acquires its own flock once the parent dies. It also
   holds for a fork between the open and the registration
   itself: the pending-open sweep closes the untracked
   duplicate by inode on all three paths. It also holds when
   stdin is closed and the lock open returns fd 0: the sweep
   closes the matching duplicate at descriptor 0 on the
   consent, build, preload, and withdrawal paths, so the
   child still acquires once the parent dies holding the
   lock.
   Fork safety does not depend on hook ordering:
   a child entering routing, the build lock, the consent lock, or
   state load before this module's at-fork handler runs (stale
   pid, parent scratch routed, a locked inherited registry mutex)
   self-resets on the entry pid check and observes system-default
   routing and fresh locks. A byte-identical rebuild interrupted before any
   swap keeps the prior binding and both copies; interrupted just
   after the active copy moves aside, recovery restores it and
   keeps the untouched backup; release refuses when the bound
   backup is missing. A forked worker's withdrawal binds the
   publisher process (the publisher's gate then refuses as
   revoked), a forked withdrawal started mid-build preempts the
   in-flight publish (its write-ahead revocation lands while the
   builder runs and the commit aborts), and a fresh fixture
   recovers the committed binding and finishes a committed
   journal's cleanup from disk state alone. A withdrawal before any
   binding, followed by a late copy at the canonical derived path
   plus journal file leftovers, reports `retained` while the copy
   exists, removes everything on retry with the horizon unmoved,
   and sweeps a replanted copy at the horizon before
   `fully_expired`.
10. **Write-ahead revocation, poisoned inputs, and journal
    recovery.** A crash during withdrawal deletion (after the
    write-ahead revocation) leaves fresh consent state refusing
    release; killing withdrawal at each state-persist cut (before
    the temp write, after it but before replacement, after
    replacement) still refuses release from a fresh fixture,
    because the revocation marker lands first, and the retry
    completes the deletion. A directory fsync failure during
    marker recording fails the withdrawal closed (nothing is
    deleted; the retry completes), and an invalid withdrawal role
    creates no marker. A withdrawal arriving during commit
    verification, at any journal phase (`prepared`,
    `derived_swapped`, `backup_swapped`, `committed`), during
    post-binding cleanup, or between release's check and its
    committing persist aborts with `refused_revoked`, never
    `derived_built` or `released`. A pending marker (visible,
    witness absent) landing during post-binding cleanup refuses
    without destroying the publication or persisting a
    revocation, and withdrawal deletes once durability lands. A
    releaser killed after its unconfirmed persist but before
    confirmation leaves a release the next load voids;
    withdrawal records preemption for it, never release
    notifications. Witness validation is exercised directly:
    a complete marker with an empty witness, a fabricated
    standalone witness, a wrong-checksum witness, and a witness
    attesting a different marker record are all pending, never
    durable (release refuses, nothing is destroyed or
    persisted as revoked), while a validated witness and receipt alone
    after marker deletion are durable and cannot be un-revoked.
    Two-seat load confirmation is exercised directly: with the
    car seat's evidence confirming and the walker seat's
    evidence visible-durable but its confirmation syncs
    failing, load marks only the car seat revoked, consults
    confirmation for both seats, persists no walker
    revocation, and loads the walker seat revoked once its
    syncs heal.
    Repeat withdrawal is crash-monotonic: a later-day retry
    killed at the witness step leaves durable evidence intact
    (marker and witness bytes unchanged, still durable), a
    torn marker beside a validated witness is repaired to the
    witness's day, and a complete marker beside an empty
    witness keeps its original day when the retry lands the
    witness. Overlapping cooperating retries serialize under
    the revocation flock: a second writer blocks while the
    first is paused at truncation, then re-validates durable
    evidence without truncating it, and a first writer stopped
    immediately after truncation still leaves the evidence
    durable once the second completes — never a
    durable-to-pending downgrade. A reentrant same-thread
    retry nested inside the outer writer's commit section is
    refused instead of completing evidence the outer
    truncation would tear, and a nested retry completing
    just before the commit section is caught by its
    re-validation, so stopping the outer writer after its
    truncation still never downgrades durable evidence. A
    witness whose file fsync fails stays pending with no
    sync receipt, the retry fails closed without deleting
    copies while the fsync keeps failing, and durability
    lands only after a healthy retry re-syncs the witness
    and writes its receipt. A receipt whose own sync fails
    never becomes visible: the withdrawal raises, an
    independent reader classifies the evidence pending and
    destroys nothing, and only a healthy retry's renamed
    receipt makes it durable.
    Release ordering is exercised at both sides of the commit
    point: marker and witness landing after the unconfirmed
    persist void the release at its final revocation re-read
    (withdrawal records preemption), while a witness landing
    after the confirmation persist leaves the release standing
    (withdrawal notifies its recipients as a committed
    release), because durability publishes under the flock the
    release held. A crash at the release entry persist burns
    the durably allocated sequence — the next release takes
    the following number, never a reuse. A canonical copy
    swapped after the confirmation persist is caught by the
    post-confirmation snapshot re-verification and voids the
    release before it is reported; a releaser killed after
    detecting the swap but before the void replacement — or
    after confirmation but before finalization — leaves a
    confirmed-but-unfinalized entry the next load voids, and
    withdrawal records preemption, never a committed-release
    notification; a legacy confirmed record with no
    `finalized` field voids on load the same way. Publish undo
    after cleanup destroyed exactly one superseded copy clears
    the binding instead of reapplying the prior binding over
    mixed copies, including when undo stops after
    `undo_started` persists in a byte-identical rebuild and
    replays without that copy's restoring marker. A copy swapped during
    journal verification of the other copy never reaches binding
    persistence; the prior binding stands. A binding
    application killed after its persist with a copy then
    mismatched recovers copies and prior binding together
    (binding persisted before the journal unlink), and a crash
    during durable-marker undo at the journal unlink leaves
    the binding already repaired with the journal still
    present for the next recovery — whose replay preserves
    the restored copies and the repaired binding instead of
    deleting them. A kill mid-undo-restore (first copy
    restored, second not yet) replays to completion under
    the durable per-copy restoring markers, and mismatch rollback
    over a tampered superseded copy removes the copies and
    clears the binding rather than persisting the prior
    binding over unverified bytes.
    Release refuses a recording ID, seat token, actor ID, session
    ID, token-shaped or path-like recipient before any state
    mutation — including uppercase 64-hex tokens and uppercase
    session IDs, case-insensitive like their lowercase forms,
    while a 64-character non-hex opaque ID still releases —
    poisoned sharing scopes refuse, and arbitrary deletion scopes
    raise before reaching a receipt filename or payload. The
    flock rides directory fds: replacing `.pilot.lock` between
    open and flock, after acquisition, before a journal write,
    an artifact rename, or during a state persist cannot split
    the lock — acquisition queues on the directory holder, the
    holder's pinned mutation lands serially, and a second holder
    queues and then loads the first holder's persisted state;
    an unlink gap at `stat` retries instead of raising, and
    pilot operations never sweep the lock files or directories. A
    kill before the first journal replacement leaves both stage
    directories and `derived.publish.tmp`; release recovery sweeps
    them. A lone `derived.scratch` from an interrupted first build
    reports `retained` and expires at the derived deadline, and a
    scratch replanted after withdrawal is never `active_deleted`.
    A malformed journal (`[]`, `{}`, an incomplete committed
    record, a 10,000-level nested array, a list-valued label)
    recovers by sweeping under the prior binding without
    crashing, a malformed `committed` journal with an actor ID
    as a label and a local path as a digest leaves the prior
    binding untouched, a committed journal with well-formed but
    wrong digests or a trace digest differing from the session's
    recorded digest never overwrites the prior binding, and
    withdrawal still reaches `fully_expired`.

The test also seeds a fake secret and identifying strings (participant
name and label, voice transcript, location, account ID, seat token)
into the synthetic source session — including an operator-private
record and a seat-invite sidecar beside the real recording artifacts —
builds the export and support summary through the actual production
paths, and asserts that one shared forbidden set (the seeded values,
the real actor IDs and seat tokens, and the recording ID) appears in
no emitted file name or byte stream: handoff files, the support
summary and its stdout bytes, and every emitted deletion receipt
(filename and bytes, enumerated rather than read from one expected
path) are all scanned against the same set. A planted-recording-ID
regression proves an extra receipt file carrying the recording ID in
its filename (or bytes) is caught by that enumeration. A
structural-path regression additionally proves an added literal
`"source.tick"` key fails the allowlist instead of collapsing into
the nested `source → tick` path. Receipt regressions plant the
recording ID in a receipt filename, in receipt bytes, and in a sibling
receipt outside the receipts directory; each is caught by the
emission-tied scan, and the multiple-release scenario scans its
notification-bearing receipt as emitted bytes, not only by shape.

## 9. Gates that remain closed

- **No recruitment** under this document. Recruitment, eligibility, and
  pilot session design belong to T15 and to the operator's ethics
  review (§1 gate).
- **No institutional approval claim.** Nothing here asserts that any
  ethics board, university, or regulator has approved human use.
- **No legal promise.** Retention and deletion rules are operational
  commitments of the operator, stated with their limits (§7.1, §7.2).
- **No public release on implicit consent.** Public sharing requires
  Consent B from both seats naming a public scope, a non-revoked
  session, and the §5 allowlist, in that order.
- **T03 rollout remains blocked** for its own reasons (held-out
  independence unresolved). These consent rules do not unblock it, and
  human data must never be pooled with the T03 synthetic trials.

## 10. Operator pre-flight checklist (before any human session)

1. Ethics-review question answered in writing (§1).
2. `CONTACT_CHANNEL` filled with a monitored address (§2).
3. Disclosure text (§2) prepared, covering the `/world` spectator view,
   staging vs post-start departure effects, retained pseudonymous IDs
   and applied controls, and session-date retention deadlines.
4. Per-seat consent record store ready, separate from session
   directories, with both-seat Consent A enforced before start and
   both-seat Consent B scope checks at export/share time (§3, §5).
5. Opaque-ID generation and the fixed neutral label vocabulary
   (`baseline-a`, `candidate-b`) ready; pilot label gate verified (§4).
6. Export gate verified: `python3 -m unittest discover -s tests -p
   test_pilot_export_allowlist.py -v` passes with a nonzero test count.
7. Storage inventory and backup rotation known well enough to honor
   §7.2, with the 30-day raw, 180-day derived, and 35-day backup
   horizons computable per session and scope.
8. Seat invites generated fresh; session run under `umask 077` or an
   equivalent control; directory/file modes verified (`0700`/`0600`);
   `.seat-invites.json` sidecar verified absent after the session
   before any copy or backup of the recording directory (§6).
