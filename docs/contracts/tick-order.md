# Room v1 tick order

The kinematic room uses a simulation step of 0.05 seconds, a 5-second seat lease, and an inclusive target window of `+1` through `+6` relative to the room tick at acceptance. Admission, observation, command acceptance, and application follow the [room v1 fixture](room-v1-fixture.json).

## Acceptance and application

The HTTP handler and the tick loop serialize acceptance and advancement under the room lock. A request can queue one command per actor for a given target tick. A second command for the same actor and target is rejected and the first stays queued. Once tick `n` advances, the earliest eligible target becomes `n+1`. A late command for `n` is rejected and the recorded frame for `n` remains byte-for-byte intact. The room tick decides eligibility even when acceptance and advancement have the same monotonic clock reading.

At each advance the room checks for expired seats, then chooses one action per remaining actor for tick `n` in this order.

1. `command`: apply the queued action for `n` and remember it as the last command.
2. `hold`: reuse the last command for at most the next two ticks after its application, unless a new command takes precedence.
3. `fallback`: use full brake with zero throttle and steer for the car, and zero direction and speed for the walker. Fallback also covers ticks before an actor's first command.

Manual and policy modes use the same arbitration. The room sends the selected actions to the engine in one step and writes the resulting frame with `applied[actor]`, including the action, source, role, and mode. An accepted `/action` returns the queued target. The applied trace frame provides evidence of which action reached the engine. Leaving or expiring before the target discards that actor's queued command. In strict paired continuity, losing either seat after the start stops the trial.

## Timing evidence

| Quantity | Meaning |
| --- | --- |
| Network arrival | A transport event. Network arrival is unmeasured; the trace timing starts at the room's enqueue clock sample, taken during acceptance. |
| Observed tick | The controller's reported observation tick, or the issued tick from a valid decision receipt. The trace records it as `source_observation_tick` when available. |
| Acceptance tick | The current room tick when the command enters the queue, recorded as `accepted_after_tick`. |
| Target tick | The requested tick in `/action` and echoed as `accepted_tick` in the acknowledgment. |
| Applied tick | The tick on the trace frame where the engine received the selected action. A queued command that reaches dispatch applies at its target tick. |

`enqueue_to_apply_ms` measures elapsed room-clock time from Room enqueue to dispatch, not from network arrival. In the matrix test, tick 2 advances at fake time 100 ms, the walker command is enqueued at 149 ms on that same fake clock, and tick 3 dispatches at 150 ms. A later tick-3 request at the same 150 ms clock reading is stale because the room has already advanced.

## Strict paired start

While staging, `/ready` stores each seat's initial action at tick 0 and lets that seat replace it. `/action` is refused during staging. Advance attempts with fewer than two ready seats leave poses and tick 0 in place. Once both are ready, the next advance applies both staged actions together at tick 1. Each action is recorded as `command` with `accepted_after_tick: 0`. The trial auditor's `paired_start_recorded` result is first-tick evidence only; verified termination and capture eligibility are governed by T10's exit matrix.

## Golden schedule

`tests/test_schedule_contract_matrix.py` checks this nine-tick schedule for all four combinations of manual and policy seats. It compares trace entries with the golden actions and checks the engine receives the same actions in one 0.05-second step per tick.

| Tick | Car | Walker |
| --- | --- | --- |
| 1 | Command: throttle | Fallback: idle |
| 2 | Hold: throttle | Fallback: idle |
| 3 | Hold: throttle | Command: walk |
| 4 | Fallback: brake | Command: walk back |
| 5 | Fallback: brake | Hold: walk back |
| 6 | Command: turn | Hold: walk back |
| 7 | Hold: turn | Fallback: idle |
| 8 | Hold: turn | Fallback: idle |
| 9 | Fallback: brake | Fallback: idle |

The brake and idle actions specify development-room inputs. Emergency-stop performance is outside this evidence.
