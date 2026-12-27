# SPEC-ECON-003: Economic Engine Calculation and Reference Specification

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| SPEC-ECON-003    | 2.8 | 2026-12-26 | 2.7 |       Normative |

---

## 1. Purpose

This specification is the single canonical technical source for the Economic Engine's calculations, reference values, and unified CWI Helper presentation contract.

The Economic Engine exists to remove pricing guesswork from classroom economy setup by deriving coherent numbers from class context instead of requiring teachers to invent them manually.

This document defines the canonical calculations, ratios, bands, and constraints used by the engine.

---

## 2. Scope

This specification governs:

- CWI derivation,
- policy-mode ratio bands,
- Store economic-role reference bands,
- weekly savings targets,
- Jobs payout, cooldown and deposit guidance, and the Jobs allowance formula,
- interest doubling-time constraints,
- interest-growth formulas,
- the insurance **premium pricing envelope** and the separation of premium pricing (economic-mode axis) from coverage contract (insurance-tier axis) for the three canonical insurance products,
- economic solvency and coherence checks,
- deterministic reference values used by the engine.
- the unified teacher-facing CWI Helper information and consequence primitives for every pricing surface.

V2 deliberately retains weekly CWI, Tight/Default/Comfortable modes, the existing
insurance period semantics, and the interest doubling-time model. Store
Basic/Standard/Premium/Luxury price tiers are replaced in v2 by the three economic
roles defined in § 4.7. Dynamic economic cycles, cycle-relative CWI,
survivability-first modeling, replacement Store roles, removal of Economic Modes,
and predictive student-behavior modeling are deferred to v2.5 and are not
introduced by this revision.

This specification does NOT govern:

- class identity,
- class existence,
- policy lineage,
- FEAT orchestration,
- ledger posting,
- execution timing,
- or feature activation mechanics.

Those responsibilities remain with the relevant `DOM-*`, `SPEC-*`, and `FEAT-*` documents.

---

## 3. Governing Authority

This specification is subordinate to:

- `INV-CORE-000`
- `INV-CORE-001`
- `INV-ARC-009`
- `INV-ARC-015`
- `DOM-CORE-001`
- `DOM-CLASS-001`
- `DOM-CLASS-002`
- `DOM-CLASS-003`
- `SPEC-ECON-001`
- `SPEC-ECON-002`

This specification is authoritative over:

- the Economic Engine's calculation model,
- the canonical economic reference values,
- the banding rules used for class-economic recommendations,
- the derivation constraints for teacher-facing output.

---

## 4. Core Calculations

### 4.1 Classroom Wage Index

The Classroom Wage Index (`CWI`) is the base weekly economic reference for a class.

`CWI` SHALL be derived from expected weekly earning capacity.

Canonical definition:

```text
CWI = hourly_pay_rate × expected_weekly_hours
```

Where:

- `hourly_pay_rate` is the canonical pay rate for the class configuration.
- `expected_weekly_hours` is the expected number of earning hours available in a typical week.

`CWI` is the normalization base for all ratio-based economic outputs in this specification.

---

### 4.2 Weekly Savings Target

The engine SHALL provide a canonical weekly savings target as a percentage of `CWI`.

| Economic Mode | Weekly Savings Target |
| --- | ---: |
| `tight` | 5% of CWI |
| `default` | 10% of CWI |
| `comfortable` | 15% of CWI |

Formula:

```text
weekly_savings_target = CWI × savings_rate
```

---

### 4.3 Weekly Rent

The engine SHALL provide a canonical weekly rent band as a percentage of `CWI`.

| Economic Mode | Weekly Rent Band |
| --- | ---: |
| `tight` | 30% to 40% of CWI |
| `default` | 35% to 50% of CWI |
| `comfortable` | 40% to 55% of CWI |

Formula:

```text
weekly_rent = CWI × rent_rate
```

with `rent_rate` constrained to the mode-specific band.

---

### 4.4 Insurance

Insurance is not a single product. `FEAT-STOR-003` defines three canonical insurance
products, each with a distinct claim lifecycle and therefore a distinct economic
reference model:

- `TRANSACTION`
- `PRODUCTIVITY`
- `NON_MONETARY`

This section is referenced to `FEAT-STOR-003` **only** to establish why the Economic
Engine must model these three products separately. `FEAT-STOR-003` remains authoritative
over claim submission, validation, approval, and compensation execution. This
specification is authoritative only over the CWI-relative economic reference values used
to price and bound insurance.

#### 4.4.1 Two Independent Axes

Insurance economics are governed by two axes that MUST be kept separate:

1. **Insurance tier (coverage axis).** For products that use tiers, `Basic`, `Mid`, and
   `Premium` define the insurance **contract / benefit** — what the policy covers and its
   coverage limits. Tier is the coverage axis.

2. **Economic policy mode (pricing axis).** `tight`, `default`, and `comfortable` affect
   the recommended **premium** — what the coverage costs. Economic mode is the pricing
   axis.

**Axis-separation rule (normative).** Economic mode governs **pricing recommendations**
only. Product and tier configuration govern **coverage parameters** only. Economic mode
MUST NOT silently change any configured coverage parameter — reimbursement percentage,
payout multiple, claim allowance, maximum claimed basis, waiting period, or coverage
boundary. For example, if a `Premium PRODUCTIVITY` definition reimburses X% of validated
lost wages, X% is identical in `tight`, `default`, and `comfortable`.

**Derived monetary exposure is not a coverage parameter.** For monetary products whose
ceiling is derived as `maximum_policy_payout = premium × payout_multiple`, economic mode
legitimately changes the resulting dollar ceiling **because it changed the premium**, which
is an economic input. This is intentional and is not a violation of the axis-separation
rule. What mode MUST NOT change is the configured `payout_multiple` (or reimbursement %,
claim allowance, etc.) itself. Consequently, this specification does **not** claim that a
given tier yields the same dollar benefit across modes — only the same *coverage
parameters*.

Depending on product type, tier-controlled (coverage-axis) values MAY include:

- reimbursement percentage;
- payout multiple (where the ceiling is derived as `premium × payout_multiple`);
- claim allowance;
- maximum claim basis;
- maximum payout;
- waiting period;
- other product-specific coverage limits.

The exact numerical coverage values for each tier are defined per product in the canonical
preset tables (§ 4.4.3–§ 4.4.5), selected deterministically per § 4.4.8. Implementations MUST
source them from this document and MUST NOT invent or override them.

#### 4.4.2 Premium Pricing Envelope (economic-mode axis)

The engine SHALL price insurance premiums CWI-relative, within the canonical mode-specific
premium envelope:

| Economic Mode | Insurance Premium Band |
| --- | ---: |
| `tight` | 6% to 14% of CWI |
| `default` | 5% to 12% of CWI |
| `comfortable` | 4% to 10% of CWI |

