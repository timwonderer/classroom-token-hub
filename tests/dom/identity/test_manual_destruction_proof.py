"""FEAT-IDEN-007. Confirmation, current TOTP and scope are independent requirements."""

import pytest

from app import db
from app.feats.base import FEATContext
from app.models import ClassEconomy, User
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers.destruction import account_gate_phrase
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.destruction import manual_proof
from tests.helpers.passkey import make_passkey_missing, make_totp_noncompliant
from tests.helpers.class_request import class_request


def _submission(client, room, entry):
    ids = [student.seat.id for student in room.students]
    proof = manual_proof(class_request(client, room.class_id), entry, ids)
    if entry == "roster":
        return "/admin/students/bulk-delete", dict(
            student_ids=ids, **valid_destruction_gate("DELETE TEACHER ACCOUNT"), **proof)
    if entry == "class":
        return "/admin/join-code/delete", dict(
            **valid_destruction_gate(f"DELETE {room.economy.display_name}".upper()), **proof)
    return "/admin/account-delete", dict(
        request_type="account", **valid_destruction_gate(account_gate_phrase(client)), **proof)


@pytest.mark.parametrize("entry", ["account", "roster", "class"])
@pytest.mark.parametrize("invalid", ["no_code", "malformed", "wrong_purpose", "claim_changed"])
def test_manual_destruction_requires_fresh_proof_for_exact_scope(client, app, entry, invalid):
    room = initialize_as_teacher("chemistry_p1", client, app)
    uid, cid = room.teacher_user.id, room.class_id
    url, payload = _submission(client, room, entry)
    if invalid == "no_code":
        del payload["totp_code"]
    elif invalid == "malformed":
        payload["totp_code"] = "invalid"
    elif invalid == "wrong_purpose":
        alternate = "class" if entry == "account" else "account"
        payload["destruction_scope"] = manual_proof(client, alternate)["destruction_scope"]
    else:
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="destruction:claim-change"):
            room.students[0].seat.claim_generation += 1
    if entry == "account":
        result = client.post(url, data=payload)
        assert result.status_code == 302 and result.location.endswith("/admin/account-delete")
    else:
        result = class_request(client, cid).post(url, json=payload)
        assert result.status_code == 400
        assert "did not complete" in result.get_json()["message"]
    db.session.expire_all()
    assert db.session.get(User, uid) is not None
    assert db.session.get(ClassEconomy, cid) is not None


@pytest.mark.parametrize("weak", [False, True])
def test_account_destruction_checks_seed_floor_independently_of_passkey(client, app, weak, monkeypatch):
    room = initialize_as_teacher("chemistry_p1", client, app)
    uid = room.teacher_user.id
    if not weak:
        make_passkey_missing(uid)
    url, payload = _submission(client, room, "account")
    if weak:
        # The verifier itself refuses to construct an undersized seed.
        # A floor violation must be denied before calling it at all.
        make_totp_noncompliant(uid)
        monkeypatch.setattr("app.services.teacher_destruction_proof.evaluate_totp_code",
                            lambda *_: pytest.fail("weak seed reached verifier"))
    result = client.post(url, data=payload)
    assert result.status_code == 302
    assert result.location.endswith("/admin/account-delete" if weak else "/admin/login")
    db.session.expire_all()
    assert (db.session.get(User, uid) is not None) == weak
