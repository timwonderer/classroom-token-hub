# DOM-JOB-001: Jobs Domain

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|------------------|---------|----------------|------------|-----------------|
| DOM-JOB-001 | 1.1 | 2026-12-27 | 1.0 | Constitutional |

---

## I. Purpose

This document defines the Jobs domain: classroom jobs that a teacher posts and a student accepts as a contract for a stated payout, with an optional deposit. It states what a contract is, how its state and outcome are determined, which limits govern acceptance, and what must be protected, kept private and destroyed.

It describes the target contract. No Jobs table, command or page exists at runtime until the implementation it governs is separately authorized.

---

## II. Scope

This document governs:

- job contracts, their events and the posting-family release decision;
- contract state, deadlines and outcomes;
- cycles, spots, allowance periods and every acceptance limit;
- visibility of the free text recorded on a contract;
- integrity and destruction of Jobs records.

It does not govern:

- posting definitions, which Policies stores (`DOM-POL-001`, `DOM-POL-001A` §V.G);
- money, balances or Ledger types (`DOM-LED-001`);
- the allowance percentage and contract limit settings (`DOM-CLASS-002` §V);
- pricing guidance and the allowance formula (`SPEC-ECON-003` §4.10);
- seat claim, unclaim and destruction (`DOM-IDEN-005`);
- command orchestration (`FEAT-JOB-001`).

There is no employment job, warning, quit penalty or ban. A scheduled background job is an unrelated Operations concept (`REF-TERM-001`).

---

## III. Authority Level

Constitutional (Tier 1). Subordinate to `INV-CORE-000`, `INV-CORE-001`, the `INV-ARC-*` invariants and `DOM-CORE-000`.

---

## IV. Dependencies

- `docs/INVARIANT/CORE/INV-CORE-000_CORE_INVARIANTS.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-015_TEMPORAL_MODEL_AND_BOUNDARY_ENFORCEMENT.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-016_LAWFUL_EXISTENCE_AND_AUDIT_LINEAGE.md`
- `docs/INVARIANT/ARCHITECTURE/INV-ARC-021_CROSS_DOMAIN_REFERENCE_AND_COORDINATION.md`
- `docs/DOMAIN/DOM-CORE-000_DOMAIN_FOUNDATION.md`
- `docs/DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md`
- `docs/SPEC/SPEC-ECON-003_ECONOMIC_ENGINE_CALCULATION_AND_REFERENCE_SPECIFICATION.md` (§4.10, incorporated)
- `docs/SPEC/SPEC-TIME-001_CANONICAL_TEMPORAL_RESOLVER.md` (incorporated)

These references create no DOM-to-DOM execution dependency. FEATs coordinate all runtime cross-domain access.

---

## V. Owned Truth

Jobs owns three tables. Each is class-scoped, append-only and audit-protected (§XII).

### V.1 `job_contracts`

One row per acceptance.

| Column | Meaning |
|---|---|
| `id` | Primary key |
| `public_id` | Random identifier for pages and URLs |
| `class_id` | Class boundary (FK, cascade) |
| `seat_id` | The student Seat that holds the contract (FK, cascade) |
| `posting_family_id` | The posting concept, stable across its versions |
| `policy_uuid` | The exact posting version accepted. A plain locator, not a foreign key (`INV-ARC-021` §V.7) |
| `cycle_start` | Class-local start date of the cycle; for a one-time posting, the class-local date its first version was recorded |
| `deadline_at` | The contract's deadline, fixed at acceptance |
| `accepted_at` | Acceptance instant |
| `no_release_acknowledged` | True when the student accepted after the release cutoff (§VIII.4) |
| `correlation_id` | Identifies every command and Ledger effect of this contract |
| `idempotency_key`, `lineage_event_id`, `lineage_token`, `lineage_version` | Command identity and audit linkage |

`UNIQUE(seat_id, posting_family_id, cycle_start)`. There is no status column, and no copy of a posting term. Terms are read from the exact `policy_uuid` (`DOM-POL-001` §VII, frozen by reference). A contract never moves to a later version.

### V.2 `job_contract_events`

One row per recorded action on a contract.

| Column | Meaning |
|---|---|
| `id`, `class_id`, `contract_id` | Identity and scope (FKs, cascade) |
| `event_number` | 1, 2, 3 … without gaps within the contract; `UNIQUE(contract_id, event_number)` |
| `event_type` | §VI.2 |
| `actor_seat_id` | The Seat that acted |
| `amount_cents` | The payout accepted, or the deposit returned; otherwise NULL |
| `body` | Submission text or teacher explanation, encrypted at rest (§XI); otherwise NULL |
| `text_nonce` | 32 random bytes, present exactly when `body` is present (§XII.3) |
| `occurred_at` | The instant the command decided on, read after its locks (`FEAT-JOB-001` §VI) |
| `correlation_id`, `idempotency_key`, `lineage_event_id`, `lineage_token`, `lineage_version` | As above |

