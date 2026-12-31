"""Reusable helpers for hard-deleting student records and dependent data."""

import sqlalchemy as sa

from app.extensions import db
from app.models import (
    ActorRequestTrace,
    LedgerBalanceSnapshot,
    HallPassLog,
    Issue,
    IssueResolutionAction,
    IssueStatusHistory,
    ClassEconomy,
    EntitlementEvent,
    PendingAction,
    RecoveryRequest,
    Transaction,
    Seat,
    User,
    IdentityProfile,
)
from app.services.recovery_service import delete_recovery_codes_for_seat


def lock_seats_for_deletion(seat_ids, *, class_id):
    """Take an exclusive lock on each seat before its dependents are collected.

    Support holds no foreign key into ``seats`` (DOM-SUP-001 §X, INV-ARC-021
    §V.7): tickets and request traces reference a seat by public ID, and the
    domain requires seat deletion to remove them *in the same transaction*.
    Nothing in the database enforces that, so the ordering has to.

    The issue and trace writers validate the live seat under ``FOR SHARE``
    before inserting. Reading the seat unlocked here left a window: cleanup
    could run, a writer could then take its share lock, insert a ticket and
    commit, and the seat DELETE would still succeed — leaving the ticket and its
    captured context behind with nothing to attach them to. ``FOR UPDATE``
    conflicts with that share lock, so a writer either commits before the
    deletion begins and has its ticket collected, or waits and then finds the
    seat gone and writes nothing.

    Locked in id order so that two concurrent deletions touching overlapping
    seats cannot deadlock against each other.
    """
    ids = sorted({int(seat_id) for seat_id in (seat_ids or []) if seat_id})
    if not ids:
        return []
    return (
        Seat.query
        .filter(Seat.id.in_(ids), Seat.class_id == class_id)
        .order_by(Seat.id)
        .populate_existing()
        .with_for_update()
        .all()
    )


def _collect_related_ids_for_seats(seat_ids_for_student):
    """Materialize dependent record IDs once for downstream delete/update queries."""
    seat_ids_for_student = list(seat_ids_for_student or [])
    if not seat_ids_for_student:
        return [], [], []

    entitlement_ids = [
        row[0]
        for row in (
            db.session.query(EntitlementEvent.entitlement_id)
            .filter(
                EntitlementEvent.target_seat_id.in_(seat_ids_for_student),
                EntitlementEvent.event_type == "GRANTED",
            )
            .all()
        )
    ]
    issue_ids = [
        row[0]
        for row in db.session.query(Issue.id).filter(
            Issue.actor_public_id.in_(
                db.session.query(Seat.public_id).filter(Seat.id.in_(seat_ids_for_student))
            )
        ).all()
    ]
    return entitlement_ids, issue_ids, seat_ids_for_student


def _collect_related_ids(student_id):
    """Materialize dependent record IDs once for downstream delete/update queries."""
    seat_ids_for_student = [
        row[0]
        for row in (
            db.session.query(Seat.id)
            .filter(Seat.user_id == student_id)
            .all()
        )
    ]
    return _collect_related_ids_for_seats(seat_ids_for_student)


def _unclaim_all_seats_for_student(student_id):
    """Detach all canonical seats for this student, resetting them to unclaimed."""
    Seat.query.filter(Seat.user_id == student_id).update(
        {
            Seat.claimed_at: None,
            Seat.user_id: None,
        },
        synchronize_session=False,
    )


def _clear_support_transaction_refs(tx_ids):
    """Null support-domain references to ledger rows that are about to be deleted.

    ``issues.related_transaction_id`` and
    ``issue_resolution_actions.related_transaction_id`` are real foreign keys with
    ``ON DELETE NO ACTION``, and ``issues`` carries no class or seat scope of its own,
    so those rows do not cascade away with the seat. Without this sweep the delete
    aborts on a live FK reference.

    **What this deliberately does not touch.** The ledger's own
    ``original_transaction_id`` / ``reversal_transaction_id`` self-references are
    *not* swept, for two independent reasons:

    1. They are not FK-enforced (no constraint on ``ledger_transaction`` references
       either column), so nothing about the delete requires them to be cleared.
    2. A reversal pair can never span economic owners. Both policy writers bind the
       link to a single ``seat_id``: ``ledger_correction_service.reverse_transaction``
       copies ``seat_id``/``class_id``/``target_seat_id`` from the original into the
       reversal (only ``actor_seat_id``, a provenance column, may differ), and the
       insurance-reimbursement path in ``insurance_claim_feat`` writes
       ``seat_id=student_seat.id`` behind
       ``insurance_eligibility_contract``'s ``transaction.seat_id != covered_seat_id``
       rejection. Every other writer merely forwards a caller-supplied value.

    So lawful seat deletion removes *both* ends of the pair in the same cascade;
    a surviving row pointing at a deleted row is not a reachable state. Clearing
    these columns would therefore rewrite a surviving financial fact, which
    DOM-LED-001 §VII.2 forbids and the ``ledger_transaction_no_rewrite`` trigger
    rejects outright.
    """
    if not tx_ids:
        return

    Issue.query.filter(
        Issue.related_transaction_id.in_(tx_ids)
    ).update(
        {Issue.related_transaction_id: None},
        synchronize_session=False,
    )
    IssueResolutionAction.query.filter(
        IssueResolutionAction.related_transaction_id.in_(tx_ids)
    ).update(
        {IssueResolutionAction.related_transaction_id: None},
        synchronize_session=False,
    )


