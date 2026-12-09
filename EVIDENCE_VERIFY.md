# Verify a saved evidence bundle

Use a saved directory created by [the evidence exporter](EVIDENCE.md):

```sh
python -m opg.evidence_verify evidence-output
```

The verifier does not need the source trace, start a simulator, change the
bundle, or use the network. It takes an exact SHA-256 of each **listed
report's bytes** and compares it with the lowercase digest in `manifest.json`.
Reformatting a JSON report can make its hash differ even when its values
appear unchanged. The manifest must use evidence schema 1, a well-formed
source digest, and the fixed report names and optional section statuses
the exporter uses. The status `integrity_fields_valid` applies only to those
fields, not to all manifest metadata or to the claimed evidence. A
not-requested or unavailable optional report need
not be present; a report marked included must be listed and present.

The JSON output uses fixed diagnostic codes and report labels. It does not
echo input paths, source digests, report contents, or undeclared filenames.
Exit status:

- **0:** the recognized bundle matches its manifest.
- **1:** invalid, unsafe, or changed during verification. Report statuses
  distinguish a missing file from a hash mismatch.
- **2:** the directory or a required file could not be read safely, or the
  platform lacks the required filesystem support. A known integrity failure
  takes precedence over an unavailable check.

Use a saved directory with no symbolic links in its path, `..` components,
extra files, or special or multiply linked files. A stray thumbnail or
metadata file counts as an extra file. Maximum sizes are 64 KiB for the
manifest and 16 MiB for each report. The verifier currently requires POSIX
descriptor-relative, no-follow operations and reports unavailability rather
than reading through an unsafe fallback. Use a stable, trusted local
filesystem; this is not an extraction or sandboxing tool for unknown
archives.

## What a match does not prove

A match is **local integrity against the supplied unsigned manifest**. A
person able to change both the report and the manifest could still make
them agree. The source hash is checked for format, not independently
recomputed. The verifier neither validates the reports' substantive
claims nor proves authenticity, human presence, complete recordings or
sensor delivery, physical behavior, or safety. Even a matching
`clean-stop-verification.json` is only a matching report; it is not a new
verification of any raw trace or receipt.
