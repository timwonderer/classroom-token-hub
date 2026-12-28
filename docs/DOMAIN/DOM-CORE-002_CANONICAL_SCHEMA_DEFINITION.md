# DOM-CORE-002: Canonical Schema Definition

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| DOM-CORE-002 | 1.28 | 2026-12-28 | 1.27 | Constitutional |

---

## I. Purpose

To define the **canonical runtime schema** of the system as a direct expression of domain authority.

This document defines the **only valid set of runtime tables**, their responsibilities, and their structural constraints.

---

## II. Scope

This document applies to all runtime tables supporting:

- Identity and class binding
- Economic activity and financial recording
- Attendance and mobility tracking
- Obligation lifecycle and entitlement issuance
- Store interaction and redemption
- Operational observability and audit
- Interpretation and analytics
- Support and communication systems

---

## III. Authority

Foundational. Subordinate to `INV-CORE-000`, `INV-CORE-001`, and `DOM-CORE-000`.

### Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`
- `docs/DOMAIN/DOM-CORE-000_DOMAIN_FOUNDATION.md`

This document is the authoritative definition of the V2 runtime schema.

- The runtime schema **consists exclusively of the tables defined in this document**.
- Any deviation in implementation is considered **non-compliant**.
- The presence of additional tables in the database does not grant them validity.

---

## IV. Global Schema Invariants

### 1. Seat-Scoped Isolation

All class-scoped state is anchored to:

- `seat_id` (actor scope)
- `class_id` (universe boundary)

No table relies on indirect or inferred scope.

---

### 2. Domain Ownership

Each table has exactly one owning domain.

- Only the owning domain defines constraints and mutation authority
- Cross-domain access does not imply shared ownership

---

### 3. Event-Log Authority

Authoritative state is represented as:

- Immutable event records, or
- Explicit state tables derived from those events

No implicit state exists.

---

### 4. Domain Blindness (Ledger Constraint)

The Ledger domain does not encode business meaning.

- No policy identifiers
- No product abstractions
- No domain-specific classification beyond operational category

---

### 5. No Label-Based Authority

Fields such as:

- `block`
- `period`
- any human-readable grouping label

are not used for:

- scoping
- uniqueness constraints
- identity resolution

Labels are metadata only.

---

### 6. Global Idempotency

All write operations include:

- `idempotency_key`

The system guarantees:

- no duplicate side effects
- deterministic replay safety

---

### 7. Class Scope Resolution

`join_code` is a user-facing alias only.

- It is not used for internal scoping
- All internal relationships resolve through `class_id`

---

## V. Canonical Domain Tables

---

### 1. Identity & Class Binding (DOM-IDEN-001)

**Purpose:** Define global identity and class-local actor binding.

**Tables:**

- `users` — global login principal; `user_role ∈ {STUDENT, TEACHER, SYSADMIN}`
- `seats` — class-local participant binding; `role ∈ {STUDENT, TEACHER}`
- `classes` — class universe anchor; `class_id` (UUID) is the canonical boundary
- `identity_profiles` — display identity; one-to-one with `seats`

**Composition tables** (EXTINCT TABLES - FOR REMOVAL):

- `user_invite_tokens` — short-lived provisioning tokens for teacher account creation; CASCADE-deleted on first use
> In V2, teacher self create accounts without invite code. This table is now obsolete.

- `user_recovery_tokens` — time-limited credential recovery tokens; CASCADE-deleted on redemption
> In V2, teacher account is recovered by student consensus model per DOM-IDEN-003_TEACHER_IDENTITY_ARCHITECTURE. Student account is recovered by teacher-issued recovery code per DOM-IDEN-002_STUDENT_IDENTITY_ARCHITECTURE. This table is now obsolete

**Invariant:** `User.user_role = SYSADMIN` is the sole expression of system-administrator
identity. No separate `system_admins`, `admin_credentials`, or
`system_admin_credentials` table may define identity authority.

**Migration note:** Legacy split credential tables such as `teacher_credentials` and
`system_admin_credentials` are migration artifacts only. They do not define runtime
authority in v2 and must not be treated as canonical schema surfaces.