These bands are the recommended pricing envelope for insurance premium recommendations
across all three products and all tiers. Teachers MAY configure a premium outside the
recommended band; the band is engine guidance, not a hard cap.

Constraints on premium derivation:

- premium pricing MUST be CWI-relative;
- economic mode determines the lawful/recommended premium envelope;
- product and tier coverage determine the benefit contract, never the premium envelope;
- the recommended premium MUST be deterministic;
- the premium is an economic **input** that MAY, for monetary products, feed a derived
  payout ceiling (`maximum_policy_payout = premium × payout_multiple`).

The envelope is **not independently immutable**. It is contingent on the coverage models it
prices, and it MUST be re-evaluated as each product's coverage economics are settled:

- `PRODUCTIVITY` — coverage model is now sufficiently settled (§ 4.4.4) that the envelope
  can be tested against real exposure. The hard weekly boundaries in § 4.4.4 bound exposure
  independently of the premium.
- `TRANSACTION` — coverage economics remain unresolved (§ 4.4.3); the envelope is
  provisional for this product until they are settled.
- `NON_MONETARY` — the envelope is **affordability guidance only**, not an exposure-based
  price (§ 4.4.5).

The deterministic premium-selection rule for the canonical presets is defined in § 4.4.8.
No `risk_factor`, `premium = liability × risk_factor`, or equivalent exposure-multiplier
formula is canonical under this specification; the preset premium is selected directly from
the mode band by tier (band bottom / midpoint / top).

**Coverage period normalization (all period-priced products).** The premium envelope above
is expressed per canonical week. When a policy's coverage period is longer than one week,
period-level economic values scale by the **actual** duration of the coverage interval, not
by a fixed constant.

Monthly coverage MUST NOT be defined as a fixed 4-week economic period. A monthly policy
runs from one canonical renewal boundary to the next; its economic week-equivalent is
derived from the actual number of class-local calendar days in that interval:

```text
coverage_week_equivalent = covered_class_local_calendar_days / 7
```

The coverage interval is **half-open**: `[coverage_start, next_renewal)`. The start day is
covered; the next renewal boundary belongs to the following cycle and is not double-counted.
For the Aug 25 → Sep 25 example this yields 31 covered class-local calendar days (Aug 25
through Sep 24 inclusive), with Sep 25 opening the next cycle.

Weekly coverage has a `coverage_week_equivalent` of exactly `1`.

Period-normalized values then derive from the actual duration, e.g.:

```text
weekly_filing_allowance = ceil(weekly_allowance)             # § 4.4.8
maximum_policy_payout = period_premium × payout_multiple      # where applicable
```

Example: a policy renewing August 25 → September 25 covers 31 class-local days, so
`coverage_week_equivalent = 31 / 7 ≈ 4.4286`.

**The premium is the exception.** The premium charged for each billing period is the
frozen contractual amount of the purchased policy version. It does not scale with the
number of days in any particular period: a monthly policy charges the same premium
for a 28-day period and a 31-day period, as a real insurance contract does.
`period_premium` in the formulas of this section denotes that frozen per-period
premium. The per-week envelope and `coverage_week_equivalent` inform the Economic
Engine Helper's premium *recommendation* while a policy is being authored (§ 4.9);
once authored, the premium is fixed for every period of that policy version.

Covered-day derivation and renewal boundaries MUST use canonical class-local temporal
resolution — never elapsed seconds — so that DST or timezone transitions do not distort the
economic period.

The upcoming renewal period MUST be calculable before renewal. Student-facing insurance UI
SHALL surface the next coverage interval, the next premium, and other derived renewal values
ahead of the charge so students can plan for renewal.

#### 4.4.3 `TRANSACTION` Insurance

`TRANSACTION` insurance reimburses part of a single posted Ledger transaction. Consistent
with `FEAT-STOR-003`, one claim covers exactly one canonical Ledger transaction. Its
monetary model mirrors `PRODUCTIVITY`: reimbursement is a percentage of the covered
transaction loss, the period ceiling is `period_premium × payout_multiple`, and premiums are
selected from the mode band per § 4.4.8.

Canonical preset values (weekly filing limits; payout economics per § 4.4.2):

| Parameter | Single | Basic | Mid | Premium | Teacher recommended range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Reimbursement % | 60% | 40% | 60% | 80% | 30–90% |
| Payout multiple | 4× | 3× | 4× | 5× | 2×–7× |
| Claims / week-equivalent | 2 | 1 | 2 | 3 | 1–3 |
| Claim window | 7 days | 3 days | 7 days | 14 days | 1–14 days |
| Tight premium | 10% CWI | 6% | 10% | 14% | 6–14% CWI |
| Default premium | 8.5% CWI | 5% | 8.5% | 12% | 5–12% CWI |
| Comfortable premium | 7% CWI | 4% | 7% | 10% | 4–10% CWI |

**Eligibility hard contract (non-overridable).** Independent of the tier/coverage values,
a `TRANSACTION` claim is eligible only when the referenced transaction is:

- a negative (debit) transaction;
- inside the configured filing window;
- not on CTH's global disallowed list;
- not previously claimed;
- not obligation-related;
- not collective-goal-related;
- not a transfer;
- and, when item-related, tied to an item/entitlement that was actually purchased **and
  used**, but **not revoked or expired**.

These are mechanical eligibility gates only; the teacher retains approval authority per
`FEAT-STOR-003`.

#### 4.4.4 `PRODUCTIVITY` Insurance

`PRODUCTIVITY` is the canonical product name for attendance / lost-wage insurance.

Its purpose is to reimburse some portion of wages the covered student could potentially
have earned on eligible class-local dates where the student had **no clock-in /
productivity session**. It compensates the economic consequence of lost productivity; it
does **not** assert that the student actually worked the claimed hours.

Intended claim model (economic reference view; execution semantics remain in
`FEAT-STOR-003`):

1. Student selects an otherwise eligible class-local date with **no clock-in / productivity
   session**.
2. Student enters the number of hours being claimed for that date.
3. Backend validates the claim against the configured insurance contract and authoritative
   Productivity / Payroll facts.
4. The teacher retains approval / rejection authority as defined by `FEAT-STOR-003`.
5. Approval compensates through the canonical `MANUAL_CREDIT` lifecycle.
6. Historical attendance, productivity sessions, worked minutes, and ordinary payroll
   remain unchanged.

**Loss and reimbursement basis.** CTH does **not** derive a daily wage and does **not**
divide CWI across an assumed number of school days. Validated loss is computed directly
from the student's own claimed hours:

```text
validated_claimed_loss = validated_claimed_hours × hourly_pay_rate
reimbursement          = validated_claimed_loss × reimbursement_percentage
```

**Payout ceiling.** The policy's payout ceiling is derived from the premium:

```text
maximum_policy_payout = premium × payout_multiple
```

**Effective payout (period capacity is the monetary ceiling).** A single approval's actual
payout is bounded by the insurance-contract period ceiling:

```text
actual_payout = min(
    gross_reimbursement,               # validated_claimed_loss × reimbursement_percentage
    remaining_period_payout_capacity   # insurance-contract ceiling (period)
)
```

The **period** capacity is the insurance-contract ceiling (derived from
`maximum_policy_payout`, period-normalized per § 4.4.2) and is the monetary ceiling on any
single approval's payout. Approval-time payout bounding — including the two-resource rule
(remaining claim allowance and remaining period payout capacity) — is execution semantics
owned by `FEAT-STOR-003` per the scope boundary in § 4.4; this specification states the
CWI-relative economic reference values only and does not impose an additional approval-time
weekly payout clamp.

**Engine-recommended, teacher-configurable.** The Engine recommends ranges for the
reimbursement percentage, payout multiple, premium, and other applicable limits. Teachers
MAY configure values outside the recommended ranges.

**Economic-coherence guidance (advisory).** The following are CWI-relative economic
reference comparisons. They are advisory guidance — surfaced to inform the teacher and the
student, not enforced as approval-time or submission-time denials by this specification:

- comparing `total_validated_PRODUCTIVITY_claimed_hours_week` against `expected_weekly_hours`
  within a canonical class-local week yields a non-blocking guidance signal when exceeded;
- comparing cumulative `PRODUCTIVITY` payout against `CWI` within a canonical class-local
  week is an economic-coherence reference, not a payout clamp;
- unused weekly guidance capacity does **not** carry forward.

The mechanical submission-time hours ceiling is the configured daily payroll limit, applied
at submission per `FEAT-STOR-003`. The monetary ceiling on payout is the remaining period
payout capacity (above). The `expected_weekly_hours` / `CWI` comparisons above do not add a
further mechanical cap.

**Actual worked hours do NOT invalidate a claim.** `expected_weekly_hours` is an
Economic Engine input and economic-coherence guidance. It is **not** proof that a student
could not have earned additional hours in a given week. CTH SHALL NOT automatically compute
`actual_worked_hours + claimed_lost_hours <= expected_weekly_hours` and reject or reduce a
claim on that basis. The weekly comparison against `expected_weekly_hours` is advisory
guidance surfaced to the deciding teacher, not a mechanical cap; recorded worked hours are
separate authoritative facts that inform adjudication.

Example: a student with 4 recorded worked hours this week, `expected_weekly_hours = 5`, who
selects an eligible no-session date and claims 3 lost hours, MUST NOT be auto-rejected
merely because `4 + 3 > 5`. Instead CTH surfaces authoritative context to the deciding
teacher — claimed lost hours, recorded worked hours for the canonical week, configured
`expected_weekly_hours`, requested/derived reimbursement, and applicable policy limits — and
the teacher decides whether the counterfactual lost-hour claim is credible. This is
consistent with the lifecycle rule that mechanical eligibility lets a claim be considered
but never mandates approval. CTH enforces objective limits and surfaces evidence; it does
not convert an economic modeling input into an automated judgment about whether the claimed
lost opportunity actually existed.

**Coverage period.** Coverage may be weekly or monthly. Monthly period pricing follows the
week-equivalent normalization in § 4.4.2. A monthly policy's total ceiling is expected to
exceed `1× CWI` because the interval spans multiple week-equivalents; this is valid. The
weekly economic-coherence guidance above is evaluated **independently within each canonical
class-local week** — a larger monthly ceiling does not change the per-week `expected_weekly_hours`
or weekly `CWI` reference comparisons, which remain advisory in any individual week.

**Tiering is optional.** A teacher MAY offer a single `PRODUCTIVITY` configuration or a
`Basic` / `Mid` / `Premium` set. `payout_multiple` belongs **exclusively** to the
product/tier coverage axis: a single offering configures one multiple; a tiered offering
gives each tier its own recommended/configured multiple. Economic mode SHALL NOT derive,
alter, or select `payout_multiple`. Economic mode affects only the premium recommendation;
the derived monetary ceiling (`premium × payout_multiple`) may therefore change with mode
because the premium changed — this is intentional and is not a change to the coverage
parameter.

**Recommendation coherence.** The Engine SHOULD avoid internally nonsensical
recommendations, distinguishing the policy-period ceiling from the weekly `CWI` economic
reference:

- **Weekly coverage** — a recommended premium/multiple combination SHOULD NOT normally imply
  a policy ceiling above the weekly `CWI` payout reference.
- **Monthly coverage** — a total ceiling above `1× CWI` is expected and valid; the weekly
  `CWI` reference is still evaluated independently inside the period.

Teachers MAY configure outside Engine recommendations. If a teacher's selected
premium/multiple yields a nominal policy ceiling above what the remaining period payout
capacity could actually pay, CTH MUST NOT silently rewrite the configuration; it MUST
surface both the calculated dollar policy ceiling and the applicable weekly `CWI` reference
clearly.

Canonical preset values (weekly filing limits; payout economics per § 4.4.2):

| Parameter | Single | Basic | Mid | Premium | Teacher recommended range | Mechanical bound |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| Reimbursement % | 60% | 40% | 60% | 80% | 30–90% | ≤ 100% |
| Payout multiple | 4× | 3× | 4× | 5× | 2×–7× | payout ≤ remaining period payout capacity |
| Claimable days / week-equivalent | 2 | 1 | 2 | 3 | 1–3 | claim count ≤ remaining claim allowance |
| Tight premium | 10% CWI | 6% | 10% | 14% | 6–14% CWI | — |
| Default premium | 8.5% CWI | 5% | 8.5% | 12% | 5–12% CWI | — |
| Comfortable premium | 7% CWI | 4% | 7% | 10% | 4–10% CWI | — |

`premium × payout_multiple` yields the period ceiling; a single approval's payout is bounded
by the remaining period payout capacity (`actual_payout` above), and submission is bounded by
the configured daily payroll limit and remaining claim allowance per `FEAT-STOR-003`. The
weekly `1 CWI` and `expected_weekly_hours` figures are advisory economic-coherence guidance,
not mechanical caps. These preset values are settled; the weekly filing allowance rule
is defined in § 4.4.8, independent of billing cadence.

#### 4.4.5 `NON_MONETARY` Insurance

`NON_MONETARY` is the external-benefit insurance product. CTH records the lawful claim
decision but does not own, price the reimbursement of, or verify the external benefit
itself.

**Premium band is affordability guidance only.** Because this product has no economic
payout and CTH cannot value the external benefit, the generic CWI-relative premium envelope
of § 4.4.2 is applied here as **affordability guidance**, not as an exposure-based price.
The Engine's recommendation is of the form:

> Suggested premium: $X–$Y based on your configured class economy. Because this benefit
> occurs outside CTH, CTH cannot estimate its monetary value. Consider the value of the
> external benefit when selecting the final premium.

The teacher remains free to set the premium outside that recommendation.

