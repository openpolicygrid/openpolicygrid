# Run a fitted baseline in a local room

With a trusted, locally generated JSON artifact from [decision-fit](DECISION_FIT.md):

```sh
opg server --trace fitted-run.jsonl
# Separate terminal, using a free role matching the artifact:
opg decision-policy fit.json --arm stump --seconds 15
```

Use `--arm constant` to run the frozen constant-action baseline from the same
fit. The role is read from the artifact. The command neither imports controller
code nor runs a training step. It projects the room's scoped observations to
the same feature order and peer-visibility mask as
[decision-score](DECISION_SCORE.md). Hard-coded values outside the fit schema,
unsupported rooms, and unreadable artifacts are refused.

For a paired-start room, explicitly pass `--paired-start` to let this policy
stage its first action. To present an assigned seat invitation, use
`--seat-invites FILE` with the room's private invitation file. These options
reuse the same local handshake and cleanup as other live policies. Never
share invitation files.

The JSON result names the arm and the canonical fit hash. For the stump it
also identifies the feature and threshold. Action acknowledgments do not
prove application; check the room's recording for applied actions. This is
a toy fitted controller, not verification of a training data source, human
intent, driving safety, or physical behavior.