def prepare_seat_ledger_destruction(seat_id, *, class_id):
    """Prepare a locked student Seat for its Ledger cascade.

    Participation is not ownership. A cascade must never remove another
    Seat's financial history while its class survives.
    """
    if not class_id:
        raise ValueError("Deleting a Seat requires its class_id")
    foreign_owner = Transaction.query.filter(
        Transaction.class_id == class_id,
        sa.or_(Transaction.target_seat_id == seat_id, Transaction.actor_seat_id == seat_id),
        Transaction.seat_id != seat_id,
    ).first()
    if foreign_owner is not None:
        raise ValueError("Seat deletion would destroy another Seat's Ledger history")
    owned_ids = [row[0] for row in db.session.query(Transaction.id).filter_by(
        class_id=class_id, seat_id=seat_id).all()]
    _clear_support_transaction_refs(owned_ids)


def _delete_student_scoped_rows(
    entitlement_ids,
    issue_ids,
    seat_ids,
    *,
    seat_ids_for_student,
    scoped_class_id,
):
    """Delete records that are scoped directly to the student being removed."""
    if not scoped_class_id:
        raise ValueError("Deleting a student's rows requires the seat's class_id")
    if entitlement_ids:
        PendingAction.query.filter(
            PendingAction.entitlement_id.in_(entitlement_ids)
        ).delete(synchronize_session=False)
        EntitlementEvent.query.filter(
            EntitlementEvent.entitlement_id.in_(entitlement_ids)
        ).delete(synchronize_session=False)
    if issue_ids:
        IssueResolutionAction.query.filter(
            IssueResolutionAction.issue_id.in_(issue_ids)
        ).delete(synchronize_session=False)
        IssueStatusHistory.query.filter(
            IssueStatusHistory.issue_id.in_(issue_ids)
        ).delete(synchronize_session=False)

    if seat_ids_for_student:
        # Only the removed seats' queued actions; classmates' actions survive.
        PendingAction.query.filter(
            PendingAction.seat_id.in_(seat_ids_for_student),
            PendingAction.class_id == scoped_class_id,
        ).delete(synchronize_session=False)
        seat_pub_ids = [
            pub_id for (pub_id,) in
            db.session.query(Seat.public_id).filter(Seat.id.in_(seat_ids_for_student)).all()
        ]
        if seat_pub_ids:
            # Support references a seat by public ID only (DOM-SUP-001 §X), so
            # its tickets and request traces are deleted here, with the seat.
            Issue.query.filter(Issue.actor_public_id.in_(seat_pub_ids)).delete(synchronize_session=False)
            ActorRequestTrace.query.filter(
                ActorRequestTrace.actor_public_id.in_(seat_pub_ids)
            ).delete(synchronize_session=False)
    for sid in (seat_ids_for_student or []):
        delete_recovery_codes_for_seat(sid)
    # Ledger rows are removed by the Seat cascade. Deleting them here would
    # selectively remove financial history while its owning Seat still exists.
    if seat_ids_for_student:
        # attendance_sessions and payroll_event are deliberately absent. Their
        # delete guards refuse the rows of a seat that still exists
        # (DOM-PROD-001 §VII.1.a, §XI.3), so they are destroyed by the seats FK
        # cascade when the seat row itself is deleted, in
        # remove_student_from_teacher_scope — the guards admit them only once
        # the seat is gone (INV-ARC-013, INV-CORE-000 §III.6).
        HallPassLog.query.filter(
            HallPassLog.requested_by_seat_id.in_(seat_ids_for_student),
            HallPassLog.class_id == scoped_class_id,
        ).delete(synchronize_session=False)
    if seat_ids:
        LedgerBalanceSnapshot.query.filter(LedgerBalanceSnapshot.seat_id.in_(seat_ids)).delete(synchronize_session=False)


