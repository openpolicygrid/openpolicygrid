# Predeclare a multi-recording comparison

Create one `opg encounter-plan` file per local recording. Select ticks
and choose the comparison before inspecting its policy outcomes, then
freeze the recording set:

```sh
opg encounter-cohort-plan first-plan.json second-plan.json > cohort.json
```

The 2–12 plans must describe the same intervention role, baseline,
candidate, fixed counterpart, evaluation seed and horizon. Either use the
same bundled candidate throughout or use the same content-addressed
declarative candidate throughout. The plans must have different trace
SHA-256 digests and may select up to 64 ticks in total.

The cohort manifest records each canonical JSON plan digest and the
expected digest of its trace, sorted by trace digest. There are no paths,
raw trace data, or policy outcomes in it. Preserve the original single
recording plans and trace bytes separately. Cohort planning validates the
supplied plan documents but does not inspect trace bytes or run policies;
the study runner must check trace bindings before evaluating anything.

Different trace hashes are not proof of different encounters or independent
samples. Changing whitespace, copying scenario conditions, or sampling
the same interaction repeatedly does not create independent evidence.
Use genuinely separate recordings and interpret results descriptively.
