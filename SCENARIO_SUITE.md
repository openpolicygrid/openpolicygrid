# Compare policies across named crosswalk situations

A seeded study varies the same start generator. A scenario suite instead declares
separate situations, the exact starts and horizon, and the policy intervention
before running any trials. Inspect, edit or share the manifest separately from
the report.

```sh
# Hold the walker policy fixed and compare cars.
python -m opg.scenario_suite example --role car --baseline yield --candidate assertive --walker gap > car-suite.json
python -m opg.scenario_suite run car-suite.json > car-report.json

# Hold the car policy fixed and compare walkers.
python -m opg.scenario_suite example --role walker --baseline gap --candidate walk --car yield > walker-suite.json
python -m opg.scenario_suite run walker-suite.json > walker-report.json
```

The examples use the same seed and horizon in all four cases. The starts, not
the seed, define the differences:

| Case | Declared situation |
| --- | --- |
| `early-pedestrian` | The pedestrian has already entered; the car starts distant and at rest. |
| `late-pedestrian` | The pedestrian is well behind the curb while the car approaches with speed. |
| `close-ambiguous` | The car is close and slow; the pedestrian starts just before the curb. |
| `occupied-approach` | The car approaches at speed with a pedestrian already in the crossing. |

The `opg.scenario-suite.v1` manifest uses the same concrete scenario fields as
`opg.evaluate`. The inner scenario schema uses `"source":{"kind":"seeded"}` for
non-trace scenarios, but the outer `origin` explicitly identifies these starts
as designed fixtures, not samples. Trial arms reset to the same initial pose,
goal and horizon per case. Keep the car in the eastbound lane west of the
crosswalk and heading within 22.5° of east; keep the pedestrian within the
crosswalk’s x-span, at or before the far curb. The loader rejects repeated
actor starts (even if seed, name or horizon changes), duplicate IDs, unknown
fields, trace-sourced scenarios, and policy choices for the wrong role. `run`
does not take policy overrides: change the manifest to make a different design.

The report embeds the complete design and case definitions, a SHA-256 over
canonical JSON (key order and whitespace do not affect it; not a signature
or source-code hash), both arms’ metrics, and candidate-minus-baseline metrics
per case. A reaction witness requires the unchanged controller's first
different action to come after the intervention and to follow an observed
difference in the changed actor's state. Cases with no witness are still
included in all summary denominators. Compare completion and proxy overlap
side by side: both arms can complete even if one incurs a proxy overlap.

These are small, deterministic, **designed kinematic fixtures** using built-in
controllers, not a representative dataset. Counts are descriptive, not
confidence intervals or a generalization claim. Overlap and clearance are
geometry proxies; they do not verify CARLA dynamics, physical contact, or road
safety.
