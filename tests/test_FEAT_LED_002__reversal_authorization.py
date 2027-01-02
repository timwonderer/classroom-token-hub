"""Only listed operations may be reversed (FEAT-LED-002 §VI.1, owner ruling 2026-12-23).

Before this, the reverse route accepted anything that was not specifically
refused: interest, fees, insurance payouts, payroll and refunds. The page hid
some of them, but a direct request did not go through the page.
"""

from decimal import Decimal

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.store_purchase_feat import execute_store_purchase
from app.feats.support_lifecycle import latest_transition_id
from app.feats.transaction_void_feat import (
    PurchaseNotReversible, TransactionNotReversible, execute_goal_class_reversal,
    execute_void_transaction,
)
from app.models import EntitlementEvent, Seat, StoreProduct, Transaction
from app.routes.admin import _reversible_transactions
from app.services import entitlement_service, ledger_correction_service, store_service
from app.services.classroom_setup import create_student_user_for_seat
from app.services.context_resolver import CanonicalContext
from app.services.ledger_balance_query_service import get_available_balance
from app.services.ledger_correction_service import (
    MISSING_PURCHASE_VERSION_MESSAGE, ReversalNotAuthorized, resolve_goal_class_reversal, resolve_reversal_eligibility,
    reverse_transaction,
)
from app.services.ledger_provenance_query_service import has_exact_reversal
from app.services.store.collective_goals import count_class_size, goal_reversal_state
from app.utils.opaque_refs import make_opaque_ref
from app.utils.username_generation import build_username
from tests.helpers import temporal
from tests.helpers.canonical_classroom import add_roster_seats, claim_roster_seat
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import record_ledger_fixture
from tests.helpers.store_products import publish_store_product
from tests.helpers.class_request import class_request
from tests.dom.interpretation.helpers import issue_for_transaction

XHR = {"X-Requested-With": "XMLHttpRequest"}


@pytest.fixture
def classroom(client, app):
    room = initialize_as_teacher("chemistry_p1", client, app)
    enable_class_feature(class_id=room.class_id, feature="store")
    return room


def _row(room, *, feat, type, amount="-5.00", key="row"):
    seat_id = room.students[0].seat_id
    with FEATContext(feat, idempotency_key=f"auth:{key}"):
        row = record_ledger_fixture(seat_id=seat_id, class_id=room.class_id,
                                    amount=Decimal(amount), type=type)
        db.session.flush()
        row_id = row.id
    db.session.commit()
    return db.session.get(Transaction, row_id)


def _fund(room, student, amount="100.00"):
    with FEATContext("FEAT-LED-001", idempotency_key=f"auth:fund:{student.seat_id}"):
        record_ledger_fixture(seat_id=student.seat_id, class_id=room.class_id, amount=Decimal(amount))
    db.session.commit()


def _product(room, entitlement_type, **definition):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"auth:product:{entitlement_type}"):
        product = publish_store_product(
            class_id=room.class_id, entitlement_type=entitlement_type, name="Item",
            price="5.00", created_by_seat_id=room.teacher_seat_id, **definition,
        )
    db.session.commit()
    return product


def _buy(room, student, product):
    result = execute_store_purchase(
        canonical_context=CanonicalContext(user_id=student.user_id, class_id=room.class_id,
                                           seat_id=student.seat_id, actor_role="student"),
        policy_uuid=product.policy_uuid, quantity=1,
    )
    assert result.success, result.error_code
    db.session.commit()
    return Transaction.query.filter_by(
        class_id=room.class_id, seat_id=student.seat_id, type="purchase",
    ).order_by(Transaction.id.desc()).first()


def _assert_refused_everywhere(client, tx):
    """The page, the command, a direct request and the Ledger boundary all refuse."""
    tx_id, class_id, seat_id = tx.id, tx.class_id, tx.seat_id
    before = (Transaction.query.count(), EntitlementEvent.query.count(),
              get_available_balance(seat_id, class_id, "checking"))
    assert _reversible_transactions([tx]) == {}
    page = client.get("/admin/banking").get_data(as_text=True)
    assert f"voidTransaction({tx_id})" not in page
    response = class_request(client, class_id).post(f"/admin/void-transaction/{tx_id}", headers=XHR)
    assert response.status_code == 400, response.get_json()
    db.session.expire_all()
    assert (Transaction.query.count(), EntitlementEvent.query.count(),
            get_available_balance(seat_id, class_id, "checking")) == before


