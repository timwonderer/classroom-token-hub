"""F9: the roster's batch balance read is one statement.

``get_batch_balances_by_class_seat`` (the only caller is
``roster_view_model.py``, behind the teacher's Student Management roster)
used to read the posted snapshot and the pending-transaction sum as two
separate statements. ``_available_balance_expression`` (the single-seat read)
already documents exactly this race (#1364): a settlement committing between
the two round trips moves a transaction out of "pending" after the first
statement already read the stale posted figure, and the amount is counted in
neither. This is proven the decisive way (statement text, not a hold-and-wait
race) for the same reason ``test_hall_pass_concurrency_guards.py`` gives: an
implicit lock from a foreign key can make a timing-based test pass whether or
not the real fix is present, but there is no such table-level trick for
"how many SQL statements were sent" — that is exactly what changed.

Earnings on the same read are labor-derived income only (SPEC-ITR-001 §10A).
"""

from __future__ import annotations

from decimal import Decimal

import pytest
import sqlalchemy as sa

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Transaction
from app.services.ledger_balance_query_service import get_batch_balances_by_class_seat
from tests.helpers.classroom_initializer import initialize_as_student
from tests.helpers.class_domain import record_earned_payroll
from tests.helpers.ledger import (
    create_ledger_idempotent_transaction,
    create_ledger_pending_transaction,
    settle_ledger_balances,
)


@pytest.fixture
def seat(app, client):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    return {"class_id": classroom.class_id, "seat_id": student.seat.id, "student": student}


def _fund_posted(student, class_id, amount, tag):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"f9:{tag}:{student.seat.id}"):
        create_ledger_idempotent_transaction(
            idempotency_key=f"f9-fund:{tag}:{student.seat.id}",
            seat_id=student.seat.id, class_id=class_id, amount=amount,
            account_type="checking", type="payroll", description="Payroll",
        )
    db.session.commit()


def test_F9__batch_balance_read_is_one_statement(app, seat):
    """Both the posted snapshot and the pending sum come from one SQL
    statement — proven by counting statements that touch each table, not by
    racing a settlement against the read.
    """
    with app.app_context():
        _fund_posted(seat["student"], seat["class_id"], Decimal("50.00"), "stmt")
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"f9-pending:{seat['seat_id']}"):
            create_ledger_pending_transaction(
                seat_id=seat["seat_id"], class_id=seat["class_id"], amount=Decimal("5.00"),
                account_type="checking", type="manual_payment", description="Pending credit",
            )
        db.session.commit()

        statements: list[str] = []

        def record(_conn, _cursor, statement, *_args):
            statements.append(" ".join(statement.split()))

        sa.event.listen(db.engine, "before_cursor_execute", record)
        try:
            get_batch_balances_by_class_seat([(seat["class_id"], seat["seat_id"])])
        finally:
            sa.event.remove(db.engine, "before_cursor_execute", record)

        combined = [
            s for s in statements
            if "ledger_balance_snapshot" in s and "ledger_transaction" in s
        ]
        snapshot_only = [
            s for s in statements
            if "ledger_balance_snapshot" in s and "ledger_transaction" not in s
        ]
        assert combined, "no single statement joins the snapshot and pending reads; see F9"
        assert not snapshot_only, (
            "the snapshot was read by a statement that did not also read "
            "pending transactions — the two-statement race is back"
        )


def test_F9__balance_reflects_posted_plus_pending(app, seat):
    """Sanity check that the merged query still returns the right number."""
    with app.app_context():
        _fund_posted(seat["student"], seat["class_id"], Decimal("50.00"), "value")
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"f9-pending2:{seat['seat_id']}"):
            create_ledger_pending_transaction(
                seat_id=seat["seat_id"], class_id=seat["class_id"], amount=Decimal("5.00"),
                account_type="checking", type="manual_payment", description="Pending credit",
            )
        db.session.commit()

        balances = get_batch_balances_by_class_seat([(seat["class_id"], seat["seat_id"])])
        scoped = balances[(str(seat["class_id"]), seat["seat_id"])]
        assert Decimal(scoped["checking_cents"]) / 100 == Decimal("55.00")


def test_F9__pending_transaction_before_any_snapshot_still_counts(app, seat):
    """A seat with a pending transaction but no snapshot row yet (never
    settled) must not read as 0 — the posted-snapshot LEFT JOIN must not drop
    pending-only pairs.
    """
    from app.models import LedgerBalanceSnapshot

    with app.app_context():
        assert LedgerBalanceSnapshot.query.filter_by(
            seat_id=seat["seat_id"], class_id=seat["class_id"],
        ).count() == 0

        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"f9-nosnap:{seat['seat_id']}"):
            create_ledger_pending_transaction(
                seat_id=seat["seat_id"], class_id=seat["class_id"], amount=Decimal("7.00"),
                account_type="checking", type="manual_payment", description="Pending credit",
            )
        db.session.commit()

        balances = get_batch_balances_by_class_seat([(seat["class_id"], seat["seat_id"])])
        scoped = balances[(str(seat["class_id"]), seat["seat_id"])]
        assert Decimal(scoped["checking_cents"]) / 100 == Decimal("7.00")


def test_SPEC_ITR_001__batch_earnings_are_labor_income_only(app, client):
    """The export's earnings column is posted payroll: an uncorroborated credit,
    whatever it is typed or described, is not earnings (SPEC-ITR-001 §10A).
    """
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    class_id, seat_id = classroom.class_id, student.seat.id
    with app.app_context():
        earned = record_earned_payroll(classroom, seat_id, key="batch:earn").amount
        _fund_posted(student, class_id, Decimal("30.00"), "uncorroborated")
        with FEATContext("FEAT-LED-003", idempotency_key="batch:settle"):
            settle_ledger_balances(seat_id, class_id)

        balances = get_batch_balances_by_class_seat([(class_id, seat_id)])
        assert balances[(str(class_id), seat_id)]["earnings"] == earned
