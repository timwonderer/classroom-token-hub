# FEAT-JOB-001: Job Contract Lifecycle

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
| :--- | :--- | :--- | :--- | :--- |
| FEAT-JOB-001 | 1.1 | 2026-12-27 | 1.0 | Normative |

---

## I. Purpose

This FEAT is the execution identity for every change to a job contract: acceptance, student and teacher actions, retirement with release, and the settlement of deposits that fall due.

It describes the target contract. No runtime executor exists until implementation is separately authorized.

## II. Scope

In scope: the commands in §VII and the settlement command in §VIII.

Out of scope: authoring, editing, hiding, or draining a posting (`FEAT-POL-001`); the allowance and contract-limit settings (`FEAT-CLASS-005`); enabling Jobs (`FEAT-CLASS-004`); Seat and class destruction (`FEAT-IDEN-006`, `FEAT-CLASS-006`, `FEAT-IDEN-007`).

## III. Authority Level

Normative; subordinate to `INV-CORE-000`, `FEAT-CORE-000`, `DOM-JOB-001`, `DOM-LED-001`, `DOM-POL-001`, `DOM-CLASS-002` and `DOM-OPS-002`.

## IV. Dependencies

- `docs/FEATURE-EXECUTION/FEAT-CORE-000_FEATURE_EXECUTION_CONSTITUTIONAL_DIRECTIVE.md`
- `docs/DOMAIN/DOM-JOB-001_JOBS_DOMAIN.md`
- `docs/DOMAIN/DOM-LED-001_LEDGER_DOMAIN.md` (INV-LED-015, INV-LED-016, INV-LED-017)
- `docs/DOMAIN/DOM-OPS-002_AUDIT_LINEAGE_INTEGRITY.md` (§6.1, §6.2D)
- `docs/FEATURE-EXECUTION/FEAT-LED-000_CANONICAL_MONETARY_RESOLUTION_WORKFLOW.md`
- `docs/SPEC/SPEC-LED-002_COMMAND_IDEMPOTENCY_RESERVATION_AND_ENFORCEMENT.md`

## V. Authority

Jobs owns contracts, events and release decisions. Policies owns posting versions and their availability. Ledger owns every posting and balance. Class Configuration owns the allowance, the contract limit and the overdraft-protection directive. The Economic Engine owns CWI and the allowance formula. Operations owns audit evidence. This FEAT composes them in one context and calls no other FEAT.

## VI. Execution Rules

### 1. Locks

| Command | Locks, in order |
|---|---|
| Student command | own Seat → ClassEconomy → contract |
| Teacher command on one contract | student Seat and teacher Seat, ascending → ClassEconomy → contract |
| Settlement of one contract | student Seat and class teacher Seat, ascending → ClassEconomy → contract |
| Retire and release | teacher Seat → ClassEconomy |

Acceptance has no contract row to lock. It takes the first two locks even when the deposit is $0.00, and before it reads any gate. Retirement in either mode takes the ClassEconomy lock, so no acceptance can follow it unseen.

### 2. One clock reading

A command reads the canonical time once, after it holds its locks. That instant decides every deadline, cutoff, cycle and period, and is stored as `accepted_at`, `occurred_at` or `released_at`. Saves of the allowance and of a posting version follow the same order.

### 3. Correlation

Acceptance mints the contract's `correlation_id`. Every later command on that contract, settlement included, runs under it. Retire and release has its own.

### 4. Transaction-time validation

Use the owning domains to apply DOM-JOB-001 §XII.2 before writing. Resolve the
exact posting version in class scope and validate its contract binding for
existing contracts. Resolve current lifecycle state and validate participating
records and Ledger effects under the command's locks. Operations verifies
historical evidence through the scheduled check.

### 5. Idempotency

| Command | Key |
|---|---|
| Accept | `job-deposit:<contract id>` for the Ledger effect; the acceptance itself is unique on Seat, posting family and cycle |
| Contract action | contract id, action and the `event_number` the page was built from |
| Payout, return | `DOM-JOB-001` §XII.4 |
| Retire and release | posting family |

**Retries come first.** After authority and locking, and before any gate, funding, state or staleness check, a command looks for its own accepted result within its class and Seat:

- **Accept:** the Seat's contract for this posting family and the cycle start the student confirmed. The request's cycle start only finds an existing contract; it never selects the cycle of a new one.
- **Contract action:** the event of that contract recorded under the same key.
- **Retire and release:** the family's release decision.

