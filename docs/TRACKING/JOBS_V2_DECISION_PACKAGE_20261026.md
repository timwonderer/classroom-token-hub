# CTH v2 Jobs: decision package

Date: October 25–26, 2026 (America/Los_Angeles). Consolidated December 22, 2026.
Reconciled with `main` at `228dfb0e5` on December 22, 2026 (§11), rechecked at `45c241af1` on
December 23 after local WebAuthn merged; build plan in §12.
Status: **Design approved by the owner; no implementation, migration or normative amendment authorized.
The passkey gate is met: #2013 merged on December 23.**

This is an informative tracking document under SOP-DOC-000 §V–VI. It records owner rulings and
the architecture review that produced them. It is not a DOM, FEAT or SPEC and grants no
authority. When implementation is authorized, the rulings here must be written into the
governing documents listed in §8, and those documents then govern.

§1–§10 were written against `main` at `138dc0975` (2026-10-25). §11 records what changed by
`228dfb0e5` (2026-12-22) and overrides any earlier citation it corrects. Re-verify citations
again before implementation; prefer function names to line numbers in large files.

---

## 1. Summary

- Jobs in v2 are **contract-based only**. A teacher posts a job, a student accepts a contract
  (optionally paying a deposit), submits work, and the teacher reviews it. v1's employee jobs,
  warnings, quit penalties and bans are not coming back. v1's jobs feature was ~60% built and
  removed in commit `a04b574` (December 2025).
- Architecture: **Design A, a dedicated Jobs domain** (DOM-JOB-001), chosen over an
  entitlement-based design after both were simulated against the same scenarios and reviewed
  adversarially (§7).
- The build plan and the justified document amendments are in §12.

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

> **Superseded in part by §12 (December 23, 2026).** Kept as the review record.

| # | Document | Conflict | Smallest amendment |
|---|---|---|---|
| K1 | DOM-LED-001 INV-LED-017 | Closed type list has no Jobs deposit or payout type; `refund` is listed but undefined and unwritten | Add `job_deposit`, `job_payout`; define `refund` as a credit linked to an original debit, cumulative ≤ original, one per Jobs deposit; migrate the CHECK |
| K2 | SPEC-ITR-001 §10.2 | Six closed income categories; no Jobs income | Add Jobs income backed by a Jobs record sharing `correlation_id` (INV-ITR-016); update §10.3, §14.3, version |
| K3 | INV-ARC-018 §VII.2 | Required free text may contain PII | None. Resolved by §13 D1: encrypted by default, not PII |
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

> **Superseded in part by §12 (December 23, 2026).** Kept as the review record.

New: DOM-JOB-001, FEAT-JOB-001. Amended: DOM-LED-001, SPEC-OPS-001, SPEC-ITR-001,
INV-ARC-015, DOM-CLASS-001, DOM-CLASS-002, DOM-CLASS-003, FEAT-CLASS-005,
SPEC-ECON-003, FEAT-ECON-001, DOM-POL-001, DOM-POL-001A, FEAT-POL-001, FEAT-LED-002,
DOM-OPS-002, DOM-CORE-001, DOM-CORE-002, MAP-CORE-001, SOP-DOC-001, REF-TERM-001,
REF-TERM-002. User guides: teacher Jobs setup and postings; student contracts.

---

## 9. Work order

> **Superseded in part by §12 (December 23, 2026).** Kept as the review record.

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

---

## 11. Reconciliation with `main` (December 22, 2026)

`main` moved 760 commits between `138dc0975` and `228dfb0e5`. Nothing on `main` mentions Jobs. The
design in §2–§3 still holds. The corrections and new facts below override §1–§10 where they
differ.

### 11.1 Corrections to earlier sections

