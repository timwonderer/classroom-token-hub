# FEAT-IDEN-107: Teacher Revoke Passkey

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-107 | 1.7 | 2026-12-22 | 1.6 | Normative |

## I. Purpose

Remove exactly one owned passkey after fresh TOTP proof, with remote-first retirement and atomic local completion.

## II. Scope

Principal-scoped teacher or sysadmin passkey removal. Multiple passkeys are independent; TOTP remains activated. Account destruction is a separate FEAT and failure policy.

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

## V. Authorization and local completion

Require a current authenticated teacher or sysadmin and fresh TOTP for the
exact selected credential. Under the principal lock, recheck current role,
generation, session and validity, resolve the exact owned active credential
and ensure another active passkey remains. In one transaction delete that
binding, advance generation, revoke sessions and grants, and emit ACT-IDEN-107.
Preserve unrelated credentials. Changing a passkey requires enrollment of
another credential first.

## VI. Idempotency, audit and presentation

Report success after confirmed commit and require fresh sign-in. A repeated
request cannot remove unrelated credentials, repeat the generation advance or
invalidate a later session. Audit only the DOM-OPS-002 §2.5 outcome.

## VII. Required validation

Cover fresh proof, exact authority, concurrent last-passkey actions, stale
requests, rollback, access refusal and preservation of unrelated passkeys.

## VIII. Amendment


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Retire selected local credentials in one transaction.
**Ratified v1.6 · 2026-12-16 · #1972.** Preserve remote-first ordinary removal independently of teacher destruction.

Increment version and effective date, preserve the INV → DOM → FEAT hierarchy,
and update SOP-DOC-001 and dependent references. The 2026-11-26 revision widens scope to sysadmin principals and refuses revocation of the only activated passkey (DOM-IDEN-003 §VII.A). The 2026-11-23 revision records
the approved lifecycle contract; it does not claim implemented or deployed behavior.

### Revision History

> [!IMPORTANT]
> **v1.2 (2026-10-14), review correction.** v1.1's restated replay-safety mechanism was a read-then-act check, not a lock: two requests carrying the same `idempotency_key` can both pass Step 3's existence lookup before either audit event is written, since `audit_events` carries no uniqueness on `(feat_id, idempotency_key)` (`app/models.py` `AuditEvent.__table_args__`). §V now requires a unique constraint on that pair as part of this FEAT's schema contract, and Step 3's failure behavior is restated to rely on that constraint rather than on the lookup alone.
>
> **v1.1 (2026-10-14), documentation modernization.** Removed the former Mutation Phase Step 1, which inserted into an `IdempotencyRecord` entity that does not exist anywhere in the codebase (same removal already made in `FEAT-IDEN-001`/`FEAT-IDEN-002`). Replay safety is restated through the mechanism §V already described: a missing `passkey_credentials` row plus a matching `idempotency_key` in the `ACT-IDEN-107` audit event (Step 2, Mutation Phase) resolves to `ALREADY_REVOKED` rather than `CREDENTIAL_NOT_FOUND`. Renumbered the remaining Mutation Phase steps; no behavior change.
