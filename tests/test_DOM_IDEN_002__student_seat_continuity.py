"""DOM-IDEN-002 §VIII.1: an unclaimed seat is the subject of no economic event.

A student request resolves its context before it waits on the Seat lock. If the
teacher's Unclaim commits in that gap, the command must refuse under the lock,
whether the seat is then unclaimed or claimed by someone else.
"""

import importlib
from concurrent.futures import ThreadPoolExecutor
from time import monotonic, sleep
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.cancel_insurance_feat import execute_cancel_insurance
from app.feats.entitlement_lifecycle_feat import execute_use_item_immediate, execute_use_item_request
from app.feats.hall_pass_request_feat import cancel_hall_pass_request, submit_hall_pass_request
from app.feats.identity_feat import activate_student_credentials, unclaim_student_seat
from app.feats.insurance_claim_feat import submit_insurance_claim
from app.feats.insurance_premium_payment_feat import execute_insurance_premium_payment
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.feats.rent_payment_feat import execute_rent_bill_payment
from app.feats.transfer_feat import execute_account_transfer
from app.models import AttendanceSession, EntitlementEvent, IssueCategory, PendingAction, Seat, Transaction
from app.services.context_resolver import CanonicalContext, ContextNotEstablished
from app.services.ledger_balance_query_service import get_available_balances
from app.utils.issue_categories import init_default_categories
from app.utils.issue_helpers import create_issue
from tests.dom.identity.helpers import prepared_credential_attempt
from tests.helpers import temporal
from tests.helpers.canonical_session import student_context
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.classroom_initializer import initialize, initialize_as_student
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.store_products import publish_store_product
from tests import test_rent_lifecycle as rent_tests  # module import: do not re-collect its classes

# command -> (module, FEAT name the route calls)
ENTRY = {
    "transfer": ("app.routes.student", "execute_account_transfer"),
    "purchase": ("app.routes.api", "execute_store_purchase"),
    "tap": ("app.routes.api", "record_attendance_session"),
}


def _setup(client, app):
    room, student = initialize_as_student("chemistry_p1", client, app)
    ids = dict(
        class_id=room.class_id, seat=student.seat.id, pin=student.pin, passphrase=student.passphrase,
        teacher=CanonicalContext(user_id=room.teacher_user.id, class_id=room.class_id,
                                 seat_id=room.teacher_seat.id, actor_role="teacher"),
    )
    for feature in ("banking", "store"):
        enable_class_feature(class_id=room.class_id, feature=feature)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"prod:{uuid4().hex}"):
        ids["policy"] = publish_store_product(
            class_id=room.class_id, entitlement_type="DELAYED_USE", price="5.00").policy_uuid
    db.session.commit()
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"seed:{uuid4().hex}"):
        create_ledger_idempotent_transaction(
            idempotency_key=f"seed:{uuid4().hex}", seat_id=ids["seat"], class_id=ids["class_id"],
            amount=Decimal("100.00"), account_type="checking", type="payroll", description="seed")
    db.session.commit()
    return ids


def _state(ids):
    """Everything a student command could leave on the seat."""
    db.session.rollback()
    seat = ids["seat"]
    return (
        get_available_balances(seat, ids["class_id"]),
        Transaction.query.filter_by(seat_id=seat).count(),
        EntitlementEvent.query.filter_by(target_seat_id=seat).count(),
        AttendanceSession.query.filter_by(target_seat_id=seat).count(),
        PendingAction.query.filter_by(seat_id=seat).count(),
    )


def _request(client, ids, command):
    if command == "transfer":
        with client.session_transaction() as sess:
            sess["transfer_token"] = "tok"
        return client.post("/student/transfer", headers={"X-Requested-With": "XMLHttpRequest"}, data=dict(
            transfer_token="tok", pin=ids["pin"], from_account="checking", to_account="savings",
            amount="40.00"))
    if command == "purchase":
        return client.post("/api/purchase-item", json=dict(
            policy_uuid=ids["policy"], passphrase=ids["passphrase"], quantity=1,
            client_purchase_id=uuid4().hex))
    return client.post("/api/tap", json=dict(pin=ids["pin"], action="start_work"))


