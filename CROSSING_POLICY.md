# Compare two local crossing policies

Freeze two `opg.rules.v1` car rule tables into a plan, then execute the plan:

```sh
opg crossing-policy-plan plan.json --seed 13 --baseline baseline-car.json --candidate candidate-car.json
opg crossing-policy-run plan.json ./policy-comparison
```

From the source checkout, try the bundled examples:

```sh
python -m opg crossing-policy-plan plan.json --seed 13 --baseline examples/car_rule_policy.json --candidate examples/crossing_reactive_car.json
python -m opg crossing-policy-run plan.json policy-comparison
```

The runner reads the frozen plan, not the original spec paths. Both arms use
the same seeded poses, independently joined car and walker sessions, and a
90-tick measurement window. The walker always requests constant forward
motion. Each car rule table is compiled fresh and sees only scoped car
observations. Only the local kinematic server is started. No browser, external
policy executable, or remote service is used.

Both sessions submit their initial actions explicitly. After that, at most one
action is submitted for the next tick per fresh observation. Each accepted
submission is checked against the scored trace, the scoped observation recorded
by the room, and the decision produced by replaying the frozen car rule table
(or constant walker action). The applied actions are also replayed through the
kinematic engine to check every scored pose. Short holds of an acknowledged
action are allowed and counted separately; the runner never fills the queue
with stale policy decisions. At least 90% of ticks in **each role and arm**
must have fresh commands, including the explicit first action. Room fallback,
unexplained actions, wrong poses, short runs, and strict interruptions fail the
comparison. An authorized default rule action in the rule table is not the
room's missing-command fallback.

The private output contains the archived `plan.json` and `live-start.json`,
`baseline/` and `candidate/` with each trace, receipt, termination and verified
run manifest, plus `crossing-policy-run.json` referencing both manifests.
Each manifest binds its arm's spec, plan, and artifacts by digest, names the
other arm, and reports scored progress, fresh command and hold counts, and
actual car command changes. The strict room may write a small suffix while
stopping. It is part of the clean receipt, but not part of the scored window.
On failure, diagnostic files may remain without a comparison summary.

These are unsigned local consistency checks on editable artifacts, not proof
of controller identity or a certificate that someone else executed a
particular policy. A held command is not a fresh decision. The results do not
establish human behavior or real-world road safety.
