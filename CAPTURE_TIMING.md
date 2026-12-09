# Rank sensitivity to counterpart timing at captured starts

Use two or more independently verified private capture cases with the same
target role and offline horizon. First freeze which cases, bundled policies,
and simulated delay levels to compare:

```sh
opg capture-timing-design timing-design.json ./case-a ./case-b \
  --role car --baseline yield --candidate assertive --fixed gap --delays 0 3 6
opg capture-timing-study timing-design.json ./case-a ./case-b > timing-study.json
```

The study re-verifies the exact declared cases before running anything. Case
directory order does not matter. A missing, replaced, or corrupted case fails
the entire study, not just one row. The design and report use digests instead
of filesystem paths. Neither writes back to the private case directories.

## What changes, and what stays fixed

Every run starts fresh from the captured pose, heading, and speed of both
roles, for the same number of simulated ticks. Both target policy variants
run with the same fixed bundled counterpart at every delay level. At zero
delay the ordinary evaluator runs unchanged. At each positive level, only
the counterpart's **actuation** is delayed, by that many simulation ticks;
observation delay is zero. The evaluator applies its existing neutral
warmup behavior before the delayed queue has an action. No recorded commands
or measured room/network latency enter the study.

## Reading the report

The primary measure is the **target role's axis progress fraction**. Its
candidate-minus-baseline difference fixes the order within each case and
delay. Differences within an absolute `1e-9` are ties. A strict reversal
requires opposite, non-tied orders at zero delay and the given delay, on
the **same case**. The summary counts stable ranks, strict reversals, and
ties separately. Each reversal fraction divides by all complete cases at
that level, including ties. The per-case differences and min, mean, and max
describe the selected cohort; no cases are silently excluded.

A null result is valid: it means no strict reversal was observed at the
tested starts and levels. The converse means a chosen kinematic metric was
sensitive to the chosen artificial lag. Neither establishes overall policy
quality, human responses, generalization, or road safety.
