# T01 source receipt — pinned baseline verified

Status: in review (acceptance authority: Codex Sol/Astra). This receipt
records verification evidence only. It is not a release, a merge, or
authorization to push, publish, or deploy.

## Base and plan

- Base revision (pinned source): `729c849361b89388fab8581ec97c3824b7505e4f`
  (`preview-v0.75`, source PR #1; "Add OpenPolicyGrid v0.75 local research preview").
- Plan revision: `13d031b55d7017c7120fa0b0e2b346c7e97c992e`
  (`plan/astra-blueprint-v1`, docs/plan only on top of the pin).
- Branch: `work/T01-source` (build worktree). Verify worktree: detached HEAD at the pin.
- `main` (`d52eb12…`) was not used as source.
- Remote parity: VERIFIED 2026-12-08 — `git ls-remote` for
  `refs/heads/preview-v0.75` returned exactly the pinned SHA above;
  `refs/heads/plan/astra-blueprint-v1` returned the plan SHA above.
- Verified at: 2026-12-09T06:05Z (2026-12-08 evening, US/Pacific).

## Checkouts

Two fresh Git worktrees from the pin, created from the plan checkout:

- build: `work/T01-source` at the pin.
- verify: detached HEAD at the pin.

Both worktrees: HEAD equal to the pin before verification; working tree
clean before verification (`git status --porcelain=v1
--untracked-files=all --ignored` empty); working tree clean again after
verification (same check empty). No runtime file was edited in either
checkout during verification.

## Inventory selector

Tracked files at the pin (`git ls-tree -rz <pin>`) were reviewed before
hashing. Included:

- direct `opg/*.py` files,
- `opg/index.html`,
- all tracked files under `tests/`, `tools/`, and `examples/`,
- intended docs: root-level `*.md` files and `LICENSE`
  (the pin has no `docs/` tree).

Excluded, by selector and recorded here: root PNGs (`banner.png`,
`logo.png`), `.gitignore`, `pyproject.toml` (version evidence recorded
separately below), the plan documents (not present at the pin), this
receipt, caches, private captures, sessions, credentials, binaries, and
generated outputs. No unsafe candidate required an extra exclusion
beyond the selector above. Each included file was checked to be a
regular non-symlink blob whose working-tree bytes hash (Git blob SHA-1)
to the blob recorded at the pin.

Digest method: per-file SHA-256 of file bytes, lines
`<sha256>  <path>` sorted by path; inventory digest is the SHA-256 of
that inventory file.

## Results (both passes)

Environment: Linux x86_64, CPU-only VM, Python 3.12.3
(`PYTHONPATH`/`PYTHONHOME` unset, `PYTHONDONTWRITEBYTECODE=1`).

| Check | build pass | verify pass |
|---|---|---|
| HEAD = pin | yes | yes |
| Clean tree before / after | yes / yes | yes / yes |
| Inventory files | 347 | 347 |
| Inventory SHA-256 | `97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4` | `97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4` |
| Inventories byte-identical (`cmp`) | yes | yes |
| Version (`tools.build_portable.read_version`) | `0.75.0` | `0.75.0` |
| Roles (`opg.server.protocol()["roles"]`) | `['car', 'walker']` | `['car', 'walker']` |
| Source CLI diagnostic `python3 -m opg --version` | `opg (uninstalled source checkout)`, exit 0 | `opg (uninstalled source checkout)`, exit 0 |
| Test invocation | `python3 -m unittest discover -s tests -p test_portable_build.py -v` | same |
| Tests | Ran 7 tests in 14.582s — OK, exit 0 | Ran 7 tests in 14.643s — OK, exit 0 |
| Skips | 0 (no skip reasons; POSIX smoke ran in full) | 0 |

The 7 portable-build tests, all passing in both passes:
`test_archive_reports_on_recorded_paired_trial`,
`test_archive_strict_two_seat_timeout_and_verification`,
`test_practice_runs_both_children_and_saves_staging_receipt`,
`test_practice_runs_bundled_peer_without_source_checkout`,
`test_reproducible_members_and_version`,
`test_serves_embedded_page_and_room_readers`,
`test_unavailable_commands_and_carla_abbreviations_rejected`.

## Artifact scope

- Files changed by T01: `docs/release/source-receipt.md` only (this file).
- Raw evidence (full unittest logs, both inventory files, the check
  script) is kept in private scratch outside the repository and is not
  part of the source inventory.
- No portable `.pyz` artifact is published by T01; the tests build
  archives only inside their own temporary directories.

## Builder note (honest constraint)

Codex Sol assigned the build pass to the OpenCode builder. OpenCode
(v1.18.33) is installed with a credential and lists
`opencode/gpt-6.2-sol`, but `opencode run` hung after instance init
with no output across four attempts (two models, with and without
proxy variables, `--pure` mode). Per the Codex preflight rule, Muse
executed both passes with the identical Codex-specified check script
and recorded the builder constraint here rather than claiming OpenCode
ran. The two-checkout evidence does not depend on builder identity;
OpenCode availability should be re-proven before it is assigned a
later card.

## Known gaps / not tested

- Only the portable-build test file was run (T01 scope). The wider test
  suite, browser end-to-end, native CARLA, human trials, and any
  hosted behavior were NOT tested and are not claimed.
- Verification ran on one Linux x86_64 CPU VM with Python 3.12.3.
  Other platforms/Python versions are unverified by this receipt.
- The source CLI reports an uninstalled checkout; version evidence
  rests on `pyproject.toml` / `read_version` and the portable archive
  version test, as the plan directs.
- Acceptance, local integration into `integration/astra-preview`, and
  any push/PR remain separate steps under Codex/owner authority.

## Return

{base revision: 729c849361b89388fab8581ec97c3824b7505e4f, files changed:
docs/release/source-receipt.md, test invocation:
python3 -m unittest discover -s tests -p test_portable_build.py -v
(7 passed, 0 skipped, exit 0, both passes), artifact scope: receipt
only, raw logs private, known gaps: as above}

## Current receipt — post-T11 preview (2026-12-08)

Status: recorded under the two-receipt ruling (Codex Sol, 2026-12-08):
the historical T01 receipt above is preserved and verified against
Git blob bytes at the pin; this current receipt binds the working
tree after intentional pinned-file changes. It is not a release, a
merge, or authorization to push, publish, or deploy.

- Source commit: `909f5b7` (integration candidate: T11 human UI
  `e41c707` + T11 fix `695f084` + T11 fix2 replay anchors
  `4814908` + T11 fix3 clean playback/ended states `9d0e22b` +
  T11 fix4 fresh-room latch `7003b76` +
  T11 fix5 latch races `93bdb7d` +
  T11 fix6 high-water latch sequences `ea87891` +
  T11 fix7 replacement-room stop adjudication `2791168` +
  T11 fix8 order-independent stop adjudication `f9e1d16` +
  T11 fix9 set-based chain adjudication `9778b88` +
  T11 fix10 body-enrichment recovery `05c6ad0` +
  T11 fix11 per-room confirmation `d8818fa` +
  T11 fix12 monotonic confirmation `7d9a830` +
  T11 fix13 adjudication-time eligibility `8a8955b` +
  T11 fix14 implied-stop boundary `5856439` +
  T11 fix15 503 recovery gate/tickless attribution `6273d41` +
  T11 fix16 predecessor-first tickless binding/own-room loss `22626d0` +
  T11 fix17 same-room loss survival/per-room continuation `14a0ac4` +
  T11 fix18 continuation voided by own stop/generation-scoped loss `10be299` +
  T11 fix19 room-keyed loss state `29621c5` +
  T11 fix20 per-room loss confirmation records `72ae829` +
  T11 fix21 adjudicate returns RBoundary `e921f0d` +
  T11 fix21 harness Sol r19 exact-sequence case `24d6fd2` +
  T11 fix22 stop-set room identity `0d1d6bc` +
  T11 fix23 typed stop tokens `939f89f` +
  T11 fix24 identity-resolved loss confirmation `e3d1a49` +
  T11 fix25 pre-transition confirmation `181b86a` +
  T11 fix26 interval-bounded receipt consumption `86f9a40` + +
  T11 fix27 final-reference receipt boundary `3223a88` +
  T11 fix28 repeat attribution + earliest-receipt rule `e26f2ea` +
  T11 fix29 single predecessor receipt spend `ff0bfdd` +
  T11 fix30 unified earliest-receipt predecessor binding `c32cbfb` +
  T11 fix30-amended reference-span correction `2070b08` +
  T11 fix31 earliest-receipt spending, loss at latest snapshot,
  implied rooms past final tick, earliest-unconfirmed-room
  chain spending `aa71018` +
  T11 fix32 implied-room interval close at every spend site,
  interval bounds from room start, tickless end stops in
  delivery order `6572a9c` +
  T11 fix33 interval bounds scan every later room including
  confirmed ones, eventual finals mirror replay stop
  consumption and tickless delivery bounds, out-of-order
  snapshots stay room evidence `016c9f8` +
  T11 fix34 delivery-ordered receipt sequences, implied-room
  intervals bound every receipt spend `4ea7e29` +
  T11 fix35 candidate corrected-final confirms at receipt
  sequence, start revision keeps room generation, last live
  tick follows adjudicated room `e891cc5` +
  T11 fix36 corrected-final generation follows the room it
  corrects, derived from its span `b9bf700` +
  T11 fix37 generation-bearing follows snapshot delivery
  order, not requests issued while live `de596a8` +
  T11 fix38 generation-bearing follows any snapshot that
  applied the room, later-room reports cannot end an
  earlier room `97de56b` +
  T11 fix39 stop reports cannot supply their own
  next-room attribution, earlier-generation corrections
  confirm their own room, pre-start corrections raise
  eventual finals `ee14386` +
  T11 fix40 span guard excludes only while an
  unconfirmed earlier room awaits the report, held
  polls end their room by elimination `92cd3f6` +
  T11 fix41 competitor exclusion applies in
  advanceBefore live-room branch, excluded reports
  confirm their competitor `c0a8d40` +
  T11 fix42 ticked corrections delivered before a
  tickless receipt confirm their room first at both
  spend sites `9ba92d0` +
  T11 fix43 ticked corrections preempt only when
  attributable to the spend room, generation-era and
  span ownership checks `719793d` +
  T11 fix44 ownership eras are true room starts with
  recorded start references, ticked endings defer past
  same-room continuations `c9156e6` +
  T11 fix45 tickless endings defer past same-room
  continuations, tick-zero continuations stay with
  their ended room `f5f8374` +
  T21 fix3–fix24 native site-anchor hardening
  (Sol r25 ACCEPT) `909f5b7`
  T11 fix23 harness room-identity invariant `bddf2c1`;
  receipt renewed after T21 fix24 integration; receipt commit is the
  commit carrying this renewal). The receipt commit
  itself changes only `tests/test_release_inventory.py` and release
  docs, none of which are in the inventory selector or the archive,
  so these digests are stable across it.
- Changed pinned paths (complete list, verified by byte comparison
  against pin blobs): `opg/carla_compare.py`,
  `opg/carla_episode_check.py`, `opg/carla_plan.py`,
  `opg/carla_preflight.py`, `opg/index.html`,
  `tests/browser_controls_harness.cjs`, `tests/test_carla_compare.py`,
  `tests/test_carla_episode_check.py`, `tests/test_carla_plan.py`,
  `tests/test_carla_preflight.py`. All other 337 pinned paths
  are byte-identical to the pin.
- Current source inventory: 347 files, SHA-256
  `855c7ea9878ca7d042a6693eb9b5950ff2e3efad4f6898843d840bea1b2172db`.
- Historical inventory (pin blobs): SHA-256
  `97d9b01b86cf7a02aa98dee834836d2af98cacdad02c280cf6cc9db8df129fa4`.
- Current archive: SHA-256
  `d8ee4ae249f22c9509cd8032c78d79d794e61ee4700ed2ed528eda95269ad902`,
  557901 bytes, 54 members, member-inventory SHA-256
  `c70593422e615a29a97aea52b7673a22fb5d0aef0c868ff9640e9821902c86df`.
  Two clean builds byte-identical (`cmp` clean).
- Historical archive (rebuilt from a `git archive` export of the
  pin with the pinned builder): SHA-256
  `d0b045306e3b3d15cf14b0d520ab60648b6f7d06ac292614043385878c143c3b`.
- Environment: Linux x86_64, Python 3.12.3, 2026-12-09T17:47Z.
- Verification: `tests/test_release_inventory.py` asserts both
  receipts (historical blob inventory + historical archive rebuild;
  current inventory + current archive/member digests + changed-path
  list), plus post-pin-addition and byte-change/missing-file guards
  against the current digest.

## Receipt renewal

Future intentional changes to pinned files renew the current receipt
only in a serialized release-owner change with: named principal
reviewer approval, a reviewed pinned-path diff (the changed-path
list above must be regenerated, never hand-edited), two
byte-identical clean builds, and green historical, current, and
affected regression checks. The historical T01 receipt never
changes. A pinned-file change without a renewed receipt fails
`test_t01_source_inventory_tie_back` by design.
