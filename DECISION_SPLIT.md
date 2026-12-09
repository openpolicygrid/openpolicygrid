# Group issued decisions by recording

Make a scoped export for the same role from each completed recording, then
choose whole recordings for each partition:

```sh
opg issued-export first.jsonl --role car > first-issued.json
opg issued-export second.jsonl --role car > second-issued.json
opg decision-split --train first-issued.json --holdout second-issued.json > split.json
```

Repeat either flag for more recordings (at most 24 total). Each export must
contain usable rows and use the same explicit role. Exports that hit the row
cap are refused. The manifest records canonical export hashes, declared exact
trace-byte hashes, and retained row counts, never input paths or copied rows.
Reordering the inputs within a partition does not change the manifest.

Reusing an identical declared trace hash anywhere is an error. This does not
detect re-encoded or edited copies, establish independent sampling, authenticate
the source, or certify what a person saw. Keep the original traces and exports
privately if you need to check their provenance. No training, inference, or
evaluation is performed.
