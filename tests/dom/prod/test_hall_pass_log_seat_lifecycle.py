"""A hall-pass log belongs to its requesting seat (DOM-PROD-001 INV-PROD-007; #1886).

Before migration ``e6f0a4b8c2d5`` both seat columns of ``hall_pass_logs`` were
NOT NULL while their foreign keys were ``ON DELETE SET NULL``. Removing a seat
that a log referenced failed on the NOT NULL constraint whenever the removal
path did not delete the logs first: FEAT-CLASS-002 forced removal, and removal
of a seat that was claimed, used a pass, and was later unclaimed.

The requesting seat owns the row: its foreign key is now ``ON DELETE CASCADE``.
The approver column is retired (nullable, ``ON DELETE SET NULL``), so removing
an approving seat never erases or alters another student's history or usage.

Mutation proof: ``test_..._forced_removal`` and ``test_..._unclaimed_seat`` were
run red against ``c4d8e2f6a1b3`` (NotNullViolation on seat deletion) and green
at ``e6f0a4b8c2d5``.
"""

from __future__ import annotations

import sqlalchemy as sa

from app import rls
from app.extensions import db
from app.feats.base import FEATContext
from app.feats.class_configuration.feat_class_002_modify_class_boundary import (
    execute_remove_student_seat,
)
from app.feats.identity_feat import remove_pending_student_seat
from app.models import ClassEconomy, HallPassLog, Seat, User
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_service import get_hall_pass_balance
from tests.helpers.destruction import manual_proof
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.canonical_session import request_principal
from tests.helpers.class_request import class_request
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3")


def _teacher_ctx(classroom) -> CanonicalContext:
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


def _seed_hall_pass(classroom, seat_id, tag, *, grants=1):
    """Grant ``grants`` passes to the seat and record one approved, consumed pass."""
    from app.feats.prod import record_hall_pass_log
    from app.services.entitlement_service import grant_hall_passes

    seat = db.session.get(Seat, seat_id)
    with FEATContext("FEAT-BYPASS-LEGACY", correlation_id=f"bypass:hp-life:{tag}"):
        grant_hall_passes(seat, grants, correlation_id=f"hp-life:{tag}")
    log = record_hall_pass_log(
        ctx=_teacher_ctx(classroom),
        requested_by_seat_id=seat_id,
        destination="Bathroom",
        reason="teacher_approved",
        idempotency_key=f"hp-life-log:{tag}",
    ).hall_pass_log
    db.session.commit()
    return log.id


def _logs(**where):
    clause = " AND ".join(f"{k} = :{k}" for k in where)
    return db.session.execute(
        sa.text(f"SELECT count(*) FROM hall_pass_logs WHERE {clause}"), where
    ).scalar()


def _unclaim(client, seat):
    return class_request(client, seat.class_id).post("/admin/student/unclaim", json=dict(
        seat_id=seat.id, claim_generation=seat.claim_generation,
        first_name="Fresh", last_name="Claim", confirmation="UNCLAIM",
    ))


def test_INV_PROD_007__schema_binds_the_row_to_its_requesting_seat(app):
    with app.app_context():
        fks = {
            fk["constrained_columns"][0]: fk["options"].get("ondelete")
            for fk in sa.inspect(db.engine).get_foreign_keys("hall_pass_logs")
            if fk["referred_table"] == "seats"
        }
        cols = {c["name"]: c for c in sa.inspect(db.engine).get_columns("hall_pass_logs")}
    assert fks["requested_by_seat_id"] == "CASCADE"
    assert cols["requested_by_seat_id"]["nullable"] is False
    assert fks.get("approved_by_seat_id") in (None, "SET NULL")
    assert cols.get("approved_by_seat_id", {"nullable": True})["nullable"] is True


def test_INV_PROD_007__destroying_the_requesting_seat_destroys_its_logs_only(app):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        removed, kept = classroom.students[0].seat.id, classroom.students[1].seat.id
        _seed_hall_pass(classroom, removed, "req-removed")
        kept_log = _seed_hall_pass(classroom, kept, "req-kept")

        with FEATContext("FEAT-CLASS-002", idempotency_key="hp-life:req"):
            db.session.execute(sa.text("DELETE FROM identity_profiles WHERE seat_id = :s"), {"s": removed})
            db.session.execute(sa.text("DELETE FROM seats WHERE id = :s"), {"s": removed})
        db.session.commit()

        assert _logs(requested_by_seat_id=removed) == 0
        assert db.session.get(HallPassLog, kept_log) is not None
        assert db.session.get(Seat, classroom.teacher_seat.id) is not None