Partial unique indexes allow at most one terminal event and at most one `DEPOSIT_REFUNDED` per contract.

### V.3 `job_posting_releases`

One row per posting family whose outstanding contracts a teacher released when retiring it (§IX).

| Column | Meaning |
|---|---|
| `posting_family_id` | Primary key: one decision per family. As the audited row key, it lets a deleted decision be found by family |
| `class_id` | Class boundary (FK, cascade) |
| `released_at` | The instant from which the decision has effect |
| `actor_seat_id` | The deciding teacher Seat |
| `correlation_id`, `idempotency_key`, `lineage_event_id`, `lineage_token`, `lineage_version` | As above |

The subject of this decision is the posting family. It names no student Seat and no contract.

### V.4 Derived, never stored

Contract state, cycles, spots left, allowance periods, allowance used, quotas, cooldowns, eligibility counts, guidance and warnings are computed on read. No cache of them is authoritative.

---

## VI. Contract State

### VI.1 Nature of a contract

A contract is a fact bounded by a deadline, like an obligation's due date. Nothing runs or accrues while it is open. It is not a temporal process that spans class days (`INV-ARC-015` §VIII.2).

### VI.2 Events

| Event | Actor | Terminal | Explanation |
|---|---|:---:|---|
| `SUBMITTED` | Student | No | Submission text, required |
| `RETURNED` | Teacher | No | Required |
| `ACCEPTED` | Teacher | Yes | Required when the payout is reduced |
| `REJECTED` | Teacher | Yes | Required |
| `RELEASE_REQUESTED` | Student | No | None |
| `RELEASE_WITHDRAWN` | Student | No | None |
| `RELEASE_ADJUDICATED` | Teacher | Yes | Required when any of the deposit is withheld |
| `TEACHER_RELEASED` | Teacher | Yes | Required from SUBMITTED or REVISION_REQUIRED |
| `DEPOSIT_REFUNDED` | Teacher | No | Optional |

Outcomes produced by a deadline or by a release decision have no event. They follow from the rows and the time.

### VI.3 Derivation

The state at instant *t* counts only events recorded at or before *t*. It is the first rule that matches:

1. A terminal event exists: COMPLETED (`ACCEPTED`), REJECTED, or RELEASED.
2. A release decision exists with `released_at` ≤ *t*, `released_at` is before the deadline, and at `released_at` the contract was ACTIVE or RELEASE_REQUESTED: RELEASED.
3. The latest of `SUBMITTED` and `RETURNED` is `SUBMITTED`: SUBMITTED.
4. The latest of them is `RETURNED`: REVISION_REQUIRED before the deadline, LAPSED from the deadline.
5. A release request is not withdrawn: RELEASE_REQUESTED before the deadline, RELEASED from the deadline.
6. Otherwise: ACTIVE before the deadline, DEFAULTED from the deadline.

A deadline is half-open: an action at the deadline instant is late.

### VI.4 Transitions and money

| From | Action | Result | Money |
|---|---|---|---|
| ACTIVE | Student submits | SUBMITTED | None |
| SUBMITTED | Teacher accepts in full | COMPLETED | Full payout; full deposit return |
| SUBMITTED | Teacher accepts at a reduced payout | COMPLETED | Reduced payout; full deposit return |
| SUBMITTED | Teacher rejects | REJECTED | No payout; deposit forfeited |
| SUBMITTED | Teacher returns it, before the deadline only | REVISION_REQUIRED | None |
| REVISION_REQUIRED | Student resubmits before the deadline | SUBMITTED | None |
| REVISION_REQUIRED | Deadline passes | LAPSED; not a default | No payout; full deposit return |
| ACTIVE | Student requests release before the cutoff | RELEASE_REQUESTED | None |
| RELEASE_REQUESTED | Student withdraws the request | ACTIVE, same deadline | None |
| RELEASE_REQUESTED | Teacher adjudicates before the deadline | RELEASED | Full, partial or no deposit return |
| RELEASE_REQUESTED | Deadline passes | RELEASED | Full deposit return |
| ACTIVE | Deadline passes | DEFAULTED | Deposit forfeited; no second debit |
| ACTIVE, RELEASE_REQUESTED, SUBMITTED, REVISION_REQUIRED | Teacher releases this one contract | RELEASED | No payout; full deposit return |
| ACTIVE, RELEASE_REQUESTED | Teacher retires the posting and releases its contracts (§IX) | RELEASED | No payout; full deposit return |
| DEFAULTED, REJECTED | Teacher refunds the deposit, once | State unchanged | Full deposit return |

