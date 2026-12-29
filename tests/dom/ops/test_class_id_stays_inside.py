"""DOM-OPS-001 §7: ``classes.class_id`` stays inside the database.

A page names a class by ``class_public_id``, and a class selector resolves the
public id it is sent back to a ``class_id`` before the ownership or membership
check. Selecting by public id is covered where each selector is tested
(``tests/dom/identity``); this file holds the boundary.
"""
import pytest

from app.extensions import db
from app.models import User
from tests.helpers.class_request import public_class_id
from tests.helpers.classroom_initializer import initialize, initialize_as_student, initialize_as_teacher

TEACHER_PAGES = (
    "/admin/", "/admin/select-class-context", "/admin/students", "/admin/payroll",
    "/admin/announcements/create",
)
STUDENT_PAGES = ("/student/dashboard", "/student/select-class-context")
NAV_SWITCH = "/admin/current-class"
TEACHER_SELECT = "/admin/select-class-context"
STUDENT_SELECT = "/student/select-class-context"


def _active_class(user_id):
    db.session.expire_all()
    return db.session.get(User, user_id).last_active_class_id


@pytest.mark.parametrize("path", TEACHER_PAGES)
def test_DOM_OPS_001_S7__teacher_page_does_not_carry_the_class_id(client, app, path):
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    response = client.get(path)

    assert response.status_code == 200
    assert classroom.class_id not in response.get_data(as_text=True)


@pytest.mark.parametrize("path", STUDENT_PAGES)
def test_DOM_OPS_001_S7__student_page_does_not_carry_the_class_id(client, app, path):
    classroom, _student = initialize_as_student("chemistry_p1", client, app)

    response = client.get(path)

    assert response.status_code == 200
    assert classroom.class_id not in response.get_data(as_text=True)


@pytest.mark.parametrize("path", ("/admin/", TEACHER_SELECT))
def test_DOM_OPS_001_S7__teacher_selector_offers_the_public_id(client, app, path):
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    page = client.get(path).get_data(as_text=True)

    assert f'<option value="{public_class_id(classroom.class_id)}"' in page


def test_DOM_OPS_001_S7__student_selector_offers_the_public_id(client, app):
    classroom, _student = initialize_as_student("chemistry_p1", client, app)

    page = client.get(STUDENT_SELECT).get_data(as_text=True)

    assert f'<option value="{public_class_id(classroom.class_id)}"' in page


@pytest.mark.parametrize("field", ("class_public_id", "class_id"))
def test_DOM_OPS_001_S7__nav_switcher_refuses_an_internal_class_id(client, app, field):
    other = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    response = client.post(NAV_SWITCH, json={field: other.class_id})

    assert response.status_code in (400, 403)
    assert _active_class(classroom.teacher_user.id) == classroom.class_id


@pytest.mark.parametrize("field", ("class_public_id", "class_id"))
def test_DOM_OPS_001_S7__teacher_selector_refuses_an_internal_class_id(client, app, field):
    other = initialize("ap_csp_p3", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    response = client.post(TEACHER_SELECT, data={field: other.class_id})

    assert response.status_code == 400
    assert _active_class(classroom.teacher_user.id) == classroom.class_id


@pytest.mark.parametrize("field", ("class_public_id", "class_id"))
def test_DOM_OPS_001_S7__student_selector_refuses_an_internal_class_id(client, app, field):
    classroom, _student = initialize_as_student("chemistry_p1", client, app)

    response = client.post(STUDENT_SELECT, data={field: classroom.class_id})

    assert response.status_code == 302
    assert not response.headers["Location"].endswith("/student/dashboard")


def test_INV_ARC_004__nav_switcher_refuses_another_teachers_class(client, app):
    foreign = initialize("biology_block_a", app)
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    response = client.post(NAV_SWITCH, json={"class_public_id": public_class_id(foreign.class_id)})

    assert response.status_code == 403
    assert _active_class(classroom.teacher_user.id) == classroom.class_id


def test_INV_ARC_004__nav_switcher_answers_an_unknown_class_like_a_foreign_one(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)

    response = client.post(NAV_SWITCH, json={"class_public_id": "no-such-class"})

    assert response.status_code == 403
    assert _active_class(classroom.teacher_user.id) == classroom.class_id


def test_INV_ARC_004__student_selector_refuses_a_class_without_a_claimed_seat(client, app):
    foreign = initialize("biology_block_a", app)
    classroom, student = initialize_as_student("chemistry_p1", client, app)

    response = client.post(STUDENT_SELECT, data={"class_public_id": public_class_id(foreign.class_id)})

    assert response.status_code == 302
    assert not response.headers["Location"].endswith("/student/dashboard")
    assert _active_class(student.user.id) == classroom.class_id