def test_INV_PROD_007__removing_a_non_requesting_seat_keeps_the_requesters_history_and_usage(app):
    """Removing a seat that does not own the log leaves the requester's row and count intact."""
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        requester, other = classroom.students[0].seat.id, classroom.students[1].seat.id
        log_id = _seed_hall_pass(classroom, requester, "appr", grants=3)
        balance_before = get_hall_pass_balance(requester, classroom.class_id)

        with FEATContext("FEAT-CLASS-002", idempotency_key="hp-life:appr"):
            db.session.execute(sa.text("DELETE FROM identity_profiles WHERE seat_id = :s"), {"s": other})
            db.session.execute(sa.text("DELETE FROM seats WHERE id = :s"), {"s": other})
        db.session.commit()
        db.session.expire_all()

        row = db.session.get(HallPassLog, log_id)
        assert row is not None and row.requested_by_seat_id == requester
        assert _logs(requested_by_seat_id=requester) == 1
        assert get_hall_pass_balance(requester, classroom.class_id) == balance_before == 2


def test_INV_PROD_007__forced_removal_of_a_claimed_seat_with_hall_passes_succeeds(app):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        removed, kept = classroom.students[0].seat.id, classroom.students[1].seat.id
        _seed_hall_pass(classroom, removed, "forced")
        kept_log = _seed_hall_pass(classroom, kept, "forced-kept")

        result = execute_remove_student_seat(
            canonical_context=_teacher_ctx(classroom), class_id=classroom.class_id,
            seat_id=removed, force=True,
            correlation_id="hp-life:forced", idempotency_key="hp-life:forced",
        )
        assert result.success is True, result
        db.session.commit()
        db.session.expire_all()

        assert db.session.get(Seat, removed) is None
        assert _logs(requested_by_seat_id=removed) == 0
        assert db.session.get(HallPassLog, kept_log) is not None


def test_INV_PROD_007__removing_a_previously_claimed_now_unclaimed_seat_succeeds(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    seat = classroom.students[0].seat
    seat_id = seat.id
    kept_log = _seed_hall_pass(classroom, classroom.students[1].seat.id, "unclaim-kept")
    _seed_hall_pass(classroom, seat_id, "unclaim")

    response = _unclaim(client, seat)
    assert response.status_code == 200, response.get_json()
    db.session.expire_all()
    assert db.session.get(Seat, seat_id).user_id is None
    assert _logs(requested_by_seat_id=seat_id) == 1  # unclaim keeps seat-owned history

    # The direct FEAT call runs in pytest-flask's request, outside the client.
    from flask import session
    with client.session_transaction() as signed_in:
        session.update(signed_in)
    outcome = remove_pending_student_seat(
        canonical_context=_teacher_ctx(classroom), seat_id=seat_id,
        correlation_id="hp-life:remove-unclaimed",
        idempotency_key="hp-life:remove-unclaimed",
        principal=request_principal(),
    )
    db.session.commit()
    db.session.expire_all()

    assert outcome == "REMOVED"
    assert db.session.get(Seat, seat_id) is None
    assert _logs(requested_by_seat_id=seat_id) == 0
    assert db.session.get(HallPassLog, kept_log) is not None


def test_INV_PROD_007__class_destruction_destroys_every_log_and_spares_other_classes(client, app):
    other = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    # The other period's log is made inside that period (app/rls.py).
    with rls.class_context(db.session, other.class_id):
        other_log = _seed_hall_pass(other, other.students[0].seat.id, "other-class")
    for i, student in enumerate(classroom.students):
        _seed_hall_pass(classroom, student.seat.id, f"class-{i}")
    seat_ids = [s.id for s in Seat.query.filter_by(class_id=classroom.class_id, role="student")]

    response = class_request(client, classroom.class_id).post("/admin/students/bulk-delete",
                           json={"student_ids": seat_ids, **manual_proof(class_request(client, classroom.class_id), "roster", seat_ids),
                                 **valid_destruction_gate("DELETE CLASS")})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["class_deleted"] is True

    db.session.expire_all()
    assert db.session.get(ClassEconomy, classroom.class_id) is None
    assert _logs(class_id=classroom.class_id) == 0
    with rls.class_context(db.session, other.class_id):
        assert db.session.get(HallPassLog, other_log) is not None


@pytest.mark.preset_classroom  # this teacher's only class, so deleting its roster deletes the account
def test_INV_PROD_007__teacher_account_destruction_destroys_its_logs(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    teacher_user_id = classroom.teacher_user.id
    for i, student in enumerate(classroom.students):
        _seed_hall_pass(classroom, student.seat.id, f"acct-{i}")
    seat_ids = [s.id for s in Seat.query.filter_by(class_id=classroom.class_id, role="student")]

    response = class_request(client, classroom.class_id).post("/admin/students/bulk-delete",
                           json={"student_ids": seat_ids, **manual_proof(class_request(client, classroom.class_id), "roster", seat_ids),
                                 **valid_destruction_gate("DELETE TEACHER ACCOUNT")})
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.get_json()["account_deleted"] is True

    db.session.expire_all()
    assert db.session.get(User, teacher_user_id) is None
    assert _logs(class_id=classroom.class_id) == 0
