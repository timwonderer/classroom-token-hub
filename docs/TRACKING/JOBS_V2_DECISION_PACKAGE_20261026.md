# CTH v2 Jobs: decision package

Date: October 25, 2026. Consolidated December 23, 2026 against `main` at `45c241af1`. Reconciled
December 26, 2026 with `main` at `89eb45023` (v2.9.1 released); see §8.

Status: **Design A approved. Rulings A–N are ratified; E with the limits in §3. No implementation,
migration, feature enablement or merge is authorized.**

This is an informative tracking document (SOP-DOC-000 §V). It records the owner's rulings and where
each one is written. Where it and a governing document differ, the governing document wins.

**Only this version is current.** Earlier versions of this file, up to commit `a39b72572`, and
[`JOBS_V2_PHASE1_REVIEW_20261223.md`](JOBS_V2_PHASE1_REVIEW_20261223.md) are history. Proposals they
contain that were not adopted are listed in §4.

---

## 1. What Jobs is

A teacher posts a job. A student accepts it as a contract, sometimes paying a deposit, and submits
work. The teacher reviews it and the student is paid. There are no employee jobs, warnings, quit
penalties or bans.

Design A, a dedicated Jobs domain, was chosen over reusing Store entitlements. Entitlements cannot
hold a submission and revision history, and Store does not own the outcome of using one.

| Table | Owner | Holds |
|---|---|---|
| `job_postings` | Policies | Immutable posting versions |
| `job_contracts` | Jobs | One row per acceptance |
| `job_contract_events` | Jobs | What the student and teacher did |
| `job_posting_releases` | Jobs | One decision to release a retired posting's contracts |

---

## 2. Current owner rulings

### 2.1 Rulings A–N (December 23, 2026)

| | Ruling | Written in |
|---|---|---|
| **A** | Allowance periods follow the payroll schedule. Before the first payday, steps of the same length run forward from the setting's effective date, the last ending at the first payday. Each uses actual class days ÷ 7. No carry-over. Settings and CWI bind at the period's start, except the first configuration. Payroll run timing moves nothing | DOM-JOB-001 §VII.2–3; SPEC-ECON-003 §4.10.4; DOM-CLASS-003 §VII |
| **B** | Releasing a retired posting's contracts is one append-only decision for the posting family, made with the retirement. It holds whatever the Seat's claim state. Deposits return once, while the Seat is claimed | DOM-JOB-001 §V.3, §IX; FEAT-JOB-001 §VII.4 |
| **C** | That release never closes submitted or returned work. Work returned for revision keeps its terms and deadline; if it lapses, the full deposit returns, without a payout or a default | DOM-JOB-001 §VI.4, §IX |
| **D** | Students never receive Jobs text recorded before the Seat's current claim. Terms, deadlines, money and outcomes stay with the Seat. The teacher keeps access, labelled. The notice does not say whether someone else held the Seat | DOM-JOB-001 §XI |
| **E** | Tampering is detected through the existing audit chain, and a mismatch stops the command before money moves. Ratified with the limits in §3, which must be stated wherever this is described: it makes tampering evident within its threat model and is not tamper-proofing | DOM-JOB-001 §XII; DOM-OPS-002 §2.6, §5.4, §6.2D, §6.3 |
| **F** | A teacher may release one submitted or returned contract without pay, with a written explanation and a full deposit return. It does not count as a student's request. No bulk action can do this | DOM-JOB-001 §VI.5 |
| **G** | Quotas, rejection counts and release counts use the periods in A. A late decision belongs to the period of acceptance | DOM-JOB-001 §VIII.2 |
| **H** | The version governing the current cycle supplies every gate. Accepted terms never change. Edits do not reset limits already used | DOM-JOB-001 §VII.1 |
| **I** | A new maximum of contracts held applies to the next acceptance. It releases nothing. Only ACTIVE and REVISION_REQUIRED count | DOM-JOB-001 §VII.3, §VIII.2 |
| **J** | Savings may fund a deposit through existing overdraft protection. If still unaffordable, nothing is written | DOM-JOB-001 §X.2 |
| **K** | The outcome is final at the deadline. The scheduled job posts the money, normally within an hour. Pages separate outcome from pending settlement | DOM-JOB-001 §X.3; FEAT-JOB-001 §VIII |
| **L** | Disabling Jobs stops new postings and acceptances only | DOM-JOB-001 §X.5 |
| **M** | Destroying a student may free a spot. No record is kept to prevent it | DOM-JOB-001 §VIII.3 |
| **N** | Contracts on unclaimed Seats use spots. The count is accurate and says nothing about them | DOM-JOB-001 §VIII.5 |

