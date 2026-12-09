# Paired policy studies

Use a declared set of crosswalk seeds so you can see how often an effect
appears rather than reporting one handpicked encounter. The command runs the
existing closed-loop evaluator twice on each seed: same initial state, same
tick horizon, same policy for the other role. Nothing is replayed between arms.

```sh
# Vary the car. Keep the walker policy fixed.
python -m opg.study --seeds 0 1 2 3 4 5 6 7 --role car \
  --baseline yield --candidate assertive --walker gap > car-study.json

# Vary the walker. Keep the car policy fixed.
python -m opg.study --seeds 0 1 2 3 4 5 6 7 --role walker \
  --baseline gap --candidate walk --car yield > walker-study.json
```

Defaults use the shown policies and 400 simulated ticks (20 simulated
seconds). Use `--ticks` to set a different horizon before running. Seeds must
be distinct unsigned 32-bit integers. The report retains every seed in the
supplied order and includes the concrete starting state. The suite accepts
only the built-in reference policies. See [BENCHMARK.md](BENCHMARK.md) for
single-pair studies, trusted custom policies, and trace-state evaluation.

## Reading the report

- Every pair includes baseline and candidate metrics, differences (candidate
  minus baseline), and the first tick where the intervened policy issued a
  different action. Dual completion is 1 only if both actors reach their
  goals by the horizon. Axis progress is a maximum fraction per role; it
  does not prove goal completion or route adherence.
- The summary gives each arm's mean, the mean paired difference, and counts
  of positive, negative, and zero differences. A positive value is not
  universally better: more progress and more overlap have different meanings.
- A **reaction witness** requires the unchanged policy's first different
  action to follow the changed policy's first different action and to see a
  different counterpart state. The witness rate divides by **all** declared
  seeds, including pairs with no changed action or no witnessed response by
  the horizon. A witness is not an outcome improvement, and no witness is
  not proof a longer horizon could not reveal one.

Declare seeds, policies, horizon, and metrics before the runs you will report,
and keep a separate set of seeds for development if you tune anything. Archive
the report with the source revision and runtime. The seeds vary starts in one
toy scenario family; small samples and narrow scenario variation do not
justify population-level conclusions. The report is descriptive and does not
compute confidence intervals, significance, or a leaderboard score.
Approximate overlap counts geometric events and center co-occupancy measures
time in the same center zone. Neither measures physical contact or road safety;
physics contact is unavailable and these runs are not live CARLA validation.
