# Find a usable encounter tick

Use a finished, loopback **kinematic** room trace:

```sh
opg encounter-catalog session.jsonl --limit 10 > candidates.json
opg encounter session.jsonl --tick 65 --role walker --baseline gap --candidate walk --car yield
```

Replace `65` with a candidate's `tick`. If you used custom `--seed` or
`--ticks`, pass the same values to both commands. The trace SHA-256 and
candidate scenario SHA-256 should match the fresh comparison's corresponding
fields. The corresponding checkout module is `python -m opg.encounter_catalog`.

Each candidate must be an exportable pre-goal state after both currently
paired actors have had a command applied during that same pairing. Neutral
commands count; a held command is not a new command. Ranking uses ascending
distance between actor centers, with earlier ticks breaking exact ties. The
report includes each center's membership in the crosswalk rectangle, both
roles' first command ticks in the pairing, and which roles had commands applied
at the candidate tick. The command reads the trace sequentially and retains
only the requested top candidates (1 to 100). A valid but unpaired trace can
produce an empty list.

Nearby ticks may represent the same event and are not independent
experiments. This catalog is an exploratory shortlist, not a representative
or held-out evaluation set. Center distance and rectangle membership are
not collision, clearance between vehicle bodies, road safety, or evidence of
a meaningful interaction. The catalog neither runs policies nor reuses
recorded actions in a fresh comparison.
