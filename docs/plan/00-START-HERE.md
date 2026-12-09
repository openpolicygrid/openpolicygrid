# OpenPolicyGrid: build the first road people can test each other’s policies on

**Principal plan · source baseline 0.75.0 · 9 December 2026.** This is a handoff, not a release, a finished simulator, or authorization to deploy. Read this even if you have no prior chat context.

**The first result worth shipping:** two people or independently written controllers take the car and walker seats on one unsignalized crossing. The operator saves an eligible encounter and reruns two candidate policies from the same defined start against the same independently responding counterpart. A second investigator can inspect the comparison, including when a controller simply stands still. Start on the existing kinematic preview; qualify one CARLA crossing separately before claiming physics. An authenticated live public road is the end of the roadmap, not the first PR.

## Where to work

The code repo is [openpolicygrid/openpolicygrid](https://github.com/openpolicygrid/openpolicygrid). This plan is based on [the pinned preview source](https://github.com/openpolicygrid/openpolicygrid/tree/729c849361b89388fab8581ec97c3824b7505e4f) from [source PR #1](https://github.com/openpolicygrid/openpolicygrid/pull/1), not on an assumption that main contains it. Use the plan directory supplied separately; e.g. keep the extracted folder beside the code checkout, or place it under `docs/plan/` in a separate **planning** worktree. Relative target paths on the cards point into the *code repository*, not into the plan folder. Never overwrite or commit an existing working tree just to install the plan.

For a new working copy with Git, Python 3.10+, and network access:

```sh
git clone --branch preview-v0.75 --single-branch https://github.com/openpolicygrid/openpolicygrid.git opg-local
cd opg-local
BASE=729c849361b89388fab8581ec97c3824b7505e4f
git cat-file -e "$BASE^{commit}" &&
git switch -c work/T01-source "$BASE" &&
test "$(git rev-parse HEAD)" = "$BASE" &&
grep -Fx 'version = "0.75.0"' pyproject.toml &&
python3 -m opg --version  # Uninstalled source may report its checkout status, not the version.
```

If the remote branch changed, was deleted, or you only have a snapshot, do not silently fall back to main. Use an already-verified local copy or the pinned source/PR, record its digest under T01, and report unresolved parity. A dirty tree is not a clean reference. In an existing clean verified clone use a **new** worktree rather than switching underneath somebody's edits. No GitHub write access, account login, Pi, native simulator, subscription pooling or cloud host is required to start.

## Paste this into the local coding agent

> Read this plan's 00-START-HERE.md, 01-ARCHITECTURE.md, 02-BASELINE.md and 04-EXECUTION.md first. Start only T01 (tasks/01-source.md), in a clean branch/worktree from source commit 729c849361b89388fab8581ec97c3824b7505e4f or an explicitly identified snapshot. Verify local version and run the named portable-build test. Produce docs/release/source-receipt.md with base/digest, exact commands, pass/fail/skips and what was not tested. Do not edit runtime, merge, push, expose a server, or attempt native CARLA. Return the receipt and a bounded recommendation for the next ready task. If source parity fails, report it; do not invent release evidence.

Open [the task index](05-TASK-INDEX.md) or [machine manifest](manifest.json) to dispatch the next owner; [architecture](01-ARCHITECTURE.md) explains where the system boundaries sit, [baseline](02-BASELINE.md) tells you what not to rebuild, and [reuse registry](03-UPSTREAM.md) links the original projects. [Execution rules](04-EXECUTION.md) define admission, review and gates. Forty-four task files are **not** forty-four tasks to start today.

**Parallel now:** source receipt (T01), desk-only host feasibility (T02), research preregistration (T03), and licensing inventory (T04). T02 must explicitly return blocked if no approved GPU host. Do not let that hold up the CPU track. The first demonstration is the trusted laptop/desktop workflow, not an unattended public service.
