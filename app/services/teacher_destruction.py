"""Terminal destruction of class universes and teacher accounts (FEAT-CLASS-006, FEAT-IDEN-007).

Domain commands composed by the FEAT envelopes in ``app/routes/admin.py`` and by
the teacher retention job in ``app/services/teacher_lifecycle.py``. They open no
FEAT of their own: the caller owns the transaction (INV-ARC-000 §VIII.2).
"""
from __future__ import annotations

import uuid

import sqlalchemy as sa
from flask import current_app
from sqlalchemy import text

from app.extensions import db
from app.feats.base import InvariantViolation, get_active_feat_name
from app.models import (
    Announcement, AttendanceSession, ClassEconomy, EntitlementEvent, HallPassLog,
    Issue, IssueResolutionAction, LedgerBalanceSnapshot,
    PayrollEvent, PendingAction, RentSettings, Seat, StoreItemVisibility,
    StoreProduct, Transaction, User, CredentialOperation, PasskeyCredential,
)
from app.services.admin_identity_service import delete_admin_account_rows, delete_admin_credentials_for_user
from app.services.class_configuration_query_service import get_class_economy, get_all_classes_by_teacher
from app.services.payroll.settings import destroy_payroll_settings_for_classes
from app.services.recovery_service import delete_recovery_rows_for_user
from app.services.teacher_destruction_failure_audit import mark_authorized, mark_failed
from app.utils.student_deletion import delete_orphaned_users


def declare_attendance_teardown():
    """Permit attendance rows to be removed for the remainder of this transaction.

    ``attendance_sessions`` carries a DELETE guard (DOM-PROD-001 §184): rows are
    append-only and are never removed to correct a record. Destroying a class or
    a teacher account is a different operation — the class and all its evidence
    cease to exist — so those two paths declare themselves here and nothing else
    may.

    ``SET LOCAL`` scopes the flag to the current transaction, so it expires on
    commit or rollback and cannot leak onto a pooled connection and silently
    disarm the guard for an unrelated request.
    """
    db.session.execute(text("SET LOCAL app.attendance_teardown = 'on'"))


def _confirm_class_destroyed(class_id):
    """Refuse to commit evidence for a class that still exists."""
    if db.session.query(ClassEconomy.class_id).filter_by(class_id=class_id).first():
        raise InvariantViolation("Destroyed class still exists")


