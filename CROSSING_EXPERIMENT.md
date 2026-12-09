# Matched scripted crossing experiment

```sh
opg crossing-experiment ./crossing-run --seed 13
```

Use a new output directory on a POSIX host. The command starts two short-lived
kinematic rooms, one after the other, on ephemeral loopback ports. Each room
contains two independently joined, authenticated **local scripted sessions**.
The runner starts no browser, external policy process or remote service.

Both rooms use the same seeded starting poses and fixed 90-tick (4.5 seconds of
simulation) measurement window. The walker requests the same constant forward
movement in both. Only the car intervention changes: one applies constant
brake, the other requests constant throttle. These are simulator inputs for a
reference comparison, not recommended driving behavior.

A completed comparison requires a verified paired start, the same exact
declared spawn configuration, both original sessions and the declared applied
actions throughout the measured window, a clean receipt, and a graceful
strict-mode termination. Exact matching commands held by the room are
accepted; fallback actions are not. Actor departure, lease expiry, a short
recording, or inconsistent evidence fails the comparison. A few recorded
ticks can follow the scoring window while the server is stopping. Both
metrics always use only the same first 90 ticks plus the declared spawn state.

Successful output:

- `crossing-experiment.json`: the seed, horizon, difference in car progress,
  and SHA-256 references to both run manifests.
- `live-start.json`: the common starting poses; both the canonical
  configuration digest and the exact file digest are recorded.
- `brake/` and `proceed/`: each contains `trace.jsonl`, `receipt.json`,
  `termination.json`, and `run.json`. The run manifest binds exact artifact
  digests, identifies the named counterpart and its trace digest, and records
  both scripts' declared actions and the fixed-window outcome measures.

The run can leave local diagnostic files behind without a comparison summary
if it fails. Use a new output directory for the next attempt. These are
unsigned local files, not proof of a controller's identity. The center
distance is sampled, not a clearance or collision guarantee. This reference
experiment makes no human causal inference or real-world road safety claim.
