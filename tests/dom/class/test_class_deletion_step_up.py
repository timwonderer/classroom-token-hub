"""Manual class destruction requires both deliberate confirmation and current proof."""

import pytest

from app import db
from app.models import ClassEconomy, Seat, User
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.destruction import manual_proof


@pytest.mark.parametrize("entry", ["class", "roster"])
def test_class_only_deletion_requires_current_bound_proof(app, client, entry, monkeypatch):
    sibling = initialize("ap_csp_p3", app)
    room = initialize_as_teacher("chemistry_p1", client, app)
    ids = [s.seat_id for s in room.students]
    active, retained = room.class_id, sibling.class_id
    uid = room.teacher_user_id
    if entry == "class":
        path = "/admin/join-code/delete"
        gate = valid_destruction_gate(f"DELETE {room.economy.display_name}".upper())
    else:
        path = "/admin/students/bulk-delete"
        gate = dict(student_ids=ids, **valid_destruction_gate("DELETE CLASS"))

    def refused(payload):
        response = client.post(path, json=payload)
        assert response.status_code == 400
        db.session.expire_all()
        assert db.session.get(User, uid).last_active_class_id == active
        assert Seat.query.filter_by(class_id=active, role="student").count() == len(ids)
        assert db.session.get(ClassEconomy, retained) is not None

    monkeypatch.setitem(app.config, "RATELIMIT_ENABLED", True)
    proof = manual_proof(client, entry, ids)
    refused(gate)
    refused(dict(gate, destruction_scope=proof["destruction_scope"]))
    other = "roster" if entry == "class" else "class"
    refused(dict(gate, **manual_proof(client, other, ids)))
    wrong = f"{(int(proof['totp_code']) + 1) % 1000000:06d}"
    refused(dict(gate, **{**proof, "totp_code": wrong}))
    limited = client.post(path, json={**gate, **proof})
    assert limited.status_code == 429
    db.session.expire_all()
    assert db.session.get(ClassEconomy, active) is not None


def test_class_only_proof_expires_and_cannot_follow_a_class_switch(app, client):
    sibling = initialize("ap_csp_p3", app)
    room = initialize_as_teacher("chemistry_p1", client, app)
    proof = manual_proof(client, "class")
    path = "/admin/join-code/delete"

    def gate(target):
        return valid_destruction_gate(f"DELETE {target.economy.display_name}".upper())

    with temporal.pinned_clock(temporal.shifted(temporal.now(), minutes=3)):
        assert client.post(path, json={**gate(room), **proof}).status_code == 400
        assert client.post("/admin/select-class-context", data={"class_id": sibling.class_id}).status_code == 302
        current = manual_proof(client, "class")
        stale = {**gate(sibling), **current, "destruction_scope": proof["destruction_scope"]}
        assert client.post(path, json=stale).status_code == 400
        assert client.post(path, json={**gate(sibling), **current}).status_code == 200
    db.session.expire_all()
    assert db.session.get(ClassEconomy, sibling.class_id) is None
    assert db.session.get(ClassEconomy, room.class_id) is not None
