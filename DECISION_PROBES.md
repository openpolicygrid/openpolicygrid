# Diagnose a frozen policy in the closed loop

For the car reference, build a fit and scenario using
[DECISION_REFERENCE.md](DECISION_REFERENCE.md), then run:

```sh
opg decision-probes output/fit.json output/scenario.json \
  --fixed gap --extended-ticks 240 --peer-variant walk \
  --include-scripted-teacher > probes.json
```

The command also supports pedestrian fits, but the optional scripted teacher
is strictly car-only. That control reproduces the reference script's decision:
brake if a scoped peer is present, or apply throttle 0.65 otherwise. It is not
assumed to be the teacher for any other recording. The baseline and frozen
stump always run; the teacher is only included by explicit request.

All arms reset from the same configured poses and seed and respond to fresh
kinematic feedback. The original-horizon run holds the default peer fixed
(`gap` walker or `yield` car unless overridden). The extended-horizon
variant changes only the horizon, and the peer variant changes only the
opposite bundled controller at the original horizon. They aren't combined.
Every horizon is bounded to 2,000 simulated steps. Configure these contrasts
before interpreting results; the command never loads training or holdout rows.

The report keeps normal per-arm progress, individual goal timing or timeout,
and geometric overlap metrics. Only the stump emits bounded decision records:
the zero-based pre-step observation tick, selected input feature, its chosen
leaf, peer visibility, bounded command, and visible actors' speeds. Missing
peer speed is null, never evidence of a stationary peer. Source traces,
actor identifiers and local paths aren't included.

If the scripted control stalls too, don't attribute the failure solely to
fitting. A short horizon, changed opposite policy, or scoped observations can
all change the outcome. Contrasts are diagnostics, not significance, contact,
or driving-safety measurements. No CARLA or browser run is involved.
