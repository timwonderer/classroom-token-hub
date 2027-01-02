"""The deferred Ledger creation-lineage guard refuses a NULL ``lineage_version``.

``require_ledger_v3_creation_lineage()`` runs at COMMIT for every new
``ledger_transaction`` row. Before migration ``c4d8e2f6a1b3`` it tested
``lineage_version <> 3``; ``NULL <> 3`` is NULL, so a new row carrying a real
version-three audit event and token but a NULL version committed. The database
must refuse such a row on its own, whatever the application helper does.

Each rejection test drives the real creation path and changes only the version
the audit helper writes back onto the row, so the event id, token and audit
event are genuine and the version is the only defect.

Mutation proof: ``test_..._null_version_is_rejected_at_commit`` was run red
against ``b1b2b4599b87`` (the row committed) and green at ``c4d8e2f6a1b3``.
"""

from decimal import Decimal
from unittest.mock import patch

import pytest
import sqlalchemy as sa

from app import db
from app.feats.base import FEATContext, audit_protected as _real_audit_protected
from app.models import Transaction
from app.services.ledger_settlement_service import settle_balances
from tests.helpers.ledger import provision_ledger_classroom, record_ledger_fixture

_GUARD_MESSAGE = "New Ledger effect requires canonical version-three creation lineage"


def _create(seat, key, *, written_version=3):
    """Create one Ledger row; the audit helper writes ``written_version`` back."""

    def audit_then_override(table_name, row, *args, **kwargs):
        _real_audit_protected(table_name, row, *args, **kwargs)
        if table_name == "ledger_transaction":
            row.lineage_version = written_version

    with patch("app.services.ledger_posting_service.audit_protected", audit_then_override):
        with FEATContext("FEAT-LED-001", idempotency_key=key):
            tx = record_ledger_fixture(
                seat_id=seat.id, class_id=seat.class_id,
                amount=Decimal("1.00"), type="deposit",
                description="v3 creation lineage fixture",
            )
        tx_id = tx.id
        db.session.commit()
    return tx_id


def test_INV_LED__null_lineage_version_is_rejected_at_commit(client, app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat = classroom.students[0].seat

    before = Transaction.query.filter_by(class_id=seat.class_id).count()
    with pytest.raises(sa.exc.DBAPIError, match=_GUARD_MESSAGE):
        _create(seat, "lineage-guard:null", written_version=None)
    db.session.rollback()

    assert Transaction.query.filter_by(class_id=seat.class_id).count() == before


@pytest.mark.parametrize("version", [1, 2, 4])
def test_INV_LED__wrong_lineage_version_is_rejected_at_commit(client, app, version):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat = classroom.students[0].seat

    with pytest.raises(sa.exc.DBAPIError, match=_GUARD_MESSAGE):
        _create(seat, f"lineage-guard:v{version}", written_version=version)
    db.session.rollback()


def test_INV_LED__valid_version_three_lineage_is_accepted(client, app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat = classroom.students[0].seat

    tx_id = _create(seat, "lineage-guard:v3")

    row = db.session.get(Transaction, tx_id)
    assert row.lineage_version == 3
    assert row.lineage_event_id is not None and row.lineage_token is not None


@pytest.mark.schema_owner  # disabling a trigger is the owner's DDL, as in a migration
def test_INV_LED__historical_rows_without_v3_lineage_are_unaffected(client, app):
    """The guard is AFTER INSERT only: existing pre-v3 rows are never re-checked.

    The historical row is seeded with the guard disabled, which is the only way
    such a row can exist today (it predates the guard). Re-enabled, the guard
    must not object when an unrelated row commits, nor when the historical row
    is later settled (an UPDATE of a non-lineage, write-once field).
    """
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat = classroom.students[0].seat

    trigger = sa.text(
        "ALTER TABLE ledger_transaction {} TRIGGER ledger_v3_creation_lineage_required"
    )
    db.session.execute(sa.text(trigger.text.format("DISABLE")))
    db.session.commit()
    try:
        historical_id = _create(seat, "lineage-guard:historical", written_version=None)
    finally:
        db.session.execute(sa.text(trigger.text.format("ENABLE")))
        db.session.commit()

    trig = db.session.execute(sa.text(
        "SELECT tgtype FROM pg_trigger WHERE tgname='ledger_v3_creation_lineage_required'"
    )).scalar_one()
    assert trig & 4 and not trig & (8 | 16)  # INSERT only; not DELETE, not UPDATE

    _create(seat, "lineage-guard:after-historical")
    with FEATContext("FEAT-LED-001", idempotency_key="lineage-guard:settle"):
        settle_balances(seat.id, seat.class_id)
    db.session.commit()

    assert db.session.get(Transaction, historical_id).lineage_version is None
