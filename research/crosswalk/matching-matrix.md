# Matching matrix: fair responsive comparisons (T17)

Contract for when a baseline/candidate pair licenses a contrast, and
when it must be refused. It operationalises the pair key of the T03
protocol ([protocol.md](protocol.md) §7.1–§7.3) against the runtime
that exists today, and adds the bindings the protocol assumes but the
runtime does not yet carry: executable controller identity by digest,
counterpart code+configuration digest, latency class, observation
capability class, and reset/reseed receipts for externally stateful
controllers. Enforced at the contract layer by
`tests/test_matched_responsive_comparison.py`, on top of
`tests/test_captured_policy_compare.py` and
`tests/test_external_crossing_compare.py`. The captured start itself
is defined by [case-invariants.md](../../docs/research/case-invariants.md)
(T16); the evidence chain behind it is
[trace-chain.md](../../docs/contracts/trace-chain.md) (T13).

## T03 rollout gate: what this document does not do

T17 respects the T03 rollout gate in full. **No outcome, screening,
or stage run on the frozen cohort is performed or licensed by this
task.** Upstream independent authorship of the held-out counterparts
remains unresolved (protocol Appendix A.5), and both strata and both
stages stay blocked until the principal accepts attributable
independent-authorship evidence or accepts independently authored
replacements and re-freezes.

Everything exercised by the T17 tests is a synthetic mechanism
fixture: hand-built controllers (a stopping car, a fast car, the T12
SDK walker behind a scoped adapter) on a hand-built start with seed
777, outside the frozen cohort (seeds 0–11). No cohort manifest is
scored, no familiar or held-out stage is executed, and no separation
claim is made. Where a frozen identity appears (for example the
Stratum-1 rule-table digests), it is used only to test digest
mechanics, never run as a protocol arm.

## The claim a valid pair licenses

A pair that passes every rule below licenses exactly one descriptive
statement, of the protocol §11 form:

> Under counterpart W (implementation+configuration digest …), on
> start S (scenario digest …), at horizon H ticks on backend B,
> candidate's joint-success outcome differed from baseline's by X.

Nothing stronger. In particular a T17 contrast is not a safety
ranking, not a general causal claim about either controller, not
evidence about human drivers or pedestrians, and not a leaderboard.
The single-pair runtime (`opg.policy_compare`) already labels its
output `descriptive_pair_from_one_kinematic_start`; multi-encounter
denominators, gates, and decisions belong to the protocol layer
(§5.4, §7.3) and to T18/T19, not to this matrix.

## Pair key

Both arms of a valid pair share the identical pair key. The table
maps each field to where it is bound or verified in existing code,
and states the gap where the runtime does not bind it. "Bound"
means a mismatched arm is refused by existing code today; "gap"
means the T17 contract requires the field and the test-layer gate
refuses on mismatch, but no runtime artifact carries it yet.

Pair-key completeness holds **only for the declared fields of this
synthetic key**. It is not a proof that every outcome-relevant
input is bound: see the build-digest and float-nondeterminism
limits in the table and in "Known gaps and out of scope".

| Field | Definition | Bound / verified in existing code | Gap |
| --- | --- | --- | --- |
| Backend / build | Kinematic backend identity, runner version, step size, and the build of the evaluating code | Scenario manifest carries `backend` (`kinematic-dev`) and `step_seconds`, both validated in `Scenario.from_manifest`; the plan binds `runner` (`opg.reactive.v1`) and `validate_plan` refuses any other value; `policy_compare` rechecks the arm outcome's runner | No source/build digest is bound in any plan, arm, or comparison artifact. The T01 source receipt exists outside the runtime artifacts. The T17 fixture's `build_digest` hashes **only `opg/evaluate.py`**; engine and dependency versions within the same backend label are not independently bound, and float nondeterminism across environments is not addressed |
| Scenario / start digest | Canonical digest of the one start both arms share | `scenario_digest` is bound in the plan; `policy_compare` re-derives the arm's scenario via `Scenario.from_manifest` and rechecks the digest; the captured-case verifier re-derives scenario and plan from copied sources and `captured_policy_compare` refuses unless plan, scenario, and case digests all bind (T16: one scenario for both arms; T13 chain links L5–L7) | None for the kinematic paths |
| Compared role | The single role whose controller changes (`car` or `walker`) | Plan `role`; arm `external_role` checked against it; outcome `policies` keyed by role with the changed role bound to the external-pipe identity | None |
| Counterpart implementation + configuration | The unchanged role's controller, identified by code digest + configuration digest, rerun afresh per arm | The plan binds only the fixed opposite policy **name** (`fixed_opposite_policy`, a builtin name); `policy_offline` reruns it afresh per arm through `evaluate.run`, which invokes the policy factory and resets the engine per run. Rule-table counterparts have an executable identity available (`opg.policy_spec.spec_digest`, embedded in the `rules-v1:<digest>` policy name) | The counterpart's code/config digest is not carried in plan, arm, or comparison artifacts; a same-name counterpart with changed code would not be detected by the runtime. T17 requires the digest pair (fixture: SDK walker `code_digest` = SHA-256 of `examples/policy_sdk_v1/common.py`, `config_digest` over the adapter configuration) |
| Seed | Scenario seed; per-role policy seeds derive from it | Plan `seed` must equal the arm outcome's scenario seed; `evaluate._prepare_policy` derives each role's policy seed deterministically as SHA-256 of `opg.reactive.local.v1:{seed}:{role}` (common random numbers across arms), and `policy_compare` recomputes the expected external-pipe seed | The shared seed gives reproducibility for a generator seeded by it; fairness under differing random-draw consumption between arms is **not established** — if the arms consume different numbers of draws, subsequent draws can diverge (see "Seed behaviour") |
| Horizon | Offline tick horizon, identical for both arms | Plan `horizon_ticks`; arm `steps` must equal it, `decisions` must equal it, and metric counts are bounded by it (overlap episodes ≤ ticks+1, co-occupancy ≤ ticks, completion time ≤ ticks × 0.05 s) in `policy_compare._metrics` | None |
| Observation capabilities | What each controller may observe: capability class per role, including any scoped projection (radius, adapter translation) | The wire schema (`opg.policy-stdio.v1`) is bound in plan and arm result; the external role's scoped projection (nearby peer within `NEARBY_RADIUS_M = 22` m) is fixed in `policy_offline._project` | The capability class itself is not a bound field: the evaluator's full numeric pre-step observation class is named in no artifact, and a changed projection radius or adapter would not be detected. T03 Appendix A.3 freezes the 22 m adapter text for protocol stages; T17 makes the class an explicit key field (`full_numeric_prestep`, `scoped_nearby_22m`, …) |
| Latency mode | Timing class: synchronous, or a declared simulated delay (role, observation ticks, actuation ticks) including its warm-up behaviour | `evaluate.TimingDelay` models per-role observation/actuation delay (≤ 20 ticks) on two separate clocks (see Warm-up below) and a delayed run emits a `timing_delay` record; actuation warm-up applies the neutral fallback until the queue fills, while the observation clock lags independently. The plan/compare path refuses delayed outcomes by shape (the arm outcome key set is exact), and the external-crossing workflow enforces a 30 ms reply deadline with next-tick eligibility, invalidating stale arms | Latency is not bound as a class in plan or comparison artifacts, so a delayed-timing experiment cannot be distinguished from a synchronous one by its runtime artifacts alone. Per protocol §2, delayed timing is a different experiment and is never pooled with synchronous results. The T17 fixture binds the class at the test layer from executed evidence, not from a label: each arm's capture carries per-role timing streams (observation tick seen, action generated, generated tick applied; a synchronous run records generated-equals-applied at lag 0, never an empty log), and replay **reconstructs** the executed timing class from those streams by enumerating every compatible lag setting and requiring exactly one, matching both the key's declared latency mode and the execution timing label — a genuinely delayed arm under a synchronous key refuses, relabeling only the execution timing entry to synchronous refuses because the capture streams still reconstruct the delay, and boundary streams compatible with several lag settings refuse `latency_class_not_established` (boundary pairs whose class is not uniquely established, including every horizon-1 pair, are non-evaluable by design). The changed-class fixture exercises the evaluator's **modeled** delay semantics (`TimingDelay`); it is not evidence about real latency behaviour |
| Full run settings | Everything else that could differ between arms: warm-up, abstention handling, arm order, external stochasticity disclosure | Abstention mode (`neutral_brake_or_stop`) and scope string are bound in the arm result; arm order is baseline then candidate in `evaluate.compare` / `compare_walkers` and protocol §5.4; synchronous mode has zero warm-up (first action comes from the tick-0 observation) | External stochasticity disclosure is not bound anywhere (see below); warm-up is implicit in the latency class rather than declared |

