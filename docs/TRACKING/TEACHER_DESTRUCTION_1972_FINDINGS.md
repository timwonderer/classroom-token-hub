# Teacher destruction coordination findings · #1972

Static review of main at 7dcc33946. These are source observations and candidate interleavings. No runtime incident, race reproduction or deployment is claimed. The [review and acceptance matrix](TEACHER_DESTRUCTION_1972_REVIEW.md) separates proposed rules from current requirements.

## Existing destruction discrepancies

- **Provider-first execution.** app/services/teacher_destruction.py:345–359 calls the provider before taking its own principal lock. Stale and terminal roster callers already hold locks. Provider failure can prevent local deletion, contrary to the current bounded-failure contract. Zero calls is the newly approved replacement rule.
- **Manual authentication.** app/routes/admin.py:1189–1208,4085–4094,4234–4251,9056–9077 checks phrase and submitted timing values. No fresh purpose-bound proof was evident. DOM-IDEN-003 §VII and FEAT-IDEN-007 already require step-up. The specific TOTP binding is new. The timer fields alone do not prove elapsed human interaction.
- **Widened consequence.** admin.py:1264–1286,4234–4251,9126–9134 checks last membership outside the terminal executor. The rendered warning can change without a different phrase. The surviving-class executor rechecks at 1098–1103. The account executor at 1110–1113 instead tears down every current class. Existing authorization cannot license a wider action.
- **Whole-roster order.** admin.py:1071–1079 and teacher_destruction.py:70,157–160 lock Class before affected Seats. This contradicts FEAT-LED-003 §VII.2 for whole-roster work. app/services/ledger_settlement_service.py:144–146 and app/services/ledger_recovery_service.py:288–316 use Seat before Class. No deadlock reproduction is claimed.
- **Evidence.** admin.py:4105,4250,9081 and app/services/teacher_lifecycle.py:77 derive idempotency keys from User IDs. app/feats/base.py:449–452 passes keys to loggable_token. DOM-OPS-002 §2.5 requires independent opaque keys. No explicit lifecycle outcome emission was evident in the reviewed teardown helpers. Trace the complete audit path and secondary sinks before asserting coverage.

## Independent findings for separate disposition

| Area | Source observation | Classification |
|---|---|---|
| Initial claim | FEAT-IDEN-002:79–84 mandates Class then Seat and generalizes to all class commands. app/feats/identity_feat.py:377–381 uses Seat then Class. | Existing contract/implementation disagreement. Its universal claim conflicts with Ledger requirements. Reconcile the text before changing claim. |
| Sign-in | app/services/passkey_service.py:257–270 stamps a credential before admin.py:10306 locks User. TOTP is verified before the lock at admin.py:2574–2596. teacher_lifecycle.py:13–18 refreshes via one(). | Possible inversion against credential deletion and lost-row handling gap. Test stale seed and deleted principal. SPEC-SEC-001 §V.6 separates assertion validation from usage. |
| Class creation | admin.py:9883–9893 and app/services/classroom_setup.py:117–135 insert class and teacher Seat without visible explicit teacher locking there. | FK protection alone cannot validate authorization. Explicit refresh and serialization are proposed requirements. |
| Membership | identity_feat.py:572–583,790–808,840–859 takes Seats before Class for binding, import and unclaim. app/utils/student_deletion.py:244–263 computes absence before locking only the presumed orphans. | Two concurrent removals could each see another Seat. Test both removals and concurrent rebinding. The existing orphan invariant applies even though the candidate lock protocol is new. |
| Volatile setup | teacher_destruction.py:101–103 erases setup data before the later Seat locks. app/services/student_setup.py:110–116 explicitly allows repeating setup after rollback. | Investigate erase ordering under the existing setup contract. Preserve lawful account state without promising restoration of volatile setup progress. |
| Replay | app/services/credential_lifecycle.py:270–278 verifies a TOTP without consumption. Lines 285–340 check a recomputable bucket challenge. Lines 904–930 concern another purpose. | A repeated presentation after rollback is re-evaluated in full. Numerical code reuse is a separate credential-authority concern. No destruction-specific replay storage is proposed. |

## Additional shared-path findings

- **Student pointer writes.** student.py:3129–3185,3208–3251,3289–3307 and identity_service.py:211–234 can acquire implicit target FK locks after a User write. Exercise changed pointers separately from unchanged pointers. This is a candidate cycle, not a reproduced deadlock.
- **Separate execution after binding.** app/routes/student.py:1088–1120 runs a second FEAT context after binding in the same request. FEAT-CORE-000 §V.1 forbids this. FEAT-IDEN-009 already permits the pointer command inside the binding execution. A standalone FEAT-IDEN-005 document was not found under docs/FEATURE-EXECUTION.
- **Reset authority and audit.** identity_feat.py:446–474 checks the selected binding before student_recovery.py:34–50 locks the User. The lock clarification requires current checks. Separately, FEAT-IDEN-003 §III.B Step 3 calls for raw principal IDs in audit while DOM-OPS-002 prohibits copying authentication principal IDs. Higher authority governs. Do not implement those raw fields. Resolve the reset audit envelope in its own review.
- **Secondary row acquisition.** identity_feat.py:786–808 discovers new matching Seats in batches, and unclaim at lines 840–885 can touch namesake rows beyond the target. Verify that every existing affected Seat is locked in order before Class. Recovery code ambiguity at identity_feat.py:504–505 currently acquires up to two Users without explicit ordering. Both are candidate ordering issues.
- **Setup erasure.** SPEC-IDEN-001:137–141 explicitly forbids restoration after rollback. The defect to investigate is erasure before complete lifecycle locking, not the permitted loss of setup progress.


## Independent defect register · 2026-12-16

- **1972-BIND** — FEAT-IDEN-005 lacks its numbered execution contract. The authenticated binding route opens a second execution for selection after the first closes. This violates the one-command rule even though there is no simultaneous Python context nesting. Track specification restoration and execution composition together. The shared locking changes do not grant an exception or repair that execution split.
- **1972-RESET** — FEAT-IDEN-003 §III.B and its audit table previously required student and teacher principal identifiers. The coordinated clarification applies the DOM-OPS prohibition. In the isolated successful reset request, every persisted AuditEvent column added after the fixture watermark was checked for both raw identifiers. Zero new events and zero matching fields were observed. The required event itself appears missing. Fix the emitter separately. No claim about production, historical rows, log sinks or encrypted values follows from that observation.

Neither discrepancy supplies authorization or evidence for FEAT-IDEN-007. Neither requires expanding its implementation.

- **1972-REMOVE** — The separate FEAT-IDEN-006 force-removal entry in `feat_class_002_modify_class_boundary.py` calls `delete_seat_with_profile` without the full actor and orphan protocol. No application caller of `execute_remove_student_seat` surfaced. Keep separate from the active roster and class executors. Do not expose it as an alternate deletion path.
- **1972-SETTLE** — When deletion wins before settlement takes its Seat, the settlement service raises `NoResultFound`. The race test checks absence of a write. Scheduler response and retry policy require separate review.
