# Measure live-room timing

Run a local room and attach one or two clients as described in the README. Quit
the room normally before reading the trace, so buffered ticks are flushed.

```sh
python -m opg.server --trace session.jsonl
# After a run and graceful shutdown:
python -m opg.timing session.jsonl
```

New room traces add `timing_schema: 1` without replacing the existing trace
schema. The first tick has no previous-interval sample. Record a new run if a
trace predates this metadata.

- **Wall tick interval:** elapsed between starts of consecutive room ticks.
  This is independent of the configured simulator step (50 ms).
- **Enqueue-to-apply:** elapsed between accepting a command into the server
  queue and dispatching that tick's action batch to the engine. It includes
  intentional scheduling to a future tick. It does not measure browser
  keypress-to-effect, request transit, physics time or rendering.
- **Applied tick counts:** `new` means a queued command was dispatched,
  `held` reuses the last command, and `watchdog` uses the role's fallback.
  A hold can be planned when a client sends less often than the room ticks.
  None of these counts alone measures dropped packets or missed deadlines.

Latency is shown per role/mode and per actor ID; `n` is the sample count.
The report uses the arithmetic median for p50, nearest rank for p95, and the
maximum. Empty latency groups have null percentiles. Actor tokens are not
written to the trace. When comparing runs, record hardware, simulator
backend, client cadence and target-tick offset alongside the summary.

The automated timing integration test uses a real local HTTP connection and
runs the analyzer CLI on the resulting trace. It does not exercise a browser
or real CARLA and does not establish a production latency target.