def _destroy_class_scope_rows(*, class_id, canonical_context, orphan_candidates=None, **_ignored):
    """Domain command: permanently remove records scoped to a destroyed class.

    Plain command — it opens no FEAT context of its own so that composing
    commands (teacher account destruction, which must destroy every owned class
    in one transaction) can call it inside their own envelope. FEAT contexts
    cannot nest: exactly one FEAT executes per request
    (INV-ARC-000 §VIII.2, INV-ARC-021 §V.2 — compose domain commands, not FEATs).

    The boundary may enter through join_code, but internal deletion uses the
    canonical class_id anchor only.
    """
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        raise ValueError("canonical_context is required for class deletion")
    user_id = canonical_context.user_id

    if not class_id:
        current_app.logger.critical("P0 INVARIANT VIOLATION: class deletion invoked without class_id.")
        raise InvariantViolation("class deletion requires canonical class_id")

    # Append-only history is a within-universe invariant.  Explicit class-universe
    # destruction is the authorized lifecycle exception for immutable history rows.
    db.session.execute(text("SET LOCAL cth.class_universe_destroying = 'on'"))

    class_row = ClassEconomy.query.filter_by(class_id=class_id).with_for_update().one_or_none()
    if not class_row or class_row.teacher_user_id != user_id:
        raise InvariantViolation("Class ownership changed during deletion")

    invalid_scope_rows = []
    scoped_models = (
        ("ledger_transaction", Transaction),
        ("attendance_sessions", AttendanceSession),
        ("hall_pass_logs", HallPassLog),
        ("payroll_event", PayrollEvent),
        ("student_items", EntitlementEvent),
        ("issues", Issue),
        ("announcements", Announcement),
    )
    for label, model in scoped_models:
        join_code_column = getattr(model, "join_code", None)
        class_id_column = getattr(model, "class_id", None)
        if join_code_column is None or class_id_column is None:
            continue
        count = db.session.query(model).filter(
            class_id_column.is_(None),
            ).count()
        if count:
            invalid_scope_rows.append(f"{label}={count}")
    if invalid_scope_rows:
        message = (
            f"class_id NULL rows detected for class_id={class_id}: {', '.join(invalid_scope_rows)}"
        )
        current_app.logger.critical("P0 INVARIANT VIOLATION: %s", message)
        raise InvariantViolation(message)

    from app.services.audit_service import emit_audit_event
    # Signed before anything is deleted, in the same transaction (DOM-OPS-002 §2.6).
    emit_audit_event("classes", class_id, "DELETE", {}, class_id=class_id)

    from app.services.student_setup import forget_owner
    for (setup_seat_id,) in db.session.query(Seat.id).filter(Seat.class_id == class_id).all():
        forget_owner(f'seat:{setup_seat_id}')

    scoped_student_ids = [
        sid for (sid,) in db.session.query(Seat.user_id)
        .filter(Seat.class_id == class_id, Seat.user_id.isnot(None))
        .distinct()
        .all()
    ]
    store_purchase_entitlement_ids_subq = (
        db.session.query(EntitlementEvent.entitlement_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
        )
        .subquery()
    )
    tx_ids_subq = (
        db.session.query(Transaction.id)
        .filter(Transaction.class_id == class_id)
        .subquery()
    )
    _class_row = get_class_economy(class_id)
    _class_pub_id = _class_row.class_public_id if _class_row else None
    issue_ids_subq = (
        db.session.query(Issue.id)
        .filter(Issue.class_public_id == _class_pub_id)
        .subquery()
    )
    # Class-scoped records
    PendingAction.query.filter(
        PendingAction.class_id == class_id,
        PendingAction.entitlement_id.in_(sa.select(store_purchase_entitlement_ids_subq)),
    ).delete(synchronize_session=False)
    EntitlementEvent.query.filter(
        EntitlementEvent.class_id == class_id,
        EntitlementEvent.event_type.in_(["GRANTED", "CONSUMED", "EXPIRED", "REVOKED"]),
        EntitlementEvent.acquisition_type == "PURCHASE",
    ).delete(synchronize_session=False)
    # Declares this transaction as teardown so the DELETE guard on
    # attendance_sessions permits removal (DOM-PROD-001 §184).
    declare_attendance_teardown()
    AttendanceSession.query.filter(AttendanceSession.class_id == class_id).delete(synchronize_session=False)
    HallPassLog.query.filter(HallPassLog.class_id == class_id).delete(synchronize_session=False)
    PayrollEvent.query.filter(PayrollEvent.class_id == class_id).delete(synchronize_session=False)
    LedgerBalanceSnapshot.query.filter(LedgerBalanceSnapshot.class_id == class_id).delete(synchronize_session=False)
    Announcement.query.filter(
        Announcement.class_id == class_id,
    ).delete(synchronize_session=False)

    # Issue data tied to this class
    IssueResolutionAction.query.filter(
        IssueResolutionAction.issue_id.in_(sa.select(issue_ids_subq))
    ).delete(synchronize_session=False)
    Issue.query.filter(Issue.class_public_id == _class_pub_id).delete(synchronize_session=False)

    # Financial ledger (only here)
    Transaction.query.filter(Transaction.class_id == class_id).delete(synchronize_session=False)
    destroy_payroll_settings_for_classes([class_id])
    RentSettings.query.filter(RentSettings.class_id == class_id).delete(synchronize_session=False)

    # Remove store items and their visibility/entitlement rows for this class.
    # This is unconditional: destroying a class always tears down its store
    # catalog. (Previously gated on teacher block/section labels, which is
    # display-only metadata and never a valid precondition for cleanup.)
    # ``store_products.class_id`` is the isolation boundary, so every product
    # version in this class is deletable and no other class can reference one.
    # The previous version of this block asked the question sideways — it kept
    # any product that still had a visibility row, and it spared class-wide
    # products (which have no visibility rows at all) entirely.
    class_product_lineages = (
        db.session.query(StoreProduct.product_lineage_uuid)
        .filter(StoreProduct.class_id == class_id)
        .subquery()
    )
    StoreItemVisibility.query.filter(
        StoreItemVisibility.product_lineage_uuid.in_(sa.select(class_product_lineages))
    ).delete(synchronize_session=False)

    class_item_entitlement_ids = (
        db.session.query(EntitlementEvent.entitlement_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
        )
        .subquery()
    )
    PendingAction.query.filter(
        PendingAction.class_id == class_id,
        PendingAction.entitlement_id.in_(sa.select(class_item_entitlement_ids))
    ).delete(synchronize_session=False)
    EntitlementEvent.query.filter(
        EntitlementEvent.class_id == class_id,
    ).delete(synchronize_session=False)
    StoreProduct.query.filter(
        StoreProduct.class_id == class_id
    ).delete(synchronize_session=False)

    # Separate SET NULL triggers can recheck the still-populated Seat FK
    # after the class cascade has removed that Seat. Clear the pair together
    # on the already serialized principals before either trigger runs.
    for principal in User.query.filter(
        User.id.in_(scoped_student_ids),
        User.last_active_class_id == class_id,
    ).all():
        principal.last_active_class_id = principal.last_active_seat_id = None
    db.session.flush()

    # Seats/ownership for this class
    # One class cascade removes seats and mutually linked policy lineage together.
    # Deleting author seats first would strand policy-version references mid-command.
    ClassEconomy.query.filter_by(class_id=class_id).delete(synchronize_session=False)
    _confirm_class_destroyed(class_id)

    candidates = set(scoped_student_ids) - {user_id}
    if orphan_candidates is None:
        _delete_orphan_students(sorted(candidates))
    else:
        orphan_candidates.update(candidates)


