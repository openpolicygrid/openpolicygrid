# Run a matched external-policy comparison

From a source checkout on a POSIX machine:

```sh
python -m examples.generate_policy_comparison comparison-output
```

Use a new output directory. The example writes the exact seeded scenario
and comparison plan first. It then starts two separate local bridge
processes, each with fresh simulation state and the same stopped
pedestrian policy. The baseline car brakes; the candidate approaches and
then brakes based on its observed position. Both are deterministic demonstration
policies, not trained or safe controllers. Examine `comparison.json` for the
candidate-minus-baseline changes, or inspect `baseline.json` and
`candidate.json` for the completed arm receipts. This example demonstrates a
difference in kinematic progress, not a meaningful performance ranking.

To use your own trusted model, have its parent process launch the
[`policy-offline` bridge](POLICY_OFFLINE.md) once per arm, reply over the
private pipes, and write distinct receipt paths. Keep the same
[predeclared plan](POLICY_PLAN.md), scenario, and fixed counterpart. Use
[`opg policy-compare`](POLICY_COMPARE.md) only after collecting both results.
Identical starts do not imply identical later observations once the policies
take different actions. Controller labels are merely declarations.

A failure may leave partial artifacts but does not write a successful
comparison. Retry in a different directory. The example does not infer,
launch, or fetch external model code and does not use a live room, browser,
CARLA, or a network listener.
