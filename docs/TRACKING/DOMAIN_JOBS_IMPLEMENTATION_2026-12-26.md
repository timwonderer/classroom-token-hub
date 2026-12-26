# Jobs: domain implementation plan

**Domain:** [DOM-JOB-001](../DOMAIN/DOM-JOB-001_JOBS_DOMAIN.md), executed by [FEAT-JOB-001](../FEATURE-EXECUTION/FEAT-JOB-001_JOB_CONTRACT_LIFECYCLE.md)
**Workflow:** [SOP-DEV-002](../STANDARD_OPERATING_PROCEDURES/DEVOPS/SOP-DEV-002_CANONICAL_DOMAIN_CONSTRUCTION_AND_RECONSTRUCTION_WORKFLOW.md) v1.1, Phases 0–10
**Created:** 2026-12-26, against `main` at `89eb45023`
**Status:** Phases 0–6 are drafted and wait for the owner. **No implementation is authorized.**

This is the only build sequence for Jobs. Rulings and test requirements stay in the
[decision package](JOBS_V2_DECISION_PACKAGE_20261026.md) (§2 and §7). Where this plan and a governing
document differ, the governing document wins. It is archived when the domain is certified.

Jobs is a construction under SOP-DEV-002 §II. Phase 9 still applies, because the inventory contains a
`REMOVE` row.

---

## 1. Phase status

| Phase | Deliverable | Where | Status |
|---|---|---|---|
| 0 Boundary | Boundary and cross-domain contract | DOM-JOB-001 §II; §3 below | Drafted |
| 1 Truth | Stored, derived and forbidden facts | DOM-JOB-001 §V–§VI, §XI–§XII | Drafted |
| 2 Persistence | Table contracts | DOM-JOB-001 §V; DOM-POL-001A §V.G; DOM-CLASS-002 §V; DOM-CORE-002 | Contract drafted; no tables |
| 3 Primitives | Commands and queries | FEAT-JOB-001 §VII–§VIII; §4 below | Drafted; no code |
| 4 Mutation boundary | One writer per table | §5 below | Drafted; no code |
| 5 Read models | Views and their sources | §6 below | Drafted; no code |
| 6 Surface inventory | One row per capability | §7 below | Drafted |
| 7 Surface implementation and reconciliation | Every row in §7 done | §7 | Not started |
| 8 Verification | Package §7, and complete student and teacher journeys | Each PR | Not started |
| 9 Legacy deletion | `collapse_universe`, which nothing calls | Step 9 | Not started |
| 10 Certification | Independent audit report | `docs/ops/audits/` | Not started |

---

## 2. Pull requests

Each step starts after the one before it is merged. S1 and S2 change shared code that other domains own.

