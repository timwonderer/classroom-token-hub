# FEAT-CLASS-005: Economic Engine Evolution

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-CLASS-005 | 1.6 | 2026-12-23 | 1.5 | Normative |

---

## I. Purpose

Define the canonical class-configuration workflow for evolving a class's economic policy through immutable, versioned economic engines.

This FEAT governs:

- creating a new EconomicEngine version with new policy parameters;
- transitioning a class feature to use a new economic engine version;
- scheduling policy transitions for future activation (SPEC-ECON-002: future-law visibility);
- preserving complete audit trail of all economic policy versions (INV-ARC-016).

This FEAT is the sole lawful writer for the `economic_engine` table.

---

## II. Authority

This FEAT is authorized by:

- `DOM-CLASS-001_CANONICAL_CLASS_CONFIGURATION_DOMAIN.md`
- `DOM-CLASS-002_CLASS_ECONOMY_GOVERNANCE.md`
- `INV-CORE-000_CORE_INVARIANTS.md`
- `INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`
- `INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `SPEC-ECON-001_ECONOMIC_ENGINE_CONFIGURATION.md`
- `SPEC-ECON-002_FUTURE_LAW_VISIBILITY.md`

This FEAT is the sole lawful orchestrator for all mutations to the `economic_engine` table.

---

## III. Required Context

Required canonical context:

- `user_id`
- `class_id`
- `seat_id`
- `actor_role = teacher`

The teacher seat SHALL be lawful for the class boundary.

This FEAT SHALL NOT reconstruct authority from labels, block names, join codes, or route-local state.

---

## IV. Data Model

### Owned Table: `economic_engine`

Primary Key: `economic_version_id` (UUID)

| Column | Type | Constraint | Purpose |
|--------|------|-----------|---------|
| `economic_version_id` | UUID | PK, NOT NULL | Immutable version identifier |
| `class_id` | UUID | FK(classes), NOT NULL | Class this engine governs |
| `economy_policy_mode` | String | NOT NULL | Economic mode ('tight', 'default', 'comfortable') |
| `previous_version_id` | UUID | FK(economic_engine), nullable | Link to prior version (audit lineage) |
| `created_at` | DateTime(UTC) | NOT NULL | When this version was created |
| `effective_at` | DateTime(UTC) | NOT NULL, `>= created_at` | When this version governs from (1.1) |

**Immutability:** Once inserted, an `economic_engine` row is immutable (versioned history).

**Version Chain:** `previous_version_id` FK creates audit trail (`INV-ARC-016: Lawful Existence and Audit Lineage`).

---

## V. Primitive Operations

### V.1 Transition Economic Policy

**Command:** Create a new EconomicEngine version and link it to class features via `class_features` timeline.

**Required inputs:**
- `class_id`: Class to modify
- `new_policy_mode`: Target mode ('tight', 'default', 'comfortable')
- `effective_at`: When this policy transition takes effect (default: canonical_now per SPEC-TIME-001)
- `feature_list`: List of features affected by this transition (e.g., ['payroll', 'rent'])

**Preconditions:**
- `class_id` exists in `classes`
- `new_policy_mode` is one of ('tight', 'default', 'comfortable')
- All features in `feature_list` currently exist and are enabled
- `effective_at` is not in the past (or within allowed correction window)

**Postconditions:**
- New row inserted in `economic_engine`: `(economic_version_id=NEW_UUID, class_id, economy_policy_mode=new_policy_mode, previous_version_id=ENGINE_IN_FORCE_AT_effective_at, created_at=now, effective_at=effective_at)`. Unchanged fields are carried from the version that will be in force at `effective_at`, so a future-dated evolution replaces the terms it will actually follow
- For each feature in `feature_list`: new row inserted in `class_features` linking the new engine version: `(class_id, feature, effective_at, economic_version_id=NEW_ENGINE_ID, deleted_at=NULL, created_at=now)`
- `economic_engine_effective_at(class_id, t)` returns the new version for every `t` at or after its `effective_at`
- Prior engine versions remain in table (audit trail)

**Failure contract:**
- `INVALID_POLICY_MODE`: new_policy_mode not in allowed values
- `CLASS_NOT_FOUND`: class_id not found
- `FEATURE_NOT_ENABLED`: One or more features in feature_list not currently enabled
- `INVALID_TEMPORAL_ORDER`: effective_at violates temporal constraints
- `INVALID_EFFECTIVE_AT`: effective_at is not a valid ISO 8601 datetime
- `NO_CURRENT_ENGINE`: No economic engine version found for class
- `INVALID_CONTEXT`: Missing canonical context
- `CLASS_SCOPE_MISMATCH`: class_id does not match canonical context
- `UNAUTHORIZED`: Actor is not a teacher
- `SEAT_NOT_FOUND`: Teacher seat not found
- `INVALID_FEATURE`: Feature name not in valid feature set
- `INVALID_FEATURE_LIST`: feature_list must be a non-empty list

---

## VI. Temporal Semantics

Per SPEC-TIME-001 and SPEC-ECON-002:

- `effective_at` (on the `economic_engine` row, and on the `class_features` rows it writes) determines when the version governs; `created_at` records when it was authored
- The class-level version in force at instant *t* is the row with the greatest `effective_at` ≤ *t*, the latest `created_at` breaking a tie (`DOM-CLASS-003` §VII). One resolver answers it (`economic_engine_effective_at`); readers never order the table by `created_at`
- A version whose `effective_at` is ahead is pending: visible, immutable, and in force once its date arrives. Nothing activates it
- Example: Engine created Aug 20, effective Sep 1 (teacher schedules policy change) — Aug 20–31 still resolve the prior version
- Example: Engine created Aug 20, effective Aug 20 (immediate)
- There is no feature-scoped engine query. A `class_features` row records whether a feature is on; the engine version in force is the class-level answer above, for every feature (owner ruling 2026-09-30: one authoritative resolver; the former `get_effective_economic_engine`, which followed the `class_features` link timeline, is removed)
- Version chain via `previous_version_id` preserves complete policy history

*(1.1, operator ruling 2026-09-30.)* Before 1.1 only `class_features` carried the date, and the class-level reader took the newest `created_at`, so a version dated for later governed from the moment it was saved. Existing versions were dated `effective_at = created_at` (migration `624c6b7223df`).

---

## VII. Guarantees

This FEAT guarantees:

- economic engine versions are immutable and versioned;
- policy transitions are time-scoped and explicit;
- complete audit trail of all policy versions preserved (INV-ARC-016);
- future-law scheduling is supported (SPEC-ECON-002);
- version chain enables temporal queries and analysis;
- no economic engine mutations occur outside this FEAT.

---

## VIII. Cross-Domain Coordination

This FEAT writes to:

- `economic_engine` — create immutable version row
- `class_features` — link features to new engine version

This FEAT reads from:

- `classes` — verify class exists
- `class_features` — verify current feature state and engine

This FEAT coordinates with:

- `FEAT-CLASS-004` — Feature enablement may trigger engine creation
- `FEAT-CLASS-001` — Class creation requires initial engine version
- `FEAT-ECON-001` — Economic policy orchestration may delegate to this FEAT

---

## IX. Atomicity & Transaction Boundary

Economic policy transitions SHALL execute atomically:

- Creation of new `economic_engine` row
- Insertion of all affected `class_features` rows linking to new engine

If any operation fails, entire transaction rolls back. Partial updates are forbidden.

---

## X. Idempotency

Policy transitions are naturally idempotent on the (class_id, feature, effective_at) tuple:

- Replaying "transition to 'default' mode effective 2026-08-20 for [payroll]" twice:
  - First replay: creates engine + class_features rows
  - Second replay: attempts to insert duplicate primary key in `class_features` (database constraint prevents duplicates)
  - Both replays result in same final state

No explicit idempotency token required for basic operations. Replay safety is guaranteed by primary key uniqueness.

---

## XI. Unified Pricing Rebalance Boundary

The Economic Engine may coordinate a class-scoped review of configured prices,
but it does not become the authority for another domain's state.

The review resolves the newest effective configuration for the canonical
`class_id`, displays only values outside the owning feature's canonical CWI
range, and requires an explicit teacher selection. A selected non-insurance
row may propose the exact midpoint or a teacher-entered amount bounded by that
range. The mutation is then delegated to the owning command:

- Rent and rent late penalties use the append-only rent supersession command.
- Store prices use Store product-version supersession.
- The `economic_engine` flat overdraft/NSF fee uses the Economic Engine
  evolution command; this is the only overdraft-related field this rebalance
  surface selects or mutates. No live FEAT currently applies that fee field to
  a charge (`DOM-OBL-001` §II.C). Overdraft protection (`overdraft_protection_enabled`,
  the savings-covers-shortfall transfer) and the progressive fee schedule are
  separate `economic_engine` fields, changed only through the Economic Engine
  evolution command directly, not through this rebalance preview; protection
  is unaffected by either the fee's dormancy or this rebalance flow and stays
  live.
- Insurance is advisory-only: it is never selectable or mutated here because
  premium changes can alter payout and coverage terms. The row links to
  Insurance Management for the complete policy edit flow.
- Job postings are review-only: a finding links to the posting's own page and is
  never selectable or mutated here, because a posting's payout is part of the
  terms students accept.

Each selected mutation remains class-scoped, append-only, idempotent, and
atomic within the rebalance command boundary. Historical assessments,
entitlements, claims, and ledger facts are never rewritten.

## XII. Unified CWI Helper Contract

Every teacher-facing pricing surface coordinated by this FEAT SHALL present the
configured amount in classroom currency first, followed by its CWI share, the
applicable reference range, the value's position relative to that range, and
the owning surface's consequence primitive defined by `SPEC-ECON-003`. The
Helper MUST NOT present a bare ratio as the primary explanation or predict
optional purchases, claims, fines, or savings behavior.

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

---

## XIII. Amendment

### Revision History

> [!IMPORTANT]
> **v1.6 (2026-12-23), owner rulings 2026-12-23.** §XI adds job postings to the rebalance review as review-only rows. The Jobs allowance and contract limit are ordinary `economic_engine` fields: evolution writes them with immediate effect and carries them forward on unrelated changes (`DOM-CLASS-002` §V, `DOM-CLASS-003` §VII).
>
> **v1.5 (2026-11-25), documentation modernization.** Added this Amendment section (`SOP-DOC-000`
> §VIII required one; none existed) and moved the notes below from the top of the document into it,
> per `SOP-DOC-000` §VIII's rule that a revision note belongs under Amendment, not between the header
> table and §I Purpose. No content change.
>
> **v1.3 (2026-10-14), review correction.** v1.2's §XI bullet overstated the rebalance preview's reach by including the overdraft-protection setting and the progressive fee as if the rebalance selected them. It does not: `_build_rebalance_preview`/`_apply_change_list` (`app/routes/admin.py`, `app/utils/economy_rebalance.py`) support only the flat overdraft fee as a rebalance change type. §XI corrected to name only that field; the protection setting and progressive fee are changed through the Economic Engine evolution command directly, outside this rebalance surface.
>
> **v1.2 (2026-10-14), documentation modernization.** §XI's "Overdraft/NSF fees" line could be read as describing an active charge. It is not: CTH charges no NSF/overdraft fee (owner ruling 2026-10-07, `DOM-OBL-001` §II.C). The flat overdraft fee remains a real, rebalance-able `economic_engine` field — no live FEAT currently applies it to a charge. Overdraft *protection* (the savings-covers-shortfall transfer) is a separate, unaffected mechanism and remains fully live.

Revisions to this document must increment the version number, update the Effective Date, and
remain consistent with `DOM-CLASS-001` and `SPEC-ECON-003`.
