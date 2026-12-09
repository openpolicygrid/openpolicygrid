# Declare a bounded CARLA episode offline

Use the native map/road/spawn config described in [CARLA_PREFLIGHT.md](CARLA_PREFLIGHT.md).
This command loads no CARLA Python package and makes no network or simulator calls:

```sh
opg carla-plan crosswalk.json --car-goal-x 25 --walker-goal-y 10 --ticks 120 --timeout 30
```

The coordinates in the command are illustrative only. Supply values for your
own map and crossing. Positions and road dimensions use CARLA world metres;
spawn yaw is in degrees. The car travels along +x and the pedestrian across
the road along +y. The goal thresholds must be strictly beyond the far
crosswalk edge and far road edge, respectively. The plan fixes a 0.05-second
simulated step, a horizon of 1 to 2,000 steps, and a positive wall-clock budget
of at most 120 seconds. A budget alone does not preempt a blocked callback or
prove a wall-clock frame rate.

The output carries the normalized native adapter configuration, goal thresholds,
step size, horizon, and budget, not the input file path. It cannot accept a
kinematic capture in place of CARLA map anchors. It cannot establish that a map
or blueprint is installed, that a spawn is clear or supported, that the world
has an exclusive tick owner, or that any episode has been executed. See
[CARLA_VALIDATION.md](CARLA_VALIDATION.md) for dedicated-world prerequisites.
