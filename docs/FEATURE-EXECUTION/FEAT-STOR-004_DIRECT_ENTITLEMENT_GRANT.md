# FEAT-STOR-004: Direct Entitlement Grant

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
| :--- | :--- | :--- | :--- | :--- |
| FEAT-STOR-004 | 1.2 | 2027-01-01 | 1.1 | Normative |

## I. Purpose

Define the lawful orchestration path by which a teacher grants hall passes to a student seat
without a purchase.

This FEAT is the single lawful path for:

- teacher hall-pass adjustments that add passes.

Only hall passes support independent teacher grants. A teacher SHALL NOT independently
grant any other privilege or item. A teacher hall-pass grant uses no Store product and no
`policy_uuid` (`DOM-STORE-001` §VIII.E.6).

A teacher adjustment adds or removes passes, for one student from Student Detail or for
selected students from the Students page (bulk). Adding runs under this FEAT. Removal of
unused teacher-granted passes runs under `FEAT-STOR-002`.

How a student's acquisition takes effect (owner ruling 2026-12-31):

- purchased hall passes increase the available count;
- privileges activate immediately;
- delayed-use items stay held until redemption or expiry;
- immediate-use items are granted and consumed together, with a teacher reminder.

These are not teacher grants. Rent grants and collective goals retain their own
lifecycles (`DOM-STORE-001` §VII.E, §VIII.C, §VIII.E.5 and §X.E; `DOM-OBL-001`).

This FEAT SHALL NOT maintain entitlement balances or mutable grant counters.

## II. Authority

This FEAT is the sole lawful writer for entitlement grants with:

- `acquisition_type = GRANT`
- `event_type = GRANTED`

when the grant originates from a teacher hall-pass adjustment.

It does not own:

- class configuration;
- policy definitions;
- Ledger truth;
- obligation truth;
- pending request storage;
- consumption or revocation history.

## III. Dependencies

- `FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`
- `DOM-STORE-001_STORE_AND_ENTITLEMENTS_DOMAIN.md`
- `DOM-CLASS-001_CLASS_CONFIGURATION_DOMAIN.md`
- `FEAT-STOR-002_ENTITLEMENT_LIFECYCLE_TRANSITION.md`
- `INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md`

## IV. Required Execution Context

The caller SHALL resolve canonical request context before entering this FEAT.

Required canonical context:

- `user_id`
- `class_id`
- `seat_id`
- `actor_role = teacher`

The FEAT SHALL NOT reconstruct teacher authority from route-local lookups or display labels.

## V. Required Inputs

The FEAT accepts, for one student seat:

- canonical request context;
- `target_seat_id` — seat whose passes are adjusted;
- `quantity` — whole number from 1 to 100 inclusive;
- `operation` — add or remove;
- `idempotency_key` — request replay guard.

The FEAT generates or resolves:

- `correlation_id` — one identifier for the adjustment, derived from `idempotency_key`;
- canonical transaction timestamp through the temporal model.

A bulk adjustment is one independent adjustment per selected student. A failure for one
student does not undo or block the adjustments of the others.

## VI. Read-Only Validation Phase

All validation SHALL complete before mutation begins. Verify:

- `quantity` is 1–100 per student per adjustment (`DOM-STORE-001` §VIII.E.6);
- the actor is the current teacher of `class_id`, acting from that class's teacher seat;
- the target seat is a claimed student seat within the class boundary.

## VII. Mutation Phase

All coordinated mutations for one student SHALL occur within one lawful transaction
boundary. Serialize on the target seat before checking replay and appending events.

### A. Entitlement grant

For each granted pass, create one immutable entitlement event:

- `class_id` = canonical context class;
- `target_seat_id` = target seat;
- `actor_seat_id` = authorizing teacher seat;
- `product_id` = NULL;
- `acquisition_type` = `GRANT`;
- `event_type` = `GRANTED`;
- `entitlement_type` = `HALL_PASS`;
- `correlation_id` = adjustment correlation;
- `timestamp` = canonical transaction timestamp;
- `payload` = canonical type-specific facts required by the entitlement contract.

### B. Removal

Removal is governed by `FEAT-STOR-002` §IX.A and `DOM-STORE-001` §VIII.E.6: it revokes only
unused teacher-granted passes with no pending request, never purchased passes or rent perks.

The FEAT SHALL NOT create a hall-pass balance row or a grant counter.

The FEAT SHALL NOT use productivity consumption records as the entitlement source of truth.

## VIII. Lawful Postconditions

On successful grant:

1. the grant events exist as canonical Store and Entitlements truth;
2. the target seat's derived available hall-pass count includes the granted passes;
3. any subsequent use or revocation follows the lawful lifecycle FEAT;
4. no mutable grant counter exists.

## IX. Idempotency

`idempotency_key` SHALL protect the complete adjustment.

A replay of the same adjustment SHALL NOT produce duplicate entitlement events.
Each intentional teacher adjustment SHALL carry a new client request identifier,
scoped to the class and target seat. Retries SHALL retain that identifier. Reuse
with a different quantity, action, or actor SHALL fail. A permanent per-seat key
SHALL NOT suppress later intentional grants.

## X. Failure Contract

A refused adjustment writes nothing. The FEAT defines no failure codes; each refusal is a
`ValueError` carrying one of these messages:

| Refusal | Message |
| :--- | :--- |
| `operation` is neither add nor remove | `Unsupported hall-pass adjustment operation` |
| `quantity` is not a whole number from 1 to 100 | `Hall-pass quantity must be between 1 and 100 per adjustment` |
| `idempotency_key` is missing or blank | `An adjustment request identifier is required` |
| the actor is not the current teacher of the class, acting from its teacher seat | `Teacher authority is required` |
| the target or actor seat is not in the class | `Hall-pass holder must be a seat in the class.` |
| the target is not a claimed student seat | `A claimed student seat is required` |
| the request identifier was already used with a different quantity, action or actor | `This adjustment request was already used with different inputs` |
| removal: too few unused teacher-granted passes (`FEAT-STOR-002`) | `Not enough unused teacher-granted hall passes. Purchased passes, rent perks, and passes with a request waiting cannot be removed here.` |

## XI. Amendment

Revisions must remain consistent with `DOM-STORE-001`, `FEAT-STOR-001`, `FEAT-STOR-002`, `FEAT-STOR-003`, `DOM-CLASS-001`, and the governing FEAT and temporal invariants.

### Revision History

> **v1.2 (2027-01-01), teacher hall-pass adjustment only (owner rulings 2026-12-31 and 2027-01-01).** Only hall passes support independent teacher grants. The product-backed direct grant is removed from §I and §III–§X: the owner ruled that it "was never a feature" (2026-12-31). With it go the direct privilege grant, the grant of any other type a policy allows, the `policy_uuid` input, product policy validation and the product failure codes. The owner confirmed that the bulk adjustment on the Students page is allowed. §I records how a student's acquisition takes effect (owner ruling 2026-12-31). §X lists the refusals the adjustment makes, in place of representative code names that no implementation raised.