| Item | Status on `228dfb0e5` | Correction |
|---|---|---|
| K1 Ledger types | Still true. INV-LED-017 is v2.19 (`bug_reward` removed, `penalty` added by FEAT-LED-006). `refund` still has no writer. The only one-per-original index is `uq_ledger_exact_reversal_origin … WHERE type='REVERSAL'`. | Jobs needs its **own** partial unique index for one `refund` per deposit. An existing `refund` does not block a later REVERSAL of the same deposit, so the void guard in §5 is mandatory. Widen the type CHECK the way `a0faf8b2a35d_add_penalty_to_ledger_type_vocabulary.py` does (re-create NOT VALID, skip if applied, guarded downgrade). |
| K2 | Still true; SPEC-ITR-001 is now v1.7 with six categories in §10.2. | Cite v1.7. |
| K3 PII in free text | **Resolved by owner ruling 2026-12-23** (§13 D1). INV-ARC-018 v1.7 now notes that the policy "SHALL NOT govern what the user MAY enter into a persistent free-text field". | Jobs free-text columns are **encrypted at rest by default**, but encryption does not classify them as PII. No INV-ARC-018 amendment; DOM-JOB-001 states the rule. |
| K4, K5, K7, K8, K9 | Still true. SPEC-ECON-003 is v2.5; DOM-CLASS-003 v2.7 added a next-boundary rule for imported payroll settings only; DOM-OPS-002 v1.16. | Ledger v3 signs 19 fields; `original_transaction_id` and `compensation_subtype` are not among them, so the deposit↔return link is not audit-protected. Note it in the DOM-JOB-001 audit section. |
| K6 / §9.1 | Still true, **moved**. The FEAT file is now a wrapper; the logic is in `app/services/economic_configuration_commands.py` (`_CARRY_FORWARD_FIELDS`, replay check, empty `feature_list` refusal). | Fix it there. Configuration portability (`app/feats/configuration_portability.py`, import path) is a **new immediate writer** of `economic_engine`: a pending allowance row would undo an import, and an import into a class with no enabled features fails on the empty list. Both belong in the fix and its tests. |
| §3.4 locks | `allocate_creation_posting_sequence` (`app/services/ledger_posting_service.py`) locks **seat then ClassEconomy** on every Ledger write. | Restate as "every Ledger write locks seat then ClassEconomy". |
| §5 void guard | Still true. FEAT-LED-002 refuses only reversal records and obligation-related rows. | The Reverse button is hidden through `_STUDENT_DETAIL_UNREVERSIBLE_TYPES` in `app/routes/admin.py`; Jobs types go there too. `tests/test_insurance_claim_obligation_provenance.py` asserts only `purchase` is insurable across the whole vocabulary, so adding Jobs types forces the insurance deny-list update. |
| §9.2 opt-out | Still needed. `_is_bypassed_economy_warning` is still in `app/routes/admin.py` (health summary only); `app/utils/economy_rebalance.py` ignores both flags; `is_long_term_goal` is honoured only in `app/utils/economy_balance.py`. | Fix the path (`app/utils/`, not `app/services/`). |
| §3.1 version pointer | DOM-POL-001 still prohibits one, but DOM-POL-001A gives insurance `supersedes_policy_uuid` because holders move to the successor. | Jobs needs no pointer: contracts never move to a successor version. State this in DOM-JOB-001. |
| §10 findings | All still present: collective-goal refund mechanism copied as SELF; `inventory_total` unenforced; delayed-use free text in JSON (possibly lawful under the K3 note); insurance renewal has no claimed-seat filter. | Unchanged. |

### 11.2 New facts that shape implementation

1. **Migration lineage restarted.** The supported lineage begins at the launch baseline
   `d7a3e9b1c5f2` (SOP-DB-001 §V.C); pre-launch revisions are archived. Current head is
   `fa23d9ce07a1` (local WebAuthn). Forward-only revisions are listed in `migrations/forward_only_register.txt`.
   Each PR carries one SOP-DB-003 classification; table creation is EXPAND.
2. **The passkey migration has landed.** #2013 added forward-only `fa23d9ce07a1`. Jobs
   migrations chain after whatever head exists when they merge, and ship in a different release.
