# FEAT-IDEN-106: Teacher Update TOTP Secret

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-106 | 1.6 | 2026-12-22 | 1.5 | Normative |

## I. Purpose

Atomically activate a verified replacement TOTP for a teacher or sysadmin principal's routine maintenance, or complete independently authorized (teacher-only) SATAR recovery.

## II. Scope

Principal-scoped teacher or sysadmin TOTP replacement and teacher recovery completion (SATAR is teacher-only). These have distinct authorization paths; neither requires an active classroom.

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

## V. Routine TOTP replacement

Require the current eligible authenticated teacher or sysadmin and an active
owned passkey. Accept a dedicated, user-verified assertion under SPEC-IDEN-002
§V. Consume its challenge and stage the encrypted candidate in local Identity.
The current TOTP remains authority until the user proves the new seed by code.
Then commit activation, pending-state erasure, generation advance, session and
grant invalidation, and ACT-IDEN-106 atomically. Refuse stale, exhausted,
superseded or mismatched operations. Cancel and expire without changing the
committed seed.

## VI. SATAR completion

Keep FEAT-CORE-000 teacher-recovery establishment scope and DOM-IDEN-005. Work
on the principal named by the server-owned attempt. After successful aggregate
proof require a current setup nonce, pending status, original five-day expiry,
proof coverage, current generation and valid new code. Commit new username and
TOTP, deletion of superseded passkeys and grants, session invalidation,
completed recovery state and mandatory audit atomically. Keep the same User,
Seats, class authority and economic records. A failed commit preserves the
previously committed credentials and outcomes. Next sign-in uses the existing
first-passkey enrollment flow.

## VII. Idempotency, audit and presentation

Use current state and single-use grants. Retain only the DOM-OPS-002 §2.5
outcome envelope. A response confirms the outcome only after commit.

## VIII. Required validation

Cover dedicated proof, cancellation, expiry, generation/concurrency, wrong
seed proof, unchanged committed authority after rollback and SATAR
supersession and completion. Apply SPEC-IDEN-002 §IX.

## IX. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Bind TOTP replacement to a dedicated local WebAuthn assertion and use atomic SATAR retirement.
**Ratified v1.5 · 2026-12-16 · #1972.** Remove obsolete destruction comparison without changing recovery.

Increment version and effective date, preserve the INV → DOM → FEAT hierarchy,
and update SOP-DOC-001 and dependent references. The 2026-11-27 revision (v1.4) replaces the passkey assertion with dedicated provider step-up evidence consumed against a stored single-use challenge (SPEC-IDEN-002 v1.4 §V); SATAR is unchanged. The 2026-11-26 revision widens routine replacement to sysadmin principals, requires seed-length-compliant generation and records the post-SATAR gate (DOM-IDEN-003 §VII.A). The 2026-11-23 revision records
the approved lifecycle contract; it does not claim implemented or deployed behavior.
