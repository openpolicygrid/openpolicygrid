# Compare external policies across predeclared scenarios

Use [individual policy plans](POLICY_PLAN.md) to declare one matched comparison per exact scenario.
Before running either arm, freeze 2–24 such plans as a suite. Every plan must have the same controlled
role, fixed peer, two labels, horizon, runner, and wire version, and identify a different scenario digest.
Seeds may repeat if the scenarios genuinely differ; neither different seeds nor different digests prove
statistical independence.

```sh
opg policy-suite build case-a.plan.json case-b.plan.json > suite.json
```

The manifest records canonical identifiers, not file paths. Run each arm separately using the original
individual plan, as in [the comparison workflow](POLICY_COMPARE.md). Then supply each explicit plan
and all available receipts. Their embedded arm tags, not their filenames or order, determine binding.

```sh
opg policy-suite summarize suite.json \
  --case case-a.plan.json a-baseline.json a-candidate.json \
  --case case-b.plan.json b-baseline.json b-candidate.json
```

The read-only summary verifies those bindings and each receipt. An omitted plan or receipt appears as
missing evidence, not as a good or bad score. If any case is incomplete, the report names missing arms
and withholds all scores (exit 1). Mismatched, duplicate or malformed inputs are invalid (exit 2).
If all arms validate, the report includes a paired result and candidate-minus-baseline changes for
each declared scenario (exit 0); it does not re-execute either controller or pool cases into a claim of
significance. These are kinematic simulation outcomes, not measured physical contact or established
safety. The labels are operator declarations, not authenticated model identities.
