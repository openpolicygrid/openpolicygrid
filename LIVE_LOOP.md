# Connect a trusted Python policy to a live room

Use `run_live_policy` when you already have a local Python decision function
and want the client to handle room polling, target ticks, and role release.
Start a loopback room with a new trace file:

```sh
opg server --trace loop-session.jsonl --receipt loop-stop.json
```

Save this example as `my_policy.py`, then run `python my_policy.py car` or
`python my_policy.py walker`. Start a second copy with the opposite role or
join that role in the browser. The commands below move the prototype actors;
they are not safe crossing policies.

```python
import sys
from dataclasses import asdict

from opg.live_loop import run_live_policy

role = sys.argv[1]

def decide(observation):
    ego = observation["ego"]
    if role == "car":
        moving = ego["x"] < 12
        return {"steer": 0, "throttle": 0.25 if moving else 0,
                "brake": 0 if moving else 1}
    return {"dx": 0, "dy": 1, "speed": 0.75 if ego["y"] < 5 else 0}

stats = run_live_policy(role, decide, seconds=5, lead_ticks=2)
print(asdict(stats))
```

The callback receives a fresh actor-scoped `LiveClient.observe()` dictionary
with a present `ego`, plus `nearby`, `road` and `tick`. It is called at most
once on each observed ready tick. Intermediate ticks can be missed; nothing
is synthesized to fill the gaps. Return the usual role action dictionary to
schedule it or `None` to withhold a command. Withholding is not a guaranteed
stop: the room may still apply a queued command or briefly hold the previous
one. The default target is two simulated ticks ahead of the observation; choose
`lead_ticks` from 1 to 6, and a poll interval in `(0, 1]` seconds. The room may
still reject a late or already-used target. The helper waits for a newer
observation and never retries that target or an ambiguous transport failure.

Duration is required to be positive and bounded (at most one hour, 30 seconds
by default). Optionally pass a `threading.Event` from your application to stop
the loop. The deadline and event are cooperative: they do not interrupt an
in-flight request or callback. Socket operations use the configured timeout,
and the helper discards an action returned after the deadline or stop request.
Run only trusted callbacks that return promptly. After a confirmed join,
the context attempts to release the role when the loop stops or fails. If
the room admitted the join but its reply was lost, the client has no token
and cannot release the role. An unreleased role can expire by lease only
while the room continues ticking. The helper never silently rejoins the role.

On normal exit, `LiveLoopStats.reason` is `deadline` or `stop_requested`.
The result contains client-side counts and elapsed seconds, including join and
release overhead. `accepted` means the room acknowledged a request, not that
an actor moved. Use the local JSONL trace and `opg timing loop-session.jsonl`
for applied-command evidence. Use `opg encounter loop-session.jsonl` for a
fresh bundled-policy comparison if both roles applied a command; it does not
reuse your live callback. This helper uses literal `http://127.0.0.1` only
(pass `url` for a different local port) and does not load code from a network
location. Local tests verify kinematic room interaction, not real-time input,
physical contact, CARLA behavior, or safety.
