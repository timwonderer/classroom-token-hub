# FEAT-IDEN-108: Credential Operation Expiry

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-108 | 1.2 | 2026-12-22 | 1.1 | Normative |

## I. Purpose

Erase expired transient local credential operations.

## II. Scope

Identity-only scheduled cleanup of expired authorization and pending state.
It exercises no credential activation, revocation or classroom authority.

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

## V. Execution authority

Declare scheduled credential operation expiry under FEAT-CORE-000. Use system
time and only the current transient operation rows. A grant has no authority
at or after its deadline even if cleanup has not run.

## VI. Local cleanup

Erase expired operations and pending secrets. Check expiry against current
state when concurrent work is possible. Never remove an active passkey,
replace committed TOTP, invalidate a later session or create authority.

## VII. Required validation

Prove expiry and repeat cleanup, unchanged committed credentials and sessions,
and preservation of a concurrent valid operation. Emit aggregate or permitted
non-identifying outcomes only.

## VIII. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Retire provider reconciliation and authorize transient local cleanup.
**Ratified v1.1 · 2026-12-16 · #1972.** Limit independent hourly orphan retirement to verified absent principals.

Increment version and effective date, preserve the INV → DOM → FEAT hierarchy,
and update SOP-DOC-001 and dependent references. This 2026-11-23 revision records
the approved lifecycle contract; it does not claim implemented or deployed behavior.
