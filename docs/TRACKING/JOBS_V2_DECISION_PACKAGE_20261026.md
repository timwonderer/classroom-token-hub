# CTH v2 Jobs: decision package

Date: October 25–26, 2026 (America/Los_Angeles). Consolidated December 22, 2026.
Status: **Design approved by the owner; no implementation, migration or normative amendment authorized.**

This is an informative tracking document under SOP-DOC-000 §V–VI. It records owner rulings and
the architecture review that produced them. It is not a DOM, FEAT or SPEC and grants no
authority. When implementation is authorized, the rulings here must be written into the
governing documents listed in §8, and those documents then govern.

File and line citations were taken against `main` at `138dc0975` (2026-10-25). Re-verify every
citation before relying on it; the code has moved since.

---

## 1. Summary

- Jobs in v2 are **contract-based only**. A teacher posts a job, a student accepts a contract
  (optionally paying a deposit), submits work, and the teacher reviews it. v1's employee jobs,
  warnings, quit penalties and bans are not coming back. v1's jobs feature was ~60% built and
  removed in commit `a04b574` (December 2025).
- Architecture: **Design A, a dedicated Jobs domain** (DOM-JOB-001), chosen over an
  entitlement-based design after both were simulated against the same scenarios and reviewed
  adversarially (§7).
- Two existing-code changes must ship before or with Jobs (§9).

---

## 2. Final product rulings

Later rulings superseded earlier ones. Withdrawn ideas are listed in §2.10 and must not be
revived.

### 2.1 Postings and job types

- Developer field `job_type`, shown in the UI as **Job Type**:
  `SIDE_GIG` (daily), `PART_TIME` (weekly), `SPECIAL_PROJECT` (monthly).
- Each type can be one-time or repeating. The type fixes the repeat cadence; there is no
  separate recurrence field.
- Repeating cycles: the class-local day; the class-local **Monday–Sunday** week; the calendar
  month.
- Each cycle gets a fresh allocation of spots. Spots never replenish within a cycle, whatever
  happens to the contracts.
- All contracts accepted in a cycle share that cycle's end as their deadline. A student
  accepting later in the cycle has less time; the accept page shows the exact class-local
  deadline and a countdown.
- A student may accept a given posting at most once per cycle.
- One-time postings have a teacher-selected deadline: **date and time**, defaulting to
  **23:59 class-local** when no time is set. Deadlines are half-open: a submission at the
  deadline instant is late.
- Posting fields: title, job expectation, job type, one-time or repeating, deadline
  (one-time), spots, payout, deposit, release cutoff (X days before the deadline), per-payroll-
  period acceptance quota, cooldown, optional eligibility requirements, "Ignore CWI warning".
- Teacher configures the maximum number of contracts a student may hold at once.
- Contracts are scoped by `class_id`; there is no other scoping key.

### 2.2 System hard gates (non-negotiable)

- Advertised payout ≥ $1.00.
- Deposit is $0, or ≥ $1.00 and ≤ the advertised payout.
- A partial deposit return (release adjudication only) is ≥ $1.00 and < the deposit.
- A reduced accepted payout is ≥ $1.00 and < the advertised payout. A $1.00 contract cannot be
  reduced.
- All existing authorization, class-isolation and financial invariants remain binding.

### 2.3 Teacher-configured gates (enforced when enabled)

- **Class-wide contractual allowance** (owned by Class Configuration, stored on
  `economic_engine`):
  - The teacher must choose a percentage limit or "no limit" before creating the first posting.
  - `allowance = weekly CWI × payroll-period week-equivalent × configured %`. The percentage
    may exceed 100%.
  - Consumed by the **nominal** payout of contracts accepted in the payroll period. Reduced
    pay, rejection, release, forfeiture or completion never restore it.
  - Resets each payroll period, regardless of unresolved contracts from the previous one.
  - First configuration applies immediately; later changes take effect at the next payroll
    boundary.
  - A posting whose payout exceeds the allowance may still be published, with a warning that
    students cannot currently accept it. Allowance changes never retire, hide or rewrite
    postings.
- **Per-posting acceptance quota** per payroll period (distinct from spots and from the
  once-per-cycle rule). Never restored by outcomes.
