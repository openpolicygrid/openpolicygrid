# Run the local crosswalk demo

From the project directory, run this one command with Python 3.10+:

```sh
python -m opg.local_demo demo-output
```

Use a new output directory for each run. The process starts the existing
development room on an operating-system-selected loopback port, drives the
car via a **scripted manual-mode HTTP client**, runs a pedestrian policy in a
separate Python process, and shuts down the room after flushing its trace.
Nothing is hosted publicly. The demo needs no account, CARLA installation,
browser engine, or external network.

To reverse the live roles or choose which policy is swapped in the **fresh**
paired comparison:

```sh
python -m opg.local_demo walker-output --manual-role walker
python -m opg.local_demo compare-walker-output --manual-role car --compare-role walker
```

By default the paired comparison replaces the policy for the role that was
under scripted manual control. The live role assignment and the evaluation
intervention are separate choices.

| File | Contents |
| --- | --- |
| `trace.jsonl` | Actual local room states and applied commands, without actor login tokens. |
| `encounter.json` | Trace hash, chosen initial state, comparison settings, and fresh paired evaluation. |
| `playback.html` | Standalone playback of recorded states. Open locally in a browser; it does not evaluate new policies. |

The automatic selection uses the first eligible frame after both actors have
applied a command while paired. Neither fresh comparison run replays original
controls. Live scheduling can shift from run to run; reuse the same trace
and configuration to reproduce the paired result.

This is an integration demo, **not human keyboard/browser input, CARLA
physics, or a physical safety test**. A policy-response witness may or may not
occur for a given encounter. See [BROWSER_VALIDATION.md](BROWSER_VALIDATION.md)
for genuine browser verification and [CARLA_VALIDATION.md](CARLA_VALIDATION.md)
for the separate physics track.
