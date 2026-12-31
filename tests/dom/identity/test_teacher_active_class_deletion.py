"""FEAT-CLASS-006 §VI and DOM-IDEN-006 §VIII.3 through the teacher pages."""
import pytest

from app import db
from app.models import ClassEconomy, User
from tests.helpers.destruction import manual_proof
from tests.helpers.class_request import class_request
from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
from tests.helpers import passkey
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.class_request import public_class_id


def _delete_temporary_class(app, client, entry):
    key = None
    survivors = []
    if entry != "sole_survivor":
        other = initialize("ap_csp_p3", app)
        survivors.append((other.class_id, other.teacher_seat.id))
    first = initialize_as_teacher("chemistry_p1", client, app)
    survivors.append((first.class_id, first.teacher_seat.id))
    teacher_id = first.teacher_user.id

    if entry == "passkey":
        key = passkey.TestAuthenticator(teacher_id)
        started = passkey.start_registration(client)
        registered = passkey.finish_registration(client, key, started, name="Recovery test")
        assert registered.status_code == 200
        # Enrollment signs the teacher out. Return through the real sign-in ceremony.
        signed_in = passkey.finish_sign_in(client, key, passkey.start_sign_in(client, "teacher.alice"))
        assert signed_in.status_code == 200

    created = client.post("/admin/create-class", data={
        "class_display_name": "Temporary lab", "first_name": "Temporary",
        "last_name": "Instructor", "class_timezone": "America/Los_Angeles",
    })
    assert created.status_code == 302 and created.location.endswith("/admin/")
    db.session.expire_all()
    teacher = db.session.get(User, teacher_id)
    deleted_id = teacher.last_active_class_id
    assert deleted_id and deleted_id not in dict(survivors)
    session_start = teacher.current_session_started_at
    page = client.get("/admin/class-delete")
    assert b"Your teacher account is not deleted by this." in page.data
    deleted = admin_delete_class(class_request(client, deleted_id), **manual_proof(client, "class"), **valid_destruction_gate("DELETE TEMPORARY LAB"))
    assert deleted.status_code == 200 and deleted.json["status"] == "success"
    db.session.expire_all()
    assert db.session.get(ClassEconomy, deleted_id) is None
    teacher = db.session.get(User, teacher_id)
    assert teacher.current_session_started_at == session_start
    assert (teacher.last_active_class_id, teacher.last_active_seat_id) == (None, None)

    return teacher, survivors, deleted_id, deleted.json.get("redirect", "/admin/"), key


def test_DOM_IDEN_005__no_validated_membership_does_not_offer_creation_as_recovery(app, client, monkeypatch):
    # Signup cannot produce a seatless teacher. Simulate validation returning
    # nothing after a real deletion, without constructing an invalid principal.
    _delete_temporary_class(app, client, "sole_survivor")
    monkeypatch.setattr("app.routes.admin._get_validated_teacher_class_options", lambda user_id: [])
    response = client.get("/admin/onboarding", follow_redirects=True)
    assert response.request.path == "/admin/login"
    for refused in (client.get("/admin/select-class-context"), client.get("/admin/create-class"),
                    client.post("/admin/create-class")):
        assert refused.status_code == 302 and refused.location.split("?")[0].endswith("/admin/login")


@pytest.mark.parametrize("entry", ["dashboard", "totp", "passkey", "sole_survivor"])
def test_FEAT_CLASS_006__DOM_IDEN_006__teacher_selects_a_surviving_class_after_deleting_an_empty_active_class(app, client, entry):
    teacher, survivors, deleted_id, landing, key = _delete_temporary_class(app, client, entry)
    if entry in ("totp", "passkey"):
        assert client.post("/admin/logout").status_code == 302
    if entry == "totp":
        page = client.post("/admin/login", data={
            "username": "teacher.alice", "totp_code": passkey.totp_code(),
        }, follow_redirects=True)
    elif entry == "passkey":
        signed_in = passkey.finish_sign_in(client, key, passkey.start_sign_in(client, "teacher.alice"), count=2)
        assert signed_in.status_code == 200
        page = client.get(signed_in.json["redirect"], follow_redirects=True)
    else:
        page = client.get(landing, follow_redirects=True)

    assert page.status_code == 200 and page.request.path == "/admin/select-class-context"
    assert all(hop.request.path != "/admin/create-class" for hop in page.history)
    assert deleted_id.encode() not in page.data
    assert b"TEMPORARY INSTRUCTOR" not in page.data.upper()
    assert b"ALICE TEACHER" not in page.data.upper()
    for class_id, _ in survivors:
        assert f'value="{public_class_id(class_id)}"'.encode() in page.data
    db.session.expire_all()
    assert (teacher.last_active_class_id, teacher.last_active_seat_id) == (None, None)
    chosen, seat = survivors[0]
    dashboard = client.post("/admin/select-class-context", data={"class_public_id": public_class_id(chosen)}, follow_redirects=True)
    assert dashboard.status_code == 200 and dashboard.request.path == "/admin/"
    db.session.expire_all()
    assert (teacher.last_active_class_id, teacher.last_active_seat_id) == (chosen, seat)
