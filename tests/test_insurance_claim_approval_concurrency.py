"""Concurrent claim decisions stay within DOM-STORE-001 §VII limits (FEAT-STOR-003).

The first command is paused right after it reads the period's approved payouts.
The second then runs until it finishes or PostgreSQL reports it waiting on the
first, so the interleaving does not depend on timing.
"""
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Event, local
from time import monotonic
from uuid import uuid4

import pytest

from sqlalchemy import text

from app.extensions import db
from app.feats import insurance_claim_feat as claims
from app.feats.base import FEATContext
from app.feats.class_configuration import configure_insurance_definition
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.models import EntitlementEvent, Transaction
from app.services import insurance_claim_service
from app.services.context_resolver import CanonicalContext
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.class_request import class_request
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.helpers.ledger import create_ledger_idempotent_transaction


def _setup(app, filed):
    """A class with one bought policy (cap 30.00) and ``filed`` claims of 20.00 each."""
    c = initialize("chemistry_p1", app)
    s = c.students[0]
    ids = {"class_id": c.class_id, "seat": s.seat_id, "room": c}
    ids["teacher"] = CanonicalContext(user_id=c.teacher_user_id, class_id=c.class_id,
                                      seat_id=c.teacher_seat_id, actor_role="teacher")
    ids["student"] = CanonicalContext(user_id=s.user_id, class_id=c.class_id,
                                      seat_id=s.seat_id, actor_role="student")
    enable_class_feature(class_id=c.class_id, feature="insurance")
    policy_uuid = configure_insurance_definition(
        class_id=c.class_id, canonical_context=ids["teacher"],
        submission=dict(insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
                        bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                        reimbursement_percentage="80", payout_multiple="3",
                        claims_per_week_equivalent="5", claim_window_days="7", title="Cover"),
        correlation_id=f"corr_{uuid4().hex}", idempotency_key=f"cfg:{uuid4().hex}").policy_uuid
    db.session.commit()
    _post(ids, "500.00", "payroll")
    execute_purchase_insurance(canonical_context=ids["student"], policy_uuid=policy_uuid,
                               idempotency_key=f"ins:{uuid4().hex}")
    db.session.commit()
    ids["entitlement"] = EntitlementEvent.query.filter_by(
        class_id=c.class_id, target_seat_id=s.seat_id,
        entitlement_type="INSURANCE", event_type="GRANTED").one().entitlement_id
    ids["losses"] = [_post(ids, "-25.00", "purchase") for _ in range(filed + 1)]
    ids["claims"] = []
    for txn in ids["losses"][:filed]:
        result = _submit(ids, txn)
        assert result.success, (result.error_code, result.error_message)
        ids["claims"].append(result.claim_id)
        db.session.commit()
    return ids


def _post(ids, amount, type_):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"seed:{uuid4().hex}"):
        txn, _ = create_ledger_idempotent_transaction(
            idempotency_key=f"seed:{uuid4().hex}", seat_id=ids["seat"], class_id=ids["class_id"],
            amount=Decimal(amount), account_type="checking", type=type_, description="test seed")
    db.session.commit()
    return txn.id


def _submit(ids, txn_id):
    return claims.submit_insurance_claim(canonical_context=ids["student"],
                                         entitlement_id=ids["entitlement"],
                                         claim_subject={"transaction_id": txn_id})


def _approve(ids, claim_id):
    return claims.resolve_insurance_claim(canonical_context=ids["teacher"], claim_id=claim_id,
                                          approved=True,
                                          idempotency_key=f"admin-insurance-approve:{claim_id}")


