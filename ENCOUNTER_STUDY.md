# Repeat a paired comparison across recorded encounters

After recording a local kinematic room, use the catalog to find usable
snapshots. Freeze explicitly selected ticks and policy settings before
looking at comparison outcomes, then use the same trace with that plan:

```sh
opg encounter-catalog session.jsonl
# Replace 24,72 with two eligible ticks from this recording.
opg encounter-plan session.jsonl --at 24,72 --role walker --baseline gap \
  --candidate walk --fixed yield --seed 7 --ticks 100 > plan.json
opg encounter-study session.jsonl plan.json > report.json
```

The runner validates the schema, recording SHA-256 and every selected
scenario hash and eligibility before any policy runs. A mismatch rejects
the entire study; it does not drop cases or emit partial JSON. For each
selected state, both controllers decide afresh in each arm. Only the
intervention role's policy changes; the other policy's **actions** are
free to differ in response. The recorded commands do not control the
reruns.

The report embeds the plan and its canonical JSON SHA-256, the arm
metrics and deltas per tick, and the comparison configuration and result
digests; for bundled policies these are compatible with a single
`opg encounter --tick` using the same settings. A reaction witness requires that the fixed policy first acts
differently after the intervention's actions diverge and observes a
different counterpart state. Missing a witness does not establish that
the policy never reacts. Digests help compare inputs and outputs; they
are not signatures or a fingerprint of the installed code.

Aggregates are descriptive comparisons across the supplied cases, not
confidence intervals. Ticks from one encounter can be strongly
correlated, and manual or proximity-ranked selection can be biased.
Do not treat them as independent starts, a representative sample, or
evidence of physical contact or real-world safety. This path uses the kinematic
backend only.

Plans with a declarative candidate produce `opg.encounter-study.v2`. The
runner verifies the embedded policy's interpreter version, digest, identity,
and role before any comparisons. Only the changed role can use a rule table,
and it is instantiated afresh for each rerun. Comparison configuration
digests include the interpreter version and candidate digest. No policy file,
code import, or network call is needed to execute the saved plan.
