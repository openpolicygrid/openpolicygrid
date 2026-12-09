# Start a local trial on the same simulation tick

```sh
opg server --paired-start --trace paired.jsonl --receipt paired-receipt.json
```

This is opt-in and only for the local kinematic room. Use `--live-start FILE`
if you also want configured spawn poses. An ordinary server starts ticking
immediately, as before.

Open the loopback page in each controller (or use a separate policy process).
Join a role. The map shows staging poses, but the road does not advance.
Choose **Ready with current controls** while holding the desired keys, or
deliberately click with no keys for a neutral brake/stop. The room acknowledges
a latched first action, not a physics result. While staging you can replace
your action by clicking again. You can stage an action before the other role
joins; confirm again if you prefer to see the paired state first. Neither joining nor leaving automatically
accepts a first action. Leaving or lease expiry before release clears both
ready choices; confirm them again. Leaving after release does not reset the trial.

With two current ready roles, the next room heartbeat applies both first
actions at tick 1. There is no earlier simulated frame or fallback action.
This synchronizes first application, not when people pressed keys or later
control latency. Restart the local room to stage another trial. Shut down
normally before analyzing the trace or verifying its optional receipt.

## Python policy handshake

Existing policy loops and examples do not implicitly consent to a trial
start. Use an explicit `LiveClient` handshake from a separate process. For
example, a pedestrian can deliberately start with a forward action:

```python
import time

from opg.client import LiveClient

first_action = {"dx": 0, "dy": 1, "speed": 1}
with LiveClient("walker") as client:
    client.observe()  # Scoped staging pose; also renews this role's lease.
    client.ready(first_action)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        observation = client.observe()  # Keep the lease active while waiting.
        phase = client.trial_status()
        if phase["phase"] == "running":
            break
        if phase["phase"] == "stopped" or not phase["ready"]["walker"]:
            raise RuntimeError("Trial did not start; explicitly confirm again")
        time.sleep(.05)
    else:
        raise TimeoutError("Other role did not confirm readiness")
    # Continue an ordinary policy loop within this same client session.
```

`trial_status()` exposes only mode, phase, tick, and the role readiness bits.
It does not renew a lease. `ready()` uses the joined role's credentials and
takes its ordinary action fields. Sending `submit()` while staging returns a
409; post explicit readiness and wait until release.