**Mechanically governable contract.** CTH MAY govern only what it can actually enforce:

- premium;
- weekly or monthly coverage period;
- claim allowance;
- timing / waiting restrictions where applicable;
- the teacher-defined external benefit descriptor.

`NON_MONETARY` MUST have **no**:

- reimbursement percentage;
- payout multiple;
- monetary payout ceiling;
- actuarial / risk calculation.

Canonical preset values (weekly filing limits; payout economics per § 4.4.2):

| Parameter | Single | Basic | Mid | Premium | Teacher recommended range |
| --- | ---: | ---: | ---: | ---: | ---: |
| Claims / week-equivalent | 1 | 1 | 2 | 3 | 1–3 |
| Waiting period | 3 days | 7 days | 3 days | 0 days | 0–7 days |
| Tight premium guidance | 10% CWI | 6% | 10% | 14% | 6–14% CWI |
| Default premium guidance | 8.5% CWI | 5% | 8.5% | 12% | 5–12% CWI |
| Comfortable premium guidance | 7% CWI | 4% | 7% | 10% | 4–10% CWI |

The premium figures are **affordability guidance**, not calculated fair value; CTH cannot
value the external benefit. The `Single` column uses the mode-band midpoint (equivalent to
`Mid`) per § 4.4.8. All other coverage numbers here are mechanical limits only.

#### 4.4.6 Resolution Status

As of v1.2 the insurance economic model is numerically complete. The canonical preset tables
for all three products (§ 4.4.3, § 4.4.4, § 4.4.5), the deterministic premium-selection rule,
and the weekly filing allowance rule (§ 4.4.8) are **settled**.

No insurance numerical value remains intentionally TBD. Any future change to these values is
a normative amendment to this specification, not an implementation choice. Implementations
MUST source these values from this document and MUST NOT invent or override them in code.

#### 4.4.7 Presentation of Economic Values

CWI percentages and multiples are the Engine's internal normalization and calculation
mechanism. Teacher-facing surfaces SHALL present the **consequences** of a configuration
primarily in classroom currency, with CWI-relative figures as secondary context.

For example, given a `$40` premium and a teacher-selected `7×` payout multiple, the surface
SHALL present `$280 maximum policy payout` as the primary result, and MAY show `56% CWI` as
secondary context. This presentation rule does not change any calculation; it governs how
results are displayed.

#### 4.4.8 Deterministic Premium Selection and Period Scaling

For the canonical presets, the premium is selected directly from the mode band by tier — no
`risk_factor` or exposure-multiplier formula is used:

- **Basic** → bottom of the mode premium band;
- **Mid** → midpoint of the mode premium band;
- **Premium** → top of the mode premium band;
- **Single** → midpoint (equivalent to `Mid`).

```text
recommended_premium_rate(mode, tier) ∈ { band_lower_bound, band_midpoint, band_upper_bound }

coverage_week_equivalent = covered_class_local_calendar_days / 7   # half-open [start, next_renewal)

period_premium = CWI × recommended_premium_rate × coverage_week_equivalent
```

This is the Helper's premium **recommendation** while a policy is authored. The teacher's
authored premium is then frozen with the policy version and charged unchanged for every
billing period, whatever that period's length (§ 4.4.2).

**Monthly authoring normalization.** No concrete period exists while a monthly policy is
authored, so the recommendation uses a fixed normalization of **30** class-local calendar
days: `coverage_week_equivalent = 30 / 7` for a `MONTHLY` recommendation. This constant
applies to authoring recommendations only. It never defines a billing period (periods come
from anchored recurrence, `SPEC-TIME-001` § IX.12), and it never replaces the actual
covered-day count used for coverage-period economic normalization. Filing allowances remain weekly.

For monetary products (`TRANSACTION`, `PRODUCTIVITY`):

```text
maximum_policy_payout = period_premium × payout_multiple
```

**Weekly filing allowance (owner ruling 2026-11-03).** The configured transaction-claim or productivity-date limit is enforced at submission within the class-local Monday–Sunday filing week. It is `ceil(weekly_allowance)` regardless of billing cadence; monthly coverage never pools several weeks of filing slots. Rejected filings retain usage, and resubmitting a released date consumes another slot. Payout capacity remains coverage-period based. See DOM-STORE-001 §VIII.E.1 and FEAT-STOR-003 §XII.

---

### 4.5 Fines

The engine SHALL provide a canonical fine band as a percentage of `CWI`.

| Economic Mode | Fine Band |
| --- | ---: |
| `tight` | 5% to 10% of CWI |
| `default` | 5% to 12% of CWI |
| `comfortable` | 7% to 15% of CWI |

Formula:

```text
fine = CWI × fine_rate
```
#### 4.5.1 Internal Fines

