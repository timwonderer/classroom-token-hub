"""Local, purpose-bound passkey proof for TOTP replacement (FEAT-IDEN-106)."""
from urllib.parse import unquote, urlsplit

import pytest

from app import db
from app.models import CredentialOperation, User
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.passkey import give_totp_seed, record_passkey, totp_code


def _start(client, authenticator, prefix="/admin", *, count=1):
    issued = client.post(f"{prefix}/totp/replace/challenge")
    assert issued.status_code == 200, issued.get_json()
    options = issued.get_json()
    client.totp_replacement_binding = options["binding"]
    return client.post(f"{prefix}/totp/replace/start", json={
        "binding": options["binding"], "credential": authenticator.assertion(options["publicKey"], count=count),
    })


def _confirm(client, code, prefix="/admin"):
    return client.post(f"{prefix}/totp/replace/confirm", json={
        "code": code, "binding": client.totp_replacement_binding,
    })


def test_replacement_commits_once_after_new_seed_is_proven(client, app):
    principal = initialize_as_teacher("chemistry_p1", client, app).teacher_user
    uid = principal.id
    give_totp_seed(uid)
    authenticator = record_passkey(uid)
    original = db.session.get(User, uid).totp_secret_encrypted
    generation = db.session.get(User, uid).credential_generation

    staged = _start(client, authenticator)
    assert staged.status_code == 200, staged.get_json()
    assert db.session.get(User, uid).totp_secret_encrypted == original
    operation = CredentialOperation.query.filter_by(user_id=uid).one()
    assert operation.pending_totp_encrypted and operation.challenge_hash is None
    rejected = _confirm(client, "invalid")
    assert rejected.status_code == 400
    assert db.session.get(User, uid).totp_secret_encrypted == original

    accepted = _confirm(client, totp_code(staged.get_json()["secret"]))
    assert accepted.status_code == 200, accepted.get_json()
    principal = db.session.get(User, uid)
    assert principal.credential_generation == generation + 1
    assert principal.current_session_nonce is None
    assert principal.totp_secret_encrypted != original
    assert CredentialOperation.query.filter_by(user_id=uid).count() == 0


@pytest.mark.parametrize("changed", ["challenge", "binding", "handle", "flags"])
def test_wrong_step_up_leaves_no_pending_secret(client, app, changed):
    principal = initialize_as_teacher("chemistry_p1", client, app).teacher_user
    uid = principal.id
    authenticator = record_passkey(uid)
    options = client.post("/admin/totp/replace/challenge").get_json()
    public_key = options["publicKey"]
    kwargs = {}
    binding = options["binding"]
    if changed == "challenge":
        public_key = dict(public_key, challenge="A" * 43)
    elif changed == "binding":
        binding = "00000000-0000-0000-0000-000000000000"
    elif changed == "handle":
        kwargs["handle"] = bytes(16)
    else:
        kwargs["flags"] = 1
    refused = client.post("/admin/totp/replace/start", json={
        "binding": binding, "credential": authenticator.assertion(public_key, **kwargs),
    })
    assert refused.status_code in (400, 403, 404, 409)
    assert CredentialOperation.query.filter_by(user_id=uid).one().pending_totp_encrypted is None


def test_stale_confirm_cannot_target_another_operation(client, app):
    principal = initialize_as_teacher("chemistry_p1", client, app).teacher_user
    authenticator = record_passkey(principal.id)
    started = _start(client, authenticator)
    assert started.status_code == 200
    uid = principal.id
    original_seed = principal.totp_secret_encrypted
    generation = principal.credential_generation
    response = client.post("/admin/totp/replace/confirm", json={
        "binding": "00000000-0000-0000-0000-000000000000",
        "code": totp_code(started.get_json()["secret"]),
    })
    assert response.status_code in (400, 403, 404, 409)
    db.session.expire_all()
    unchanged = db.session.get(User, uid)
    assert unchanged.totp_secret_encrypted == original_seed
    assert unchanged.credential_generation == generation
    pending = db.session.get(CredentialOperation, started.get_json()["binding"])
    assert pending.pending_totp_encrypted


def test_authenticator_label_without_a_session_username_has_no_user_id(client, app, monkeypatch):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user.id
    give_totp_seed(uid)
    authenticator = record_passkey(uid)
    uris = []
    monkeypatch.setattr("app.routes.totp_replacement._qr_data_uri", uris.append)
    with client.session_transaction() as sess:
        del sess["admin_auth_username"]

    assert _start(client, authenticator).status_code == 200
    assert unquote(urlsplit(uris[0]).path).split(":")[-1] == "Teacher"
