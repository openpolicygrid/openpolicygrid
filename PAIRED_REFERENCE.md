# One-command paired local trial

From the checkout on a POSIX system:

```sh
python -m examples.generate_paired_reference paired-output
```

Use a new directory. Optionally pass `--live-start FILE` for validated
kinematic starting poses. The room listens on an automatically assigned
loopback port. Two independent bundled declarative policy processes explicitly
submit their initial actions and then run their own control loops.

The command saves the first eligible capture ticket it receives while the room
is live. This can be later than tick 1. After clean shutdown,
`opg trial-audit` checks that both explicit actions were applied at simulation
tick 1 and verifies the unsigned receipt. Separately, `opg capture-study`
verifies the exact ticketed frame and runs a new pedestrian-policy comparison
from it. It does not replay either recorded controller.

The output contains `trace.jsonl`, `receipt.json`, `capture-ticket.json`,
`trial-audit.json`, `capture-study.json`, and a `manifest.json` of SHA-256
digests for the other five files. The trace is the scripted experiment's
local record; keep it private if needed. No credentials, source paths, or
process logs are exported. The digests identify bytes, not signatures.
A run with failed or missing evidence does not produce a completed bundle.

This exercises real local loopback HTTP and the kinematic development
engine, not human controls, real browser input, CARLA, or road safety.
The simulation start is synchronized, but recordings are not byte-identical
across runs: identity, wall-clock scheduling and ticket arrival can vary.
