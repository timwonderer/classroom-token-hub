# DOM-POL-001A: Policies Schema Appendix

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| DOM-POL-001A | 2.8 | 2026-12-28 | 2.7 | Constitutional Appendix |

## I. Purpose

This appendix records the current domain-specific persistence surfaces that are relevant to `DOM-POL-001`.

It is an appendix to the Policies domain definition, not a replacement for it.

Its job is to answer a narrow question:

> What persistence is currently owned by the domains that consume Policy-defined reference material?

This appendix does **not** define a generic Policy schema beyond the contract already established by `DOM-POL-001`.

## II. Scope

This appendix covers the domain-level persistence definitions currently established for:

- Store and Entitlements
- Obligations
- Class Configuration
- Jobs

It does not add new authority, new tables, or new persistence rules.

## III. Authority Level

This appendix is subordinate to:

- `../INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `../INVARIANT/CORE/INV-CORE-001_CAPABILITY_BASED_ARCHITECTURE_AND_AUTHORITY_MODEL.md`
- `../INVARIANT/ARCHITECTURE/INV-ARC-009_DOMAIN_AUTHORITY_FOR_STATE.md`
- `../INVARIANT/ARCHITECTURE/INV-ARC-012_HARD_DELETION_ENFORCEMENT.md`
- `../INVARIANT/ARCHITECTURE/INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `../INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `../INVARIANT/ARCHITECTURE/INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md`
- `DOM-CORE-000_DOMAIN_FOUNDATION.md`
- `DOM-CORE-002_CANONICAL_SCHEMA_DEFINITION.md`
- `DOM-CLASS-001_CLASS_CONFIGURATION_DOMAIN.md`
- `DOM-POL-001_POLICIES_DOMAIN.md`

## IV. Class-Level Boundary

Policies are class-scoped reference material.

Before a Policy record can be used, the class boundary and capability boundary must already exist.

Class Configuration owns:

- `classes`
- `feature_settings`
- `class_features`

That domain decides whether the relevant capability exists in the class.

Policies then supplies the class-customized reference material for that capability.

## V. Current Domain Persistence Surfaces

### A. Store and Entitlements

`DOM-STORE-001` currently owns:

- `entitlement_events`
- `pending_actions`

Domain-level persistence notes:

- `entitlement_events` is the immutable entitlement lifecycle history;
- `pending_actions` is the durable unresolved action queue for entitlement work;
- entitlement facts remain sovereign after creation;
- rent-granted entitlements and purchased entitlements may have different lifecycles;
- a granted entitlement may carry a `policy_uuid` for provenance, but not as an FK.

Policy relevance:

- Store and Entitlements consumes class-scoped entitlement/item definitions from Policies;
- the entitlement fact must carry the terms it needs to remain lawful after the source Policy row is later hidden, retired, or deleted;
- the entitlement fact owns the operational truth after creation.

### B. Obligations

`DOM-OBL-001` currently owns:

- `assessment_events`
- `bill_cycles`

Domain-level persistence notes:

- `assessment_events` records liability facts and their lawful resolution history;
- `bill_cycles` records recurring temporal progression for continuing obligation-producing relationships;
- the current rent contract is named by the class's rent cycle whose period contains the reference time (`DOM-OBL-001` §V.7, §IX.10), not the latest cycle, the latest policy row or a mutable current flag. New purchase restrictions come only from the current contract; where none is in effect, outstanding rent blocks no purchase. Actual current rent is then zero; a scheduled or committed upcoming rent MAY inform forward-looking guidance only when identified as scheduled;
- a bill-cycle row may carry the rent `policy_uuid` that it invokes.

Policy relevance:

- Obligations consumes policy inputs when a liability is assessed or scheduled;
- the assessment record freezes the source terms by reference: it carries the exact `policy_uuid` and resolves that immutable version, never the family's current row (`DOM-POL-001` §VII);
- the obligation fact owns the resulting liability truth;
- recurring rent changes are versioned by teacher submission, not inferred from payload diffs.

### C. Class Configuration

`DOM-CLASS-001` currently owns:

- `classes`
- `feature_settings`
- `class_features`

Domain-level persistence notes:

- `classes` stores the class boundary itself;
- `feature_settings` stores class-level economic and feature setup;
- `class_features` stores class-level capability enablement;
- rent enablement belongs here, but rent settings belong to Policies.

### D. Insurance definition tier grouping

The immutable `insurance_policies` definition rows carry optional tier-group columns:

- `tier_group_id` (UUID) — canonical class-scoped group identity; NULL = an ungrouped offering;
- `tier_group` (string) — presentation label only;
- `tier_level` (integer ordinal) — the rank within the group: 1 = basic, 2 = mid, 3 = premium;
- `tier_name` — presentation label for the group/tier.

A tier group is identified by `tier_group_id`; `tier_group` is display metadata only.
Within one group at most one **available (`IN_USE`)** row may occupy each rank, so a
group holds at most three active tiers. The constraint is scoped to `IN_USE` rows
because definitions are immutable (an edit mints a new `policy_uuid` and retires the
prior row); a partial unique index
`(class_id, tier_group_id, tier_level) WHERE availability_state = 'IN_USE' AND tier_group_id
IS NOT NULL` backstops the FEAT-CLASS-003 command guard. The group-level semantics
(rank set, three-tier cap, one-active-coverage-per-group at purchase) are specified in
FEAT-CLASS-003 §VIII.

The rows also carry an optional `marketing_badge` (string key; NULL = none): marketplace
flair a teacher may pin on an offering (owner approval 2026-10-14, ported from v1). It is
presentation metadata only and never enters premium, coverage or claim evaluation.
FEAT-CLASS-003 accepts only a key from the fixed catalog
`app/services/insurance_policy_service.MARKETING_BADGES`. Like every other field it is
frozen with the definition, so changing a badge mints a new `policy_uuid`.

A row minted by an edit (or by putting a hidden offering back on sale) carries
`supersedes_policy_uuid`: the `policy_uuid` of the version it replaces, in the same
class (owner ruling 2026-10-14). It is set when the row is created and never changes;
NULL means the row replaces nothing. Following these links from a version reaches the
latest version that supersedes it. The link decides where an existing holder's
coverage continues (`DOM-STORE-001` §VIII.E.1); it never changes the terms of an
entitlement already granted.

### E. Recurring billing terms (rent and insurance)

A recurring policy family carries the terms that schedule its obligations. Each is part of the immutable definition row; a downstream bill cycle resolves them from the exact `policy_uuid` it carries (`DOM-POL-001` §VII, frozen by reference), never from the family's current row.

**Bill preview.** `bill_preview_days` is the interval before a period's coverage boundary at which the obligation for that period is assessed and becomes payable (`DOM-OBL-001` §V.7). It permits early satisfaction; it does not move the due boundary, grace, late-fee, or coverage semantics.

- Rent: a newly recorded rent policy requires `bill_preview_days` and MUST satisfy `0 < preview < minimum_period_duration(cadence)` (`SPEC-TIME-001` §IX.12–13). The default is half the minimum period, rounded down, at least one day. A one-day cadence is not permitted. Rows recorded earlier without a preview keep their terms and read as `0`. A recorded rent policy that does not satisfy this rule never establishes a new contract.
- Insurance: `bill_preview_days` is required and MUST satisfy `0 < preview < minimum_period_duration(charge_frequency)` (`SPEC-TIME-001` §IX.12–13). A zero preview would recreate a coverage gap at every boundary.

**Insurance cadence.** `charge_frequency` is the canonical cadence of an insurance definition: `WEEKLY` or `MONTHLY`, resolved as anchored recurrence from the class-local calendar date of purchase (`SPEC-TIME-001` §IX.12). Monthly recurrence rolls forward when the anchor day does not exist in a month; it never clamps backward.

**Insurance nonpayment.** Each insurance definition fixes, at authoring, what happens when a required premium is not satisfied by its coverage boundary (`DOM-STORE-001` §VIII.E.1):

- `nonpayment_mode` — `ACCUMULATE` or `CANCEL_AFTER_X_DAYS`;
- `cancel_after_days` — required, and greater than zero, when the mode is `CANCEL_AFTER_X_DAYS`; absent otherwise. It may exceed one billing period.

These terms are frozen with the purchased policy version: a later submission changes them only for entitlements purchased under the new `policy_uuid`. An existing holder reaches the new terms only through a new entitlement granted under the successor at a coverage boundary (`DOM-STORE-001` §VIII.E.1); the holder's existing entitlement and its cycles keep the version they carry.

**Policies read.** Policies exposes one family-agnostic read, "the preview interval for `policy_uuid` X", used by Obligations to schedule succession. Obligations does not open `rent_settings` or `insurance_policies`, and does not branch on the family.

### F. Payroll settings (effective-dated)

*Operator ruling 2026-09-30.* `payroll_settings` is append-only and effective-dated (`DOM-POL-001` §VI.2). Its legal columns are exactly:

| Column | Meaning |
|---|---|
| `policy_uuid` | Primary key; the version identity (`DOM-POL-001` §VI.0) |
| `class_id` | Class boundary (FK to `classes`) |
| `pay_rate` | Dollars per minute, `NUMERIC(18,8)` (`DOM-CORE-002` §11) |
| `effective_date` | The instant from which the row is in force |
| `created_at` | When the row was recorded; breaks ties between rows sharing an `effective_date` |
| `overtime_threshold` / `overtime_threshold_unit` | Recorded threshold; no overtime is computed until the owner rules on its semantics |
| `max_time_per_day` / `max_time_per_day_unit` | The daily working limit enforced on attendance |
| `pay_schedule_type` | The pay frequency: `weekly`, `biweekly` or `monthly` (DB check). Paydays are derived from it and `first_pay_date` through the anchored recurrence (`SPEC-TIME-001` §IX.12; monthly is a calendar month rolled forward); no day count is stored |
| `rounding_mode` | **RETIRED** (operator ruling 2026-09-30). Not a supported setting: rounding was never defined or applied to pay (pricing is exact seconds × rate, `DOM-PROD-001` §XV.3). Kept, nullable, only as historical data on rows recorded before the ruling; nothing reads or writes it |
| `first_pay_date` | Required: the anchor of the payroll schedule (`DOM-PROD-001` §XV.5) |

"Pay frequency" in the owner's list is `pay_schedule_type` with the anchored derivation, not a stored number of days: the former `payroll_frequency_days` column is dropped (operator ruling 2026-09-30). No other column is legal. In particular there is no availability state, section/`block` label, stored next payroll date, update timestamp, surrogate integer id, or form-presentation state (the rate's entry unit, a simple/advanced mode); the teacher form converts entered values into these columns and stores nothing else. `(class_id, effective_date, created_at)` is unique, so the row in force at any instant is determined.

### G. Job postings

`job_postings` holds immutable posting versions, consumed by `DOM-JOB-001`.

| Column | Meaning |
|---|---|
| `policy_uuid` | Primary key; the version identity (`DOM-POL-001` §VI.0) |
| `class_id` | Class boundary (FK, cascade) |
| `posting_family_id` | The posting concept, stable across its versions |
| `title`, `expectation` | Teacher-authored text shown to students; `expectation` is markdown |
| `job_type` | `SIDE_GIG`, `PART_TIME` or `SPECIAL_PROJECT` |
| `is_repeating` | Whether it repeats. The job type fixes the cadence (`DOM-JOB-001` §VII.1) |
| `deadline_at` | Required for a one-time posting, absent for a repeating one. Entered as a class-local date and time; 23:59 when no time is given |
| `spots` | Acceptances allowed per cycle |
| `payout_cents`, `deposit_cents` | Within the limits of `DOM-JOB-001` §VI.6 |
| `release_cutoff_days` | Days before the deadline when student release closes; absent for a Side Gig |
| `acceptance_quota` | Optional limit per allowance period |
| `cooldown_cycles` | Whole cycles, zero or more; zero for a one-time posting |
| `rejection_limit`, `release_limit` | Optional eligibility conditions |
| `bypass_cwi_warnings` | "Ignore CWI warning". Suppresses warnings, never a calculation, gate or term |
| `availability_state` | `IN_USE`, `HIDDEN` or `RETIRED` |
| `text_nonce` | Random value, never shown or copied, that keeps the posting text from being guessed from its audit digest (`DOM-JOB-001` §XII.3) |
| `created_at` | When the version was recorded |
| `lineage_event_id`, `lineage_token`, `lineage_version` | Audit linkage |

Rules:

- **Fixed identity.** `job_type` and `is_repeating` never change within a family. A teacher who wants another type retires the posting and creates a new one. The new family starts with its own spots, quota and cooldown. The class allowance already used is unaffected.
- **Selection.** For a repeating posting, the cycle selects the version, so an edit governs from the next cycle and both versions are `IN_USE` until then. A one-time posting's edit governs at once (`DOM-JOB-001` §VII.1). A rule that allows only one `IN_USE` row per family does not apply here.
- **Hide and retire** apply to every selectable version of the family.
- **No version pointer.** Order follows `created_at` and the row identity. Contracts never move to a successor.
- **Protection.** Every column except `availability_state` is immutable and audit-protected (`DOM-OPS-002` §5.4), because a contract's payout and deposit are read from this row.

## VI. Deferred Policy Schema Areas

The following are intentionally deferred and are not fixed by this appendix:

- whether a given policy family should persist as one table or several family tables;
- which policy families require typed discriminator columns versus JSON-only substructures;
- how each family names its own definition sub-objects;
- how many family-specific payload columns a given policy family needs.

These questions must be answered by working backward from the consuming domains, not by locking in a generic Policy persistence design first.

## VII. Boundary Summary

The current working boundary is:

- Class Configuration decides whether a capability exists in the class.
- Policies defines the class-scoped reference material for that capability.
- Store and Entitlements and Obligations own the resulting operational facts.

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

**2.8 (2026-12-28)** requires a bill preview on every newly recorded rent policy (§V.E) and states how the current rent contract is named (§II.B).

**2.7 (2026-12-23)** adds §V.G, the `job_postings` family (owner rulings 2026-12-23; `DOM-JOB-001`).

Revisions to this appendix must:

1. remain consistent with `DOM-POL-001`;
2. remain consistent with the owning domain documents;
3. add only schema surfaces that are explicitly authorized by a domain document.
