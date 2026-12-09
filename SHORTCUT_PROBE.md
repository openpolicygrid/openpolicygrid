# Reproduce an imitation shortcut

From the checkout, run one local experiment in a new output directory:

```sh
python -m examples.generate_shortcut_probe shortcut-output
```

The command records three short, scripted kinematic sessions over loopback.
The two training recordings and one holdout are disjoint by recording, but
all use the same simple teacher: brake when a peer is visible, otherwise
throttle. Every visible pedestrian in those recordings is at y = −6 m;
an absent pedestrian contributes zero to the vector's peer coordinates.
The unrestricted training fit can therefore use `peer.y` as a substitute
for `peer.visible`.

The experiment declares the visibility-only comparison and both fresh starts
before fitting. It runs the same fitting procedure and training recordings
for both versions. It saves both frozen fits before scoring the held-out
recording. The two fresh starts keep the pedestrian visible and differ only
in pedestrian y (−6 m versus −5.75 m); the opposite controller is `gap`
and the horizon is 120 ticks for every arm. Results include each model's
first action, with literal equality and absolute tolerance of 1e−12
reported separately, as well as fresh rollout metrics and the scripted
teacher's metrics.

In this fixture, both fits have near-zero held-out action error. At −5.75 m,
the unrestricted stump accelerates where the teacher brakes. The
visibility-only stump still brakes. Neither fit completes the matched
interaction jointly. This demonstrates a shortcut in this scripted
fixture, not that restricting inputs improves driving, overall completion,
or real-world safety. The recordings are not human demonstrations,
and no real browser, CARLA, or physical contact validation is involved.

`design.json` records the fixed comparison; `summary.json` separates
held-out fit from fresh simulated outcomes. The checksum manifest identifies
the local files, not their authenticity. Reruns have fresh recording
identities; the numerical experiment is reproducible, not every file byte.