- **Per-posting cooldown**, measured in the posting's own cycles and anchored to the
  acceptance cycle (not review or settlement). One-time postings have none. Example: weekly,
  two-cycle cooldown — accept week 1, ineligible weeks 2–3, eligible week 4.
- **Optional eligibility** (collapsed section in the posting form, following the Rent
  Settings accordion pattern): fewer than X rejected contracts, and/or fewer than Y qualifying
  releases, counted in the student's Jobs history in the same class during the **payroll period
  in which the contract was accepted**.
  - A qualifying release is a **student-requested** release that reaches a **teacher-adjudicated
    terminal outcome** (full, partial or zero refund). Withdrawn requests, automatic releases
    caused by teacher inaction, and teacher-initiated releases do not count.
  - A teacher's late decision never imposes a restriction in a later payroll period.
  - No reputation score. History is never rewritten; only the evaluation window moves.

### 2.4 Acceptance

A contract is accepted only when all gates pass, rechecked authoritatively at acceptance:
posting available; spots remain in the current cycle; not already accepted this cycle; quota;
cooldown; allowance; eligibility; deposit affordable (insufficient funds refused before any
write); seat claimed; existing invariants. The page names the gate that blocks acceptance.

After the release cutoff, a student **may still accept** if the completion deadline has not
passed, but only after an explicit acknowledgment for that acceptance: no release is possible,
the deadline is unchanged, and the deposit is at risk. The backend enforces release eligibility
from the authoritative cutoff independently of the UI.

### 2.5 Lifecycle

| From | Action | Result | Money |
|---|---|---|---|
| ACTIVE | Student submits (markdown text box, like delayed-use items) | SUBMITTED | — |
| SUBMITTED | Teacher accepts in full | COMPLETED | Full payout + full deposit return |
| SUBMITTED | Teacher accepts reduced (written justification) | COMPLETED | Reduced payout + full deposit return |
| SUBMITTED | Teacher rejects (written explanation) | REJECTED | No payout; deposit forfeited |
| SUBMITTED | Teacher returns for revision (explanation; before the deadline only) | REVISION_REQUIRED | Deposit protected |
| REVISION_REQUIRED | Student resubmits | SUBMITTED | — |
| REVISION_REQUIRED | Deadline passes without resubmission | Closed (not a default) | Full deposit return; no payout |
| ACTIVE | Student requests release (before the cutoff; never for Side Gigs; never from REVISION_REQUIRED) | RELEASE_REQUESTED | — |
| RELEASE_REQUESTED | Student withdraws (the only student action while pending) | ACTIVE, same deadline | — |
| RELEASE_REQUESTED | Teacher adjudicates before the deadline: full / partial / forfeit (any withholding needs an explanation) | RELEASED | Full, partial or zero deposit return |
| RELEASE_REQUESTED | Deadline passes unresolved | Auto-released | Full deposit return; teacher can no longer adjudicate |
| ACTIVE | Deadline passes, no valid submission, no pending release | DEFAULTED | Deposit forfeited; no second debit |
| Any non-terminal | Teacher-initiated release | RELEASED | Always full deposit return |
| DEFAULTED or REJECTED | Teacher refunds the deposit | — | Full deposit return |

Rules:

- A timely submission protects the student from default while awaiting review. A submission
  may wait for review indefinitely; the deposit stays held until review.
- After the deadline, the only teacher review outcomes are accept, reject or release.
- A release request is valid if submitted before the cutoff, even if the teacher opens it
  later.
- Outcomes are fixed by the authoritative deadline regardless of processing delay. A teacher's
  failure to respond never financially penalizes the student.
- **Any refund through the Ledger is always the full deposit.** A partial return exists only
  through a student release adjudicated within the release window.
- **Unclaimed seats:** Jobs state freezes; no money moves; contracts are hidden from teacher
  lists (DOM-IDEN-002 §VIII). Deadlines are unchanged — a missed deadline stays missed.
  Everything unresolved settles after re-claim.

### 2.6 Editing and retiring postings

- Repeating postings: edits govern from the next cycle.
- One-time postings: edits apply immediately, like Store items.
- Every contract references the exact posting version (`policy_uuid`) it was accepted under and
  keeps those terms.
