# Fit and inspect a tiny policy from scripted local recordings

From the source checkout:

```sh
python -m examples.generate_decision_reference NEW_DIR
```

Use a new directory. This command opens three short-lived IPv4 loopback
rooms, one at a time. It uses the real kinematic Room, observation-receipt
endpoint, action queue and simulation step. The fixture advances the clock
one step at a time instead of relying on wall-clock timing. A scripted car
moves when the scoped observation contains no peer and brakes when the
scripted pedestrian joins. Neither role is a human or browser controller.

Two recordings train a deterministic decision stump and a constant-action
baseline. A third recording stays wholly in holdout. Each recording
contributes 24 fresh actions with server-issued observations. The fit does
not read holdout data. The report separates action MSE on the saved holdout
from a new simulation started at one independently specified seeded state.
Both fitted arms in that simulation see the same per-role scope and face
the same bundled pedestrian policy. Their observations may diverge after
they act.

The reference usually gives near-zero held-out error for the stump because
the teacher is deliberately simple, but even that arm does not complete the
crossing in the specified fresh scenario. A lower imitation error does not
establish useful policy behavior, generalization or safety. No CARLA
connection or real browser input is involved.

The output contains three raw local traces, three sanitized issued exports,
the split, model fit, fresh scenario, score and a completion manifest with
SHA-256 checksums of the ten artifacts. The raw traces still contain local
simulator actor identifiers and should not be shared as sanitized data.
Recording IDs are generated anew on each run, so the trace, split and
fit hashes need not be byte-identical across independent runs. Each
manifest covers only its own run and does not establish authenticity.
An interrupted run can leave a partial directory without its completion
manifest. The command never overwrites an existing directory or file.