| Step | Phase | Contents | Done when |
|---|---|---|---|
| **0** | 0–6 | Documents ([#2014](https://github.com/timwonderer/classroom-token-hub/pull/2014)) | The owner merges it |
| **S1** | Shared | One "Ignore CWI warning" rule for the health summary and pricing review, with its SPEC-ECON-003 §4.8 sentence | Opted-out rent, Store and insurance rows raise no warning; their calculation still shows. Independent of Jobs |
| **S2** | Shared | Credit plans through the FEAT-LED-000 path; `resolve_base(as_of=)`; allowance periods, with the `pay_period_containing` fix | Existing debit tests and fingerprints unchanged; the period cases pass |
| **1** | 2 | Four tables, `economic_engine` fields, CHECK values, one-return index, append-only and lineage triggers | Upgrade and downgrade rehearsed on PostgreSQL 14; the three types are refused for reversal and insurance |
| **2** | 2 | Audit registrations, completeness query, nightly extension, destruction evidence in every deletion path (§7.3) | Every audit case passes on the real tables, before any contract can exist |
| **3** | 3 | The queries in §4 | State, limits, periods and the privacy rule pass at their boundaries and against a second class |
| **4** | 4 | Posting and settings commands | Versions, draining and boundaries pass |
| **5** | 4 | Contract commands and the settlement command | Every race gives one outcome and one return; every refusal writes nothing |
| **6** | 5 | The views in §6 | Views are frozen, class-scoped and carry every fact a page needs |
| **7** | 7 | Teacher and student pages; settlement scheduled at :39 | Route, denial, render and accessibility checks pass; captured logs hold no student text |
| **8** | 7 | Existing surfaces in §7.2 and §7.3; user guides | Every inventory row has a completed status |
| **9** | 8–9 | Complete journeys; the deletion | Full suite green |
| **10** | 10 | Certification audit by a reviewer who did not build it; then `jobs` becomes a feature teachers can turn on | No unresolved blocking finding |

Tests arrive with the code they cover. Step 9 adds whole journeys only.

**Gate (SOP-DEV-002 §VIII):** no route or template work before steps 0–6 are merged.

**Reachability:** until step 10, `jobs` is not in `ClassFeature.feature_names()`, so no class can turn
it on. Release steps 1–10 together, apart from the PostgreSQL, Python and service-account changes.

**Migration parent:** the head when step 1 starts. It is `162fb79a0fc3` today (#2032).

---

## 3. Cross-domain contract (Phase 0)

| Domain | Jobs reads | Jobs' FEAT writes through it |
|---|---|---|
| Policies | Exact and governing posting versions | Retirement of a family, with its release decision |
| Ledger | Balances; a contract's effects by `correlation_id` | `job_deposit`, `job_payout`, `job_deposit_return` |
| Class Configuration | Feature state, allowance, contract limit, overdraft protection, class time zone | — |
| Economic Engine | CWI in force at an instant, guidance | — |
| Payroll schedule | Paydays that bound allowance periods | — |
| Identity | Seat, claim state, `claimed_at` | — |
| Operations | Contract evidence | Audit emission |

Jobs exposes three things to others: income provenance for Interpretation, posting definitions for
portability (through Policies), and protected rows for Operations. No other domain reads Jobs text.

---

## 4. Queries (Phase 3)

Commands are in FEAT-JOB-001 §VII–§VIII. Every query is pure, requires `class_id`, and takes the
instant as an argument, so that a command and a page decide by the same rule. They live in
`app/services/jobs/`.

| Query | Inputs beyond class and instant | Returns | Rule |
|---|---|---|---|
| Governing posting version | Family | The version for the current cycle, or none | DOM-JOB-001 §VII.1 |
| Cycle | Posting version | Start and deadline | §VII.1 |
| Contract state | Contract | One state from §VI.3 | §VI.3 |
| Spots used | Family, cycle | Count, unclaimed Seats included | §VIII.2 |
| Allowance position | Seat | Period, limit and amount used; or no limit; or not chosen | §VII.2–3; SPEC-ECON-003 §4.10.4 |
| Acceptance gates | Seat, family | Every gate, and the first that blocks | §VIII.1 |
| Actions allowed | Contract, actor role | The lawful actions from §VI.4 | §VI.4 |
| Student contract history | Seat | Events, with text withheld before the current claim | §XI.2 |
| Teacher contract history | Contract on a claimed Seat | Events with text, labelled when from before the claim | §X.4, §XI.6 |
| Contracts due a return | — | Contract identifiers for settlement of one class | FEAT-JOB-001 §VIII |

The student and teacher histories are separate queries. No flag turns one into the other.
The scheduled job lists the classes and calls "Contracts due a return" once for each.

---

## 5. One writer per table (Phase 4)

| Table or fact | Only writer | Notes |
|---|---|---|
| `job_postings` | The Policies definition commands under FEAT-POL-001 | FEAT-JOB-001 §VII.4 and FEAT-CLASS-010 compose the same commands |
| `job_contracts`, `job_contract_events`, `job_posting_releases` | FEAT-JOB-001 | Append-only |
| Allowance and contract limit | FEAT-CLASS-005 | |
| `jobs` feature state | FEAT-CLASS-004 | |
| Jobs Ledger rows | FEAT-LED-000 path, composed by FEAT-JOB-001 | |
| Deletion | The Seat, class and teacher destruction FEATs | Signed evidence first |

---

## 6. Views (Phase 5)

Frozen dataclasses built once per page, following MAP-UI-002 §XIV. A template shows fields and decides
nothing.

| View | Facts it carries | Sources |
|---|---|---|
| Student job board | Available postings, spots left, the gate that blocks each one, allowance left, when the period ends | Gates, allowance position, spots |
| Student acceptance | Exact terms, deadline, deposit and how it is funded, closed release window | Governing version, gates, Ledger resolution |
| Student contract | Terms, state, allowed actions, history, withheld-text notice, outcome and pending return as two facts | State, actions, student history, Ledger effects |
| Teacher postings | Versions in force and upcoming, spots left, guidance and warnings | Policies, spots, Economic Engine |
| Teacher review queue | Submitted work and release requests on claimed Seats | State, actions |
| Teacher contract | As the student's, with labelled text and teacher actions | Teacher history, actions |
| Jobs settings | Allowance and limit in force; a later setting and its date | Class Configuration, periods |

---

## 7. Surface inventory (Phase 6)

Read from the code at `b28f8756f`. No Jobs route, page, table or type exists there.

### 7.1 New surfaces

| Capability | View or command | Disposition |
|---|---|---|
| Teacher creates, edits, hides and retires a posting | Teacher postings; FEAT-POL-001; FEAT-JOB-001 §VII.4 | IMPLEMENT |
| Teacher reviews work and decides releases and deposits | Teacher review queue and contract; FEAT-JOB-001 §VII.3 | IMPLEMENT |
| Teacher sets the allowance and contract limit | Jobs settings; FEAT-CLASS-005 | IMPLEMENT |
| Student browses and accepts | Job board and acceptance; FEAT-JOB-001 §VII.1 | IMPLEMENT |
| Student submits, requests release, withdraws | Student contract; FEAT-JOB-001 §VII.2 | IMPLEMENT |
| Hourly settlement | FEAT-JOB-001 §VIII; `app/scheduled_tasks.py`, minute 39, which is free | IMPLEMENT |

### 7.2 Existing pages

| Surface | Why Jobs touches it | Disposition |
|---|---|---|
| `layout_admin.html`, `layout_student.html` | Navigation. The student link stays while contracts remain, even with Jobs off | REWIRE |
| `admin_feature_settings.html`; `ClassFeature`, `KNOWN_FEATURES`, `FEATURE_LABELS`, and the fixed list at `app/routes/admin.py:9639` | The feature switch. The last one is a separate copy and would refuse `jobs` | REWIRE |
| `student_transfer.html`, `student_detail.html`, `admin_banking.html`, `sysadmin_view_issue.html` | They print the raw Ledger type, so a student would read "Job_Deposit" | REWIRE |
| `admin_economic_engine.html`, pricing review, health summary | Review-only Jobs rows and the shared opt-out | REWIRE |
| `student_dashboard.html` | No Jobs content is planned | VERIFY |
| `admin.void_transaction`, issue resolution (`reverse_transaction`) | Must refuse all three types. The v2.9.1 allowlist already does | VERIFY |
| `student.report_transaction_issue` | A student may still report a Jobs entry | VERIFY |
| Disabled-feature page | Must not block an existing contract | VERIFY |

### 7.3 Callers without a page

| Caller | Why | Disposition |
|---|---|---|
| `remove_student_from_teacher_scope`; `delete_seat_with_profile` (used by FEAT-IDEN-006 and FEAT-CLASS-002); `_destroy_class_scope_rows` (class and teacher deletion) | Signed destruction evidence | REWIRE |
| `collapse_universe` | Also deletes a class; nothing calls it | REMOVE |
| Nightly audit check | Completeness of Jobs records | REWIRE |
| `insurance_eligibility_contract.py` | Deny the three types | REWIRE |
| `classify_income_origin` | Payouts are Jobs income; returns are not income | REWIRE |
| `configuration_portability.py`, `configuration_policy_inventory.py`, `configuration_fields.py`, `configuration_display.py` | Postings and settings are portable | REWIRE |
| Student guide, teacher manual, economy guide, feature guides | New help pages | IMPLEMENT |

When a surface is finished, its row moves to `MAP-UI-001`, which describes what the code does.

---

## 8. Open points

| Point | Needed by |
|---|---|
| Owner approval to merge the documents. Package §5 points 4 and 5 were approved on 2026-12-26 | Step 0 |
| Owner authorization to build | S1 |
| Time the evidence check on a long class chain while its locks are held. It walks the whole chain, and a chain over 100,000 events refuses every Jobs command. Also measure how often another change in the class during the walk refuses a command | Step 2 |
| Who performs the independent audit | Step 10 |