3. **Scheduled work** is still in-process APScheduler under a PostgreSQL advisory-lock owner,
   declared as `ScheduledJobSpec` entries in `SCHEDULED_JOB_SPECS` (`app/scheduled_tasks.py`).
   Hourly jobs must use distinct minutes (`tests/test_scheduled_job_stagger.py`). Free minutes:
   21, 27, 33, 39, 45, 51, 57. Ledger settlement runs at :42. The staging scheduler harness lists
   jobs in `infra/staging/service-account/scheduler_validation.py`.
4. **Whole-roster lock rule.** FEAT-LED-003 v1.0 §2: a FEAT that batches a roster locks every
   seat in ascending order before any class-scoped work. FK inserts take an implicit
   `FOR KEY SHARE` on the class row. Insurance renewal now locks `{target, teacher seat}`
   ascending. This binds the Jobs sweep and every teacher-actor transition.
5. **Configuration portability** (FEAT-CLASS-009/010/011, SPEC-CLASS-001) exports a closed
   field schema (`app/services/configuration_fields.py`). Owner ruling 2026-12-23 (§13 D2):
   postings and the allowance are portable, and once imported they are evaluated against the
   destination's CWI.
6. **Actor seats** must resolve in the class at flush; Jobs Ledger writes need a valid
   `actor_seat_id`.
