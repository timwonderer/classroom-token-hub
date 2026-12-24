"""A checking/savings transfer cannot be reversed (FEAT-LED-002 §VI.1).

Its two rows sum to zero (DOM-LED-001 INV-LED-014), so reversing one alone
creates or destroys money.
"""
from decimal import Decimal

import pytest
from bs4 import BeautifulSoup

from app.extensions import db
from app.feats import transaction_void_feat
from app.feats.base import FEATContext
from app.feats.transfer_feat import execute_account_transfer
from app.models import Transaction
from app.routes import admin as admin_routes
from app.services import ledger_correction_service
from app.services.ledger_balance_query_service import get_available_balances
from app.services.ledger_correction_service import (
    TRANSFER_LEG_TYPES,
    ReversalNotAuthorized,
    reverse_transaction,
)
from app.services.ledger_transfer_service import build_transfer_effect_pair
from app.utils.opaque_refs import make_opaque_ref
from tests.dom.interpretation.helpers import issue_for_transaction
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction

LEGS = ("Withdrawal", "Deposit")


@pytest.fixture
def transfer(client, app):
    """A student with $100.00 who moved $40.00 from checking to savings."""
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    seat_id, class_id = classroom.students[0].seat.id, classroom.class_id
    with FEATContext("FEAT-LED-001", idempotency_key="transfer-legs:seed"):
        create_ledger_idempotent_transaction(
            idempotency_key="transfer-legs:seed", seat_id=seat_id, class_id=class_id,
            amount=Decimal("100.00"), account_type="checking", type="manual_payment",
            description="Seed",
        )
    with FEATContext("FEAT-LED-005", idempotency_key="transfer-legs:move"):
        result = execute_account_transfer(
            seat_id=seat_id, class_id=class_id, user_id=classroom.students[0].user.id,
            amount=Decimal("40.00"), from_account="checking", to_account="savings",
        )
    assert get_available_balances(seat_id, class_id) == (Decimal("60.00"), Decimal("40.00"))
    ids = {"Withdrawal": result.withdrawal_transaction_id, "Deposit": result.deposit_transaction_id}
    return classroom, seat_id, class_id, ids


def _post_reversal(client, transaction_id):
    return client.post(
        f"/admin/void-transaction/{transaction_id}",
        headers={"X-Requested-With": "XMLHttpRequest"},
    )


@pytest.mark.parametrize("leg", LEGS)
def test_teacher_cannot_reverse_one_leg(client, transfer, leg):
    _classroom, seat_id, class_id, ids = transfer
    rows_before = Transaction.query.count()

    response = _post_reversal(client, ids[leg])

    assert response.status_code == 400
    assert "one side of a transfer" in response.get_json()["message"]
    db.session.expire_all()
    assert Transaction.query.count() == rows_before
    assert get_available_balances(seat_id, class_id) == (Decimal("60.00"), Decimal("40.00"))


@pytest.mark.parametrize("leg", LEGS)
def test_ledger_boundary_refuses_every_caller(transfer, leg):
    """Issue resolution and scheduled refunds call this directly, not the FEAT."""
    classroom, _seat_id, _class_id, ids = transfer
    row = db.session.get(Transaction, ids[leg])
    with pytest.raises(ReversalNotAuthorized, match="account transfer"):
        with FEATContext("FEAT-LED-002", idempotency_key=f"transfer-legs:direct:{leg}",
                         correlation_id=row.correlation_id):
            reverse_transaction(
                row, description="x", idempotency_key=f"transfer-legs:direct:{leg}",
                actor_seat_id=classroom.teacher_seat.id,
            )


