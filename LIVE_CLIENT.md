# Write a live controller

`opg.client.LiveClient` lets a separate Python process run a car or pedestrian
policy in an existing local room. It uses only the documented loopback HTTP
endpoints, not simulator internals. Follow [INSTALL.md](INSTALL.md) to install
the CLI, or replace `opg` below with `python -m opg` from this checkout.
Start the room with an unused trace filename:

```sh
opg server --trace session.jsonl
```

Save this as `my_controller.py` and run `python my_controller.py car` or `python my_controller.py walker`. These deliberately simple commands demonstrate the client; they are not safe crossing policies.

```python
import sys
import time

from opg.client import LiveClient, TickRejected

role = sys.argv[1]
with LiveClient(role) as actor:
    until = time.monotonic() + 5
    while time.monotonic() < until:
        obs = actor.observe()
        if obs["ego"] is not None:
            target = obs["tick"] + 2
            if actor.role == "car":
                action = {"steer": 0, "throttle": 0.25, "brake": 0}
            else:
                action = {"dx": 0, "dy": 1, "speed": 0.75}
            try:
                actor.submit(action, tick=target)
            except TickRejected:
                # Re-observe in the next iteration; do not resend the old tick.
                pass
        time.sleep(0.075)
```

Run your Python controller in a separate terminal from the room. The room
has one slot per role. To work alongside a human controller, open
`http://127.0.0.1:8765` in a browser and join as the opposite role: choose
**Walk** for a Python car, or **Drive a car** for a Python pedestrian. For tests, `mode="manual"` labels a
programmatic controller as manual-mode in the trace; it is not evidence of
human or browser input. Pass `url="http://127.0.0.1:8766"` for a different
local port. The library refuses non-loopback URLs and does not use proxies
or redirects. Use it from trusted local code, one driving loop per client;
do not expose the room publicly or use it to execute untrusted controllers.

- `with LiveClient(role) as actor` joins and attempts release on exit, including
  when the policy raises. For manual lifecycle control, use `join()` and
  `release()`; `actor_id` is the public trace identifier, not a credential.
  `release()` returns false if the actor is already absent or has expired.
- `observe()` gives the latest room tick, ego and nearby states; `ego` is `None` until the first spawn tick.
  Spatially unavailable actors are not in `nearby`.
- `submit(action, tick=...)` asks the room to apply a command within its next
  six ticks. Car actions use `steer`, `throttle`, and `brake`; walker actions
  use `dx`, `dy`, and `speed`. The returned tick is an **acknowledgment**,
  not proof that the action was applied; use the trace for applied evidence.
- `TickRejected` covers stale, too-far-ahead, and duplicate ticks. Observe
  again before scheduling a new action. `LeaseExpired` clears a rejected
  session; you may choose to join again as a new actor. Other HTTP rejections
  expose only the status code, not server-supplied error bodies.
- `RoomTransportError` means a request failed at the transport layer; the
  server may already have received it. The client does not retry automatically.
  After a lost join reply, the slot may stay occupied until the room lease
  expires. After a lost action reply, inspect the room trace or advance to a
  fresh target tick; do not assume the action was rejected. Client-side
  timeouts are for blocking network operations, not a real-time guarantee.
  If context cleanup fails during a body exception, the body exception takes
  precedence; the room can still expire the inactive session.

The room trace records what was applied. After both roles have applied a
command, stop the room with Ctrl-C and run `opg encounter session.jsonl`
for a fresh paired comparison using bundled benchmark policies. This
comparison does not replay your inputs or automatically import your live
controller. To write a trusted custom benchmark policy, see [BENCHMARK.md](BENCHMARK.md).

The integration tests used the kinematic development engine and separate
Python processes over HTTP. They do not validate CARLA physics, real browser
input, input latency, or pedestrian realism. See
[BROWSER_VALIDATION.md](BROWSER_VALIDATION.md) and
[CARLA_VALIDATION.md](CARLA_VALIDATION.md) for those separate gates.