## Controller identity: digest, not label

Baseline and candidate must have **distinct declared identities**,
and identity is executable, not nominal:

- An identity is the pair (code digest, configuration digest). The
  label is a human declaration recorded alongside; it never enters
  the digest.
- Same label, different code digest → different identities; the
  contrast is admissible on identity grounds.
- Different labels, same code+configuration digest → the same
  identity; the contrast is refused as non-distinct. Two names for
  one controller are not a comparison.
- The same digest rule governs counterpart equality in the pair
  key: a counterpart label-only change with identical digests is
  the same counterpart, not an identity mismatch.
- A digest is a SHA-256 hex string. An absent, `None`, empty, or
  malformed digest is **not an identity** and never compares
  equal to anything — not even to another absent digest. Every
  digest the gate compares (controller, counterpart declared and
  executed, scenario, build, capture, action-stream, receipt
  controller) must be present and well-formed on each arm
  before any comparison runs; absence refuses by name
  (`missing_controller_identity`, `missing_counterpart_identity`,
  `missing_executed_counterpart_identity`,
  `missing_scenario_digest`, `missing_build_digest`,
  `missing_capture_digest`). The build digest is additionally
  bound to the actual evaluating code (`opg/evaluate.py`), so
  two arms declaring the same invented build digest still
  refuse.
- Digest equality is **exact and override-proof**. Only a plain
  `str` holding 64 lowercase hex characters is a digest; a
  `str` subclass is refused as missing wherever a digest is
  compared, however digest-shaped its contents, because a
  subclass can override `__eq__`/`__ne__` and make an unequal
  digest compare equal. Every digest comparison snapshots both
  sides to plain `str` first, and pair-key fields compare by
  canonical digest (serialization by actual characters), so
  lying equality cannot pass any identity, build, scenario,
  capture, action-stream, or receipt comparison. Identity and
  timing label strings (mode, execution kind, latency
  mode/role) likewise compare as plain strings only.
- Structured inputs are **snapshotted before validation and
  hashing read them**. Both arm records are rebuilt as plain
  built-in structures through base-class access
  (`dict.items` stored-pair iteration — never key lookup,
  so a subclass `__missing__` cannot substitute a
  presented value for a stored one when a key's hash
  changed after insertion — and `list.__getitem__`) at
  gate entry, and receipts, identities, pair keys, and
  action streams are snapshotted again at their checks,
  so a `dict`/`list` subclass overriding `items()`/
  `get()`/`__iter__`/`__missing__` cannot make validation
  read stored values while hashing reads presented ones
  (or vice versa): validation and hashing always read the
  same stored values, and no subclass callback runs. Keys
  canonicalize to plain scalars under a depth bound, and a
  snapshot **refuses as malformed** — never collapsing two
  stored entries into one — when two input keys canonicalize
  to the same plain key (a plain `state_digest` key and a
  `str`-subclass key with the same text but a different hash
  coexisting in one receipt), when a key's hash raises or
  changed after insertion, or when a key is nested past the
  bound (a 1,200-deep tuple key); every such refusal is a
  verdict, never an exception escaping the gate. Snapshot
  and canonical-JSON encoding are iterative, so deeply
  nested or cyclic forged records refuse cleanly instead of
  raising `RecursionError`.
- For rule tables the code digest is `opg.policy_spec.spec_digest`
  (canonical normalized spec); changing one rule value changes the
  digest and the compiled policy name. For Python controllers the
  digest is over the controller's code artifact; for builtins, over
  the defining module plus the policy name.

Runtime state, stated honestly: `validate_plan` refuses equal
labels, and `policy_compare` checks each arm's label against the
plan — but executable identity is not verified. Arm results carry
`external_identity: not_verified`, comparisons carry
`controller_identity: operator_declaration_only`, and the captured
comparison's limits state "operator declarations in editable
unsigned files". Identical controller code submitted under two
labels compares as `complete` today. The T17 gate refuses that
pair; binding controller digests into plan/arm artifacts requires a
later card with `opg/` write scope.

## Reset, warm-up, seed, and stochasticity

- **Reset.** Both controllers are reset for every arm. The runtime
  contract is factory-per-run: `evaluate.run` invokes each
  `LocalPolicy` factory once per run with a fresh
  `PolicyContext(role, seed)` and builds a fresh engine via
  `scenario.reset()`. A factory that creates fresh closure state
  per run is therefore clean by construction; the tests show two
  such runs producing identical metrics.
- **Externally stateful controllers** (state living outside the
  factory: module globals, files, model servers) break that
  contract silently — the tests show a run-counter controller
  behaving differently in its second arm with no error raised.
  Such a controller must present an explicit **reset/reseed
  receipt** per arm: `{arm, seed, controller_digest, state_digest}`
  where `state_digest` equals the controller's declared fresh-state
  digest after reset. The declared fresh-state digest must be
  a well-formed digest: a receipt matching an undeclared
  (`None`), blank, whitespace, or malformed digest does not
  pass. The same receipt requirement covers a
  **stateful counterpart**, checked against the counterpart's
  identity digest. No receipt, or a receipt that does not bind
  the arm, seed, controller digest, and fresh state, makes the
  pair non-evaluable. There is no receipt mechanism in the runtime
  today; the receipt is a T17 contract requirement. Receipts
  are snapshotted to plain dicts through base-class access
  before shape validation and digest comparison, so a
  receipt subclass storing wrong digests while presenting
  expected fields through overridden `items()`/`get()`
  refuses as a mismatch, and a receipt carrying both a
  plain key and a subclass key with the same text but a
  different hash — storing different digests under each —
  refuses as malformed instead of collapsing to the
  expected digest.

  Receipts are **self-asserted records checked for field
  consistency only**. No mechanism in this gate verifies that a
  reset actually occurred, or that `state_digest` describes the
  controller's real state; receipt authenticity is outside this
  gate. The test demonstrates the convention by performing the
  reset and then issuing the receipt — it does not prove a
  presented receipt is truthful. A receipt claiming a fresh-state
  digest inconsistent with the controller's actual behaviour is
  detectable only behaviorally (for example, by a probe action
  sequence whose outcome differs from the fresh-state outcome),
  and this gate performs no such probe.
- **Warm-up.** Synchronous mode has zero warm-up ticks: both
  policies act on the tick-0 pre-step observation. Delayed mode's
  warm-up runs on **two separate clocks**, and conflating them
  misstates the semantics. The *actuation clock*: until the
  actuation queue fills, the applied action is the neutral
  fallback, not a policy decision (`applied_generated_tick` is
  null and the applied action equals `FALLBACK`). The
  *observation clock*: the delayed role's observation lags
  independently. In the fixture (`observation_ticks=3`,
  `actuation_ticks=2`), ticks 1–2 apply the fallback; from tick 3
  queued policy actions apply while the walker still observes
  tick 0; its observation advances only from tick 5. Warm-up is
  part of the latency class in the pair key; differing warm-up
  refuses the contrast.
