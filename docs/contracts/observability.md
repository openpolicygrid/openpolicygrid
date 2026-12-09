# What a v1 controller can observe

The crosswalk pilot uses numeric state as the common input for car and walker
controllers. The room and its adapters supply the reported positions directly.

| Surface | Data and intended use |
| --- | --- |
| Research truth and trace | Keep full simulator state, raw actor IDs, trace frames and applied actions, and study goals in the private research workflow. |
| Role-scoped decision input | The v1 policy request carries the controlled actor (`ego`), zero or one opposite-role actor (`nearby`), and road geometry, along with the wire envelope. |
| Human schematic | The browser draws a top-down view from scoped state for the seated operator or from `/world` for the local spectator. Keep the schematic, its pixels, and the spectator feed out of the agent stream. |
| Optional future sensors | Disabled in v1. RGB, LiDAR, learned pose estimates, and occlusion modelling each require separate capability, version, and calibration gates. |

The local `/world` route exposes the broader room snapshot to permitted
local same-origin requests without a seat token. The stdio allowlist
constrains the policy request payload; it does not make `/world`
unavailable on the workstation. Keeping the spectator feed out of a study
controller's inputs is therefore an operator rule, not a payload-schema
guarantee.

## Scope and coordinates

Both roles use the same map axes. Position `x` and `y` are in metres. The road
runs along x and the crossing spans it along y. Yaw is measured in radians from +x
toward +y, and `speed` is in m/s. `road.half_width` is measured along y,
`road.crossing_half_width` along x, and `road.crossing_x` locates the crossing
centre along x. The kinematic room uses road centre y = 0. The wire permits
`road.center_y` where the source supplies it.

The opt-in CARLA projection subtracts the planned crossing x and road centre y
from the reported positions, so `crossing_x` and `center_y` are zero in the
projected road. Axis directions, yaw, speed, and the widths stay the same. A
native frame number is adapter metadata. The request carries the decision
`tick`, and the wire omits native frame metadata. See [the CARLA projection](../../CARLA_OBSERVATION.md).

The producer includes the opposite-role peer when the planar centre-to-centre
distance `hypot(peer.x - ego.x, peer.y - ego.y)` is **at most 22 m**, including
exactly 22 m and zero distance. This is a range test without line-of-sight or
occlusion checks. The CARLA adapter validates the range of a supplied peer. The
stdio projector consumes the already-scoped list and does no distance filtering.
An empty `nearby` means no peer was observed. The peer may be absent or outside
the range, so the controller cannot infer a clear road.

## Room response and controller request

The authenticated room `/observation` response keeps `ego.id` for seat binding
and excludes IDs from `nearby`. When ego is missing from the current snapshot,
the response has only `tick`, `ego: null`, and `nearby: []`. The bridge requires
a valid ego pose before sending a request. An ego-present response also carries
`road` and may include an `observation_receipt` when receipts are enabled and the
room is out of staging. See [the room v1 fixture](room-v1-fixture.json).

The public examples below describe the private `opg.policy-stdio.v1` stream.
In both roles, its allowlist excludes raw actor IDs, credentials, observation
receipts, unrestricted world state, trace data, hidden goals, and visual or
sensor payloads. Pose and road values must be finite JSON numbers in
`[-(2^53 - 1), 2^53 - 1]`, excluding booleans. `request_id` and `tick` are
integers with lower bounds of 1 and 0 respectively and the same upper bound. See
[the policy input schema](../../POLICY_INPUT.md).

### Car

The car gets its own pose and a walker pose at the inclusive boundary, in the
kinematic map frame described above. If the walker is unobserved, `nearby` is
empty. The request contains only the listed fields and optional `road.center_y`.

```json
{
  "schema": "opg.policy-stdio.v1",
  "type": "observation",
  "request_id": 1,
  "tick": 0,
  "role": "car",
  "ego": {"role": "car", "x": -15, "y": -2, "yaw": 0.1, "speed": 2},
  "nearby": [{"role": "walker", "x": 7, "y": -2, "yaw": 1.5, "speed": 0.75}],
  "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
}
```

### Walker

The walker gets its own pose and the car pose in the same map frame. If the car
is unobserved, `nearby` is empty. The same field restrictions apply with the
roles reversed.

```json
{
  "schema": "opg.policy-stdio.v1",
  "type": "observation",
  "request_id": 1,
  "tick": 0,
  "role": "walker",
  "ego": {"role": "walker", "x": 7, "y": -2, "yaw": 1.5, "speed": 0.75},
  "nearby": [{"role": "car", "x": -15, "y": -2, "yaw": 0.1, "speed": 2}],
  "road": {"half_width": 4, "crossing_x": 0, "crossing_half_width": 1.6}
}
```

## Controller-side derivations

`opg.policy_input.observation_vector` uses this order without normalization.

```text
ego.x, ego.y, ego.yaw, ego.speed, peer.x, peer.y, peer.yaw, peer.speed, peer.visible
```

With an unobserved peer, the four peer values and the mask are zero. With an
observed peer, the mask is 1 even if both actors have identical poses or the
peer has an all-zero pose. Road geometry stays in the request outside the vector.

The optional [policy raster](../../POLICY_RASTER.md) is a controller-side
sketch of already-reported actor centres on a finite grid. A blank cell means
no centre was marked there. The raster supplies no camera samples or extra
visibility information and is derived after receiving the numeric request.
