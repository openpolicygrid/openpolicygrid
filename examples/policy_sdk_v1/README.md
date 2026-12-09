# Caller-owned policy examples

These deterministic examples demonstrate the bounded `opg.policy-stdio.v1`
protocol. They are illustrative, not trained or safe. The shared
`parse → decide → flush` loop accepts a replacement inference function in
`common.run`/`common.decide`; any model runtime remains in the caller process.
The OpenPolicyGrid server does not import or launch it.

Start a room in one terminal:

```sh
python -m opg.server
```

For each role, use two private named pipes between the bridge and that role's
separate controller process. In a second terminal, from the repository root:

```sh
set -eu
pipe_dir=$(mktemp -d)
trap 'rm -rf "$pipe_dir"' EXIT
mkfifo "$pipe_dir/requests" "$pipe_dir/replies"
python -m examples.policy_sdk_v1.car <"$pipe_dir/requests" >"$pipe_dir/replies" &
controller_pid=$!
python -m opg.policy_stdio car --seconds 30 <"$pipe_dir/replies" >"$pipe_dir/requests"
wait "$controller_pid"
```

Run the same block with `walker` for both module and bridge role. Repeat each
role in its own terminal/process against the same room; each bridge joins the
room independently. Keep the bridge and controller paired until the bridge
exits. The bridge stdout is protocol-only; diagnostics go to stderr.
The examples accept at most 4096 bytes including newline, allow one request at
a time, echo schema/request ID/role/tick and return a full bounded action or
`null`. Invalid, late, or mismatched responses terminate without retry. No
executable field, network listener, simulator token, arbitrary upload, or GPU
latency promise is part of this SDK.
