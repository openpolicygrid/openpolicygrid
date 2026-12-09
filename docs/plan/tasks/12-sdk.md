# T12 · Ship caller-owned policy examples for both roles

**Accountable:** Policy SDK lead · **Wave:** 3 · **Requires:** T08, T09  
**Workstation:** POSIX trusted developer workstation  
**Exclusive write scope** (repository-relative; proposed if absent): examples/policy_sdk_v1/; tests/test_sdk_quickstart.py  
**Read first:** POLICY_STDIO.md; examples/stdio_controller.py; opg/policy_wire.py; opg/policy_stdio.py

## Implementation decision and sequence

Keep model runtime in the caller process. Provide one car controller that brakes for a visible crossing peer and one walker controller that waits or crosses based on ego/peer; label them illustrative, not trained or safe. Both call a shared illustrative parse→decide→flush loop and can be replaced with an inference function. Responses echo schema, request_id, role, tick and either full bounded action or null. One request outstanding; max 4096 bytes including newline; a late/mismatched reply is terminal, not retried. Examples log only diagnosis to stderr; no model import in server.

## Verification

Run `python3 -m unittest discover -s tests -p test_policy_wire.py` and test_policy_stdio.py. New test pipes each SDK example a valid/empty-nearby request and malformed frame; assert reply and bounded exit.

**Merge evidence:** A new team can run each role from a separate process against the same room via documented private pipes without altering opg/.

**Do not proceed / out of scope:** No user-supplied executable field, network listener, simulator token in learner, GPU inference latency promise or arbitrary upload.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
