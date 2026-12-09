# Reconstruct decision pairs from a local recording

```sh
opg decision-export session.jsonl --role car --limit 1000 > decisions.json
```

Use a completed schema-1 **kinematic** room trace. The report includes only
fresh applied commands with a usable, explicitly client-reported
`source_observation_tick`. It reconstructs poses from the saved source frame:
the same actor must still own the same role, and the nearby list contains
only the counterpart if within 22 metres. Held and fallback commands, legacy
commands without provenance, tick-zero/missing frames, continuity gaps,
changed actors, invalid rows, and rows beyond the output cap are counted
as exclusions. `--role` filters those rows and counts. Results are in trace
tick and role order. Input is capped at 64 MiB (64 KiB per line); output
defaults to 1,000 pairs and is limited to 5,000. Structural defects or
incomplete lines refuse the trace.

The source tick is **client-reported**. Features are
**reconstructed from the trace**, not the exact payload served to a client
and not what a human actually saw. For example, a role joining or leaving
within a tick can affect the live context. The export does not establish
controller identity, causal perception, ground-truth training labels, or
run completeness; use an independent clean-stop receipt if needed. It does
not export actor IDs, recording IDs, credentials, paths, or raw trace
records. Poses and actions are still research data; review before sharing.
