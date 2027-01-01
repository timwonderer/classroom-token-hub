"""FEAT-IDEN-009 and FEAT-IDEN-102/107 accept only current local credentials."""

import pytest

from app import db
from app.feats.base import FEATContext
from app.models import CredentialOperation, PasskeyCredential, User, UserRole
from app.services import credential_lifecycle
from app.utils.encryption import decrypt_totp
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.passkey import (
    TestAuthenticator, finish_registration, finish_sign_in, make_passkey_missing, record_passkey,
    start_registration, start_sign_in, totp_code,
)
from tests.helpers.canonical_session import signed_in_user_id


def test_username_first_options_hide_account_existence(client, app):
    initialize_as_teacher("chemistry_p1", client, app)
    responses = [start_sign_in(client, username) for username in ("teacher.alice", "nonexistent")]
    assert [response.status_code for response in responses] == [200, 200]
    first, second = (response.get_json() for response in responses)
    for reply in (first, second):
        assert "allowCredentials" not in reply["publicKey"] or not reply["publicKey"]["allowCredentials"]
        reply["publicKey"].pop("challenge")
        reply.pop("binding")
    assert first == second


def test_enrollment_keeps_uuid_binding_and_removal_preserves_last_credential(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    make_passkey_missing(uid)
    authenticator = TestAuthenticator(uid)
    started = start_registration(client)
    assert started.status_code == 200, started.get_json()
    assert finish_registration(client, authenticator, started).status_code == 200
    assert PasskeyCredential.query.filter_by(user_id=uid).one().public_key_cose == authenticator.public_key
    signed_in = finish_sign_in(client, authenticator, start_sign_in(client, "teacher.alice"), count=0)
    assert signed_in.status_code == 200
    row = PasskeyCredential.query.filter_by(user_id=uid).one()
    denied = client.delete(f"/admin/passkey/{row.id}/delete", json={"totp_code": totp_code()})
    assert denied.status_code == 409, denied.get_json()
    assert denied.get_json()["code"] == "only_passkey"


@pytest.mark.parametrize("role", ["teacher", "sysadmin"])
@pytest.mark.parametrize("case", ["missing", "malformed", "incorrect"])
def test_enrollment_refuses_invalid_totp_without_changing_authority(client, app, role, case):
    if role == "teacher":
        user = initialize_as_teacher("chemistry_p1", client, app).teacher_user
        prefix = "/admin"
    else:
        username = "enrollment-operator"
        result = app.test_cli_runner().invoke(args=["create-sysadmin", "--username", username])
        assert result.exit_code == 0
        user = User.query.filter_by(user_role=UserRole.SYSADMIN).one()
        response = client.post("/sysadmin/login", data={
            "username": username,
            "totp_code": totp_code(decrypt_totp(user.totp_secret_encrypted)),
        })
        assert response.status_code == 302
        prefix = "/sysadmin"
    uid = user.id
    authority = user.current_session_nonce, user.credential_generation
    with client.session_transaction() as session:
        assert signed_in_user_id(session) == uid
        assert session["current_session_nonce"] == authority[0]
    keys = {row.id for row in PasskeyCredential.query.filter_by(user_id=uid)}
    assert not CredentialOperation.query.filter_by(user_id=uid).count()
    # At most three TOTP values are valid in the server's current time window.
    invalid = next(code for code in ("000000", "000001", "000002", "000003")
                   if not credential_lifecycle.evaluate_totp_code(user, code))
    payload = {"missing": {}, "malformed": {"totp_code": "invalid"}, "incorrect": {"totp_code": invalid}}[case]
    response = client.post(f"{prefix}/passkey/register/start", json=payload)

    assert response.status_code == 403
    assert response.get_json()["code"] == "proof_rejected"
    assert not CredentialOperation.query.filter_by(user_id=uid).count()
    assert {row.id for row in PasskeyCredential.query.filter_by(user_id=uid)} == keys
    db.session.refresh(user)
    assert (user.current_session_nonce, user.credential_generation) == authority
    with client.session_transaction() as session:
        assert signed_in_user_id(session) == uid
        assert session["current_session_nonce"] == authority[0]


def test_revocation_refuses_session_expired_after_lock_wait(client, app, monkeypatch):
    user = initialize_as_teacher("chemistry_p1", client, app).teacher_user
    uid = user.id
    key = record_passkey(uid)
    target = PasskeyCredential.query.filter_by(credential_id=key.id).one().id
    keys = {row.id for row in PasskeyCredential.query.filter_by(user_id=uid)}
    authority = user.current_session_nonce, user.credential_generation
    expiry = user.current_session_expires_at
    reserve = credential_lifecycle._reserve_management_slot

    with temporal.movable_clock(temporal.now()) as clock:
        def reserve_after_wait(principal, nonce):
            reserve(principal, nonce)
            clock.now = temporal.shifted(expiry, seconds=1)

        monkeypatch.setattr(credential_lifecycle, "_reserve_management_slot", reserve_after_wait)
        response = client.delete(f"/admin/passkey/{target}/delete", json={"totp_code": totp_code()})

    assert response.status_code == 401
    assert response.get_json()["code"] == "session_not_current"
    assert {row.id for row in PasskeyCredential.query.filter_by(user_id=uid)} == keys
    db.session.refresh(user)
    assert (user.current_session_nonce, user.credential_generation) == authority


@pytest.mark.parametrize("value,accepted", [(0, False), (1, False), (2, True)])
def test_counter_is_checked_against_active_row(client, app, value, accepted):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    authenticator = record_passkey(uid, sign_count=1)
    started = start_sign_in(client, "teacher.alice")
    response = finish_sign_in(client, authenticator, started, count=value)
    assert (response.status_code == 200) is accepted, response.get_json()
    stored = PasskeyCredential.query.filter_by(credential_id=authenticator.id).one()
    assert stored.sign_count == (2 if accepted else 1)


def test_verified_signature_without_a_binding_cannot_sign_in(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    authenticator = TestAuthenticator(uid)
    generation = db.session.get(User, uid).credential_generation
    started = start_sign_in(client, "teacher.alice")
    assert finish_sign_in(client, authenticator, started).status_code == 401
    assert db.session.get(User, uid).credential_generation == generation


def test_assertion_without_operation_binding_cannot_sign_in(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    authenticator = record_passkey(uid)
    generation = db.session.get(User, uid).credential_generation
    browser = app.test_client()
    options = start_sign_in(browser, "teacher.alice").get_json()
    response = browser.post("/admin/passkey/auth/finish", json={
        "credential": authenticator.assertion(options["publicKey"]),
    })
    assert response.status_code == 401
    assert db.session.get(User, uid).credential_generation == generation
    with browser.session_transaction() as session:
        assert "current_session_nonce" not in session


def test_sign_in_challenge_is_single_use(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    authenticator = record_passkey(uid)
    browser = app.test_client()
    started = start_sign_in(browser, "teacher.alice")
    with browser.session_transaction() as session:
        attempt = session["passkey_attempt"]
    assert finish_sign_in(browser, authenticator, started).status_code == 200
    replay = app.test_client()
    with replay.session_transaction() as session:
        session["passkey_attempt"] = attempt
    assert finish_sign_in(replay, authenticator, started, count=2).status_code == 401
    row = PasskeyCredential.query.filter_by(credential_id=authenticator.id).one()
    assert row.sign_count == 1


@pytest.mark.parametrize("stale", ["session", "generation"])
def test_enrollment_reclaims_only_superseded_operation(client, app, stale):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    authenticator = record_passkey(uid)
    started = start_registration(client)
    assert started.status_code == 200
    old_binding = started.get_json()["binding"]
    assert start_registration(client).get_json()["code"] == "operation_already_open"
    if stale == "session":
        assert finish_sign_in(client, authenticator, start_sign_in(client, "teacher.alice")).status_code == 200
    else:
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="test:advance-generation"):
            db.session.get(User, uid).credential_generation += 1
    retry = start_registration(client)
    assert retry.status_code == 200, retry.get_json()
    assert retry.get_json()["binding"] != old_binding
    assert db.session.get(CredentialOperation, old_binding) is None