@pytest.mark.parametrize("feat,type,amount", [
    ("FEAT-LED-001", "Interest", "1.00"),
    ("FEAT-LED-001", "overdraft_fee", "-5.00"),
    ("FEAT-LED-001", "rent_payment", "-5.00"),
    ("FEAT-JOB-001", "job_deposit", "-5.00"),
    ("FEAT-JOB-001", "job_payout", "5.00"),
    ("FEAT-JOB-001", "job_deposit_return", "5.00"),
    ("FEAT-LED-001", "insurance_premium", "-5.00"),
    ("FEAT-STOR-003", "insurance_reimbursement", "5.00"),
    ("FEAT-STOR-003", "manual_payment", "5.00"),      # insurance payout: shares the type
    ("FEAT-PROD-003", "manual_payment", "5.00"),      # right FEAT and type, no payroll event
    ("FEAT-PROD-003", "payroll", "5.00"),
    ("FEAT-LED-006", "Withdrawal", "-5.00"),          # a penalty's other effect: shares the FEAT
    ("FEAT-LED-001", "purchase", "-5.00"),            # looks like a purchase, no Store origin
    ("FEAT-LED-001", "penalty", "-5.00"),
    ("FEAT-TEST-SETUP", "purchase", "-5.00"),         # a FEAT nobody listed
])
def test_FEAT_LED_002__unlisted_operations_are_refused(client, app, classroom, feat, type, amount):
    tx = _row(classroom, feat=feat, type=type, amount=amount)
    _assert_refused_everywhere(client, tx)
    with pytest.raises(ReversalNotAuthorized):
        with FEATContext("FEAT-LED-002", idempotency_key="auth:direct"):
            reverse_transaction(tx, description="probe", idempotency_key="auth:direct",
                                actor_seat_id=classroom.teacher_seat_id)


@pytest.mark.parametrize("feat_code,type", [
    (None, "purchase"), (None, "penalty"), ("", "penalty"),
    ("FEAT-JOB-999", "job_pay"), ("FEAT-LED-006", "future_type"), ("FEAT-STOR-001", None),
])
def test_FEAT_LED_002__missing_or_unknown_provenance_is_not_reversible(feat_code, type):
    from types import SimpleNamespace
    row = SimpleNamespace(feat_code=feat_code, type=type)
    assert ledger_correction_service.reversible_operation(row) is None
    assert resolve_reversal_eligibility(row).eligible is False


def test_FEAT_LED_002__the_list_is_exactly_the_ratified_one():
    """Adding an operation is an owner decision and must change this test."""
    assert set(ledger_correction_service._REVERSIBLE_OPERATIONS) == {
        ("FEAT-STOR-001", "purchase"), ("FEAT-LED-006", "penalty"),
        ("FEAT-PROD-003", "manual_payment"),
    }


def test_FEAT_LED_002__a_fine_is_reversible_once(client, app, classroom):
    tx = _row(classroom, feat="FEAT-LED-006", type="penalty")
    assert f"voidTransaction({tx.id})" in client.get("/admin/banking").get_data(as_text=True)

    assert class_request(client, tx.class_id).post(f"/admin/void-transaction/{tx.id}", headers=XHR).status_code == 200

    db.session.expire_all()
    assert get_available_balance(tx.seat_id, tx.class_id, "checking") == Decimal("0.00")
    _assert_refused_everywhere(client, tx)


def test_FEAT_LED_002__another_feat_cannot_use_the_ledger_boundary(app, classroom):
    """Mutation: an eligible row, reversed from a FEAT with no reversal authority."""
    tx = _row(classroom, feat="FEAT-LED-006", type="penalty")
    for feat in ("FEAT-LED-001", "FEAT-STOR-002", "FEAT-PROD-003", "FEAT-SUP-001"):
        with pytest.raises(ReversalNotAuthorized):
            with FEATContext(feat, idempotency_key=f"auth:foreign:{feat}"):
                reverse_transaction(tx, description="probe", idempotency_key=f"auth:foreign:{feat}",
                                    actor_seat_id=classroom.teacher_seat_id)
        db.session.rollback()
    assert not has_exact_reversal(tx)