- Posting "deletion" follows append-only policy evolution: the posting is **retired**, and a
  row still referenced by a contract is never physically deleted (DOM-POL-001 §IX; same as
  insurance). Two options when retiring with outstanding contracts:
  - **Release existing contracts:** stop new acceptances, release every outstanding contract
    with a full deposit return, no payout.
  - **Drain:** stop new acceptances; existing contracts run to completion under their terms.

### 2.7 Money and analytics

- Deposit debit: spending (a student-originated debit).
- Payout credit: **Jobs income**, a new income category separate from payroll, teacher/admin
  credits and interest.
- Deposit return: refund, not income.
- Forfeiture: no second debit.
- Jobs payouts never change CWI, never alter payroll history, are not insurance reimbursements
  and never fund Collective Goals automatically.

### 2.8 Economic Engine guidance (advisory only)

- Reference by economic mode: Tight **70%**, Default **50%**, Comfortable **30%** of CWI.
- `recommended_payout = CWI × mode_reference × reference_days ÷ 7`, reference days
  1 / 7 / 30 (Side Gig / Part-Time / Special Project). The 30 is an authoring normalization for
  one-time and repeating Special Projects, not the contract's duration. **Round once, at the
  end, to cents.** It is an advisory upper reference, not a minimum or a cap.

  | Mode (CWI $300) | Side Gig | Part-Time | Special Project |
  |---|---:|---:|---:|
  | Tight | $30.00 | $210.00 | $900.00 |
  | Default | $21.43 | $150.00 | $642.86 |
  | Comfortable | $12.86 | $90.00 | $385.71 |

- Each posting is evaluated **independently**. No aggregate Jobs potential, no combinations, no
  simulated eligibility.
- No duration-based warning: the teacher decides what work is worth. The job type is never
  reclassified from payout or duration.
- Cooldown recommendation: `p = weekly_equivalent_payout ÷ CWI`
  (`weekly_equivalent = payout × 7 ÷ reference_days`), `r = mode_reference`.
  0 cycles if `p ≤ r`, otherwise `min(4, ceil(4 × (min(p, 1) − r) ÷ (1 − r)))`.
  Advisory; the teacher may choose any cooldown, including zero.
- A deposit ≥ 50% of the payout triggers an advisory warning. Side Gigs show clear warnings
  about short deadlines and deposit risk.
- Jobs requires an established CWI before enablement.
- Jobs participates in the existing Economy Pricing Rebalance Review as **review-only**; it
  never modifies postings.

### 2.9 CWI opt-out ("Ignore CWI warning")

- One rule for **every** feature (rent, Store, insurance, Jobs): an opted-out row produces no
  health-summary alarm and no rebalance finding. Store's `is_long_term_goal` follows the same
  rule.
- **Suppress the warning, not the calculation.** The item's own CWI Helper (SPEC-ECON-003 §4.9)
  still shows its CWI share, reference value, position and consequence.
- Implemented once as a common Economic Engine rule used by both the health summary and the
  rebalance review. No Jobs-specific warning subsystem.
- Opting out changes no contract term, hard gate, eligibility rule, allowance or Ledger effect.

### 2.10 Withdrawn — do not revive

Friday-ending weeks; rolling deadlines (`accepted_at + N days`) for repeating postings;
automatic spot replenishment; blocking acceptance solely because the release window closed; a
separate recurrence field; aggregate `maximum_weekly_jobs_potential` and a class-wide Jobs
income ratio; fixed per-tier percentage bands; allowance changes taking effect immediately;
copying posting terms onto contracts; physical posting deletion after drain; partial refunds
outside release adjudication; a review deadline for submitted work.

---

## 3. Architecture: Design A (dedicated Jobs domain)

Jobs owns the contract lifecycle. Policies, Ledger and the other domains keep their existing
authority. Cross-domain coordination happens only in FEATs (INV-ARC-021 §V).

### 3.1 Tables

