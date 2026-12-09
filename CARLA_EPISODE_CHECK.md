# Check saved CARLA episode evidence offline

```sh
opg carla-episode-check plan.json result.json
```

Checks the result against the normalized plan's exact SHA-256, accepting the
current injected episode result or the bound-session wrapper. It requires
one contiguous observed/applied native frame pair per scenario tick, after
the separately identified neutral prime. It checks bounded applied actions,
same-frame role and peer observations, road metadata, final pose and first
recorded 2D goal thresholds. Bare injected results can explicitly say cleanup
was not reported; a bound session must report cleanup complete.

An internally consistent file is not authentication, proof of a real CARLA
run, independent verification of cleanup, or evidence of physical contact or
a clean crossing. The checker does not import CARLA, connect to any simulator,
execute policies, or modify files. Exit 0 prints a sanitized JSON summary;
exit 2 rejects unavailable, malformed or mismatched inputs without echoing
raw observations or input paths. Inputs must be regular local files; result
JSON is capped at 8 MiB and duplicate fields are refused.
