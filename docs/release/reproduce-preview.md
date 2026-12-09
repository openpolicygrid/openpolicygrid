# T06 · Reproduce the portable trusted preview

Status: in review (acceptance authority: Codex Sol/Astra). This document
records how to rebuild the portable preview from the accepted source
baseline and what was verified on the receiving machine. It is not a
release, a merge, or authorization to push, publish, host, or deploy.

## What this artifact is — and is not

The portable preview is a Python zipapp (`.pyz`) built by
`tools/build_portable.py` from an explicit allowlist of runtime sources.
It runs the kinematic crosswalk preview on literal loopback
(`127.0.0.1`) for trusted local practice, room inspection, recording
checks, and offline capture comparisons, under the same trusted OS
user.

- It is **not a standalone executable**: it requires a Python 3.10 or
  newer interpreter (`python3 openpolicygrid.pyz ...`). No `pip`,
  virtual environment, or installed OpenPolicyGrid package is needed.
- It is **not hosted or public**: the server binds to loopback only;
  remote hosting is not part of this build. Do not forward the port.
- It does **not include native CARLA**: the portable server help states
  "Native CARLA is not included in the portable build", and no
  `opg/carla_*.py` module is packaged. Nothing here qualifies physics.
- It is **not process isolation or multi-user authentication**: seat
  invites gate a seat in the app; they do not authenticate a person or
  sandbox untrusted controller code.
- Platform scope: the portable workflow is smoke-tested on Linux.
  Room launchers and caller-owned policy pipes require POSIX; Windows
  is unsupported for those workflows and other platforms are not
  verified. This receipt was produced on Linux and claims nothing
  about macOS or Windows.

## Provenance: artifact versioned with source digest

The built artifact is identified by the following tuple. The archive
embeds its version (bootstrap `--version` output and dist-info
METADATA), but it does **not** embed the source digest; the binding
between archive bytes and source is external, through this document
and `tests/test_release_inventory.py` in the checkout that carries
this receipt (the T06 worktree, and later the integration checkout
that contains that test). The test enumerates the T01 selector's
tracked paths at the pinned commit with `git ls-tree`, hashes those
paths' current checkout bytes, and compares every packaged member
against the source tree; files added after the pin cannot enter the
inventory, while a changed, missing, or nonregular pinned file, or a
packaged source outside the pinned set, fails the tie-back. This
requires the pinned commit `729c849361b89388fab8581ec97c3824b7505e4f`
to be present in the checkout's Git history (a full clone, not a
history-pruned export). If any packaged source changes, rebuild and
record a new tuple; the digests below then no longer apply.

