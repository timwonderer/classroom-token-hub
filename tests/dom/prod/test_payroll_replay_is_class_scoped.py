"""A payroll replay returns the ledger effect of its own class (INV-ARC-004 §V).

``ledger_transaction.idempotency_key`` is not unique across classes. The replay
branch of FEAT-PROD-003 found its payroll event by class, but then fetched the
ledger transaction by idempotency key alone, so a key also used in another
class could hand back that class's transaction.
"""
from __future__ import annotations

from decimal import Decimal

from app.extensions import db
from app.feats.prod import record_payroll_event
from app.services.context_resolver import CanonicalContext
from tests.helpers.classroom_initializer import initialize

KEY = "manual_credit:shared-key"


def _credit(classroom, key=KEY):
    result = record_payroll_event(
        ctx=CanonicalContext(
            user_id=classroom.teacher_user.id,
            class_id=classroom.class_id,
            seat_id=classroom.teacher_seat.id,
            actor_role="teacher",
        ),
        target_seat_id=classroom.students[0].seat.id,
        payroll_event_type="manual_credit",
        correlation_id=f"corr:{classroom.class_id}",
        idempotency_key=key,
        mechanism="TEACHER",
        summary_json={"description": "Manual Credit"},
        amount=Decimal("5.00"),
    )
    db.session.commit()
    return result


def test_INV_ARC_004__replay_returns_the_transaction_of_its_own_class(app):
    # chemistry_p1 and ap_csp_p3 share a teacher; biology_block_a has another.
    foreign = initialize("biology_block_a", app)
    own = initialize("chemistry_p1", app)
    with app.app_context():
        foreign_tx = _credit(foreign).ledger_transaction
        own_tx = _credit(own).ledger_transaction
        assert foreign_tx.class_id == foreign.class_id
        assert own_tx.class_id == own.class_id

        replay = _credit(own)

        assert replay.replayed
        assert replay.ledger_transaction.id == own_tx.id
        assert replay.ledger_transaction.class_id == own.class_id