def _delete_teacher_recovery_and_credentials_rows(canonical_context):
    """Delete teacher-user recovery and credential rows."""
    user_id = canonical_context.user_id
    delete_recovery_rows_for_user(user_id)
    delete_admin_credentials_for_user(user_id)


def _delete_orphan_students(affected_student_ids):
    """Delete principals left with no seat in any class after a teardown.

    ``affected_student_ids`` is the set of users who held a seat in a scope that
    was just destroyed. Any of them with no remaining seat anywhere must be
    removed entirely — a ``users`` row has no standalone existence and carries
    credential material (INV-CORE-000 §III.5, DOM-IDEN-001 §VI).
    """
    if not affected_student_ids:
        return
    delete_orphaned_users(affected_student_ids)


def lock_teacher_scope(user_id, *, class_id=None):
    """Serialize terminal decisions, including FK checks and pointer cascades.

    No new seats are added to the lock set after the parent locks. A competing
    insert that committed while we waited invalidates the entire plan.
    """
    from app.services.identity_service import lock_principal

    teacher = lock_principal(user_id, "teacher")
    if teacher is None:
        raise InvariantViolation("Teacher no longer available")
    if get_active_feat_name() == "FEAT-IDEN-007":
        for model in (CredentialOperation, PasskeyCredential):
            db.session.query(model).filter_by(user_id=user_id).order_by(
                model.id
            ).populate_existing().with_for_update().all()

    ids = ([class_id] if class_id is not None else
           sorted(row.class_id for row in get_all_classes_by_teacher(user_id)))
    owned = ClassEconomy.query.filter(
        ClassEconomy.class_id.in_(ids), ClassEconomy.teacher_user_id == user_id
    ).order_by(ClassEconomy.class_id)
    if not ids:
        raise InvariantViolation("No owned class in destruction scope")
    scoped = Seat.query.filter(Seat.class_id.in_(ids)).order_by(Seat.id)
    # Row locks need the row's own class under row-level security (FOR UPDATE is
    # checked against the write policy), so each row is locked inside its class,
    # in the same global order as before: seats by id, then classes by id. The
    # cross-class reads here run in the caller's system scope (app/rls.py).
    from app import rls
    locked = []
    for seat_id, seat_class_id in scoped.with_entities(Seat.id, Seat.class_id).all():
        with rls.class_context(db.session, seat_class_id):
            locked.extend(Seat.query.filter(Seat.id == seat_id, Seat.class_id == seat_class_id)
                          .populate_existing().with_for_update().all())
    classes = []
    for owned_class_id in [row.class_id for row in owned.with_entities(ClassEconomy.class_id).all()]:
        with rls.class_context(db.session, owned_class_id):
            classes.extend(owned.filter(ClassEconomy.class_id == owned_class_id)
                           .populate_existing().with_for_update().all())
    bindings = [(s.id, s.class_id, s.user_id, s.role, s.claim_generation) for s in locked]
    if ([c.class_id for c in classes] != ids or
            scoped.with_entities(Seat.id, Seat.class_id, Seat.user_id, Seat.role,
                                 Seat.claim_generation).all() != bindings or
            {s.class_id for s in locked if s.role == "teacher" and s.user_id == user_id} != set(ids)):
        raise InvariantViolation("Class membership changed during deletion")

    students = {s.user_id for s in locked if s.user_id and s.user_id != user_id}
    if class_id is None and Seat.query.filter(
        Seat.user_id == user_id, Seat.class_id.notin_(ids),
    ).first() is not None:
        raise InvariantViolation("Teacher holds a Seat outside the authorized scope")
    # FK SET NULL also writes the referencing User. Refuse corrupt pointers
    # rather than reaching outside the locked membership to repair them.
    pointers = User.query.filter(sa.or_(
        User.last_active_class_id.in_(ids),
        User.last_active_seat_id.in_(scoped.with_entities(Seat.id).order_by(None)),
    )).with_entities(User.id, User.last_active_class_id, User.last_active_seat_id)
    if students:
        candidates = User.query.filter(User.id.in_(students), User.user_role == "student").order_by(
            User.id
        ).populate_existing().with_for_update().all()
        if len(candidates) != len(students):
            raise InvariantViolation("Invalid bound student principal")
    memberships = {(s.user_id, s.class_id, s.id) for s in locked if s.user_id}
    if any(tuple(pointer) not in memberships for pointer in pointers):
        raise InvariantViolation("Inconsistent active class pointer")
    return teacher


