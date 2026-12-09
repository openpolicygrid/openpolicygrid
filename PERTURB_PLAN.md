# Declare small changes around an exact capture

```sh
opg perturb-plan trace.jsonl capture-ticket.json --ticks 120 \
  --offset walker.y=25 --offset car.x=-50 > experiment.json
```

The command verifies the complete saved trace and the exact ticketed frame,
then records the baseline hash once. Each of 1–8 distinct offsets creates a
separate comparison arm by changing one x or y coordinate, not by cumulatively
applying earlier edits. Offsets are signed integer centimetres, nonzero and
at most 50 cm in magnitude. Starts outside the simulator bounds or past the
recorded scenario's fixed goals are rejected; nothing is clipped or replaced.
The input trace is bounded to 64 MiB and each row to 64 KiB. Set a horizon of at most 2,000 simulated ticks.

The plan contains exact trace, frame, and scenario digests; it has no file
paths, actor IDs or credentials. It uses the real capture only as the baseline:
offset arms are simulated hypotheses, not newly recorded frames. A digest
checks consistency with the supplied data, not recording authenticity or
evidence that a real vehicle or person would respond similarly. No policy is
run during planning. Freeze offsets before interpreting rollout results.