Every other combination is refused. In particular:

- A Side Gig offers no student release.
- Withdrawing is the student's only action while a release request is pending.
- A submission made in time waits for review without limit. Its deposit stays held until review.
- After the deadline, submitted work may only be accepted, rejected or released.
- A release request made before the cutoff stays valid whenever the teacher opens it.
- A partial deposit return exists only through `RELEASE_ADJUDICATED`.
- A teacher's delay never costs the student money.

### VI.5 Individual teacher release

Releasing a SUBMITTED or REVISION_REQUIRED contract without pay is an explicit decision about that one contract. It requires a written explanation, returns the whole deposit, keeps the full history, and does not count as a student-requested release. No bulk action has this power.

### VI.6 Hard limits

- Advertised payout: at least $1.00.
- Deposit: $0.00, or at least $1.00 and at most the advertised payout.
- Partial deposit return: at least $1.00 and less than the deposit.
- Reduced payout: at least $1.00 and less than the advertised payout.

---

## VII. Periods

### VII.1 Cycles

The posting's job type fixes its cycle: `SIDE_GIG` the class day, `PART_TIME` the class-local Monday–Sunday week, `SPECIAL_PROJECT` the class-local calendar month. A repeating posting's contracts are due at the end of the cycle in which they were accepted. A one-time posting has one cycle and a teacher-selected deadline.

A repeating cycle is governed by the latest version recorded at or before the cycle started, or by the first version if none was. A one-time posting is governed by its latest version. The governing version supplies every gate, quota and cooldown included. An edit never rewrites an accepted contract and never resets a limit already consumed.

Editing a one-time posting's deadline does not start a new cycle: the student's one acceptance and the spots already used still count.

### VII.2 Allowance periods

Allowance periods divide class time without gap or overlap. They come only from the payroll setting in force (`DOM-POL-001` §VI.2):

1. From the setting's first payday, each period runs from one scheduled payday to the next.
2. Before its first payday, periods run forward from the setting's effective date in steps of its pay schedule. The last step ends at the first payday.
3. A period is limited to the time its payroll setting is in force.

A manual, late or missed payroll run moves no boundary. Boundaries are computed forward from an anchor (`SPEC-TIME-001` §IX.12). The teacher configures nothing for them, and the system does not know whether school is in session.

Unused allowance does not carry over. A short period has a proportionally small allowance, so a normally priced posting may be unaffordable during it.

### VII.3 What binds at a period's start

An allowance period uses the allowance setting and CWI in force at the later of the period's start and the instant the class first chose an allowance. A setting recorded later in the period applies from the next one. The page shows it with the date it applies.

The maximum number of contracts held is different: a change applies to the next acceptance attempt (§VIII.2).

---

## VIII. Acceptance

### VIII.1 Gates

An acceptance succeeds only when every gate passes, evaluated under the locks of `FEAT-JOB-001` §VI:

1. Jobs is enabled for the class and the class has chosen an allowance or "no limit".
2. The student's Seat is claimed.
3. The posting is available and its deadline has not passed.
4. A spot is left in the current cycle.
5. The Seat has not accepted this posting in this cycle.
6. The Seat holds fewer contracts than the class maximum, if one is set.
7. The nominal payout fits the allowance left in the current allowance period.
8. The posting's acceptance quota for the current allowance period is not used up.
9. The posting's cooldown has passed.
10. The posting's eligibility conditions are met.
11. The student has acknowledged a closed release window, when it applies.
12. The deposit is affordable (§X.2).

The page names the gate that blocks acceptance, in words.

### VIII.2 What each limit counts

- **Spots:** every contract accepted in the cycle, whatever became of it. Spots do not return within a cycle. Contracts on unclaimed Seats count.
- **Contracts held:** ACTIVE and REVISION_REQUIRED only. A lower maximum never closes a contract; the student cannot accept another until below it.
- **Allowance:** the advertised payout of contracts accepted in the allowance period. No outcome restores it.
- **Quota:** contracts of this posting family accepted in the allowance period. No outcome restores it.
- **Cooldown:** full cycles after the cycle of acceptance. One-time postings have none. A weekly posting with a two-cycle cooldown accepted in week 1 is available again in week 4.
- **Eligibility:** fewer than X rejected contracts, fewer than Y qualifying releases, or both, among contracts the Seat accepted in the current allowance period. A qualifying release is a student's request that the teacher adjudicated. A withdrawn request, an automatic release, a teacher release and a posting-family release do not count.

