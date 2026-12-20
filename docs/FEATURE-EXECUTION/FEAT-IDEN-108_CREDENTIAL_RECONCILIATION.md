# FEAT-IDEN-108: Credential Reconciliation

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-108 | 1.1 | 2026-12-16 | 1.0 | Normative |

## I. Purpose

Reconcile current external credential inventory with CTH authority without deriving authentication authority from provider records.

## II. Scope

Operation-triggered principal-scoped and scheduled system-scoped reconciliation through one canonical Identity implementation. No classroom reads or mutations.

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

Declare the FEAT-CORE-000 credential-reconciliation category. An autonomous execution
uses either a fixed recorded operation or the scheduled provider-consistency policy,
not an expired teacher session, sysadmin role or classroom context. Interactive lifecycle
FEATs use the same domain commands inside their own orchestration; they never invoke
this FEAT executor. Scope and generation/stage are evaluated from current Identity state.

For existing principals, read only principal eligibility, activated credentials and
lawful pending/retirement state. For absent principals, evaluate provider inventory
against current local absence without creating a principal, tombstone or history row.
Use exact identifiers internally, never in persistent outcome evidence.

## VI. Canonical reconciliation commands

1. Obtain complete usable provider inventory for the evaluation scope. Failed, partial,
   malformed or uncertain inventory grants no deletion authority.
2. Classify exact credentials as active, pending, retiring, provider-only or unexpectedly
   absent remotely. Protect unknown-ID lawful pending registrations; do not guess their
   resulting credential from inventory. Uncertainty defers destructive classification.
3. Coordinate with the per-principal operation boundary and revalidate local eligibility
   before destructive action. Commit any required live-principal fixed intent, release
   the transaction/row locks, then perform exact remote deletion. For live-principal
   work reserve the target against activation and recheck generation, stage and
   supersession before accepting results. For absent principals use SPEC-IDEN-002
   §VII exclusion and verification without creating a reservation record.
4. Preserve active bindings. Unexpected remote absence is reported, never automatic local
   deletion/import. A fixed authorized continuation can complete its recorded local change;
   the generic scheduled inventory sweep cannot invent such authority.
5. Resolve lost responses idempotently through fresh inventory. Emit non-identifying
   outcome evidence for attempts, failures, retries and completion. Superseded operations
   may clean up, never activate. Never repeat a completed generation/session transition.

Principal mode is limited to its exact target at enrollment, replacement,
removal and SATAR boundaries. It has no teacher destruction trigger or authority
to resume local account destruction.

The independent hourly orphan sweep enumerates the configured tenant and exact
per-user inventory. It has no classroom authority. Apply SPEC-IDEN-002 §VII
before removing an exact provider user and associated credentials and aliases.
Every current CTH User is protected in this sweep, including sysadmins and
Users with no registered credentials. Ordinary fixed credential work remains
separate. Reuse the inventory integration through canonical Identity commands.
No alternate direct-delete script is authorized. Restart interrupted discovery
from current inventory without a target list or persistent cursor.

## VII. Failure, retention and enablement

No database transaction or row lock spans provider calls or retries. Failed inventory
never means empty; absent local data caused by an unavailable database never means an
orphan. System scope is restricted to Identity/provider state. No cleanup may restore
or recreate local authority. Provider-only residue remains unable to authenticate even
when this execution is down.

Retain minimal current-operation state only while lawful work remains and its principal
exists. Destroy it with the principal. Secret material is not retained for remote cleanup.
Generic scheduled sweeps retain no historical identity list, inventory archive or cursor
that reconstructs deleted ownership. Use only DOM-OPS-002 §2.5 evidence.

Before destructive scheduling is enabled, verify real integration inventory completeness,
pagination, tenant isolation/permissions and exact deletion semantics, including already
absent credentials and uncertain responses. Mock success does not establish readiness.
Keep destructive execution disabled until this proof and explicit operational
limits exist. The hourly sweep is independent of local expiry and retention.
This gate controls remote retirement only. FEAT-IDEN-007 has independent
local acceptance criteria. Residual aliases can prevent passkey enrollment
on reuse. Residual credentials can remain visible externally but cannot
authenticate without a current locally owned activated binding. Neither
outcome authorizes retaining a local principal or bypassing enrollment.
All executions remain explicit auditable FEAT commands.

## VIII. Required validation

Implement the full SPEC-IDEN-002 matrix: every lifecycle boundary, scheduled orphan and
late-registration discovery, absent-principal cleanup without tombstones, pending unknown
IDs, concurrent registration/replacement, exact scope, incomplete inventories, unavailable
local database, unexpected remote absence, uncertain delete outcomes, idempotency,
supersession, expired-session continuation, no authority reconstruction, no open database
transaction/row lock during provider I/O, and observability deletion compliance.

## IX. Amendment

**Ratified v1.1 · 2026-12-16 · #1972.** Limit independent hourly orphan retirement to verified absent principals.

Increment version and effective date, preserve the INV → DOM → FEAT hierarchy,
and update SOP-DOC-001 and dependent references. This 2026-11-23 revision records
the approved lifecycle contract; it does not claim implemented or deployed behavior.
