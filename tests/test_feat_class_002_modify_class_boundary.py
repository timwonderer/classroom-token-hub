"""
Tests for FEAT-CLASS-002: Modify Class Boundary

Covers:
- Authorization: non-teacher role rejected
- Scope mismatch: a seat or class outside the context is refused
- Confirmation: removal is blocked without the typed confirmation
- Happy paths: modify, provision, remove (roster deletion route)
"""

import pytest

from app.extensions import db
from app.models import Seat
from app.services.context_resolver import CanonicalContext
from app.feats.class_configuration.feat_class_002_modify_class_boundary import (
    execute_modify_student,
)
from app.feats.identity_feat import execute_provision_student_seat
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize
from tests.helpers.canonical_session import request_principal
from tests.helpers.class_request import class_request


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _teacher_context(classroom) -> CanonicalContext:
    """Build a teacher CanonicalContext from a ProvisionedClassroom."""
    return CanonicalContext(
        user_id=classroom.teacher_user_id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat_id,
        actor_role="teacher",
    )


def _student_context(classroom, student) -> CanonicalContext:
    """Build a student CanonicalContext for authorization tests."""
    return CanonicalContext(
        user_id=student.user_id,
        class_id=classroom.class_id,
        seat_id=student.seat_id,
        actor_role="student",
    )


# ---------------------------------------------------------------------------
# FEAT-CLASS-002: execute_modify_student
# ---------------------------------------------------------------------------


class TestModifyStudent:
    """Tests for execute_modify_student."""

    def test_happy_path_updates_student_name(self, app):
        """Happy path: teacher can update a student's name."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student = classroom.students[0]
            ctx = _teacher_context(classroom)

            result = execute_modify_student(
                canonical_context=ctx,
                class_id=classroom.class_id,
                seat_id=student.seat_id,
                first_name="Updated",
                last_name="Name",
                correlation_id="test:iden:modify:happy",
                idempotency_key="test:iden:modify:happy",
            )

            assert result.success is True
            assert result.seat_id == student.seat_id

    def test_unauthorized_non_teacher_rejected(self, app):
        """Authorization: student actor_role is rejected."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student = classroom.students[0]
            student_ctx = _student_context(classroom, student)

            result = execute_modify_student(
                canonical_context=student_ctx,
                class_id=classroom.class_id,
                seat_id=student.seat_id,
                first_name="Hacker",
                last_name="Attempt",
                correlation_id="test:iden:modify:unauthorized",
                idempotency_key="test:iden:modify:unauthorized",
            )

            assert result.success is False
            assert result.error_code == "UNAUTHORIZED"

    def test_scope_mismatch_rejected(self, app):
        """Scope: class_id in context differs from provided class_id."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student = classroom.students[0]
            ctx = _teacher_context(classroom)

            result = execute_modify_student(
                canonical_context=ctx,
                class_id="different-class-id",
                seat_id=student.seat_id,
                first_name="Name",
                last_name="Change",
                correlation_id="test:iden:modify:scope",
                idempotency_key="test:iden:modify:scope",
            )

            assert result.success is False
            assert result.error_code == "CLASS_SCOPE_MISMATCH"

    def test_rejects_empty_first_name(self, app):
        """Validation: empty first_name is rejected."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student = classroom.students[0]
            ctx = _teacher_context(classroom)

            result = execute_modify_student(
                canonical_context=ctx,
                class_id=classroom.class_id,
                seat_id=student.seat_id,
                first_name="   ",
                last_name="Valid",
                correlation_id="test:iden:modify:invalid",
                idempotency_key="test:iden:modify:invalid",
            )

            assert result.success is False
            assert result.error_code == "INVALID_NAME"


# ---------------------------------------------------------------------------
# FEAT-IDEN-006: execute_provision_student_seat
# ---------------------------------------------------------------------------


def _signed_in_teacher(classroom):
    from flask import session
    from tests.helpers.canonical_session import set_canonical_context
    ctx = _teacher_context(classroom)
    set_canonical_context(session, user_id=ctx.user_id, class_id=ctx.class_id, seat_id=ctx.seat_id, role="teacher")
    return ctx


