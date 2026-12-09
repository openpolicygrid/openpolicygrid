# Guarded CARLA session command

`opg carla-run PLAN --car-spec FILE --walker-spec FILE` validates a native-map
episode plan and two local declarative rule specifications. That default path
does not import CARLA, connect to a simulator, or write a result. Its JSON
includes the exact normalized plan and rule SHA-256 fingerprints, not the input
paths. Rules receive the map-relative scoped observations described in
[CARLA_POLICIES.md](CARLA_POLICIES.md).

## Explicit local execution contract

The command also accepts `--execute --exclusive-world --placement-reviewed
--result NEW_FILE` together for a future operator-controlled run. The optional
`--port N` defaults to 2000; the address is fixed to `127.0.0.1`. The input
checks and a new writable destination check precede the only client/world
lookup. A publication race never overwrites an existing file. The output
filesystem must support hard links, and the result directory must be trusted
and local. The owner-only staging file is removed on normal exit and attempted
on failure; after abrupt termination it may still require local cleanup.

The operator's acknowledgments cover a dedicated world with no competing tick
owner and manual review of both placements, ground support, clearance and
geometry. Those facts are not established by the command. Metadata checks use
the same world subsequently given to the existing session adapter. The command
does not load or reload maps, configure a traffic manager, destroy foreign
actors, or retry a failed episode. The existing adapter owns only its spawned
actors and temporarily applies and verifies restoration of the synchronous
clock settings.

The plan bounds ticks and supplies a cooperative time budget; per-RPC timeouts
are capped at three seconds and initially limited by remaining time. These
limits are not hard process deadlines. A status of `inconclusive` (exit 1)
does not distinguish a refused metadata gate, interrupted transport, a frame
fault, unverified restoration, or inability to publish a verified result.
Do not assume the world is reusable after an inconclusive or interrupted run.
Ordinary refusal before an attempted execution exits 2. A successful execution
exits 0 with `session_recorded` and writes a session result suitable for
[`opg carla-episode-check`](CARLA_EPISODE_CHECK.md). The declared policy labels
are the specification digests, not proof of authorship or external identity.
Neither command establishes physical behavior, contact, or live acceptance.
This entry point was tested with injected fakes only; no native run was made.
