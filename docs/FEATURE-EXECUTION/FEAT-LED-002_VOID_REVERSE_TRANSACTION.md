# FEAT-LED-002: Reversal of Monetary Transaction

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
| :--- | :--- | :--- | :--- | :--- |
| FEAT-LED-002 | 2.7 | 2027-01-01 | 2.6 | Normative |

---

## I. Purpose

This FEAT is a **Core Orchestrator** for reversing the operations listed in
§VI.1.2 and nothing else. It is governed by `SPEC-OPS-001`. For a Store purchase
the money is returned and every grant it paid for is revoked, together or not at
all. The original transaction remains historical fact; the correction is a new
terminal compensating monetary transaction.

The original transaction remains immutable. Voiding is represented by a new compensating ledger fact rather than mutation of the original row.

---

## II. Scope

Exact whole monetary reversal of the operations listed in §VI.1.2. Returning a purchase's money while the student keeps the item is not authorized. Partial/residual payroll recovery requires its separately authorized business FEAT; this contract supplies no generic undo operation.

---

## III. Authority Level

Normative; subordinate to `INV-CORE-000` §III.1,3–6, `INV-CORE-001` §III, VIII, `INV-ARC-006` §V, `INV-ARC-009` §V, `INV-ARC-016` §V and `INV-ARC-021` §V, VII. `FEAT-CORE-000` §II–V requires one atomic context; Ledger owns all compensation and money state. This contract explicitly incorporates `SPEC-OPS-001` §III.3.8 and `SPEC-LED-002` §§III–VIII under `DOM-LED-001` §VII.1–1A.

---

## IV. Dependencies

- `docs/FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`
- `docs/DOMAIN/DOM-LED-001_LEDGER_DOMAIN.md`
- `docs/DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md`
- `docs/DOMAIN/DOM-STORE-001_STORE_AND_ENTITLEMENTS_DOMAIN.md`
- `docs/DOMAIN/DOM-OBL-001_OBLIGATIONS_DOMAIN.md`
- `docs/SPEC/SPEC-OPS-001_REVERSAL_AND_VOID.md`
- `docs/SPEC/SPEC-LED-002_COMMAND_IDEMPOTENCY_RESERVATION_AND_ENFORCEMENT.md`

## V. Execution Context

### 1. Required Inputs
* `original_transaction_id`: The ID of the transaction to be reversed.
* `reason`: Enum explaining the reversal (e.g., `ADMIN_CORRECTION`, `PURCHASE_CANCELLED`).
* `idempotency_key`: Unique request identifier.

### 2. Resolved Context (MANDATORY)
* `original_transaction`: The authoritative record from `DOM-LED`.
* `seat_id`, `class_id`: Derived from the original transaction.
* `correlation_id`: **MUST** retain exactly the `correlation_id` of the original operation.

---

## VI. Orchestration Logic

### 1. Verification Phase (Read-Only)
1. **State Validation**: Verify that the `original_transaction`:
    * Exists in `DOM-LED`.
    * Has no prior attributable compensation of any kind, as queried by Ledger under `DOM-LED-001` §VII.1A; accepted pending compensation counts. Exact reversal cannot coexist with prior partial/residual recovery.
    * Is not itself a terminal compensating transaction.
    * Is not an effect of a checking/savings transfer (`DOM-LED-001` INV-LED-014), in any spelling INV-LED-017 lists. Neither leg can be reversed, alone or together. The Ledger command refuses it for every caller, and no teacher surface offers it.
    * Is not of type `job_deposit`, `job_payout` or `job_deposit_return`. Those rows are refused here; only `FEAT-JOB-001` may return a job deposit (`DOM-LED-001` INV-LED-017). Teacher surfaces do not offer to reverse them.
