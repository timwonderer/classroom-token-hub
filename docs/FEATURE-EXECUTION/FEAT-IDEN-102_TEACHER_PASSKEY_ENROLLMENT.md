# FEAT-IDEN-102: Teacher Passkey Enrollment

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-102 | 1.5 | 2026-12-22 | 1.4 | Normative |

## I. Purpose

Enroll a required passkey, preserving unrelated credentials. A principal always holds at least one activated passkey: a passkey is changed by enrolling a new one and then revoking the old one (FEAT-IDEN-107), never by an in-place replacement.

## II. Scope

Teacher or sysadmin principal initial/additional enrollment. Principal credential-maintenance scope; no classroom/Seat prerequisite.

## III. Authority Level

Execution-level contract subordinate to INV-CORE-000/001, INV-ARC-001/003/006/007/019,
and DOM-IDEN-003/005. No implementation behavior overrides that authority.

## IV. Dependencies

- [DOM-IDEN-003 — Teacher Identity Architecture](../DOMAIN/DOM-IDEN-003_TEACHER_IDENTITY_ARCHITECTURE.md), §VII.A and §IX.
- [DOM-IDEN-005 — Identity Binding and Lifecycle](../DOMAIN/DOM-IDEN-005_IDENTITY_BINDING_AND_LIFECYCLE.md).
- [FEAT-CORE-000](FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md), declared execution scopes and workflows.
- [SPEC-IDEN-002 — Credential Lifecycle Protocol](../SPEC/SPEC-IDEN-002_CREDENTIAL_LIFECYCLE_PROTOCOL.md), incorporated by DOM-IDEN-003.
- [SPEC-SEC-001](../SPEC/SPEC-SEC-001_CREDENTIALS_AND_IDENTITY_LOOKUP_CODE_CONTRACT.md).
- [DOM-OPS-002](../DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md), §2.5 outcome envelope.

## V. Authorization and registration

Resolve the authenticated teacher or sysadmin. Fresh purpose-bound TOTP is
required for first and additional enrollment. Under lock, reserve one
principal-scoped operation with a short-lived challenge. The request excludes
all owned active passkeys. Verify registration according to SPEC-IDEN-002.

## VI. Completion workflows

Recheck principal, session, generation, operation, challenge and expiry.
Insert the verified credential as active, consume the operation, advance
generation, revoke sessions/grants and emit ACT-IDEN-102 in one transaction.
Require fresh sign-in after confirmed completion.

## VII. Failure, idempotency and presentation

Cancellation or expiration clears transient authority. Failed/bypassed proof
does not grant activation. Consumed operation replay fails closed. No signature,
key, identifier or label enters operational evidence.

## VIII. Required validation

Cover fresh proof, account and session mismatch, replay, concurrent completion,
supersession, duplicate enrollment, last-passkey retention, accessible success
and refusal. Apply SPEC-IDEN-002 §IX.

## IX. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Activate local passkeys atomically.
Increment version and effective date, preserve the INV → DOM → FEAT hierarchy,
and update SOP-DOC-001 and dependent references. The 2026-11-27 revision (v1.4; Owner ruling 2026-11-27: passkey replacement removed; replacement is enrollment followed by revocation) removes selected-passkey replacement: the replacement operation, its purpose and its stages are gone, and the rule that a principal must always hold at least one activated passkey is unchanged (revoking the last one is refused, FEAT-IDEN-107). The earlier 2026-11-27 revision (owner authorization 2026-11-27) removes the signup-derived enrollment capability: fresh TOTP authorizes every enrollment, and enrollment is no longer authorized by the signup ceremony; cancellation, expiry and stale-operation protections are unchanged. The 2026-11-26 revision makes the enrolled passkey required (DOM-IDEN-003 §VII.A) and widens scope to sysadmin principals. The 2026-11-23 revision records
the approved lifecycle contract; it does not claim implemented or deployed behavior.