**Audit rulings that followed (also December 23):**

| Subject | Ruling | Written in |
|---|---|---|
| Evidence before deletion | Approved. Evidence and deletion commit or roll back together; no principal identity is kept | DOM-OPS-002 §2.6 |
| What is registered | Postings and release decisions, as well as contracts and events | DOM-OPS-002 §5.4 |
| Posting text | No secret needed, provided retained audit data cannot expose student information. **The check failed, so posting text has one**; see §3 | DOM-JOB-001 §XII.3; DOM-POL-001A §V.G |
| New exploits | Anything that materially undermines financial integrity is escalated separately | — |

### 2.2 Earlier rulings still in force

| Subject | Ruling | Written in |
|---|---|---|
| Job types and cycles | Side Gig daily, Part-Time weekly (Monday–Sunday), Special Project monthly; one-time or repeating; fixed cycle deadlines; spots do not return within a cycle; one acceptance per cycle | DOM-JOB-001 §VII.1, §VIII |
| Fixed identity | Type and recurrence cannot change. Recreating a posting resets that posting's limits, never the allowance used | DOM-POL-001A §V.G |
| Money limits | Payout and any non-zero deposit at least $1.00; deposit at most the payout; partial return and reduced payout strictly smaller | DOM-JOB-001 §VI.6 |
| Partial deposit return | Only when a teacher adjudicates a student's release request | DOM-JOB-001 §VI.4 |
| Late acceptance | Allowed after the release cutoff, with an explicit acknowledgment | DOM-JOB-001 §VIII.4 |
| Editing and retiring | Repeating postings change next cycle; one-time at once. Retire by draining or releasing | DOM-JOB-001 §VII.1, §IX |
| Ledger types | `job_deposit`, `job_payout`, `job_deposit_return`. No insurance, void or reversal | DOM-LED-001 INV-LED-017; FEAT-LED-002 §VI.1 |
| Income | Payouts are Jobs income, not payroll or teacher support. Returns are refunds | SPEC-ITR-001 §10.2, §13.3.c |
| Guidance | 70% / 50% / 30% of CWI; cooldown formula; 50% deposit warning; advisory; no aggregate potential | SPEC-ECON-003 §4.10 |
| "Ignore CWI warning" | One rule for rent, Store, insurance and Jobs: suppress the warning, not the calculation | DOM-POL-001A §V.G for Jobs; the shared rule ships with PR 2 |
| Pricing review | Jobs appears as review-only | SPEC-ECON-003 §4.8; FEAT-CLASS-005 §XI |
| Recording and applying | "Apply immediately" never overrides an owning domain's boundary | SPEC-ECON-002 §V |
| Portability | Version in force only; new identifiers; destination CWI and time zone; opt-out not carried; hidden without an allowance; skipped when Jobs is off | SPEC-CLASS-001 §VI–VII |
| Free text | Encrypted by default, not thereby PII; never copied into a Ledger description. Jobs only for now | DOM-JOB-001 §X.1, §XI |
| Time | A contract is a deadline-bounded fact. No invariant is amended | DOM-JOB-001 §VI.1 |
| Shared money and CWI work | Only the pieces Jobs needs, through the existing paths | §6, PR 3 |

---

## 3. Audit: answers to the four questions in ruling E

Nineteen tests ran on PostgreSQL 14 against the real audit, Ledger and destruction code, using
prototype Jobs tables. All passed. They are evidence for the design, not an implementation.

**No change to the audit format, signature versions or emit path is needed, and there is no second
mechanism.**