**Recovery, authentication and provisioning-staging tables** (owned by DOM-IDEN-003):

- `recovery_requests` — teacher credential recovery lifecycle; at most one pending per user
- `student_recovery_codes` — per-student verification codes; child of `recovery_requests`, CASCADE-deleted
- `recovery_class_challenges` — per-class proof and confirmation state for one teacher recovery attempt; child of `recovery_requests`, CASCADE-deleted (DOM-IDEN-003 §IX)
- `passkey_credentials` — WebAuthn/FIDO2 credential bindings; owned by `users.id`
- `credential_operations` — Identity-owned, per-principal credential-lifecycle operation state (SPEC-IDEN-002; DOM-IDEN-003 §VII.A); holds no class scope and no PII (registered in 1.22)
- `teacher_signup_attempts` — encrypted, expiring staging record for initial teacher provisioning; grants no authority; consumed atomically by provisioning (DOM-IDEN-003 §V, §VII; registered in 1.10)

**`users.credential_generation`:** `Integer`, NOT NULL, default `1`. Identity's monotonic credential generation; advanced atomically by credential activation, replacement or removal (DOM-IDEN-003 §VII.A).

**`passkey_credentials`** retains its existing row ID, user FK, unique credential ID,
management label and creation/last-used timestamps. Verified `public_key_cose`
is non-null binary COSE data and `sign_count` is a non-null big integer in
0…4294967295. The account handle is derived from the owning UUID.

**`credential_operations`** holds transient Identity state without class scope:

| Column | Rule |
|---|---|
| `id` | Random UUID primary key |
| `user_id`, `authorized_generation` | Principal FK and current generation; both absent only for a uniform unresolved sign-in attempt. Principal deletion cascades |
| `purpose`, `expected_role` | Sign-in, enrollment or TOTP replacement; teacher or sysadmin |
| `session_binding_hash` | Session binding verifier |
| `deadline_at` | Fixed operation deadline |
| `challenge_hash`, `challenge_expires_at` | Bounded single-use challenge; clear at consumption |
| `pending_totp_encrypted` | Present only while a proved replacement awaits confirmation |

Permit at most one active credential-management operation per principal;
separate sign-in ceremonies do not grant management authority. No terminal
receipt, provider continuation or hardware metadata persists.

---

### 2. Class Configuration (DOM-CLASS-001)

**Purpose:** Define class-level directives, feature enablement, and class-owned configuration.

**Tables:**

- `class_features`
- `economic_engine` — class-level economic configuration and projection state; append-only versions, each with the `effective_at` from which it governs (`DOM-CLASS-003` §VII; 1.12)
- `feature_settings` — per-class economy policy configuration that applies when a feature is enabled; enablement itself stays in `class_features` (DOM-CLASS-001 §VI; DOM-POL-001A §IV; registered in 1.10)

Policy definition tables — `rent_settings`, `payroll_settings`, `hall_pass_settings`, `store_products`, `store_item_visibility`, and `insurance_policies` — are **not** Class Configuration authority. They are stored in the Policies repository (`DOM-POL-001`) as immutable, append-only version rows. Policies does not originate mutations; the domain that initiates a change (Class Config UI submissions, insurance authoring, store curation, etc.) submits a new definition and Policies records it under a new `policy_uuid`. The consuming operational domain — `DOM-OBL-001` for rent, `DOM-PROD-001` for payroll and hall-pass, `DOM-STORE-001` for store/entitlements, the Insurance operational flow for insurance — reads the current `policy_uuid` and owns only the operational facts that result (bill cycles, payroll events, hall-pass logs, entitlement events, etc.). See `DOM-POL-001` §V and §X.

`banking_settings` (savings APY, overdraft fees, interest calculation, disbursement schedule) is **not** a policy repository concern. Its content is inherently Class Configuration → `economic_engine` business, governed by `DOM-CLASS-001` (schema ownership) and `DOM-CLASS-002` (economy governance: interest formulas, overdraft behavior). Class-level economic evolution is versioned by the `economic_engine` rows themselves (`DOM-CLASS-003` §V), not through the Policies repository.