@pytest.mark.parametrize("action", ["reverse_transaction", "refund_transaction"])
@pytest.mark.parametrize("leg", LEGS)
def test_support_ticket_cannot_reverse_a_leg(client, transfer, leg, action):
    """The form offers neither outcome, and a request sent without the form is refused."""
    classroom, seat_id, class_id, ids = transfer
    row = db.session.get(Transaction, ids[leg])
    issue = issue_for_transaction(classroom, classroom.students[0], row, key=f"transfer-legs:{leg}")
    issue_url = f"/admin/issues/{make_opaque_ref('issue', issue.id)}"
    rows_before = Transaction.query.count()

    assert f'value="{action}"' not in client.get(issue_url).get_data(as_text=True)
    client.post(f"{issue_url}/resolve", data={"action_type": action})

    db.session.expire_all()
    assert Transaction.query.count() == rows_before
    assert get_available_balances(seat_id, class_id) == (Decimal("60.00"), Decimal("40.00"))


def _offered_ids(client, url):
    """Transaction ids with a Reverse control on a rendered teacher page."""
    response = client.get(url)
    assert response.status_code == 200
    page = BeautifulSoup(response.get_data(as_text=True), "html.parser")
    offered = {b["data-id"] for b in page.select("button.void-btn[data-id]")}
    offered |= {
        b["onclick"].partition("(")[2].rstrip(");")
        for b in page.select('button[onclick^="voidTransaction("]')
    }
    return {int(i) for i in offered}


def _student_page(client, classroom):
    """The student detail link the Banking page renders, with its signed token."""
    page = BeautifulSoup(client.get("/admin/banking").get_data(as_text=True), "html.parser")
    prefix = f"/admin/students/{classroom.students[0].seat.public_id}?"
    return page.select_one(f'a[href^="{prefix}"]')["href"]


def test_no_teacher_page_offers_reverse_for_a_transfer(client, transfer):
    classroom, _seat_id, _class_id, ids = transfer
    for url in (_student_page(client, classroom), "/admin/banking"):
        assert not _offered_ids(client, url) & set(ids.values())


def test_mutation_without_the_page_guard_reverse_is_offered(client, transfer, monkeypatch):
    classroom, _seat_id, _class_id, ids = transfer
    monkeypatch.setattr(admin_routes, "_STUDENT_DETAIL_UNREVERSIBLE_TYPES", frozenset())
    assert set(ids.values()) <= _offered_ids(client, _student_page(client, classroom))


def _unrefused_transfer_types(effects, refused):
    """Types a transfer writes that the reversal boundary would still accept."""
    return {effect["type"] for effect in effects} - set(refused)


def _transfer_effects():
    return build_transfer_effect_pair(
        seat_id=1, class_id="c", amount=Decimal("1.00"), from_account="checking",
        to_account="savings", withdraw_description="w", deposit_description="d",
    )


def test_every_type_a_transfer_writes_is_refused():
    assert _unrefused_transfer_types(_transfer_effects(), TRANSFER_LEG_TYPES) == set()


def test_mutation_a_renamed_transfer_type_is_reported():
    """SOP-TEST-003 §IX.A: the check above fails if a leg is written under a new type."""
    renamed = [dict(effect, type=f"transfer_{effect['type'].lower()}") for effect in _transfer_effects()]
    assert _unrefused_transfer_types(renamed, TRANSFER_LEG_TYPES) == {
        "transfer_withdrawal", "transfer_deposit",
    }


@pytest.mark.parametrize("leg, total", [("Withdrawal", Decimal("140.00")), ("Deposit", Decimal("60.00"))])
def test_mutation_without_the_guard_money_changes(client, transfer, monkeypatch, leg, total):
    """The guard, and nothing else, is what conserves the student's $100.00."""
    _classroom, seat_id, class_id, ids = transfer
    monkeypatch.setattr(ledger_correction_service, "TRANSFER_LEG_TYPES", frozenset())
    monkeypatch.setattr(transaction_void_feat, "TRANSFER_LEG_TYPES", frozenset())

    assert _post_reversal(client, ids[leg]).status_code == 200
    db.session.expire_all()
    assert sum(get_available_balances(seat_id, class_id)) == total
