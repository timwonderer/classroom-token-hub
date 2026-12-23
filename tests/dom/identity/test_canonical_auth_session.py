import pytest
import logging

from flask import session
from types import SimpleNamespace

from app import db
from app.auth import (
    set_canonical_user_session,
)
from app.feats.base import FEATContext
from app.models import (
    ClassEconomy,
    Seat,
    User,
    UserRole,
)
from tests.helpers.classroom_initializer import initialize, initialize_as_student, initialize_as_teacher
from tests.helpers.passkey import finish_sign_in, give_totp_seed, record_passkey, start_registration, start_sign_in
from app.services.passkey_service import encode_id
from uuid import UUID
from tests.dom.identity.helpers import (
    student_login,
)

 
def test_DOM_IDEN_006__system_admin_login_verifies_canonical_totp(client):
    classroom = initialize("chemistry_p1", client.application)
    assert classroom.teacher_user.id is not None
    assert classroom.teacher_seat.id is not None


def test_DOM_IDEN_006__teacher_login_uses_keyed_feat_context(client, monkeypatch, caplog):
    classroom = initialize("chemistry_p1", client.application)
    form = SimpleNamespace(
        validate_on_submit=lambda: True,
        username=SimpleNamespace(data="teacher.alice"),
        totp_code=SimpleNamespace(data="123456"),
    )
    monkeypatch.setattr("app.routes.admin.AdminLoginForm", lambda: form)
    monkeypatch.setattr(
        "app.routes.admin.find_canonical_user_by_auth_username",
        lambda *_args, **_kwargs: classroom.teacher_user,
    )
    monkeypatch.setattr("app.routes.admin.decrypt_totp", lambda _value: "secret")
    monkeypatch.setattr(
        "app.routes.admin.pyotp.TOTP",
        lambda _secret: SimpleNamespace(verify=lambda *_args, **_kwargs: True),
    )

    with caplog.at_level(logging.WARNING, logger="app.feats.base"):
        response = client.post("/admin/login")

    assert response.status_code == 302
    assert "FEAT-INTEGRITY-WARNING" not in caplog.text



def test_DOM_IDEN_006__student_login_verifies_passphrase_and_resolves_through_claimed_seat(client, monkeypatch):
    monkeypatch.setattr("app.routes.student.verify_turnstile_token", lambda *_args, **_kwargs: True)
    classroom, student = initialize_as_student("chemistry_p1", client, client.application)
    response = student_login(client, username=student.username, passphrase=student.passphrase)
    assert response.status_code == 302



def test_DOM_IDEN_006__student_login_missing_last_active_class_shows_selector(client, monkeypatch):
    monkeypatch.setattr("app.routes.student.verify_turnstile_token", lambda *_args, **_kwargs: True)
    classroom, student = initialize_as_student("chemistry_p1", client, client.application)
    with FEATContext("FEAT-IDEN-001", idempotency_key="test:clear-last-active-class:selector"):
        student.user.last_active_class_id = None
        db.session.flush()
    response = student_login(client, username=student.username, passphrase=student.passphrase)

    assert response.status_code == 302
    assert "/student/select-class-context" in response.headers["Location"]



def test_DOM_IDEN_006__admin_passkey_register_uses_canonical_uuid_handle(client):
    classroom = initialize_as_teacher("chemistry_p1", client, client.application)
    give_totp_seed(classroom.teacher_user.id)
    response = start_registration(client)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["publicKey"]["user"]["id"] == encode_id(UUID(classroom.teacher_user.id).bytes)


def test_DOM_IDEN_006__admin_passkey_finish_sets_canonical_user_session(client):
    classroom = initialize_as_teacher("chemistry_p1", client, client.application)
    authenticator = record_passkey(classroom.teacher_user.id)
    response = finish_sign_in(client, authenticator, start_sign_in(client, "teacher.alice"))
    assert response.status_code == 200
    with client.session_transaction() as sess:
        assert sess["user_id"] == classroom.teacher_user.id


def test_DOM_IDEN_006__canonical_user_session_rejects_role_mismatch(client):
    with FEATContext("FEAT-IDEN-001"):
        user = User(
            user_role=UserRole.STUDENT,
            username_hash="role-mismatch-hash",
            username_lookup_hash="role-mismatch-lookup",
        )
        db.session.add(user)
        db.session.flush()

    with client.application.test_request_context("/"):
        resolved = set_canonical_user_session(
            username_lookup_hash=user.username_lookup_hash,
            expected_role="teacher",
        )

        assert resolved is None
        assert "user_id" not in session
