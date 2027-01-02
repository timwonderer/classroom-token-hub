"""Seat deletion acts only on the active class (INV-ARC-004 §V.1).

Teacher ownership is not class scope: a teacher who owns two classes may delete seats only in the
class they are acting in. Two classes of one teacher and a class of another.
"""
from __future__ import annotations

import pytest

from app import db, rls
from app.feats.base import FEATContext
from app.models import Seat
from app.utils.student_deletion import remove_student_from_teacher_scope
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.helpers.class_request import class_request


def _student_seat(class_id):
    return Seat.query.filter_by(class_id=class_id, role="student").order_by(Seat.id).first().id


@pytest.fixture
def rooms(app):
    own, same_teacher, other_teacher = (
        initialize(key, app) for key in ("chemistry_p1", "ap_csp_p3", "biology_block_a"))
    assert own.teacher_user_id == same_teacher.teacher_user_id != other_teacher.teacher_user_id
    return own, same_teacher, other_teacher


@pytest.mark.parametrize("target", [1, 2])
def test_INV_ARC_004__bulk_delete_refuses_a_seat_outside_the_active_class(client, app, rooms, target):
    own, foreign = rooms[0], rooms[target]
    login_teacher(client, own)
    with app.app_context():
        seat_id = _student_seat(foreign.class_id)
    response = class_request(client, own.class_id).post("/admin/students/bulk-delete",
                           json={"student_ids": [seat_id], **valid_destruction_gate("DELETE STUDENTS")})
    assert response.status_code == 404
    with app.app_context():
        assert db.session.get(Seat, seat_id) is not None


def test_INV_ARC_004__removal_refuses_a_seat_of_another_class_of_the_same_teacher(app, rooms):
    own, same_teacher, _ = rooms
    with app.app_context():
        seat_id = _student_seat(same_teacher.class_id)
        with pytest.raises(ValueError), FEATContext("FEAT-IDEN-006", idempotency_key="scope:foreign"):
            remove_student_from_teacher_scope(seat_id, own.teacher_user_id, own.class_id)
        assert db.session.get(Seat, seat_id) is not None


def test_INV_ARC_004__removal_still_deletes_a_seat_of_the_active_class(app, rooms):
    own = rooms[0]
    with app.app_context():
        seat_id = _student_seat(own.class_id)
        # The teacher's removal request is in the class being acted in (app/rls.py).
        with rls.class_context(db.session, own.class_id), \
                FEATContext("FEAT-IDEN-006", idempotency_key="scope:own"):
            remove_student_from_teacher_scope(seat_id, own.teacher_user_id, own.class_id)
        assert db.session.get(Seat, seat_id) is None
