# Package a saved practice trial

Download a capture ticket while the paired room is running, then stop the room
cleanly to finish its trace and receipt. Run the fresh comparison once:

```sh
opg capture-study practice/trace.jsonl ticket.json --role walker \
  --baseline gap --candidate walk --fixed yield > capture-study.json
opg paired-pack practice/trace.jsonl practice/receipt.json ticket.json capture-study.json packed
opg paired-verify packed
```

`paired-pack` uses the four explicit files unchanged, derives the paired-start
audit, and verifies all bindings before creating the new output directory.
It does not rerun policies or accept an existing output directory. Files must
be bounded regular files reached without symlinks or parent traversal;
the output parent must already exist. Failed validation emits a short
structured reason, not paths or input contents. Exit 0 means packed, 1
means refused, and 2 means unavailable.

The resulting format also works with `opg paired-series` for matched
study designs. Keep these bundles private: they include the original trace.
Digests prove local byte consistency, not who controlled the roles, whether
input came from a browser, or whether results reflect physical behavior.
