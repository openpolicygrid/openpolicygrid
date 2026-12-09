# T34 · Define latency classes and bounded streaming queues

**Accountable:** Transport engineer · **Wave:** 11 · **Requires:** T09, T31, T32, T33  
**Workstation:** Isolated controlled-latency dev network, two role endpoints  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_transport/; tests/arena/test_flow_control.py  
**Read first:** PROTOCOL.md; TIMING.md; opg/observation_receipts.py; WHATWG WebSockets U5

## Implementation decision and sequence

Use TLS WebSocket for compact v1 role-scoped state and input; browser render clock independent of simulation ticks. Envelope {room,epoch,role,seq,observed_tick,target_tick,payload}, capability-bound role and monotone seq, protocol-level max frame size, one outstanding decision for benchmark adapter. In live mode replace stale unsent state snapshot with newest (queue cap 1); action ACK/rejection and terminal records never silently discarded: bounded reliable lane then disconnect slow consumer on overflow. Drop past actions, don't resimulate history. Ping measures transport RTT, not agent think time; record submission/ack/applied separately. On reconnect issue fresh grant/trial; never splice strict runs. No wait-for-slowest in live mode.

## Verification

New test_flow_control.py using controlled delay, duplicate, fragmentation, stalled reader, disconnect during ack and clock skew. Confirm finite memory and no dead peers stalling tick. Compare observed action and applied sources with T09.

**Merge evidence:** Queues stay bounded at negotiated cap; all lost/rejected actions classified and strict run invalidates on missing evidence. Local lockstep, remote interactive and controlled simulated-delay results labeled separately.

**Do not proceed / out of scope:** No leaderboard comparing arbitrary WAN latency; do not claim TLS solves fairness.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