2. **Positive Authorization**: An original is reversible only when its immutable, signed provenance (`feat_code` with the principal effect's `type`) matches a row below **and** its owning domain's current conditions hold. The transaction type alone proves nothing, and neither does the FEAT alone when it writes more than one kind of effect. Missing, ambiguous or unlisted provenance denies; a future FEAT or type is denied until this table is amended.

    | Operation | Provenance | Current conditions | Reversed by |
    | :--- | :--- | :--- | :--- |
    | Store purchase | `FEAT-STOR-001` / `purchase` | Every grant is a delayed-use item, hall pass or collective-goal contribution; unused, not past its expiry (whether or not the expiry has been recorded), and with no request waiting. A class-wide goal reversal instead closes any request still waiting on a contribution when it reverses that contribution. A contribution also follows `DOM-STORE-001` §VIII.E.5, and is not reversed on its own while its seat is unclaimed | This FEAT, or `FEAT-SUP-001` from an issue |
    | Teacher penalty | `FEAT-LED-006` / `penalty` | None beyond §VI.1.1 | This FEAT |
    | Manual payment | `FEAT-PROD-003` / `manual_payment`, with exactly one `manual_credit` payroll event of mechanism `TEACHER` | None beyond §VI.1.1 | `FEAT-PROD-003`, so the payroll event is reversed with the money |

    Everything else is final here, including automatic payroll (corrected only by interval invalidation, `FEAT-PROD-005`), platform-computed credits and insurance payouts that share the `manual_payment` type, interest, fees, transfers, obligation payments, immediate-use items and privileges. The automatic refund of an unmet collective goal at its deadline is a separate Store-domain authority (`FEAT-STOR-002`), limited to that goal's purchases.

    The same decision determines whether a control is offered and whether the command proceeds; the command takes it again under lock. The Ledger boundary independently refuses a calling FEAT or an original whose provenance is outside this contract. It does not check the current conditions, such as use or expiry; the calling FEAT SHALL. Also call `DOM-OPS.check_reversal_authorization(actor_id, original_transaction_id)`.
3. **Linked State Identification**: Resolve downstream Store entitlements through their owning-domain query. A missing frozen product version (`DOM-POL-001` §VII) does not by itself refuse a reversal, teacher or automatic: where every eligibility condition can still be established, the original Ledger amount is reversed, no other version stands in, the description names no product and the defect is recorded for investigation. A purchase of an expiring item cannot be shown to be unexpired without that version, so it is refused with nothing written; the control stays offered and the teacher is told to file a support ticket and escalate it to the developer. Any obligation-related monetary or grant provenance fails closed under `SPEC-OPS-001` §VII; it does not authorize reversal, void, or obligation status mutation.

### 2. Mutation Phase (Atomic Transaction)
1. **Ledger Reversal**:
    * Hold the scoped seat lock, then ClassEconomy, then original transaction lock, then pending rows/snapshots in deterministic order. Re-evaluate reversal eligibility and remaining recovery inside that transaction.
    * Invoke the Ledger posting domain command described by `FEAT-LED-001` inside this single FEAT context, never execute another FEAT, with:
        * For a single original effect, retain its account target and use signed integer `amount_cents = -original.amount_cents`. Do not invent source/destination accounts or a transfer for that effect.
        * `transaction_type`: `REVERSAL` (never `VOID`).
        * `description`: `Reversal of [original_id]: [reason]`.
        * `correlation_id`: The original transaction correlation identity.
        * Permanent `(class_id, feat_code, idempotency_key)` reservation and Ledger-defined replay fingerprint/version.
        * For a payroll-credit reversal, original public Ledger locator, opaque reversal intent locator and `compensation_amount_cents` equal to the absolute recovery debit. These are mandatory so later partial/residual recovery sees the full recovery; funding transfer legs contribute zero.
2. **Audit Finalization**:
    * Record the compensation as a new immutable ledger transaction linked through `correlation_id` and transaction type.
3. **Linked State Resolution**:
    * Invoke the Store domain command to append `REVOKED` for every entitlement the purchase granted. Reversing a met collective goal records `REVERSED` for the class and does this for every claimed contributor in one transaction, or does nothing. A contributor whose seat is unclaimed is reversed once, under that recorded decision, after the seat is claimed again.
    * Obligation provenance has already denied execution; no obligation void or status mutation is permitted.
4. **Audit Trace**:
    * Emit `ACT-MONY-003` via `DOM-OPS`.

---

## VII. Invariants & Constraints

1. **Exact Reversal**: A reversal MUST counteract the exact integer amount of the original. Partial corrections require a separately authorized correction operation; they are not represented as a transaction void.
2. **Chain Integrity**: The original transaction record is permanent; it MUST NOT be updated to represent the reversal.
3. **No Double-Resolution**: Idempotency MUST ensure that multiple resolution requests for the same transaction result in only one terminal compensating transaction. A compensating transaction itself cannot be voided or reversed.
4. **Correlation Preservation**: The compensating transaction MUST use the original transaction's `correlation_id` and immutable `original_transaction_id`. Ledger derives reversal linkage through DOM-LED-001 §VII.0 and enforces one exact child even across distinct command keys. Neither pending nor posted reversal initializes an original-row pointer. The same lock and linkage rules apply to reversal of an original debit; positive-credit reversal additionally enforces §VII.1A compensation authority.

---

## VIII. Audit Requirements

The `DOM-OPS` audit log MUST contain:
* `original_transaction_id`
* `reversal_transaction_id`
* `reason`
* `correlation_id`
* `outcome`: (SUCCESS | ALREADY_REVERSED | UNAUTHORIZED)

---

## IX. Change Notes

**2.3 (2026-12-23)**, owner ruling 2026-12-23. Checking/savings transfers cannot be reversed. Reversing one leg changes the student's total, and no product requirement exists for reversing both. §VI.1 states the refusal, and the §VI.2 instruction for inverting two legs is removed. Existing Ledger rows and a student's own transfers are unaffected.

**2.1 (2026-10-03)** supersedes 2.0's reversal-only prior-compensation check and nested FEAT call. Exact reversal is available only for uncompensated originals. Separately authorized partial/residual payroll correction belongs to `FEAT-PROD-003`/`FEAT-PROD-005`, uses proposed `payroll_correction` and is never REVERSAL or VOID. This document does not authorize partial Store refunds or change Store entitlement eligibility. Incorporates `SPEC-OPS-001` §III.3.8 and `SPEC-LED-002` §§III–VIII through `DOM-LED-001` §VII.1–1A.

## X. Amendment

**2.7 (2027-01-01)** states how a reversal proceeds or is refused when the purchase's frozen product version cannot be resolved (owner ruling 2027-01-01). No other eligibility rule changes.

**2.6 (2026-12-26)** refuses the three Jobs Ledger types (owner rulings 2026-12-23). No other eligibility rule changes.

**2.5 (2026-12-24)** An unclaimed contributor no longer blocks a class-wide goal reversal; that contribution is reversed after the seat is claimed again (owner ruling 2026-12-24).

**2.4 (2026-12-23)** replaces eligibility by exclusion with the exhaustive list of §VI.1.2 (owner ruling 2026-12-23). It removes the `REFUND` outcome, which returned money while the student kept the item. Reversals already recorded stand; nothing is compensated or invalidated retroactively.

Increment the version, effective date and supersedes fields and preserve exact reversal, terminality and the governing INV/DOM authority.
