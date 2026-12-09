# Export a local evidence bundle

From the project directory:

```sh
python -m opg.evidence session.jsonl evidence-output
python -m opg.evidence session.jsonl evidence-with-study --timing --encounter walker
python -m opg.evidence session.jsonl evidence-with-stop --receipt stop.json
```

The input is one saved, local Room JSONL file and, optionally, its clean-stop
receipt. Close the recorder first. Use a **new directory** for each bundle;
existing files and directories are not overwritten. Unreadable or
structurally invalid traces are rejected before any bundle is written.
The command does not connect to a running Room, make network requests,
or upload anything.

| File | Contents |
| --- | --- |
| `manifest.json` | Backend, exact input SHA-256, derived-file hashes, optional section status, and explicit evidence gaps. |
| `trace-audit.json` | Structural, provenance, and event counts plus fixed diagnostic codes and their line numbers. |
| `timing-summary.json` | With `--timing` and usable timing rows: server tick intervals and queue-to-dispatch timing aggregated by role and mode. |
| `encounter-comparison.json` | With `--encounter [car\|walker]` and a compatible kinematic snapshot: aggregate metrics, selected source tick, built-in policy labels, and response-witness ticks from fresh paired runs. |
| `clean-stop-verification.json` | With `--receipt FILE`: a derived result showing that the exact trace bytes and tick count match an unsigned local clean-stop receipt. |

The CLI prints the same manifest to stdout. Review its `sections` object:
requested timing may be unavailable for legacy or incomplete telemetry, and
an encounter may be unavailable for CARLA or when no pre-goal paired snapshot
can be selected. These optional gaps are reported rather than reconstructed.
Use `--tick N` with `--encounter` to request a specific kinematic snapshot.
The encounter uses the same built-in comparison as
[`opg.encounter`](BENCHMARK.md), not the original recorded actions.

To request the clean-stop check, first run the Room using
`opg server --trace session.jsonl --receipt stop.json` and shut it down
cleanly. If either input changes during export, or the requested receipt is
missing, malformed, or mismatched, the command fails without leaving a
bundle. If no receipt is requested, the
bundle has no receipt report; this still works for legacy traces. A match
does not authenticate the receipt or prove recording or sensor completeness
or physical behavior.

The raw JSONL and receipt bytes, absolute paths, actor IDs, individual
commands, raw or manifest poses, credentials, environment, and HTML are not
copied into the bundle. The exact trace hash is still a fingerprint for
linking reports, not anonymity or a signature; review derived results before sharing. Timing does
not measure browser event-to-pixel latency. A structurally usable trace does
not establish complete recording, human presence, controller independence,
physical behavior, or the absence of contacts. Kinematic scores and event
counts are diagnostic only, not road-safety evidence.
