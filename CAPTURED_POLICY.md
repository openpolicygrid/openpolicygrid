# Compare two external policies from one captured starting state

This workflow starts from an eligible frame in a strict local paired room.
It does **not** turn later live actions into a replay. Both offline arms start
fresh from the captured poses, headings, and speeds and use the same bundled
opposite-role policy and fixed tick horizon.

## Freeze the case

Start a private local room with `opg paired-room ./live --strict-paired-continuity`.
Both local seats must join and explicitly ready their first controls. While
the room is running, request an eligible capture ticket from its printed
loopback port and save the exact response bytes. For example, with
`PORT` replaced by the printed port:

```sh
curl --fail --silent --show-error "http://127.0.0.1:PORT/capture-ticket" -o capture-ticket.json
```

If there is no eligible frame yet, wait until both roles have valid recorded
commands. Stop the launcher gracefully and retain its exact trace, receipt
and termination files. An interrupted or incomplete recording is not a
substitute. Choose one external role, one bundled opposite-role policy,
two labels, and an offline horizon:

```sh
opg captured-policy-case make live/trace.jsonl capture-ticket.json live/receipt.json \
  live/termination.json ./case --role car --fixed walk --baseline-label baseline-v1 \
  --candidate-label candidate-v1 --seed 7 --ticks 80
opg captured-policy-case verify ./case
```

Keep the private case directory intact, including the copied source evidence.
It is relocatable; it does not depend on the original live output path.

## Run the two offline arms

Start each trusted controller fresh from your own launcher. For each arm,
connect its request reader to the child command's stdout and its reply writer
to the child's stdin over private POSIX pipes. These are the child arguments,
not standalone commands to leave connected to a terminal:

```sh
opg policy-offline car case/scenario.json baseline-result.json --plan case/plan.json --arm baseline
opg policy-offline car case/scenario.json candidate-result.json --plan case/plan.json --arm candidate
```

Use the [existing JSONL protocol](POLICY_STDIO.md) and
[offline bridge guidance](POLICY_OFFLINE.md). Do not send diagnostics on
protocol stdout. The frozen plan fixes the opposite policy; if your launcher
supplies `--fixed` too, it must agree. No external command or model path is
part of the case or the comparison.

## Compare the completed results

```sh
opg captured-policy-compare ./case baseline-result.json candidate-result.json > comparison.json
```

The checker verifies the private case before reading the arms, rejects
missing, swapped, or mismatched results, and compares only two completed
arms for the same verified plan. The report includes the exact arm-file
hashes, case evidence hashes, and descriptive candidate-minus-baseline metrics.

These are unsigned local artifacts. They do not authenticate controller
versions or participant identities. The bundled opposite policy is not a
live participant or a replayed human; it can react afresh in each trial.
One captured kinematic start is not evidence of generalization, physical
contact, or road safety.
