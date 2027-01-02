"""A ledger effect's actor seat must be shown to belong to its class (INV-ARC-004 §V).

The posting service already proves its seats by class. The model's flush
validator is the layer behind it, for any write that reaches a flush another
way, and it used to raise only when it found the actor seat in another class:
a seat it could not resolve, or one with no class, passed. Under row-level
security a seat of another class is invisible, which would have turned the
check into a silent pass. Validity is now established positively. Ledger rows
have no lawful actorless form: ``actor_seat_id`` is NOT NULL.
"""
from __future__ import annotations

from decimal import Decimal

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Seat, Transaction
from tests.helpers.classroom_initializer import initialize
from tests.helpers.ledger import create_ledger_idempotent_transaction


def _post(classroom, actor_seat_id, key):
    seat_id = classroom.students[0].seat.id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=key):
        create_ledger_idempotent_transaction(
            idempotency_key=key, seat_id=seat_id, class_id=classroom.class_id,
            actor_seat_id=actor_seat_id, amount=Decimal("1.00"), account_type="checking",
            type="payroll", description="actor check",
        )


def _classless_seat():
    # A seat outside every class cannot be written by the runtime role (row-level
    # security); the schema owner arranges this impossible row directly.
    import os

    import sqlalchemy as sa
    from sqlalchemy.orm import Session
    from sqlalchemy.pool import NullPool

    owner = sa.create_engine(os.environ["TEST_DATABASE_URL"], poolclass=NullPool)
    try:
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="classless-seat"), Session(owner) as arrange:
            seat = Seat(class_id=None, role="student")
            arrange.add(seat)
            arrange.commit()
            return seat.id
    finally:
        owner.dispose()


@pytest.mark.parametrize("case", ["missing", "classless", "same_teacher", "other_teacher"])
def test_INV_ARC_004__an_actor_seat_not_resolved_in_the_class_is_refused(app, case):
    own = initialize("chemistry_p1", app)
    with app.app_context():
        if case == "missing":
            actor = db.session.query(db.func.max(Seat.id)).scalar() + 1000
        elif case == "classless":
            actor = _classless_seat()
        else:
            other = initialize("ap_csp_p3" if case == "same_teacher" else "biology_block_a", app)
            actor = other.teacher_seat.id
        _post(own, own.teacher_seat.id, f"actor:{case}")
        tx = Transaction.query.filter_by(class_id=own.class_id, idempotency_key=f"actor:{case}").one()
        # Reach the flush validator directly, past the posting service's own check.
        with pytest.raises(ValueError, match="Actor seat"):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"actor-update:{case}"):
                tx.actor_seat_id = actor
                db.session.flush()
        db.session.rollback()


def test_INV_ARC_004__an_actor_seat_of_the_class_is_accepted(app):
    own = initialize("chemistry_p1", app)
    with app.app_context():
        _post(own, own.teacher_seat.id, "actor:own")
