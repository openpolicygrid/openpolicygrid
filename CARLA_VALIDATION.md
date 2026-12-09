# Verify the CARLA crosswalk

The local tests substitute a fake CARLA API. They check adapter behavior, not CARLA physics, sensor delivery on a real server, or wall-clock performance. This guide is the next validation step; no production or safety claim follows from passing the local tests.

## Set up a dedicated simulator

1. Use a dedicated CARLA world with no other tick owner, Traffic Manager, background traffic, or competing settings client. Record the exact server/client versions, Python version, map, OS and hardware. Install the **same release** of the CARLA Python client that the server runs, using an interpreter supported by that release's wheel. For example, CARLA 0.9.15 wheels go up to Python 3.10; 0.9.16 has Python 3.12 wheels on supported platforms. These are compatibility examples, not versions validated here.
2. Load the intended map before starting the adapter. Configure a real unsignalized crosswalk and two clear spawn poses from that map. The current viewer uses CARLA world x/y directly: select a road parallel to the x axis, with pedestrian travel across it along y. Double-check meters, yaw in degrees in the config, lane and crosswalk alignment, vehicle direction, and walker direction. Never copy unproven coordinates from another map.
3. Save the config using concrete map-specific values: `map` is the loaded short name; `road` has `crossing_x`, `center_y`, `crossing_half_width`, and `half_width`; `car` and `walker` each have `blueprint`, a `location` object (`x`, `y`, `z`), and optional `yaw` in degrees. Record all pre-run settings needed to verify restoration.
4. Start the room and use an unused path for each trace:

   ```sh
   python -m opg.server --carla-host 127.0.0.1 --carla-port 2000 \
     --carla-config crosswalk.json --trace carla-clean.jsonl
   ```

   The adapter turns on synchronous mode with 0.05 s simulated steps. It submits the two controls in a checked synchronous batch without issuing a tick, then pairs one explicit tick with a world snapshot of that frame; frame jumps and mismatches fail the run. The HTTP server listens on loopback; do not expose it publicly.

## Collect evidence

- **Clean crossing:** Open the local browser demo as the car and start `python -m opg.policy walker --seconds 60` in another terminal. Then swap roles for a separate run: browser walker, `python -m opg.policy car --seconds 60`. Confirm from saved states and applied actions that the intended participants control the intended actors in both runs. Use a visually verified pass with separation as the clean fixture; a missing collision event alone cannot certify a clean crossing.
- **Positive control:** In a separate, simulator-only fixture, deliberately overlap the actors via controlled low-speed movement to generate contact. Preserve the trace and independent visual evidence. Check that the attached **car** collision sensor reports contact against the created walker's CARLA ID rather than a roadside object. CARLA may emit multiple events per frame. Preserve them all; the number of callbacks is not a count of distinct encounters. Allow extra ticks after contact before stopping to collect delayed events.
- **Continuity and latency:** Check successive CARLA frames differ by one, compare action/state frame ordering, and report actual tick cadence and input-to-applied latency on this hardware. A 50 ms simulator step is not evidence of 20 Hz in wall time. Verify both roles can leave and rejoin and that the fallback applies when commands stop.
- **Teardown:** Stop the room gracefully. Verify that OPG-owned participants and sensors are gone and that pre-run CARLA settings are restored. Do not reuse a world left in an unknown state after abrupt termination or a network disconnect. For repeatability claims, document your world reload and synchronization procedure, seed, input batching, and repeat tolerance.

## Interpret contact data

`carla_collision_sensor` records the source `sensor_frame`, the CARLA frame at which it was collected (`collected_frame`), and their difference (`late_frames`). It includes the OPG car identifier, both CARLA actor IDs where available, the other actor's type, and the reported impulse vector. Filter against the episode walker's CARLA actor ID if the question is car–walker contact. Never join measured contact to the state by collection frame when it differs from the source frame. This sensor does not measure uninstrumented walker-only contacts.

The callback queues events asynchronously without rewriting prior rows. `carla_sensor_buffer_overflow` or `carla_sensor_invalid_event` indicate incomplete contact telemetry. Even in their absence there is no per-frame delivery watermark, and callbacks may still be pending at shutdown. Treat absent contact as **not observed**, not as a proven negative; mark unknown or missing telemetry separately. Do not turn these traces into safety scores.

Local check (fake API only):

```sh
python -m unittest discover -s tests -p test_carla_engine.py -v
```
