# Compare policies from a captured encounter

Save a [capture ticket](CAPTURE_TICKET.md) during an eligible live moment.
Cleanly stop the room so its local trace finishes writing, then run:

```sh
opg capture-study session.jsonl capture-ticket.json --role walker \
  --baseline gap --candidate walk --fixed yield --seed 0 --ticks 400 > captured-study.json
```

The ticket must match the recording ID and the exact eligible frame. The
command pins the full trace and reconstructed scenario before executing
either arm. It rejects a changed trace during validation and does not run
either policy if the ticket, trace, or policy selection is invalid.

The `opg.capture-study.v1` JSON contains the verified ticket, trace, scenario
and plan digests, and a nested `study` in the normal encounter-study format.
It omits raw trace frames, actor IDs, paths and credentials. This command
uses bundled policies only; `--role car` varies the car instead.

Each arm starts fresh from the same recorded poses and speeds; both policies
make new decisions, with the other role using the same policy in both arms.
This is not replay of either recorded controller. Results are descriptive
for one kinematic start, not physical-contact or safety evidence. A ticket
is not a signature and cannot prove a trace was completely written.
