# Scripted walker onset sensitivity

```sh
opg crossing-onset-design onset-design.json
opg crossing-onset-study onset-design.json > onset-study.json
```

The frozen design has three nominal arrival geometries (walker first, near
overlap, car first) and three walker onset offsets (−12, 0, +12 ticks).
The labels are calculated from nominal constant speeds at the declared start,
not from how either car policy actually drives. Within each geometry, the
starting poses, speeds, and goals are unchanged across onset levels.

Each cell runs the assertive and yielding bundled car examples plus a
braking-car diagnostic. All **27** arms start fresh and use the same
200-tick horizon. The stopped policy commands braking; it does not erase
the scenario's nonzero initial car speed. A run does not stop early when
either role reaches its goal.

## What onset means

Observation tick `t` is the number of completed steps. For an onset of
`t`, the scripted walker commands zero movement for steps 1 through
`t`, commands forward motion first at step `t + 1`, and commands
zero again after reaching its goal. The walker script does not observe
or adapt to the car. The study checks the actual recorded command
sequence and first positive action step, not just the configured onset.

## Reading the output

The rank is the assertive-minus-yield difference in **car-axis progress
fraction**. An absolute difference of at most `1e-9` counts as a tie.
The stopped arm is not ranked. A strict rank reversal requires opposite
non-tied ranks against the same geometry's zero-offset run. Each offset
summary includes all three complete geometry pairs. An invalid arm or
invalid frozen design fails the whole study rather than yielding a
partial report.

Car and walker progress, dual completion, and minimum sampled center
distance are separate outcomes. Center distance includes the starting
state and one sample after every simulated step, including the last
step. A role that does not complete remains right-censored at the fixed
horizon, with no reported completion time. Progress ordering is not a
safety ordering: center-point distance is neither physical clearance
nor contact evidence. This study uses scripted kinematics, not people,
live human reactions, or a real-world safety benchmark.