def _destroy_teacher_account_rows(*, canonical_context, authorize_locked, scheduled=False):
    """FEAT-IDEN-007. No provider I/O, intermediate commits or cleanup targets."""
    from app.services.audit_service import emit_audit_event

    if get_active_feat_name() != "FEAT-IDEN-007":
        raise PermissionError("Teacher destruction requires FEAT-IDEN-007")
    user_id = canonical_context.user_id
    # Account deletion spans the teacher's classes: it reads across them in system
    # scope and changes each class's rows inside that class (app/rls.py).
    from app import rls
    with rls.system_scope(db.session, rls.SystemOperation.ACCOUNT_DELETION):
        _destroy_teacher_account_rows_in_scope(
            canonical_context=canonical_context, authorize_locked=authorize_locked, scheduled=scheduled,
        )


def _destroy_teacher_account_rows_in_scope(*, canonical_context, authorize_locked, scheduled):
    from app import rls
    from app.services.audit_service import emit_audit_event

    user_id = canonical_context.user_id
    teacher = lock_teacher_scope(user_id)
    authorize_locked(teacher)  # raises on denial, after the final wait
    mark_authorized()
    try:
        teacher.current_session_nonce = None
        teacher.current_session_started_at = teacher.current_session_expires_at = None
        teacher.credential_generation += 1
        db.session.flush()
        # The principal lock excludes credential issuance and activation. FK
        # cascade erases all operations, including consumed-token replay evidence,
        # in the very same transaction as the principal.
        class_ids = sorted(row.class_id for row in get_all_classes_by_teacher(user_id))
        candidates = set()
        for class_id in class_ids:
            with rls.class_context(db.session, class_id):
                _destroy_class_scope_rows(class_id=class_id, canonical_context=canonical_context,
                                          orphan_candidates=candidates)
        _delete_orphan_students(sorted(candidates))
        _delete_teacher_recovery_and_credentials_rows(canonical_context)
        delete_admin_account_rows(teacher)
        db.session.flush()
        emit_audit_event(
            "credential_lifecycle_outcome", str(uuid.uuid4()), "TRANSITION",
            {"action": "ACT-IDEN-007", "execution_mode": "retention" if scheduled else "interactive",
             "stage_before": "active", "stage_after": "destroyed",
             "outcome": "local_destroyed"},
            actor_type="system" if scheduled else "teacher",
        )
    except Exception as error:
        # The FEAT rolls back; its envelope audits the failure separately.
        mark_failed(error)
        raise
