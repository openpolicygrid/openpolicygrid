# Check a candidate CARLA crosswalk before starting

`opg.carla_preflight` validates the config used by `opg.server --carla-config`.
It is offline by default, with no CARLA dependency or network activity:

```sh
python -m opg.carla_preflight crosswalk.json
```

Supply the address of **one CARLA endpoint you are authorized to access** to
check its already loaded map. Install the Python client matching that server
first. A loopback example, for a simulator on the same machine:

```sh
python -m opg.carla_preflight crosswalk.json --host 127.0.0.1 --port 2000 --timeout 3
```

The command does not scan, load maps, change synchronization, spawn actors,
advance the simulator, or set sensor subscriptions. It reads the versions,
map, blueprint library, exact driving-lane waypoints, and map crosswalk metadata.
Version and map mismatches stop inspection before scenery checks.

## Config shape and checks

- `map`: the short name of the map already loaded, e.g. `Town01`.
- `road`: numerical `crossing_x`, `center_y`, `crossing_half_width`, and
  `half_width` in meters. Both half-widths must be positive.
- `car` and `walker` each have a matching-role `blueprint` identifier
  (`vehicle.*` and `walker.pedestrian.*`), a concrete `location` object with
  `x`, `y`, `z` in meters, and optional `yaw` in degrees, defaulting to 0.
  Use surveyed or visually checked positions from your own loaded map.

The reference OPG controller assumes a car approaching the crossing along
positive x and a walker approaching from the negative-y side. The car starts
within the road, before the crossing stripe, with yaw within 20° of +x.
The walker starts outside the road and within the stripe's x bounds.
Live checks match the exact client/server version and map, confirm both actor
blueprints and the car collision sensor blueprint, and query driving lanes
without projecting points to a nearby lane. The car must be on a driving lane
aligned to its yaw at spawn and encounter a +x-aligned driving lane at its
configured crossing x; the walker spawn must not be on a driving lane.
An exact lane lookup is not a ground-support check. A configured car height
outside `[-0.5, +2] m` relative to the returned spawn waypoint is a conservative
`needs_review` diagnostic. Walker ground support remains explicitly
`unverified`: an off-lane query does not prove a usable walking surface.
The lane queries do not establish tapers, route connectivity, or elevation
changes between the two car samples.

The crosswalk metadata check looks for one OpenDRIVE polygon covering sampled
stripe and approach points at plausible elevation (2 m vertical tolerance).
These are conservative point checks, not a full footprint or route check.
If crosswalks are unmapped, malformed, or inconsistent with the sampled points,
inspect the crossing on the actual map rather than inventing coordinates.
See [CARLA's Map API](https://carla.readthedocs.io/en/latest/python_api/#carlamap).

## Report and next step

The tool prints JSON with an overall status and individual check details:

| Status | Exit | Meaning |
| --- | ---: | --- |
| `offline_valid` | 0 | JSON and reference geometry passed. No CARLA API contacted. |
| `live_checks_passed` | 0 | The read-only checks passed on the specified endpoint. |
| `needs_review` | 1 | Required checks didn't fail, but map metadata or spawn elevation warrants review. |
| `failed` | 2 | Config, endpoint, version, map, role blueprint, lane, or RPC blocked the check. |

An individual `unverified` check marks a known limit, not a tested pass.
No status establishes spawn clearance, collision behavior, tick ownership,
wall-clock performance, or safety. Next run the controlled simulator procedure
in [CARLA_VALIDATION.md](CARLA_VALIDATION.md). The repository tests exercise the
CLI and a fake CARLA API; they do not verify a real CARLA server.