def _on_other_connection(app, work):
    def run():
        with app.app_context():
            try:
                work()
                db.session.commit()
            finally:
                db.session.remove()

    with ThreadPoolExecutor(1) as pool:
        pool.submit(run).result(timeout=20)


def _unclaim(ids):
    unclaim_student_seat(
        canonical_context=ids["teacher"], seat_id=ids["seat"],
        expected_generation=db.session.get(Seat, ids["seat"]).claim_generation,
        first_name="Former", last_name="Holder", correlation_id=f"c{uuid4().hex}",
        idempotency_key=f"u:{uuid4().hex}")


def _reclaim(ids):
    result = activate_student_credentials(
        **prepared_credential_attempt(seat_id=ids["seat"], username="cometreturn"),
        seat_id=ids["seat"], user_id=None, username="cometreturn", pin="4826",
        passphrase="new-passphrase7",
        claim_generation=db.session.get(Seat, ids["seat"]).claim_generation,
        correlation_id="continuity", idempotency_key=f"continuity:{uuid4().hex}")
    assert result.success, result.error_message


@pytest.mark.parametrize("reclaim", [False, True], ids=["unclaimed", "reclaimed"])
@pytest.mark.parametrize("command", list(ENTRY))
def test_DOM_IDEN_002__unclaim_between_request_and_seat_lock_refuses(client, app, monkeypatch, command, reclaim):
    ids = _setup(client, app)
    before = _state(ids)
    module = importlib.import_module(ENTRY[command][0])
    real = getattr(module, ENTRY[command][1])

    def interleaved(*args, **kwargs):
        _on_other_connection(app, lambda: _unclaim(ids))
        if reclaim:
            _on_other_connection(app, lambda: _reclaim(ids))
        return real(*args, **kwargs)

    monkeypatch.setattr(module, ENTRY[command][1], interleaved)
    db.session.remove()
    response = _request(client, ids, command)

    if command == "transfer":  # the student blueprint's lost-class-context answer
        assert response.status_code == 302
        assert "/student/select-class-context" in response.headers["Location"]
    else:  # the api blueprint's
        assert response.status_code == 401
    assert _state(ids) == before


@pytest.mark.parametrize("command", list(ENTRY))
def test_DOM_IDEN_002__command_committed_before_unclaim_stands(client, app, command):
    ids = _setup(client, app)
    before = _state(ids)
    db.session.remove()
    assert _request(client, ids, command).status_code == 200
    after = _state(ids)
    assert after != before
    _on_other_connection(app, lambda: _unclaim(ids))
    assert _state(ids) == after


def _wait_for_lock_waiters(watch, count):
    deadline = monotonic() + 15
    waiting = "SELECT count(*) FROM pg_stat_activity WHERE datname = current_database() AND wait_event_type = 'Lock'"
    while watch.execute(text(waiting)).scalar() < count:
        assert monotonic() < deadline, f"fewer than {count} sessions are waiting on a lock"
        sleep(0.05)


def test_DOM_IDEN_002__transfer_that_waited_behind_unclaim_refuses(client, app):
    """The check must follow the lock wait: the transfer starts while the seat is still
    claimed, queues for the Seat row behind Unclaim, and gets it after Unclaim commits."""
    ids = _setup(client, app)
    before = _state(ids)
    user_id = db.session.get(Seat, ids["seat"]).user_id
    db.session.remove()
    outcome = {}

    def on_its_own_connection(work):
        def run():
            with app.app_context():
                try:
                    work()
                    db.session.commit()
                except Exception as error:  # reported to the test, which asserts on it
                    db.session.rollback()
                    outcome[work.__name__] = error
                finally:
                    db.session.remove()
        return run

    def unclaim():
        _unclaim(ids)

    def transfer():
        with FEATContext("FEAT-LED-000", idempotency_key=f"wait:{uuid4().hex}"):
            execute_account_transfer(
                seat_id=ids["seat"], class_id=ids["class_id"], user_id=user_id,
                amount=Decimal("40.00"), from_account="checking", to_account="savings")

    autocommit = db.engine.connect().execution_options(isolation_level="AUTOCOMMIT")
    with db.engine.connect() as holder, autocommit as watch, ThreadPoolExecutor(2) as pool:
        holder.execute(text("SELECT id FROM seats WHERE id = :id FOR UPDATE"), {"id": ids["seat"]})
        try:
            first = pool.submit(on_its_own_connection(unclaim))
            _wait_for_lock_waiters(watch, 1)
            second = pool.submit(on_its_own_connection(transfer))
            _wait_for_lock_waiters(watch, 2)
        finally:
            # Before the executor joins its workers, or a failed wait hangs instead of failing.
            holder.rollback()
        first.result(timeout=20)
        second.result(timeout=20)

    assert "unclaim" not in outcome, outcome
    assert isinstance(outcome.get("transfer"), ContextNotEstablished), outcome
    assert db.session.get(Seat, ids["seat"]).claimed_at is None
    assert _state(ids) == before


