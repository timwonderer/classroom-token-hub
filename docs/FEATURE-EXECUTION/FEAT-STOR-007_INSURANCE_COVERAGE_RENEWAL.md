# FEAT-STOR-007: Insurance Coverage Renewal

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
| :--- | :--- | :--- | :--- | :--- |
| FEAT-STOR-007 | 1.3 | 2026-12-28 | 1.2 | Normative |

## I. Purpose

Coordinate the recurring premium lifecycle of an insurance entitlement: assess each period's premium in advance (missed periods excepted, §V.B), attempt automatic payment, and apply the policy's nonpayment behavior.

This FEAT is a coordinator. It owns no persistence. Every mutation it causes is performed by the owning domain's canonical command:

- bill-cycle succession and termination, and premium assessment and satisfaction — Obligations (`DOM-OBL-001`);
- premium payment — Ledger (`DOM-LED-001`), through the lawful obligation-satisfaction path;
- nonpayment expiry — Store and Entitlements (`DOM-STORE-001`, `FEAT-STOR-002`).

It introduces no insurance-specific recurrence, scheduling, or replay machinery. It uses `schedule_next_bill_cycle`, its command reservation, and the same advance-assessment rule rent uses (`DOM-OBL-001` §V.7).

## II. Authority

Store and Entitlements owns the insurance coverage lifecycle and its usability (`DOM-STORE-001` §VIII.E.1).

Obligations owns premium-obligation truth, the premium lineage, and the product-blind read of whether the lineage's required obligations are satisfied (`DOM-OBL-001` §VIII).

Policies owns the frozen terms of the purchased policy version: premium, cadence, bill preview interval, and nonpayment mode (`DOM-POL-001A` §V.E). They are resolved from the exact `policy_uuid` the entitlement and its cycles carry, never from the family's current row.

Ledger owns money movement.

## III. Required Context

- `class_id`
- the insurance `entitlement_id`; the premium lineage's `internal_ref` derives from it alone (`DOM-OBL-001` §II.B)
- the canonically resolved reference time (`INV-ARC-015` §VII)
- a command identity for each succession it requests (`DOM-OBL-001` §V.7)

## IV. Cadence

The purchase instant begins the first period. The purchase's class-local calendar date is the cadence anchor; for an entitlement granted by continuation (§V.A) the anchor is the class-local date of the boundary where it begins, and its first period begins at that boundary. Boundary `n` is `anchored_recurrence_boundary(anchor, cadence, n, overflow = roll_forward)` at class-local midnight (`SPEC-TIME-001` §IX.12); `WEEKLY` is seven class-local calendar days, `MONTHLY` rolls forward when the anchor day does not exist. Every boundary is derived from the anchor, never from the previous boundary.

## V. Advance Assessment and Automatic Payment

When the current cycle's assessment point arrives (`next_assessment_at − preview`, preview from that cycle's own `policy_uuid`), and the lineage is not terminated, the FEAT SHALL, subject to §V.B, in one transaction:

1. request succession for the next period through `schedule_next_bill_cycle`, with that period's boundaries from §IV;
2. assess that period's premium against the new cycle — the frozen per-period premium (`SPEC-ECON-003` §4.4.2), due at the new cycle's `cycle_boundary_at`;
3. attempt automatic satisfaction from the seat's available funds through the lawful satisfaction path.

Automatic satisfaction has the independent available-funds eligibility required by DOM-STORE-001 §VIII.E.1. The FEAT supplies Class banking directives and obtains Ledger's pure full-funding conclusion under canonical seat → class serialization. Checking may fund the entire premium, or enabled protection may cover the entire checking shortfall from savings. If neither can fund it completely, no automatic debit is authorized: the premium remains outstanding. The FEAT does not duplicate balance arithmetic or consume a checking-only shortcut that bypasses eligible protection. This conditional automatic intent differs from a student's separately authorized manual payment, which follows FEAT-LED-000's shared charge-funding rule and may debit checking below zero. No additional fee applicability is created.

If automatic satisfaction fails, the premium remains outstanding and the transaction still commits steps 1–2. The student may satisfy it manually at any later time, before or after its due boundary, through the ordinary obligation payment path. Whether a fee applies to the failed attempt is governed by `SPEC-ECON-003` §4.5.1.1, unchanged by this FEAT.

The FEAT SHALL NOT assess a premium for a period that begins after the lineage's termination.

### V.A Superseded or withdrawn version

Before step 1, the FEAT resolves the version the lineage would renew under, as of the period's scheduled assessment point, whenever the run occurs, following the successor links that existed at that instant (`DOM-POL-001A` §D). A version is **withdrawn** only if it was retired at or before that instant. Hiding a version ends new enrollment and does not affect renewal or continuation of coverage already held. Stopping and continuation take effect from that instant. Where the version history reachable from the lineage cannot establish this (a retired version with no retirement instant, a version not retired that carries one, or an instant before the version existed), the FEAT SHALL NOT process the lineage: it records no cycle, assesses nothing, terminates nothing, continues nothing, and reports an integrity failure.