When one exists and the request matches it, the command returns that result and writes nothing. Acceptance compares the posting version and the late-acceptance acknowledgment; an action compares its amount and text. When the request differs, it is refused as a changed command. When none exists, the command continues, and an action built from an outdated `event_number` is refused as stale.

Keys contain numeric or random identifiers only. They never contain a title, text, name or nonce.

### 6. Refusals

A refusal writes nothing. When the database aborts a command because of a lock conflict, the page says that nothing was saved and to try again.

## VII. Commands

### 1. Accept a posting (student)

1. Resolve the student's canonical context. The posting comes from the request; the class and Seat never do.
2. Take the locks and the instant.
3. Return the existing contract if this is a retry (§VI.5).
4. Resolve the version governing the current cycle and evaluate every gate in `DOM-JOB-001` §VIII.1.
5. Compare the terms the student confirmed (version, cycle start, deadline, deposit, closed release window) with the resolved ones. On a difference, refuse and show the current terms.
6. Resolve the deposit under `DOM-JOB-001` §X.2. Refuse if it is not affordable.
7. Insert the contract, post the `job_deposit` with any savings transfer unless the deposit is $0.00, and emit audit evidence.

### 2. Student actions

Submit, resubmit, request release, withdraw the request. Each is allowed only from the state given in `DOM-JOB-001` §VI.4, on the student's own contract.

### 3. Teacher actions

Accept in full or reduced, reject, return for revision, adjudicate a release, release one contract, refund a deposit. Each:

- verifies that the teacher owns the class and that the contract's Seat is claimed;
- is allowed only from the state given in `DOM-JOB-001` §VI.4;
- requires the explanation listed in `DOM-JOB-001` §VI.2;
- appends one event and, in the same transaction, posts any payout and any deposit return.

### 4. Retire a posting and release its contracts (teacher)

1. Take the locks and the instant.
2. Through the Policies command, retire every selectable version of the family.
3. Insert the release decision and emit audit evidence.

It writes no student Seat, contract, contract event or Ledger row. The confirmation page states how many visible contracts will be released and how many will stay open for review or revision. It does not mention contracts on unclaimed Seats.

## VIII. Settlement

A scheduled job runs hourly. It lists the classes, whether or not Jobs is enabled there, and dispatches each one separately. Within one `class_id` it selects contracts with a deposit whose derived state is RELEASED or LAPSED, that have no terminal event and that have no `job_deposit_return`, on claimed Seats. No query reads contracts across classes.

Each contract is settled in its own FEAT transaction: take the locks, read the clock, validate the participating domain and Ledger records, check every selection condition again, and post the full deposit return with `mechanism = SYSTEM`. One failure does not stop the others. Report failures without student or class details.

A terminal event means a teacher's command already decided the deposit in its own transaction. Settlement never adds to that decision, including when the teacher returned nothing.

Settlement appends no contract event. It never changes an outcome.

## IX. Ledger Composition

- Every effect goes through the Ledger resolve-and-apply path of `FEAT-LED-000`. There is no other posting path.
- `mechanism` follows `INV-LED-016`: `SELF` for a deposit, `TEACHER` for a payout and for a return caused by a teacher's decision on that contract, `SYSTEM` for settlement.
- A return names its deposit in `original_transaction_id`, records its `compensation_subtype`, and carries no recovery locator.
- A payout has no original transaction.

## X. Audit

Each inserted Jobs row is emitted once through `audit_protected()` before commit. A failed emission rolls back the whole command.

## XI. Acceptance Requirements

Implementation is complete only when tests on PostgreSQL show:

- the last spot, a double accept, two postings accepted at once, accept against retire, submit against the deadline, and a teacher action against settlement each have one lawful outcome;
- every refused command leaves contracts, events, balances and Ledger rows unchanged;
- commands refuse invalid scope, policy bindings and monetary effects under the owning domains' rules;
- unrelated audit-chain length and concurrent lawful audit activity do not cause historical proof denials at command admission;
- the scheduled check detects altered, inserted, deleted and reordered records and incorrect monetary effects;
- lawful Seat and class destruction raise no alarm, and an unlawful deletion afterwards still does;
- every structural guard ships with a mutation proof (`SOP-TEST-003` §IX.A).

## XII. Amendment

Increment the version and effective date, identify superseded rules, and preserve the governing INV and DOM hierarchy.

### Change Notes

**1.0 (2026-12-23)** establishes the contract under the owner rulings of 2026-12-23.

**1.1 (2026-12-27)** applies the owner ruling separating Jobs transaction-time validation from scheduled historical integrity verification.
