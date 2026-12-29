"""INV-ARC-019: the seat a context names is read inside that context's class."""
from app.services.context_resolver import CanonicalContext
from app.services.identity_service import get_context_seat
from tests.helpers.classroom_initializer import initialize


def _student_context(classroom, seat_id):
    return CanonicalContext(
        user_id=classroom.students[0].user.id, class_id=classroom.class_id,
        seat_id=seat_id, actor_role="student",
    )


def test_INV_ARC_019__context_seat_read_returns_the_seat_of_its_own_class(app):
    classroom = initialize("chemistry_p1", app)
    own_seat = classroom.students[0].seat

    assert get_context_seat(_student_context(classroom, own_seat.id)).id == own_seat.id


def test_INV_ARC_019__context_seat_read_finds_nothing_for_a_seat_of_another_class(app):
    classroom = initialize("chemistry_p1", app)
    other = initialize("ap_csp_p3", app)

    assert get_context_seat(_student_context(classroom, other.students[0].seat.id)) is None
