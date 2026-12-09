# Prepare a CARLA episode without running it

After compiling explicit native geometry with [`opg carla-plan`](CARLA_PLAN.md),
validate and fingerprint the plan offline:

```sh
opg carla-prepare episode-plan.json
```

This mode does not import CARLA or connect anywhere. If you have an authorized
CARLA server listening on the same machine, you can separately request a
read-only check of the loaded map and metadata:

```sh
opg carla-prepare episode-plan.json --inspect-local --port 2000 --timeout 3
```

Inspection uses only literal IPv4 loopback (127.0.0.1) and the existing
[CARLA preflight](CARLA_PREFLIGHT.md) metadata checks. The timeout is an RPC
timeout, not a deadline for the whole inspection. There is no remote host,
execute, or mutation option. The report includes the normalized plan SHA-256
and fixed check names/statuses, not paths or exception text.

Exit 0 means a structurally valid offline plan or passing metadata checks;
exit 1 flags metadata requiring review; exit 2 means the input or inspection
was refused or failed. Metadata passing does not prove spawn clearance,
walker ground support, map connectivity, exclusive tick ownership, episode
execution, or physics. Nothing was spawned, stepped, or reconfigured by
this command. Stage and runtime acceptance remain separate.