**Prohibited:** No persisted compute-result caches (e.g., `payroll_cache`). Computed values are derived on read from authoritative event tables or recomputed by services.

---

### 3. Productivity & Payroll (DOM-PROD-001)

**Purpose:** Record productivity participation facts, approved hall-pass consumption, and payroll business events.

**Tables:**

- `attendance_sessions`
- `attendance_interval_invalidation`
- `hall_pass_logs`
- `payroll_event`
- `payroll_cycle_completion` — the persistent completion anchor for a class-level payroll run, resolved before any work on replay so a replay returns the original `payroll_cycle_id` (DOM-PROD-001 §XV; FEAT-PROD-004; registered in 1.10)

**Hall-pass consumption registration (1.17):** `hall_pass_logs.hall_pass_id`, the used pass's `entitlement_id`, is the only consumption record for a hall pass (`FEAT-PROD-002` §III; `DOM-STORE-001` §VIII.E.6; owner ruling 2026-10-09); using a pass writes no `entitlement_events` row. Unique partial index `uq_hall_pass_logs_hall_pass_id` on `hall_pass_id` where it is not null lets each pass be consumed at most once, the guarantee the one-terminal-event-per-lineage index gave while use also wrote `CONSUMED`. Logs for non-consuming destinations carry no `hall_pass_id`. Historical `CONSUMED` rows for hall passes stay as history; a pass is spent if either names it. No column or data change.