| Field | Value |
|---|---|
| Artifact | `openpolicygrid portable 0.75.0` |
| Pinned source | `729c849361b89388fab8581ec97c3824b7505e4f` (`preview-v0.75`, source PR #1) |
| Base for this receipt | `b74eda912948e7712cccd5c80aad985bbfdd0b02` (pin + accepted T01 receipt) |
| T01 source inventory | 347 files, SHA-256 `97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4` (see `docs/release/source-receipt.md`) |
| Python requirement | `>=3.10` (pyproject `requires-python`, METADATA `Requires-Python`, and the bootstrap guard all agree) |
| Archive SHA-256 (recorded build) | `d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b` |
| Current receipt (post-T11, 2026-12-09) | source `2791168`; inventory `2a10aae4d2acbb583c9d2cd8bb8a1ccc329dc83a062afc1213ac4e2b9c09bc4a`; archive `c2a794d5afac942e38344cdc3d5d1fd5249be9d9021ef0efc62f051be2e1379e` (426201 bytes); member-inventory `d07f85d41169a47b6fe47fe80463f383d07e2b63d1b07e8dbd8120dda5e3d154`; changed pinned paths `opg/index.html`, `tests/browser_controls_harness.cjs` (see `docs/release/source-receipt.md`) |
| Archive size | 411430 bytes |
| Member-inventory SHA-256 | `4f4dd08b24c740782ce35e47b6818d8e5215caaeb90e7c44bb5be491a5fdc607` (SHA-256 of sorted `<member-sha256>  <member>` lines) |
| Build environment (recorded) | Linux x86_64, Python 3.12.3, 2026-12-09T06:10Z |

## Release inventory

The archive contains exactly 54 members: the generated bootstrap
`__main__.py`, the 52 allowlisted `SOURCE_FILES` from
`tools/build_portable.py` (51 `opg/*.py` modules plus the embedded
browser page `opg/index.html`), and
`openpolicygrid-0.75.0.dist-info/METADATA`. Members are sorted, stored
uncompressed, and stamped with fixed ZIP metadata (1980-01-01,
`0o100644`), so rebuilding unchanged sources produces the same bytes.
Every `SOURCE_FILES` member is byte-identical to its source file, and
every packaged source file is part of the T01 inventoried pinned
source (verified by `test_t01_source_inventory_tie_back`, which
enumerates tracked paths at the pin rather than scanning the current
tree, so post-pin evidence files such as this test and T05's
room-contract test are outside the inventory by construction;
`test_post_pin_addition_leaves_tie_back_unchanged` and
`test_pinned_byte_change_or_missing_file_fails_tie_back` pin both
directions of that behavior).

```text
__main__.py
openpolicygrid-0.75.0.dist-info/METADATA
opg/__init__.py
opg/__main__.py
opg/capture_policy_room.py
opg/capture_resolve.py
opg/capture_status.py
opg/capture_study.py
opg/capture_ticket.py
opg/captured_policy_case.py
opg/captured_policy_compare.py
opg/captured_policy_handoff.py
opg/client.py
opg/encounter.py
opg/encounter_plan.py
opg/encounter_report.py
opg/encounter_study.py
opg/engine.py
opg/evaluate.py
opg/evidence_verify.py
opg/index.html
opg/live_loop.py
opg/live_rule.py
opg/live_rule_adapter.py
opg/live_start.py
opg/manual_seat.py
opg/observation_receipts.py
opg/paired_pack.py
opg/paired_room.py
opg/paired_verify.py
opg/policy_compare.py
opg/policy_offline.py
opg/policy_plan.py
opg/policy_spec.py
opg/policy_stdio.py
opg/policy_wire.py
opg/portable_runtime.py
opg/practice.py
opg/practice_review.py
opg/preview_doctor.py
opg/preview_seat_spec.py
opg/preview_support.py
opg/receipt.py
opg/room_check.py
opg/room_status.py
opg/scenario.py
opg/seat_file.py
opg/seat_invites.py
opg/server.py
opg/study.py
opg/termination_verify.py
opg/trace_audit.py
opg/trial_audit.py
opg/trial_end.py
```

Deliberately **not** packaged (verified by
`test_no_sensitive_generated_or_source_only_files_packaged`):

- `examples/` — all 13 example files remain source-only; none is
  listed in the portable allowlist, so none is packaged or exercised
  from the archive.
- `tests/`, `tools/`, `docs/`, `pyproject.toml`, root images.
- Native code: all 12 `opg/carla_*.py` modules and `opg/evidence.py`.
- Sensitive or generated material: no seat-invite files, session
  traces (`*.jsonl`), receipts, tickets, bytecode (`*.pyc`), nested
  archives (`*.pyz`), caches, or `.git` content. No member contains
  the source checkout's absolute path.

## Rebuild and verify (exact commands)

Two receipts exist (see `docs/release/source-receipt.md`). Verify
each against its own base; the historical base's tests cannot
verify the current receipt, and vice versa. Build only into new
paths in private temporary directories; the builder refuses to
overwrite an existing file. Never commit a `.pyz` or any generated
output. Both verifications require the pinned commit in local Git
history (full clone, not a history-pruned export) and `tar`.

### Historical receipt (T01/T06, pinned source)

The historical base `b74eda9…` predates
`tests/test_release_inventory.py`, so it cannot run the receipt
tests itself. Verify the historical receipt two ways: build the
archive manually from a pin export (below), and run the test suite
from the current receipt commit, whose historical tests rebuild the
archive from the pin export and hash the pin blobs.

```sh
git cat-file -e 729c849361b89388fab8581ec97c3824b7505e4f^{commit}
WORK=$(mktemp -d)
mkdir -p "$WORK/pin" "$WORK/first" "$WORK/second" "$WORK/clean"
git archive 729c849361b89388fab8581ec97c3824b7505e4f | tar -x -C "$WORK/pin"
cd "$WORK/pin"
grep -Fx 'version = "0.75.0"' pyproject.toml
python3 tools/build_portable.py "$WORK/first/openpolicygrid.pyz"
python3 tools/build_portable.py "$WORK/second/openpolicygrid.pyz"
cmp "$WORK/first/openpolicygrid.pyz" "$WORK/second/openpolicygrid.pyz"
sha256sum "$WORK/first/openpolicygrid.pyz" "$WORK/second/openpolicygrid.pyz"
# expect d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b
# (411430 bytes, member-inventory 4f4dd08b24c740782ce35e47b6818d8e5215caaeb90e7c44bb5be491a5fdc607)
cd - >/dev/null
git checkout 2ab4e7f
python3 -m unittest discover -s tests -p test_release_inventory.py -v
# expect 13 tests OK; the historical tests among them verify the
# pin-blob inventory (97d9b01b…) and rebuild d0b04530… from the pin
```

### Current receipt (post-T11)

The current receipt's test constants live in the receipt commit
the receipt commit (the commit that last renewed the constants
below); the source commit `2791168` alone still carries the
previous constants, so check out the receipt commit to run tests.
The archive bytes are identical at both (the receipt commit changes
only tests/docs outside the inventory selector and archive).

```sh
git checkout 2ab4e7f
git rev-parse HEAD
# expect the receipt commit (source commit 2791168)
git cat-file -e 729c849361b89388fab8581ec97c3824b7505e4f^{commit}

WORK=$(mktemp -d)
mkdir -p "$WORK/first" "$WORK/second" "$WORK/clean"
python3 tools/build_portable.py "$WORK/first/openpolicygrid.pyz"
python3 tools/build_portable.py "$WORK/second/openpolicygrid.pyz"
cmp "$WORK/first/openpolicygrid.pyz" "$WORK/second/openpolicygrid.pyz"
sha256sum "$WORK/first/openpolicygrid.pyz" "$WORK/second/openpolicygrid.pyz"
# expect c2a794d5afac942e38344cdc3d5d1fd5249be9d9021ef0efc62f051be2e1379e
# (426201 bytes, member-inventory d07f85d41169a47b6fe47fe80463f383d07e2b63d1b07e8dbd8120dda5e3d154)
python3 -m unittest discover -s tests -p test_release_inventory.py -v
# expect 13 tests OK (both receipts: historical blob inventory +
# pin-export archive rebuild, current inventory/archive/member)
```

Extract the member inventory and its deterministic digest:

```sh
python3 - "$WORK/first/openpolicygrid.pyz" <<'PY'
import hashlib, sys, zipfile
with zipfile.ZipFile(sys.argv[1]) as archive:
    lines = [f"{hashlib.sha256(archive.read(name)).hexdigest()}  {name}\n"
             for name in sorted(archive.namelist())]
inventory = "".join(lines)
print(inventory, end="")
print("member-inventory-sha256", hashlib.sha256(inventory.encode()).hexdigest())
PY
```

Run help, version, and the doctor from an unrelated clean directory
with no `PYTHONPATH`:

```sh
cd "$WORK/clean"
env -u PYTHONPATH -u PYTHONHOME python3 -I "$WORK/first/openpolicygrid.pyz" --version
env -u PYTHONPATH -u PYTHONHOME python3 -I "$WORK/first/openpolicygrid.pyz" --help
env -u PYTHONPATH -u PYTHONHOME python3 -I "$WORK/first/openpolicygrid.pyz" preview-doctor ./preview-session
cd - >/dev/null
```

Run the tests (from the source root — the `cd -` above returns
there; the test commands below assume the source root):

```sh
python3 -m unittest discover -s tests -p 'test_portable*.py' -v
python3 -m unittest discover -s tests -p test_release_inventory.py -v
python3 -m unittest discover -s tests -p test_portable_build.py -v
```

## Operator checklist: doctor, startup, cleanup

Keep all terminals on the same trusted machine under the same OS
account, in the folder containing `openpolicygrid.pyz`. Use only
trusted participants and controllers you start yourself. Details:
`LINUX_PREVIEW_KIT.md` and `PORTABLE.md`.

**Before starting**

1. Choose a new local session folder path that does not exist yet and
   a new rule-spec filename.
2. Run `python3 -I ./openpolicygrid.pyz preview-doctor ./preview-session`.
   Continue only if it reports `ready_for_local_preview` with every
   check `pass`. The doctor checks prerequisites only: it does not
   start a room and does not create the chosen output entry. Its
   report lists browser, controller, human input, and CARLA as
   `not_tested` — a passing doctor is not evidence for any of those.
3. Run `python3 -I ./openpolicygrid.pyz preview-seat-spec walker preview-walker.json`
   and read the spec before use. It is a built-in illustration, not a
   trained model.

**Startup (three terminals, same folder)**

1. Room: `python3 -I ./openpolicygrid.pyz capture-policy-room ./preview-session --role car --fixed walk --baseline-label before --candidate-label after --ticks 80 --seconds 90 --require-invite`.
   Copy the numeric port from the printed `127.0.0.1` URL. Do not
   forward the port or expose the server beyond loopback.
2. Manual car: `python3 -I ./openpolicygrid.pyz manual-seat car --port PORT --seconds 105 --status-interval 1 --seat-invites ./preview-session/recording/.seat-invites.json`,
   then type `ready` and press Enter.
3. Walker policy: `python3 -I ./openpolicygrid.pyz live-rule preview-walker.json --port PORT --paired-start --seconds 105 --seat-invites ./preview-session/recording/.seat-invites.json`.

Invite hygiene: the archive reads only its own seat's invitation.
Never print the invitation file, never put invite codes into
controller commands, diagnostics, or support messages, and never
upload the session folder, raw recording, case, or invitation file.

**Cleanup**

1. Stop the room launcher (terminal 1) first with Ctrl+C while both
   seats are still connected; stopping a seat first can interrupt the
   strict trial.
2. Check the launcher result (`capture-policy-room.json` /
   `practice.json`) for whether a clean recording and eligible capture
   produced a private `case/`.
3. If a support summary is needed, run
   `python3 -I ./openpolicygrid.pyz preview-support ./preview-session`
   and review the sanitized JSON yourself before copying it anywhere.
   It prints only constant state labels and a verified tick count;
   still, keep invites and raw evidence out of any diagnostic.
4. Keep session artifacts owner-private. No retention policy is set
   by this card (consent/retention is T14); until then, delete the
   session folder manually when the local preview is done, and delete
   or archive the `.pyz` together with its provenance tuple above —
   never commit it.

## Verification results (recorded run)

Environment: Linux x86_64 (CPU-only VM), Python 3.12.3. Recorded
2026-12-09T06:10Z. Builds were made into private temporary
directories; no `.pyz` is committed or published by T06.

| Check | Command | Result |
|---|---|---|
| Documented build twice + compare | `python3 tools/build_portable.py <new path>` ×2, then `cmp` | byte-identical; both SHA-256 `d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b`, 411430 bytes |
| Member inventory | extraction script above | 54 members, sorted; member-inventory SHA-256 `4f4dd08b24c740782ce35e47b6818d8e5215caaeb90e7c44bb5be491a5fdc607` |
| Clean-cwd version | `python3 -I <archive> --version` (no `PYTHONPATH`) | `openpolicygrid portable 0.75.0`, exit 0 |
| Clean-cwd help | `python3 -I <archive> --help` | usage + command list, exit 0 |
| Clean-cwd doctor | `python3 -I <archive> preview-doctor ./preview-session` | `ready_for_local_preview`, all 6 checks `pass`, exit 0; session path not created; clean cwd still empty afterwards |
| Portable suites (card verification) | `python3 -m unittest discover -s tests -p 'test_portable*.py' -v` | Ran 11 tests — OK, exit 0, 0 skipped (7 portable-build + 1 capture-policy + 1 manual-policy + 2 portable-runtime) |
| Release inventory (new, T06) | `python3 -m unittest discover -s tests -p test_release_inventory.py -v` | Ran 11 tests — OK, exit 0, 0 skipped (9 original + 2 tie-back fix tests) |
| Portable-build regression rerun | `python3 -m unittest discover -s tests -p test_portable_build.py -v` | Ran 7 tests — OK, exit 0, 0 skipped |

Skips: none in any recorded run. The POSIX-only doctor test in
`test_release_inventory.py` ran in full on this Linux machine; on a
non-POSIX platform it would skip with reason "preview-doctor checks
POSIX process/pipe support", and such a run must not be read as
doctor evidence.

The 11 release-inventory tests:
`test_archive_member_inventory_matches_allowlist_exactly`,
`test_archive_members_match_source_bytes_and_embedded_html`,
`test_documented_cli_build_twice_matches_function_build`,
`test_help_and_version_in_clean_unrelated_cwd_without_pythonpath`,
`test_no_sensitive_generated_or_source_only_files_packaged`,
`test_pinned_byte_change_or_missing_file_fails_tie_back`,
`test_post_pin_addition_leaves_tie_back_unchanged`,
`test_preview_doctor_in_clean_cwd_reports_ready_without_invites`,
`test_t01_source_inventory_tie_back`,
`test_two_builds_byte_identical_and_builder_refuses_overwrite`,
`test_version_and_python_requirement_agree_everywhere`.

Tie-back fix verification (recorded run): with T05's
`tests/test_room_contract_snapshot.py` physically copied into this
checkout (the combined tree that previously yielded 348 files), the
three tie-back tests still pass — the inventory stays at the pinned
347 files with digest `97d9b01b…`. The copied file was removed after
the check; it is not part of T06.

## Known gaps / not tested

- Byte-identity is verified for two builds on this machine with
  Python 3.12.3. Cross-machine or cross-Python-version byte identity
  was not tested in T06; the builder's fixed ZIP metadata is the
  mechanism, but the claim here is scoped to the observed rebuilds.
- macOS and Windows were not validated. Windows is unsupported for
  the room launchers and policy pipes; nothing in this receipt
  extends Linux evidence to another platform.
- Native CARLA was not run and is not packaged; no physics, contact,
  or native-host claim follows from this card.
- No hosted or public deployment was attempted; the preview server
  is loopback-only and same-trusted-user by design.
- No human browser trial was run in T06. Embedded-HTML evidence is
  byte-equality with `opg/index.html` plus the served-page check in
  `test_portable_build.py` (`test_serves_embedded_page_and_room_readers`)
  within the portable-suite run; the doctor itself reports browser
  and human input as `not_tested`.
- Examples are source-only and were not exercised from the archive.
- Test scope is `test_portable*.py` plus the new
  `test_release_inventory.py`. The wider repository suite was not run
  under T06 and is not claimed.
- The source digest is bound externally (this document + test), not
  embedded in the archive bytes; an archive copied without this
  provenance tuple cannot prove which source produced it beyond its
  embedded version and member bytes.
- Acceptance, integration, and any push/PR remain separate steps
  under Codex/owner authority. Files changed by T06:
  `docs/release/reproduce-preview.md` and
  `tests/test_release_inventory.py` only.

## Return

{base revision: b74eda912948e7712cccd5c80aad985bbfdd0b02 (pinned
source 729c849361b89388fab8581ec97c3824b7505e4f + T01 receipt), files
changed: docs/release/reproduce-preview.md,
tests/test_release_inventory.py, test invocations:
test_portable*.py (11 passed, 0 skipped), test_release_inventory.py
(11 passed, 0 skipped), test_portable_build.py (7 passed, 0 skipped),
artifact scope: portable zipapp rebuilt in private temp dirs only,
SHA-256 d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b,
54 members, no .pyz committed, known gaps: as above}
