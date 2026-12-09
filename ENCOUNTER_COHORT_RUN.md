# Run a predeclared cohort

After creating same-design encounter plans for separately recorded rooms, freeze
the exact cohort before exploring policy outcomes. Bind local trace and plan
files explicitly at execution:

```sh
opg encounter-cohort-plan first-plan.json second-plan.json > cohort.json
opg encounter-cohort-run cohort.json \
  --recording first.jsonl first-plan.json \
  --recording second.jsonl second-plan.json > cohort-result.json
```

The runner checks all plan identities, trace bytes, and selected starts before
running any policies. It never infers paths from JSON or silently excludes a
missing/mismatched recording. Input argument order does not change results.
The result carries hashes, design, paired rows and descriptive summaries, not
raw recordings, participant IDs, or local paths.

Each recording's own mean is computed across its selected ticks. The cohort
mean gives those recording means equal weight: a recording with ten selected
ticks does not count more than one with a single tick. The displayed count of
selected ticks is not a sample size for inference. Different trace hashes
do not establish independent data or representative sampling. These are fresh
kinematic comparisons, not evidence of real physical contact or safety.
