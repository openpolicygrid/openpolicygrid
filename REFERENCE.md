# Local reference: two live Python policies to verified evidence

Run from the source checkout with Python 3.10+ on Linux or macOS. Use an unused
output directory with an existing parent. For the verifier, use a path without
symlink components:

```sh
python -m examples.generate_reference reference-output
python -m opg receipt reference-output/local/trace.jsonl reference-output/local/stop.json
python -m opg evidence-verify reference-output/shareable
```

The example starts a kinematic Room on an automatically selected loopback port.
It launches a separate Python process for each role using [the live-loop
helper](LIVE_LOOP.md), requires a trace tick where **both** roles applied new
commands, and stops the Room cleanly. It uses that tick's state, **not its
recorded actions**, as the start of a fresh walker-policy comparison. Both
diagnostics and the visual comparison use that same start and built-in
counterfactual policies; neither is an evaluation of the original live
callbacks.

| Output | Use |
| --- | --- |
| `local/trace.jsonl` and `local/stop.json` | Local recorded states and commands, plus the unsigned clean-stop receipt. |
| `local/walker-comparison.html` | Open locally for side-by-side fresh simulations. This is not a playback of the original event. |
| `shareable/` | Sanitized trace, timing, comparison and clean-stop reports and their integrity manifest. Review reports before sharing; only this directory is designed for handoff. |

The receipt checks trace bytes and tick count against the unsigned stop
statement. The evidence verifier checks named report bytes against the unsigned
manifest, not the underlying raw trace. A hash is not anonymity, a signature,
or a claim of sensor completeness.

Live scheduling and source ticks may vary between runs. Save the trace if you
want to reproduce exactly the same paired start. The command does not upload
anything, fetch dependencies, or need an account or browser. The actors are
scripted test policies, not humans or safe policies. This example does not
verify browser controls, CARLA physics, physical contacts, or road safety.
