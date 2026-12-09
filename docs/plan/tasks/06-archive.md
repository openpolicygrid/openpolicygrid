# T06 · Rebuild a portable trusted preview

**Accountable:** Packaging engineer · **Wave:** 1 · **Requires:** T01  
**Workstation:** POSIX/Linux Python 3.10+, private temporary directories  
**Exclusive write scope** (repository-relative; proposed if absent): docs/release/reproduce-preview.md; tests/test_release_inventory.py  
**Read first:** PORTABLE.md; LINUX_PREVIEW_KIT.md; tools/build_portable.py; tests/test_portable_runtime.py

## Implementation decision and sequence

Build twice into separate new output paths; run from an unrelated cwd without PYTHONPATH. Extract inventory, Python requirement and deterministic digest. Package only declared runtime files. Examples remain source-only unless explicitly listed and tested. Write an operator checklist for preview-doctor, startup and cleanup; do not put invites in diagnostics. Version the built artifact together with source digest and provenance.

## Verification

Run `python3 -m unittest discover -s tests -p 'test_portable*.py'` and later test_release_inventory.py. Run the documented build twice and compare bytes using cmp.

**Merge evidence:** Two same-source archives byte-identical, help/version work in clean cwd, archive contains embedded browser HTML and no sensitive/generated files.

**Do not proceed / out of scope:** Do not call the zipapp a standalone executable or claim macOS/Windows validation from Linux.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