def test_FEAT_LED_002__removing_the_page_check_still_leaves_the_command_refusing(
    client, app, classroom, monkeypatch
):
    """Mutation: a page that offers Reverse on everything does not authorize anything."""
    import app.routes.admin as admin_routes
    tx = _row(classroom, feat="FEAT-LED-001", type="Interest", amount="1.00")
    monkeypatch.setattr(admin_routes, "_reversible_transactions", lambda rows: {
        row.id: ledger_correction_service.ReversalEligibility(True) for row in rows})
    assert f"voidTransaction({tx.id})" in client.get("/admin/banking").get_data(as_text=True)
    assert class_request(client, tx.class_id).post(f"/admin/void-transaction/{tx.id}", headers=XHR).status_code == 400
    assert not has_exact_reversal(tx)


def test_FEAT_LED_002__purchase_reversal_is_atomic(app, classroom, monkeypatch):
    """If either effect fails, the student keeps both the charge and the item."""
    import app.feats.transaction_void_feat as command
    student = classroom.students[0]
    _fund(classroom, student)
    tx = _buy(classroom, student, _product(classroom, "DELAYED_USE"))
    for name in ("reverse_transaction", "revoke_reversed_purchase"):
        with monkeypatch.context() as patch:
            def fail(*args, **kwargs):
                raise RuntimeError("injected")
            patch.setattr(command, name, fail)
            with pytest.raises(RuntimeError, match="injected"):
                execute_void_transaction(tx, correlation_id=tx.correlation_id,
                                         idempotency_key=f"auth:atomic:{name}")
        db.session.rollback()
        db.session.expire_all()
        assert not has_exact_reversal(tx)
        assert EntitlementEvent.query.filter_by(class_id=tx.class_id, event_type="REVOKED").count() == 0
        assert get_available_balance(tx.seat_id, tx.class_id, "checking") == Decimal("95.00")


def test_FEAT_LED_002__an_item_past_its_expiry_is_refused_before_the_sweep(client, app, classroom):
    student = classroom.students[0]
    _fund(classroom, student)
    tx = _buy(classroom, student, _product(classroom, "DELAYED_USE", auto_expiry_days=1))
    assert resolve_reversal_eligibility(tx).eligible
    with temporal.pinned_clock(temporal.calendar_days_later(temporal.now(), 5, class_id=tx.class_id)):
        assert EntitlementEvent.query.filter_by(class_id=tx.class_id, event_type="EXPIRED").count() == 0
        assert not resolve_reversal_eligibility(tx).eligible
        with pytest.raises(PurchaseNotReversible):
            execute_void_transaction(tx, correlation_id=tx.correlation_id, idempotency_key="auth:expired")
    db.session.rollback()
    assert not has_exact_reversal(tx)


# No workflow produces a purchase without its frozen version, so the product read is
# stubbed in the three tests below.

@pytest.mark.parametrize("caller", ["banking", "banking_form", "ticket"])
def test_FEAT_LED_002__an_expiring_item_without_its_version_is_refused_to_the_teacher(
    client, app, classroom, monkeypatch, caplog, caller
):
    student = classroom.students[0]
    _fund(classroom, student)
    tx = _buy(classroom, student, _product(classroom, "DELAYED_USE"))
    form = {}
    if caller == "ticket":
        issue = issue_for_transaction(classroom, student, tx, key="auth:no-version")
        url = f"/admin/issues/{make_opaque_ref('issue', issue.id)}/resolve"
        form = {"action_type": "reverse_transaction",
                "transition_id": str(latest_transition_id(issue))}
    else:
        url = f"/admin/void-transaction/{tx.id}"
    class_id = tx.class_id
    counts = lambda: (Transaction.query.count(), EntitlementEvent.query.count())
    before = counts()
    monkeypatch.setattr(store_service, "resolve_entitlement_product", lambda event: None)

    response = class_request(client, class_id).post(
        url, data=form,
        headers=XHR if caller == "banking" else {})

    if caller == "banking":
        assert response.status_code == 400
        assert response.get_json()["message"] == MISSING_PURCHASE_VERSION_MESSAGE
    else:
        with client.session_transaction() as session:
            assert ("error", MISSING_PURCHASE_VERSION_MESSAGE) in session.get("_flashes", [])
    db.session.expire_all()
    assert counts() == before
    assert caplog.text.count("Integrity defect") == 1


