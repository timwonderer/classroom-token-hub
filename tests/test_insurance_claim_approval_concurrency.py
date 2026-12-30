"""Concurrent claim decisions stay within DOM-STORE-001 §VII limits (FEAT-STOR-003).

Each decision and submission is a signed-in request to its real page. The first
command is paused right after it reads the period's approved payouts. The second
then runs until it finishes or PostgreSQL reports it waiting on the first, so the
interleaving does not depend on timing.
"""
import sys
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
from app.models import Transaction
from app.services import insurance_claim_service
from app.services.context_resolver import CanonicalContext
from tests.helpers.class_domain import manual_payroll
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.classroom_initializer import initialize
from tests.helpers.insurance_domain import buy_policy, file_claim, publish_policy
from tests.helpers.store_products import publish_and_buy

pytestmark = pytest.mark.preset_classroom


def _setup(app, filed):
    """A class with one bought policy (cap 30.00) and ``filed`` claims of 20.00 each."""
    c = initialize("chemistry_p1", app)
    s = c.students[0]
    ids = {"class_id": c.class_id, "seat": s.seat_id, "room": c}
    teacher, student = app.test_client(), app.test_client()
    login_teacher(teacher, c)
    policy_uuid = publish_policy(teacher, c.class_id, dict(
        insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
        bill_preview_days=3, nonpayment_mode="ACCUMULATE",
        reimbursement_percentage="80", payout_multiple="3",
        claims_per_week_equivalent="5", claim_window_days="7", title="Cover"))
    assert manual_payroll(teacher, student_ids=[s.seat.public_id], description="test funding",
                          amount="500.00").status_code == 302
    login_student(student, s)
    ids["entitlement"] = buy_policy(student, s, policy_uuid)
    ids["losses"] = [publish_and_buy(teacher, student, s, name=f"Lost item {n}", price="25.00").transaction_id
                     for n in range(filed + 1)]
    ids["claims"] = [file_claim(student, c.class_id, policy_uuid, ids["entitlement"], {"transaction_id": txn})
                     for txn in ids["losses"][:filed]]
    ids["teacher_browser"], ids["student_browser"], ids["policy"] = teacher, student, policy_uuid
    return ids


def _submit(ids, txn_id):
    """The student files a claim on the claim page. Returns the new claim_id."""
    return file_claim(ids["student_browser"], ids["class_id"], ids["policy"], ids["entitlement"],
                      {"transaction_id": txn_id})


def _tab(app, ids):
    """Another tab of the teacher's signed-in browser: it presents the cookie sign-in issued.

    A teacher has one live session, so two requests at once share it, as two tabs do.
    """
    cookie = ids["teacher_browser"].get_cookie(app.config["SESSION_COOKIE_NAME"])
    tab = app.test_client()
    tab.set_cookie(cookie.key, cookie.value, domain=cookie.domain)
    return tab


def _approve(app, ids, claim_id):
    """Approve on the review page, from a tab opened now. Returns the request to send."""
    tab = _tab(app, ids)
    return lambda: tab.post(f"/admin/insurance/claim/{claim_id}", data={"status": "approved"})


def _race(app, monkeypatch, first, second):
    """Run ``second`` while ``first`` is paused; return (results, second_waited)."""
    real = claims._sum_approved_payouts
    worker, paused, waited = local(), Event(), Event()
    other_done = Event()

    def pausing(*args):
        total = real(*args)
        # The review page also reads the total to draw itself, before the command
        # takes its lock; only the command's own read is paused.
        display = sys._getframe(1).f_code.co_name == "describe_claim_contract"
        if not display and getattr(worker, "first", False) and not paused.is_set():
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
                return action()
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


def _status(ids, claim_id):
    db.session.expire_all()
    return insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status


def test_DOM_STORE_001__two_claims_approved_at_once_stay_within_the_period_cap(app, monkeypatch):
    ids = _setup(app, filed=2)
    one, two = ids["claims"]
    results, waited = _race(app, monkeypatch, _approve(app, ids, one), _approve(app, ids, two))

    assert [r.status_code for r in results] == [302, 302]
    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")]
    assert waited


def test_DOM_STORE_001__one_claim_approved_twice_at_once_is_decided_once(app, monkeypatch):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]
    results, waited = _race(app, monkeypatch, _approve(app, ids, claim_id),
                            _approve(app, ids, claim_id))

    # The first is redirected as approved; the second gets the page back with the refusal.
    assert [r.status_code for r in results] == [302, 200]
    assert (f"Claim {claim_id} is already terminal (APPROVED); decisions are immutable"
            in results[1].get_data(as_text=True))
    assert _paid(ids) == [Decimal("20.00")]
    assert waited


@pytest.mark.parametrize("approval_first", [True, False], ids=["approval-first", "submission-first"])
def test_FEAT_STOR_003__approval_and_submission_serialize_without_deadlock(
    app, monkeypatch, approval_first
):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]
    approve = _approve(app, ids, claim_id)
    submit = lambda: _submit(ids, ids["losses"][1])  # noqa: E731
    order = (approve, submit) if approval_first else (submit, approve)
    results, waited = _race(app, monkeypatch, *order)

    # _submit asserts its own claim was filed; here the approval must have succeeded.
    assert results[0 if approval_first else 1].status_code == 302
    assert waited
    assert _status(ids, claim_id) == "APPROVED"


def test_DOM_STORE_001__review_page_decision_counts_a_payout_made_while_it_waited(app, monkeypatch):
    """The review page loads the entitlement's claims before it decides one."""
    ids = _setup(app, filed=2)
    one, two = ids["claims"]
    _, waited = _race(app, monkeypatch, _approve(app, ids, one), _approve(app, ids, two))

    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")]
    assert waited


def test_DOM_STORE_001__decision_rereads_sibling_claims_loaded_before_the_lock(app, monkeypatch):
    ids = _setup(app, filed=2)
    one, two = ids["claims"]
    room = ids["room"]
    teacher = CanonicalContext(user_id=room.teacher_user_id, class_id=ids["class_id"],
                               seat_id=room.teacher_seat_id, actor_role="teacher")

    def decide_with_siblings_already_loaded():
        # Inside an enclosing command the decision does not start its own transaction,
        # so nothing discards what this session has already loaded.
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"outer:{uuid4().hex}"):
            loaded = insurance_claim_service.list_claims_for_entitlement(
                class_id=ids["class_id"], entitlement_id=ids["entitlement"])
            assert {c.claim_id for c in loaded} == {one, two}
            result = claims.resolve_insurance_claim(
                canonical_context=teacher, claim_id=two, approved=True,
                idempotency_key=f"admin-insurance-approve:{two}")
        db.session.commit()
        return result

    results, waited = _race(app, monkeypatch, _approve(app, ids, one),
                            decide_with_siblings_already_loaded)

    assert _paid(ids) == [Decimal("10.00"), Decimal("20.00")], results
    assert waited


def test_INV_ARC_003__a_signed_in_student_cannot_decide_a_claim(app):
    ids = _setup(app, filed=1)
    [claim_id] = ids["claims"]

    response = ids["student_browser"].post(f"/admin/insurance/claim/{claim_id}",
                                           data={"status": "approved"})

    assert response.status_code == 302 and "/admin/login" in response.headers["Location"]
    assert _paid(ids) == []
    assert _status(ids, claim_id) == "SUBMITTED"