| Question | Answer | Tested result |
|---|---|---|
| **1. Unsigned `seat_id`** | **Closed.** The column is no longer used. Lawful Seat and class destruction leave a signed DELETE event. A signed contract with no row and no such event was deleted without authority | A whole $0 contract deleted with the audit `seat_id` rewritten was detected. So were a Seat deleted outside the command and a class destroyed without the event |
| **2. Guessable digests** | **Closed for the database and audit records.** The digest is not keyed, and every existing Jobs identifier survives somewhere, so none can serve as a secret. Each event with text gets its own random value, stored only in that row | Without it, known fields plus a guess recovered the text. With it, the guess failed. After destruction, neither value nor text was in any table |
| **3. Money provenance** | **Closed.** The Ledger does not sign `original_transaction_id`, `compensation_subtype` or `seat_id`. The deposit-to-return link is therefore carried in the command key, which is signed, and the two must agree | Altering those three columns still passes Ledger verification today. Altering the command key, amount, type or correlation is detected |
| **4. Lawful destruction** | **No false alarm.** No principal identity or student writing is kept | After real Seat and class destruction the class check was clean, and a later unlawful deletion was still detected |

Altered text, a swapped policy or Seat, a deleted final or middle event, an inserted event and
reordered events were each detected by both the per-contract and the nightly check. The per-contract
check took 1.9 ms with 2,005 events in the chain; the nightly chain walk took 0.035 s.

Three further checks followed the owner's audit rulings:

- **Posting text without a secret can be exposed.** A posting's family identifier survives as the key
  of its release decision. After a class was destroyed, that identifier, the audit records and a
  correct guess of the wording and terms confirmed "Help Maria catch up" at once. Without a release
  decision the guess failed, but only because the identifier happened to be gone. With `text_nonce`
  it failed in both cases. Postings therefore reuse the same column.
- **A failed deletion leaves no evidence.** An error after both steps rolled both back, and both
  checks stayed clean.
- **False evidence is caught.** A deletion event for a contract that still existed was reported.

### Limits that remain

| Limit | Scope | Position |
|---|---|---|
| **Newest records.** Someone who bypasses the database guards can delete the newest rows and events of a class and rewrite the unsigned chain head to match. The test confirmed it is not detected | Every protected table today, not only Jobs | Needs a copy of the chain head outside the database. That is a shared audit change, so it was not designed here. Accepted as a documented limit |
| A holder of the audit signing key can forge evidence | Every protected table | Existing threat model |
| While a class exists, its posting text is readable by anyone who can read the database, including any student a teacher names in it | Jobs postings | Ordinary teacher content, like announcements. Removing one student does not edit it |
| Deleting a whole contract is found by the nightly check, not by the next command | Jobs | Until then a limit could be miscounted. No money moves for the missing contract |
| A backup holds student text until the backup expires | Every student record | Retention was not checked |
| Application logs were checked by reading the code, not by capturing output | Jobs | PR 6 must test it |

---

## 4. Superseded proposals: do not use

| Proposal | Replaced by |
|---|---|
| Three tables | Four; §1 |
| `refund` as the Ledger type for a returned deposit | `job_deposit_return` |
| The first command to touch a contract settles it | Only the scheduled job; K |
| Release-all writes an event on each contract, including unclaimed Seats | One family decision; B |
| Release-all includes submitted work | Never; C |
| Events for automatic release and lapsed revision | None. The outcome is derived, as for a default |
| The whole time before the first payday as one period, or 58/7 allowances at once | Steps; A |
| `pay_period_containing` as it stands | Allowance periods; A |
| Future-dated allowance rows and rebased successors | Period-start binding; A |
| Uniqueness on `deadline_at` | Uniqueness on `cycle_start` |
| The contract's public identifier as the digest secret | A value per event; §3 |
| Reliance on the audit `seat_id` | Signed destruction evidence; §3 |
| No audit registration for Jobs tables | Four tables registered; E |

Withdrawn earlier and not to be revived: Friday-ending weeks; rolling deadlines for repeating
postings; automatic spot replenishment; blocking acceptance only because release has closed; a
separate recurrence field; aggregate Jobs income potential; fixed percentage bands per tier; copying
terms onto contracts; physical deletion of a posting after draining; partial refunds outside release
adjudication; a review deadline for submitted work.

---

## 5. Governing documents

