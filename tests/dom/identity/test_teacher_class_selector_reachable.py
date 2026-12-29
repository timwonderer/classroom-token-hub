"""DOM-IDEN-006 §VIII.3: a teacher with no class selected reaches class selection."""
import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Seat, User
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.passkey import (
    finish_sign_in, give_totp_seed, make_passkey_missing, record_passkey, start_sign_in, totp_code,
)
from tests.test_login_hardening_s5 import _create_teacher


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


# -------- the stored selection yields no valid membership: principal only, never signed out

BACKGROUND = {"Sec-Fetch-Mode": "cors"}


def _teacher_with_unusable_selection(client, app, case="other_class"):
    """A signed-in teacher whose stored class and seat pointer do not name a membership."""
    first = initialize_as_teacher("chemistry_p1", client, app)
    second = provision_classroom("ap_csp_p3")  # the same teacher's other class
    login_teacher(client, first)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"selector:unusable:{case}"):
        user = db.session.get(User, first.teacher_user.id)
        if case == "missing":
            user.last_active_seat_id = None
        elif case == "other_class":
            user.last_active_seat_id = second.teacher_seat.id
        elif case == "other_user":
            user.last_active_seat_id = Seat.query.filter(
                Seat.class_id == first.class_id, Seat.role == "student", Seat.claimed_at.isnot(None),
            ).first().id
        elif case == "student_role":
            seat = db.session.get(Seat, first.teacher_seat.id)
            seat.role = "student"
            seat.claimed_at = temporal.now()
    db.session.commit()
    return first, second


def test_DOM_OPS_001__non_teacher_seat_warning_carries_no_internal_id(client, app, caplog):
    _teacher_with_unusable_selection(client, app, "student_role")
    with caplog.at_level("WARNING", logger="app.services.context_resolver"):
        client.get("/admin/students")
    [record] = [r for r in caplog.records if "non-teacher seat" in r.getMessage()]
    assert not record.args and not any(ch.isdigit() for ch in record.getMessage())


def _signed_in(client):
    with client.session_transaction() as sess:
        return sess.get("user_id")


@pytest.mark.parametrize("case", ["missing", "other_class", "other_user", "student_role"])
def test_DOM_IDEN_006__unusable_selection_reaches_the_selector_signed_in(client, app, case):
    first, second = _teacher_with_unusable_selection(client, app, case)

    hop = client.get("/admin/students")
    assert hop.status_code == 302 and hop.location.endswith("/admin/onboarding")
    assert client.get("/admin/onboarding").location.endswith("/admin/select-class-context")
    assert client.get("/admin/select-class-context").status_code == 200
    assert _signed_in(client) == first.teacher_user.id

    client.post("/admin/select-class-context", data={"class_id": second.class_id})
    assert client.get("/admin/students").status_code == 200


@pytest.mark.parametrize("case", ["missing", "other_class", "other_user", "student_role"])
def test_DOM_IDEN_006__unusable_selection_refuses_a_background_request_with_json(client, app, case):
    first, _ = _teacher_with_unusable_selection(client, app, case)

    response = client.get("/admin/students", headers=BACKGROUND)

    assert response.status_code == 403
    assert response.get_json()["code"] == "CLASS_SELECTION_REQUIRED"
    assert _signed_in(client) == first.teacher_user.id


def test_DOM_IDEN_006__unusable_selection_and_noncompliant_credentials_reach_security(client, app):
    first, _ = _teacher_with_unusable_selection(client, app)
    with app.app_context():
        make_passkey_missing(first.teacher_user.id)
    db.session.commit()

    for path in ("/admin/students", "/admin/select-class-context"):
        response = client.get(path)
        assert response.status_code == 302 and "tab=" in response.location, path
        assert client.get(response.location).status_code == 200, path
    assert _signed_in(client) == first.teacher_user.id


@pytest.mark.parametrize("ending", ["superseded", "expired"])
def test_DOM_IDEN_003__unusable_selection_does_not_keep_a_finished_sign_in(client, app, ending):
    first, _ = _teacher_with_unusable_selection(client, app)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"selector:{ending}"):
        user = db.session.get(User, first.teacher_user.id)
        if ending == "superseded":
            user.current_session_nonce = "another-sign-in"
        else:
            user.current_session_expires_at = temporal.shifted(temporal.now(), minutes=-1)
    db.session.commit()

    response = client.get("/admin/students")

    assert response.status_code == 302 and "/admin/login" in response.location
    assert _signed_in(client) is None


def test_DOM_IDEN_006__teacher_with_no_class_at_all_reaches_create_class(client, app, monkeypatch):
    teacher, secret = _create_teacher("no_classes_yet")
    monkeypatch.setattr("app.routes.admin.verify_turnstile_token", lambda *a, **k: True)
    client.post("/admin/login", data={"username": "no_classes_yet", "totp_code": totp_code(secret)})

    response = client.get("/admin/select-class-context", follow_redirects=True)

    assert response.status_code == 200
    assert response.request.path == "/admin/create-class"
    assert len(response.history) == 2  # selector, onboarding, form: no loop


def _sole_class_teacher(client, app, *, selected):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    teacher_id = classroom.teacher_user.id
    with app.app_context():
        give_totp_seed(teacher_id)
    if not selected:  # what deleting the selected class leaves behind: ON DELETE SET NULL
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="selector:sole-unselected"):
            user = db.session.get(User, teacher_id)
            user.last_active_class_id = user.last_active_seat_id = None
    db.session.commit()
    with client.session_transaction() as sess:
        sess.clear()
    return classroom


def _stored_selection(user_id):
    db.session.expire_all()
    user = db.session.get(User, user_id)
    return user.last_active_class_id, user.last_active_seat_id


def test_DOM_IDEN_006__totp_sign_in_does_not_select_a_sole_class(client, app, monkeypatch):
    classroom = _sole_class_teacher(client, app, selected=False)
    monkeypatch.setattr("app.routes.admin.verify_turnstile_token", lambda *a, **k: True)

    response = client.post(
        "/admin/login?next=/admin/students",
        data={"username": "teacher.alice", "totp_code": totp_code()},
        follow_redirects=True,
    )

    assert response.request.path == "/admin/select-class-context"
    assert _stored_selection(classroom.teacher_user.id) == (None, None)


def test_DOM_IDEN_006__totp_sign_in_keeps_a_stored_selection(client, app, monkeypatch):
    classroom = _sole_class_teacher(client, app, selected=True)
    monkeypatch.setattr("app.routes.admin.verify_turnstile_token", lambda *a, **k: True)

    response = client.post(
        "/admin/login?next=/admin/students",
        data={"username": "teacher.alice", "totp_code": totp_code()},
    )

    assert response.location.endswith("/admin/students")
    assert client.get("/admin/students").status_code == 200
    assert _stored_selection(classroom.teacher_user.id) == (classroom.class_id, classroom.teacher_seat.id)


def test_DOM_IDEN_006__passkey_sign_in_with_no_selection_ends_at_the_selector(client, app):
    classroom = _sole_class_teacher(client, app, selected=False)
    with app.app_context():
        authenticator = record_passkey(classroom.teacher_user.id)
    db.session.commit()

    signed_in = finish_sign_in(client, authenticator, start_sign_in(client, "teacher.alice"))
    assert signed_in.status_code == 200, signed_in.get_json()
    response = client.get(signed_in.get_json()["redirect"], follow_redirects=True)

    assert response.request.path == "/admin/select-class-context"
    assert _stored_selection(classroom.teacher_user.id) == (None, None)
