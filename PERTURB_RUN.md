# Compare a captured start with declared simulated offsets

Freeze the offsets before looking at the rollout, then run a saved stump
with the same bundled peer policy in the baseline and every derivative:

```sh
opg perturb-plan trace.jsonl capture-ticket.json \
  --offset walker.y=25 --offset walker.y=-25 --ticks 120 > perturb-plan.json
opg perturb-run trace.jsonl capture-ticket.json perturb-plan.json fit.json \
  --fixed gap --arm stump > perturb-result.json
```

The runner re-verifies the original trace/ticket binding and every derived
state before invoking either controller. It resets the world and both
controllers for each arm; it does not reuse the recorded actions. The
unmodified capture runs once. The tested role comes from the fit and
`--fixed` names the other role's bundled policy (e.g. `gap` for a tested car,
`yield` for a tested pedestrian). Use `--arm constant` to test the separately
fitted constant-action policy instead.

Each result reports the tested role's first applied action, the horizon,
whether both reached their configured goals, and per-role first goal ticks
or the horizon where the result was censored. For every derivative the
one-based earliest different applied action is compared to the baseline.
A `null` divergence tick means **no tested-role action difference through
the reported horizon**, not that positions or outcomes were unchanged.
A change at tick 1 is immediate sensitivity; later changes are closed-loop
divergence, not automatically evidence of a direct effect on the initial
decision. No policy is retrained or selected using these outcomes.

The offsets and their outcomes are synthetic, even though the baseline
state is bound to an exact recording. The kinematic model does not establish
physical contact, driving safety, learned generalization, or human behavior.