| Document | Version | Change |
|---|---|---|
| DOM-JOB-001 | 1.0 new | The Jobs domain |
| FEAT-JOB-001 | 1.0 new | Commands, locks, settlement |
| DOM-LED-001 | 2.20 | Three types and the return rule |
| DOM-POL-001A | 2.7 | `job_postings` |
| DOM-CLASS-002 | 2.2 | Allowance and contract limit as class facts |
| DOM-CLASS-003 | 2.8 | Boundaries for the allowance and postings |
| DOM-OPS-002 | 1.18 | Registrations, destruction evidence, completeness query |
| DOM-CORE-001, DOM-CORE-002 | 1.5, 1.26 | Registration |
| FEAT-LED-002 | 2.6 | Refuses the three types |
| FEAT-CLASS-005 | 1.6 | Review-only rows |
| FEAT-CLASS-006, FEAT-IDEN-006, FEAT-IDEN-007 | 1.2, 1.1, 1.4 | Emit destruction evidence |
| SPEC-ECON-002 | 2.3 | "Apply immediately" |
| SPEC-ECON-003 | 2.6 | §4.10 and its rows |
| SPEC-ITR-001 | 1.8 | Jobs income |
| SPEC-CLASS-001 | 1.2 | Two portable groups |
| SPEC-LED-002 | 1.4 | Deposit replay tuple |
| REF-TERM-001, SOP-DOC-001 | 1.4, 3.91 | Vocabulary; index |

No `INV-*` document changes. Considered and not needed: DOM-IDEN-002, DOM-IDEN-005, DOM-CLASS-001,
DOM-POL-001, SPEC-TIME-001, SPEC-OPS-001, FEAT-POL-001, FEAT-ECON-001, FEAT-LED-000, FEAT-LED-003,
FEAT-CLASS-009 and FEAT-CLASS-010.

### Points the drafting settled

The owner approved 1 and 2 and set the condition behind 3. Points 4 and 5 are for the owner to check.

1. **Postings are audit-protected.** A contract's pay is read from the posting, so altering a posting
   would change pay unseen. No other policy table is protected today.
2. **Destruction commands change.** Deleting a student who holds contracts, a class or a teacher
   account now writes signed evidence first, and fails if it cannot.
3. **Posting text has a digest secret.** The check in §3 showed it is needed. It adds one column and
   no new mechanism.
4. **No maximum by default.** Until the teacher sets one, there is no limit on contracts held.
5. **Release goes with retirement.** A teacher who drains a posting and later changes their mind
   releases contracts one at a time.

---

## 6. Implementation sequence

Not authorized. Each step is one pull request.

| PR | Contents | Done when |
|---|---|---|
| 1. Documents | §5 | Owner approves the merge |
| 2. Common opt-out | One predicate for the health summary and pricing review, with its SPEC-ECON-003 §4.8 sentence | Opted-out rent, Store and insurance rows raise no warning; their calculation still shows. Independent of Jobs |
| 3. Shared money and time | Credit plans through the FEAT-LED-000 path; `resolve_base(as_of=)`; allowance periods | Existing debit tests and fingerprints unchanged; period cases in §7 pass |
| 4. Schema and guards | Four tables, `economic_engine` fields, CHECK values, one-return index, append-only and lineage triggers; void refusal; insurance deny-list; no Reverse button | Upgrade and downgrade rehearsed on PostgreSQL 14 |
| 5. Audit | Registrations, completeness query, nightly extension, destruction evidence in every path that deletes a Seat or class: `remove_student_from_teacher_scope`, `delete_seat_with_profile` (used by FEAT-IDEN-006 and FEAT-CLASS-002) and `_destroy_class_scope_rows`. `collapse_universe` also deletes a class but nothing calls it; remove it | Every audit case in §7 passes on the real tables, before any contract can exist |
| 6. Postings and allowance | Authoring, versions, retirement by draining, allowance and limit settings, guidance | Limits, formulas and boundaries pass |
| 7. Accept, submit, review | Acceptance, deposit, submission, review, privacy rule, pages | Races, privacy and log tests pass |
| 8. Release and deadlines | Release requests, teacher release and refund, release on retirement, settlement at :39 | One outcome and one return in every race; unclaimed Seats wait |
| 9. Connections and switch-on | Income category, review rows, portability, user guides, then the `jobs` capability | Full suite green |