A late decision belongs to the period in which its contract was accepted. It never restricts a later period.

### VIII.3 Destruction exception

Destroying a student Seat destroys its contracts and may free a spot in the current cycle. No tombstone, counter or other record is kept to preserve the spot.

### VIII.4 Late acceptance

After the release cutoff a student may still accept until the deadline, after acknowledging for that acceptance that release is no longer possible, that the deadline is unchanged, and that the deposit is at risk.

### VIII.5 Availability shown to a teacher

"Spots left" is accurate and counts contracts held by unclaimed Seats. The page does not say that such contracts exist, how many there are, or whose they are.

---

## IX. Retiring a Posting

Retirement stops new acceptances. The teacher chooses one of two modes when retiring:

- **Drain:** existing contracts continue under their terms.
- **Release:** Jobs also records one release decision for the posting family.

The choice is final. A drained posting cannot be released as a family later; its contracts may still be released one at a time (§VI.4, §VI.5).

The release decision:

1. commits in the same transaction as the retirement;
2. takes effect at `released_at`, which is authoritative and earlier than any later deadline;
3. releases every contract that was ACTIVE or RELEASE_REQUESTED at that instant and not past its deadline, with a full deposit return and no payout;
4. leaves every outcome already established unchanged, including a default whose deadline had passed;
5. never closes SUBMITTED or REVISION_REQUIRED work, which continues under its accepted terms and deadline;
6. holds whatever the claim state of a contract's Seat, then or later;
7. moves no money itself.

A contract returned for revision before the release therefore keeps its right to resubmit. If it is not resubmitted by its deadline, it lapses with a full deposit return.

A posting row that a contract references is never physically deleted (`DOM-POL-001` §IX).

---

## X. Money

### X.1 Ledger effects

Ledger owns every monetary fact. Jobs records what is owed and why; FEATs compose the posting.

| Effect | Ledger type | Rule |
|---|---|---|
| Deposit paid at acceptance | `job_deposit` | A $0.00 deposit writes no Ledger row |
| Payout | `job_payout` | At most one per contract; the amount equals the `ACCEPTED` event's amount |
| Deposit returned | `job_deposit_return` | At most one per deposit; never more than the deposit |

Forfeiture is not a second debit. A posting title or explanation is never copied into a Ledger description.

### X.2 Funding a deposit

A deposit follows `SPEC-ECON-003` §4.5.1.1A: when overdraft protection is on, savings may cover the whole shortfall. If checking would still end below zero, acceptance is refused before any financial or contract write.

### X.3 When a deposit is returned

A teacher command that ends a contract posts whatever deposit return §VI.4 gives in the same transaction. That decision is final: when it returns part or none of the deposit, nothing further is due. A return that falls due through a deadline or a release decision is posted by the scheduled settlement command (`FEAT-JOB-001` §VIII), normally within an hour. The outcome itself is final at once. Pages show the outcome and a pending return as two separate facts.

No other command posts a due return, and a refused command moves no money.

### X.4 Unclaimed Seats

While a Seat is unclaimed (`DOM-IDEN-002` §VIII):

- no command acts on its contracts, no event names it, and no money moves;
- its contracts do not appear in teacher lists, counts or history;
- deadlines and release decisions keep their effect.

A due return is posted once after the Seat is claimed again.

### X.5 Disabling Jobs

Disabling the feature stops new postings and new acceptances only (`DOM-CLASS-001` §IX). Submission, revision, review, release, return, payout and settlement continue for existing contracts. Settlement runs for every class, whether or not Jobs is enabled there.

---

## XI. Free Text and Privacy

1. Submission text and teacher explanations are encrypted at rest. Encryption does not classify them as PII and does not add them to an inventory under `INV-ARC-018`.
2. A student surface receives the text of an event only when `occurred_at` is at or after the Seat's current `claimed_at`. This covers submissions and teacher explanations alike.
3. The rule is enforced by the domain read that returns Jobs text to students. A page or template cannot be the only place that applies it.
4. Terms, deadlines, state, outcomes and money belong to the Seat and stay visible to whoever holds it.
5. Where text is withheld, the student page says that text from before the Seat was claimed is not shown and to ask the teacher. It does not say, or imply, whether someone else held the Seat.
6. The class teacher keeps access to all of it. Text from before the current claim is labelled as such.

