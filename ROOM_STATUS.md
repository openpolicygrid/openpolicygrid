# Check a live room

Start a local room in one terminal, then check it from another:

```sh
opg room-status
opg room-status --port 8765 --timeout 2
```

The command reads `GET /status` on literal `127.0.0.1` and prints schema 1
JSON. It does not join a role, send commands, renew a lease, consume actor
tokens, or contact CARLA. The status contains the backend name, last published
`snapshot_tick`, and the car and walker slots:

- **unclaimed:** no current actor owns the slot. This is not a reservation or
  proof that a subsequent join or backend spawn will succeed.
- **joining:** an actor claims the slot, but that actor is not yet visible in
  the last published frame.
- **active:** a currently registered actor was present in the last published
  frame. This does not say the controller is connected, sending commands, or
  producing anything beyond fallback. Expired slots become unclaimed only
  when the room's tick cleanup releases them.

Claimed slots expose only mode (`manual` or `policy`); no actor identifiers,
tokens, positions, queued actions, or backend exceptions are returned. The
room state is `starting` before the first published tick and `running` once
it has published one, unless the stop signal is set. These are point-in-time
labels, not a health probe or a guarantee that the simulation clock is
advancing. Compare multiple samples if you want to observe tick progress.
Like all room traffic, this is for trusted local development only.

The CLI exits 0 on a valid starting or running response, 1 if it sees a
structured stopped response, or 2 for connection failures and incompatible
responses. The HTTP listener may already be gone on shutdown, so a polling
client is not guaranteed to see the stopped state.
