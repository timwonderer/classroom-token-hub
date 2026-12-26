from __future__ import annotations

from decimal import Decimal

from flask import Flask

from app.models import Transaction
from app.services.ledger_settlement_service import settle_balances
from app.services.ledger_command_service import create_idempotent_transaction
from app.services.ledger_posting_service import create_pending_transaction
from app.services.ledger_transfer_service import create_transfer_pair
from app.services.ledger_correction_service import reverse_transaction
from app.services.ledger_interest_service import apply_savings_interest
from tests.helpers.classroom_initializer import (
    initialize as _initialize_classroom,
    initialize_as_student as _initialize_as_student,
    initialize_as_teacher as _initialize_as_teacher,
)
from tests.helpers.runtime_role import acts_in_class


def provision_ledger_classroom(classroom_key: str, app: Flask):
    return _initialize_classroom(classroom_key, app)


def provision_ledger_teacher(classroom_key: str, client, app: Flask):
    return _initialize_as_teacher(classroom_key, client, app)


def provision_ledger_student(classroom_key: str, client, app: Flask, student_index: int = 0):
    return _initialize_as_student(classroom_key, client, app, student_index=student_index)


@acts_in_class
def create_ledger_idempotent_transaction(
    *,
    idempotency_key: str,
    seat_id: int,
    class_id: str,
    amount,
    account_type: str,
    type: str,
    description: str,
    target_seat_id: int | None = None,
    actor_seat_id: int | None = None,
    mechanism: str = "self",
    original_transaction_id: int | None = None,
    policy_id: int | None = None,
):
    return create_idempotent_transaction(
        idempotency_key=idempotency_key,
        seat_id=seat_id,
        class_id=class_id,
        target_seat_id=target_seat_id or seat_id,
        actor_seat_id=actor_seat_id or seat_id,
        mechanism=mechanism,
        amount=amount,
        account_type=account_type,
        type=type,
        description=description,
        original_transaction_id=original_transaction_id,
        policy_id=policy_id,
    )


@acts_in_class
def create_ledger_pending_transaction(
    *,
    seat_id: int,
    class_id: str,
    amount,
    account_type: str,
    type: str,
    description: str,
    target_seat_id: int | None = None,
    actor_seat_id: int | None = None,
    mechanism: str = "self",
    original_transaction_id: int | None = None,
    policy_id: int | None = None,
):
    return create_pending_transaction(
        seat_id=seat_id,
        class_id=class_id,
        target_seat_id=target_seat_id or seat_id,
        actor_seat_id=actor_seat_id or seat_id,
        mechanism=mechanism,
        amount=amount,
        account_type=account_type,
        type=type,
        description=description,
        original_transaction_id=original_transaction_id,
        policy_id=policy_id,
    )


@acts_in_class
def create_ledger_transfer_pair(
    *,
    seat_id: int,
    class_id: str,
    amount,
    from_account: str,
    to_account: str,
    withdraw_description: str,
    deposit_description: str,
):
    return create_transfer_pair(
        seat_id=seat_id,
        class_id=class_id,
        amount=amount,
        from_account=from_account,
        to_account=to_account,
        withdraw_description=withdraw_description,
        deposit_description=deposit_description,
    )


def compensate_ledger_posted_transaction(
    transaction: Transaction,
    *,
    description: str,
    compensation_type: str = "refund",
    idempotency_key: str | None = None,
    actor_seat_id: int | None = None,
):
    """Post a compensation, including kinds no teacher may reverse any more.

    Such rows exist in history, so readers must still handle them. The origin
    authorization is skipped only for an origin it would refuse.
    """
    from contextlib import nullcontext
    from unittest.mock import patch

    from app.services.ledger_correction_service import reversible_operation

    inputs = {}
    if transaction.amount_cents > 0:
        from app.feats.ledger_proof_inputs import positive_reversal_inputs
        inputs = positive_reversal_inputs(transaction)
        if actor_seat_id is None:
            from app.services.identity_service import resolve_teacher_seat_for_class
            actor_seat_id = resolve_teacher_seat_for_class(transaction.class_id).id
    historical = (
        nullcontext() if reversible_operation(transaction)
        else patch("app.services.ledger_correction_service._authorize_reversal_origin")
    )
    with historical:
        return reverse_transaction(
            transaction,
            description=description,
            compensation_type=compensation_type,
            **inputs,
            idempotency_key=idempotency_key,
            actor_seat_id=actor_seat_id,
        )


def apply_ledger_savings_interest(seat, *, annual_rate: Decimal = Decimal("0.045")):
    return apply_savings_interest(seat, annual_rate=annual_rate)




@acts_in_class
def settle_ledger_balances(seat_id: int, class_id: str) -> None:
    settle_balances(seat_id, class_id)


@acts_in_class
def record_ledger_fixture(*, seat_id, class_id, amount, account_type="checking", type="Deposit",
                          description="Ledger fixture", target_seat_id=None, actor_seat_id=None,
                          mechanism="self", timestamp=None, posted=False,
                          original_transaction_id=None):
    """Create immutable evidence through Ledger; reconcile explicitly if needed.

    This fixture accepts no persisted lifecycle field. Historical event times
    enter the canonical creation command before INSERT, never through patches.
    """
    from contextlib import ExitStack
    from unittest.mock import patch
    with ExitStack() as clocks:
        if timestamp is not None:
            clocks.enter_context(patch("app.utils.canonical_temporal_resolver.utc_now", return_value=timestamp))
        transaction = create_pending_transaction(
            seat_id=seat_id, class_id=class_id, amount=amount, account_type=account_type,
            type=type, description=description, target_seat_id=target_seat_id or seat_id,
            actor_seat_id=actor_seat_id or seat_id, mechanism=mechanism,
            original_transaction_id=original_transaction_id,
        )
        if posted:
            settle_balances(seat_id, class_id)
        return transaction