**Prerequisite for enabling Jobs, met December 26, 2026:** the separate Ledger integrity fixes are
deployed (#2015 in v2.9.0, #2016 in v2.9.1).

Release PRs 4–9 together, apart from the PostgreSQL, Python and service-account changes.

---

## 7. Acceptance-test requirements

Tests run on PostgreSQL. Every structural guard ships with a mutation proof (SOP-TEST-003 §IX.A), and
every read is tested against a second class.

**Periods and limits**
- Allowance periods cover six schedule histories without gap or overlap, including a 58-day opening,
  a mid-period change, several changes in a row and a daylight-saving change. Total allowance divided
  by calendar weeks is 1.00.
- Early, late, manual and missed payroll runs move no boundary.
- The first allowance applies at once. A later allowance or CWI change waits for the next period and
  is shown with its date. An unrelated engine save keeps both Jobs settings.
- The $300 table reproduces exactly. Cooldown at `p = r`, just above `r`, `p = 1` and `p > 1`. The
  deposit warning fires at exactly 50%.
- Spots, quota, cooldown, eligibility and allowance survive every outcome and a posting edit. Editing
  a one-time deadline permits no second acceptance. A late decision restricts no later period.
- Lowering the maximum contracts held closes nothing and blocks the next acceptance. SUBMITTED and
  RELEASE_REQUESTED do not count.

**Money**
- Every limit at its boundary: $0.99 and $1.00; deposit equal to payout; partial return equal to
  deposit; reduced payout equal to payout.
- An unaffordable deposit writes nothing. Savings funds one only when it covers the whole shortfall.
- Over-amount, second, wrong-Seat, wrong-class and wrong-account returns are refused.
- Teacher void and reversal refuse all three types. Insurance never pays on them.
- A payout is Jobs income and not teacher support. A return is not income.
- A refused command moves no money, including when a return is due.

**Deadlines, release and settlement**
- Deadlines are half-open and correct across daylight saving and month ends.
- Releasing a retired posting: ACTIVE and RELEASE_REQUESTED are released; SUBMITTED and
  REVISION_REQUIRED are not; a contract already past its deadline keeps its outcome.
- After that release, returned work can still be resubmitted and paid, or lapses with a full return.
- An unclaimed Seat's contract is released, does not become a default when its deadline passes, moves
  no money, and settles exactly once after the Seat is claimed.
- Individual release of submitted work needs an explanation and does not affect eligibility.
- When a teacher's release decision returns part or none of the deposit, settlement never returns more.
- Settlement works with Jobs disabled, and one failure does not stop the others.
- Disabling Jobs leaves submission, review and release available.

**Races**
- Last spot; double accept; two postings accepted at once; $0 deposits; accept against retire; submit
  against the deadline; teacher action against settlement; claim against settlement.

**Privacy**
- After unclaim and re-claim, no student route returns earlier submissions or explanations. The test
  calls the domain read directly, not only the page. The teacher still sees them, labelled.
- The notice is the same whether or not the claimant is the same person.
- "Spots left" is correct with unclaimed holders, and no page reveals them.

**Audit**
- Each of these is detected by the command and by the nightly check, and no money moves: altered text,
  amount or time; swapped policy or Seat; an altered posting; an inserted event; a deleted middle or
  final event; reordering; a deleted release decision; an altered deposit-to-return link.
- A whole contract deleted, with the audit `seat_id` also rewritten, is detected nightly.
- Student, class and teacher destruction through every entry point raise no alarm, including for a
  class with postings and release decisions. An unlawful
  deletion afterwards is still detected. If evidence cannot be written, the destruction
  rolls back; if the destruction fails, no evidence remains. Evidence for a surviving row is reported.
- After destruction, no table, audit row, Ledger row, command key or captured log contains a text, a
  digest secret or a principal identity.
- The newest-records limit in §3 has a test that documents it.

---

## 8. Reconciliation with v2.9.0 and v2.9.1 (December 26, 2026)

No ruling in §2 changes. No Jobs code, table or migration exists on `main`.

| Changed on `main` | Effect on Jobs |
|---|---|
| Reversal is allowed only for listed operations (FEAT-LED-002 §VI.1.2, #2016) | The three Jobs types are already refused, because they are not listed. PR 4 adds the tests, not a new guard, and no Reverse button appears |
| A refund is defined as the reversal of a purchase (SPEC-OPS-001 v1.5 §VIII) | A deposit return is not one. DOM-LED-001 INV-LED-017 now says so |
| Collective goals record a class outcome and settle an unclaimed student after re-claim (#2016) | Same pattern as rulings B and K. PR 8 should follow its lock order and hourly settlement instead of inventing another |
| Migration head is `b4d9e2f7a1c6` | PR 4 builds on the head at that time. #2032, open, adds `162fb79a0fc3` |

`pay_period_containing` is unchanged and still needs the PR 3 fix.
