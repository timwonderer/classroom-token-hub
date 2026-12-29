"""INV-ARC-019: a context naming another class's seat finds no seat."""

from __future__ import annotations

from app.feats.class_configuration.feat_class_008_acknowledge_unpaid_work_notice import (
    execute_acknowledge_unpaid_work_notice,
)
from app.services.context_resolver import CanonicalContext
from tests.helpers.classroom_initializer import initialize, initialize_as_student


def test_INV_ARC_019__student_page_ignores_a_seat_from_another_class(client, app, monkeypatch):
    other = initialize("ap_csp_p3", app)
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    mixed = CanonicalContext(
        user_id=student.user.id, class_id=classroom.class_id,
        seat_id=other.students[0].seat.id, actor_role="student",
    )
    monkeypatch.setattr("app.routes.student.resolve_canonical_context", lambda: mixed)

    response = client.get("/student/help-support")

    assert response.status_code == 302
    assert "/student/dashboard" in response.headers["Location"]


def test_INV_ARC_019__teacher_feat_refuses_a_seat_from_another_class(app):
    classroom = initialize("chemistry_p1", app)
    other = initialize("ap_csp_p3", app)
    mixed = CanonicalContext(
        user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=other.teacher_seat.id, actor_role="teacher",
    )

    result = execute_acknowledge_unpaid_work_notice(canonical_context=mixed, class_id=classroom.class_id)

    assert not result.success
    assert result.error_code == "SEAT_NOT_CLASS_TEACHER"