@pytest.mark.parametrize("scope", ["one", "class"])
def test_FEAT_LED_002__a_contribution_without_its_version_is_still_reversed(
    client, app, classroom, monkeypatch, caplog, scope
):
    """A goal contribution has no expiry of its own, so eligibility does not need the version."""
    buyers = classroom.students[:1 if scope == "one" else 2]
    lineage, purchases = _goal(classroom, buyers)
    ids, class_id = [(tx.id, tx.seat_id) for tx in purchases], classroom.class_id
    monkeypatch.setattr(store_service, "resolve_entitlement_product", lambda event: None)

    url = (f"/admin/void-transaction/{ids[0][0]}" if scope == "one"
           else f"/admin/store/goal/{lineage}/reverse")
    class_request(client, class_id).post(url)

    db.session.expire_all()
    for _tx_id, seat_id in ids:
        assert get_available_balance(seat_id, class_id, "checking") == Decimal("100.00")
        removed = Transaction.query.filter_by(
            class_id=class_id, seat_id=seat_id, type="void_item_removed").one()
        assert removed.description == "item removed"
    assert caplog.text.count("Integrity defect") == len(ids)


# --- Collective goals -------------------------------------------------------

def _goal(room, buyers, **definition):
    definition.setdefault("collective_goal_type", "fixed")
    if definition["collective_goal_type"] == "fixed":
        definition.setdefault("collective_goal_target", 2)
    definition.setdefault("collective_goal_expires_at",
                          temporal.calendar_days_later(temporal.now(), 30, class_id=room.class_id))
    product = _product(room, "COLLECTIVE_GOAL", **definition)
    purchases = []
    for student in buyers:
        _fund(room, student)
        purchases.append(_buy(room, student, product))
    return product.product_lineage_uuid, purchases


def _reverse_class(room, lineage, key="auth:class-goal"):
    return execute_goal_class_reversal(
        class_id=room.class_id, product_lineage_uuid=lineage, actor_seat_id=room.teacher_seat_id,
        correlation_id="auth-class-goal", idempotency_key=key,
    )


def _join(room):
    row = {"first_name": "Late", "last_name": "Joiner", "chosen_word": "comet",
           "pin": "4821", "passphrase": "late joiner phrase"}
    seat = add_roster_seats(room, [row])[0]
    return claim_roster_seat(room.join_code, seat.id, row).seat


def _balances(room, students):
    return [get_available_balance(s.seat_id, room.class_id, "checking") for s in students]


def test_DOM_STORE_001__open_goal_reverses_one_student_but_not_the_class(client, app, classroom):
    lineage, (purchase,) = _goal(classroom, classroom.students[:1])
    assert goal_reversal_state(classroom.class_id, lineage) == "OPEN"
    assert resolve_reversal_eligibility(purchase).eligible
    with pytest.raises(TransactionNotReversible, match="not been met"):
        _reverse_class(classroom, lineage)
    db.session.rollback()
    assert "Reverse for class" not in client.get("/admin/store").get_data(as_text=True)
    assert class_request(client, purchase.class_id).post(f"/admin/void-transaction/{purchase.id}", headers=XHR).status_code == 200