def delete_orphaned_users(user_ids):
    """Delete every ``users`` row in ``user_ids`` that retains no seat anywhere.

    A ``User`` is the auth principal *behind* a seat; it has no standalone
    existence. Once the last seat referencing it is gone the principal must not
    survive (INV-CORE-000 §III.5, DOM-IDEN-001 §VI). Because ``users`` carries
    credential and recovery material, leaving the row behind is also a
    PII-retention violation.

    Teacher principals are exempt here: they own ``ClassEconomy`` rows and are
    destroyed only through the terminal FEAT-IDEN-007 command, which tears the
    owned classes down first.

    Returns the list of user ids actually deleted.
    """
    candidate_ids = {uid for uid in (user_ids or []) if uid}
    if not candidate_ids:
        return []

    # Decide only after serializing with every competing bind or detach.
    candidates = (User.query.filter(User.id.in_(candidate_ids)).order_by(User.id)
                  .populate_existing().with_for_update().all())
    candidate_ids = {user.id for user in candidates if user.user_role == "student"}
    if not candidate_ids:
        return []

    still_seated = {
        row[0]
        for row in db.session.query(Seat.user_id)
        .filter(Seat.user_id.in_(candidate_ids))
        .distinct()
        .all()
    }
    owns_classes = {
        row[0]
        for row in db.session.query(ClassEconomy.teacher_user_id)
        .filter(ClassEconomy.teacher_user_id.in_(candidate_ids))
        .distinct()
        .all()
    }
    orphan_ids = sorted(candidate_ids - still_seated - owns_classes)
    if not orphan_ids:
        return []

    # Only authentication-owned artifacts depend on the detached principal.
    RecoveryRequest.query.filter(
        RecoveryRequest.user_id.in_(orphan_ids)
    ).delete(synchronize_session=False)

    from app.services.student_setup import forget_owner
    for uid in orphan_ids:
        forget_owner(f'user:{uid}')
    User.query.filter(User.id.in_(orphan_ids)).delete(synchronize_session=False)
    return orphan_ids


def delete_user_if_orphaned(user_id):
    """Single-principal form of :func:`delete_orphaned_users`."""
    return bool(delete_orphaned_users([user_id]))


def remove_student_from_teacher_scope(seat_id, user_id, class_id):
    """
    Remove a student's seat from the teacher's active class and hard-delete the principal if orphaned.

    Ownership is not class scope (INV-ARC-004 §V.1): the seat must belong to ``class_id``, the class
    being acted in, not merely to some class the teacher owns. The FEAT
    wraps this call in ``signed_seat_destruction`` (DOM-OPS-002 §2.6) and runs
    ``record_goals_met`` once its last removal is done: MET is final, so it must
    not be decided from a roster that is still changing.
    """
    from app.services.identity_service import lock_principal
    if lock_principal(user_id, "teacher") is None:
        raise ValueError("Student seat is outside teacher ownership")
    seat = Seat.query.filter_by(id=seat_id, class_id=class_id).populate_existing().with_for_update().one_or_none()
    if not seat:
        raise ValueError("Student seat is outside the active class")
    if seat.role != "student":
        return False
    if not class_id or seat.class_id != class_id:
        raise ValueError("Student seat is outside the active class")
    owner = ClassEconomy.query.filter_by(class_id=class_id).populate_existing().with_for_update().one_or_none()
    if not owner or owner.teacher_user_id != user_id:
        raise ValueError("Student seat is outside teacher ownership")
    student_user_id = seat.user_id
    if student_user_id:
        student = lock_principal(student_user_id, "student")
        if student is None:
            raise ValueError("Invalid student binding")
        # The Seat FK alone would leave a dangling active Class on a survivor.
        if student.last_active_seat_id == seat.id or student.last_active_class_id == class_id:
            student.last_active_class_id = student.last_active_seat_id = None
            db.session.flush()
    entitlement_ids, issue_ids, seat_ids = _collect_related_ids_for_seats([seat_id])
    prepare_seat_ledger_destruction(seat_id, class_id=class_id)
    _delete_student_scoped_rows(entitlement_ids, issue_ids, seat_ids,
                               seat_ids_for_student=[seat_id], scoped_class_id=seat.class_id)
    from app.services.student_setup import forget_owner
    forget_owner(f'seat:{seat.id}')
    db.session.delete(seat)
    return delete_user_if_orphaned(student_user_id) if student_user_id else False
