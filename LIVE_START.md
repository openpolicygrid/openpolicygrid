# Configure a live crosswalk start

Generate a local configuration and start a **kinematic** room:

```sh
opg live-start-example > near-crosswalk.json
opg server --live-start near-crosswalk.json --trace near-crosswalk.jsonl
```

The file is a UTF-8 JSON object up to 4 KiB. It has exactly three fields:
`schema` must be `opg.live-start.v1`, and `car` and `walker` each contain exactly
four finite numbers: `x`, `y`, `yaw`, and `speed`. Coordinates are in metres,
yaw in radians, and speed in metres per second. The existing kinematic
coordinate and speed limits and canonical goals apply. This does not change
the road, goals, policies, or timestep. This option cannot be used with CARLA.

Each role spawns or respawns at its configured pose when that role joins.
The room does not synchronize joins or freeze one actor until the other
arrives. Motion and normal fallback actions may already have advanced a pose
or changed speed by the first observation. Repeating a config repeats spawn
settings, not trajectories.

The configured room records the normalized settings and their SHA-256 in the
trace manifest without the input filename. Integer and float spellings with
the same normalized value (including signed zero) identify the same settings.
For a fresh paired comparison, save a capture ticket and use
[`opg capture-study`](CAPTURE_STUDY.md) on the exact recorded frame, not on the
configured spawn poses. The kinematic room is not a physics or safety benchmark.
