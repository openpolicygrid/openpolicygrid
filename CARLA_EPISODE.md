# Bounded episodes with an injected CARLA adapter

`opg.carla_episode.run_carla_episode(plan, engine_factory=..., car_policy=...,
walker_policy=..., exclusive_world=True)` is a Python integration API, not
a CLI that connects to a simulator. Pass a validated CARLA episode plan and a
trusted factory accepting its normalized `adapter_config`. The returned
engine must follow `CarlaEngine`'s interface. Its constructor is responsible
for cleaning up if it raises before returning an engine.

Only use this with a dedicated world and explicitly acknowledge sole tick
ownership. Frame checks detect some violations; they do not acquire an
exclusive lock or prove there are no competing clients. The engine must own
the actors it spawns and restore settings and remove its resources on
`close()`. If the adapter exposes `cleanup_status`, it must report `complete`
after closing; unknown or unconfirmed cleanup prevents a completed report.
Adapters without that attribute are reported as `not_reported`. If closing
raises or the adapter cannot confirm cleanup, `EpisodeCleanupError` retains
the underlying `episode_error` (if any) and `cleanup_error` as attributes for
local debugging. Otherwise the original episode failure is re-raised.

The first native tick primes the actor snapshot using neutral controls. It is
reported separately and is **not** a policy step or scored toward a goal.
The runner takes both role observations from the same native frame, then
validates and applies the two actions together for the next frame. Each
trusted callback gets its own copy: own pose, opposite pose only within 22 m,
road geometry, observed trial tick and native frame. Yaw is radians and speed
is m/s; native actor IDs are not sent to callbacks. Invalid actions, missing
actors and native frame jumps stop the episode. The first-goal counters
track only the planned geometric target and in-corridor position; this is
not a physical safety metric. Final poses come from the last checked frame
and omit native actor IDs. The horizon counts policy steps, not wall-clock
time, and reaching a goal does not terminate the run early.

Timeouts are cooperative checks before and after calls, including a final check
after cleanup. A teardown that returns after the deadline does not yield a
completed report. These checks cannot preempt a blocking callback, CARLA RPC,
or teardown. Keep callback and RPC deadlines bounded independently. This
workflow does not interpret collision callbacks
or certify the absence of contact. Focused tests use an injected fake only;
a real CARLA episode, browser acceptance and physics remain unvalidated.