- **No successor, and the current version is not withdrawn.** Ordinary renewal: steps 1–3 above.
- **A successor that is not withdrawn.** Continuation (`DOM-STORE-001` §VIII.E.1), in the same transaction, instead of steps 1–3:
  1. stop renewal of this lineage through the Obligations termination command, as of the scheduled assessment point, so coverage ends at the current period's end;
  2. grant a new `INSURANCE` entitlement to the same seat under the successor, effective at that boundary, carrying the entitlement it continues;
  3. start its lineage: cycle 1 is `[boundary, anchored boundary 1)`, anchored at the boundary's class-local date (§IV), carrying the successor's `policy_uuid`;
  4. assess cycle 1's premium (the successor's frozen premium, due at the boundary) and attempt automatic satisfaction as in step 3.
  The new entitlement is then renewed by this FEAT like any other. A continuation is idempotent on the entitlement it continues: a rerun grants nothing further.
- **Otherwise** (the current version is withdrawn, and no version superseding it is available): stop renewal as in continuation step 1, and grant nothing. Coverage ends at the boundary (`FEAT-STOR-002` §IX.C).

Nonpayment (§VII) is examined first, as always: a lineage terminated for nonpayment neither renews nor continues.

### V.B Missed periods

A period is **missed** as `DOM-OBL-001` defines for a cycle scheduled without assessment. An entitlement is **suspended** while its lineage, or a lineage it continues, has a missed period with no assessment. Suspension is derived, SHALL NOT be persisted, and applies only to those lineages. When a run finds a period wholly elapsed unrecorded, or the entitlement suspended, the FEAT SHALL record each due period through succession, with its anchored boundaries and the version of §V.A, and SHALL NOT assess it or attempt satisfaction. A period still running and not preceded by a missed period follows steps 1-3. Nonpayment (§VII) is examined as always. When an entitlement is no longer suspended, a recorded, unassessed period that has not ended is assessed under steps 2 and 3 once its assessment point has arrived.

### V.C The teacher's decision

While a class has unresolved missed periods, the teacher is shown, at sign-in and until decided, each affected **offering**: every version linked by succession in that class. For each it shows each affected period, its original premium, the version that governs it and the number of students. The teacher makes one choice per offering:

- **Retry.** Assess each recorded, unassessed period that has begun, on its recorded cycle and under its own version, and attempt automatic satisfaction, oldest first.
- **Skip.** Assess and, in the same transaction and at the same instant, waive each such period through the current one. No satisfaction is attempted, no money moves, and nothing is represented as paid.

Neither choice moves a boundary. The command acts only on the complete, reconciled set of periods shown for review. It serializes on the affected seats before reading and records no period: recording periods is renewal's responsibility (§V.B), and the command starts no reconciliation of its own. Where a begun period of an affected entitlement is not yet recorded, it refuses without mutation as reconciliation pending. Where the periods differ from those shown, it refuses without mutation and the teacher reviews the current set. Each refusal states its reason. It does not decide an assessed period again. Cycles of a removed seat are not affected periods. A period missed later requires a new decision. It SHALL record audit evidence identifying the teacher, the choice and each affected assessment (`DOM-OPS-002`, insurance premium decision event).

## VI. Rollover

At a coverage boundary the previous period ends unconditionally. The FEAT performs no write to make the new period usable: usability is derived (`DOM-STORE-001` §VIII.E.1). A premium satisfied before the boundary yields continuous coverage; an unsatisfied premium leaves the new period gated until satisfaction, and satisfaction restores usability from that moment forward only. A premium assessed after its period ended does not gate before its own deadline (`DOM-STORE-001` §VIII.E.1).

## VII. Nonpayment

The purchased policy version's `nonpayment_mode` governs.

**`ACCUMULATE`.** The FEAT continues §V on cadence regardless of outstanding premiums, subject to §V.B. It never terminates the entitlement for nonpayment.

**`CANCEL_AFTER_X_DAYS`.** A premium's nonpayment deadline is the later of its coverage boundary and the instant it was assessed, plus `cancel_after_days` class-local calendar days. The governing deadline is that of the earliest outstanding premium. Later assessments do not reset it. A premium not yet assessed is never delinquent. §V continues until the deadline, so further premiums may be assessed while the delinquency is unresolved. When the deadline is reached and that premium is still unsatisfied, the FEAT SHALL, in one transaction:

1. record `EXPIRED` for the insurance entitlement with a nonpayment cause, effective at the deadline (`FEAT-STOR-002`);
2. terminate the premium lineage through the Obligations termination command with the deadline as its termination instant, so that no later period is assessed; any unpaid advance premium for a period beginning at or after the deadline is withdrawn in the same transaction (`DOM-OBL-001` §V.8).

It SHALL NOT void, reverse, waive, or forgive a premium for any period that began before the deadline. Payment after termination settles the obligation and does not resurrect the entitlement.

