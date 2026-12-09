# Check a local room before joining

```sh
opg room-check --port 8765 --expect-paired --expected-role walker
```

With no expectations, this checks the room's protocol and displays its phase
and slots. Use `--expect-paired` to require paired-start mode, and
`--expected-role car|walker` to require that a role appears unclaimed.
A starting, staging, or running room may be compatible with these checks.
The command never joins, renews a lease, checks an invitation, or guarantees
admission. It contacts only literal `127.0.0.1` via read-only GET requests,
with a shared two-second deadline by default (`--timeout` accepts up to 10
seconds).

It compares `/protocol`, `/status` and `/trial-status`, bracketing the phase
read with two status snapshots. If those observations disagree, retry; even
consistent snapshots do not reserve a seat or establish readiness after the
check completes. Older builds that lack one of these contracts are explicitly
reported as unsupported. The JSON contains only validated status fields and
fixed diagnostic codes.

- Exit 0: compatible; requested checks held at the sampled snapshots.
- Exit 1: mismatch, stopped, or inconclusive. See `reason`.
- Exit 2: unavailable or unsupported room, or invalid command arguments.
