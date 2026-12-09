# Private derived-only policy handoff

Once both offline arms have completed against a verified captured policy case,
create a **new, owner-private local directory**:

```sh
opg captured-policy-handoff make session-private/case baseline.json candidate.json derived-private
opg captured-policy-handoff verify derived-private
```

The builder checks the original private capture and completed arm files
locally, then writes only:

- `scenario.json`: the exact derived kinematic start and offline horizon.
- `plan.json`: the frozen comparison settings and declared arm labels.
- `comparison-summary.json`: validated per-arm metrics and recomputed
  candidate-minus-baseline differences.
- `captured-policy-handoff.json`: hashes of the three derived files, original
  trace/frame anchors, hashes of the original arm files, and scope limits.

It does **not** copy the trace, ticket, receipt, termination file, controller
code or model, process logs, credentials, invitations, or machine paths. It
does not launch a controller or contact any service.

The whole directory can be moved to another private local location. Preserve
owner-only permissions and all four filenames. The verifier checks exact
derived bytes, the scenario and plan bindings, and the summary arithmetic
without needing the original case or arm files. It **does not** recheck the
original capture or replay the arms. The source hashes are unsigned anchors,
not authenticity or proof of operator or controller identity. Metrics describe
one fresh kinematic starting state, not a recorded participant's response or
road safety.

**Keep the directory private.** Even a derived starting pose, timing, and
human-supplied labels may be sensitive. Do not put credentials or other secrets
in labels. Nothing is sent or shared by these commands.
