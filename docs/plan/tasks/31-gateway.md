# T31 · Provide a gateway without exposing the local preview server

**Accountable:** Platform engineer · **Wave:** 10 · **Requires:** T08, T09, T10, T30  
**Workstation:** Isolated dev deployment; no publicly reachable service in design phase  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_gateway/; tests/arena/test_gateway.py  
**Read first:** PROTOCOL.md; LOOPBACK.md; role scope in T08; 03-UPSTREAM.md U5

## Implementation decision and sequence

Separate external gateway from loopback room. Proposed API: POST /v1/rooms/{id}/seat-grants (authenticated invitation exchange); WebSocket /v1/rooms/{id}/session for bounded action+state; GET /v1/runs/{id}/summary for explicitly permitted derived result. Room egress is a private, authenticated bridge with explicit role, no generic HTTP proxy. No endpoint accepts executable, script, filesystem path, URL-to-fetch or model upload. TLS at managed ingress; no invite tokens in URLs/logs. Preserve local v1 behavior unchanged. Return unsupported mode before reserving seat. One room per scoped worker; fail closed if bridge scope mismatches.

## Verification

New: `python3 -m unittest discover -s tests/arena -p test_gateway.py`. Contract tests assert seat-scoped streams, unauthenticated rejection, body limits, unsupported versions, private raw traces never served, loopback origin tests still passing.

**Merge evidence:** A browser or policy can join through documented protected endpoint, receives no other role's actions or private world endpoint, and cannot reach simulator RPC. No new ingress to the local server.

**Do not proceed / out of scope:** No exposure via port forwarding a v0.75 room, shared-account seat file or arbitrary upstream target; no mandatory WebRTC/video.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
