# FEAT-IDEN-007 — Teacher Account Destruction

| Reference Number | Version | Effective Date | Supersedes | Authority Level |
|---|---|---|---|---|
| FEAT-IDEN-007 | 1.4 | 2026-12-23 | 1.3 | Normative |

## Contract

Terminal destruction of a teacher principal. The command destroys the `users`
row together with everything that principal owns: every class universe it holds
(`ClassEconomy` and all class-scoped records), the teacher-scoped settings,
activity, audit, rent, insurance, issue, store, and recovery/credential rows,
and any student seats left orphaned by those class teardowns.

Blast radius: **HIGH**. The operation is irreversible and removes otherwise
immutable economic history, which is lawful only under the terminal-destruction
lifecycle exception (INV-CORE-000 §III.5). The class-scope teardown sets
`cth.class_universe_destroying` for exactly that reason.

Manual destruction requires authenticated principal context, the existing explicit
destruction confirmation/step-up, and independent correlation/idempotency metadata.
The target is that authenticated principal alone; active classroom selection is not
required and must not be fabricated. The scheduled lifecycle entry derives a principal-only target
from the locked retention-policy check below; it does not fabricate a logged-in
teacher session.

## Authority resolution

Manual deletion authority comes from the authenticated principal context and explicit confirmation/step-up alone (INV-CORE-000 §III.4).
No display name, username, join code, public identifier, or any other
form-supplied value participates in resolving the destruction target. Display
values reaching this surface exist only to render the human-readable
confirmation phrase; they never select, switch, or authorize a target.

## Composition

One FEAT executes per request (INV-ARC-000 §VIII.2, INV-ARC-021 §V.2). This FEAT
therefore composes **domain commands**, never other FEATs:

- per-class teardown calls the plain `_destroy_class_scope_rows` command, not the
  `FEAT-CLASS-006` envelope `_hard_delete_class_scope`, and emits the evidence of
  `DOM-OPS-002` §2.6 for each class first;
- account-level teardown calls the `_delete_teacher_*` commands and
  `delete_admin_account_rows` directly.

One local transaction covers authorization rechecks, authentication revocation,
supersession, all class and principal destruction and mandatory audit. No
intermediate commit, provider work or separate continuation is permitted.

`FEAT-CLASS-006` is the entry point for destroying **one** class while the
owning account survives. The two entry points are not interchangeable; a caller
already holding a context must use the domain command.

This designation named `FEAT-CLASS-001` until 2026-09-17. That was wrong:
`FEAT-CLASS-001` is class-boundary **creation**, its §III forbids executing
within a CanonicalContext, and its §X guarantees only that a boundary is
established. Destruction now has its own contract, `FEAT-CLASS-006`.

`POST /admin/join-code/delete` therefore dispatches between them. A class
teardown destroys that class's seats, including the teacher's administrative
one, and a principal holding no seat anywhere cannot exist — DOM-IDEN-005 §V.6
and §VI, which grant teachers no exception. So when the target class holds the
acting principal's last seat, the request is not single-class destruction at
all: the route executes **this** FEAT instead, and the surviving-account
assurance on the confirmation surface must not be shown.

## Boundary

Routes own the destruction gate (30-second countdown, exact typed phrase,
10-second press-and-hold) and the confirmation presentation. They must not
delete identity or class rows inline. Routes clear the browser session after confirmed account destruction.
Identity clears both affected canonical pointers inside the locked transaction
before Class and Seat cascades (INV-ARC-012 §V). A destroyed principal
has no pointers left to clear.

Authority: INV-CORE-000 §III.4, §III.5; INV-ARC-012 §V; INV-ARC-021 §V.2;
DOM-IDEN-001.


## Automatic and roster-terminal entry points (amended 2026-09-17)

Roster deletion that removes a principal's final student Seat in its final class
destroys the principal, so it is **this** FEAT, exactly as
`POST /admin/join-code/delete` is (see §Composition). The roster route dispatches
to it before any FEAT opens, and it composes the same plain account-destruction
domain command — never a nested FEAT. Roster deletion that empties a non-final
class is `FEAT-CLASS-006`; roster deletion that leaves the class standing is
`FEAT-IDEN-006`. The scheduled retention entry composes the same plain command
under this FEAT.

Because the dispatching preview holds no lock, the executor re-derives the
deletion plan under the teacher and class locks and fails closed if the terminal
scope has moved, so a narrower FEAT cannot destroy a principal
(DOM-CLASS-001 §Terminal Roster Deletion).

Manual routes retain their confirmation gate. Final-student deletion must warn
about class destruction and, when applicable, teacher-account destruction; it
must require the corresponding stronger confirmation before executing.

Amended 2026-09-17. This section previously read "composed by the final-student
roster deletion FEAT", which designated `FEAT-IDEN-006` — "Provision Student Seat
in Existing Class", blast radius MED — as the executing FEAT for principal
destruction. `feat_code` on audit rows and every FEAT-ENTRY record take their
value from the active FEAT, so the destruction was attributed to a provisioning
command. Nesting remains forbidden and atomicity is unchanged: the three roster
outcomes are mutually exclusive, so selecting the FEAT before it opens still
gives one envelope per request.