def test_DOM_STORE_001__met_goal_reverses_only_for_the_whole_class(client, app, classroom):
    buyers = classroom.students[:2]
    lineage, purchases = _goal(classroom, buyers)
    assert goal_reversal_state(classroom.class_id, lineage) == "MET"
    for purchase in purchases:
        _assert_refused_everywhere(client, purchase)
    assert _balances(classroom, buyers) == [Decimal("95.00")] * 2
    assert "Reverse for class" in client.get("/admin/store").get_data(as_text=True)

    url = f"/admin/store/goal/{lineage}/reverse"
    page = class_request(client, purchase.class_id).post(url, follow_redirects=True).get_data(as_text=True)

    assert "2 student(s) refunded" in page and "Reverse for class" not in page
    db.session.expire_all()
    assert _balances(classroom, buyers) == [Decimal("100.00")] * 2
    assert EntitlementEvent.query.filter_by(
        class_id=classroom.class_id, product_id=lineage, event_type="REVOKED").count() == 2
    rows = Transaction.query.count()
    class_request(client, purchase.class_id).post(url)
    assert Transaction.query.count() == rows, "a repeat refunds nobody twice"


def test_DOM_STORE_001__redeemed_goal_is_final_for_everyone(client, app, classroom):
    """Redeeming writes one CONSUMED per contributor, together."""
    buyers = classroom.students[:2]
    lineage, purchases = _goal(classroom, buyers)
    assert "Mark as redeemed" in client.get("/admin/store").get_data(as_text=True)
    page = class_request(client, classroom.class_id).post(f"/admin/store/goal/{lineage}/redeem", follow_redirects=True)
    assert "marked as redeemed" in page.get_data(as_text=True)
    assert {e.target_seat_id for e in EntitlementEvent.query.filter_by(
        class_id=classroom.class_id, product_id=lineage, event_type="CONSUMED")} == {
        s.seat_id for s in buyers}

    assert goal_reversal_state(classroom.class_id, lineage) == "REDEEMED"
    for purchase in purchases:
        _assert_refused_everywhere(client, purchase)
    with pytest.raises(TransactionNotReversible, match="redeemed"):
        _reverse_class(classroom, lineage)
    db.session.rollback()
    class_request(client, classroom.class_id).post(f"/admin/store/goal/{lineage}/reverse")
    assert _balances(classroom, buyers) == [Decimal("95.00")] * 2
    assert "Reverse for class" not in client.get("/admin/store").get_data(as_text=True)


def test_DOM_STORE_001__a_goal_past_its_deadline_is_closed_before_the_sweep(app, classroom):
    lineage, (purchase,) = _goal(classroom, classroom.students[:1])
    with temporal.pinned_clock(
        temporal.calendar_days_later(temporal.now(), 40, class_id=classroom.class_id)
    ):
        assert goal_reversal_state(classroom.class_id, lineage) == "CLOSED"
        assert not resolve_reversal_eligibility(purchase).eligible
        assert not resolve_goal_class_reversal(classroom.class_id, lineage).eligible


def test_DOM_STORE_001__a_new_student_does_not_reopen_a_met_whole_class_goal(app, classroom):
    lineage, purchases = _goal(classroom, classroom.students, collective_goal_type="whole_class")
    assert goal_reversal_state(classroom.class_id, lineage) == "MET"
    before = count_class_size(classroom.class_id)

    _join(classroom)

    assert count_class_size(classroom.class_id) == before + 1
    assert goal_reversal_state(classroom.class_id, lineage) == "MET"
    assert not resolve_reversal_eligibility(purchases[0]).eligible


def test_DOM_STORE_001__class_reversal_is_all_or_nothing(app, classroom, monkeypatch):
    import app.feats.transaction_void_feat as command
    buyers = classroom.students[:2]
    lineage, _purchases = _goal(classroom, buyers)
    real, calls = command.reverse_transaction, []

    def second_fails(*args, **kwargs):
        calls.append(1)
        if len(calls) == 2:
            raise RuntimeError("injected")
        return real(*args, **kwargs)

    monkeypatch.setattr(command, "reverse_transaction", second_fails)
    with pytest.raises(RuntimeError, match="injected"):
        _reverse_class(classroom, lineage)
    db.session.rollback()
    db.session.expire_all()
    assert len(calls) == 2
    assert _balances(classroom, buyers) == [Decimal("95.00")] * 2
    assert EntitlementEvent.query.filter_by(
        class_id=classroom.class_id, event_type="REVOKED").count() == 0


