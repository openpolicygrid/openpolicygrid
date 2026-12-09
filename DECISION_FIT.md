# Fit a small local imitation baseline

```sh
opg decision-fit split.json --train train-a.json --train train-b.json > fit.json
```

Supply exactly the issued exports previously declared in the split's train
partition. The command checks their canonical export hashes, exact trace
hashes, role and row counts. It does not read holdout exports. It emits only
the fitted parameters, training counts and the split hash. At most 20,000
training rows are accepted.

The constant predicts the recording-balanced mean action. The stump chooses
one feature and one threshold to minimize total weighted squared error on
the training actions, with one mean action on each side. Every recording
gets the same total weight, regardless of its length. Action components use
their raw units; this is a simple smoke baseline, not a normalized objective.
The candidates are all finite observed feature values that separate two
nonempty groups. A fixed vector order and ascending thresholds make the
search deterministic; gains below numerical tolerance are ignored. If no
split improves on the constant, both leaves equal the constant.

For a predeclared representation comparison, add `--feature peer.visible`
(or another exact feature name from `opg policy-input ROLE`). This limits
the threshold search to that one input, while leaving the constant-action
comparator unchanged. Record the restriction in your experiment plan
before fitting or examining holdout outcomes. The fit schema records the
chosen feature index, not whether the search was restricted. If the
restricted feature offers no gain, both leaves still equal the constant.

Features are the existing scoped policy vector, with its explicit visible
peer mask. Rows report observations issued by the room, not proof that a
policy or person used them. Lower held-out action error does not establish
better closed-loop behavior, safe crossings, or real-world performance.
