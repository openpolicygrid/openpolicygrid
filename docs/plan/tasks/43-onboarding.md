# T43 · Run the hosted closed-alpha user journey

**Accountable:** Product engineer · **Wave:** 15 · **Requires:** T29, T34, T37, T39, T40  
**Workstation:** Private invite-only staging; approved participants, real devices  
**Exclusive write scope** (repository-relative; proposed if absent): docs/pilot/closed-alpha.md; tests/arena/test_user_journey.py  
**Read first:** T11 UI cues; T12 SDK; T30 go/no-go; T32 IAM; T34 transport

## Implementation decision and sequence

Test the product the user described end-to-end: participant signs in, consents, selects car or walker, chooses manual keyboard or own outbound state-policy client, gets a specific seat, readies, acts, sees applied results, exits, optionally exports a derived case. Support all four role-mode pairings: manual/manual, manual-car/policy-walker, policy-car/manual-walker, policy/policy. Gate labels show backend and observation capability before joining. No user can upload a model/executable. On slow connection give a quantified interactive status, allow retry as a new trial and never silently enter benchmark class. Capture anonymous funnel counts and concrete drop-offs.

## Verification

New test_user_journey.py with synthetic sessions for four pairings, denied consent, seat full, expired invitation and unrecoverable link. Then at least two independent participants on separate real devices, noting latency class.

**Merge evidence:** Different users complete both roles and change controller without admin editing source. Matched cases generated only for qualified evidence, between-group access denied. Genuine examples separate from scripted runs.

**Do not proceed / out of scope:** Closed-alpha success is not general availability. Native hosted experience additionally requires T24–T27 and qualified T35 native profile.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