7. **Reconciliation units not landed.** U1 (#1499, money through FEAT-LED-000), U3 (#1498,
   one Policies read/write surface), U4 (#1497, one CWI derivation with as-of), U7 (#1505), U9
   (#1506) and U13 (#1496) are all open. CWI is still derived by
   `EconomyBalanceChecker.calculate_cwi` and `resolve_base(class_id)` without as-of.
8. **Lock-order issues on the claim path.** #1837 (unclaim re-locks seats after ClassEconomy)
   and #1836 (destruction locks class before seats) sit in the code Jobs relies on for
   "settle after re-claim" and seat-scoped cascades.
9. **Releases.** v2.8.1 (#2006) is docs-only; the passkey release is planned as v2.9.0. CI runs
   PostgreSQL 16; production runs 14 (#1773). Python 3.10 → 3.13/3.14 is #1774.

---

## 12. Build plan (December 23, 2026; proposed, not yet approved)

This section replaces the earlier plan and overrides §4, §8 and §9 where they differ. Each proposed
amendment was re-tested against the text it would amend. An amendment stays only if the current
text would make the approved behavior unlawful, or if the document itself requires the entry.

### 12.1 Two rules that remove work

**One rule for "applies from the next period".** The terms of a period are the ones in force when
the period started; the first terms ever recorded apply at once.

- **Allowance.** Save the Economic Engine row with immediate effect, as every engine change is
  saved today. Jobs reads it as of `max(start of the current pay period, first time an allowance
  was set)`. A mid-period change therefore reaches students at the next pay period. No row is dated
  in the future, so the FEAT-CLASS-005 defects (§9.1) stay unreachable and stop being a
  prerequisite. The same instant prices CWI, so the budget cannot move during a period.
- **Repeating postings.** The version governing a cycle is the latest one recorded at or before the
  cycle started, otherwise the first version. No effective-date column is needed.
- Lawful basis: ECON-CONST-004 gives the operational domain authority over its own boundary, and
  rent already binds its policy when a period is issued (DOM-CLASS-003 §VII). Pages show the saved
  change with the date it reaches students (ECON-CONST-003, §X).

**The cycle is the acceptance key.** §3.1 keyed "once per cycle" on `deadline_at`. That is wrong for
one-time postings: editing the deadline would let the same student accept twice and would reopen the
spots. Use `cycle_start` instead: the class-local start date of the cycle, or for a one-time posting
the date its first version was created. The key is `UNIQUE(seat_id, posting_family_id, cycle_start)`.

### 12.2 Amendments

**No invariant (`INV-*`) document is amended.**

Needed, with the reason each cannot be avoided:

| Document | Change | Why it is required |
|---|---|---|
| DOM-JOB-001 (new) | Owns `job_contracts` and `job_contract_events`; lifecycle, period rule, encryption rule | DOM-CORE-000 §IV.3: every table has exactly one owning domain, which defines its fields. No existing domain covers contracts: DOM-PROD-001 owns timed work and payroll, DOM-STORE-001 owns entitlements (§7) |
| FEAT-JOB-001 (new) | Contract commands, locks, idempotency, settlement sweep | FEAT-CORE-000: all mutation runs in a FEAT; none covers these |
| DOM-LED-001 INV-LED-017 | Add `job_deposit`, `job_payout`; state that a Jobs `refund` links to its deposit, never exceeds it, and occurs once | The text says a type not in its table is unlawful and must be added by amendment. `refund` is listed but has no rule, and the uniqueness index sits on a Ledger table |
| DOM-POL-001A | Schema of the `job_postings` family | Policies owns the table and this is its schema appendix |
| DOM-CLASS-002 §V | Name the Jobs allowance as a class economy fact | DOM-CLASS-001 §VI: `economic_engine` stores only the facts DOM-CLASS-002 identifies |
| SPEC-ECON-003 | New §4.10 (payout reference, cooldown, deposit warning); one row each in §4.9 and §8; in §4.8, Jobs is review-only and opted-out rows are left out of the review | §9 forbids undocumented formulas; §4.8 currently lists every out-of-range price, which contradicts the opt-out ruling |
| SPEC-ITR-001 | §10.2: Jobs income category, identified by type `job_payout`. §13.3.c: exclude it from teacher-support inflows | The six categories are closed. Payouts are teacher decisions (`mechanism = TEACHER`), so §13.3.c would count earned pay as teacher support. *Not found in the earlier review* |
| FEAT-LED-002 | One sentence: Jobs rows are refused | It currently permits exact reversal of an uncompensated debit, so a teacher could return a deposit outside the contract |
| SPEC-CLASS-001 §VI | Add postings and the allowance to the inventory; the opt-out is not exported | The inventory is closed and unknown fields are rejected |
| DOM-CORE-001, DOM-CORE-002, SOP-DOC-001 | Registration entries | DOM-CORE-002 §III: unlisted tables are non-compliant. The other two are required indexes |
| REF-TERM-001 | Separate a classroom job from a scheduled background job | It is normative vocabulary and already defines "Job Events" as scheduler history |

Dropped from the earlier list, because the current text already allows the design:

| Document | Why no amendment is justified |
|---|---|
| INV-ARC-015 (K4) | §V itself lists obligation due dates and store expiry as class-level evaluations, and both span days. §VIII.2 bounds active processes; nothing runs or accrues while a contract is open. DOM-JOB-001 states that a contract is a deadline-bounded fact |
| DOM-CLASS-003, FEAT-CLASS-005 (K5, K6) | Removed by the period rule in §12.1 |
| DOM-CLASS-001 (K8) | It lists no feature names. The CHECK value and the CWI-dependent set are code |
| DOM-POL-001, FEAT-POL-001 | Both cover "any other teacher-defined policy family", freezing by reference, retirement, and `IN_USE` limited by cycle rules |
| SPEC-OPS-001 | Its refund rules concern reversal of purchases. DOM-LED-001 outranks it and defines the Jobs `refund` |
| DOM-OPS-002 §5.4 (K9) | Money is protected through `ledger_transaction`. Comparable lifecycle tables (`insurance_claims`, `entitlement_events`) are not registered. Consequence: tampering with a submission or explanation in the database would not be detected by the audit chain, as for insurance claims today |
| FEAT-ECON-001 | Already refuses a change type with no owning command, which is what review-only means |
| FEAT-LED-003, FEAT-CLASS-009/010 | Already bind the sweep and the import without naming Jobs |
| MAP-CORE-001, REF-TERM-002 | Informative. User-facing terms are added with the user guides |

### 12.3 What is reused

| Need | Existing piece |
|---|---|
| Posting versions, retire, freeze by reference | The `store_products` / `insurance_policies` row shape and FEAT-POL-001 |
| Cycles and deadlines | Resolver day/week boundaries and `anchored_recurrence_boundary` for months |
| Pay periods | `pay_period_containing` |
| CWI | `resolve_base`, gaining the `as_of` argument U4 (#1497) already specifies |
| Deposit debit | The FEAT-LED-000 plan → resolve → apply path, including overdraft protection |
| Payout and refund credits | The same path, extended to accept a credit; `create_reserved_effects` already posts several effects atomically |
| Deadline sweep | The collective-goal expiry job: hourly, scoped per class, narrow command |
| Encrypted text, markdown | `PIIEncryptedType`, `render_markdown` |

New code is limited to three tables, one FEAT module, one Jobs service with its view builder, the
pages, and one scheduled job. No new dependency, and no settings table, status column or second CWI
calculation.

### 12.4 Pull requests, in order

Jobs cannot be enabled until PR 8, so earlier ones merge without changing what users see, except PR 2.

| PR | Contents | Done when |
|---|---|---|
| 1. Documents | §12.2, except the SPEC-ECON-003 §4.8 opt-out sentence (PR 2) | Owner ratifies them. No Jobs code before this |
| 2. Common opt-out rule | One predicate used by the health summary and rebalance review, plus its SPEC-ECON-003 §4.8 sentence | Opted-out rent, Store and insurance rows raise no alarm or finding; their Helper still shows the calculation. Independent of Jobs, so it may ship first |
| 3. Shared money and CWI | Credit plans in `ledger_resolution_service.py`; `resolve_base(as_of=)` | Existing debit tests and fingerprints unchanged; a credit replays safely |
| 4. Schema and guards | Three tables, two allowance columns, CHECK values, one-refund index. In the same PR: insurance deny-list, FEAT-LED-002 refusal, hidden Reverse button, seat and class deletion coverage | Upgrade and downgrade rehearsed on PostgreSQL 14; Jobs rows cannot be insured or reversed from the first migration |
| 5. Postings and allowance | Teacher authoring, versioning, retirement (no new acceptances), allowance setting, Helper guidance | Hard-gate limits, the $300 table and the period rule pass |
| 6. Accept, submit, review | Locks before gates; deposit; submission; accept full or reduced, return, reject; student and teacher pages | Last-spot, double-accept and two-posting races each have one lawful outcome |
| 7. Release and deadlines | Release request, withdrawal, adjudication; teacher release and refund; release-all on retirement; the `job_contract_settlement` sweep at :39 | Teacher action against sweep gives one outcome and one return; unclaimed seats freeze and settle after re-claim |
| 8. Connections and switch-on | Income category and teacher-support exclusion; review-only rebalance rows; export and import; user guides; then the `jobs` capability | Full suite green; SOP-DEP-001B rows for every connected feature |

Release PRs 4–8 together, after the passkey release and apart from the PostgreSQL, Python and
service-account changes.

### 12.5 Invariants and how each is held

| Rule | Held by |
|---|---|
| Class isolation (INV-CORE-000 §III.1) | `class_id` on every table and query; each read tested against a second class |
| Traceable money (§III.3) | Append-only contract events; every credit linked by `correlation_id`; no Ledger edits |
| Class and seat lifecycle (§III.5–6) | Rows deleted with their seat and class; no status column on the contract |
| Pure GET (INV-ARC-007) | Overdue and default states are derived; only the sweep or a command posts money |
| One authority per fact (INV-ARC-009, -021) | Cross-domain checks composed only in FEAT-JOB-001; no foreign key to postings |
| Time (INV-ARC-015, SPEC-TIME-001) | Resolver primitives only; half-open deadlines |
| Balance serialization (INV-LED-015) | Seat → ClassEconomy → contract, before any gate is read |
| Accessibility (INV-ARC-020) | Deadline shown as text, not only a countdown; gate reasons in words |

The acceptance tests in §6 still apply, except that its future-dated allowance cases become
period-rule cases. Add: editing a one-time deadline does not permit a second acceptance.

### 12.6 No longer prerequisites

- **FEAT-CLASS-005 fix.** The defects remain latent, as they are today. Fix them when something first
  needs a future-dated engine row.
- **#1836 and #1837.** Still worth fixing. Until then the Jobs sweep has the same deadlock exposure as
  existing roster-wide sweeps. PostgreSQL aborts one side, that transaction rolls back whole, and the
  next hourly run retries.
- **The rest of U1 and U4.** PR 3 takes only the pieces Jobs needs.

---

## 13. Decisions

### Ruled (2026-12-23)

- **D1 — Free text.** Free-text fields (submission text, teacher explanations and
  justifications) are **encrypted at rest by default**. Encryption does not make them PII and
  does not add them to the INV-ARC-018 PII inventory. Reuse the existing Fernet column type in
  `app/utils/encryption.py`; do not add a second encryption mechanism.
- **D2 — Portability.** Job postings and the class allowance are portable under SPEC-CLASS-001.
  Once transferred, they are balanced against the **destination** class's CWI: guidance,
  warnings, rebalance findings and the allowance calculation all use the local CWI, and nothing
  carries the source class's CWI. Import follows the existing rules: new `policy_uuid`s and
  family ids with no link to the source; skipped (never enabled) when Jobs is disabled at the
  destination; one-time deadlines are exported calendar dates and times interpreted in the
  destination timezone, or teacher entry (SPEC-CLASS-001 §VII); an imported allowance follows
  the destination's first-setting-immediate / later-at-next-payroll-boundary rule.

- **D4 — Opt-out on import.** "Ignore CWI warning" does **not** transfer. Every imported posting
  starts included in the destination's CWI review.
- **D5 — Scope of D1.** Jobs only for now. An app-wide cleanup is separate, later work. It is not
  a plain re-encryption: Ledger `description`, which holds FEAT-LED-006 penalty reasons, is a
  signed, immutable field (DOM-OPS-002 §5.4), so existing rows cannot be rewritten in place.
  Jobs explanations therefore stay in `job_contract_events` and are never copied into a Ledger
  `description`.

### Open

- **P-A — Period rule (§12.1).** Replaces the approved FEAT-CLASS-005 rebasing fix as the way later
  allowance changes wait for the next pay period. Same behavior for teachers and students.
- **P-B — Fixed job type.** Proposed: a posting's job type and its one-time or repeating setting
  cannot change after creation; the teacher retires it and posts a new one. Otherwise a weekly
  posting switched to daily mid-week would have two overlapping cycles.
- **P-C — Before the first payday.** `pay_period_containing` returns the first period even for an
  earlier instant, so that instant lies outside the range it returns. Proposed: Jobs treats
  everything before the first payday as one opening period with the first period's allowance.
- **D3 — How much of U1 and U4 lands before Jobs.** The owner is considering this.
  - **U4 (one CWI calculation).** Not strictly needed. The function U4 makes canonical,
    `economic_engine.resolve_base(class_id)`, already exists and uses exact decimals. If Jobs
    calls only that, it adds no second CWI path, and U4 can later add `as_of` and remove the
    older `calculate_cwi` paths around it.
  - **U1 (all postings through FEAT-LED-000).** Only the credit-plan constructor (§12.4 PR 3) is needed.
    The rest of U1 rewrites existing payroll, insurance, interest, transfer and Store call sites
    that Jobs does not use.
  - **Options:** (a) both units in full first; (b) the PR 3 pieces only, with Jobs restricted to
    `resolve_base`; (c) neither. Recommended: (b). Option (c) adds a new alternate money path.
