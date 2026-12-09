# Compare matched saved CARLA sessions

Choose and record tolerances before reviewing policy outcomes. Then use two
complete CARLA session result files prepared for the same episode plan:

```sh
opg carla-compare plan.json baseline.json candidate.json --role car \
  --start-position-tolerance 0.10 --start-yaw-tolerance 0.02 \
  --start-speed-tolerance 0.10
```

The read-only command starts no simulator and executes no policy. Each arm
must pass the offline episode consistency checker, including a contiguous
native frame chain, an exact plan digest, and recorded complete cleanup.
Absolute native frame numbers may differ between sessions. The reported map
and client/server builds must match; the unchanged participant must have the
same declared policy label, and the changed participant distinct labels.

The gate checks each recorded post-prime ego state: planar distance in
metres, shortest angular distance in radians, and absolute speed difference
in metres per second. Each role must independently meet all three explicit
inclusive tolerances. Bounds are 0–1 m, 0–0.25 rad and 0–1 m/s; use zero for
exact numeric agreement. The state lacks elevation, hidden simulator state,
history, and physical contact evidence. Matching measured starts does not
prove determinism, code equivalence or controller identity.

Exit 0 (`comparable`) reports saved first 2D goal-threshold ticks and
candidate-minus-baseline differences. A threshold not reached in one arm
has a null difference, not zero. Exit 1 (`not_comparable`) gives reasons
without comparative metrics. Invalid or incomplete evidence exits 2.
These are descriptive saved-state outcomes, not crossing success, safety,
significance, authenticity, or validation on a live simulator.
