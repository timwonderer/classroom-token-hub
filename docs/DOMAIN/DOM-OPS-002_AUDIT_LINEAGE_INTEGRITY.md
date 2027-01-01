# DOM-OPS-002: Audit Lineage Integrity

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|:---|:---|:---|:---|:---|
| DOM-OPS-002 | 1.19 | 2026-12-31 | 1.18 | Constitutional |

---

## I. Purpose

Define the Operations domain's authority over the tamper-evident audit lineage system: the schema, emission protocol, chain verification logic, integrity status reporting, and execution evidence model that operationalize `INV-ARC-016`.

---

## II. Scope

Governs the `audit_events` and `chain_heads` tables, their lawful write paths, and the integrity outcomes derived from their evidence.

Applies to every protected table whose mutations must produce an `AuditEvent` chain entry, including constitutional economic policy lineage objects.

---

## III. Authority Level

Constitutional. Subordinate to `INV-ARC-016` and `DOM-OPS-001`. Supersedes any prior informal convention regarding audit logging for protected tables.

---

## IV. Dependencies

- `INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `DOM-OPS-001_OPERATIONS_DOMAIN.md`
- `INV-ARC-006_COMMAND_BOUNDARY_FOR_MUTATION.md`
- `FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`

---

## 1. Domain Authority Declaration

### DOM-OPS-002 OWNS Authority Over

- **AuditEvent chain schema** — the structure of `audit_events` and `chain_heads`
- **Emission protocol** — the rules governing when and how `emit_audit_event()` is called
- **Chain verification logic** — the algorithm for walking a chain scope and detecting tampering
- **IntegrityStatus** — the scoped integrity assessment derived from evidence under §7
- **Protected fields registry** — the declaration of which fields per table are included in `payload_digest`
- **Lawful write path enumeration** — what constitutes a valid execution context for chain emission

### DOM-OPS-002 Explicitly DOES NOT Own

- Business domain truth (balances, attendance, purchases)
- Constitutional economic policy truth (owned by DOM-CLASS / DOM-ECON governance)
- Feature enablement policy
- General operational telemetry and structured logs (owned by `DOM-OPS-001`)
- Incident lifecycle management (owned by `DOM-OPS-001`)

---

## 2. Schema Authority

### 2.1 `audit_events` (Append-Only)

| Column | Type | Nullable | Notes |
|---|---|---|---|
| `id` | Integer | No | Primary key |
| `chain_scope` | String(64) | No | `"class:{uuid}"` or `"system"` |
| `sequence_number` | Integer | No | Monotonically increasing per scope |
| `previous_hash` | String(64) | No | `"genesis"` for first entry |
| `event_hash` | String(64) | No | HMAC-SHA256; unique across all events |
| `table_name` | String(64) | No | Protected table name |
| `row_pk` | String(64) | No | String-cast primary key of the protected row |
| `operation` | String(16) | No | `INSERT` / `UPDATE` / `DELETE` / `TRANSITION` |
| `actor_type` | String(32) | Yes | `"teacher"` / `"student"` / `"sysadmin"` / `"system"` |
| `actor_id_hash` | String(64) | Yes | Hashed seat actor identifier; never a User identifier |
| `class_id` | String(36) | Yes | UUID of the owning class |
| `seat_id` | Integer | Yes | Seat anchor if applicable |
| `feat_id` | String(32) | Yes | Active FEAT name at emit time |
| `idempotency_key` | String(128) | Yes | Caller-provided idempotency key |
| `correlation_id` | String(64) | Yes | Propagated from the active FEAT context |
| `request_id` | String(64) | Yes | HTTP request identifier |
| `payload_digest` | String(64) | No | SHA-256 of canonical protected field values |
| `context_digest` | String(64) | No | SHA-256 of actor context fields |
| `created_at_utc` | DateTime(tz) | No | UTC timestamp of emission |
| `signer_key_id` | String(16) | No | Key rotation label (e.g., `"v1"`) |
| `signature_version` | Integer | No | HMAC schema version |
| `hmac_signature` | String(64) | No | Copy of `event_hash` for fast provenance checks |

Unique constraints: `event_hash`; `(chain_scope, sequence_number)`.

### 2.2 `chain_heads`

One row per chain scope. Locked with `SELECT FOR UPDATE` on every emit to provide atomic sequence management.

| Column | Type | Nullable | Notes |
|---|---|---|---|
| `chain_scope` | String(64) | No | Primary key |
| `latest_hash` | String(64) | No | `event_hash` of the most recent event |
| `latest_sequence` | Integer | No | Most recent sequence number |
| `event_count` | Integer | No | Total events in this scope |
| `last_updated_utc` | DateTime(tz) | No | UTC timestamp of last update |

### 2.3 Derived integrity status

`IntegrityStatus` in INV-ARC-016 §§VI and IX describes the outcome of verification. Operations derives it from evidence for the scope and records examined. Migration `7c3d4e5f6a7b` retired the recomputable `integrity_status` singleton. A fresh schema requires the lineage tables in §§2.1–2.2. Incident lifecycle and publication remain subject to DOM-OPS-001.

### 2.4 Allowlisted Write Paths

Only the following code paths may write to tables owned by this domain:

| Table | Allowlisted Path |
|---|---|
| `audit_events` | `app/services/audit_service.py` → `emit_audit_event()` |
| `chain_heads` | `app/services/audit_service.py` → `emit_audit_event()` |

Economic policy is recorded in each owning domain's own append-only table (`DOM-CLASS-003` §V); where §5.4 registers such a table as protected, its rows SHALL emit lineage exclusively through lawful FEAT-orchestrated execution paths. *(1.2: the class-wide `policy_versions` / `policy_transitions` tables formerly named here were retired by operator ruling 2026-09-30 and dropped; no audit event was ever emitted for them.)*

---

### 2.5 Credential lifecycle outcome envelope

Credential lifecycle events prove operational behavior, not historical ownership.
They use the existing `emit_audit_event` boundary in an active authorized FEAT and
are non-identifying by construction, not guaranteed absolutely anonymous. This is
an explicit event envelope; it does not declare User or credential rows to be
protected-row snapshots or fabricate an ownership/lineage proof.

| Envelope field | Rule |
|---|---|
| Event identifier | Independently generated random identifier; never derived from a principal, credential or request payload |
| FEAT/action | Fixed contract/action identifiers (ACT-IDEN-101/102/105/106/107/108 and the destruction outcome) |
| Execution mode | Interactive principal operation, system retention or system expiry. No principal identifier |
| Stage transition/outcome | Closed before/after stage values and outcome category; no arbitrary metadata |
| Timestamp | Canonical UTC occurrence time |
| Correlation/request/idempotency identifiers | Independently generated opaque identifiers only; no identity-derived values or surviving ownership map |
| Error category | Coarse allowlisted category, never a raw assertion, response or exception |

For the `audit_events` representation, register the event category
`credential_lifecycle_outcome`: `table_name` is that category, `row_pk` is the independent
event identifier (not a User, credential or operation-row key), `operation` is TRANSITION,
`chain_scope` is system, and class/Seat/actor-id-hash fields are absent. `actor_type`
records teacher, sysadmin or system execution kind without identity. The canonical
protected payload for this event envelope contains only fixed action, execution mode,
before/after stage, outcome and optional coarse error category. Hashing those
non-identifying values is permitted; hashing prohibited identity data is not.
This new category is an outcome event, not a new protected-row registry entry in §5.4.
Existing financial protected-row fields, signature formats and lineage rules are unchanged.

No principal identifier, WebAuthn user handle, credential identifier, username,
credential label, authentication secret, verifier, identity-derived hash/digest or
persistent recoverable ownership association is permitted anywhere in the envelope.
An independent correlation ID is permitted only when it cannot independently reconstruct
principal ownership. A temporary association exists only in live Identity-owned operation
state, which is erased with that state/principal.

Audit rows remain append-only in the existing system chain. Principal deletion leaves
no identifying field or recoverable mapping in that chain, so preserving it does not
preserve an identity archive. Correlation packs, application/access logs, exports,
secondary indexes and other observability storage SHALL NOT defeat that boundary by
retaining token-bearing URLs, identity mappings or prohibited digests.

Successful activation, revocation and destruction commit their outcomes
atomically. Duplicate completion emits no additional mutation outcome. After an
authorized action rolls back, a separate lawful failure-audit execution may
record the permitted failure class. FEAT-IDEN-007 requires this separate
execution after an authorized confirmed rollback. No partial mutation or surviving cleanup
target is authorized. Existing immutable historical outcomes stay as issued.
FEAT-IDEN-108 may report non-identifying aggregate expiry results.

### 2.6 Lawful destruction evidence

Destroying a Seat or class removes its Jobs rows by cascade. So that lawful destruction can be told from unauthorized deletion, the destroying command emits signed evidence through `emit_audit_event()` in the same transaction as the deletion, before it deletes anything:

| Destruction | Event |
|---|---|
| A student Seat, class surviving | One per contract the Seat holds: `table_name = job_contracts`, `row_pk` = contract id, `operation = DELETE` |
| A class | One: `table_name = classes`, `row_pk` = `class_id`, `operation = DELETE` |

Each is written to the class chain. It is an event envelope like §2.5, not a snapshot of the row. Its payload has no business fields. `seat_id`, `actor_id_hash` and every principal identifier are absent, and it carries no text or digest of text.

Every command that destroys a Seat or class emits this evidence. The authorized emitters are `FEAT-IDEN-006`, `FEAT-CLASS-002` where it delegates to Seat deletion, `FEAT-CLASS-006` and `FEAT-IDEN-007`. No path may delete a Seat or class without it. A Seat without contracts needs no event. The unsigned `seat_id` and `class_id` columns of `audit_events` are never used to decide whether a deletion was lawful.

**Evidence and deletion succeed or fail together.**

- One transaction covers both, with no intermediate commit. If the evidence cannot be written, nothing is deleted. If the deletion fails, the evidence rolls back with it, so an uncommitted deletion leaves no event.
- Before committing, the command confirms that the rows its evidence names are gone.
- Evidence for a row that still exists is `INVALID` under §6.2D, never proof of deletion.

The evidence supports verification only. It is not a tombstone, and no domain may read it to restore, count or attribute a destroyed record.

---

## 3. State Classification

### `audit_events`

| Field | Classification |
|---|---|
| `event_hash` | Authoritative immutable identifier |
| `payload_digest` | Authoritative integrity witness |
| `sequence_number` | Authoritative chain position |
| `previous_hash` | Authoritative chain link |
| All actor / context fields | Authoritative provenance record |

### `chain_heads`

| Field | Classification |
|---|---|
| `latest_hash` | Authoritative current chain tip |
| `latest_sequence` | Authoritative current position |
| `event_count` | Derived count |

---

## 4. Invariants

### INV-OPS-013: Append-Only Audit Chain

`AuditEvent` rows shall never be updated or deleted. Any `UPDATE` or `DELETE` on `audit_events` is prohibited in all environments. Detection of such a modification is an incident.

### INV-OPS-014: Single Legal Emit Path

`emit_audit_event()` in `app/services/audit_service.py` is the only legal write path for `audit_events`. No other code may produce `AuditEvent` rows directly.

### INV-OPS-015: FEAT Context Requirement

`emit_audit_event()` shall raise `AuditContextError` if called outside an active FEAT context or `SystemAuditAuthority`. Direct calls without a context are prohibited.

### INV-OPS-016: HMAC Key Availability

The `AUDIT_HMAC_KEY` environment variable shall be present at application startup. The application shall refuse to start if absent. The key shall be separate from `PEPPER_KEY` and shall never be shared between environments.

### INV-OPS-017: Chain Scope Isolation

Events for class-scoped protected tables shall use chain scope `"class:{class_id}"`. System-level events shall use chain scope `"system"`. Cross-scope chain references are prohibited.

Class-scoped protected tables include, and are not limited to:
- `transactions` — scoped by `class_id`

Any audit event for a class-scoped protected table that does not carry a valid `class_id` is a chain integrity violation.

### INV-OPS-018: UTC Normalization Requirement

All datetime values used in HMAC computation shall be normalized to UTC (`+00:00`) before `isoformat()` is called. The verifier shall apply the same normalization when recomputing event hashes. Mismatched timezone representations are an `INVALID` chain condition.

### INV-OPS-019: Payload Digest Field Parity

The `PROTECTED_FIELDS_BY_TABLE` registry in `app/utils/audit_verifier.py` shall exactly match the fields passed to `audit_protected()` at write time. Missing a field produces a false `INVALID`; an extra field produces a false `INVALID`. Both are prohibited.

### INV-OPS-020: UNVERIFIED Is Not INVALID

A row with `lineage_event_id IS NULL` shall return state `UNVERIFIED`, not `INVALID`. `UNVERIFIED` rows represent a coverage gap and shall not by themselves degrade integrity status. Code, logs, and operator-facing output shall never conflate these two states.

---

## 5. Schema Contract

### 5.1 Canonical Payload

The payload digest is computed over a deterministic JSON string with the following structure:

```
{
  "__table__": <table_name>,
  "__pk__": <str(row_pk)>,
  "__op__": <operation>,
  "__class_id__": <class_id or null>,
  <field_1>: <normalized_value>,
  <field_2>: <normalized_value>,
  ...
}
```

Rules:
- Business fields sorted by key.
- `datetime` values converted to UTC ISO-8601 before serialization.
- `Decimal` values converted to `str`.
- `None` values serialized as JSON `null`.
- JSON produced with `sort_keys=True`, no whitespace (`separators=(",", ":")`).

The digest is `SHA-256(canonical_json_utf8)` expressed as a 64-character hex string.

### 5.2 Context Digest

The context digest is `SHA-256` of the sorted JSON of:
`{feat_id, class_id, actor_type, actor_id_hash, correlation_id, idempotency_key}`

### 5.3 Event Hash (HMAC)

The event hash is `HMAC-SHA256(AUDIT_HMAC_KEY, message)` where `message` is pipe-delimited:

```
{previous_hash}|{chain_scope}|{sequence_number}|{table_name}|{row_pk}|{operation}|{actor_context_json}|{payload_digest}|{created_at_utc_isoformat}
```

`actor_context_json` is the sorted JSON of `{actor_type, actor_id_hash, feat_id, correlation_id}`.

### 5.4 Protected Fields Registry

| Table | Protected Fields |
|---|---|
| `transactions` | `amount`, `account_type`, `type`, `status`, `class_id`, `seat_id`, `description`, `correlation_id` |

The `transactions` row above describes the historical surface; it does not substitute for the canonical V2 `ledger_transaction` registration below.

| Canonical Table | Protected Fields |
|---|---|
| `attendance_interval_invalidation` | `id`, `class_id`, `actor_seat_id`, `target_seat_id`, `opening_event_id`, `closing_event_id`, `recorded_at`, `reason_code`, `idempotency_key`, `correlation_id`, `receipt_json` |
| `payroll_event` | `id`, `class_id`, `payroll_cycle_id`, `actor_seat_id`, `target_seat_id`, `correlation_id`, `idempotency_key`, `policy_uuid`, `mechanism`, `payroll_event_type`, `recorded_at`, `summary_json` |
| `ledger_transaction` (version 2) | `id`, `class_id`, `actor_seat_id`, `target_seat_id`, `mechanism`, `amount_cents`, `timestamp`, `account_type`, `description`, `correlation_id`, `feat_code`, `idempotency_key`, `policy_id`, `type`, `posting_sequence`, `command_reservation_id` |
| `ledger_transaction` (version 3) | `id`, `class_id`, `actor_seat_id`, `target_seat_id`, `mechanism`, `amount_cents`, `timestamp`, `account_type`, `description`, `correlation_id`, `feat_code`, `idempotency_key`, `policy_id`, `type`, `posting_sequence`, `command_reservation_id`, `compensation_origin_locator`, `compensation_amount_cents`, `correction_intent_locator` |

| `job_postings` | `policy_uuid`, `class_id`, `posting_family_id`, `title`, `expectation`, `job_type`, `is_repeating`, `deadline_at`, `spots`, `payout_cents`, `deposit_cents`, `release_cutoff_days`, `acceptance_quota`, `cooldown_cycles`, `rejection_limit`, `release_limit`, `bypass_cwi_warnings`, `text_nonce`, `created_at` |
| `job_contracts` | `id`, `public_id`, `class_id`, `seat_id`, `posting_family_id`, `policy_uuid`, `cycle_start`, `deadline_at`, `accepted_at`, `no_release_acknowledged`, `correlation_id`, `idempotency_key` |
| `job_contract_events` | `id`, `class_id`, `contract_id`, `event_number`, `event_type`, `actor_seat_id`, `amount_cents`, `body`, `text_nonce`, `occurred_at`, `correlation_id`, `idempotency_key` |
| `job_posting_releases` | `posting_family_id`, `class_id`, `released_at`, `actor_seat_id`, `correlation_id`, `idempotency_key` |

The four Jobs registrations use signature version 1's format. The audited row key is `policy_uuid` for a posting and `posting_family_id` for a release decision. `body` is signed as plaintext and stored encrypted. In both tables that carry it, `text_nonce` keeps the digest from being tested by guessing (`DOM-JOB-001` §XII.3). `availability_state` of a posting is mutable and is not signed. These tables have no rows from before lineage, so each row requires it. A row without lineage keeps the state `UNVERIFIED` (INV-ARC-016 §VI) and separately fails the completeness check of §6.2D.

The row marked `ledger_transaction` (version 2) is the retained **signature version 2** registry. Every listed attribute must exist in the model/schema and emitter; signing an absent attribute as `None` is prohibited. Creation freezes all sixteen fields before INSERT, including command reservation, initiating FEAT, command key, and immutable class posting sequence. The FEAT emits that final creation payload once; cursor reconciliation and informational `posted_at` initialization do not alter it. Version 2 changes the protected payload schema, not the HMAC algorithm or key, and does not require re-signing any accepted event.

New Ledger effects use signature version 3 with exactly nineteen model/schema fields: the unchanged
sixteen version-2 fields plus immutable `compensation_origin_locator`, nonnegative integer
`compensation_amount_cents`, and `correction_intent_locator`. Locator columns are nullable
String(128); the cent column permits NULL only on historical rows. New effects explicitly set cents
(zero for non-recovery), without a default or historical backfill. These are fixed before INSERT and
audit emission.

Non-compensation and protection-transfer legs record zero attributable recovery and no compensation
intent; a recovery leg names its opaque original credit and correction intent. The emitter and
verifier select the exact registry by event signature version. Accepted version-2 rows remain
verifiable against their original sixteen fields; newly present compensation fields are not
retroactively added to those signatures and cannot establish historical compensation authority.

Required-field coverage is evaluated against the registry of the linked event's signature version,
never against the newest global registry. A version-2 signature cannot prove any of the three
version-3 compensation fields merely because the model now contains them. A missing registered
attribute or unsupported signature version is unavailable coverage, never a fabricated null. The
HMAC algorithm and signer key are unchanged. No historical audit pointer, token, version or payload
is replaced.

Historical Ledger signature version 1 retains its original field definition and hash-chain inputs. Where the retired persisted `status` input prevents faithful row-payload reconstruction, return DEGRADED with bounded `VERIFIER_COVERAGE_UNAVAILABLE` evidence; canonical creation-proof consumers return UNAVAILABLE; the distinct Ledger-owned reconstruction contract may consume authenticated original envelope/chain observations without treating them as creation proof. A non-NULL historical pointer is not relabeled UNVERIFIED (INV-ARC-016 §VI). Do not fabricate an original status, reinterpret the signature as version 2, rewrite the row, or issue a replacement signature. Historical chain verification remains unchanged; only NULL linkage denotes UNVERIFIED.

The entire `summary_json` is protected, including original interval source IDs, credited seconds, policy locators/rates, allocation version, scheduled-occurrence provenance, original payroll event, correction intent, invalidation ID, and opaque correction/monetary outcome locators. It stores no monetary amounts. The entire nonmonetary `receipt_json` is protected, including accepted preview identity, fingerprint version, intent digest, settlement disposition, and opaque original-outcome locators. Transient audit payload digests do not substitute for a durable command receipt.

These canonical registrations declare authority; they do not attest deployed verifier coverage. Each implemented protected table must register these exact fields in its emitter and verifier. Field parity under INV-OPS-019 is mandatory when implemented. Protected field changes use the lineage-version mechanism (§8.12) and must not retroactively reinterpret old signatures.

Every new invalidation, correction payroll row, and compensation effect emits once after flush and before the single FEAT commit through the existing Operations command path (§6.1); emission failure rolls back the whole business action. `lineage_event_id` is assigned by that protocol rather than hashed circularly as its own payload. The mandatory audit pointer under `INV-ARC-016` §V is narrowly scoped and grants no general exception for other-domain internal FKs. Additional tables shall be registered before implementation, in coordination with owning domain authority and lawful FEAT execution.

### 5.5 Chain Scope Resolution

```
class_id present  →  "class:{class_id}"
class_id absent   →  "system"
```

Per-class `ChainHead` rows are bootstrapped lazily on first emit for that class.

**Economic policy tables** are class-scoped. When one is registered in §5.4, its audit chain scope is always `"class:{class_id}"`; there is no system-scoped chain for economic policy. A row of one emitted without a `class_id` is an `INVALID` chain condition and MUST be reported as a scoped integrity failure.

---

## 6. State Transitions

### 6.1 Chain Emit Flow

```
caller enters FEAT context
  → domain mutation executes
  → db.session.flush() (row.id assigned)
  → audit_protected() called
      → emit_audit_event() called
          → ChainHead acquired with SELECT FOR UPDATE
          → AuditEvent constructed (sequence, hashes computed)
          → AuditEvent flushed
          → ChainHead updated atomically
          → row.lineage_event_id, lineage_token, lineage_version set
          → policy transition lineage activation recorded if applicable
  → FEAT transaction commits