def test_DOM_STORE_001__one_untraceable_contribution_refuses_the_whole_class(app, classroom, monkeypatch):
    buyers = classroom.students[:2]
    lineage, purchases = _goal(classroom, buyers)
    real = ledger_correction_service.reversible_operation
    monkeypatch.setattr(ledger_correction_service, "reversible_operation",
                        lambda tx: None if tx.id == purchases[1].id else real(tx))
    with pytest.raises(TransactionNotReversible):
        _reverse_class(classroom, lineage)
    db.session.rollback()
    assert _balances(classroom, buyers) == [Decimal("95.00")] * 2


def test_DOM_STORE_001__class_reversal_stays_in_the_active_class(client, app, classroom):
    buyers = classroom.students[:2]
    lineage, _purchases = _goal(classroom, buyers)
    class_id, seat_ids = classroom.class_id, [s.seat_id for s in buyers]
    other = initialize_as_teacher("biology_block_a", client, app)
    enable_class_feature(class_id=other.class_id, feature="store")

    assert class_request(client, other.class_id).post(f"/admin/store/goal/{lineage}/reverse").status_code == 404

    assert [get_available_balance(s, class_id, "checking") for s in seat_ids] == [Decimal("95.00")] * 2


def test_DOM_STORE_001__only_a_met_goal_can_be_redeemed_and_only_once(client, app, classroom):
    lineage, _purchases = _goal(classroom, classroom.students[:1])
    url = f"/admin/store/goal/{lineage}/redeem"

    def redeemed():
        return EntitlementEvent.query.filter_by(
            class_id=classroom.class_id, event_type="CONSUMED").count()

    assert "Mark as redeemed" not in client.get("/admin/store").get_data(as_text=True)
    class_request(client, classroom.class_id).post(url)
    assert redeemed() == 0

    student = classroom.students[1]
    _fund(classroom, student)
    product = StoreProduct.query.filter_by(
        class_id=classroom.class_id, product_lineage_uuid=lineage).one()
    _buy(classroom, student, product)
    class_request(client, classroom.class_id).post(url)
    class_request(client, classroom.class_id).post(url)
    assert redeemed() == 2

    late = classroom.students[2]
    _fund(classroom, late)
    result = execute_store_purchase(
        canonical_context=CanonicalContext(user_id=late.user_id, class_id=classroom.class_id,
                                           seat_id=late.seat_id, actor_role="student"),
        policy_uuid=product.policy_uuid, quantity=1,
    )
    assert not result.success, "a redeemed goal takes no more money"


def _teacher(room):
    return CanonicalContext(user_id=room.teacher_user_id, class_id=room.class_id,
                            seat_id=room.teacher_seat_id, actor_role="teacher")


def _redeem(room, lineage, key="auth:redeem"):
    from app.feats.entitlement_lifecycle_feat import execute_goal_redemption
    count = execute_goal_redemption(
        class_id=room.class_id, product_lineage_uuid=lineage, ctx=_teacher(room), idempotency_key=key)
    db.session.commit()
    return count


def _goal_events(room, lineage, event_type):
    return EntitlementEvent.query.filter_by(
        class_id=room.class_id, product_id=lineage, event_type=event_type).count()


def _unclaim(client, student):
    seat = db.session.get(Seat, student.seat_id)
    response = class_request(client, seat.class_id).post("/admin/student/unclaim", json=dict(
        seat_id=seat.id, claim_generation=seat.claim_generation,
        first_name="Former", last_name="Holder", confirmation="UNCLAIM"))
    assert response.status_code == 200, response.get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(Seat, student.seat_id).user_id is None


def _delete(room, student):
    from app.services.store.collective_goals import record_goals_met
    from app.utils.student_deletion import remove_student_from_teacher_scope
    db.session.expunge_all()
    with FEATContext("FEAT-IDEN-006", idempotency_key=f"auth:delete:{student.seat_id}"):
        remove_student_from_teacher_scope(student.seat_id, room.teacher_user_id, room.class_id)
        record_goals_met(room.class_id)
    db.session.commit()


