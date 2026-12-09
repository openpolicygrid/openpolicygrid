# Export server-issued decision pairs

Start a trusted loopback **kinematic** room with `--decision-receipts`, and
use clients that forward the scoped observation receipt with their action.
Stop the room cleanly before exporting:

```sh
opg issued-export session.jsonl --role walker --limit 1000 > issued-walker.json
```

The report includes the SHA-256 of the exact input trace bytes and only
fresh applied commands whose attached issued observation satisfies the
role, timing, action, geometry and 22 m peer-scope checks. The observation
comes from the attached issued payload, **not** a pose reconstructed from
an earlier trace frame. The export strips actor IDs, credentials, opaque
receipt values, recording IDs and file paths. Observation fields are
`tick`, `ego`, `nearby` and `road`; the report keeps the source and applied
ticks distinct.

The report counts holds, fallbacks, fresh commands without issued
observations, invalid timing, invalid issued observations, invalid actions,
and valid rows excluded after reaching the cap. Legacy or opt-out traces
can produce zero pairs; these commands are not reconstructed as a substitute.
The input is bounded to 64 MiB and 64 KiB per line, and the output to
5,000 rows. The CLI rejects malformed framing and noncontiguous frame
sequences without emitting partial JSON. A cleanly newline-terminated prefix
can still be incomplete; the export does not check a clean-stop receipt.

`server_issued_scoped` describes the trace field, not what a policy used,
what a human saw, who authored an action, or the authenticity of the
recording. These are simulator states, not camera data or ground-truth
behavior-cloning labels. Keep exports local unless you explicitly choose
to share them.
