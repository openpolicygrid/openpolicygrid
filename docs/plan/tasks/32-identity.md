# T32 · Separate signup, consent, session and seat authority

**Accountable:** Identity engineer · **Wave:** 10 · **Requires:** T14, T30  
**Workstation:** Isolated gateway test tenant, synthetic identities  
**Exclusive write scope** (repository-relative; proposed if absent): services/arena_identity/; tests/arena/test_identity.py  
**Read first:** SEAT_INVITES.md; 03-UPSTREAM.md U6; T14 privacy policy

## Implementation decision and sequence

Reuse an established OIDC provider and maintained relying-party library; never implement password reset/crypto. Browser authorization-code + PKCE; validate provider, audience, nonce, expiry and state via library. Link stable opaque issuer+subject to an internal pseudonymous participant key, not display/email. Storage tables: participant(key,issuer_subject_ref,status); consent(participant,purpose,version,decision,time); seat_grant(id_digest,room,role,expires,consumed_at); sessions separate. Enforce consume-once atomically against unexpired role and room. Short-lived participant session is not authority to read other's data. For agents use operator-minted one-seat capability limited to outbound action/state, not a user password.

## Verification

New test_identity.py via tests/arena discovery: expired grant, cross-room use, double consume, revoked participant and consent-to-export denied. Exercise synthetic accounts only.

**Merge evidence:** Two simultaneous consumers cannot take same seat; logout/revocation prevents new grants and running seat ends per signed-off policy. Data exports still require separate permission.

**Do not proceed / out of scope:** No account/Pi credential reuse, public name leaderboard, credential in browser URL, or homegrown identity provider.

Return {base revision, files changed, test invocation and result, artifact scope, known gaps} to the integrator. Dependencies mean accepted evidence, not merely merged filenames. See [execution rules](../04-EXECUTION.md).
