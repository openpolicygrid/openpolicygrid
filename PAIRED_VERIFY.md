# Verify a paired-reference bundle offline

```sh
opg paired-verify OUTPUT_DIRECTORY
```

The verifier reads the fixed five files declared by `manifest.json` and refuses
unexpected entries, symlinks, nonregular files, and inputs over the size limits
(16 MiB for the trace, 256 KiB for the study, and smaller limits for metadata).
It requires a platform supporting safe descriptor-relative file operations.

It checks manifest hashes, the unsigned clean-stop receipt against the audited
trace bytes and tick count, the recorded evidence of both first commands, the
exact capture ticket at its selected eligible tick, and the study's plan, scenario and comparison
configuration bindings. It never executes a policy or changes the bundle. A
matching bundle is locally consistent, not signed or authenticated. It does
not establish policy outcomes, browser input, physical accuracy or real-world
safety. Keep the trace private if you share a summary.

Exit status: 0 verified local integrity; 1 invalid or inconsistent bundle;
2 unavailable input or unsupported safe file operations.
