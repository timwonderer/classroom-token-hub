# CTH v2 Jobs, Phase 1: architecture review

Date: December 23, 2026. Baseline: `main` at `45c241af1`.
Status: **historical review evidence. It decides nothing.** The current rulings are in
[`JOBS_V2_DECISION_PACKAGE_20261026.md`](JOBS_V2_DECISION_PACKAGE_20261026.md), which overrides this
document, and the governing text is in DOM-JOB-001, FEAT-JOB-001 and their amendments. "Recommended",
"proposed" and "open" below describe the state before the owner's rulings of December 23. References to
package sections mean the package as it stood at commit `a39b72572`.

Informative tracking document (SOP-DOC-000 §V–VI). It reviews
[`JOBS_V2_DECISION_PACKAGE_20261026.md`](JOBS_V2_DECISION_PACKAGE_20261026.md) ("the package") and
overrides its §3, §12 and §13 where they differ. It does not reopen the product rulings in §2.

**Method.** Two reviewers worked independently of the package's author; the author then checked the
claims relied on below against source. The pay-period cases were executed against the real helper
with stubbed settings and no database. Everything else is from reading. No test suite, race or
deadlock was run.

**Verdict.** Design A stands. The package is not ready to become normative text: one rule loses
student deposits (J-1), the pay-period rule fails when a payroll schedule changes (J-2), and three
amendments were wrongly dropped (§4).

---

## 1. Repository reconciliation

| Item | Result |
|---|---|
| `main` | `45c241af1`; no commits since the package's last check |
| Migration lineage | One head, `fa23d9ce07a1` (local WebAuthn); 27 files |
| Release | v2.8.1 is the latest; #2013 (local WebAuthn) is merged, not released |
| Open PRs | Dependabot only; none touches Jobs |
| Related issues | #1836, #1837, #1496–#1499, #1505, #1506, #1637, #1773, #1774, #1793, #1878, #1961, #1968 all open |
| Jobs code | None on `main` |
| Version drift in the package | DOM-OPS-002 is 1.17, not 1.16 |

Versions to amend from: DOM-LED-001 2.19, DOM-POL-001A 2.6, DOM-CLASS-002 2.1, DOM-CLASS-003 2.7,
DOM-OPS-002 1.17, DOM-CORE-001 1.4, DOM-CORE-002 1.24, FEAT-LED-002 2.2, FEAT-CLASS-005 1.5,
SPEC-ECON-002 2.2, SPEC-ECON-003 2.5, SPEC-ITR-001 1.7, SPEC-CLASS-001 1.1, SOP-DOC-001 3.87,
REF-TERM-001 1.3. Read SPEC-LED-002's version when drafting.

**Package statements that are out of date**

