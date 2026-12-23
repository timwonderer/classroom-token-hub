# SPEC-IDEN-002: Credential Lifecycle Protocol

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| SPEC-IDEN-002 | 1.6 | 2026-12-22 | 1.5 | Technical Specification |

## I. Purpose

Define the local WebAuthn verification and credential lifecycle protocol,
minimal operation state and required acceptance evidence.

## II. Scope

Teacher and sysadmin sign-in and credential maintenance, SATAR supersession,
teacher destruction and local ceremony expiry. No classroom authority or new
recovery mechanism is created.

## III. Authority Level

Binding where incorporated by DOM-IDEN-003 §VII.A and INV-ARC-019 §VI. Subordinate to
INV-CORE, INV-ARC and DOM authority. Schema/adapter choices in the implementation proposal
are descriptive until separately implemented and verified.

## IV. Dependencies

- [INV-ARC-019](../INVARIANT/ARCHITECTURE/INV-ARC-019_IDENTITY_AND_OWNERSHIP_MODEL.md), credential ownership and activation.
- [DOM-IDEN-003](../DOMAIN/DOM-IDEN-003_TEACHER_IDENTITY_ARCHITECTURE.md), §VII.A lifecycle policy and §IX SATAR.
- [DOM-IDEN-005](../DOMAIN/DOM-IDEN-005_IDENTITY_BINDING_AND_LIFECYCLE.md), lawful destruction.
- [FEAT-CORE-000](../FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md), scope and workflow execution.
- [SPEC-SEC-001](SPEC-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_CODE_CONTRACT.md), secret/verifier representation.
- [DOM-OPS-002](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md), §2.5 outcome envelope.

## V. Protocol and local authority

### Proof and activation

CTH is the relying party. Registration verifies the configured exact HTTPS
origin and RP ID, ceremony type, authenticator user presence and verification,
and its matching single-use challenge. Requests require a discoverable
credential, offer ES256 first and RS256 second, request none attestation, and
exclude the principal's already enrolled credential IDs. Accept only the
offered algorithms and none attestation with an empty attestation statement.
Reject cross-origin responses and responses carrying an unexpected top origin.
The handle is the owning User UUID encoded as exactly 16 bytes.

Username-first sign-in starts with uniform options and does not disclose
account existence or an account's credential list. Only the exact active
credential of the expected principal with the matching handle is eligible.
Assertions verify origin, RP ID hash, type, challenge, user presence, user
verification, signature and counter. A counter of zero after zero is valid;
otherwise the incoming value must strictly exceed the stored value. Do not
lower the stored count. A valid ceremony is evidence, not local authority.

Identity generates a random 32-byte challenge per ceremony with a maximum
120-second validity, clipped to any applicable session or operation deadline.
Bind it to the session, purpose, role, expected principal where resolved, and
credential generation. Expiry is exclusive. Check time after lock waits using
the system canonical temporal resolver. Verification is side-effect free.
Within the accepting FEAT recheck current locked authority, proof, challenge,
credential ownership, key and counter before committing. Success consumes the
challenge, and commits usage/counter updates and authorized effects together.
Concurrent proofs cannot use stale keys, counters, ownership or generation.

### TOTP replacement step-up evidence

Only a dedicated, user-verified assertion from an exact active owned passkey
authorizes a replacement candidate. The transfer from challenge to candidate
consumes the challenge. An encrypted new seed remains pending until the user
proves a valid code from it within the existing ten-minute, session-clipped
operation deadline. Activation atomically replaces the committed seed, clears
the operation, advances generation, invalidates sessions and grants, and audits
the outcome. An ordinary sign-in assertion or TOTP cannot authorize replacement.

## VI. Persistent operation-state inventory

DOM-CORE-002 §V.1 lists the operation fields. Keep only transient operation
identity, role, purpose, expected principal and generation where resolved,
session/challenge verifiers, expiry and encrypted pending TOTP where needed.
An unresolved sign-in attempt has no principal authority. Raw responses,
provider state, user handles, hardware metadata, and terminal receipts are
not persisted. Consumed or superseded credentials and grants cannot be
restored. Erase transient state at the earliest lawful execution following
expiry, cancellation, consumption, supersession or destruction.

## VII. Cutover and database privileges

Under SOP-DEP-002's closed admission gate, quiesce old credential writers and
verify pending credential and recovery state. The authorized one-time migration
invalidates legacy registered passkeys and provider ceremony work, clears
affected session authority, and installs the local schema. Import no provider
credential material or authority. Preserve User/Seat/Class records, committed
TOTP and completed recovery results. Repeat execution must not erase new local
enrollments or invalidate sessions established after the reset.

The migration and restore operators execute schema changes and gated restore
admission under their existing separate operational authority. The runtime
requires SELECT on relevant `users`, `passkey_credentials` and
`credential_operations` rows; INSERT/DELETE of passkey and operation rows,
UPDATE of operation state and passkey counter/usage fields, existing User
credential/session/generation updates, and existing audit insert permissions.
Use the existing sequence insert privilege where applicable. Runtime needs no
DDL, table ownership or OS root privilege. Preserve current and future
least-privilege deployments without role changes as a migration prerequisite.
The current self-host installer already grants `cthapp` schema usage, table
DML and sequence rights while reserving schema creation for `cthowner`. The
cutover alters existing credential tables in place, preserving grants. Backup
manifest checks still count excluded tables, so the backup reader requires
SELECT for those checks. A non-root web service uses its existing environment
and requires no new filesystem path. The migration uses PostgreSQL 14-supported
DDL, constraints and row locking. No PostgreSQL major upgrade is required.

