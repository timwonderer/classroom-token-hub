"""Credits use the same plan path as debits (FEAT-LED-000), with no funding leg."""

from dataclasses import replace
from decimal import Decimal

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Transaction
from app.services.class_configuration_query_service import get_banking_directive
from app.services.ledger_balance_query_service import get_available_balances
from app.services.ledger_resolution_service import (
    apply_resolved_ledger_plan,
    build_intended_credit_plan,
    resolve_alternative_ledger_plans,
    resolve_intended_ledger_plan,
)
from tests.helpers.ledger import provision_ledger_classroom, record_ledger_fixture

FEAT = "FEAT-LED-001"


def _plan(classroom, amount, **overrides):
    seat_id = classroom.students[0].seat.id
    return build_intended_credit_plan(**{
        "seat_id": seat_id,
        "class_id": classroom.class_id,
        "actor_seat_id": classroom.teacher_seat_id,
        "target_seat_id": seat_id,
        "mechanism": "teacher",
        "credit_amount": Decimal(amount),
        "description": "Accepted work",
        "transaction_type": "manual_payment",
        **overrides,
    })


def _directive(classroom):
    return replace(get_banking_directive(classroom.class_id), protection_enabled=True)


def _post(classroom, plan, key="credit:1"):
    with FEATContext(FEAT, idempotency_key=key):
        resolved = resolve_intended_ledger_plan(plan=plan, banking_directive=_directive(classroom))
        result = apply_resolved_ledger_plan(resolved_plan=resolved, idempotency_key=key)
    db.session.commit()
    return resolved, result


def _seed(classroom, checking, savings):
    seat_id = classroom.students[0].seat.id
    with FEATContext(FEAT, idempotency_key="credit:seed"):
        record_ledger_fixture(seat_id=seat_id, class_id=classroom.class_id, amount=Decimal(checking))
        record_ledger_fixture(
            seat_id=seat_id, class_id=classroom.class_id, amount=Decimal(savings), account_type="savings"
        )
    db.session.commit()


def test_a_credit_to_an_overdrawn_account_never_moves_savings(app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat_id = classroom.students[0].seat.id
    _seed(classroom, "-10.00", "50.00")

    resolved, result = _post(classroom, _plan(classroom, "4.00"))

    assert resolved.outcome == "ACCEPT"
    assert (resolved.shortfall, resolved.recovery_transfer_amount) == (Decimal("0.00"), Decimal("0.00"))
    (row,) = result["effects"]
    assert result["principal"].id == row.id
    assert (row.amount_cents, row.account_type, row.type) == (400, "checking", "manual_payment")
    assert get_available_balances(seat_id, classroom.class_id) == (Decimal("-6.00"), Decimal("50.00"))
    assert (resolved.checking_after, resolved.savings_after) == (Decimal("-6.00"), Decimal("50.00"))


def test_an_exact_credit_retry_posts_once_and_a_changed_one_is_refused(app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    _resolved, first = _post(classroom, _plan(classroom, "4.00", canonical_intent=("TEST_CREDIT", 1)))
    count = Transaction.query.count()

    _resolved, again = _post(classroom, _plan(classroom, "4.00", canonical_intent=("TEST_CREDIT", 1)))
    assert again["created"] is False
    assert again["principal"].id == first["principal"].id

    for changed in (
        _plan(classroom, "5.00", canonical_intent=("TEST_CREDIT", 1)),
        _plan(classroom, "4.00", canonical_intent=("TEST_CREDIT", 2)),
    ):
        with pytest.raises(ValueError, match="fingerprint"):
            _post(classroom, changed)
        db.session.rollback()
    assert Transaction.query.count() == count


def test_INV_LED_017__a_credit_records_what_it_returns(app):
    """A deposit return names its deposit and its reason (DOM-LED-001 INV-LED-017)."""
    classroom = provision_ledger_classroom("chemistry_p1", app)
    _resolved, first = _post(classroom, _plan(classroom, "4.00"))

    _resolved, result = _post(
        classroom,
        _plan(
            classroom, "3.00",
            original_transaction_id=first["principal"].id,
            compensation_subtype="test_return",
        ),
        key="credit:2",
    )

    row = result["principal"]
    assert row.original_transaction_id == first["principal"].id
    assert row.compensation_subtype == "test_return"
    assert row.compensation_origin_locator is None
    assert row.compensation_amount_cents == 0


def test_a_stale_credit_plan_writes_nothing(app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    seat_id = classroom.students[0].seat.id
    with FEATContext(FEAT, idempotency_key="credit:stale"):
        resolved = resolve_intended_ledger_plan(
            plan=_plan(classroom, "4.00"), banking_directive=_directive(classroom)
        )
        record_ledger_fixture(seat_id=seat_id, class_id=classroom.class_id, amount=Decimal("1.00"))
        before = Transaction.query.count()
        with pytest.raises(ValueError, match="PREVIEW_CHANGED"):
            apply_resolved_ledger_plan(resolved_plan=resolved, idempotency_key="credit:stale")
        assert Transaction.query.count() == before


@pytest.mark.parametrize("amount", ["0.00", "-1.00"])
def test_a_credit_must_be_positive(amount):
    with pytest.raises(ValueError, match="positive"):
        build_intended_credit_plan(
            seat_id=1, class_id="a-class", actor_seat_id=2, target_seat_id=1, mechanism="teacher",
            credit_amount=Decimal(amount), description="Accepted work", transaction_type="manual_payment",
        )


def test_a_credit_refuses_another_class_directive(app):
    classroom = provision_ledger_classroom("chemistry_p1", app)
    foreign = replace(_directive(classroom), class_id="another-class")
    with pytest.raises(ValueError, match="scope"):
        resolve_intended_ledger_plan(plan=_plan(classroom, "4.00"), banking_directive=foreign)


@pytest.mark.parametrize("other, message", [({"class_id": "another-class"}, "scope"), ({"seat_id": -1}, "one Seat")])
def test_alternative_plans_share_one_class_and_seat(app, other, message):
    """One balance read answers for every plan, so none may be another Seat's."""
    classroom = provision_ledger_classroom("chemistry_p1", app)
    plan = _plan(classroom, "4.00")
    with pytest.raises(ValueError, match=message):
        resolve_alternative_ledger_plans(plans=[plan, replace(plan, **other)], banking_directive=_directive(classroom))
