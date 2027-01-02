"""A failed class deletion leaves its cause in the log, and no data with it.

The route answers a generic failure, so the log is the only place the cause can
appear. Exception text must stay out of it: PostgreSQL's ``DETAIL`` quotes the
failing row, internal ids included (INV-ARC-005 §V, DOM-OPS-001 §7).
"""

from __future__ import annotations

import logging

import pytest
from sqlalchemy import event, text

from app.extensions import db
from app.feats.base import InvariantViolation, get_active_feat_name
from app.models import ClassEconomy
from tests.dom.identity.helpers import admin_delete_class, valid_destruction_gate
from tests.helpers.class_request import class_request
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.destruction import manual_proof

SENTINEL = "zz-sentinel-exception-text-4b1e"


def _delete(client, room):
    phrase = f"DELETE {room.economy.display_name}".upper()
    return admin_delete_class(
        class_request(client, room.class_id),
        **manual_proof(client, "class"), **valid_destruction_gate(phrase),
    )


def _deletion_log(caplog):
    """Every record as a handler would write it, traceback included."""
    return "\n".join(logging.Formatter().format(r) for r in caplog.records if "lass deletion" in r.getMessage())


def test_database_failure_logs_its_cause_without_row_values(client, app, caplog, monkeypatch):
    """A real constraint failure inside the FEAT's own transaction."""
    import app.routes.admin as admin_module

    initialize("ap_csp_p3", app)
    room = initialize_as_teacher("chemistry_p1", client, app)
    class_id, public_id = room.class_id, room.economy.class_public_id
    raised = []

    def violate(*, class_id, **_kwargs):
        try:
            db.session.execute(
                text("UPDATE classes SET join_code = NULL WHERE class_id = :class_id"), {"class_id": class_id},
            )
        except Exception as error:
            raised.append(error)
            raise

    monkeypatch.setattr(admin_module, "_destroy_class_scope_rows", violate)
    with caplog.at_level(logging.ERROR):
        response = _delete(client, room)

    assert response.status_code == 500
    assert response.get_json()["message"] == "Class deletion could not be confirmed."
    # PostgreSQL quotes the failing row, unless row-level security covers the table,
    # as it does for classes (migration a7c3e1f9b2d4). Either way the message exists,
    # and the log must hold none of it.
    message = str(raised[0])
    assert 'null value in column "join_code"' in message, "the database must have refused the row"
    log = _deletion_log(caplog)
    assert f"Class deletion failed for class {public_id}: IntegrityError sqlstate=23502 table=classes" in log
    assert "at=routes/admin.py:" in log
    assert class_id not in log
    assert "null value in column" not in log
    assert "Failing row" not in log
    db.session.expire_all()
    assert db.session.get(ClassEconomy, class_id) is not None


@pytest.mark.parametrize("error,status", [
    (RuntimeError(SENTINEL), 500),
    (InvariantViolation(SENTINEL), 409),
])
def test_final_class_failure_logs_its_cause_and_names_no_class(client, app, caplog, monkeypatch, error, status):
    room = initialize_as_teacher("chemistry_p1", client, app)
    identities = (room.class_id, room.economy.class_public_id, room.teacher_user_id)

    def fail(_teacher):
        raise error

    monkeypatch.setattr("app.services.teacher_destruction.delete_admin_account_rows", fail)
    with caplog.at_level(logging.ERROR):
        response = _delete(client, room)

    assert response.status_code == status
    log = _deletion_log(caplog)
    assert f"Final class deletion failed: {type(error).__name__} at=services/teacher_destruction.py:" in log
    assert SENTINEL not in log
    for identity in identities:
        assert str(identity) not in log


def test_final_class_commit_failure_logs_an_unconfirmed_outcome(client, app, caplog):
    """A commit that raises leaves the outcome uncertain, and no failure audit covers it."""
    room = initialize_as_teacher("chemistry_p1", client, app)
    identities = (room.class_id, room.economy.class_public_id, room.teacher_user_id)

    def lose_commit(_session):
        if get_active_feat_name() == "FEAT-IDEN-007":
            raise RuntimeError(SENTINEL)

    event.listen(db.session, "before_commit", lose_commit)
    try:
        with caplog.at_level(logging.ERROR):
            response = _delete(client, room)
    finally:
        event.remove(db.session, "before_commit", lose_commit)

    assert response.status_code == 500
    assert response.get_json()["message"] == "Account deletion could not be confirmed."
    log = _deletion_log(caplog)
    assert "Final class deletion unconfirmed: RuntimeError" in log
    assert SENTINEL not in log
    for identity in identities:
        assert str(identity) not in log
