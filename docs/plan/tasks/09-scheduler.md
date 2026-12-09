# T09 · Prove scheduling, fallback and application

**Accountable:** Room runtime engineer · **Wave:** 2 · **Requires:** T05  
**Workstation:** Local Linux fake clock + private loopback  
**Exclusive write scope** (repository-relative; proposed if absent): tests/test_schedule_contract_matrix.py; docs/contracts/tick-order.md  
**Read first:** opg/server.py::Room; opg/trial_audit.py; tests/test_room.py

## Implementation decision and sequence

Use a fake clock and inject arrivals before/after an inclusive target boundary. For tick n, select at most one accepted action per actor; apply explicit, else bounded hold of last command, else role fallback. Capture source with the applied tick. Strict paired mode stages the initial commands without advancing tick 0, then applies both at tick 1. Keep network arrival time, observed tick, scheduled target and applied tick distinct. Never retroactively rewrite a trace. Independent manual/policy origins cannot change arbitration.

## Verification

Run `python3 -m unittest discover -s tests -p test_paired_start.py` then new test_schedule_contract_matrix.py. Exercise duplicate target, out-of-window, hold boundary, brake/idle fallback and starting barrier.

**Merge evidence:** A 6+ tick golden timeline for each role proves the exact source transitions and a late command cannot change a past frame.

**Do not proceed / out of scope:** No scheduler rewrite if current tests + new fixtures demonstrate contract. A fallback is not an emergency-stop guarantee.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