The system does not try to recognise a returning student. It stores no claim generation, principal reference, verification step or cross-class link for this purpose (`INV-ARC-019`).

---

## XII. Integrity

### XII.1 Protected records

`job_contracts`, `job_contract_events` and `job_posting_releases` are registered in `DOM-OPS-002` §5.4, together with the Policies table `job_postings`. Creation lineage is mandatory: the database refuses to commit a row without it, refuses UPDATE (except a posting's `availability_state`), and refuses DELETE outside Seat or class destruction.

### XII.2 Transaction-time validation

After authority and locking, the FEAT validates class and Seat scope, lifecycle
eligibility, the exact accepted policy version, and correlation-based consistency
of the participating records, as applicable to the command. Jobs validates
contract obligations. Ledger validates monetary provenance, reconciles balances
and enforces applicable funding constraints through its canonical path. Commands
enforce idempotency and commit domain writes, Ledger effects and audit emission
atomically. A business or monetary mismatch refuses the write.

The December 27 owner ruling supersedes the Jobs admission rule added in
PR #2014. Operations verifies historical lineage and completeness in the
scheduled check (DOM-OPS-002 §6.2D and §6.3). Jobs admission requires neither a
full-chain nor a contract-scoped historical cryptographic check. Detected
integrity violations follow existing Operations incident handling.

### XII.3 Digest protection

The audit digest is not keyed, so a digest of short text can be tested by guessing. `text_nonce` prevents that. It protects submissions and teacher explanations, and also posting text, because a teacher can name a student in a posting:

- it is generated at random for each event that has text and for each posting version, and is part of the signed payload;
- it exists only in that row;
- it is never shown, logged, exported, placed in a URL, or copied to an idempotency key, a correlation identifier, a Ledger row or an audit envelope.

No existing identifier may take its place, because contract, event, posting family, correlation, lineage and public identifiers can all survive elsewhere. When the row is destroyed, the nonce goes with it and the digest can no longer be tested.

### XII.4 Money provenance

The deposit, payout and return of a contract are tied together only through fields the Ledger signature already covers:

- all three carry the contract's `correlation_id`;
- the deposit's command key is `job-deposit:<contract id>`;
- the payout's command key is `job-payout:<contract id>`;
- the return's command key is `job-return:<contract id>:<deposit transaction id>`.

Every deposit, payout and return must carry the contract's `class_id`, and both its `seat_id` and its signed `target_seat_id` must equal the contract's Seat. Balances are read by `seat_id`, which the signature does not cover, so a row whose two Seats differ is a mismatch.

A return is valid only if the deposit named in its signed key exists, matches the return's class, target Seat and account, and is at least as large, and if the return's `original_transaction_id` names that same deposit. A payout is valid only if it equals the signed `ACCEPTED` amount. A contract has exactly one deposit effect, for the posting's stated deposit, or none when that is $0.00. An unsigned column alone is never evidence.

---

## XIII. Destruction

Contracts and events are destroyed with their Seat. All Jobs records are destroyed with their class. The destroying command records signed destruction evidence first (`DOM-OPS-002` §2.6).

Audit events remain, as they do for payroll and the Ledger. They hold no student text, no principal identity and nothing from which either can be recovered. The evidence exists to tell lawful destruction from unauthorized deletion. It is not a record of consumed spots and nothing may use it as one.

---

## XIV. Invariants

- **INV-JOB-001:** Every Jobs read and write is scoped by `class_id`.
- **INV-JOB-002:** Contract state is derived. No stored status exists.
- **INV-JOB-003:** The deadline and the release decision fix an outcome, however late it is processed.
- **INV-JOB-004:** Submitted or returned work is never closed without pay by a bulk action.
- **INV-JOB-005:** A deposit is returned at most once and never exceeds what was paid.
- **INV-JOB-006:** Accepted terms never change.
- **INV-JOB-007:** No Jobs money moves for an unclaimed Seat.
- **INV-JOB-008:** No student surface exposes text recorded before the current claim.
- **INV-JOB-009:** A Jobs command moves money only when the participating records and Ledger effects satisfy §§XII.2 and XII.4.

---

## XV. Amendment

Revisions to this document must increment the version number, update the effective date and remain consistent with `INV-CORE-000`, `DOM-LED-001` and `DOM-OPS-002`.

### Change Notes

**1.0 (2026-12-23)** establishes the Jobs domain under the owner rulings of 2026-12-23 and 2026-12-26.

**1.1 (2026-12-27)** applies the owner ruling separating Jobs transaction-time validation from scheduled historical integrity verification.