Local custody makes the database writer part of credential authority. A
compromised writer can replace verification material, change binding
ownership, manipulate counters, or remove access. The owner accepts that
residual risk with role restructuring deferred. Existing access controls,
atomic validation, restricted diagnostics, integrity constraints and restore
admission apply. Introduce no separate credential encryption or MAC
infrastructure. Public keys do not expose authenticator private keys, PINs,
biometrics or authenticator secrets.

## VIII. Atomic teacher destruction and reporting

### Manual proof

Apply the Identity-owned local TOTP verification path used for fresh credential
maintenance, with the activated seed, SPEC-SEC-001 §V.1 and the system-level
canonical current instant under SPEC-TIME-001. Do not duplicate verification
parameters, create a separate validity window or accept passkey step-up.
The existing TOTP replacement protocol in §V remains distinct.

A code alone does not establish purpose or scope. Require the complete
FEAT-IDEN-007 binding. After all lock waits, verify the current principal,
role, session nonce and expiry, credential generation, purpose, TOTP,
confirmation and exact consequence including claim generations where applicable.
Equal counts do not establish identity. One authorization can produce at most
one committed destruction. Serialize on the live principal through commit.
Waiting duplicates must fail once the principal is gone.

A confirmed rollback commits no authorization or consumption. A later
submission, even an identical one still within all existing validity bounds,
can succeed only by independently satisfying every current check. Never
cache an allow decision, renew proof, or automatically retry an uncertain
commit. No separate presentation burn, destruction-specific code history,
new validity interval or replay store is authorized. Existing credential-level
replay rules remain intact.

### Local result

FEAT-IDEN-007 revokes authentication, supersedes
operations, destroys authorized class universes and the principal, and emits
mandatory audit in one transaction. No precommit, durable intent, asynchronous
local completion or surviving identity reference is permitted. Ordinary
credential retirement and SATAR retain their existing requirements.

| Database result | Presentation |
|---|---|
| Confirmed commit | Account deleted. |
| Denial or confirmed rollback | Account deletion did not complete. |
| Commit outcome unknown | Account deletion could not be confirmed. |

No success claim before confirmed commit. Do not retain a target to update
the message. After rollback the previously lawful account remains intact.

## IX. Required targeted validation

- Verify unknown or wrong-principal, wrong-role, wrong-handle, missing, revoked
  or superseded proof fails consistently without username enumeration. Verify
  malformed, cross-origin, mismatched RP, purpose, expired and replayed proof.
- With independent PostgreSQL connections, exercise both orderings of assertion,
  enrollment, revocation, TOTP replacement, SATAR and destruction. Verify current
  authority and counters are rechecked after waits, and success and audit commit
  only once. Include class creation, roster mutation and final-class deletion
  racing destruction. Preserve lawful state after rollback.
- Verify fresh TOTP and independent confirmation on every manual destruction
  consequence, session expiry during waits, cross-purpose/scope substitution,
  concurrent duplicates, revalidation after rollback and equal-count scope
  replacement. Verify scheduled retention has independent authority.
- Verify cancellation, invalid candidate code and rollback preserve committed
  TOTP. Verify last-passkey refusal and exact selected credential removal.
- Rehearse with actual synced and physical discoverable authenticators; exercise
  zero, increasing and non-increasing counter behavior, duplicate enrollment,
  multiple passkeys and wrong-account selection. Independently exercise Duo
  registration and verification, both cross-library directions with Yubico, and
  Yubico registration and verification against identical CTH state and policy.
- Inspect Flask, SQL, library, proxy and restore diagnostics for key, handle,
  label, assertion, and session or challenge exposure. Keep the existing
  non-identifying outcome envelope.
- Rehearse secret and row erasure, one-time legacy reset and idempotency, existing
  SATAR eligibility and recovery, and credential-empty restore admission under
  SOP-DB-005. Verify equivalent ticket and Grafana dashboard access by a uniquely
  bootstrapped sysadmin using a fresh compliant session.
- Preserve CSRF, ingress limits, canonical fixtures and accessible maintenance
  presentation. Check prior pytest_result evidence before focused tests.

## X. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Replace provider-specific proof and reconciliation with local WebAuthn verification and atomic authority.
**Ratified v1.5 · 2026-12-16 · #1972.** Define atomic local destruction, hourly orphan eligibility and independent execution limits.

Increment version/date, reconcile the owning INV/DOM and affected FEAT contracts, update
SOP-DOC-001, and preserve the distinction between approved requirements and implementation
proposals. The 2026-11-27 revision (v1.4) adds the TOTP replacement step-up evidence subsection (§V), the *awaiting step-up* stage, the step-up challenge, consumed-token and retention rows (§VI) and their validation list (§IX): TOTP replacement is authorized by provider step-up evidence consumed against a stored single-use challenge, not by the stateless challenge and a sign-in token. The earlier 2026-11-27 revision (v1.3; Owner ruling 2026-11-27: passkey replacement removed; replacement is enrollment followed by revocation) removes the passkey replacement purpose and its stages; the `passkey_replace` purpose value is retired. An earlier 2026-11-27 revision (owner authorization 2026-11-27) removes the signup-derived enrollment authorization and its five-minute lifetime; reservation, cancellation, expiry and stale-operation rules are unchanged. The 2026-11-26 revision applies the owner rulings on mandatory dual enrollment and the seed-length floor. The initial 2026-11-23 issue records owner adjudications, not deployed behavior.