| Table | Owner | Holds |
|---|---|---|
| `job_postings` | Policies | Immutable posting versions (`policy_uuid`) with a family id; availability (IN_USE / HIDDEN / RETIRED). **No `supersedes` pointer** — DOM-POL-001 prohibits version pointers next to `policy_uuid`. |
| `job_contracts` | Jobs | One row per acceptance: `class_id`, `seat_id`, posting family id, the exact `policy_uuid` (plain reference, not a foreign key — INV-ARC-021 §V.7), `deadline_at` (also the once-per-cycle key), `accepted_at`, `correlation_id`. `UNIQUE(class_id, seat_id, family, deadline_at)`. |
| `job_contract_events` | Jobs | Append-only actions: submit, return, reject, accept full / reduced, release request / withdraw, adjudication, teacher release, teacher refund, auto-release, revision lapsed. Each holds amount, encrypted explanation or submission text, actor, effective and recorded instants. |

- **No status column.** Status is derived from events. A partial unique index allows one
  terminal event per contract (precedent: `ix_entitlement_events_one_terminal_per_lineage`).
  DEFAULTED moves no money and has no row; it is derived from the deadline.
- **Existing storage:** allowance = two columns on `economic_engine`; capability = a
  `class_features` row (`jobs` added to its CHECK).
- **Derived, never stored:** cycles (resolver day / week / month boundaries), payroll periods
  (`pay_period_containing`), spots left, quotas, cooldowns, allowance used, eligibility counts,
  all guidance and warnings.

### 3.2 Commands

- **FEAT-JOB-001** (new): acceptance, every contract transition, and the deadline settlement
  sweep.
- **FEAT-POL-001** (amended): posting authoring through the existing policy path.
- **FEAT-CLASS-005** (amended): allowance configuration, after the §9.1 fix.
- **FEAT-LED-002** (amended): teacher void / reverse refuses Jobs rows.

### 3.3 Money

- New Ledger types: `job_deposit` (debit, SELF) and `job_payout` (credit).
- Every deposit return — full or partial — is a `refund` credit linked to the deposit through
  `original_transaction_id`, with `compensation_subtype` set. At most one return per deposit.
  Nothing in Jobs uses REVERSAL or VOID.
- A $0 deposit writes no Ledger row.

### 3.4 Concurrency, idempotency, deadlines

- Acceptance locks the **seat row, then the ClassEconomy row, before evaluating any gate** (the
  FEAT-STOR-001 pattern; INV-LED-015). Every Ledger write already takes the same ClassEconomy
  lock, so spots, quotas and allowance serialize without a new lock. A $0-deposit acceptance
  takes both locks explicitly. Later transitions lock seat → ClassEconomy → contract row.
- Deterministic idempotency keys per contract transition. The terminal-event index plus the
  one-return-per-deposit rule prevent double settlement between a teacher action and the sweep.
- The outcome is fixed at the deadline. Money for an automatic release or a lapsed revision
  posts through a scheduled sweep or the first command that touches the contract, whichever
  comes first. The sweep skips seats with no `user_id` and settles them after re-claim. The
  Ledger cannot backdate `effective_at`, so the Jobs event records the deadline as its
  effective instant.
- GET handlers derive state and never write (INV-ARC-007).

---

## 4. Normative conflicts and smallest amendments

| # | Document | Conflict | Smallest amendment |
|---|---|---|---|
| K1 | DOM-LED-001 INV-LED-017 | Closed type list has no Jobs deposit or payout type; `refund` is listed but undefined and unwritten | Add `job_deposit`, `job_payout`; define `refund` as a credit linked to an original debit, cumulative ≤ original, one per Jobs deposit; migrate the CHECK |
| K2 | SPEC-ITR-001 §10.2 | Six closed income categories; no Jobs income | Add Jobs income backed by a Jobs record sharing `correlation_id` (INV-ITR-016); update §10.3, §14.3, version |
| K3 | INV-ARC-018 §VII.2 | Required free text may contain PII | Register the Jobs explanation and submission columns as governed, encrypted |
| K4 | INV-ARC-015 §VIII.2 | "Temporal processes MUST NOT span multiple class days" | Clarify §VIII.2 governs sessions, not deadline-bounded obligations |
| K5 | DOM-CLASS-002 §V; DOM-CLASS-003 §V, §VII | Allowance not a named class economy fact; no next-payroll boundary for `economic_engine` fields | Name the allowance; add a field-level boundary (next payroll date, first setting immediate) |
| K6 | FEAT-CLASS-005 | Latent future-dating defects (§9.1) | Rebase later pending rows; key replay on idempotency key and values |
| K7 | SPEC-ECON-003 §2, §4.8, §4.9, §8, §9; FEAT-ECON-001 | Jobs absent from scope, rebalance, Helper surface mapping, reference table | New §4.10 Jobs reference; §4.8 review-only + common opt-out rule; §4.9 surface row; §8 row; §9 prohibitions |
| K8 | DOM-CLASS-001; `class_features` CHECK | `jobs` not an allowed feature | Add the capability and CHECK value; write the CWI-dependent capability list into the document |
| K9 | DOM-OPS-002 §5.4 | Protected tables must be registered | Register `job_contract_events` |