class TestProvisionStudentSeat:
    """Tests for the IDENTITY-owned existing-class seat provisioning FEAT."""

    def test_happy_path_creates_new_seat(self, app):
        """Happy path: teacher can provision a new student seat."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            ctx = _signed_in_teacher(classroom)

            result = execute_provision_student_seat(
                canonical_context=ctx,
                class_id=classroom.class_id,
                first_name="New",
                last_name="Student",
                dedupe_code="NEWSTU01",
                has_received_rent_exemption=False,
                correlation_id="test:iden:provision:new",
                idempotency_key="test:iden:provision:new",
                principal=request_principal(),
            )

            assert result.success is True
            assert result.seat_id is not None
            seat = db.session.get(Seat, result.seat_id)
            assert seat is not None
            assert seat.class_id == classroom.class_id
            assert seat.role == "student"

    def test_unauthorized_non_teacher_rejected(self, app):
        """Authorization: student actor_role is rejected."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student = classroom.students[0]
            student_ctx = _student_context(classroom, student)

            result = execute_provision_student_seat(
                canonical_context=student_ctx,
                class_id=classroom.class_id,
                first_name="Bad",
                last_name="Actor",
                dedupe_code="BADACT01",
                has_received_rent_exemption=False,
                correlation_id="test:iden:provision:bad-actor",
                idempotency_key="test:iden:provision:bad-actor",
            )

            assert result.success is False
            assert result.error_code == "UNAUTHORIZED"

    def test_scope_mismatch_rejected(self, app):
        """Scope: class_id mismatch is rejected."""
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            ctx = _teacher_context(classroom)

            result = execute_provision_student_seat(
                canonical_context=ctx,
                class_id="wrong-class-id",
                first_name="Name",
                last_name="Here",
                dedupe_code="SCOPE001",
                has_received_rent_exemption=False,
                correlation_id="test:iden:provision:scope",
                idempotency_key="test:iden:provision:scope",
            )

            assert result.success is False
            assert result.error_code == "CLASS_SCOPE_MISMATCH"


# ---------------------------------------------------------------------------
# FEAT-CLASS-002 §IV.3: individual student removal (roster deletion route)
# ---------------------------------------------------------------------------


def _remove(client, class_id, seat_id, **gate):
    return class_request(client, class_id).post("/admin/students/bulk-delete", json={"student_ids": [seat_id], **gate})


def _confirmed():
    return valid_destruction_gate("DELETE STUDENTS")


def _exists(seat_id):
    db.session.expire_all()
    return db.session.get(Seat, seat_id) is not None


class TestRemoveStudentSeat:
    """Removal behaviour of /admin/students/bulk-delete."""

    def test_happy_path_removes_unclaimed_seat(self, client, app):
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            provisioned = execute_provision_student_seat(
                canonical_context=_signed_in_teacher(classroom),
                class_id=classroom.class_id,
                first_name="Temp",
                last_name="Student",
                dedupe_code="TEMPSTU1",
                has_received_rent_exemption=False,
                correlation_id="test:iden:provision:remove",
                idempotency_key="test:iden:provision:remove",
                principal=request_principal(),
            )
            assert provisioned.success is True
            db.session.commit()
            login_teacher(client, classroom)

            response = _remove(client, classroom.class_id, provisioned.seat_id, **_confirmed())

            assert response.status_code == 200, response.get_json()
            assert not _exists(provisioned.seat_id)

    def test_claimed_seat_blocked_without_confirmation(self, client, app):
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            seat_id = classroom.students[0].seat_id
            login_teacher(client, classroom)

            response = _remove(client, classroom.class_id, seat_id)

            assert response.status_code == 400, response.get_json()
            assert _exists(seat_id)

    def test_claimed_seat_removed_with_confirmation(self, client, app):
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            seat_id = classroom.students[0].seat_id
            login_teacher(client, classroom)

            response = _remove(client, classroom.class_id, seat_id, **_confirmed())

            assert response.status_code == 200, response.get_json()
            assert not _exists(seat_id)

    def test_unauthorized_non_teacher_rejected(self, client, app):
        with app.app_context():
            classroom = provision_classroom("chemistry_p1")
            student, classmate = classroom.students[:2]
            login_student(client, student)

            response = _remove(client, classroom.class_id, classmate.seat_id, **_confirmed())

            assert response.status_code in (302, 401, 403)
            assert _exists(classmate.seat_id)

    def test_scope_mismatch_rejected(self, client, app):
        """A seat outside the teacher's active class is not removed."""
        with app.app_context():
            other = initialize("ap_csp_p3", app)
            foreign_seat_id = other.students[0].seat_id
            classroom = provision_classroom("chemistry_p1")
            login_teacher(client, classroom)

            response = _remove(client, classroom.class_id, foreign_seat_id, **_confirmed())

            assert response.status_code == 404
            assert _exists(foreign_seat_id)
