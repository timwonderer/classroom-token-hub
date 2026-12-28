"""DOM-IDEN-006 §VIII.3: a teacher with no class selected reaches class selection."""
from app.extensions import db
from app.feats.base import FEATContext
from app.models import User
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize_as_teacher


def _teacher_of_two_classes_with_none_selected(client, app):
    first = initialize_as_teacher("chemistry_p1", client, app)
    second = provision_classroom("ap_csp_p3")  # the same teacher's other class
    login_teacher(client, first)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="selector:none-selected"):
        user = db.session.get(User, first.teacher_user.id)
        user.last_active_class_id = None
        user.last_active_seat_id = None
    db.session.commit()
    return first, second


def test_DOM_IDEN_006__teacher_with_no_class_selected_reaches_the_selector(client, app):
    first, second = _teacher_of_two_classes_with_none_selected(client, app)

    response = client.get("/admin/select-class-context")

    assert response.status_code == 200
    for classroom in (first, second):
        assert f'value="{classroom.class_id}"'.encode() in response.data


def test_DOM_IDEN_006__teacher_with_no_class_selected_can_select_one(client, app):
    first, second = _teacher_of_two_classes_with_none_selected(client, app)

    response = client.post("/admin/select-class-context", data={"class_id": second.class_id})

    assert response.status_code == 302
    assert "/admin/login" not in response.headers["Location"]
    db.session.expire_all()
    user = db.session.get(User, first.teacher_user.id)
    assert user.last_active_class_id == second.class_id
    assert user.last_active_seat_id == second.teacher_seat.id
    assert client.get("/admin/students").status_code == 200


def test_DOM_IDEN_006__selector_refuses_a_class_the_teacher_does_not_own(client, app):
    first, _ = _teacher_of_two_classes_with_none_selected(client, app)

    response = client.post("/admin/select-class-context", data={"class_id": "not-a-class"})

    assert response.status_code == 400
    db.session.expire_all()
    assert db.session.get(User, first.teacher_user.id).last_active_class_id is None


def test_DOM_IDEN_006__selector_requires_a_signed_in_teacher(client, app):
    response = client.get("/admin/select-class-context")

    assert response.status_code == 302
    assert "/admin/login" in response.headers["Location"]


def test_DOM_IDEN_006__teacher_with_classes_and_none_selected_is_sent_to_the_selector(client, app):
    _teacher_of_two_classes_with_none_selected(client, app)

    first_hop = client.get("/admin/students")
    assert first_hop.headers["Location"].endswith("/admin/onboarding")
    assert client.get("/admin/onboarding").headers["Location"].endswith("/admin/select-class-context")


def test_DOM_IDEN_006__selecting_a_class_replaces_a_seat_pointer_from_another_class(client, app):
    first = initialize_as_teacher("chemistry_p1", client, app)
    second = provision_classroom("ap_csp_p3")
    login_teacher(client, first)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="selector:crossed"):
        db.session.get(User, first.teacher_user.id).last_active_seat_id = second.teacher_seat.id
    db.session.commit()
    assert client.get("/admin/select-class-context").status_code == 200

    client.post("/admin/select-class-context", data={"class_id": first.class_id})

    db.session.expire_all()
    user = db.session.get(User, first.teacher_user.id)
    assert (user.last_active_class_id, user.last_active_seat_id) == (first.class_id, first.teacher_seat.id)


def test_DOM_IDEN_006__student_cannot_open_the_teacher_selector(client, app):
    from tests.helpers.classroom_initializer import initialize_as_student

    initialize_as_student("chemistry_p1", client, app)

    response = client.get("/admin/select-class-context")

    assert response.status_code == 302
    assert "/admin/login" in response.headers["Location"]


def test_DOM_IDEN_006__selector_neither_lists_nor_accepts_another_teachers_class(client, app):
    first, _ = _teacher_of_two_classes_with_none_selected(client, app)
    foreign = provision_classroom("biology_block_a")  # another teacher's class; session untouched
    db.session.commit()

    assert foreign.class_id.encode() not in client.get("/admin/select-class-context").data
    response = client.post("/admin/select-class-context", data={"class_id": foreign.class_id})

    assert response.status_code == 400
    db.session.expire_all()
    user = db.session.get(User, first.teacher_user.id)
    assert (user.last_active_class_id, user.last_active_seat_id) == (None, None)


def test_DOM_IDEN_006__selector_links_to_the_create_class_form(client, app):
    _teacher_of_two_classes_with_none_selected(client, app)

    assert b'href="/admin/create-class"' in client.get("/admin/select-class-context").data