def _race(app, monkeypatch, first, second):
    """Run ``second`` while ``first`` is paused; return (results, second_waited)."""
    real = claims._sum_approved_payouts
    worker, paused, waited = local(), Event(), Event()
    other_done = Event()

    def pausing(*args):
        total = real(*args)
        if getattr(worker, "first", False) and not paused.is_set():
            pid = db.session.execute(text("SELECT pg_backend_pid()")).scalar_one()
            paused.set()
            deadline = monotonic() + 10
            while not other_done.is_set() and monotonic() < deadline:
                with db.engine.connect() as probe:
                    if probe.execute(text(
                        "SELECT count(*) FROM pg_stat_activity WHERE :p = ANY(pg_blocking_pids(pid))"
                    ), {"p": pid}).scalar_one():
                        waited.set()
                        break
                other_done.wait(.01)
        return total

    monkeypatch.setattr(claims, "_sum_approved_payouts", pausing)

    def run(action, is_first):
        with app.app_context():
            worker.first = is_first
            try:
                if not is_first:
                    assert paused.wait(10)
                result = action()
                db.session.commit()
                return result
            finally:
                worker.first = False
                if not is_first:
                    other_done.set()
                db.session.remove()

    db.session.remove()
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(run, first, True)
        b = pool.submit(run, second, False)
        results = a.result(timeout=30), b.result(timeout=30)
    return results, waited.is_set()


def _paid(ids):
    return sorted(t.amount for t in Transaction.query.filter_by(
        class_id=ids["class_id"], seat_id=ids["seat"], type="insurance_reimbursement"))


def test_DOM_STORE_001__two_claims_approved_at_once_stay_within_the_period_cap(app, monkeypatch):
    ids = _setup(app, filed=2)
    one, two = ids["claims"]
    results, waited = _race(app, monkeypatch, lambda: _approve(ids, one), lambda: _approve(ids, two))

    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")], results
    assert waited


def test_DOM_STORE_001__one_claim_approved_twice_at_once_is_decided_once(app, monkeypatch):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]
    results, waited = _race(app, monkeypatch, lambda: _approve(ids, claim_id),
                            lambda: _approve(ids, claim_id))

    assert [r.success for r in results] == [True, False], results
    assert results[1].error_code == "ALREADY_DECIDED"
    assert _paid(ids) == [Decimal("20.00")]
    assert waited


@pytest.mark.parametrize("approval_first", [True, False], ids=["approval-first", "submission-first"])
def test_FEAT_STOR_003__approval_and_submission_serialize_without_deadlock(
    app, monkeypatch, approval_first
):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]
    approve = lambda: _approve(ids, claim_id)  # noqa: E731
    submit = lambda: _submit(ids, ids["losses"][1])  # noqa: E731
    order = (approve, submit) if approval_first else (submit, approve)
    results, waited = _race(app, monkeypatch, *order)

    assert all(r.success for r in results), results
    assert waited
    assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "APPROVED"


def test_DOM_STORE_001__review_page_decision_counts_a_payout_made_while_it_waited(app, monkeypatch):
    """The review page loads the entitlement's claims before it decides one."""
    ids = _setup(app, filed=2)
    one, two = ids["claims"]
    page = app.test_client()
    login_teacher(page, ids["room"])
    db.session.commit()

    def decide_on_the_page():
        return class_request(page, ids["class_id"]).post(
            f"/admin/insurance/claim/{two}", data={"status": "approved"})

    _, waited = _race(app, monkeypatch, lambda: _approve(ids, one), decide_on_the_page)

    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")]
    assert waited


def test_DOM_STORE_001__decision_rereads_sibling_claims_loaded_before_the_lock(app, monkeypatch):
    ids = _setup(app, filed=2)
    one, two = ids["claims"]

    def decide_with_siblings_already_loaded():
        # Inside an enclosing command the decision does not start its own transaction,
        # so nothing discards what this session has already loaded.
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"outer:{uuid4().hex}"):
            loaded = insurance_claim_service.list_claims_for_entitlement(
                class_id=ids["class_id"], entitlement_id=ids["entitlement"])
            assert {c.claim_id for c in loaded} == {one, two}
            return _approve(ids, two)

    results, waited = _race(app, monkeypatch, lambda: _approve(ids, one),
                            decide_with_siblings_already_loaded)

    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")], results
    assert waited


def test_INV_ARC_003__a_seat_that_is_not_the_class_teachers_cannot_decide(app):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]
    student = ids["student"]
    forged = CanonicalContext(user_id=student.user_id, class_id=student.class_id,
                              seat_id=student.seat_id, actor_role="teacher")

    result = claims.resolve_insurance_claim(
        canonical_context=forged, claim_id=claim_id, approved=True,
        idempotency_key=f"admin-insurance-approve:{claim_id}")

    assert (result.success, result.error_code) == (False, "UNAUTHORIZED")
    assert _paid(ids) == []
    assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "SUBMITTED"
