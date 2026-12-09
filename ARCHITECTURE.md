# Initial design decisions

- **Physics stays upstream.** The toy backend is for protocol tests only; validate the CARLA adapter against a live dedicated instance before making claims about contact or driving behavior.
- **One clock and one contract.** The server applies tick-tagged input. Human, scripted, and learned clients use the same role-specific limits. Missed inputs are recorded separately from policy choices.
- **Playback is not a benchmark.** A recording plays back what happened; a test resets from a documented configuration and runs both participants as reactive actors. Keep backend/map versions, exact initial state, controller versions, and applied actions in future scenario manifests.
- **Score both safety and progress.** A policy that blocks indefinitely shouldn't win simply because it never collided. Compare both conflict and successful crossings/timeouts, and flag action delays. Use paired starts and swap one role at a time.
- **A local viewer is not a fair competitive observation boundary.** The local spectator endpoint is open. For scored runs, separate spectator access and give people and policies comparable observations.
- **Gate the next milestone on real integration.** Check configured spawn poses, road coordinate alignment, a single synchronous tick owner, and contact reporting with a live CARLA world. Defer accounts, rankings, untrusted code uploads, and high-fidelity video.
