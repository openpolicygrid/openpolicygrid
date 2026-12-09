# T05 · Freeze the local seat and tick contract

**Accountable:** Protocol engineer · **Wave:** 1 · **Requires:** T01  
**Workstation:** Local Linux stdlib, no live network beyond loopback  
**Exclusive write scope** (repository-relative; proposed if absent): docs/contracts/room-v1-fixture.json; tests/test_room_contract_snapshot.py  
**Read first:** PROTOCOL.md; opg/server.py::protocol; opg/client.py; tests/test_protocol.py

## Implementation decision and sequence

Generate a scrubbed discovery fixture from protocol(), not from guesses. Record literal loopback scope, fixed DT=.05 s, lease=5 s, hold=2 ticks and the advertised future window. Car fields steer/throttle/brake, walker dx/dy/speed; bounds from protocol, reject booleans and nonfinite values. Split discovery, seat admission, observation, command acceptance and observed application. Ack means queued, not used. Preserve existing v1 wire; compare required fields, not dictionary order. Consumers reject unsupported major versions before joining.

## Verification

Existing: `python3 -m unittest discover -s tests -p test_protocol.py`. New: same command with test_room_contract_snapshot.py; cover missing capability, optional extra field, unknown major and moved target tick.

**Merge evidence:** A client can decide compatibility without acquiring a lease. A queued then interrupted command is not counted as an applied one.

**Do not proceed / out of scope:** Do not enlarge the tick window to hide latency; network and local clocks are different domains.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