@pytest.mark.parametrize("failing_step", ["second_student", "after_every_student"])
def test_DOM_STORE_001__redemption_is_all_or_nothing(app, classroom, monkeypatch, failing_step):
    from app.services import store_service
    lineage, _purchases = _goal(classroom, classroom.students[:2])
    real, calls = entitlement_service.consume_entitlement, []

    def consume(**kwargs):
        calls.append(1)
        if failing_step == "second_student" and len(calls) == 2:
            raise RuntimeError("injected")
        return real(**kwargs)

    def retire(*args):
        raise RuntimeError("injected")

    monkeypatch.setattr(entitlement_service, "consume_entitlement", consume)
    if failing_step == "after_every_student":
        monkeypatch.setattr(store_service, "retire_lineage", retire)
    with pytest.raises(RuntimeError, match="injected"):
        _redeem(classroom, lineage)
    db.session.rollback()
    assert len(calls) == 2
    assert _goal_events(classroom, lineage, "CONSUMED") == 0
    assert goal_reversal_state(classroom.class_id, lineage) == "MET"


def test_DOM_IDEN_002__an_unclaimed_contributor_to_an_open_goal_is_not_refunded(client, app, classroom):
    lineage, (purchase,) = _goal(classroom, classroom.students[:1])
    assert resolve_reversal_eligibility(purchase).eligible
    _unclaim(client, classroom.students[0])
    assert not resolve_reversal_eligibility(purchase).eligible


@pytest.mark.parametrize("deleted", ["all_but_one", "all"])
@pytest.mark.parametrize("goal_type", ["fixed", "whole_class"])
def test_DOM_STORE_001__deleting_contributors_never_reopens_a_redeemed_goal(
    client, app, classroom, deleted, goal_type,
):
    buyers = classroom.students if goal_type == "whole_class" else classroom.students[:2]
    lineage, purchases = _goal(classroom, buyers, collective_goal_type=goal_type)
    policy_uuid = StoreProduct.query.filter_by(product_lineage_uuid=lineage).one().policy_uuid
    ids = [tx.id for tx in purchases]
    _redeem(classroom, lineage)
    late_id = _join(classroom).id  # keeps the class alive when every contributor goes
    leaving = buyers if deleted == "all" else buyers[:-1]
    for student in leaving:
        _delete(classroom, student)

    assert not resolve_goal_class_reversal(classroom.class_id, lineage).eligible
    class_request(client, classroom.class_id).post(f"/admin/store/goal/{lineage}/reverse")
    assert _goal_events(classroom, lineage, "REVOKED") == 0
    survivors = [tx for tx in (db.session.get(Transaction, i) for i in ids) if tx is not None]
    assert len(survivors) == len(buyers) - len(leaving)
    for tx in survivors:
        assert not resolve_reversal_eligibility(tx).eligible
        assert not has_exact_reversal(tx)

    # Nobody can start it again either, even when no redeemed record is left.
    late = db.session.get(Seat, late_id)
    with FEATContext("FEAT-LED-001", idempotency_key="auth:fund:late"):
        record_ledger_fixture(seat_id=late.id, class_id=classroom.class_id, amount=Decimal("50.00"))
    db.session.commit()
    result = execute_store_purchase(
        canonical_context=CanonicalContext(user_id=late.user_id, class_id=classroom.class_id,
                                           seat_id=late.id, actor_role="student"),
        policy_uuid=policy_uuid, quantity=1)
    assert not result.success


def test_DOM_STORE_001__the_sweep_does_not_refund_a_met_goal_after_a_student_joins(app, classroom):
    from app.scheduled_tasks import run_collective_goal_expiry_job
    lineage, _purchases = _goal(classroom, classroom.students, collective_goal_type="whole_class")
    _join(classroom)
    with temporal.pinned_clock(
        temporal.calendar_days_later(temporal.now(), 40, class_id=classroom.class_id)
    ):
        run_collective_goal_expiry_job()
    assert EntitlementEvent.query.filter_by(
        class_id=classroom.class_id, product_id=lineage, event_type="EXPIRED").count() == 0