The scheduled entry locks/reloads the teacher User and requires either 180 days
since the last successful sign-in or 30 days since creation if never signed in.
Its authority derives directly from INV-CORE-000 §III.5 / DOM-IDEN-003, so it does
not require a browser confirmation or sysadmin approval. Recheck after acquiring
the same lock used by successful sign-in. One atomic account transaction performs
all owned-class teardown, orphan handling, and principal destruction.

## Manual step-up and exact consequence

In addition to CSRF, rate limits, warning, countdown, exact phrase and hold,
require fresh local TOTP on the final manual submission. Authentication and
deliberate confirmation are independently necessary. Scheduled retention
keeps its locked policy check and requires neither interactive gate.

Use Identity's current activated TOTP verifier, SPEC-SEC-001 §V.1 seed floor
and SPEC-TIME-001 canonical time at the locked decision. Apply the existing
credential verification tolerance and current session expiry without extending
either. There is no destruction-specific grace period or reusable proof grant.

Bind the single-commit authorization to FEAT-IDEN-007, teacher, current session nonce,
credential generation, entry path and exact confirmed consequence. Include
the canonical owned class set, affected Seat identities and bindings, and
where applicable the selected class and exact final roster selection.
Bind the scope using server-authenticated evidence. Never use client-supplied
IDs as authority or expose principal references. The direct account path
needs no active class selection. A change of membership, ownership, selection,
generation, session or terminal consequence invalidates the proof. Require
new confirmation and proof rather than recomputing a wider authorization.

Verify at the locked mutation boundary under SPEC-IDEN-002 §VIII. Only
commit consumes the authorization. A duplicate after commit finds no
principal. After rollback evaluate any new submission from scratch.
Do not automatically resubmit or grant authority from an earlier decision.
No proof, code, seed, raw session nonce or scope fingerprint enters audit or logs.

## Atomic execution and concurrency

All entry points use the same local destruction command. No credential-provider
call is permitted at any step. Preserve the gates above. Confirmation, including
the timed phrase and hold, does not replace fresh purpose-bound step-up.

1. Lock the teacher User first and reload current state after waiting. Reject a
   missing principal, changed role or invalid authority. For manual entry recheck
   current session, generation, step-up and confirmed consequence. For scheduled
   entry recheck §IX.A eligibility under the successful sign-in lock.
2. Resolve owned classes and affected Seats through owning-domain interfaces.
   Preserve principal-first serialization for credential work. For whole-roster
   teardown acquire the complete affected Seat set in ascending Seat-ID order
   before any Class lock or class-scoped effect (FEAT-LED-003 §VII.2). Scope
   each Seat by class_id. Acquire affected Classes in stable class_id order.
   Re-read ownership and the full membership set under lock. Abort on drift
   instead of appending missed Seats after Class locks. Lock the complete
   candidate student User set before any cascade per FEAT-IDEN-006. Recheck
   surviving memberships after all planned removals. Re-evaluate current
   authority, time and the confirmed consequence
   after all relevant waits and before irreversible effects.
   Final-class entry requires the selected owned class still to hold the
   teacher's last Seat. Terminal roster entry also requires the exact selected
   student Seats still to exhaust the roster. Changed scope aborts without
   mutation. Never escalate a narrower request or silently change executor.
3. Apply SPEC-IDEN-001 setup erasure under lock before destructive mutation.
   Failure aborts. A rollback cannot restore erased volatile setup attempts.
   Invalidate sessions, challenges and grants, advance credential generation
   and supersede current operations within this transaction. Compose the
   terminal teardown commands above, apply surviving-Seat checks, destroy the
   principal and all credential state, and emit the DOM-OPS-002 §2.5 outcome.
   No operation, secret, identity link or cleanup target survives destruction.
4. Commit once. Report confirmed account deletion only
   after confirmed commit. On rollback report incomplete deletion and leave
   the prior lawful account intact. After the confirmed rollback of an
   authorized attempt, one separate FEAT-IDEN-007 execution records the
   DOM-OPS-002 §2.5 failure outcome with a coarse error category only.
   Refusals and unknown commit results record no failure. An unknown commit result authorizes
   neither a success claim nor a blind retry. Each manual resubmission requires
   independent current authorization under SPEC-IDEN-002 §VIII. Scheduled retries must requalify under §IX.A.

Sign-in, activation and issuance must revalidate live authority after waiting.
Class creation and roster changes must serialize with the affected scope or
cause the stale plan to abort. Prove these properties under SPEC-IDEN-002 §IX.
No pending state, deferred scope reservation or provider cleanup job is created.

## Amendment

**v1.4 · 2026-12-23.** Record signed class destruction evidence, without a principal identifier, before each class teardown (`DOM-OPS-002` v1.18).


**2026-12-22 amendment (owner-approved local WebAuthn cutover):** Retain local atomic destruction and retire the external-cleanup qualifier.
**Ratified v1.2 · 2026-12-16 · #1972.** Replace provider-first destruction and exclude durable continuation with atomic local execution.

Increment version/date and reconcile DOM-IDEN-003/005, FEAT-IDEN-108 and SPEC-IDEN-002.
The 2026-11-23 amendment preserves atomic local destruction while separating provider
cleanup, approved bounded-failure handling and non-identifying outcome evidence.