Plus: DOM-POL-001 / 001A (job-posting family), SPEC-OPS-001 (one sentence: Jobs refunds are
not Store refunds), DOM-CORE-002 / DOM-CORE-001 / MAP-CORE-001 / SOP-DOC-001 (registration),
REF-TERM-001 / 002 (`job_type`, contract terms; "job" collides with background jobs and
`job_events`; users see "pay period", not "period"), and new **DOM-JOB-001** and
**FEAT-JOB-001**.

Not conflicts (verified): SPEC-OPS-001's exact-amount refund rules are Store-scoped; unclaimed
seats already freeze under DOM-IDEN-002 §VIII; the Monday–Sunday week is the resolver's own
primitive (SPEC-TIME-001).

---

## 5. Integration requirements

- **Insurance eligibility:** add `job_deposit` and `job_payout` to
  `DISALLOWED_TRANSACTION_TYPES` (`app/services/insurance_eligibility_contract.py`), and set
  `compensation_subtype` on Jobs refunds so a returned deposit is recognised as compensated.
  Owner ruling: an expected update because insurance predates Jobs, not a defect.
- **Teacher void / reverse:** FEAT-LED-002 (`app/feats/transaction_void_feat.py`) must refuse
  Jobs rows, and the banking page must hide the Reverse button on them. Otherwise a teacher
  could pay a returned deposit twice.

---

## 6. Acceptance-test requirements

- **Concurrency:** last-spot race (one winner); duplicate accept (one contract); one student
  accepting two postings at once (allowance and quota hold); $0-deposit races; acceptance vs
  retirement; teacher action vs sweep at the deadline (one outcome, one return).
- **Deadlines:** Monday–Sunday weeks across DST; month boundaries; one-time 23:59 default;
  half-open deadline; post-cutoff acceptance refused without acknowledgment and accepted with
  it; cutoff passing between page load and accept; release request timestamp rule; auto-release
  after a late sweep; revision lapse refund; default writes no Ledger row; no return after the
  deadline; Side Gigs never offer release.
- **Unclaimed seats:** no money moves while unclaimed; a missed deadline stays defaulted;
  pending outcomes settle after re-claim; contracts hidden from teacher lists.
- **Idempotency:** replayed accept / review / sweep change nothing; at most one payout and one
  return per contract.
- **Financial correctness:** every hard-gate boundary ($0.99 / $1.00; deposit = payout; partial
  = deposit refused; reduced = payout refused); insufficient funds refused before any write; net
  per contract = −deposit + return + payout; analytics categories; insurance cannot pay on a
  Jobs deposit.
- **Economic Engine:** the $300 table reproduces exactly (rounding the daily figure first gives
  $642.90 — wrong); cooldown at `p = r`, `p = 1`, `p > 1`, and just above `r`, in exact decimal;
  the 50% deposit warning fires at exactly 50%; the opt-out suppresses alarms and rebalance
  findings but not the Helper and changes no gate.
- **Allowance:** first setting immediate; later changes at the next payroll date; pending
  visible; second save for the same boundary supersedes; an immediate mode change after a
  pending allowance save is not reverted.
- **Eligibility, retirement, isolation:** counting rules in §2.3; release-all and drain;
  history survives; every read tested against a second class; every structural guard ships
  with a mutation proof (SOP-TEST-003 §IX.A).