```

For `payroll_event` and `attendance_interval_invalidation`, the creation protocol is `INSERT →
initialize complete linkage once → commit`. The owning PROD FEAT freezes every business field,
including all of `summary_json` or the complete nonmonetary `receipt_json`, before INSERT.
Operations emits the §5.4 payload through `audit_protected()` after flush and attaches
`lineage_event_id`, `lineage_token`, and `lineage_version` together exactly once in that same
creating transaction.

This initialization is the sole exception to an UPDATE prohibition: business fields cannot change
even before commit, and no field, including linkage, can change after commit. Only FEAT-PROD-005 may
originate invalidation creation evidence. FEAT-PROD-003/004/005 may originate payroll creation
evidence; FEAT-STOR-003 may do so only for its incorporated productivity-insurance `manual_credit`
command (FEAT-STOR-003 §VIII, DOM-PROD-001 §VIII).

Both application and database guards SHALL reject late attachment, replacement, partial linkage, and creation without required lineage. The database defers the creation check until transaction completion and checks the final persisted row and matching creation event; Operations' application guard additionally checks the canonical protected payload digest. Privileged SQL does not become a lawful write path through satisfying structural linkage constraints; the strict verifier remains responsible for cryptographic chain and payload proof (`INV-ARC-016` §V/IX). Emission, initialization, or commit validation failure rolls back business rows, Ledger effects, and audit chain changes together. Existing lifecycle guards govern seat/class destruction. Historical NULL linkage remains UNVERIFIED and SHALL NOT be backfilled or signed by this rollout.

### 6.2 Pure Creation-Evidence Query

`verified_creation_evidence(table, row, class_id, required_fields?)` is an Operations-owned public pure query. It returns unavailable (`None`) unless strict scoped pointer/token/version, exact linked-version field coverage, current protected payload and complete class-chain/head verification all succeed. Its immutable `VerifiedCreationEvidence` contains `table_name`, `row_pk`, `class_id`, `lineage_event_id`, `lineage_token`, `signature_version`, exact `protected_fields`, and immutable `protected_values`. It contains no client-supplied verification boolean; unavailable evidence grants no authority. Missing model attributes are not synthesized as null.

For correction execution, the originating FEAT obtains the complete source/candidate requirements from Ledger, invokes this Operations query for every required record, and supplies the resulting typed scoped evidence to Ledger. Ledger matches all identities, linked versions, required coverage and protected monetary facts to its own current locked records before deriving a recovery cap or posting. Ledger does not call Operations or import its internal class/registry; this cross-domain composition belongs only to the FEAT under INV-ARC-021 §V.1/VII. The display-only exception does not authorize runtime compensation decisions.

### 6.2A Pure historical audit coverage diagnostics

The historical reconstruction FEATs also compose the unchanged canonical §6.2 query for modern
sources and §6.2A observations for old sources. These observations can be accepted as coverage
metadata by Ledger's separate reconstruction evidence; they do not expand original signed fields or
relabel original lawfulness. Legacy NULL linkage remains UNVERIFIED. Retired v1 status that cannot
be faithfully reproduced remains DEGRADED with VERIFIER_COVERAGE_UNAVAILABLE; its complete linked
envelope/chain is still checked.

Missing coverage differs from authenticated payload/HMAC/chain/scope contradiction, which remains
INVALID and denies recovery. Coverage-only inability is not diagnosed as actual tampering; known
contradictions cannot be suppressed as a coverage gap. New business and monetary writes still
require complete current lawful lineage.

These diagnostics are read-side interpretation of retained historical state: they create no state,
supply no alternate path for creating new state, and do not persist a competing semantic authority
(`SOP-DB-004` §VII).


Operations owns `diagnose_historical_audit_coverage(table, row, class_id, *, source_descriptor=None,
emitter_provenance=None, max_chain_events=1000)`, composed directly
through FEAT-PROD-005/003 reconstruction coordination. Incorporates
[SPEC-PROD-002](../SPEC/SPEC-PROD-002_HISTORICAL_ATTENDANCE_PROOF_ASSESSMENT.md) §V, VII–VIII for
exact original envelope/field coverage and bounded pure diagnostics.

The batch query `diagnose_historical_audit_coverages(table, rows, class_id, *,
max_chain_events=1000, max_rows=1000)` returns one immutable observation per scoped row and walks
the complete class chain once per invocation. Both budgets are positive integers at most 1000; there
is no caller-supplied chain-verification override or persisted cache. Historical
descriptor/provenance parameters remain unavailable for record assignment in this phase and reject
non-null caller values.

It reports linked-event scope, complete chain/head envelope authentication, version,
confirmed/candidate field coverage and unavailable original protected values independently. A
verified chain prefix is insufficient. Scalar head observations before and after the complete walk
must agree; concurrent legitimate advancement returns unavailable EVIDENCE_CHANGED_DURING_READ,
never a false integrity failure. No row locks or transaction mutation are used.

Excessive or unavailable chain evidence produces unavailable completeness. No autoflush,
integrity-status mutation, signature repair or audit emission is allowed.

Version 1 is not a per-record emitter identifier. Explicit exact-source descriptor and independently established emitter provenance are needed before confirmed field coverage. The deployed eleven-field payload cannot be replaced by the retired eight-field verifier registry. Original creation status cannot be supplied from today's cursor or guessed values. Even authenticated envelope/chain evidence never returns `VerifiedCreationEvidence`, establishes unsigned facts, or overrides canonical §6.2. Diagnostic observations remain separate from INV-ARC-016's four canonical lineage states. Current v2/v3 payload verification is unchanged.

### 6.2B Immutable reversal linkage coverage

DOM-LED-001 §VII.0 and FEAT-LED-002 §VII.2/4 require an immutable new reversal effect containing original-effect and correlation linkage; originals are not modified. ORM/PostgreSQL guards freeze the retained historical `reversal_transaction_id` after INSERT. It is not an authoritative monetary or posting input and is not newly added to any signed payload. Ledger audit versions 2 and 3 keep their exact original sixteen- and nineteen-field protected registries; historical signatures, envelopes and audit coverage are unchanged. The new reversal effect receives its normal current lawful creation lineage. Audit records may describe the new reversal's ID without mutating the original row.

### 6.2C Bounded batch creation-evidence query

Operations owns `verified_creation_evidences(items, class_id, *, required_fields=(), max_chain_events, max_rows)`, the batch form of §6.2 for FEATs that must prove many records in one class. `items` are `(table, row)` pairs. It returns an immutable `CreationEvidenceBatch` holding one §6.2 result per item, in request order, plus a `chain_status` (`COMPLETE`, `UNAVAILABLE` or `INVALID`) and a reason. Reuse is confined to the single invocation: the complete class chain is walked and authenticated once, and every item then receives every row-specific §6.2 check (scoped pointer, INSERT linkage, token and signature version, exact linked-version field coverage including `required_fields`, current protected payload digest) against that walk. A `None` entry under `COMPLETE` is a row-specific proof failure and grants no authority.

Both budgets are server-owned ceilings (`CREATION_PROOF_MAX_CHAIN_EVENTS`,
`CREATION_PROOF_MAX_ROWS`); callers may lower them, never raise them, and invalid budgets are
rejected before any read. A chain or row count beyond its budget returns every entry unavailable; a
verified chain prefix is never treated as a complete chain. The chain head is read as an independent
scalar snapshot before and after the walk, never from a cached mutable ORM row.

Disagreement returns unavailable `EVIDENCE_CHANGED_DURING_READ`; a missing head, missing signing key
or infrastructure failure returns unavailable; a malformed head, continuity break, HMAC mismatch or
head/walk disagreement returns `INVALID`. In every non-`COMPLETE` outcome all entries are
unavailable.

There is no persisted proof cache, mutable verification flag, caller-supplied verification result or
bypass; the query runs without autoflush, locks or writes, so previews stay pure and commands keep
their atomicity and existing integrity denials. The single-row §6.2 query is unchanged.
FEAT-PROD-005/003/006 reconstruction and Ledger reversal-input coordination compose this query in
place of one §6.2 call per record.

### 6.2D Contract-evidence completeness query

§6.2 starts from a row, so it cannot see a row that was deleted. Operations owns a pure query that compares signed events with rows in both directions, over the existing chain. The originating FEAT supplies the current Jobs and Policies rows; Operations supplies the events and the conclusion (INV-ARC-021 §V.1). It returns `COMPLETE`, `INVALID` or `UNAVAILABLE` with a bounded reason. Anything but `COMPLETE` grants no authority.

**One contract**, used before every change or settlement. All of these must hold:

1. Each supplied row has exactly one linked INSERT event, whose HMAC verifies and whose digest matches the row's current protected fields.
2. The INSERT events found for the contract's signed `correlation_id` in the Jobs tables match the supplied contract and event rows exactly. None is missing on either side. The accepted posting version and the family's release decision are looked up by their row keys: each has both a row and an INSERT event, or, for a release decision, neither.
3. `event_number` runs from 1 without gaps, in the same order as the signed chain sequence.
4. The complete class chain and its head verify in the same invocation, under the walk, budget and outcome rules of §6.2C. A row outside a continuous chain is not lawful (INV-ARC-016 §V).

The cost therefore grows with the class chain. A chain beyond the §6.2C budget is `UNAVAILABLE`, and the command refuses.

**One class**, used by §6.3 after the complete chain walk. In addition:

1. Every signed `job_contracts` INSERT has a live row or a signed DELETE under §2.6.
2. No row exists for a contract or class with a signed DELETE.
3. Every live contract passes the one-contract conditions, and every signed posting or release-decision INSERT has a live row that matches it.
4. The contract's Ledger effects verify under their own registration and satisfy the provenance rule the owning domain states (`DOM-JOB-001` §XII.4).

When the class is gone, its signed `classes` DELETE stands for every missing contract, posting and release decision, and conditions 1, 3 and 4 have no live rows to test.

The chain head is read again after the rows. If it differs from the head the walk verified, the result is `UNAVAILABLE` (`EVIDENCE_CHANGED_DURING_READ`), never `INVALID`, so a lawful concurrent commit raises no false alarm.

Otherwise, a signed INSERT with neither a row nor destruction evidence is an unauthorized deletion and is `INVALID`.

**Limits.** This query makes tampering evident to the scheduled and command-time checks when the person tampering can write to the database but does not hold `AUDIT_HMAC_KEY`. It does not make records tamper-proof, and no document or page may describe it that way. The known limits are:

- A holder of the signing key can forge evidence.
- Someone who bypasses the append-only guards can remove the newest events of a class chain, together with their rows, and rewrite the unsigned chain head to match. The shorter chain is then consistent. This applies to every protected table, not only Jobs. Detecting it needs a copy of the chain head outside the database, which this document does not authorize.
- Deletion of a whole contract is found by the class form, not by a command on another contract.

### 6.3 Scheduled checks and fresh-install acceptance

In the same one-class execution, after a chain that contains Jobs events verifies, the nightly job applies the class form of §6.2D and reduces its result to the same bounded outcome. A head that moves during it is handled like one that moves during the walk: the scope is checked once more, then reported `DEGRADED`.

The nightly job inspects each stored head with `verify_chain(scope)`. The chain head is read as an independent scalar snapshot before and after the walk. The walk covers every event through one past the head and checks sequence, continuity and HMAC. `VERIFIED` is returned only when the walk ends exactly at the head (sequence, event count and hash); a head/walk disagreement is `INVALID` (`CHAIN_HEAD_MISMATCH`). A head that moves during the walk, a missing head, a missing signing key, a walk limit below the head or an infrastructure failure is `DEGRADED`; a scope whose head moves is walked once more before it is reported. A verified chain prefix is never reported as `VERIFIED`. An empty set of scopes supplies no evidence of business execution. The coordinator reads only the `chain_scope` keys of `chain_heads` and dispatches one verification execution per scope under DOM-OPS-001 INV-OPS-005A. Each execution reduces its result to state, failure type, events walked and duration before it returns; no scope or class identifier leaves it. The coordinator appends one aggregate run record (counts per state and dispatch failures, never identifiers) to append-only evidence. The derived `invariant_verification` outcome is read from the newest record by `/health/status`, which never runs a check.

Fresh-install acceptance requires a known class, a protected record created by its authorized FEAT and a nonempty creation proof under §6.2 or §6.2C. Check the expected record, INSERT event, protected payload and complete chain against the expected head (sequence, event count and hash). A partial walk, empty request, absent row proof or unavailable verification cannot satisfy acceptance. Operational evidence handling and class-scoped application access follow DOM-OPS-001.

---

## 7. Lineage State Taxonomy (Operational Semantics)

This taxonomy is defined as canonical in `INV-ARC-016`. The operational semantics for this domain are:

| State | Detection condition | Scoped integrity outcome |
|---|---|---|
| `VERIFIED` | Complete chain and HMAC verified, linked protected payload matches | Verified for the evidence examined |
| `UNVERIFIED` | `lineage_event_id IS NULL` | Coverage gap |
| `INVALID` | Chain broken, HMAC mismatch, or payload mismatch | Degrade status and treat as an incident |
| `DEGRADED` | Verifier cannot establish integrity | Degrade status with reason; distinguish unavailable evidence from an integrity breach |

---

## 8. Edge Case Decisions

1. **`lineage_token` is a pointer, not proof.** `lineage_token` (copy of `AuditEvent.hmac_signature`) enables a fast "row was touched by the audit system" pre-check only. Canonical proof of lawfulness requires both payload digest match and a continuous chain walk.

2. **`UNVERIFIED` is not `INVALID`.** Rows with `lineage_event_id IS NULL` predate lineage rollout. Operators shall track coverage toward zero; the verifier shall not treat them as incidents.

3. **Per-class lazy genesis.** A `ChainHead` for `class:{class_id}` is created on first emit for that class. The `ChainHead` for `"system"` may be seeded at bootstrap.

4. **`SystemAuditAuthority` is not a FEAT.** It carries no business actor fields and shall not be used inside business mutation paths. INV-ARC-016 §IX limits it to genesis bootstrap and authorized verifier operations. The derived assessment in §2.3 needs no singleton writer.

5. **`SystemAuditAuthority` thread-local ownership.** The `_system_audit_ctx` thread-local lives in `app/feats/base.py` to avoid circular imports. `app/services/audit_service.py` accesses it via late import.

6. **Sequence gaps are detectable deletions.** If an `AuditEvent` row is deleted from a chain, the verifier detects a `SEQUENCE_GAP` at the missing sequence number. This is an `INVALID` condition.

7. **Payload digest mismatch is a tampered row.** If a protected row's current field values do not hash to the `payload_digest` on its linked `AuditEvent`, the row was mutated outside the canonical write path.

8. Constitutional economic policy lineage is the owning domains' own append-only tables (`DOM-CLASS-003` §V). A table among them that §5.4 registers is subject to the same lawful-lineage verification requirements as monetary truth. (The retired class-wide lineage tables are no longer part of this list.)

9. **UTC normalization is mandatory for HMAC recomputation.** `emit_audit_event()` computes the event hash using `datetime.now(timezone.utc).isoformat()` which yields `+00:00`. PostgreSQL/SQLAlchemy may return stored `TIMESTAMPTZ` values in the local session timezone. The verifier shall normalize all retrieved datetimes to UTC before recomputation.

10. **No HMAC reuse across scopes.** The chain scope is a field in the HMAC message, ensuring that an event from one class chain cannot be replayed into another.

11. **One emit per row creation.** (A §2.6 destruction event is not a creation event and does not count.) `audit_protected()` shall be called exactly once per protected row creation, immediately after `flush()` and before the owning transaction commits. Re-invocations for the same row without a state change are prohibited.

12. **`lineage_version` tracks schema evolution.** When the HMAC schema or canonical payload format changes, `signature_version` and `signer_key_id` enable the verifier to apply the correct recomputation logic per event.

13. **Incident history.** A current verification result alone cannot establish the UTC onset or duration of a past incident. Operational incident evidence follows DOM-OPS-001.

---

## 9. Amendment

**Version 1.19 (2026-12-31)** Retires the standalone attendance assessment per owner decision. Domain evidence queries and the correction requirements of FEAT-PROD-005/003 remain unchanged.

Version 1.18 (2026-12-23; owner rulings on Jobs) registers four Jobs tables in §5.4, adds signed destruction evidence (§2.6) and the completeness query (§6.2D), and applies it nightly (§6.3). The canonical payload, HMAC message, signature versions and emit path are unchanged, and no existing event is reinterpreted. Records the limits of detection. Contract only; no runtime registry change is included.


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Keep the current outcome envelope and retire external provider dispatch audit requirements.
Version 1.16 (2026-12-20; owner rulings AC-3, AC-4, AC-7) restores the status signal for the §6.3 scheduled walk: one read-only execution per `chain_heads` scope under DOM-OPS-001 INV-OPS-005A, an append-only aggregate run record without identifiers, and the derived `invariant_verification` outcome read by `/health/status`. Supersedes 1.15's "no status signal consumes them". Public status page presentation is unchanged.

Version 1.15 (2026-12-20) makes the §6.3 scheduled walk complete: it runs to the stored head and reports `VERIFIED` only for the complete chain, matching §7 and INV-ARC-016 §VI. Supersedes the 1,000-event bounded walk, which labelled a verified prefix `VERIFIED` and could not see a removed tail. Status-signal publication and INV-OPS-005A single-scope dispatch are unchanged and tracked separately.

**Ratified v1.14 · 2026-12-16 · #1972.** Separate atomic destruction evidence from target-free reconciliation evidence.

Version 1.12 (2026-11-15) supersedes the singleton schema and writer with derived integrity assessments under INV-ARC-016 §§VI and IX. It distinguishes bounded scheduled diagnostics from protected-row acceptance against a complete class head. Audit emission, signature versions and scheduled execution remain governed by their existing contracts.

Version 1.11 (2026-10-06) clarifies that §6.2A diagnostics are read-side interpretation of lawful historical state only, consistent with the owner's compatibility ruling in `SOP-DB-004` §VII–VIII. Supersedes no query, evidence rule or integrity outcome.

Version 1.10 (2026-10-04) adds §6.2C's bounded batch form of the §6.2 creation-evidence query, so a batch walks each unchanged class chain once instead of once per record. Supersedes no proof requirement: every row-specific §6.2 check, the complete-chain requirement and fail-closed unavailability are retained, and no proof cache, verification flag or bypass is authorized.

Version 1.9 (2026-10-03) clarifies immutable exact-reversal linkage and frozen retained original pointers under §6.2B. Supersedes no signed registry or historical evidence.


Version 1.8 (2026-10-03) incorporates SPEC-PROD-002 §VII for FEAT-PROD-005/003 historical reconstruction observations alongside FEAT-PROD-006. Supersedes diagnostic-only consumer restriction, without changing canonical lineage taxonomy, verifier/signature versions, protected fields or new-write requirements. No original linkage/status replacement, status guess or historical signing is authorized.


Version 1.7 (2026-10-03) adds §6.2A's bounded historical envelope/coverage diagnostic query only. Supersedes no canonical payload registry, lineage taxonomy, typed creation proof or lawful write protocol.


Version 1.3 (2026-10-03) supersedes 1.2's incomplete protected registry for interval and payroll correction execution. Authority derives from `INV-CORE-000` §III.1–6, `INV-ARC-006` §V, `INV-ARC-016` §V–VI/IX, and `INV-ARC-021` §V/VII. Operations owns emission/verification only; eligibility and monetary conclusions remain owned by their respective domains. No runtime registry change is included.


Revisions must preserve the append-only guarantee for `audit_events`, the HMAC chain integrity algorithm, the `UNVERIFIED ≠ INVALID` distinction, and the two-path lawful write model. Any change to the canonical payload format or HMAC message structure shall increment `signature_version`.

Audit metadata must not copy authentication principal IDs, including a teacher alias.
The removed `teacher_id` was outside the signed event/context inputs; removing that
column preserves accepted chain hashes. Class attribution remains `seat_id` and `class_id`.

Version 1.4 (2026-10-03) supersedes the unqualified payroll UPDATE prohibition only for complete, one-time linkage initialization in the creating transaction (§6.1). It requires immutable business fields before INSERT, permanent linkage immutability after commit, deferred creation enforcement, and atomic audit failure rollback. Historical records remain untouched.

Version 1.6 (2026-10-03) registers nineteen-field Ledger signature version 3 while preserving exact sixteen-field version-2 verification, and applies the protected invalidation triple-linkage creation protocol. It supersedes future-only compensation registration and incomplete invalidation linkage without reinterpreting historical signatures.

Version 1.5 (2026-10-03) registers the sixteen implemented immutable Ledger creation fields under signature version 2; the three prospective compensation fields require their own later registered version before correction implementation. It supersedes stored-status payload registration for new Ledger events without reinterpreting historical version 1 signatures.

**2026-11-23 amendment:** Records the approved credential-lifecycle validation/outcome boundary. No identity archive, financial lineage relaxation or deployed-behavior claim is introduced.
