# Predeclare an external policy comparison

Use one scenario for both arms, including the same initial poses, seed,
horizon, scoped observation wire, and opposing bundled policy. Create the
plan before either external controller runs:

```sh
opg policy-plan walker scenario.json --fixed yield \
  --baseline-label current --candidate-label experiment > plan.json
```

Have each trusted controller start the same local pipe bridge with its
assigned arm, saving to a different new output path:

```sh
opg policy-offline walker scenario.json baseline.json --plan plan.json --arm baseline
opg policy-offline walker scenario.json candidate.json --plan plan.json --arm candidate
```

Those commands require a parent that answers observations over the private
stdio pipes; do not type them interactively. Compare the resulting arm
receipts without running the controllers again. The plan hashes the
canonical scenario manifest, not the input file's whitespace. Both arms
start fresh, so later observations can differ once actions diverge.

Only full-horizon completion creates an arm receipt. Refused inputs, missing
replies, and timeouts do not write a completed result. Labels identify the
operator's declarations, not verified model identity or independent
authorship. All outcomes are from a kinematic simulator and are not physical
validation. Without `--plan` and `--arm`, the offline result is unchanged.
