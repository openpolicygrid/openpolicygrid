# Read an encounter study offline

```sh
opg encounter-report encounter-study.json encounter-study.html
# Or render a comparison made from a recording-bound capture ticket:
opg encounter-report capture-study.json capture-study.html
```

Open the HTML file locally in a browser. The command accepts a completed
`opg encounter-study` or `opg capture-study` JSON document and refuses to overwrite an existing
output file. It reads no trace, loads no network resources, and runs no
policies. The view shows the policy change, seed and horizon, plan digest and
a before/after outcomes table per selected recording tick. The reaction line
uses the fresh rerun's own tick counter, not the recording's tick.

A reaction witness is a later difference in the other participant's actions
after it observed a different counterpart state. No witness is not proof of
no possible response. Progress deltas are candidate minus baseline in
percentage points; overlap is approximate geometric overlap, not contact.

These starts are selected from one recording and are correlated. The HTML
presents descriptive results from a kinematic model; it is not a safety
evaluation. It validates fields used in the view and checks the local plan
digest, but does not authenticate the study, re-run it, or prove trace
provenance. Retain the original plan, trace, and study JSON for reproducibility.

For a capture study, the report also validates ticket format and checks that
the selected tick and the trace, scenario, and plan digests agree inside the
document. It does not verify the ticket against recorded bytes; use
[`opg capture-resolve`](CAPTURE_TICKET.md) with the original trace for that.

Reports of declarative-candidate studies show the content-addressed policy ID,
not a path or a copy of the rule table.