- **Seed behaviour.** The only sanctioned randomness channel is
  `PolicyContext.seed`, derived deterministically from the scenario
  seed and role, identical across arms for a given role (common
  random numbers). Same seed → same role seed gives
  reproducibility for the seeded generator: a controller that
  draws only from a generator seeded by `ctx.seed`, consuming
  draws identically, is reproducible arm to arm. Fairness under
  **differing** random-draw consumption is not established: if
  the two arms consume different numbers of draws from the
  shared stream, subsequent draws diverge and common random
  numbers no longer pair the arms draw-for-draw. The fixture
  demonstrates both halves on the single fixture scenario (seed
  777, one horizon, one pair key): matched consumption
  reproduces identical metrics, and an extra-draw controller
  diverges from tick 1 under the identical seed. Every fixture
  execution uses seed 777 only.
- **External stochasticity disclosure.** Any randomness beyond the
  declared seed (wall-clock, unseeded generators, nondeterministic
  model serving) must be disclosed in the pair key's run settings.
  An absent disclosure refuses the pair; undisclosed stochasticity
  discovered later invalidates affected pairs (protocol §7.2). The
  runtime binds no such disclosure today.

## Responsive primary, replay negative control

The primary comparison **reruns a fixed responsive counterpart
afresh in each arm**, so the counterpart may react differently to
each candidate. The counterpart **mode is bound to execution,
not to a declared label**: each arm carries execution evidence
captured from its actual run — how counterpart actions were
produced (policy callable invoked per tick, a recorded action
list replayed, or a constant action), the counted policy
invocations, an action-stream digest computed from the captured
frames, the **executed counterpart identity digest derived from
the policy object actually run** — for a local policy, a digest
of the factory's code (bytecode, constants, the
zero-cost exception table and line table, stack size
and local count, closure values, and
globals referenced by the factory **or any nested code object**,
so the SDK walker's call into the SDK code — referenced from
the nested `act` closure, not the factory's own names — binds
that code, and a factory rebuilt with a swapped
`illustrative_action` global carries a different digest despite
identical bytecode; module and qualified-name strings are
excluded because a spoof can copy them) plus a digest of the
produced policy's outputs over a fixed probe-observation set;
for a builtin, its builtin identity. The code digest traversal
is **iterative and not depth-capped**: the reachable executable
graph binds in full (functions, containers element-wise,
**every module member value** — a self-referential module
binds its members at the first expansion, a back-edge
binds a cycle token carrying its back-reference distance
and the target's first-encounter ordinal, and a repeat
occurrence of a completed node binds a reference token
carrying that ordinal instead of the node's token again,
so sharing structure binds in full: aliasing topologies
that differ (a self-loop `y → y` versus a 2-cycle
`a → b → a`, distinguished by a walker branching on
`G[0][0] is G`; `[shared, shared]` versus `[[], []]`,
distinguished by a walker branching on
`graph[0] is graph[1]`; `{"a": x, "b": y, "c": x}` versus
`{"b": y, "a": x, "c": y}`, distinguished by a walker
branching on `G["a"] is G["c"]` — dict pairs
bind in stored order with ordinals assigned in
stored-pair order, so insertion order and each
reference's alias target bind together and are never
sorted away, and a mapping proxy binds its wrapped dict
as a graph node, so `[D, proxy(D)]` differs from
`[D, proxy(D.copy())]` (a walker writing through `D`
and reading through the proxy distinguishes them);
frozenset members traverse in canonical
structural-digest order with ordinals assigned in that
order and the iteration permutation binds separately,
so `frozenset([1, 9])` and `frozenset([9, 1])` differ
and a switch rebuilding the frozenset in the other
order while retargeting an outside reference changes
the fingerprint; **every mutable set refuses the
identity outright**, because its future `pop()` order
— a rotation of iteration order set by the table's
internal finger — cannot be certified without
mutating the set (`set.copy()` resets the finger:
verified empirically, the copy of a
popped-and-reinserted `{1, 2}` pops `[1, 2]` where the
original pops `[2, 1]`). The finger and table size are
history, not current content: a singleton reached
through `{1, 2}` → pop → remove → add pops differently
from a fresh `{1}` once the policy transiently adds a
second element, and an emptied set's table state
likewise shapes later pop order, so empty and
singleton sets refuse with the rest. A set owned by a
genuine stdlib module (for example
`html._invalid_charrefs` reached through cloned
stdlib globals) binds by type as interpreter runtime
state under the stdlib trust boundary: stdlib code
reads its membership, the object is the interpreter
build's shared state across arms, and popping or
mutating it is monkeypatching interpreter state —
outside the trust boundary, like the stdlib dicts and
caches that bind by type. Memoryviews bind format,
readonly, shape/strides/suboffsets, itemsize, content
bytes, the underlying buffer object, and the slice
offset into that buffer (a write through `view.obj[0]`
reaches an offset-0 view and misses an offset-1 view
over equal bytes); a contiguous full-buffer view
necessarily starts at offset 0 — `suboffsets` of
`None` or `()` both mean no suboffsets (CPython 3.12
reports `()` for ordinary contiguous views), and the
full-buffer length comparison reads through base
classes, so a whole-buffer view over a
bytes/bytearray/array subclass exporter binds offset
0 without executing the subclass's `__len__` — other
views over exact builtin exporters bind the offset
from buffer-address arithmetic, and a view whose
offset cannot be established without executing
exporter code (including a sliced view over a
subclass exporter) refuses;
container subclass
instances (dict/list/tuple/set/array/bytearray) bind
their raw `__dict__`/`__slots__` state with the type
form, so two list subclass instances with identical
items and different `.rate` differ; slot state is
discovered from the member descriptors stored in each
class dict, not from the `__slots__` attribute, so
reassigning `Cls.__slots__ = ()` after class creation
does not hide a live slot; subclass payloads (array
typecode and bytes, bytearray/bytes content, float and
complex values) read through base-class descriptors
and slice reads, never through subclass overrides
(`__bytes__`, a `typecode` property) that derivation
would otherwise execute; floats tokenize by exact
IEEE-754 bit pattern in both identity paths, so
`-0.0` and `0.0` — equal by `==`, distinguished by
`math.copysign` — carry different identities and a
temporary sign swap changes the live fingerprint;
referenced globals,
module members, and
class members likewise bind as stored-order pairs, and
code reaching its globals mapping dynamically
(`globals()`/`vars()`/`eval`/`__globals__`) binds every
stored pair; name resolution through `__builtins__`
binds with the globals (below); `[x, x]` versus `[x, y]` for distinct but
equal floats, distinguished by `G[0] is G[1]` — exact
scalars take first-encounter ordinals too, because
scalar identity is observable through `is`) carry
different identities —
**every class member**, including property getters by
their `fget`/`fset`/`fdel` code, descriptors, and plain
class attributes, and objects by type form plus raw
instance state), with cycle detection on object ids on
every path, so a global read only by a helper several calls
deep (factory → act → helper → leaf) still changes the
digest; depth and work are bounded by the graph size, not
by an arbitrary cutoff or the Python recursion limit that
could hide an executable change or raise on a deep
container. Traversal **never executes policy code**:
instance state is read through genuine descriptors called
directly (bypassing `__getattribute__` overrides) — member
descriptors, which read C storage directly, and an
allowlist of getsets verified as pure stored-value reads
on genuine stdlib classes (`re.Pattern.groupindex`,
datetime fields, exception state, cell contents); any
other getset **refuses the identity unread**, because a C
getter may delegate to Python attributes of stored
sub-objects (`io.TextIOWrapper.name` reads `buffer.name`,
which a `BytesIO` subclass can define as a counting
property — derivation leaves the counter at 0 and the
identity null). A Python `__repr__` is never called, and
state that cannot be read without running a user
descriptor (for example a `__dict__` property) refuses the
identity outright instead of being derived by executing
it. Mapping reads never dispatch to Python-level
overrides: dicts and function globals are read through
base-class items iteration (never key lookup, so a
`__missing__` substitution cannot present a value the
mapping does not store; the globals mapping itself
must be an exact `dict` — a dict subclass can supply a
referenced name through `__missing__` that its stored
pairs do not hold, so a non-exact globals mapping
refuses the identity outright — and a globals mapping
holding a
non-exact-`str` key refuses the identity outright,
because whether a runtime lookup would find or be
hijacked by that key cannot be determined without
executing its `__hash__`/`__eq__` — a counting `str`
subclass global key stays uncalled). Name resolution
through `__builtins__` binds with the globals: the
resolution source is the function's **captured**
builtins (`fn.__builtins__`, fixed at function
creation), classified by identity against the genuine
builtins module/dict captured at import; when a
present entry's dict and the captured dict are not the
identical object — the entry replaced after creation —
the identity refuses, because bare-name resolution
executes through the captured dict while dynamic
`globals()` access sees the entry. The entry's
observable shape binds with the resolved names: the
genuine module and `vars(builtins)` resolve through
the identical captured dict, yet
`type(globals()["__builtins__"])` distinguishes them,
so module-entry and dict-entry genuine builtins carry
different identities in both paths. An absent entry
is its own shape: deleting the entry after function
creation leaves it absent through execution (function
calls never re-insert it; only `exec` of module code
populates a bare namespace, before that code runs),
a policy can observe the absence through
`globals()`, and bare-name resolution still executes
through the captured dict — so the absent shape binds
distinctly from both present shapes in the canonical
body, the full-globals token, and both fingerprint
branches, with the resolution kind classified by the
captured dict (genuine, custom dict, or custom
module). Presence is key membership over the stored
pairs, never identity of the retrieved value against
a fixture sentinel: a policy capturing the fixture
globals can store the sentinel object itself under
`__builtins__`, and a value-identity test then reads
a present entry as absent while execution observes
it present — a present entry of any shape other
than module or exact dict refuses. The same
membership rule binds module `__name__` (absent,
which raises `AttributeError` at runtime, distinct
from a stored `None`) and class-dict `__dict__` /
`__repr__` entries (a stored non-descriptor reads as
present, not as a missing slot).
Genuine builtins
bind each referenced name the globals do not store in
canonical sorted-name order, so reordering the genuine
builtins dict (removing and reinserting the identical
`abs`) does not change the identity of the same
walker (the module node binds under dynamic globals
access, where iteration order is observable); a custom
exact dict binds as a node so every stored pair binds;
a custom module binds as a node with metadata names
included, because bare-name resolution can return any
of them (`__doc__` supplied by a custom builtins
module is a resolvable name, not filtered metadata);
and a dict-subclass or non-mapping entry refuses.
Module binding outside builtins mode excludes the
location/loader metadata labels (`__file__`,
`__spec__`, `__loader__`, `__cached__`, `__package__`,
`__path__`, `__builtins__`) like module/qualname label
strings — a function's own bare-name reads of those
names resolve through its stored globals pairs, which
bind directly — while `__doc__` binds as an ordinary
member in both modes. Bound builtin callables bind
their receiver in both identity paths, so a temporary
`{"speed": 0.25}.get` → `{"speed": 0.75}.get` swap
changes the live fingerprint and poisons the executed
identity. Membership and type checks throughout
derivation are identity-based (`is`, never `in` over
class tuples or MROs), so a dict key whose class
carries a counting metaclass `__eq__` stays uncalled
during both digest and fingerprint derivation. And a
`MappingProxyType`'s
wrapped dict is reached at C level (`gc.get_referents`)
and read the same way, because every public proxy read
dispatches to the wrapped mapping (a dict subclass
`items()` override wrapped in a proxy stays uncalled).
One trust boundary applies: dict/object values reached
from **genuine** stdlib globals — a function's globals dict
that is its stdlib module's own dict (interpreter registries
and caches such as `copyreg.dispatch_table`) — bind by type,
while stdlib executables and scalars bind exactly, so
unrelated runs populating a stdlib cache cannot rewrite a
policy's identity. A **cloned** stdlib function whose
globals are a policy-local copy (a separate lookup table,
or code compiled under a forged `<frozen ...>` filename) is
policy code: its tables bind in full, so two clones with
different injected tables carry different identities. The executed identity binds the **live
callable the factory actually returned** — never a
re-instantiation, which a call-count-sensitive factory
can make clean while the live walker runs a mutated
closure — derived **after both factories have
initialized**, immediately before the run steps, inside
the last factory the runner invokes. An identity
fingerprint of the live callable (code, referenced
globals, closure contents, configuration state) is
rechecked immediately before and after every counterpart
invocation: repeat occurrences bind reference ordinals
naming their alias target and dict pairs keep stored
order, so a between-invocation alias switch
(`[x, y, x]` to `[x, y, y]`) or dict reorder — even one
restored before the run ends — changes the fingerprint;
a change across the counterpart's own
invocation is its state evolution and re-baselines the
fingerprint, while a change **between** invocations is
external mutation. After the run the identity is
**re-derived from a fresh instantiation** and must equal
the post-init derivation with no fingerprint divergence;
any divergence — a changed-role factory mutating the
counterpart's module during initialization, a mutation
consumed into the live walker's closure, a mutation
during the run, or a mutation restored before the run
ends — records a **poisoned digest** that matches no
declared identity, never the restored post-run digest.
The declared identity is derived the same way from the
declared factory (initialize once, canonicalize that
callable, probe it), so the derivations are symmetric
for any factory whose instantiations agree. The probe set includes tick 0 at car speed
0 (the scenario start itself) as defense in depth; identity
on unprobed inputs rests on the code digest. The capture also
carries the **timing streams** of the run: per role, the
observation tick seen, the action generated, and the generated
tick applied (positive synchronous evidence at lag 0 when no
`TimingDelay` was in force, never an empty log), covered by
the capture digest; the execution record's timing entry is a
label for the same run. And a **capture** of the run:
the scenario manifest, the full observation sequence (tick 0
through the horizon), and both roles' applied actions. The
gate derives the mode from that evidence, recomputes the
action-stream digest from the captured actions supplied with
the arm (an absent digest refuses as missing; a malformed
stream never passes by digest-absence equality), requires the
invocation count to equal the horizon, requires the executed
identity digest to equal the pair key's declared counterpart
digest (an absent or subclass digest on either side refuses
by name; two absent digests are not a match, and unequal
digests cannot compare equal through overridden equality),
**reconstructs the arm's actual timing class from the
capture streams** — every observation/actuation lag pair
compatible with the recorded observation ticks (two-clock
warm-up formula), applied generated ticks, and
fallback-then-generated applied actions is enumerated, and
the executed class must be the **unique** compatible class
and match both the pair key's declared latency mode and the
execution timing label: a genuinely delayed arm under a
synchronous key refuses, and relabeling only the execution
timing entry to synchronous refuses because the streams
still reconstruct the delay. At horizon boundaries several
lag settings produce identical streams (horizon 1 cannot
distinguish observation lag 0 from lag 1; a fallback-only
horizon-2 stream cannot distinguish actuation lag 2 from
lag 3): the executed class is then not established by the
evidence and the pair refuses
`latency_class_not_established` rather than accepting the
declared label — boundary pairs whose streams do not
uniquely establish their class (including every horizon-1
pair) are non-evaluable by design, while a boundary pair
whose streams do uniquely establish its class (horizon 21,
observation lag 20) evaluates.
It validates the capture manifest against the exact
scenario schema (extra or non-finite fields refuse before any
digest is computed), requires complete action coverage (both
roles, every tick, finite in-bounds actions in the evaluator's
applied form) and a complete observation sequence, and then
**replays both action streams from the keyed manifest through
a fresh engine, requiring the supplied observations to match
the replay exactly; scored metrics are recomputed from the
replayed observations, never from supplied ones**. Execution
evidence is required, never defaulted: an arm record built
from metrics alone (no capture) is refused, a declared mode
that disagrees with the execution — a replay tagged
`fresh_responsive` — is refused as a primary contrast, a
forged execution record whose action-stream digest does not
match the captured actions is refused, metrics lifted from a
different run refuse even when every execution field is
genuine, foreign observations or a removed action refuse even
when metrics and digests are rehashed to agree (the replay
exposes them), and a constant-output callable invoked every
tick under another counterpart's key refuses on executed
identity — including one that copies the genuine factory's
module, qualified name, policy name, and closure variable
names, and one rebuilt from the genuine bytecode with a
swapped nested-code global (invocation count and copied labels
do not establish identity), a policy differing only in a
global read several calls deep at tick 0 with car speed 0
refuses on executed identity, an arm whose declared or
executed identity digests are absent — or are `str`
subclasses with lying equality — refuses by name even when
both sides are absent, and a delayed execution under a
synchronous key refuses on reconstructed timing evidence,
including when only the execution timing label was
relabeled synchronous. Residual boundaries, stated plainly:
the behavior digest covers only probed inputs (identity on
unprobed inputs rests on the fully recursive code digest);
C-level builtin callables bind by qualified name and
dict/object state reached from genuine stdlib globals binds
by type, so stdlib monkeypatching is interpreter-build
tampering this digest does not claim to catch (cloned
stdlib functions with policy-local globals are not
monkeypatching and bind in full); opaque C objects bind by
their member descriptors and allowlisted pure getsets and,
where no other state is readable, a C-level repr, while a
getset that may delegate to Python attributes — or any
state readable only by executing policy code — refuses the
identity unread; the executed identity binds the live
callable after initialization, an identity fingerprint
is rechecked between counterpart invocations, and the
identity is re-derived after the run with any divergence
recording a poisoned digest, so mutation of the
reachable graph between hashing and execution, at
initialization, during the run, or undone before the run
ends refuses, while behavior driven by external mutable
state outside the reachable graph (files, clocks) is not
bound, and a mutation that begins and ends within a
single counterpart invocation (indistinguishable from
the counterpart's own state evolution) is bound only
through the action stream it produces; a clone with identical code, closure values,
globals, and probe behavior is indistinguishable because it
is the same policy on every input the digest can see; and a
record fabricated consistently across every field — capture
(including timing streams), digests, metrics, and identity
all recomputed to agree, with observations that genuinely
replay from the supplied actions — is self-asserted evidence
of the same class as a reset receipt. Timing reconstruction
binds the label to the capture streams; it does not make a
fully fabricated capture truthful. Binding execution
evidence at the runtime source remains the runtime gap
recorded below. The gate
requires the derived mode to be `fresh_responsive` in both arms;
it does **not** require
or validate a responsiveness witness, and a pair with no witness
is not refused by this gate. Witness qualification — whether a
counterpart's first different action, occurring strictly after
the changed role's first different action with a different
observed changed-role pose/speed, counts as a qualifying
response — belongs to the T03/T18 protocol layer
(`evaluate.compare` emits `walker_response` with
`after_car_divergence` and `car_observations_differ`;
`compare_walkers` emits `car_response` only when both conditions
hold — the asymmetry is recorded in protocol §3.2).

The worked fixture below demonstrates a local reaction only: the
car actions diverge at tick 1 and the walker's action and
observation diverge at tick 49. The matching pre-witness walker
actions show no earlier divergence **in those captures**; they
are not proof that the car divergence alone caused the reaction
(walker state or other unobserved factors are not excluded by
this fixture).

- **Action replay is a negative control only.** Replaying recorded
  counterpart actions against a changed candidate cannot react; in
  the T17 fixture the replayed walker crosses into the fast car's
  path and records a geometric overlap episode that the responsive
  walker avoided (1 vs 0). A replay arm is labeled
  `replay_negative_control`, reported as non-responsive, and never
  emits a primary contrast.
- **A fixed recording and a responding policy are never the same
  experiment.** Comparing a fixed-action arm against a responsive
  arm as one contrast is refused outright.
- The **external-crossing workflow's counterpart is a fixed
  action** (`{"role": "walker", "action": {"dx": 0, "dy": 1,
  "speed": 1.4}}` in its plan): it takes no observation and cannot
  react. Its comparisons are fixed-counterpart comparisons, a
  different experiment class from responsive-counterpart contrasts.
  The same holds for the crossing-policy runner's constant walker.
  Replay inside those workflows (`crossing_policy_run`,
  `external_crossing_arm`) re-executes recorded actions only to
  verify poses and decisions — verification replay, never a
  counterpart.
- The **captured-policy workflow's counterpart is responsive**: the
  bundled opposite policy is rerun afresh per arm through
  `policy_offline` → `evaluate.run`, so it reacts to each external
  candidate within its rule logic (CAPTURED_POLICY.md: "it can
  react afresh in each trial"). Its identity binding is the name
  only — see the counterpart-digest gap above.

## Denominators and missing pairs

- A pair is attempted once, as baseline + candidate. Both arms
  complete, or the pair is recorded **missing** with its reason
  (arm missing, arm errored, arm interrupted). A missing pair emits
  no contrast, is never scored as zero, and is never replaced.
- An absent arm is a recorded missing pair, never an exception
  or a scored zero; duplicate arm names refuse outright.
  Missing slots are collected **before** present arms are
  validated, so the missing list never depends on validation
  order: both arms absent lists both slots, and an invalid
  present arm is recorded in the denominator's `invalid` list
  alongside — never instead of — a missing slot. Slot
  accounting never short-circuits: a record claiming the other
  slot's arm name — complete or errored — leaves its own slot
  in `missing` and records `duplicate_arm:<slot>` in
  `invalid`, so downstream denominator accounting always sees
  the failed slot and its reason.
- Inconsistent denominators refuse: arm steps or decisions not
  equal to the pair-key horizon, or metrics outside the
  evaluator schema's bounds. The gate validates the **real
  schema fields**, mirroring `policy_compare._metrics`: exact
  field sets; `approximate_overlap_episodes` ≤ horizon+1;
  `conflict_zone_center_cooccupancy_ticks` ≤ horizon;
  `progress[role].completion_time_s` finite and within
  [step seconds, rounded horizon duration] when the goal was
  reached, `None` otherwise; `dual_completion` consistent with
  per-role progress. Malformed values (negative, NaN, wrong
  type, booleans, and huge integers such as 10⁴⁰⁰ whose float
  conversion overflows) refuse cleanly with a named field —
  numeric validation uses safe conversion mirroring
  `policy_compare._finite`, so the gate never raises on them,
  including when the other slot is absent (the missing slot
  and the invalid reason are both recorded). The runtime
  enforces the same bounds in
  `policy_compare`
  (steps/decisions equality, `_metrics` bounds); `compare_arms`
  with one arm returns `incomplete` with `missing_arms` and no
  delta; a duplicate arm raises; `captured_policy_compare` refuses
  unless both arms are complete and bound to the verified plan;
  `external_crossing_compare` requires both arm directories valid
  with distinct trace bytes.
- Above the single-pair runtime, protocol §5.4/§7.3 denominators
  (pairs attempted, evaluable per stage, common starts, every
  exclusion with reason) govern any multi-encounter reporting. The
  independent unit is the encounter, never the tick.
- **T19 handoff contract.** The T17 denominator
  (`attempted` / `evaluable` / `missing` / `invalid`) is
  gate-side accounting for one pair; it never rides on a
  downstream encounter row (T19's encounter input is an
  allowlist — `recording_id`, `encounter_id`, `changed_role`,
  `counterpart_id`, `frame_count`, `baseline`, `candidate`,
  `baseline_id`, `candidate_id` — and unrecognized fields such
  as a `denominator` field are refused). A missing arm travels
  downstream as a **null outcome** for that slot, from which
  T19 counts `missing_arm_baseline` / `missing_arm_candidate`
  and derives the base reason `arm_missing:<slot>`. The
  reason string T17 requires downstream to preserve is
  `arm_missing:<slot>` per missing slot, joined by `;` in
  slot order, with **`:duplicate_arm` appended when the slot
  failed as a duplicate** (e.g.
  `arm_missing:candidate:duplicate_arm`), so a duplicate
  failure is never silently reduced to a plain missing arm.
  T19 currently derives only the base reason from the null
  outcome; carrying the duplicate suffix through its
  `missing_reason` reduction is a T19 consumption
  requirement recorded here, fixture-simulated on the T17
  side (null candidate + preserved reason + missing count).
- T17 verifies **single-pair behaviour only**. Whether the
  downstream ≥10-evaluable-pair gate (T18/T19) correctly consumes
  these missing-pair records — counting them in attempted
  denominators, applying common-start rules, preserving the
  handoff reason format above, and refusing stages below the
  threshold — is **not verified by T17** beyond the handoff
  fixture simulation and must be established at that layer.

## Gate procedure

A primary contrast is emitted only if every check passes, in this
order (the order fixes the reported reason when several fail):

| # | Check | Refusal |
| --- | --- | --- |
| 1 | Missing slots collected first (absent or non-complete arms), then present arms validated; both arms distinctly named | `missing_pair` (`arm_missing:<arm>` / `arm_error:<arm>`), all missing slots in the denominator with present-arm invalidity in `invalid`; a record claiming the other slot's name leaves its slot missing and refuses `duplicate_arm:<slot>` (foreign names: `arm_name_mismatch:<slot>`) |
| 2 | Each arm record matches the exact record schema (records are snapshotted to plain structures at gate entry, so subclass overrides cannot split validation from hashing); each arm's steps equal its pair-key horizon; every digest the gate compares is present and well-formed (plain-`str` SHA-256 hex; subclass digests refuse as missing) — controller identity, counterpart code+config, scenario, build (bound to the actual `opg/evaluate.py` bytes) — and metrics satisfy the evaluator schema bounds (real fields, mirroring `policy_compare._metrics`; safe numeric conversion — huge integers and deeply nested forgeries refuse, never raise) | `malformed_arm_record:<arm>` / `denominator_mismatch:<arm>` / `missing_controller_identity:<arm>` / `missing_counterpart_identity:<arm>` / `missing_scenario_digest:<arm>` / `missing_build_digest:<arm>` / `backend_build_mismatch:<arm>` / `metric_out_of_bounds:<arm>:<field>` |
| 3 | Counterpart execution evidence present and bound to the captured run: mode derived from execution is `fresh_responsive`, declared mode agrees, action-stream digest present and recomputes from captured actions, invocations equal the horizon, executed counterpart identity digest (iterative full-graph factory and live-callable code incl. nested-code and deep-helper globals, module member values, property getter code, cloned-stdlib lookup tables, cycle tokens carrying back-reference distance and first-encounter ordinals, repeat-occurrence reference tokens (exact scalars included) so sharing structure binds, stored-order dict pairs and proxy backing-node binding so insertion order and alias targets bind, canonical frozenset member ordering with separately bound iteration permutation (every mutable set refuses: future pop order depends on table history no non-mutating read exposes; stdlib-owned sets bind by type under the trust boundary), memoryview state incl. slice offset into the buffer object, container subclass instance state discovered from member descriptors with callback-free payload reads, float bit-pattern tokens, bound builtin receivers in both identity paths, exact-dict globals with captured-`__builtins__` name-resolution binding (captured/entry divergence refuses; the entry's module-vs-dict-vs-absent shape binds; genuine names bind in sorted order; custom builtins modules bind resolvable metadata names), and identity-based membership checks so no metaclass `__eq__` executes + probe behavior incl. tick 0 at car speed 0, binding the live callable after both factories initialize, fingerprint-rechecked between counterpart invocations, and re-derived after the run — any divergence records a poisoned digest no later derivation overwrites — without executing policy descriptors or mapping overrides: member descriptors and allowlisted pure getsets read, any other getset refuses the identity unread, mapping reads through base-class items iteration and C-level proxy unwrapping) present and exactly equals the key's declared digest, executed timing class **uniquely reconstructed from the capture timing streams** (every compatible observation/actuation lag setting enumerated; exactly one class must be compatible — boundary streams admitting several settings refuse — and synchronous is reconstructed positively at lag 0) matches both the declared latency mode and the execution timing label, capture digest present and recomputes, the capture manifest matches the exact scenario schema and the key, action coverage is complete (both roles, every tick, applied form), both action streams replay from the keyed manifest to exactly the supplied observations, and the scored metrics recompute exactly from the replayed observations | `missing_counterpart_execution:<arm>` / `counterpart_mode_mismatch:<arm>:<derived>` / `non_responsive_counterpart:<mode>` (replay and fixed-action arms route to negative-control reporting) / `counterpart_actions_unbound:<arm>` / `missing_action_stream_digest:<arm>` / `counterpart_action_digest_mismatch:<arm>` / `counterpart_invocation_mismatch:<arm>` / `missing_executed_counterpart_identity:<arm>` / `counterpart_identity_mismatch:<arm>` / `missing_timing_evidence:<arm>` / `invalid_latency_mode:<arm>` / `latency_execution_mismatch:<arm>` / `latency_class_not_established:<arm>` / `timing_log_mismatch:<arm>` / `missing_capture_digest:<arm>` / `capture_replay_mismatch:<arm>` / `metrics_capture_mismatch:<arm>` (`capture_scenario_mismatch` / `capture_seed_mismatch` / `capture_horizon_mismatch` when the capture disagrees with the key) |
| 4 | External stochasticity disclosed in both keys | `undisclosed_stochasticity:<arm>` |
| 5 | Stateful controllers and stateful counterparts declare a well-formed fresh-state digest and present a matching reset/reseed receipt (exact receipt shape; digest fields plain digests; receipt snapshotted through base-class access so validation and hashing read the same stored values) | `undeclared_fresh_state_digest:<arm>` / `missing_reset_receipt:<arm>` / `reset_receipt_mismatch:<arm>` / `missing_counterpart_reset_receipt:<arm>` / `counterpart_reset_receipt_mismatch:<arm>` |
| 6 | Pair keys identical, field by field (counterpart compared on code+config digests and mode, never label) | `counterpart_identity_mismatch`, `latency_mode_mismatch`, `observation_capability_mismatch`, or `pair_key_mismatch:<field>` — a changed counterpart version or timing class refuses the contrast outright |
| 7 | Baseline and candidate identity digests are present and differ | `missing_controller_identity:<arm>` / `non_distinct_identity` |

## Worked fixture (mechanism evidence, not a protocol result)

Seed 777; car start (−14, −1.8), walker start (0, −6), horizon 400.
Baseline car brakes to a stop before the crossing; candidate car
holds throttle 0.85. Counterpart: the T12 SDK walker behind the
22 m scoped adapter (crosses when the car is absent or ≥ 8 m away
horizontally, waits otherwise), identical code and configuration in
both arms.

- Car actions first differ at tick 1. The walker's first different
  action is at tick 49: against the baseline car (observed at
  x = −10.37 m, speed 2.24 m/s) it crosses; against the candidate
  car (x = −7.78 m, speed 4.62 m/s) it waits — a local reaction
  strictly after car divergence, with different observed car
  states. The gate does not require or validate this witness
  (see above); whether it qualifies as protocol evidence is a
  T03/T18 question, and the matching pre-tick-49 actions show
  only that no earlier divergence appears in these captures, not
  that the car divergence alone caused the reaction.
- Baseline: walker completes (14.7 s), car times out → joint
  success false. Candidate: car completes (5.25 s), walker waits
  for the car to pass and completes (17.3 s), zero overlap episodes
  in both arms → joint success true. The gate emits the contrast
  (joint-success delta +1) with denominator attempted 1, evaluable
  1.
- Negative control: replaying the baseline walker's recorded
  actions against the candidate car reproduces the recording
  exactly and records 1 overlap episode. The gate refuses a
  primary contrast for the replay arm and reports it only as a
  non-responsive negative control.

These numbers describe the fixture controllers on the fixture
start. They are not candidate-separation evidence and must not be
reported as such.

## Known gaps and out of scope

- Runtime artifacts do not yet bind: counterpart code+configuration
  digest, controller code+configuration digests, build digest,
  observation capability class, latency class, reset/reseed
  receipts, or stochasticity disclosure. The executed-identity
  and metrics-to-capture bindings above are likewise enforced at
  the test layer from fixture captures; no runtime artifact
  carries an executed-policy identity or a recomputable capture
  yet. T17 defines the contract and enforces it at the test
  layer; closing the runtime gaps needs a later card with `opg/`
  write scope (plan/arm schema changes).
- All artifacts remain unsigned local files: digests prove
  integrity against issued artifacts, not authorship or controller
  identity (trace-chain.md, "Integrity, provenance,
  authentication").
- The gate neither requires nor validates a responsiveness
  witness; the fixture's tick-49 reaction is a local
  demonstration, and matching pre-witness actions show no earlier
  divergence in those captures — not proof that the car
  divergence alone caused the reaction. Witness qualification
  belongs to the T03/T18 protocol layer. A missing witness in
  one pair does not prove the counterpart never reacts
  (protocol §3.2).
- Pair-key completeness covers only the declared fields of the
  synthetic key. The fixture `build_digest` hashes only
  `opg/evaluate.py` (the gate binds the declared digest to
  those actual bytes, so an invented build digest refuses even
  when both arms declare it); engine/dependency versions
  within the same backend label are not independently bound,
  and float nondeterminism across environments is not
  addressed.
- Reset/reseed receipts are self-asserted and checked for field
  consistency only; nothing here verifies a reset occurred or
  that a fresh-state digest describes real state. A false receipt
  is detectable only behaviorally, and this gate runs no
  behavioral probe.
- Common random numbers give reproducibility for the seeded
  generator; fairness under differing random-draw consumption
  between arms is not established.
- Identity derivation refuses some executable graphs rather
  than binding them unsoundly: any mutable set (future
  pop order depends on table history — finger and table
  size — that no non-mutating read exposes, including
  for empty and singleton sets), a memoryview whose
  slice offset cannot be established without executing
  exporter code, a function whose captured builtins
  diverge from its globals `__builtins__` entry, and
  state readable only by executing policy code. A
  counterpart whose reachable graph contains such a
  value is non-evaluable under this contract until the
  graph is restructured (for example a frozenset in
  place of a mutable set). Stdlib-owned sets bind by
  type under the trust boundary above; a policy that
  pops or mutates stdlib-owned runtime state is
  monkeypatching interpreter state, which the identity
  guarantee does not cover.
- The latency-class fixture supports the evaluator's modeled
  delay semantics, not real latency behaviour. Timing-class
  reconstruction requires the capture streams to establish
  exactly one lag setting: boundary pairs whose streams are
  compatible with several settings (including every
  horizon-1 pair) are non-evaluable by design, honest or
  relabeled alike.
- Denominators are verified at single-pair level only, plus
  the T19 handoff row shape and reason format above
  (fixture-simulated); correct consumption of missing-pair
  records by the downstream ≥10-evaluable-pair gate (T18/T19)
  — including preservation of the `:duplicate_arm` reason
  suffix — is unverified by T17.
- Kinematic preview only. No CARLA coordinate or physics
  translation, no human-session comparison, no delayed-timing
  pooling, and no T03 stage execution (see the rollout gate above).

## Verification

`tests/test_matched_responsive_comparison.py` (88 tests) covers:
the local reaction witness and fresh-trajectory property (the
gate itself requires no witness); the valid pair contrast,
including a witness-free pair of two genuinely fresh runs the
gate still admits; per-field pair-key refusals; changed
counterpart configuration (refusal + behavioral difference) and
a counterpart label-only change that is not an identity
mismatch; changed latency class (refusal + modeled two-clock
delay warm-up semantics); observation-capability change (refusal
+ behavioral difference); digest-vs-label identity including the
runtime labels-only gap; rule-spec digest identity;
stateful-controller leak detection and reset receipts, including
a self-asserted receipt the gate cannot catch without a
behavioral probe, an undeclared fresh-state digest refusal, and
stateful-counterpart receipts; the fresh-factory reset contract;
common-random-number seed behaviour on the single seed-777
scenario (matched consumption reproduces; extra-draw consumption
diverges at tick 1 under the identical seed, horizon, and pair
key), plus a seed-hygiene test that no fixture execution uses
any other seed;
replay as negative control only, including a replay execution
mislabeled `fresh_responsive` refused by execution binding,
replay metrics without an execution capture refused (evidence
is never defaulted), a forged execution record refused by
action-digest cross-check against captured actions, scored
metrics bound to their capture (another run's metrics refused
by recomputation from the replayed observations, genuine pair
admitted), capture replay integrity (foreign observations, a
removed tick-1 action, a tampered pose, and pre-validation
actions all refused after rehashing, because the gate replays
both action streams from the keyed manifest), executed
counterpart identity bound to the policy object run (a
constant-output callable under the SDK walker key refused,
including a name-spoofed factory copying the genuine
factory's module, qualified name, and closure names, and a
factory rebuilt from the genuine bytecode with a swapped
nested-code global; the genuine SDK walker admitted);
absent-digest refusal across every compared digest (both
executed and declared counterpart digests absent, declared-only
and executed-only absence, empty-string and malformed
variants, absent controller identity on one or both arms,
absent or invented build digest, absent scenario digest,
absent capture digest, and a receipt with a null controller
digest — all refuse by name, two absent digests never
matching); override-proof digest equality (a `str` subclass
with lying `__eq__`/`__ne__` refused as missing at the
executed, declared, build, scenario, capture, and
action-stream comparisons and in a receipt, including a
subclass holding the genuine characters); snapshot
discipline for structured inputs (a receipt `dict` subclass
storing wrong digests while presenting expected fields
through overridden `items()`/`get()` refused as a mismatch,
the genuine receipt admitted); fully recursive executed
identity (a global read only by a deep helper at
tick 0 with car speed 0 refused with the first action
changed, function/container cycles terminating, deeply
nested containers and callable-object state bound);
distinct counterparts that must not share an identity (two
self-referential modules differing only in a member value,
two property getters returning different values, and two
cloned `html.unescape` functions with separate lookup
tables — each refused on executed identity with recorded
actions differing at an unprobed tick; container subclasses
hiding stored values behind overridden `items()`/`__iter__`
bound by stored content); cycle topology bound by
back-reference distance (graphs `a → b → a` and `x → y → y`
carrying different identities, a walker branching on
`G[0][0] is G` refused with step-14 speeds differing);
shared-reference identity (graphs `[shared, shared]` and
`[[], []]` carrying different identities, a walker
branching on `graph[0] is graph[1]` refused with step-14
speeds differing, the same aliased policy on both arms
admitted); dict order and alias targets (dicts
`{"a": x, "b": y, "c": x}` and `{"b": y, "a": x, "c": y}`
carrying different identities with a walker branching on
`G["a"] is G["c"]` refused, an insertion-order-only
change refused through a walker branching on the first
key, mapping proxies likewise); scalar alias identity
(`[x, x]` and `[x, y]` with distinct but equal floats
carrying different identities, a walker branching on
`G[0] is G[1]` refused with step-14 speeds differing,
the same policy on both arms admitted); fingerprint
alias and order binding (a between-invocation switch of
`[x, y, x]` to `[x, y, y]` restored after step 14 and a
temporary dict reorder restored before the run ends each
refused with the restored state in place, fingerprints
stable when nothing changes); frozenset order and alias
targets (frozensets `[1, 9]` and `[9, 1]` carrying
different identities with a walker branching on the
first iterated element refused, and a
between-invocation switch rebuilding the frozenset in
the other order while retargeting an outside reference
from 1 to 9 refused with the restored state in place);
mutable-set pop order (a popped-and-reinserted
`{1, 2}` refusing the identity in both paths with the
sets unmutated by derivation; a singleton with
pop/remove/add history refusing with step-14 speeds
differing, frozensets still distinguishing); captured
builtins (a globals
`__builtins__` entry replaced after callable creation
refusing both paths while execution resolves through
the captured dict); builtins-module resolvable names
(custom builtins modules supplying `__doc__` 0.25/0.75
refused); genuine-builtins reorder (removing and
reinserting the identical `abs` leaving identity,
fingerprint, and gate verdict unchanged);
genuine-builtins entry shape (module entry versus
`vars(builtins)` dict entry refused with step-14
speeds differing, same-shape entries admitted);
absent builtins entry (entry deleted after creation
staying absent through execution and refused against
a module entry at step-14 speeds differing,
absent-versus-absent admitted, the absent shape also
binding without dynamic globals access and for a
custom captured dict); slot
discovery (a live slot hidden by
`Cls.__slots__ = ()` reassignment still binding);
callback-free subclass payloads (bytearray/bytes
`__bytes__` overrides and an array `typecode` property
at zero calls across derivation, stored payloads
distinguishing); fingerprint builtin receivers (a
temporary `dict.get` receiver swap refused); float
sign of zero (float-subclass `-0.0`/`0.0` refused, a
temporary exact-float sign swap refused); memoryview
state (a writable view and a read-only view over equal
bytes refused; offset-0 and offset-1 views over equal
bytes refused with step-14 speeds differing,
same-offset views admitted; a whole-buffer view over
a bytearray subclass with a raising `__len__`
admitted at offset 0 with zero callbacks and a
same-policy pair evaluating, a sliced subclass view
refusing; format/readonly/shape/strides/itemsize/
offset and the buffer object binding in both paths);
exception-table binding (handler-target swap with
identical bytecode refused); mapping-proxy
backing alias (`[D, proxy(D)]` and `[D, proxy(D.copy())]`
carrying different identities with a walker writing
through `D` and reading through the proxy refused);
globals lookup behavior (a `__missing__` globals
subclass refusing the identity at both rates, custom
`__builtins__` dict and module supplying `RATE`
refused at step-14 speeds differing, genuine builtins
resolution deriving identically before and after
execution with the entry absent throughout); container
subclass state (list subclass `.rate` refused at
step-14 speeds differing; dict/tuple/slot subclass
state distinguishing; a set subclass instance
refusing as a mutable set); metaclass callbacks (a dict key
whose class carries a counting metaclass `__eq__`
deriving digest and fingerprint with the counter at 0,
distinct stored values still distinguishing); globals key callbacks (a
counting `str` subclass as a factory's global key
refusing the identity with `__hash__`/`__eq__` counters
at 0, the exact-`str` factory deriving, a stateful
subclass dict key binding its instance state without its
`__hash__` running); receipt lookup substitution (a receipt
subclass whose stored key's hash changed after insertion
with `__missing__` returning the expected digest refused
as malformed with `__missing__` never invoked, stored
pairs read through base-class items iteration);
mapping-proxy traversal (a dict subclass `items()`
override wrapped in `MappingProxyType` left uncalled by
identity derivation, distinct stored values still
distinguishing); live-callable identity (a factory
consuming a mutated global into the live walker's
closure on its live call and returning a clean walker
later refused with step-14 speeds differing; an
initialization mutation restored after step 14 and a
mid-run mutate-and-restore both refused with the
restored state in place; a genuinely stateful walker
whose closure counter advances during its own
invocations admitted);
snapshot key discipline (a receipt storing a wrong digest
under a plain key and the expected digest under a
same-text subclass key with a different hash refused as
malformed instead of collapsing, a hash-raising key and a
1,200-deep tuple key refusing without exceptions escaping
the gate); iterative, non-mutating identity
traversal (a 600-deep container deriving without
`RecursionError`, a self-referential container terminating
on the stdlib sequence path, a `__dict__`-property counter
never incremented with the identity refused instead, a
counting `__repr__` never invoked, and a
`TextIOWrapper` over a counting `BytesIO` subclass refused
unread with the property counter at 0); executed identity
bound after initialization (a changed-role factory adding
`SPEED` to the counterpart's module during initialization,
and a mutation during the run itself, each refused with
step-14 speeds differing under the declared digest);
actual
timing class reconstructed from the capture streams (a
delayed execution under a synchronous key refused, a
declared delayed pair admitted, deleted or tampered timing
evidence refused, a label-only relabel to synchronous
refused under both synchronous and delayed keys, capture
streams forged synchronous refused, deleted capture streams
refused, horizon-boundary relabels refused
`latency_class_not_established` — horizon-1 observation-lag
relabel and honest pair, horizon-2 actuation-lag relabel —
with a uniquely-establishing horizon-21 boundary pair
admitted); blank and malformed fresh-state digests refused;
and clean refusal on forged
captures (NaN in an extra or legitimate manifest field, an
omitted action-stream digest paired with a malformed stream,
and a malformed stream under a present digest — all refuse
with named reasons, never exceptions, including with the
other slot absent); the
external-crossing fixed-action class; missing/errored/absent arms
as recorded missing pairs, with missing slots collected before
validation (both-absent and invalid-plus-absent orders);
duplicate arm names, including an errored duplicate whose
failed slot and duplicate reason are preserved in the
denominator; the T19 handoff row shape (allowlisted fields
only, no denominator field, null candidate outcome, missing
count preserved, duplicate detail carried in the
`arm_missing:candidate:duplicate_arm` reason); gate-level
metric bounds on the evaluator's
real schema fields (negative/NaN/string co-occupancy, zero and
over-duration completion times, valid boundary values passing
the bounds validator, and huge-integer/boolean values refusing
cleanly without raising, including with the other slot absent);
inconsistent denominators; and the runtime plan's bound
pair-key subset.
