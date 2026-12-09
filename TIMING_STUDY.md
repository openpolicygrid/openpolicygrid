# Synthetic timing study

Compare the same bundled car and pedestrian policies with and without a
simulated observation or actuation delay on exactly one role. Declare all
settings before looking at the outcomes:

```sh
opg timing-study --seeds 1 4 7 --role walker --observation-ticks 2 \
  --actuation-ticks 1 --car yield --walker gap --ticks 400 > timing-study.json
```

The arms start fresh from the same scenario for each seed. They receive
fresh feedback within their respective run; neither follows a recorded
trajectory. Delayed observations read from the simulated history (clamped
to the initial state at startup). A delayed action is applied a fixed number
of simulated steps later. Until the first scheduled action applies, the
affected role brakes or stops. The other role sees and acts on the current
pre-step snapshot without delay. At least one lag must be positive.

The versioned JSON records the seed order, horizon, role, policies, lags,
canonical design hash, and per-seed hashes of the scenario and each result.
Each pair reports progress, joint completion, geometric overlap and
conflict-zone co-occupancy. Differences are delayed minus no delay; the
summary is a descriptive mean of those paired differences. Use distinct
seeds, no more than 32, and up to 128,000 combined arm-steps.

This is an intervention on the kinematic evaluator, not a reproduction of
network or hardware latency. Tick lengths are simulated durations, not
wall-clock measurements. Geometry does not establish physical contact or
safety. The hashes identify reproducible inputs and outputs; they are not
signatures or claims of independent sampling.
