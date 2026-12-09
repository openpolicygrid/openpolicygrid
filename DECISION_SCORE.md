# Audit a fitted decision stump

```sh
opg decision-score split.json fit.json --holdout held-out-issued.json
opg decision-score split.json fit.json --holdout held-out-issued.json \
  --scenario scenario.json --fixed gap
```

Repeat `--holdout` for every declared holdout export. The command checks all
holdout export digests and counts against the split and binds the fit to that
split. It does not read the training exports, refit thresholds, or select a
winner. Digests bind local artifacts; they don't prove authorship or independent
sampling. Issued observations are not proof of what a participant actually used.

First it reports mean squared error over raw action fields, then over rows in
each recording, then equally over recordings. Fields can have different units
(e.g. pedestrian speed and direction); this is an imitation diagnostic, not a
physical loss or evidence that a policy behaves better.

The optional scenario runs both fitted arms afresh in the kinematic engine
from the same declared start with the same opposite policy. Both arms receive
the same scoped input convention, including the 22 m peer cutoff, but their
observations can diverge as their actions change the world. The report shows
goal, progress, and geometric-overlap metrics separately from imitation error.
These runs do not establish real-world safety, physical contact, CARLA, or
browser performance. The `gap` example applies when scoring a car controller.
