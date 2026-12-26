# FEAT-IDEN-006 — Provision Student Seat in Existing Class

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-006 | 1.1 | 2026-12-23 | 1.0 | Normative |

## Contract

Student roster upload/paste-grid provisioning is an IDENTITY operation. It
creates an unclaimed student `Seat` and its `IdentityProfile` inside an
already-created class. Class creation is a separate CLASS operation.

The FEAT requires canonical teacher context scoped to the existing class and
explicit `correlation_id` and `idempotency_key` metadata. It validates teacher
ownership and class scope before the atomic seat/profile mutation.

## Boundary

Routes may collect roster input and resolve the existing `class_id`, but they
must not create seats or profiles inline. `FEAT-CLASS-002` owns class-boundary
modification; `FEAT-IDEN-006` owns identity seat provisioning.

Authority: DOM-IDEN-007, DOM-CLASS-001, SOP-DEV-002.


## Shared membership serialization

For teacher-driven membership changes, lock and refresh the teacher User
first. Lock the complete set of existing affected Seats, including namesakes
whose codes may change, in ascending Seat-ID order with class_id scope, then
the Class. For a new Seat alone, serialize on the parent before insertion.
Recheck the current session, role, teacher Seat, class ownership, selection,
binding, claim generation and terminal consequence after waits. An incomplete
or changed plan aborts. Never extend a locked set out of order.

Authenticated student binding locks the complete relevant existing Seat set
ascending, then Class, then the current student User. Recheck current session,
eligibility, claim evidence, vacancy and absence of a duplicate membership.
Initial claim follows FEAT-IDEN-002. Neither requires a fabricated teacher.

For detachment or removal, lock and refresh all potentially affected student
Users in ascending User-ID order after Seats and Classes, before any writes,
including implicit pointer changes. Derive candidates from original bindings
under lock, never from a provisional absence check. Account for implicit
active-pointer SET NULL writes and refuse inconsistent scope before cascading.
Include each candidate
once across the entire command. Recheck bindings before mutation. Refuse
unexpected principal roles rather than treating a teacher as an orphan.
Hold locks through completion. After applying all planned removals, use a
fresh authoritative read of surviving associations and ownership under those
User locks before deleting any orphan. Do not lock additional surviving Seats
from this position. A stale snapshot cannot authorize the decision.
Apply this rule also to FEAT-CLASS-006 and FEAT-IDEN-007. Concurrent binding
and removal must serialize on the same User. Enforce SPEC-IDEN-001 erasure
under lifecycle locks before destroying each affected owner.

## Additive roster import (2026-09-15)

Each accepted upload row provisions a NEW unclaimed Seat and IdentityProfile.
Do not match, skip, or merge rows into existing seats by name, regardless of
claim status. In particular, names matching a claimed student are new
provisioning requests. Every unclaimed Seat sharing a claim name must remain
independently claimable: under the class lock, the system (never the teacher)
assigns distinct claim deduplication codes to each new row in such a group and
to any existing unclaimed namesake that lacks a unique code. Import changes no
field of an existing Seat other than that code and its derived roster fingerprint. Validate the whole batch before writing; all
accepted rows and code assignments commit in one FEAT transaction. This additive import
is distinct from actor_public_id-based modification of an exported roster under
FEAT-CLASS-002. Notes are passed to the encrypted profile field.


## Roster removal and terminal consequences (2026-09-15, amended 2026-09-17)

Teacher-authorized deletion uses the active canonical class and explicit student
Seat IDs; cross-class, teacher-seat, missing, or malformed selections fail closed.
One transaction applies shared membership serialization and verifies the current roster. The
confirmation phrase must match the current consequence, including deletion of
the class and teacher account when their final student/class is removed.
Delete physically destroys the Seat; it is not an implicit Unclaim operation.
Before deleting a Seat that holds job contracts, emit the evidence required by
`DOM-OPS-002` §2.6 in the same transaction. Failure to emit rolls back the removal.

**This FEAT owns roster removal only** — the case in which the seats go and the
class universe survives. It does not own the terminal consequences. Emptying the
final roster destroys the class universe, which `FEAT-CLASS-006` owns; doing so
to the principal's final class destroys the principal, which `FEAT-IDEN-007`
owns. The route dispatches to the owning FEAT before that FEAT opens, so exactly
one FEAT executes per request (INV-ARC-000 §VIII.2) and the FEAT recorded in
`feat_code` is the one whose contract covers what was destroyed.

The dispatching preview holds no lock and authorizes nothing; it selects the
FEAT. The selected executor acquires the ordered lifecycle locks, re-derives the
plan, and **fails closed** if the terminal scope has changed since the preview
(DOM-CLASS-001 §Terminal Roster Deletion). A narrower FEAT must never perform a
wider destruction than its contract covers.

Amended 2026-09-17. The previous wording had this FEAT "compose Identity removal
or class/account destruction as appropriate", which attributed class-universe and
principal destruction to a MED-blast-radius provisioning FEAT and left the HIGH
idempotency discipline of `FEAT-IDEN-007` and `FEAT-CLASS-006` inapplicable to
the most destructive operation in the system. The three consequences are mutually
exclusive, so routing by scope still yields one envelope per request and keeps
destruction atomic.

## Explicit Unclaim (2026-09-15)

Under INV-ARC-019 and DOM-IDEN-005, a teacher may explicitly Unclaim one claimed
student Seat in the active owned class. This is separate from Delete. Require
fresh first/last claim names, explicit confirmation, and the Seat's displayed
claim generation. Reject malformed input, stale generation, already-unclaimed
Seats, teacher Seats, and foreign-class Seats without mutation. Duplicate unclaimed
names must remain independently claimable: under the class lock, the system (never
the teacher) assigns distinct claim deduplication codes to the unclaimed Seat and any
unclaimed namesake lacking a unique code, exactly as additive import does.

One FEAT transaction applies shared membership serialization and writes
only Identity state; clears the binding and claimed_at; increments claim_generation; writes the
entered names to BOTH the seat claim hashes/fingerprint (with any code system-assigned) AND the
IdentityProfile display name, so the roster shows the name the Seat is claimable under (DOM-IDEN-005
§Explicit Unclaim); preserves encrypted notes and every Seat-owned fact; and clears that principal's
active context when it points at the detached Seat.

Revoke this Seat’s outstanding teacher-recovery code without rerolling recipients; preserve accepted
class confirmation and any remaining selected recipient. Delete the old User only if no surviving
Seat/class ownership remains. Preserve Seat/public_id/class_id, profile notes, balances,
transactions, attendance, items, support records, and other Seat-owned facts. The profile's display
name is the one field the entered names replace; everything else on the profile survives.

Unclaim does not invoke last-student deletion.

Initial claim verification must capture the server-stored claim_generation in the
signed onboarding session. Credential completion rechecks it under the class/Seat
lock; missing/stale generations fail closed. Authenticated binding revalidates the
live principal and claim material under the same class lock. A new claimant uses
the ordinary claim flow; an existing account uses authenticated class binding.

## Amendment

**v1.1 · 2026-12-23.** Record signed destruction evidence for job contracts before Seat deletion (`DOM-OPS-002` v1.18). Unclaim is unchanged.

**Ratified v1.0 · 2026-12-16 · #1972.** Register the existing roster contract and align membership writers and removals.