**Historical persistence design, superseded by § 4.5.1.1 (issue #1647).** This
subsection originally specified how the retired overdraft/NSF fee was priced
and persisted. That fee is retired and nothing below is a live requirement;
it is kept only so the historical meaning of the `flat_overdraft_fee` /
`progressive_overdraft_fee` `economic_engine` columns, and any rows they
produced before the 2026-10-07 ruling, stays readable. The flat recommendation
band still has one live consumer, described after the table.

Overdraft/NSF fees and late fees used the same formula as generic classroom
fines recommendations — `fine = CWI × rate`. These recommendations surfaced
the recommended price range of the fine, not a single recommended price.

An internal fine could be configured in one of two shapes, priced against
**different** reference sets:

- **Flat.** Persisted as `flat_overdraft_fee`. A flat internal fee was an
  ordinary fine, recommended against the generic fine band of § 4.5.
- **Progressive.** Persisted as the precomputed `progressive_overdraft_fee`
  JSON object, using the escalating schedule below.

| Economic Mode | Tier 1 | Tier 2 | Tier 3|
| --- | --- | --- | --- |
| `tight` | 7% CWI | 12.5% CWI | 18% CWI |
| `default` | 5% CWI | 10% CWI | 15% CWI|
| `comfortable` | 4% CWI | 8% CWI | 12% CWI |

This progressive schedule was a **self-contained reference set**, not a
subdivision of the § 4.5 generic fine band: its purpose was escalation across
repeat occurrences, so its upper tiers sat above the generic band's ceiling
and its first tier could sit below the generic band's floor. Nothing
computes or persists a progressive fee today; `resolve_overdraft_fine`
(`app/services/economic_engine.py`) still returns this schedule as part of
its result, but no caller reads that part of it.

The two schedules ordered the economic modes differently, by design: the
generic band of § 4.5 rises from `tight` to `comfortable` alongside rent and
the savings target, while the progressive schedule escalated hardest under
`tight`, since repeat-occurrence pressure is the lever a leaner economy uses.

**Live consumer.** `resolve_overdraft_fine` still surfaces the generic flat
band (`fine = CWI × fine_rate`, § 4.5) as a recommended range for the
unrelated teacher-issued-penalty feature (`FEAT-LED-006`, the admin "Issue
Fine" page). That feature never persists to `economic_engine`: the teacher
picks an amount within the recommended range and it is posted as an ordinary
ledger penalty transaction. It never reads or sets the progressive schedule
above.

##### 4.5.1.1 Overdraft / NSF Fee Applicability

**No overdraft or non-sufficient-funds (NSF) fee is assessed** (owner ruling
2026-10-07; `DOM-OBL-001` 3.3 §II.C). A payment toward an existing obligation
(e.g. rent, insurance premium) that cannot be covered by the seat's spendable
funds leaves the obligation unpaid: it remains owed, accumulates with later
assessments, and is subject to late fees under its own policy. An NSF fee was
never an obligation: it is a Ledger fee, a side effect of a negative balance, and
a historical one may be reversed like any other fee (`DOM-OBL-001` §II.C).

A **Store purchase** is not charged an NSF fee. A purchase requires sufficient
funds: when checking, together with any full overdraft-protection transfer
under §4.5.1.1A, does not cover it, the Store refuses it before anything posts
(`FEAT-STOR-001` §VI.E). No agreement was formed, so there is no failed
agreement and no fee, as a declined card purchase costs nothing. §4.5.1.1A
(charge and deduction funding, including overdraft protection) is unaffected.

The fee's former scope, amount and recording (the teacher-set
`flat_overdraft_fee` / `progressive_overdraft_fee` and the business FEAT's
NSF-obligation orchestration) are retired along with the fee: the engine
columns and any historical rows they produced are untouched, but nothing
reads or writes them for a new fee going forward (issue #1647).

---

##### 4.5.1.1A Universal Charge and Deduction Funding

This technical rule is explicitly incorporated by `DOM-CLASS-001` §X,
`DOM-CLASS-002` §VII, and `FEAT-LED-000` §XI.5, deriving from
`INV-CORE-000` §III.3, `INV-ARC-009` §V and `INV-ARC-021` §V, VII.
It applies to every independently authorized checking charge or deduction,
including purchases, obligation payments, penalties, fees and payroll corrections.
It does not itself authorize the underlying business action.

For integer-cent checking balance `B`, savings balance `S`, and a lawful debit
`D > 0`, define `shortfall = max(0, D - B)`. When protection is enabled,
`shortfall > 0`, and savings can cover the **entire** shortfall (`S >= shortfall`),
the resolved plan transfers exactly `shortfall` cents from savings to checking
and applies the debit atomically. Otherwise it transfers nothing, leaves savings
untouched and applies the debit to checking, which may become negative. Partial
savings sweeps are prohibited. Resolution uses current authoritative available
balances while holding the seat serialization lock through posting.

Own-account transfers are excluded: insufficient source funds deny the transfer,
with no protection transfer. A Store purchase is eligible only when this
rule leaves checking at or above zero (`FEAT-STOR-001` §VI.E); a purchase never
takes the "applies the debit to checking, which may become negative" branch.
No overdraft or NSF fee is ever assessed (§4.5.1.1); this funding rule governs
only whether and how much savings transfers to cover a shortfall. A payroll
correction cannot generate an obligation, deferred debt or future deduction.

| Checking | Savings | Debit | Protection | Transfer | Final checking | Final savings |
|---:|---:|---:|:---:|---:|---:|---:|
| $2 | $3 | $10 | On | $0 | −$8 | $3 |
| $2 | $8 | $10 | On | $8 | $0 | $0 |
| $2 | $20 | $10 | Off | $0 | −$8 | $20 |
| −$2 | $12 | $10 | On | $12 | $0 | $0 |

All funding legs and the charge commit or roll back together. This revision
supersedes the prior penalty-specific savings exclusion; penalties still cannot
generate NSF fees. The originating FEAT records any independently authorized
failed-agreement obligation through its owning domain commands, never through
Ledger resolution. No existing fee amount or interest formula changes.

---

### 4.6 Collective Goals

The engine SHALL provide a canonical collective-goal band as a multiple of `CWI`.

| Economic Mode | Collective Goal Band |
| --- | ---: |
| `tight` | 1× to 3× CWI |
| `default` | 1× to 5× CWI |
| `comfortable` | 1.5× to 7× CWI |

Formula:

```text
collective_goal = CWI × goal_multiple
```

---

### 4.7 Store Economic Roles

Store products MUST select exactly one economic role. Roles describe the intended
economic meaning of a purchase; they do not force a price and do not silently
reclassify a teacher's choice.

The v2 roles replace Basic/Standard/Premium/Luxury. Their reference bands are
non-overlapping and are advisory, not enforcement boundaries:

| Economic role | CWI reference band | Meaning |
| --- | ---: | --- |
| Necessity | 1% to 10% of CWI | Routine or important purchase; the role a teacher is expected to pair with an item they also mark essential during overdue rent. |
| Convenience | 11% to 20% of CWI | Optional purchase that improves flexibility or experience. |
| Add-on | 21% to 30% of CWI | Fully optional enhancement or reward; may reasonably require accumulated savings. |

The teacher-configured price remains authoritative. A price outside the selected
role's reference band MUST remain valid unless another authority prohibits it; the
Helper reports the position and consequence without reclassifying the product.

The price calculation is not derived from the role:

```text
store_price_share = store_price / CWI
```

The Helper MUST show one, two, three, or teacher-selected purchase scenarios.
Multipacks remain one Store unit under existing Store semantics. Scenarios MUST
NOT predict student behavior.

The economic role carries no purchase authority. When overdue-rent Store gating
is enabled, the product's own `available_with_overdue_obligations` flag decides access, per
SPEC-STORE-001 §IV.D; DOM-STORE-001 §XII, which outranks this specification on
Store entitlement authority, makes the role configuration guidance only. Necessity is the role a teacher SHOULD select for a product they also
mark essential, and the Helper MAY report a mismatch between the two as guidance;
selecting Necessity MUST NOT grant the exemption, and selecting Convenience or
Add-on MUST NOT withhold it.

### 4.8 Economy Pricing Rebalance Review

The Economic Engine MAY present one coordinated review of teacher-configured
prices across Rent, Store products, Insurance premiums, and Fines/Fees. This is
a review and orchestration surface, not a new owner of those policies.

```text
class_id
  -> resolve latest effective policy for each priced feature
  -> calculate each feature's canonical CWI/range constraint
  -> show only out-of-range configured prices
  -> teacher selects midpoint or enters a bounded custom amount
  -> owning FEAT validates and supersedes that feature's policy/version
  -> historical facts remain bound to their original policy/version
```

Each row MUST identify its owning settings page and MUST use that domain's
canonical validator. A midpoint is a proposed value, never an implicit write;
custom values MUST remain within the owning feature's permitted range unless
the teacher explicitly uses the feature's documented bypass/configuration path.
The review MUST be idempotent, class-scoped, append-only, and atomic per
selected feature. A failure in one selected feature MUST NOT partially rewrite
another feature's history.

"Ignore CWI warning" (`bypass_cwi_warnings`) suppresses the warning, never the
calculation. When a teacher sets it on a policy, that policy's prices raise no
out-of-range warning in the economy health summary or while being edited. In this
review their rows keep the calculated range but are review-only. A rent policy's
option covers its late penalty. Insurance has no such option; its rows are always
review-only.

Job postings appear in the review as review-only rows. A payout above its
reference (§4.10.1) is reported with a link to the posting; it is never
selectable, and the review never changes a posting.

---

### 4.9 Unified CWI Helper contract

Every teacher-facing pricing or economic surface MUST answer the same questions:
what is configured, how large is it relative to current earning capacity, where it
sits relative to reference guidance, and what consequence follows from that value.
Currency is primary; CWI notation is secondary.

For every monetary value, the Helper MUST expose:

1. configured amount in classroom currency;
2. current CWI in classroom currency;
3. configured amount as a CWI share;
4. canonical reference range in currency and CWI terms;
5. position relative to the reference (`below`, `within`, or `above`);
6. the applicable surface-specific consequence.

Reference bands are advisory. Being inside a band MUST NOT be presented as proof
of affordability or appropriateness, and an out-of-band value MUST still receive
the same consequence calculation.

The only canonical consequence primitives are:

| Primitive | Required meaning |
|---|---|
| `INCOME_SHARE` | amount divided by CWI |
| `REMAINING_AFTER` | currency remaining after named recurring configured obligations |
| `PURCHASE_SCENARIO` | price multiplied by teacher-selected quantity |
| `SHOCK_IMPACT` | one-time amount against CWI and relevant remaining capacity |
| `SAVINGS_HORIZON` | price divided by an explicitly modeled contribution per contributing cycle |
| `PROTECTION_TRADEOFF` | premium liquidity cost paired with monetary payout capacity |
| `GROWTH_PROJECTION` | configured principal's compound-growth result and doubling time |

The Helper MUST label scenarios as modeled scenarios and MUST NOT predict student
behavior. Its surface mapping is normative:

| Surface | Required Helper output |
|---|---|
| Rent | `INCOME_SHARE` and `REMAINING_AFTER` |
| Store | `INCOME_SHARE` and `PURCHASE_SCENARIO` |
| Collective Goal | `INCOME_SHARE` and `SAVINGS_HORIZON` |
| Fine or fee | `INCOME_SHARE` and `SHOCK_IMPACT` |
| Monetary Insurance | `INCOME_SHARE`, `REMAINING_AFTER`, and `PROTECTION_TRADEOFF` |
| Non-monetary Insurance | `INCOME_SHARE` and affordability disclosure; no monetary benefit value |
| Savings | `INCOME_SHARE` and modeled accumulated contribution |
| Interest | `GROWTH_PROJECTION` |
| Job posting | `INCOME_SHARE` of the payout; the deposit in currency and as a share of the payout |
| Rebalance | the owning surface's identical Helper projection |

For Collective Goals, price is per participating student. The participant
threshold is a separate coordination condition and MUST NOT divide the price.
Savings-horizon results MUST be expressed as modeled contributing cycles, not a
prediction of elapsed completion time. Savings is reserved wealth, not consumption.

For monetary Insurance, the Helper MUST show both liquidity cost and protection:

```text
maximum_policy_payout = premium × payout_multiple
```

For `NON_MONETARY` Insurance, CTH MUST NOT assign a monetary value to the external
benefit. Rebalance MUST remain review-only where changing premium changes downstream
payout, and MUST route the teacher to Insurance Management.

### 4.10 Jobs

#### 4.10.1 Payout reference

```text
recommended_payout = round_to_cents(CWI × mode_reference × reference_days / 7)
```

| Economic Mode | `mode_reference` |
| --- | ---: |
| `tight` | 70% |
| `default` | 50% |
| `comfortable` | 30% |

`reference_days` is 1 for a Side Gig, 7 for a Part-Time job and 30 for a Special
Project. Thirty is an authoring normalization, not the length of a contract. Every
step before the last is exact; the result is rounded once, at the end, to the nearest
cent, with a half cent rounding up. It is an advisory upper reference, not a minimum
or a cap.

The rounded result is the only payout reference. The page displays it, a configured
payout is compared with it, and the cooldown recommendation (§4.10.2) is calculated
from it. No unrounded reference and no tolerance is used for any of these.

| CWI $300 | Side Gig | Part-Time | Special Project |
| --- | ---: | ---: | ---: |
| `tight` | $30.00 | $210.00 | $900.00 |
| `default` | $21.43 | $150.00 | $642.86 |
| `comfortable` | $12.86 | $90.00 | $385.71 |

Each posting is evaluated alone. The engine MUST NOT compute an aggregate Jobs
income potential, combine postings, simulate eligibility, or warn about the
length of the work.

#### 4.10.2 Cooldown recommendation

```text
full_reference = CWI × reference_days / 7

cooldown_cycles = 0        when payout ≤ recommended_payout
cooldown_cycles = 4        when payout > recommended_payout and payout ≥ full_reference
cooldown_cycles = ceil(4 × (payout − recommended_payout)
                         / (full_reference − recommended_payout))   otherwise
```

`recommended_payout` is the rounded reference of §4.10.1. `full_reference` is an
intermediate value and is not rounded. A payout equal to the recommended payout is
therefore always recommended zero cycles. One-time postings have none.

#### 4.10.2A Authority of the guidance

The payout and cooldown recommendations are advisory. The Economic Engine calculates
and advises, the teacher configures, and Jobs enforces the cooldown recorded in the
governing posting version (`DOM-JOB-001` §VIII), never the recommended one. A
recommendation MUST NOT impose or change a cooldown, replace the teacher's choice, or
refuse an otherwise lawful posting because its payout exceeds the reference. A teacher
may set a payout above the reference with a cooldown of zero.

#### 4.10.3 Deposit warning

A deposit of at least 50% of the payout produces an advisory warning.

#### 4.10.4 Allowance

```text
jobs_allowance = CWI × allowance_percent × period_days / 7
```

- `period_days` is the number of class-local calendar days in the allowance
  period (`DOM-JOB-001` §VII.2), counted by the temporal resolver.
- CWI and `allowance_percent` are those in force at the instant
  `DOM-JOB-001` §VII.3 names.
- The result is rounded once, at the end, to cents.
- "No limit" performs no calculation.

Unlike the other values in this section, the allowance is enforced
(`DOM-JOB-001` §VIII). Its page labels the CWI it uses as the period's CWI,
because pricing guidance uses the current one.

#### 4.10.5 Effect on CWI

Jobs payouts never change CWI. Jobs requires an established CWI before it is
enabled.

A percentage allowance is refused while the class has no established CWI. The refusal
names the missing prerequisite and directs the teacher to the Economic Engine
settings. No other income reference may stand in for CWI.

---

## 5. Interest Calculations

### 5.1 Purpose of Interest Constraints

Interest MUST remain meaningful without becoming a passive-income money printer.

The canonical constraint is not an arbitrary APY cap. It is a minimum doubling-time rule.

### 5.2 Doubling-Time Rule

The engine SHALL enforce the following minimum doubling times:

| Economic Mode | Minimum Doubling Time |
| --- | ---: |
| `tight` | 6 years |
| `default` | 4 years |
| `comfortable` | 2 years |

Interest rates and compounding settings MUST NOT allow savings to double faster than the configured mode permits.

### 5.3 Compound Growth Formula

Canonical compound growth:

```text
A = P × (1 + r/n)^(n×t)
```

Where:

- `A` is the future amount,
- `P` is the principal,
- `r` is the annual rate,
- `n` is the compounding frequency per year,
- `t` is time in years.

### 5.4 Doubling-Time Rearrangement

To calculate the maximum lawful rate for a given doubling-time target:

```text
2 = (1 + r/n)^(n×t)
```

Therefore:

```text
r = n × (2^(1/(n×t)) - 1)
```

Where:

- `t` is the minimum allowed doubling time in years,
- `n` is the compounding frequency per year.

### 5.5 Daily Accrual

For daily accrual, the engine SHALL use a daily rate derived from the annual rate.

Canonical form:

```text
daily_accrual = eligible_balance × (APR / 365)
```

Equivalent formulations MAY be used only if they are mathematically identical and deterministic.

### 5.6 Compound Frequency Persistence

The `EconomicEngine.compound_frequency` field persists the compound frequency choice per SPEC-ECON-001 § 6.1.

Supported values:

| Value | Semantics | Persistence |
| --- | --- | --- |
| `never` | Simple interest; accrued interest never participates | `compound_frequency = 'never'` |
| `daily` | Compounds daily | `compound_frequency = 'daily'` |
| `weekly` | Compounds weekly | `compound_frequency = 'weekly'` |
| `monthly` | Compounds monthly | `compound_frequency = 'monthly'` |
| `NULL` | No compounding configured (engine not initialized for interest) | `compound_frequency IS NULL` |

Implementations that consume this field MUST validate against the persisted enum constraint:

```sql
CHECK (compound_frequency IS NULL OR compound_frequency IN ('never', 'daily', 'weekly', 'monthly'))
```

---

## 6. Normalization Rules

### 6.1 Weekly Basis

All ratio comparisons in this specification SHALL normalize to a weekly comparison basis unless explicitly stated otherwise.

### 6.2 Class-Relative Comparison

All values SHALL be derived relative to `CWI`.

Absolute economy values with no class-relative basis are prohibited as canonical reference values.

---

## 7. Economic Coherence Rules

### 7.1 Relational Values

The engine MUST keep values proportional to one another.

Examples:

- rent must not be so high that routine savings become impossible,
- Store role references must remain distinct and non-overlapping,
- insurance must create a meaningful tradeoff,
- goals must require sustained effort,
- interest must reward savings without overtaking labor as the dominant money source.

### 7.2 Rebalance Consistency

If the class economy changes, affected outputs MUST be recalculated together.

The engine MUST NOT allow related values to drift independently.

### 7.3 Determinism

The same authoritative inputs MUST produce the same outputs.

Duplicated formulas, hidden overrides, and implementation-specific recalculation paths are prohibited.

---

## 8. Canonical Economic Reference Table

The following table is the canonical reference set for the Economic Engine.

| Measure | Tight | Default | Comfortable |
| --- | ---: | ---: | ---: |
| Weekly savings target | 5% CWI | 10% CWI | 15% CWI |
| Weekly rent | 30% to 40% CWI | 35% to 50% CWI | 40% to 55% CWI |
| Insurance premium | 6% to 14% CWI | 5% to 12% CWI | 4% to 10% CWI |
| Fine | 5% to 10% CWI | 5% to 12% CWI | 7% to 15% CWI |
| Collective goal | 1x to 3x CWI | 1x to 5x CWI | 1.5x to 7x CWI |
| Job payout, weekly equivalent (upper reference) | 70% CWI | 50% CWI | 30% CWI |

The `Insurance premium` row is the **premium pricing envelope only** (the economic-mode / cost axis of § 4.4), and is engine guidance rather than a hard cap. It does not define any coverage, reimbursement percentage, payout cap, or claim allowance. Those belong to the insurance-tier / coverage axis and are defined by the canonical preset tables in § 4.4.3–§ 4.4.5 with the deterministic selection rule in § 4.4.8; this table MUST NOT be read as a complete insurance economic model. For `NON_MONETARY` this band is affordability guidance only (§ 4.4.5). For `PRODUCTIVITY` the settled mechanical bounds in § 4.4.4 (remaining period payout capacity and remaining claim allowance, with the configured daily payroll limit as the submission-time hours ceiling) bound exposure independently of this row; the weekly `expected_weekly_hours` and `CWI` figures are advisory economic-coherence guidance.

System-defined fines such as rent late fees, and the teacher-issued internal fine recommendation of § 4.5.1 (`resolve_overdraft_fine`, read-only and non-persisted), shall use the above table for reference when making recommendations, where those fines are configured as a single flat amount. The progressive tier table § 4.5.1 historically described was the one exception to this flat-band reference; that persistence design is superseded (§ 4.5.1.1), and `resolve_overdraft_fine`'s surviving teacher-penalty consumer never reads it. Actual configured fine amount shall persist on `rent_settings` for rent late fees; no fine persists on `economic_engine` (§ 4.5.1.1, § 4.5.1).

Store economic-role reference:

| Economic role | Price Band |
| --- | ---: |
| Necessity | 1% to 10% CWI |
| Convenience | 11% to 20% CWI |
| Add-on | 21% to 30% CWI |

Interest reference:

| Mode | Maximum Growth Behavior |
| --- | --- |
| `tight` | money cannot double faster than 6 years |
| `default` | money cannot double faster than 4 years |
| `comfortable` | money cannot double faster than 2 years |

---

## 9. Prohibited Patterns

The engine MUST NOT:

- use arbitrary fixed prices unrelated to `CWI`,
- recompute one value without updating dependent values,
- derive Store prices from a retired Basic/Standard/Premium/Luxury tier,
- let interest exceed the doubling-time constraint,
- allow hidden or undocumented formulas to become canonical,
- duplicate these calculations in consuming code as alternate authority.
- present CWI notation without classroom-currency context;
- treat reference-band membership as proof of affordability;
- predict Store purchases, Insurance enrollment, fines, or Collective Goal saving;
- divide a Collective Goal price by its participant threshold;
- assign a monetary benefit value to `NON_MONETARY` insurance;
- treat savings as consumption or a one-time fine as recurring;
- let Rebalance mutate Insurance when premium changes monetary protection;
- introduce the deferred v2.5 dynamic-cycle, survivability-first, or replacement-Store model.

---

## 10. Relationship to Other Documents

`DOM-CLASS-001` owns the class boundary and the `economic-engine` table.

`DOM-CLASS-002` owns the class-economy posture and supported modes.

`DOM-CLASS-003` owns economics policy lineage and activation legality.

`SPEC-ECON-001` owns savings-interest runtime semantics.

`SPEC-ECON-002` owns disclosure and visibility requirements.

This document owns the technical calculations and reference values used by the Economic Engine.

---

## 11. Amendment

Revisions to this document must:

1. preserve the recovered calculation set,
2. keep the table and formulas deterministic,
3. remain consistent with the class-economy authority chain.

### Revision history

- **2.8 (2026-12-26)**, owner rulings 2026-12-26 — §4.10.1 makes the payout reference rounded to cents the only reference, and §4.10.2 calculates the cooldown from it, so a payout equal to the recommendation is recommended zero cycles. Adds §4.10.2A (the guidance is advisory; Jobs enforces the recorded cooldown). §4.10.5 refuses a percentage allowance without an established CWI. The $300 table is unchanged.

- **2.7 (2026-12-26)**, owner approval 2026-12-26 — §4.8 states one "Ignore CWI warning" rule for the health summary, the live warning and the pricing review. No formula or reference changes.
- **2.6 (2026-12-23)**, owner rulings 2026-12-23 — Adds §4.10 (Jobs payout reference, cooldown, deposit warning and allowance), its rows in §4.9 and §8, and review-only job postings in §4.8. No existing formula or reference changes.

- **2.5 (2026-11-10)** — Completes the §4.5.1.1 revision that **2.3** flagged as pending: removes the retired fee's scope/amount/recording text and the teacher-facing fee settings and warning it described, and marks §4.5.1's persistence/schedule description, §4.5.1.1A's fee-applicability sentence, and §8's overdraft-fee and progressive-fee-schedule references as historical (issue #1647). No calculation or formula changes. `flat_overdraft_fee` / `progressive_overdraft_fee` remain persisted engine columns and continue to carry forward unchanged on every engine evolution (the carry-forward is not a write of a new value); no caller — including configuration transfer's explicit-update path, which is closed too — can set either field to a new value going forward.

- **2.3 (2026-10-07)**, owner rulings 2026-10-07: no overdraft or NSF fee is assessed; a failed obligation payment leaves the obligation unpaid, accumulating, and subject to late fees (§4.5.1.1; `DOM-OBL-001` 3.3). A Store purchase requires sufficient funds and is refused before posting, with no fee, when checking and any full protection transfer do not cover it (§4.5.1.1, §4.5.1.1A; `FEAT-STOR-001` 3.2). Funding semantics for authorized charges are unchanged.

- **2.2 (2026-10-03)** — Introduces §4.5.1.1A universal full-shortfall-or-no-transfer protection for charges and deductions. Supersedes the penalty savings exclusion in 2.1 and earlier. Preserves transfer sufficient-funds rules and independent failed-agreement fees; payroll correction has zero NSF fee and creates no obligation or deferred deduction. Documentation-only authority, not runtime certification.

- **2.1 (2026-09-24)** — The premium charged each billing period is the frozen
  contractual amount of the purchased policy version and does not scale with that
  period's length (§ 4.4.2); `period_premium` denotes it, and § 4.4.8's scaled formula
  is the authoring recommendation, normalized to 30 days for `MONTHLY`. Claim allowance
  and payout formulas are unchanged.
- **2.0 (2026-09-13)** — Preserves the complete v2 Economic Engine model and adds a
  unified CWI Helper contract, finite consequence primitives, consistent surface
  mapping, explicit non-prediction semantics, Collective Goal per-student and
  contributing-cycle rules, monetary Insurance protection tradeoff, and the v2.5
  scope boundary. Replaces Store price tiers with Necessity, Convenience, and
  Add-on role references (1–10%, 11–20%, and 21–30% CWI), and recalibrates rent,
  fine, and Collective Goal reference values.

- **1.5 (2026-08-30)** — Corrects the § 4.6.1.1 fee-amount note: the **teacher sets** the
  overdraft/NSF fee amount (persisted on the engine as `flat_overdraft_fee` /
  `progressive_overdraft_fee`). The Economic Engine does not determine it — per § 4.6.1 the
  CWI helper surfaces a CWI-normed recommended *range* for reference and warns when the chosen
  amount is out of range. The prior wording ("resolved from the Economic Engine") wrongly
  implied the engine sets the amount. Applicability scope and layering unchanged.
- **1.4 (2026-08-30)** — Clarifies overdraft/NSF fee applicability. Adds § 4.6.1.1: an NSF
  fee is a fine charged only for a **failed agreement** — a transaction meant to fulfill an
  intended purchase (Store) or an existing obligation (rent, insurance) that funds cannot
  cover. It is NOT charged for transfers (lateral movement between the seat's own accounts;
  invalid on insufficient funds, no fee) or for penalties (a teacher admin adjustment is
  itself a penalty and cannot generate a fine; it posts as a direct debit and does not draw
  on savings). Records the layering: the Ledger domain posts the fee and stays domain-blind
  (`DOM-LED-001` §II), while the fine, being an immediate obligation (`DOM-OBL-001` §II.C), is
  recorded by the originating business FEAT — resolving the overdraft/NSF ownership question
  previously open in `DOM-ITR-001` §XIII.c. Codifies landed behavior; no change to fee amounts.
- **1.3 (2026-08-29)** — Scope/authority correction, not a runtime-behavior change. § 4.5.4
  previously carried PRODUCTIVITY approval- and submission-time execution semantics that the
  section's own scope boundary (§ 4.5) assigns to `FEAT-STOR-003`.

  This revision: (a) removes `remaining_weekly_CWI_capacity` from the approval-time `actual_payout`
  composition, leaving the two-term `min(gross_reimbursement, remaining_period_payout_capacity)`;
  (b) reclassifies the weekly `CWI` payout comparison and the weekly `expected_weekly_hours`
  comparison from non-overridable hard boundaries to advisory economic-coherence guidance; (c)
  identifies the configured daily payroll limit as the mechanical submission-time hours ceiling; and
  (d) updates all dependent references (hard-boundary list, preset "Mechanical bound" column,
  composition and rounding notes, and the premium-envelope note).

  The landed implementation (`FEAT-STOR-003` v1.1 and the PRODUCTIVITY claim-approval code) already
  implements this contract; runtime behavior is unchanged. Governed downstream by the INV → DOM →
  FEAT hierarchy (`INV-CORE-001`); the resulting monetary rule remains deterministic and traceable
  per `INV-CORE-000`.
