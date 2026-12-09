# Audit a Room trace before reading too much into it

Use the read-only trace auditor before exporting an encounter or interpreting a collision callback:

```sh
python -m opg.trace_audit path/to/trace.jsonl
# stdin is also supported, preserving the exact input bytes:
python -m opg.trace_audit - < path/to/trace.jsonl
```

The tool prints a JSON report. Exit status **0** means the recorded rows are structurally usable for this audit, **1** means the report found a contradiction or invalid structure, and **2** means the input could not be opened/read or the invocation was invalid. It does not connect to the Room or CARLA, rewrite input, or run a policy. The SHA-256 covers the **exact supplied bytes**, including malformed rows, and is a comparison fingerprint, not a signature or chain-of-custody proof. The report contains counts, fixed diagnostic codes, and line numbers; it does not copy actor IDs, actions, paths, tokens, or arbitrary strings from the trace. The original trace can still contain private data.

- **Structure:** Valid schema-1 header, Room ticks from 1 without gaps, matching frame/backend/road, finite actor state, unique role/actor IDs, and stable CARLA actor IDs for continuously present Room participants. Where commands were recorded, the tool checks identity, source, role action bounds, fallback controls, and whether the action holds for the two-tick window after the matching command unless replaced by a fresh command.
- **Command provenance:** `internally_consistent` refers only to the supplied claims. `partial` or `unknown` means the trace lacks metadata or observations needed to check it. Early schema-1 Room traces omitted the action role and command acceptance tick; those are reported as unknown rather than retroactively supplied. Timing estimates still belong to the separate timing analysis.
- **Events:** Kinematic overlaps are geometry proxies, not contact. Known event types are checked against their backend; new types are counted as unrecognized without echoing their names. A CARLA callback is linked to its **sensor frame**, not the frame where it was collected. Late callbacks may legitimately refer to actors that have since left. If the sensor frame or its identifying fields were not recorded, the source link remains unknown. Callback drops and invalid events are evidence of incomplete contact data.
- **Limits:** There is no verified end-of-recording or per-frame contact-delivery marker. Consecutive ticks, an empty event list, and a matching input hash cannot prove that recording finished, contact never happened, or physical behavior is correct. A structurally usable trace need not contain an exportable encounter (e.g. CARLA or an unpaired Room session). Reported controller modes do not prove that independent clients or a human were present. Neither browser behavior nor CARLA physics can be verified by this audit.

The reader streams the trace and caps displayed findings at 100, but retains compact source-frame/actor links for late CARLA callback audit. Very large CARLA recordings can therefore require memory proportional to the recorded frames.
