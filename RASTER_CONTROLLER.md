# Run a controller using a synthetic occupancy sketch

The same example can drive a live local role or a fresh offline scenario.
It converts only the scoped v1 observation into the
[controller-side raster](POLICY_RASTER.md). It holds when its peer is absent,
outside the grid, or marked near the center; otherwise it issues a small
forward command. It is a deliberately simple stand-in, not a trained model
or recommended driving policy.

From the checkout, start an ordinary local room and run the opposite role
in a browser or a separate local controller:

```sh
python -m opg server --trace raster-room.jsonl
python -m examples.raster_controller live car
```

For an offline run, create a scenario and choose a result filename that does
not exist:

```sh
python -m opg evaluate example --seed 7 --ticks 40 > raster-scenario.json
python -m examples.raster_controller offline car raster-scenario.json raster-result.json
```

The example starts only the corresponding fixed OpenPolicyGrid bridge and
replies over private POSIX pipes. Both modes use the same action function.
Live scheduling and offline stepping differ, so this is not a guarantee of
identical trajectories. The bridge still uses the v1 protocol; the adapter
does not add wire fields.

For matched studies, record the adapter schema shown by
`python -m examples.raster_controller --help` and fingerprint the source bytes
of `examples/raster_controller.py` and `opg/policy_raster.py` (for example,
with SHA-256). Record any changed model/dependency configuration separately.
Those are operator declarations, not authenticated authorship or attestation.
The raster depicts supplied actor centers, not a camera image, visibility
model, obstacle clearance, or evidence of physical contact or safety.