**Stopping renewal.** Stopping renewal is not this FEAT's action, but its effect on an advance-assessed period follows the same rules (`DOM-STORE-001` §VIII.E.1): a period with any payment applied to its premium is committed and runs to its end (usable once fully satisfied); an advance premium with nothing paid is withdrawn (`DOM-OBL-001` §V.8) in the same transaction that terminates the lineage at the current period's end. This FEAT SHALL NOT assess a premium for any period at or after a termination instant. A request to stop renewal takes effect from the instant it is made. Periods up to that instant that are not yet recorded are first recorded and classified under §V. No period beginning after the request is recorded for this purpose. Where §V.A forbids processing the lineage and periods are unrecorded, the request is not executed.

## VIII. Idempotency and Replay

Succession replay is governed by `DOM-OBL-001` §V.7: each succession carries its own command identity, and a losing race is a conflict, never a replay and never a later successor. Assessment and satisfaction replay follow their own Obligations and Ledger contracts. Nonpayment expiry is idempotent on the entitlement: an entitlement already expired is not expired again, and a lineage already terminated is not terminated again.

## IX. Atomicity and Failure

Each unit in §V and §VII commits entirely or not at all, except that a failed automatic payment attempt is an expected outcome of §V, not a failure: the succession and assessment commit, and the premium stays outstanding.

A run that finds nothing due for an entitlement writes nothing.

## X. Prohibited Patterns

- persisting a cached `SUSPENDED`, `payment_current`, or similar authorization flag;
- inspecting obligation tables, or reconstructing payment status, instead of the Obligations read;
- deriving a boundary from a previous boundary, from a fixed day count for `MONTHLY`, or by clamping to month end;
- resolving premium, cadence, preview, or nonpayment terms from any policy row other than the exact `policy_uuid` the entitlement and its cycles carry;
- scaling the premium by the length of a period;
- restoring coverage retroactively for a gated interval;
- recording nonpayment termination as `REVOKED`, or withdrawing an assessed premium except under `DOM-OBL-001` §V.8;
- insurance-specific succession, scheduling, or replay machinery parallel to the Obligations commands;
- assessing a missed period without the teacher's decision;
- persisting a suspension or pending-decision flag;
- resolving a late period's version, stop or continuation as of the time the run occurs;
- recording a cycle under an assumed version.

## XI. Postconditions

- After an assessment point under ordinary renewal: exactly one successor cycle and one premium assessment exist for the next period, and a satisfaction exists if and only if automatic payment succeeded. Under §V.B the cycle exists with no assessment until the teacher decides or the entitlement is no longer suspended.
- After an assessment point under continuation: the lineage is terminated at the current period's end, and exactly one continuing entitlement exists, effective at that boundary, with one cycle and one assessed premium.
- After an assessment point for a withdrawn version: the lineage is terminated at the current period's end and nothing is granted.
- After a boundary: the entitlement is usable if and only if Obligations reports its required premiums satisfied and it has not expired.
- After a nonpayment deadline under `CANCEL_AFTER_X_DAYS` with the triggering premium unsatisfied: the entitlement is `EXPIRED` with a nonpayment cause, the lineage is terminated at the deadline, every premium for a period that began before the deadline is still outstanding or satisfied as before, any unpaid advance premium for a later period is withdrawn, and no later premium is ever assessed.

## XII. Dependencies

- `DOM-STORE-001` §VIII.C, §VIII.E.1
- `DOM-OBL-001` §II.B, §V.7, §VIII, §IX
- `DOM-POL-001` §VII; `DOM-POL-001A` §V.E
- `SPEC-TIME-001` §IX.12–13
- `SPEC-ECON-003` §4.4.2, §4.5.1.1
- `FEAT-OBL-002` (bill-cycle succession)
- `FEAT-STOR-002` (entitlement expiry; §IX.C teacher cancellation)
- `FEAT-CLASS-003` (successor link on edit)
- `FEAT-STOR-003` (claims; eligibility, billing-affected claims, per-period scope)
- `DOM-OPS-002` (insurance premium decision audit event)
- `FEAT-LED-000` §VIII/XI.5 (typed shared funding, with independent available-funds automatic eligibility)
- `DOM-CLASS-001` §X (pure banking directives)

## XIII. Amendment

**1.3 (2026-12-28)** adds §V.B (missed periods are recorded and not assessed) and §V.C (the teacher's Retry or Skip decision); resolves a late period's version, stop and continuation as of its scheduled assessment point; withdraws a version only by retirement, not by hiding; counts the nonpayment deadline from the later of the coverage boundary and the assessment; and states when a request to stop renewal takes effect.

**1.2 (2026-10-14)** adds §V.A (owner ruling 2026-10-14): a holder of a superseded version continues under the successor through a new entitlement at the boundary, and a withdrawn version with no successor on sale stops renewing. Previously a superseded or withdrawn version renewed indefinitely. Terms still resolve only from the exact `policy_uuid` each lineage carries.

**1.1 (2026-10-03)** clarifies available-funds eligibility using Ledger-owned full-funding evidence including eligible protection. Retains failed automatic attempts, coverage gating and nonpayment lifecycle; universal funding does not create an unconditional automatic debit.


Revisions must remain consistent with `DOM-STORE-001`, `DOM-OBL-001`, `DOM-POL-001`, and `INV-ARC-015`, and SHALL NOT introduce persistence owned by this FEAT.