**Retired hall-pass approver column (issue #1886):** the contract is that `hall_pass_logs` has no approver reference (`DOM-PROD-001` 1.17, `FEAT-PROD-002` 1.4). Until the DATABASE-phase migration drops it, `hall_pass_logs.approved_by_seat_id` remains in the schema as a retired, nullable column with its foreign key and index (SOP-DB-004 M3 → M4). The `HallPassLog` model does not map it (SOP-DB-001 §VIII Phase 2), and nothing may depend on it. The DATABASE-phase migration then drops the column (SOP-DB-004 §VIII). Its presence between those releases is not part of the contract.

---

**Interval correction schema contract (1.13):**

`attendance_interval_invalidation` is the append-only terminal eligibility surface owned by PROD and
authorized through FEAT-PROD-005. It requires `id`, `class_id`, `actor_seat_id`, `target_seat_id`,
`opening_event_id`, `closing_event_id`, `recorded_at` (UTC), `reason_code`, `idempotency_key`,
`correlation_id`, `receipt_json` (immutable nonmonetary accepted-command receipt),
`lineage_event_id`, `lineage_token` (String(64)), and `lineage_version` (Integer).

The audit triple starts all-null, initializes completely once in the creating transaction, and is
excluded from its own protected payload. Application and deferred database guards enforce the
creation protocol and permanently freeze committed business/linkage fields. Unique `(class_id,
target_seat_id, opening_event_id, closing_event_id)` and `(class_id, idempotency_key)` enforce
terminal decisions and FEAT-PROD-005 command replay.

Reasons are `INVALID_ATTENDANCE`, `NON_WORK_ACTIVITY`, or `DUPLICATE_PARTICIPATION`; no free notes.
Opening/closing references are within PROD; class/seat references use shared anchors.
Target-seat/class destruction removes dependent business records, while actor provenance does not
own another target's records.

`payroll_event` additionally permits `payroll_event_type = correction`. Its protected `summary_json` carries original-event and correction-intent provenance and complete original settlement membership/pricing/allocation-version inputs, not monetary amounts. Original-payroll-event and invalidation IDs refer within PROD; Ledger and policy references are opaque non-FK locators. No persisted earnings cache or amount column is authorized. The incorporated `SPEC-PROD-001` contract is enforced through owning PROD commands and declared FEAT orchestration, never DOM-to-DOM calls.

`payroll_event` carries nullable `lineage_event_id`, `lineage_token` (64 characters), and `lineage_version` metadata. The event ID is an opaque Operations locator, not an internal cross-domain FK. New rows begin with empty linkage and initialize all three fields exactly once through Operations within their creating FEAT transaction; committed business and linkage fields are permanently immutable (DOM-PROD-001 §XI.3, DOM-OPS-002 §6.1). Deferred database and application guards reject missing or mismatched creation evidence. Historical NULL linkage remains untouched and UNVERIFIED; no backfill is authorized.

The protected-row `lineage_event_id` linkage is mandated narrowly by `INV-ARC-016` §V; it does not authorize arbitrary cross-domain internal-table FKs under `INV-ARC-021` §V.7. This schema amendment does not execute migrations or imply runtime availability.

---

### 4. Obligations & Entitlements (DOM-OBL-001)

**Purpose:** Manage seat-scoped debt lifecycle and recurring reminder state.

**Tables:**

- `bill_cycles`
- `assessment_events`
- `obligation_satisfaction`
- `obligation_command_reservation`

`obligation_command_reservation` records bill-cycle succession command identity (DOM-OBL-001 §V.7): one row per executed `schedule_next_bill_cycle` command, scoped by `class_id` and command identity, carrying the request fingerprint it was accepted under and the `bill_cycles` row it produced. It is execution/replay state, not domain state; `bill_cycles` carries no command identity, so replay by command identity requires it (added in 1.10).

---

### 5. Ledger & Money (DOM-LED-001)

**Purpose:** Record all monetary movement.

**Tables:**

- `ledger_transaction`
- `ledger_balance_snapshot`
- `ledger_command_reservation`

`ledger_command_reservation` is the physical representation currently in use for the Ledger command reservation defined in `DOM-LED-001` §VII.1: identity `(class_id, feat_code, idempotency_key)`, the replay fingerprint, and the effects it produced (`ledger_transaction.command_reservation_id`). `DOM-LED-001` §VII.1 defers the choice of representation; this entry registers the one that exists and does not settle that choice (registered in 1.10).

**Immutable reversal registration (1.16):** `ledger_transaction.original_transaction_id` on a new `REVERSAL` effect identifies its exact original Ledger effect, with matching original correlation and class/seat/account scope. Unique partial index `uq_ledger_exact_reversal_origin` on `original_transaction_id` where `type = 'REVERSAL'` prevents duplicate exact reversals. Ledger owns admission/scope/cent validation and serialization. The retained `reversal_transaction_id` column is immutable historical material, not canonical reversal state; new commands leave it uninitialized and derive linkage through the new effect. Existing values/signatures are not backfilled, removed, or reinterpreted. No cross-domain FK or persistence surface is added.

**Compensation field registration (1.13):** `ledger_transaction` adds immutable Ledger-owned `compensation_origin_locator` (String(128), nullable, opaque original Ledger credit locator), `compensation_amount_cents` (Integer, nullable only on historical rows; new rows explicitly carry nonnegative attributable recovery, with protection/non-recovery legs zero), and `correction_intent_locator` (String(128), nullable, opaque originating intent). Positive recovery requires both locators, equals its exact debit cents and has unique `(class_id, target_seat_id, compensation_origin_locator, correction_intent_locator)` identity; zero-recovery effects carry neither locator. Ledger commands alone enforce the aggregate recovery cap and serialization. These locators encode no payroll business classification and introduce no FK into PROD internals. These are the three runtime compensation fields protected under Ledger signature version 3; version 2 retains its original sixteen-field registry. No historical field inference, lineage replacement or backfill is authorized.

**Constraints:**

- Anchored to `seat_id`
- Does not store `join_code`
- Enforces `idempotency_key`
- Remains domain-blind

---

### 6. Store & Redemption (DOM-STORE-001)

**Purpose:** Manage entitlement grant lineage, entitlement exercise lineage, pending entitlement actions, and insurance claims.

**Tables:**

- `entitlement_events`
- `pending_actions`
- `insurance_claims` — durable insurance claim truth: one claim filed under one insurance entitlement, never an entitlement event (DOM-STORE-001 §VII.C, §VIII.E.1; registered in 1.10)
- `insurance_claim_productivity_dates` — structured per-date evidence for a PRODUCTIVITY claim; child of `insurance_claims`, CASCADE-deleted (DOM-STORE-001 §VII.D; registered in 1.10)
- `collective_goal_events` — append-only class-level outcomes of collective goals; class-scoped with no seat reference, CASCADE-deleted with the class (DOM-STORE-001 §VII.E; registered in 1.25)

`collective_goal_events` columns: `id`, `class_id` (FK `classes`, CASCADE, indexed), `product_lineage_uuid`, `event_type`, `recorded_at` (UTC), `correlation_id`; all required. Check `ck_collective_goal_events_type` closes the vocabulary to `MET`, `EXPIRED`, `REDEEMED`, `REVERSED`. Unique partial indexes on `(class_id, product_lineage_uuid)`: `uq_collective_goal_events_completion` for `MET`/`EXPIRED` and `uq_collective_goal_events_resolution` for `REDEEMED`/`REVERSED`. Triggers refuse every update, and every delete outside class destruction.

---

### 7. Operations & Observability (DOM-OPS-001)

**Purpose:** Record system behavior, health, and audit trace.

**Tables:**

- `operational_events`
- `audit_events`
- `chain_heads`
- `incident_events`
- `incident_summary`
- `alert_events`
- `invariant_run_events`
- `job_events`
- `health_check_events`

---

### 8. Interpretation (DOM-ITR-001)

**Purpose:** Derive descriptive observations and interpretive signals over completed economic cycles.

**Tables:**

- `interpretation_cycle_record` — durable, immutable per-cycle materialization bound to `payroll_cycle_id`, self-describing via persisted economic reference values (`DOM-ITR-001` §IX). Materialized only as a declared side effect of `FEAT-PROD-004` at payroll completion. Table built in the runtime schema via migration `b3d7f1a9c2e4` (persistence surface implemented); the `FEAT-PROD-004` materialization writer (`materialize_interpretation_cycle`) that populates it is implemented, writing one row per `(class_id, payroll_cycle_id)` on every payroll-cycle completion.

The former `interpretation_snapshots` (cache) and `interpretation_annotations` tables are retired and superseded by `interpretation_cycle_record` per `DOM-ITR-001` v1.4 §IX. Neither existed in the runtime schema.

**Constraint:**

- Read-only domain (Interpretation performs no source-domain mutation; `interpretation_cycle_record` rows are written only via the `FEAT-PROD-004` materialization side effect and are append-only and immutable thereafter).

---

### 9. Support & Communication (DOM-SUP-001)

**Purpose:** Manage issue lifecycle and system communication.

**Tables:**

- `issues`
- `issue_status_history`
- `issue_resolution_actions`
- `ticket_correlation_pack`
- `actor_request_trace` — short-lived request traces a correlation pack reads (DOM-SUP-001 §X). References its seat by public ID only, with no cross-domain foreign key (INV-ARC-021 §V.7); seat deletion deletes its traces explicitly
- `announcements`
- `issue_categories`

---

### 10. Economic Policy (DOM-CLASS-003)

**Purpose:** Govern how economic policy evolves in its owning tables (`DOM-CLASS-003` §V).

**Tables:** none. Economic policy history is held by the owning domains' own tables listed in §2 (`economic_engine`) and §11.

> **Retired (operator ruling 2026-09-30; 1.12).** `policy_versions` and `policy_transitions` were never authorized by the owner as canonical. 1.11 marked them legacy; 1.12 removes their registration, and migration `dd52b19d48d8` drops them together with `assessment_events.policy_version_id`. They MUST NOT be reintroduced (`DOM-CLASS-003` §V).

---

### 11. Policies (DOM-POL-001)

**Purpose:** Serve as an append-only, immutable repository of class-scoped policy definitions that other domains reference by `policy_uuid`. Policies is the newest domain in the list and does **not** own mutation flows — it stores the immutable version references that operational and configuration domains produce and consume. The act of "changing rent" lives in the domain that initiates it; Policies just records the resulting immutable definition row and hands back a stable `policy_uuid`.

**Tables (per `DOM-POL-001` §X boundary attribution):**

- `rent_settings` — rent policy definitions (rate, cycle length, effective boundaries) as append-only version rows; consumed by `DOM-OBL-001`
- `payroll_settings` — payroll policy definitions (wage rate, frequency); `payroll_settings.pay_rate` stores the normalized per-minute rate as `NUMERIC(18,8)` so conversions from teacher-entered hourly or daily rates retain sub-cent precision; consumed by `DOM-PROD-001`. `payroll_settings` is append-only and effective-dated, keyed by `policy_uuid`, with exactly the columns in `DOM-POL-001A` §V.F (operator ruling 2026-09-30; 1.11). Its `rounding_mode` column is retired historical data, not a supported setting
- `hall_pass_settings` — hall-pass policy definitions (allowed destinations, limits); consumed by `DOM-PROD-001` at grant time
- `store_products`, `store_item_visibility` — purchasable / rent-linked entitlement offering definitions and per-class visibility; consumed by `DOM-STORE-001`. `store_products` is the single versioned product table that replaced `store_items` and the earlier `store_products` (migration `b7c41e9a2f30`); renamed here in 1.10
- `job_postings` — immutable job posting versions (`DOM-POL-001A` §V.G); consumed by `DOM-JOB-001`; registered in 1.26; created by migration `c3f8a1d6b920`; no runtime writer yet
- `insurance_policies` — immutable insurance definition rows (`DOM-POL-001` §X "insurance definitions -> Policies"; `DOM-POL-001A` §D); consumed by the insurance entitlement lifecycle (`DOM-STORE-001`); named here in 1.10

**Not in this repository:**

- `banking_settings` — Class Configuration → `economic_engine` concern (interest, overdraft). See `DOM-CLASS-001` and `DOM-CLASS-002`.

**Boundary notes:**

- Policies does not originate mutations. Other domains submit definitions through Policies; each submission creates a new `policy_uuid` (see `DOM-POL-001` §VI, Insert and Availability Contract).
- Rows are immutable after insert. Replacement is a new row, never an in-place edit. Mutable-singleton settings blobs are prohibited under `DOM-CLASS-003` §V.
- Downstream domains reference `policy_uuid` as a non-FK provenance locator and freeze any terms they need for standalone executability (see `DOM-POL-001` §V.A, §IX).
- Rent example: Class Configuration owns the `rent` feature flag (`class_features`); Policies stores the immutable `rent_settings` version rows; Obligations (`DOM-OBL-001`) owns `bill_cycles` and `assessment_events` (the recurring act of charging rent) and keeps one lineage per rent contract, each carrying that contract's `policy_uuid`.
- Payroll example: Class Configuration owns the `payroll` feature flag; Policies stores effective-dated `payroll_settings` rows; `DOM-PROD-001` owns `payroll_event` and records the `policy_uuid` of the setting in force when each settled session closed (`DOM-PROD-001` §XV.3).
- Hall-pass example: Class Configuration owns the `hall_pass` feature flag; Policies stores `hall_pass_settings` version rows; `DOM-PROD-001` owns `hall_pass_logs` and reads the current hall-pass `policy_uuid` at grant time to constrain what may be written.

---

### 12. Jobs (DOM-JOB-001)

**Purpose:** Record job contracts, the actions taken on them, and decisions to release a posting's outstanding contracts.

**Tables** (registered in 1.26; created by migration `c3f8a1d6b920`; no runtime writer yet):

- `job_contracts` — one row per acceptance; Seat-anchored, no status column
- `job_contract_events` — append-only action history, child of `job_contracts`
- `job_posting_releases` — one append-only decision per posting family; names no student Seat

**Constraints:**

- Every row carries `class_id`; contracts and events are destroyed with their Seat, all three tables with their class
- Rows are immutable and require creation lineage (`DOM-OPS-002` §5.4)
- `job_contracts.policy_uuid` is a non-FK locator into Policies
- `posting_family_id` is resolved through Policies by the FEAT, never by a Jobs constraint or trigger (`INV-ARC-021` §V.7)
- No runtime path may write a Jobs row until signed creation, destruction evidence and verification are in force (`DOM-OPS-002` §§2.6, 5.4, 6.2D)

---

## VI. Explicit Prohibitions

The following do not exist in the V2 schema:

1. Separate identity tables for roles (e.g., `students`, `teachers`)
2. Label-based scoping tables
3. Cross-domain mutation through direct table access
4. Business meaning encoded in the Ledger domain
5. Duplicate authority paths for the same concept
6. Internal scoping via `class_id` only; `join_code` is ingress-only alias metadata

---

## VII. Compliance

Only the tables defined in this document are valid within the V2 system.

No additional tables may be introduced without amendment to this document.

---

## Configuration portability (owner ruling 2026-10-25)

Class Configuration owns the class-scoped `configuration_import_receipts` execution
records: `(class_id, operation_id)` primary key, actor Seat, request fingerprint,
expiry, accepted timestamp and minimal result. Class deletion cascades receipts.
Receipts contain no uploaded file, product definitions or principal references.
They expire with the export and may be deleted by an explicit, logged cleanup command;
this does not delete audit evidence. Expired confirmation authority is always rejected,
including after cleanup. Receipts are not audit records or permanent import history.

FEAT-CLASS-009 issues exports, FEAT-CLASS-010 previews/confirms imports, and
FEAT-CLASS-011 cleans expired receipts for one class. Each owns one execution boundary
and composes domain guards/queries/commands, never another FEAT. The referenced
SPEC-CLASS-001 is incorporated in full. Import neither enables features nor rebalances
prices. It cannot modify class identity, labels, timezone, membership or past activity.

## Configuration export verification capability (owner ruling 2026-10-25)

Identity owns `users.configuration_export_verifier` (nullable SHA-256 verifier of a
256-bit random reference) and `configuration_export_expires_at` (nullable UTC).
Only teacher principals use them. They hold no configuration or source-class identity.
One reference is current per teacher; issuance replaces it and expires in five days.
This is verification state, not cross-class economic authority. Export resolves one
source CanonicalContext; import independently resolves one owned destination context.
Identity exposes explicit lock, verification and rotation commands. The principal row
lock is held through the encompassing FEAT commit/rollback. Expiry and the current
reference are rechecked after waiting, before any receipt lookup. Account deletion
removes this state. SPEC-CLASS-001 is incorporated for artifact and execution binding.

## Configuration portability and canonical insurance groups

Owner ruling 2026-10-25 incorporates SPEC-CLASS-001. Policies exposes pure portable
projections and shared definition commands to FEAT-CLASS-009/010 without coordinating
other domains. FEAT-POL-001 describes the definition contract; it is not an executor
that other FEATs call. Existing exclusive-writer wording does not forbid these declared
FEATs from composing the same domain commands.

Hall-pass import replaces the complete definition with a new row and retires the old
one; selected destinations are not merged. Store/insurance imports create independent
products and groups with fresh identifiers, never predecessor links to destination
products. Rent-linked products export as ordinary products; their source rent-product
links are excluded (owner ruling 2026-10-28), so an imported product is not rent-linked
until the teacher links it in the destination Store. One not directly purchasable is
imported HIDDEN with its terms unchanged (SPEC-STORE-001). Destination
rent-product links survive replacement of the other rent settings.

`insurance_policies.tier_group_id` is a nullable canonical UUID scoped by class_id.
`tier_group` and `tier_name` are presentation only. Membership and unique active ranks
use `(class_id, tier_group_id, tier_level)`, never labels. New groups always receive a
fresh identifier, including same-name groups. Editing a member preserves group identity.

The one-time successor migration groups the existing available definitions by their
exact stored class/label membership (the pre-cutover contract), creates new UUID groups,
publishes identical-term successors and retires predecessors from new selection. Old
definition payloads and operational facts are not rewritten. Existing coverage migrates
through normal succession at its boundary. Purchase exclusion resolves predecessor
coverage through explicit successor links to canonical group identity; it never falls
back to labels. The migration must refuse ambiguous live coverage without a successor
path rather than invent membership. This is a forward-only cutover, not a dual writer.


### Canonical group storage

Policies owns `insurance_tier_groups` with composite primary key `(class_id, group_id)`
and display `name`. Class deletion cascades groups. Policies reference it through a
class-scoped composite foreign key. This is group identity, not policy versioning.

## VIII. Amendment

Version 1.28 (2026-12-28) states that Obligations keeps one lineage per rent contract, each carrying that contract's `policy_uuid` (`DOM-OBL-001` v3.6). No table or column changes.

Version 1.27 (2026-12-26) records that migration `c3f8a1d6b920` creates the four Jobs tables and the three Jobs fields registered in 1.26, and states two limits that already followed from `INV-ARC-021` §V.7 and `DOM-OPS-002`: a posting family is resolved by the FEAT, and nothing writes a Jobs row before its audit and destruction evidence exists. No table or column changes.

Version 1.26 (2026-12-26) registers `job_postings` (Policies) and `job_contracts`, `job_contract_events` and `job_posting_releases` (Jobs) under the owner rulings of 2026-12-23 (`DOM-JOB-001`, `DOM-POL-001A` v2.7), and three Jobs fields on `economic_engine`: allowance mode, allowance percentage and maximum contracts held (`DOM-CLASS-002` v2.2). Schema contract only.


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Specify minimal local WebAuthn records and transient operations.
Version 1.25 (2026-12-24) registers `collective_goal_events` (DOM-STORE-001 v5.13; migration `b4d9e2f7a1c6`; owner ruling 2026-12-24).

Version 1.23 (2026-11-27) adds the `awaiting_step_up` stage and the step-up challenge, consumed-token and retention columns of `credential_operations` (SPEC-IDEN-002 v1.4; DOM-IDEN-003 v2.16; migration `b1b2b4599b87`).

Version 1.22 (2026-11-26) registers `credential_operations` and `users.credential_generation` for the credential lifecycle contract (SPEC-IDEN-002 v1.1; DOM-IDEN-003 v2.13). Schema contract only; implementation requires its own migration.

Version 1.20 (2026-11-04) removes `payroll_fines` and `payroll_rewards` from the canonical table set. Neither table exists (both were dropped in the v2 migration); there is no fine or reward catalog (owner ruling 2026-11-04, issue #1701). A one-time teacher credit is a PROD `manual_credit` event. A teacher-applied fine is a `ledger_transaction` row of type `penalty` (`DOM-LED-001` v2.19, `FEAT-LED-006`).

Version 1.17 (2026-10-09) registers the hall-pass consumption record and its unique partial index (migration `35a9a0d3ab93`). Source authority is `FEAT-PROD-002` §III and `DOM-STORE-001` §VIII.E.6, with the owner's ruling that the hall-pass log is the only legal consumption reference.

Version 1.15 (2026-10-03) registers implemented invalidation linkage and Ledger compensation persistence under the existing domain/FEAT commands and versioned audit contracts.

Version 1.13 (2026-10-03) supersedes 1.12 for the explicit addition of interval invalidation, nonmonetary settlement/correction provenance, and Ledger compensation fields. Source authority is `INV-CORE-000` §III.1–6, `INV-CORE-001` §III/VIII, `INV-ARC-006` §V, `INV-ARC-016` §V/IX, and `INV-ARC-021` §V/VII. Writer authority is declared in `FEAT-PROD-003` and `FEAT-PROD-005`; no runtime implementation is part of this amendment.


Any modification to the canonical schema requires:

- Version increment
- Updated Effective Date
- Explicit justification tied to domain authority


Version 1.14 (2026-10-03) registers payroll creation lineage metadata and its narrow, atomic initialization protocol, superseding an unqualified UPDATE prohibition only before the creating transaction commits.
