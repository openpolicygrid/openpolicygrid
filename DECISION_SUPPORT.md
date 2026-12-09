# Inspect training support in fresh stump rollouts

`opg decision-support SPLIT FIT PROBE_REPORT --train TRAIN_EXPORT [--train TRAIN_EXPORT ...]`
reads only the explicitly declared training exports, not holdout recordings.
Use the split, fit, and diagnostic probe JSON produced by
[`decision-split`](DECISION_SPLIT.md), [`decision-fit`](DECISION_FIT.md), and
[`decision-probes`](DECISION_PROBES.md), respectively.

The report provides the fitted feature's range and peer visibility × leaf
counts per training recording and across all training rows. Each case counts
values outside the pooled inclusive min/max range and separately counts
visibility × leaf combinations never seen in training. It records the first
tick of each condition. These are independent descriptive tests: an in-range
value can still be in an unseen cell. Zero-filled peer inputs are part of the
feature vector when the peer is absent, not evidence of a peer at the origin.

The mutual low-speed diagnostic counts decisions where both reported speeds
are at most 0.05 m/s, using only decisions that include peer speed in its
denominator. A missing peer speed breaks a period and never counts as a
stopped peer. The report includes period count and longest consecutive period
in simulated ticks. This is not a deadlock detector or a causal explanation.

This check validates decision rows against the fit and records input digests;
it neither reruns the policies nor authenticates the saved report or verifies
the outcome metrics. It never changes the fit or feeds diagnostics to either
controller. The selected feature's range is not a general distribution,
generalization, safety, physical contact, or human perception claim.
