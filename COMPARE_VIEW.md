# Compare two simulated rollouts offline

From the OpenPolicyGrid folder, save a kinematic scenario and write a new standalone HTML file:

```sh
python -m opg.evaluate example --seed 7 > scenario.json
python -m opg.compare_view scenario.json car-comparison.html
python -m opg.compare_view scenario.json pedestrian-comparison.html --role walker --baseline gap --candidate walk --car yield
```

Open the resulting HTML file in a browser. No live room, network, CDN, or additional Python dependency is needed to view it. The exporter does not overwrite an existing file. The car intervention holds the pedestrian policy fixed (`--walker`); the pedestrian intervention holds the car fixed (`--car`). These commands accept the built-in policies only.

Both panels restart from the same initial state and use the same scale and timeline. Drag the shared scrubber or use **Play** to see movement and commands for both roles. **Show policy difference** jumps to the observation immediately before the first differing command. **Show later response** is available only when the fixed controller's first differing command follows that policy difference and it observed different states of the changed actor. Seed 7 with the command above gives a pedestrian policy difference at action tick 1 and a later car action difference at tick 135 after observing tick 134. The timeline displays pre-action frames; the summary includes the last completed simulation step and therefore covers the full horizon.

The summaries show per-role completion and axis progress, geometric proxy overlap, minimum signed point-to-car-proxy clearance, and center-based crossing co-occupancy. These are kinematic diagnostics, not CARLA dynamics, physical contact, or a road-safety result. An imported manifest can reuse a state via `python -m opg.evaluate export`, but both trials always run fresh policies: the tool does not reuse recorded actions, replay the original event, or infer human intent.
