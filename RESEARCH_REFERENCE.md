# Offline research reference

From the source checkout with Python 3.10 or newer, run:

```sh
python -m examples.generate_research_reference research-output
```

Use a new output directory whose parent exists. No additional package, server,
browser, account, network, or hardware is needed. An existing output directory
is refused.

| File | Purpose |
| --- | --- |
| `early-walk.jsonl`, `slow-walk.jsonl` | Two 12-tick fixture recordings from the kinematic engine under distinct scripted commands. Not live sessions, and no wall-clock timing. |
| `early-walk.plan.json`, `slow-walk.plan.json` | Declared ticks and matched policy settings, tied to the exact source recording. |
| `cohort.plan.json`, `cohort.report.json` | Fresh policy comparisons from those recorded states, weighting each recording equally despite different tick counts. |
| `timing-factorial.json` | A separate seeded experiment with neither delay, observation delay only, actuation delay only, and both. Both policies stay fixed. The report includes the combined effect minus the two individual effects. |
| `manifest.json` | SHA-256 for each other file, computed over exact file bytes. These hashes check identity, not authenticity. |

The cohort asks what changes if the pedestrian policy changes from a recorded
starting state. The timing study uses generated starting states and asks what
changes when one role gets delayed observations or actions. It does not read
the fixture traces. Both are small, descriptive kinematic examples. Neither
validates browser input, wall-clock latency, CARLA physics, traffic safety,
or statistical independence.
