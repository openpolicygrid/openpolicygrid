# Local request boundary

The room still binds only to IPv4 loopback. HTTP clients must send exactly
one `Host` header naming `127.0.0.1` or `localhost` and the actual port
(the port may be omitted for port 80). Prefer the exact URL printed by the
server.

If an `Origin` header is present, it must match the specific local authority
and use HTTP. Browsers should use the same hostname throughout; switching
between `localhost` and `127.0.0.1` is cross-origin. Local command-line
clients may omit Origin, but not Host. Invalid requests are refused before
reading POST bodies and do not renew a lease or claim a role.

This boundary helps keep web origins separate. It is not participant
authentication, transport encryption, or approval to expose the room
through a proxy, tunnel, or network interface.
