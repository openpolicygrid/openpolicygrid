# Compare two completed external-policy runs

First [declare the experiment](POLICY_PLAN.md), then run the two separately
started controllers under the **same** plan, labeling the run with `--arm
baseline` or `--arm candidate` when it starts. Both get the same held-fixed
bundled counterpart, the same exact starting scenario, and the same observation
wire contract. Observations may diverge once behavior differs.

```sh
opg policy-compare plan.json baseline-result.json candidate-result.json
```

The filenames do not label the arms; the tool reads that assignment from each
completed result. Exit 0 means both results match the plan and the report
includes raw outcomes and candidate-minus-baseline differences. Completion-time
difference is null if either run did not reach that goal. Exit 1 reports
missing arms (omit unavailable results from the command) and emits no deltas
or partial scores. Exit 2 refuses invalid, duplicate, stale, or mismatched
results. A failed controller run does not become a score, and an unplanned
legacy result cannot be used as an arm. The tool does not run policies.

This is a descriptive comparison of one kinematic starting state, not a
claim of a statistically reliable advantage. Controller names are operator
declarations; matching documents do not verify who ran the controller, what
code they ran, independence, physical contact, or safety.