def _issue(context):
    init_default_categories(correlation_id="continuity-categories", idempotency_key=f"cat:{uuid4().hex}")
    category = IssueCategory.query.filter_by(is_active=True).first()
    db.session.commit()
    return create_issue(
        actor=db.session.get(Seat, context.seat_id), user_id=context.user_id, class_id=context.class_id,
        category_id=category.id, explanation="x", include_recent_error=False,
        correlation_id=f"corr_support_issue_{uuid4().hex}", idempotency_key=f"issue:{uuid4().hex}")


def _seat_args(c):
    return dict(canonical_context=c, class_id=c.class_id, seat_id=c.seat_id)


# The other student commands: each must reach the check before it reads anything it needs.
COMMANDS = {
    "insurance_purchase": lambda c: execute_purchase_insurance(
        canonical_context=c, policy_uuid=str(uuid4()), idempotency_key=uuid4().hex),
    "insurance_cancel": lambda c: execute_cancel_insurance(
        canonical_context=c, policy_uuid=str(uuid4()), idempotency_key=uuid4().hex),
    "insurance_premium": lambda c: execute_insurance_premium_payment(
        **_seat_args(c), entitlement_id="none", idempotency_key=uuid4().hex),
    "insurance_claim": lambda c: submit_insurance_claim(
        canonical_context=c, entitlement_id="none", claim_subject={}),
    "hall_pass_request": lambda c: submit_hall_pass_request(
        ctx=c, destination="Bathroom", requested_at_utc=temporal.now(), idempotency_key=uuid4().hex),
    "hall_pass_cancel": lambda c: cancel_hall_pass_request(
        ctx=c, request_id="none", idempotency_key=uuid4().hex),
    "use_item_request": lambda c: execute_use_item_request(
        **_seat_args(c), entitlement_id="none", action_payload={}, idempotency_key=uuid4().hex),
    "use_item_immediate": lambda c: execute_use_item_immediate(
        canonical_context=c, class_id=c.class_id, target_seat_id=c.seat_id, entitlement_id="none",
        product_id="none", entitlement_type="DELAYED_USE", acquisition_type="PURCHASE",
        item_type="immediate", details="", idempotency_key=uuid4().hex),
    "support_issue": _issue,
}


@pytest.mark.parametrize("command", list(COMMANDS))
def test_DOM_IDEN_002__stale_context_refused_by_command(client, app, command):
    ids = _setup(client, app)
    context = student_context(ids["seat"])
    db.session.remove()
    _on_other_connection(app, lambda: _unclaim(ids))
    before = _state(ids)

    with pytest.raises(ContextNotEstablished):
        COMMANDS[command](context)
    assert _state(ids) == before


@pytest.mark.preset_classroom  # the rent helper needs the preset settings rows
def test_DOM_IDEN_002__stale_context_refused_by_rent_bill_payment(app):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        _, seat_id = rent_tests.TestRentBillGroupPayment()._prime_bill_with_late_fee(app, classroom)
        db.session.commit()
        ids = dict(class_id=classroom.class_id, seat=seat_id, teacher=CanonicalContext(
            user_id=classroom.teacher_user.id, class_id=classroom.class_id,
            seat_id=classroom.teacher_seat.id, actor_role="teacher"))
        context = student_context(seat_id)
        db.session.remove()
        _on_other_connection(app, lambda: _unclaim(ids))
        before = _state(ids)

        with pytest.raises(ContextNotEstablished):
            execute_rent_bill_payment(
                context.class_id, seat_id, f"rent:{context.class_id}:{seat_id}:cycle:1",
                canonical_context=context, idempotency_key=uuid4().hex)
        assert _state(ids) == before
