"""DOM-OPS-002 §2.5: a rolled-back teacher destruction is audited by a separate execution."""
from datetime import timedelta

import pytest

from app import db
from app.feats.base import FEATContext, InvariantViolation, generate_correlation_id
from app.models import ClassEconomy, User
from app.services.teacher_lifecycle import destroy_stale_teacher
from app.utils.canonical_temporal_resolver import utc_now
from tests.dom.identity.helpers import valid_destruction_gate
from tests.helpers.destruction import account_gate_phrase
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.destruction import destruction_outcomes, manual_proof

_DENIED = b"Review the confirmation"


def _failed(response):
    data = response.data
    return b"Account deletion did not complete." in data and _DENIED not in data


def _fail_after_authorization(monkeypatch, error):
    def fail(_teacher):
        raise error
    monkeypatch.setattr("app.services.teacher_destruction.delete_admin_account_rows", fail)


def _delete_account(client, **overrides):
    payload = dict(request_type="account", **valid_destruction_gate(account_gate_phrase(client)),
                   **manual_proof(client))
    payload.update(overrides)
    return client.post("/admin/account-delete", data=payload, follow_redirects=True)


def _survives(room):
    db.session.expire_all()
    assert db.session.get(User, room.teacher_user_id) is not None
    assert db.session.get(ClassEconomy, room.class_id) is not None


@pytest.mark.parametrize("error,category", [
    (RuntimeError("injected"), "internal"),
    (InvariantViolation("injected"), "invariant"),
])
def test_manual_failure_after_authorization_is_audited_after_rollback(client, app, monkeypatch,
                                                                      error, category):
    room = initialize_as_teacher("chemistry_p1", client, app)
    before = destruction_outcomes()
    _fail_after_authorization(monkeypatch, error)

    assert _failed(_delete_account(client))

    _survives(room)
    assert destruction_outcomes()[len(before):] == [("failure", "interactive", category)]


def test_retention_failure_after_authorization_is_audited_after_rollback(app, monkeypatch):
    room = initialize("chemistry_p1", app)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="failure-audit:stale"):
        db.session.get(User, room.teacher_user_id).last_signed_in_at = utc_now() - timedelta(days=181)
    before = destruction_outcomes()
    _fail_after_authorization(monkeypatch, RuntimeError("injected"))

    with pytest.raises(RuntimeError, match="injected"):
        destroy_stale_teacher(user_id=room.teacher_user_id, correlation_id=generate_correlation_id(),
                              idempotency_key="failure-audit:retention")

    _survives(room)
    assert destruction_outcomes()[len(before):] == [("failure", "retention", "internal")]


def test_refused_destruction_records_no_failure(client, app):
    room = initialize_as_teacher("chemistry_p1", client, app)
    before = destruction_outcomes()

    response = _delete_account(client, destruction_scope="0" * 64)

    assert _DENIED in response.data
    _survives(room)
    assert destruction_outcomes() == before


def test_failed_failure_audit_keeps_the_original_failure_response(client, app, monkeypatch):
    from app.services import teacher_destruction_failure_audit as failure_audit
    room = initialize_as_teacher("chemistry_p1", client, app)
    before = destruction_outcomes()
    _fail_after_authorization(monkeypatch, RuntimeError("injected"))

    def unavailable(**_kwargs):
        raise RuntimeError("audit unavailable")
    monkeypatch.setattr(failure_audit, "_emit_failure_outcome", unavailable)

    assert _failed(_delete_account(client))

    _survives(room)
    assert destruction_outcomes() == before
