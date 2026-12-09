# Declare a recorded-encounter study

Decide which moments to compare before seeing the new policy outcomes. Inspect
the recording or run [encounter discovery](ENCOUNTER_CATALOG.md), then write a
plan from explicit positive, ascending, distinct ticks:

```sh
opg encounter-plan session.jsonl --at 24,72 --role walker \
  --baseline gap --candidate walk --fixed yield --seed 7 --ticks 100 > plan.json
opg encounter-study session.jsonl plan.json > study.json
```

Use actual eligible ticks for your recording. Each selected frame must be
an exportable, pre-goal kinematic state with both actors present and commands
already applied from both current actors while paired. The tool rejects a missing
or ineligible selection rather than silently dropping it. A plan permits 1–32
starts. It stores a hash of the exact trace bytes and a scenario hash for each
start, along with roles, bundled policy names, seed, and horizon. No policies run
during plan creation, and no recorded inputs enter the fresh comparison.

Keep the plan with the exact trace. A trace change, including JSON formatting
alone, changes its hash. A hash is not a signature or proof that the recording
is authentic. The fixed role uses the same policy in both arms, not necessarily
the same actions. Starts from the same recording can be correlated; explicit or
catalog-guided selection does not make them representative of real encounters.

## Opt-in declarative candidate

Replace `--candidate NAME` with `--candidate-spec RULES.json` to compare a
[declarative policy](POLICY_SPEC.md). Choose one flag, not both:

```sh
opg encounter-plan session.jsonl --at 24,72 --role walker --baseline gap \
  --candidate-spec examples/walker_rule_policy.json --fixed yield > plan.json
```

This emits `opg.encounter-plan.v2` with the validated rules, interpreter
version, and canonical policy digest embedded; the source filename is not
stored and the original rules file is not needed to rerun. The baseline and
fixed counterpart must still be bundled policies. Bundled-only plans are
unchanged.