---

## 7. Design B (entitlement-based) — rejected, with reasons

The hypothesis was that accepting a contract is acquiring a conditional entitlement through a
deposit, using `entitlement_events` and `pending_actions`. Simulated against the same 21
scenarios and reviewed adversarially:

- Entitlements can lawfully record only acceptance and one terminal outcome. Submission
  history, revisions, release-request history and teacher explanations cannot live there:
  `pending_actions` is transient, "never authoritative durable state", and deleted on resolution
  (DOM-STORE-001 §VII.B). `event_type` has no in-between state for revision.
- Store already hit this limit: DOM-STORE-001 v5.1 moved insurance claims out of
  `pending_actions` and entitlement events into `insurance_claims`.
- `product_id` must reference a Policy-owned product, and `store_products` cannot hold a
  posting; `acquisition_type` PURCHASE misclassifies a $0 deposit and skews analytics.
- Store does not own the business outcome of exercising an entitlement, so payout authority
  needs a Jobs domain anyway.
- Adversarial blockers: no guard on the existing teacher void path (double refund);
  duplicate-command keys don't span the three commands returning deposits; Jobs rules computed
  from Store tables (INV-ARC-021 §V.4); inconsistent lock order (deadlock risk).
- Net: the lawful Design B is Design A's tables plus redundant entitlement rows, with Store
  regression risk (generic readers and the redemption queue don't filter Jobs rows).

---

## 8. Documents to write when implementation is authorized

New: DOM-JOB-001, FEAT-JOB-001. Amended: DOM-LED-001, SPEC-OPS-001, SPEC-ITR-001,
INV-ARC-018, INV-ARC-015, DOM-CLASS-001, DOM-CLASS-002, DOM-CLASS-003, FEAT-CLASS-005,
SPEC-ECON-003, FEAT-ECON-001, DOM-POL-001, DOM-POL-001A, FEAT-POL-001, FEAT-LED-002,
DOM-OPS-002, DOM-CORE-001, DOM-CORE-002, MAP-CORE-001, SOP-DOC-001, REF-TERM-001,
REF-TERM-002. User guides: teacher Jobs setup and postings; student contracts.

---

## 9. Work order

1. **FEAT-CLASS-005 future-dating fix** (prerequisite for the allowance). Defects in
   `app/feats/class_configuration/feat_class_005_economic_engine_evolution.py`, latent because
   no caller passes a future `effective_at` today:
   - a new version copies fields from the version in force at its own `effective_at` and never
     rebases later pending rows, so a pending row undoes immediate changes saved after it;
   - replay is keyed only on `class_features` rows, so a second save for the same boundary is
     silently dropped (contradicts DOM-CLASS-003 §VIII);
   - an allowance-only update hits the empty-feature-list path.

   Approved fix: append rebased successor rows for later pending versions.
2. **Common CWI opt-out rule** (§2.9): one Economic Engine predicate for the health summary
   and the rebalance preview, covering `bypass_cwi_warnings` and `is_long_term_goal`; one
   sentence each in SPEC-ECON-003 §4.8 and FEAT-ECON-001 Step 1.
3. **Jobs (Design A):** the documents in §8, three tables, the integration requirements in §5,
   the tests in §6.

---

## 10. Pre-existing findings outside Jobs (unverified unless stated)

- `reverse_transaction` records collective-goal refunds with `mechanism = SELF` instead of
  `SYSTEM`, conflicting with INV-LED-016.
- FEAT-STOR-001 never enforces `inventory_total`; `stock_remaining` is display-only.
- Delayed-use redemption stores student and teacher free text in JSON payloads (an
  INV-ARC-018 §VII.2 gap).
- Insurance renewal showed no claimed-seat filter and may charge premiums to unclaimed seats
  (DOM-IDEN-002 §VIII.1). Not confirmed.
- Documentation drift: DOM-CLASS-001 describes `class_features` as one row per feature while
  the code keeps a timeline; FEAT-CLASS-004 and FEAT-CLASS-005 both write `class_features`;
  Store's CWI flags are absent from DOM-POL-001A; `income_origin.py` classifies on `feat_code`
  contrary to SPEC-ITR-001 v1.4.
