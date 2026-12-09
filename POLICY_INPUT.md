# Model inputs for the private policy bridge

`opg policy-input car` or `opg policy-input walker` prints the field and unit
contract for a private `opg.policy-stdio.v1` JSONL exchange. Add `--example` for a
synthetic observation and the corresponding ordered vector.

Position is in metres, yaw in radians, and speed in metres per second. Tick
is an integer simulation step index, not elapsed wall-clock time. The stated
pose and road number bounds are wire bounds, not plausible operating ranges or
recommended training scales. Stdio observations contain only one controlled
actor and, optionally, one opposite-role actor. In the live room that peer is
only visible within the room's 22 m radius. An empty list cannot distinguish
an absent actor from an out-of-range actor. It does not reveal past or full
world state. `road.center_y` is optional on the wire.

To map an already-decoded observation to numbers in Python, use:

```python
from opg.policy_input import VECTOR_ORDER, observation_vector

features = observation_vector(observation)
```

`VECTOR_ORDER` is ego x, y, yaw, speed; peer x, y, yaw, speed; peer visibility.
An absent peer uses four zeroes and mask 0; a visible peer uses its current
pose and mask 1. There is no interpolation or last-known state, and no joint
normalization, inference, model validation, or performance guarantee.
Actor identifiers and credentials are not model features. Road geometry
remains available separately in the request; it is not included in this vector.
See [POLICY_STDIO.md](POLICY_STDIO.md) for the one-request-per-response protocol.
