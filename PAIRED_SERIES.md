# Compare several saved paired trials

```sh
opg paired-series FIRST_BUNDLE SECOND_BUNDLE > series.json
```

Supply 2 to 12 completed local paired-reference bundles. Each must pass the
same offline verification as `opg paired-verify`. The simulation
trace, unsigned clean-stop receipt and capture ticket must match exactly; the
chosen capture need not be tick one. All bundles must agree on the intervention
role, baseline and candidate policies, fixed policy, seed, and horizon.
Duplicate trace hashes are rejected.

The command reuses the exact captured initial state from each bundle. It
validates all bindings before any new policy is run. It then performs fresh
offline comparisons and prints a single JSON object containing the cohort plan
and results. Each recording receives equal weight. Input files are not changed;
the output includes no recording paths. It does not replay the live policies
or launch another room.

Interpret the result as a descriptive comparison of selected recorded starts,
not statistically independent sampling. Verification checks local consistency,
not authenticity or the identity of the controller that authored a command.
The simulator is kinematic; the study establishes neither real browser input
nor physical behavior or safety.