- Package §11.2 says destruction locks classes before seats (#1836). `lock_teacher_scope`
  (`app/services/teacher_destruction.py`) now locks seats in ascending order, then classes (#1972).
  The issue is still open and needs re-triage.
- #1837 is an audit of writers that insert an actor seat reference without locking it. It is not
  about unclaiming seats.

**Existing defects, not Jobs requirements**

| ID | Defect | Relation to Jobs |
|---|---|---|
| E-1 | A Ledger integrity defect, tracked and fixed apart from Jobs | **Must be fixed before Jobs is enabled** |
| E-2 | `pay_period_containing` can return a period that excludes the instant asked about | The only caller today shows an informational day count. Jobs would make it decide rights, so PR 3 fixes it |
| E-3 | `lock_recovery_scope` and the penalty FEAT lock the target seat but not the actor seat | Can deadlock; PostgreSQL aborts one side. Belongs to #1837 |
| E-4 | FEAT-LED-006 uses a replay tuple that SPEC-LED-002 does not list | Separate documentation fix |
| E-5 | SPEC-ITR-001 is v1.7; the writer stamps `1.3` | Settle when SPEC-ITR-001 is amended |
| E-6 | Income classification reads `feat_code`, contrary to INV-ITR-015 | Do not copy the pattern |


---

## 2. Findings

BLOCKER: loses money or grants wrong rights as written. HIGH: must be settled in PR 1.
MEDIUM: a rule to state in PR 1.

### Blockers

**J-1. Release-all loses deposits held by unclaimed seats.** *Owner ruling R1.*
Package §2.6 promises to "release every outstanding contract with a full deposit return". §2.5 says
that for an unclaimed seat "Jobs state freezes; no money moves" and "a missed deadline stays missed".

1. A student holds an active contract with a $10 deposit, and the seat becomes unclaimed.
2. The teacher retires the posting and releases everyone. The unclaimed seat is skipped.
3. The deadline passes. The student re-claims, and the contract reads DEFAULTED. The $10 is gone.

*Fix:* release-all appends one terminal release event per outstanding contract, unclaimed ones
included, in one transaction with the retirement. That transaction moves no money. The sweep
returns each deposit separately and waits for re-claim. This also removes the partial-failure and
retry problem: the decision is all-or-nothing, and each payment retries on its own.

**J-2. The pay period breaks when the payroll schedule changes (P-A, P-C).** *Rulings R2, R3.*
Weekly pay from Monday Oct 5, 2026; each new setting takes effect Oct 12:

| New schedule | Asked at | Period returned | Effect |
|---|---|---|---|
| Biweekly, same anchor | Oct 13 | Oct 5–19 | Contracts from Oct 5–11 count again; the allowance does not reset |
| Weekly from Oct 14 | Oct 12 | Oct 14–21 | "Now" is outside the period; no acceptance is counted, so limits do not bind |
| Monthly from Nov 1 | Oct 12 | Nov 1–Dec 1 | Same, for 20 days |

P-C fails too. Before a first payday of Oct 5, the helper returns Oct 5–12, so CWI is read as of
Oct 5. A pay raise saved in September that starts Oct 5 would raise the allowance weeks early.

*Fix:* a pay period is the scheduled period **limited to the time its payroll setting is in force**.
Before that setting's first payday, it runs from the setting's effective date to the first payday.
Tested on six schedule histories: every instant falls in exactly one period, with no gap or overlap.

### High

**J-3. P-A needs a DOM-CLASS-003 amendment; the package said it did not.** §VII says an Economic
Engine change "governs from the `effective_at` it is saved with", and §VI calls a row pending only
while its date is ahead. Under P-A a saved allowance would be in force by that text while students
stay on the old one. Rent works this way only because §VII says so for rent. *Fix:* one bullet in
§VII. *R2.*

**J-4. Nothing limits a deposit return, and the void path can claw it back.** `refund` is a listed
Ledger type with no rule and no current writer. The recovery trigger checks only reversals and
recoveries, so the database would accept a $50 return on a $5 deposit. A guard that looks for
`job_*` types would miss a `refund` row, and `/admin/void-transaction/<id>` would reverse it.
SPEC-OPS-001 §8.1 also says refund is "not a separate ledger type". *Fix:* use a separate type,
`job_deposit_return`. *R4.*

**J-5. Contract events decide who is owed money but would be unaudited.** The package argued that
the Ledger protects the money. It protects only money that moved: rejections, defaults and zero
returns write no Ledger row. Delete a submission event and the contract reads DEFAULTED, with no
integrity check failing. DOM-OPS-002 §5.4 says "Additional tables shall be registered before
implementation", which does not say whether every such table must be. *R5.*

**J-6. "The first command that touches the contract settles it" is unsafe.** If a late command
settles the contract and then refuses, the settlement rolls back with it. If it commits, a refused
request has moved money, which FEAT-CORE-000 §VI forbids as a hidden side effect. *Fix:* only the
sweep posts deadline money. Other commands work out the state and refuse. Returns may take up to
about an hour; the outcome shows immediately.

**J-7. The one-terminal-event index cannot protect a default, which has no row.** A submission reads
the clock at 23:59:59, waits for a lock, and commits after another command has treated the contract
as defaulted. *Fix:* every command takes its locks, then reads the clock once. That instant decides
the deadline and is the event's timestamp. Allowance and posting saves follow the same order.

**J-8. A teacher refund after REJECTED would need a second terminal event.** *Fix:* it is a
non-terminal event, allowed once per contract, from DEFAULTED or REJECTED only, with a deposit above
zero, always in full. It does not change the outcome or the eligibility counts.

**J-9. The lock order omits the teacher's seat.** An event naming the teacher as actor takes a key
lock on that seat after the class lock, which is the inversion #1837 tracks.

| Actor | Locks, in order |
|---|---|
| Student | own seat → ClassEconomy → contract |
| Teacher, one contract | student and teacher seats ascending → ClassEconomy → contract |
| Sweep, one contract | student and class teacher seats ascending → ClassEconomy → contract |
| Release-all | all holder seats and the teacher seat ascending → ClassEconomy → contracts ascending; re-read holders, retry if they changed |

Retirement takes the ClassEconomy lock in both modes, so no student can accept after the
outstanding set is read. With this order, #1836 and #1837 are not prerequisites.

**J-10. An edit awaiting the next cycle has no lawful availability rule.** If the old version is
retired on save, nobody can accept until the next cycle. If both stay IN_USE, hiding the "current
row" lets the new version appear anyway. *Fix (DOM-POL-001A):* the cycle selects the version, and
Hide or Retire applies to every selectable row in the family. DOM-POL-001 §IX already allows
selection by cycle rules. Do not copy the Store's one-IN_USE-row index.

**J-11. The allowance formula is missing from the planned SPEC-ECON-003 §4.10.** Three
week-equivalent conventions exist in code (days ÷ 7, 30 ÷ 7, 4.348214). *Fix:* actual class-local
days ÷ 7, as SPEC-ECON-003 §4.5.2 does for insurance, rounded once at the end. *R3.*

**J-12. Portability needs more than an inventory line.**

- `decode` requires an exact field match, so adding the allowance to the `economy` group would
  reject every unexpired export. Use separate groups for the allowance and postings.
- SPEC-CLASS-001 §V supports dates, not a deadline with a time.
- With an edit pending, two IN_USE versions exist, and §VI allows no pending version. *R7.*
- Postings can arrive in a class that never chose an allowance, which package §2.3 forbids. *R7.*

**J-13. "Maximum contracts held" has no home.** Package §2.1 requires it; no table, gate list or
amendment includes it, and it is undefined whether submitted work counts. *R6.*

### Medium

| ID | Finding | Rule for PR 1 |
|---|---|---|
| J-14 | Disabling Jobs with open contracts was unspecified | DOM-CLASS-001 §IX already decides it: "new use only". New postings and acceptances stop; submission, review, release and settlement continue. The sweep selects open contracts, not enabled classes |
| J-15 | SPEC-ECON-002 §V says teachers must be able to apply pending versions immediately | Conflicts with package §2.10, and already with payroll and rent. *R8* |
| J-16 | Release-all could return deposits already forfeited but not yet swept | Work out each state under lock. Contracts past their deadline keep that outcome |
| J-17 | One request cannot run two FEATs | FEAT-JOB-001 owns "retire and release" and calls the Policies domain command |
| J-18 | Ledger correlation guard | Each contract command opens under the contract's `correlation_id`. A payout has no original transaction |
| J-19 | An unaffordable deposit is not refused by the shared charge rule | Use the Store rule: refuse if checking would end below zero, after any savings protection |
| J-20 | A student who loses a deadlock gets an error page | Say clearly that nothing was saved and to try again |
| J-21 | A sweep per class lets one bad contract block the rest | One FEAT transaction per contract |
| J-22 | A different person who claims the seat would see the earlier student's text | *R9* |
| J-23 | FEAT-CLASS-005 §XI makes every non-insurance rebalance row selectable | Add Jobs beside insurance as review-only |
| J-24 | Guidance uses current CWI; the allowance uses period-start CWI | Label both on the page |

### Tried and held

- `UNIQUE(seat_id, posting_family_id, cycle_start)` prevents a second acceptance, including after a
  one-time deadline is edited.
- Teacher action against the sweep cannot pay twice, given J-7.
- Last-spot and double-accept races serialize on the class lock.
- With no schedule change, the P-A instant is stable for the whole period. Manual or late payroll
  runs do not move it (DOM-PROD-001 §XV.5).
- Payout and deposit return can share one Ledger reservation.
- No CWI value is exported, and import never enables a feature.
- FEAT-LED-000 already covers credits in its text; only the code is debit-only.

---

## 3. Recommendations on the outstanding decisions

| Decision | Recommendation | Counterexample |
|---|---|---|
| **P-A** period rule | **Ratify with two changes:** the J-2 period definition and one DOM-CLASS-003 bullet | J-2, J-3 |
| **P-B** fixed job type and recurrence | **Ratify.** Accepted consequence: retiring and recreating a posting restarts its quota, spots and cooldown | None that defeats it |
| **P-C** opening period | **Reject as worded; replace with the J-2 definition** | A pending pay rate raises the allowance early |
| **D3** Option B | **Ratify.** Scope: the credit-plan constructor, `resolve_base(as_of=)`, the J-2 period fix, and carrying allowance fields forward on engine saves. The rest of U1 and U4 is independent | None |

The alternative to P-A is a future-dated engine row. DOM-CLASS-003 already allows one, so it needs
no amendment, but it requires the FEAT-CLASS-005 repair in package §9.1 first. The P-A bullet is the
smaller change.

### Rulings requested

| ID | Question | Recommendation |
|---|---|---|
| R1 | May release-all take effect for an unclaimed seat, with only the money waiting? | Yes |
| R2 | Ratify P-A with the DOM-CLASS-003 bullet? | Yes |
| R3 | Replace P-C with the J-2 definition, scaling the allowance by actual days? | Yes. A 2-day period gets 2/7 of a week; a 58-day opening period gets 58/7 |
| R4 | Separate Ledger type for deposit returns? | Yes. Students still see "deposit returned" |
| R5 | Audit-register `job_contracts` and `job_contract_events`? | Yes |
| R6 | Where does "maximum contracts held" live, and what counts? | Beside the allowance on `economic_engine`, effective at once. Submitted work awaiting review does not count |
| R7 | Which version exports, and what if the destination has no allowance? | The version governing now; import postings hidden until an allowance is chosen |
| R8 | Correct SPEC-ECON-002's "apply immediately"? | Yes: no apply-now where the owning domain defines a boundary; saving again replaces the pending change |
| R9 | Hide earlier free text from a new claimant? | Yes. Contracts and money stay with the seat |
| P-B, D3 | As above | Ratify both |

### Readings PR 1 will use unless the owner objects

- A contract is a dated fact, not a running process, so INV-ARC-015 §VIII.2 ("Temporal processes
  MUST NOT span multiple class days") does not apply. DOM-JOB-001 cannot settle the meaning of an
  invariant by itself, so this needs the owner's agreement.
- The version governing the current cycle supplies every gate, including cooldown and quota. This
  follows from package §2.6, "edits govern from the next cycle".
- Release-all includes submitted work awaiting review. The confirmation page counts it separately.
- A teacher sees spots left, never a list or count of unclaimed holders (DOM-IDEN-002 §VIII).
- Deleting a student removes their contracts and may free a spot.

---

## 4. Proposed normative amendment inventory

**No `INV-*` document is amended.** Changes from package §12.2 are marked.

| Document | Existing authority | Why necessary | Smallest change | Implementation and verification |
|---|---|---|---|---|
| **DOM-JOB-001** (new) | DOM-CORE-000 §IV.3: one owning domain per table | No domain owns contracts | Two tables, lifecycle, pay period, J-1, J-6–J-8, J-14, encryption, R9 | Models, append-only triggers. Tests: every transition, class isolation, unclaimed and re-claimed seats |
| **FEAT-JOB-001** (new) | FEAT-CORE-000: mutation runs in a FEAT | None covers contracts | Commands, J-9 locks, J-16–J-21, sweep | FEAT and scheduler registration. Real concurrency tests: last spot, submit against deadline, retire against accept |
| **DOM-LED-001** INV-LED-017 | Unlisted types are unlawful | Three new types | Rows for `job_deposit`, `job_payout`, `job_deposit_return`; a return links to its deposit, never exceeds it, occurs once | CHECK, partial unique index, writer check, insurance deny-list. Tests: over-amount, second return, wrong seat |
| **DOM-POL-001A** | Schema appendix for Policies tables | `job_postings` needs a schema | Fields; J-10; P-B | Tests: pending edit, hide during a pending edit, type change refused |
| **DOM-CLASS-002** §V | DOM-CLASS-001 §VI: the engine stores only facts named here | Allowance and contract limit are unnamed | Name both | Columns, validators, carry-forward. Test: an unrelated engine save keeps them |
| **DOM-CLASS-003** §VII — **restored** | §VII states each domain's boundary | J-3 | One bullet: the Jobs allowance and its CWI bind at the start of the Jobs pay period; a later save is shown with its date | `resolve_base(as_of=)`. Tests: the J-2 histories, mid-period changes |
| **DOM-OPS-002** §5.4 — **restored, if R5** | §5.4 declares protected tables | J-5 | Two rows; sign a digest of free text | Emitter and verifier fields. Tests: tampering and deletion detected |
| **SPEC-ECON-002** §V — **added, if R8** | Pending-change controls | J-15 | One sentence | Page shows the pending value and date |
| **SPEC-ECON-003** §4.8, §4.9, §4.10, §8 | §9 forbids undocumented formulas | Payout reference, cooldown and **allowance formula** (J-11) are unlisted | New §4.10; one row each in §4.9 and §8; review-only in §4.8 | Tests: formula, rounding, short and long periods |
| **FEAT-CLASS-005** §XI — **restored, one clause** | Defines selectable rebalance rows | J-23 | Add Jobs beside insurance | Test: a Jobs row cannot be selected |
| **SPEC-ITR-001** §10.2, §10.3, §13.3.c | Six closed income categories | Payouts would count as teacher support | Add the category by type; exclude it from support; **"six" becomes "seven" in §10.3** | Tests for both; settle E-5 |
| **SPEC-LED-002** — **added** | Lists replay tuples per charge | Accepting a contract is a new charge | One tuple; no new fingerprint version | Test: changed terms under the same key are refused |
| **FEAT-LED-002** | Permits exact reversal | Teachers could reverse a deposit outside the contract | One sentence: Jobs types are refused | Guard in `reverse_transaction`. Test all three types |
| **SPEC-CLASS-001** §V, §VI, §VII — **widened** | Closed inventory | J-12 | Two groups, a date-and-time value, R7, opt-out not exported | Tests: old file still imports, past deadline, no allowance |
| **DOM-CORE-001, DOM-CORE-002, SOP-DOC-001** | Required registries | Unlisted domains, tables and documents are non-compliant | Entries only | Existing registry guards |
| **REF-TERM-001** | "Job Events" already means scheduler history | Two meanings of "job" | Define both | None |

**Still dropped:** INV-ARC-015 (with the reading in §3), DOM-CLASS-001, DOM-POL-001, FEAT-POL-001,
FEAT-ECON-001, FEAT-LED-000, FEAT-LED-003, FEAT-CLASS-009, FEAT-CLASS-010, MAP-CORE-001,
REF-TERM-002.

**SPEC-OPS-001 stays dropped only if R4 is accepted.** If deposit returns use `refund`, its §8.1 and
§8.2 contradict Jobs and need amending.

One reviewer also proposed amending FEAT-POL-001 for J-10. It is unnecessary: retiring each row of
a family is within "move the policy row to `RETIRED`".

---

**This table is reconciled with the December 23 rulings in §6.6.**

## 5. Not verified

- Every race and deadlock described here comes from reading the code.
- Callers of the engine save command were not checked for an existing class lock (J-7).
- Whether a payroll schedule change can skip the closing payday needs its own test.
- How FEATs outside the protected tables meet FEAT-CORE-000 §III.4 today was not established.

---

## 6. Focused findings after the owner's rulings

### 6.1 Allowance scaling (P-C)

**A 58-day opening period should not receive 58/7 weekly allowances at once.** The total is fair for
58 days, but the student could spend all of it on the first day, before earning anything.

One code fact limits the problem: a payroll change always takes effect on a payday
(`effective_date_for_new_setting`; DOM-CLASS-003 §VII). A change therefore never cuts a running period
short, and every period's length is known when it starts. The irregular stretch is always the one
**before a setting's first payday**.

Four rules were simulated on named cases and 3,000 random schedule histories, in weeks of allowance.
"Share of calendar" compares the total granted with the days that passed; 1.00 is neutral.

| Rule | 58-day opening, weekly pay | Largest single allowance | Share of calendar |
|---|---|---:|---|
| Actual days (earlier recommendation) | 8.29 at once | 9.86 | 1.00 |
| One full allowance per period | 1.00 for all 58 days | 4.43 | 0.46–1.38 |
| Actual days, at most one normal period | 1.00 for all 58 days | 4.43 | 0.43–1.00 |
| **Schedule-length steps (recommended)** | **1.00 each week** | **4.43** | **1.00** |

4.43 weeks is an ordinary 31-day month.

**Recommended rule.** An *allowance period* is one step of the payroll schedule. After the first payday,
steps run between paydays, as now. Before it, the same step length is counted forward from the date
the setting takes effect, and the last step ends at the first payday. Each step's allowance uses its
actual class-local days ÷ 7. Unused allowance does not carry over.

| Case | Result |
|---|---|
| Class set up long before instruction | Unused weeks lapse. At most one normal allowance is available on the first day of class |
| Extended break | Allowances lapse one at a time and cannot build up. The system does not know a break is happening, so a teacher who wants no work accepted hides the postings |
| Delayed first payday, class in session | Students get a normal weekly allowance each week. The two "one allowance" rules would starve them |
| Schedule change mid-period | Takes effect at the payday; the current period is untouched |
| Several changes in a row | Short steps get proportionally small allowances. The total never exceeds the calendar |
| Can a teacher inflate it by accident? | Not through schedule changes. "One full allowance per period" fails here, granting up to 38% extra |

This adds no calendar, cap or setting, and needs no SPEC-TIME-001 change because it only steps
forward. Accepted consequence: a step of two days gets 2/7 of a week, so a normally priced posting may
be unavailable for those two days.

### 6.2 Release-all and unclaimed seats

**There is a conflict if release-all writes to the seat.** DOM-IDEN-002 §VIII.1 says an unclaimed seat
"SHALL NOT be the subject of any economic event". Its examples include obligation assessment and
entitlement grants, which move no money. A release event on that seat's contract is the same kind of
act. The fix proposed in J-1 would have needed an identity amendment.

**Recommended instead: record one decision on the posting.** Jobs stores one append-only row per
posting family: class, family, instant, teacher seat, and audit lineage. A contract's released state is
derived from that row, just as DEFAULTED is derived from the deadline.

A contract is released if, at that instant, it was ACTIVE or RELEASE_REQUESTED and its deadline had not
passed.

| Owner condition | How it is met |
|---|---|
| Durable decision | One committed row, in the same transaction as the retirement |
| Deadline cannot turn it into a default | The release instant comes before the deadline and is checked first |
| No money while unclaimed | No row, event or Ledger entry names the unclaimed seat |
| Settlement after re-claim | The hourly sweep returns the deposit once `user_id` is set |
| Idempotent | One release per family, and one return per deposit, both enforced by unique indexes |

No amendment to DOM-IDEN-002 is needed. DOM-JOB-001 states that the subject of the decision is the
posting. It also simplifies locking: release-all writes no seat rows, so it needs only the teacher seat
and the ClassEconomy lock. The confirmation page never mentions unclaimed holders.

### 6.3 REVISION_REQUIRED during release-all

**Recommendation: protect it.**

- The student did submit work, and it was returned, not rejected. Their chance to be paid is still open.
- Closing it would create a bypass: return submitted work for revision, then release everyone.
- Leaving it open costs little. If the student does not resubmit by the deadline, the existing rule
  closes the contract with a full deposit return, the same money as a release.
- The cost to the teacher is that a resubmission may still arrive to review before the deadline.

RELEASE_REQUESTED needs no protection. It can only follow ACTIVE, so no work was submitted, and the
student asked to leave. It is released with a full return and does not count as a student-requested
release for eligibility.

### 6.4 Re-claimed seat privacy

**The identity lifecycle can tell one claim from the next, but not one person from another.** Unclaim
clears `user_id` and `claimed_at`, and may delete the old principal. INV-ARC-019 forbids keeping a
reference to it. So the system cannot know whether a re-claim is the same student.

| Option | Effect | Cost |
|---|---|---|
| **1. Compare with `claimed_at` (recommended)** | The student sees Jobs text only if it was written since the seat was last claimed | A student who re-claims their own seat no longer sees their earlier writing |
| 2. Stamp `claim_generation` on each event | Same result | New stored identity data for no gain |
| 3. Teacher confirms it is the same student | Returning student keeps their text | New step and new authority in the claim flow; a mistake exposes writing |
| 4. Keep the old principal's identity | Exact answer | Prohibited by INV-ARC-019 and the destruction rules |

Option 1 needs no storage or identity authority. `claimed_at` already exists, is set at every claim,
and already limits savings interest and rent. The rule covers submissions **and** teacher explanations,
which may describe the earlier work. Contract terms, status, deadline and money stay visible, because
they belong to the seat. A notice says earlier text is hidden and to ask the teacher.

The teacher still sees all of it for review, marked as written before the seat was last claimed,
because the roster now shows the new name.

### 6.5 Audit and destruction

> **Corrected later on December 23.** Three statements in this subsection are wrong or superseded:
> the public identifier cannot protect the digest, because it appears in URLs and logs; the unsigned
> `seat_id` must not be relied on; and Ledger registration alone does not cover the link between a
> deposit and its return. The tested design is in package §3.

**Correction to §4: registering the tables does not detect deletion.** The verifier starts from a row
and looks up its audit event, and the nightly check walks only the audit chain. A deleted Jobs row
leaves the chain intact and nothing reports it. Deleting a submission would still produce a default
unnoticed.

**The existing chain already holds the evidence.** Each protected write leaves a signed event with the
table, row key, chain position and `correlation_id`, which is indexed and signed. Jobs opens every
command under the contract's `correlation_id`. So one new Operations read can compare the signed
events for a contract with the rows that exist:

| Threat | Detected by |
|---|---|
| Altered event or contract | Existing payload digest |
| Deleted event, including the last one | Signed event with no matching row |
| Inserted event | Row with no lineage |
| Reordered events | Chain position |
| Changed deposit, payout or return | Existing `ledger_transaction` registration |

Every command that changes or settles a contract makes this comparison first. On a mismatch it refuses
and moves no money. The nightly check covers contracts nobody touches. This is a new read over the same
chain, not a second mechanism. As for payroll and attendance, the database also refuses to delete these
rows while their seat exists.

**Destruction.** Contracts and events cascade with the seat or class. The audit events stay, as they do
today for payroll and the Ledger, and hold no student text. One precaution is needed: a digest of short
text could be guessed. Each contract's random public identifier is therefore part of the signed payload
and is never copied into the audit event. When the rows go, the digest can no longer be tested.

**Limit.** If someone with direct database access deletes a whole contract, the check relies on the
audit event's `seat_id` to see that the seat still exists. That column is stored but not signed.
Someone able to alter it could hide the removal of a contract with no deposit. With a deposit, the
Ledger row remains as evidence.

### 6.6 Amendment inventory, reconciled

Changes to §4 only. "Waits" means the text cannot be final until that question in package §14 is
answered.

| Document | Change from §4 | Settled? |
|---|---|---|
| **DOM-JOB-001** | Adds the release decision table (6.2), submitted-work protection, contract limit states, privacy rule, allowance period | Waits: A–E, F–N |
| **FEAT-JOB-001** | Release-all takes only the teacher seat and ClassEconomy; every command makes the 6.5 comparison first | Waits: B, C, E, F, J, K |
| **DOM-OPS-002** §5.4, §6.2 | Three tables, not two; one new completeness read | Waits: B, E |
| **SPEC-ECON-003** §4.10 | Allowance period in 6.1 | Waits: A |
| **DOM-CLASS-003** §VII | Separates recorded from applicable, and names the allowance period | Waits: A |
| **DOM-CLASS-002** §V | Allowance and contract limit | Settled |
| **DOM-LED-001** INV-LED-017 | Three types with the protections in ruling 7 | Settled |
| **FEAT-LED-002**, **SPEC-LED-002** | As §4 | Settled |
| **DOM-POL-001A** | As §4 | Waits: H |
| **SPEC-ECON-002** §V | As §4, limited to the application boundary | Settled |
| **FEAT-CLASS-005** §XI | As §4 | Settled |
| **SPEC-ITR-001** | As §4, by type | Settled |
| **SPEC-CLASS-001** | As ruling 9 | Settled |
| **REF-TERM-001** | Also separates `job_deposit` from a transfer `deposit` | Settled |
| **DOM-CORE-001, DOM-CORE-002, SOP-DOC-001** | DOM-CORE-002 lists four new tables: `job_postings`, `job_contracts`, `job_contract_events` and the release decisions | Waits: B |

**Considered and not needed:** DOM-IDEN-002 and DOM-IDEN-005 (6.2, 6.4), SPEC-TIME-001 (6.1),
SPEC-OPS-001 (ruling 7), and every `INV-*` document.
