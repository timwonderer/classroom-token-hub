"""A decided insurance claim shows the recorded decision, not a fresh estimate.

DOM-STORE-001 §VII.C (the decision is ``result_amount``; APPROVED/REJECTED are
terminal and immutable) and INV-CORE-000 §III.3 (later configuration or activity
does not restate a past outcome). Expected figures come from the ledger credit.
"""
from __future__ import annotations

import re
from decimal import Decimal
from uuid import uuid4

from sqlalchemy import event

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.class_configuration import configure_insurance_definition
from app.feats.insurance_claim_feat import submit_insurance_claim
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.models import EntitlementEvent, Transaction
from app.services import insurance_claim_service
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.class_domain import (
    enable_class_feature, put_payroll_setting_in_force, update_expected_weekly_hours,
)
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction

PURCHASE_COVER = dict(insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
                      bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                      reimbursement_percentage="80", payout_multiple="3",
                      claims_per_week_equivalent="5", claim_window_days="7", title="Basic Cover")
LOST_TIME = dict(insurance_type="PRODUCTIVITY", premium="100.00", charge_frequency="WEEKLY",
                 bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                 reimbursement_percentage="100", payout_multiple="1",
                 claimable_dates_per_week_equivalent="5", title="Lost Time")


def _ids(app, client, key):
    """A classroom from the initializer (SPEC-TEST-001), signed in as its teacher, with insurance on."""
    c = initialize_as_teacher(key, client, app)
    s = c.students[0]
    enable_class_feature(class_id=c.class_id, feature="insurance")
    return dict(classroom=c, class_id=c.class_id, t_user=c.teacher_user_id, t_seat=c.teacher_seat_id,
                s_user=s.user_id, s_seat=s.seat_id)


def _ctx(ids, role):
    """The initializer-verified identity, as the context a FEAT is handed."""
    p = "t" if role == "teacher" else "s"
    return CanonicalContext(user_id=ids[p + "_user"], class_id=ids["class_id"],
                            seat_id=ids[p + "_seat"], actor_role=role)


def _post(ids, amount, type_):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"seed:{uuid4().hex}"):
        txn, _ = create_ledger_idempotent_transaction(
            idempotency_key=f"seed:{uuid4().hex}", seat_id=ids["s_seat"], class_id=ids["class_id"],
            amount=Decimal(amount), account_type="checking", type=type_, description="test seed")
    db.session.commit()
    return txn.id


def _policy(ids, submission):
    policy_uuid = configure_insurance_definition(
        class_id=ids["class_id"], canonical_context=_ctx(ids, "teacher"), submission=submission,
        correlation_id=f"corr_{uuid4().hex}", idempotency_key=f"cfg:{uuid4().hex}").policy_uuid
    db.session.commit()
    return policy_uuid


def _buy(app, ids, policy_uuid):
    _post(ids, "500.00", "payroll")
    execute_purchase_insurance(canonical_context=_ctx(ids, "student"), policy_uuid=policy_uuid,
                               idempotency_key=f"ins:{uuid4().hex}")
    db.session.commit()
    return EntitlementEvent.query.filter_by(
        class_id=ids["class_id"], target_seat_id=ids["s_seat"],
        entitlement_type="INSURANCE", event_type="GRANTED").one().entitlement_id


def _submit(app, ids, entitlement_id, subject):
    result = submit_insurance_claim(canonical_context=_ctx(ids, "student"),
                                    entitlement_id=entitlement_id, claim_subject=subject)
    assert result.success, (result.error_code, result.error_message)
    db.session.commit()
    return result.claim_id


def _teacher(client, ids):
    login_teacher(client, ids["classroom"])


def _decide(app, client, ids, claim_id, expected, **data):
    _teacher(client, ids)
    assert client.post(f"/admin/insurance/claim/{claim_id}", data=data).status_code == 302
    db.session.expire_all()
    assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == expected


def _page(client, ids, claim_id):
    _teacher(client, ids)
    response = client.get(f"/admin/insurance/claim/{claim_id}")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _credits(app, ids):
    return [t.amount for t in Transaction.query.filter(
        Transaction.class_id == ids["class_id"], Transaction.seat_id == ids["s_seat"],
        Transaction.type.in_(("insurance_reimbursement", "manual_payment")),
    ).order_by(Transaction.id)]


def _shown(html):
    """Every money figure the page presents as this claim's payout."""
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", html, flags=re.S)
    text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
    return [Decimal(m) for m in re.findall(
        r"(?:Payout(?: if approved as claimed| at the claimed amount)?|Amount paid) \$([\d.]+)", text)]


def _assert_recorded(html, paid):
    assert _shown(html) == [paid]
    assert 'data-out="payout"' not in html
    assert "benefits remaining" not in html.lower()


def test_DOM_STORE_001__decided_purchase_claim_shows_the_recorded_payout(app, client):
    ids = _ids(app, client, "chemistry_p1")
    entitlement = _buy(app, ids, _policy(ids, PURCHASE_COVER))
    claims = []
    for _ in range(3):
        txn = _post(ids, "-20.00", "purchase")
        claims.append(_submit(app, ids, entitlement, {"transaction_id": txn}))
    first, second, rejected = claims

    _decide(app, client, ids, first, "APPROVED", status="approved")
    [paid_first] = _credits(app, ids)
    _assert_recorded(_page(client, ids, first), paid_first)

    _decide(app, client, ids, rejected, "REJECTED", status="rejected", rejection_reason="not covered")
    _decide(app, client, ids, second, "APPROVED", status="approved")
    paid_first, paid_second = _credits(app, ids)
    assert paid_first != paid_second  # the cap bit, so a recompute cannot match by luck

    _assert_recorded(_page(client, ids, first), paid_first)
    _assert_recorded(_page(client, ids, second), paid_second)
    html = _page(client, ids, rejected)
    assert _shown(html) == []
    assert "benefits remaining" not in html.lower()


def _lost_time_claim(app, client, ids, clock):
    # Lost-time cover needs a READY economy: expected weekly hours and a pay rate.
    assert update_expected_weekly_hours(client, "40").status_code in (200, 302)
    put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0.25"))
    policy = _policy(ids, LOST_TIME)
    entitlement = _buy(app, ids, policy)
    start = clock.now
    clock.now = temporal.calendar_days_later(start, 3, class_id=ids["class_id"])
    days = [temporal.class_date_of(temporal.calendar_days_later(start, n, class_id=ids["class_id"]),
                                   ids["class_id"]).isoformat() for n in (1, 2)]
    claim_id = _submit(app, ids, entitlement, {"claimed_dates": [
        {"date": days[0], "hours": "2", "explanation": "sick"},
        {"date": days[1], "hours": "1", "explanation": "sick"}]})
    return claim_id, days


def test_INV_CORE_000__approved_lost_time_claim_keeps_its_payout_after_a_pay_change(app, client):
    ids = _ids(app, client, "ap_csp_p3")
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(app, client, ids, clock)

        # Control: undecided claims still get the live estimate (3 h x $15).
        assert _shown(_page(client, ids, claim_id)) == [Decimal("45.00")]

        _decide(app, client, ids, claim_id, "APPROVED", status="approved",
                **{f"approve_hours-{days[0]}": "1", f"approve_note-{days[0]}": "half",
                   f"approve_hours-{days[1]}": "1"})
        [paid] = _credits(app, ids)
        _assert_recorded(_page(client, ids, claim_id), paid)

        put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0.50"))
        _assert_recorded(_page(client, ids, claim_id), paid)


def test_DOM_STORE_001__rejected_lost_time_claim_shows_no_payout(app, client):
    ids = _ids(app, client, "ap_csp_p3")
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(app, client, ids, clock)
        _decide(app, client, ids, claim_id, "REJECTED", status="rejected", rejection_reason="no",
                **{f"approve_hours-{d}": h for d, h in zip(days, ("2", "1"))})
        html = _page(client, ids, claim_id)
        assert _shown(html) == []
        assert 'data-out="payout"' not in html


def _claim_reads(client, method, path, **kwargs):
    """The response, and every statement that read ``insurance_claims`` while producing it."""
    seen = []

    def record(conn, cursor, statement, *_):
        if "FROM insurance_claims" in statement:
            seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        response = client.open(path, method=method, **kwargs)
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    return response, seen


def test_INV_ARC_004__claim_page_refuses_another_class_before_reading_the_claim(app, client):
    ids = _ids(app, client, "chemistry_p1")
    entitlement = _buy(app, ids, _policy(ids, PURCHASE_COVER))
    claim_id = _submit(app, ids, entitlement, {"transaction_id": _post(ids, "-20.00", "purchase")})
    path = f"/admin/insurance/claim/{claim_id}"

    # The same teacher's other class, then another teacher's class (SPEC-TEST-001 §VIII).
    for key in ("ap_csp_p3", "biology_block_a"):
        login_teacher(client, provision_classroom(key))
        for method, kwargs in (("GET", {}), ("POST", {"data": {"status": "approved"}})):
            response, reads = _claim_reads(client, method, path, **kwargs)
            assert response.status_code == 404
            assert reads and all("insurance_claims.class_id = " in sql for sql in reads)

    db.session.expire_all()
    assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "SUBMITTED"
    assert _credits(app, ids) == []
    _teacher(client, ids)
    assert client.get(path).status_code == 200


def test_FEAT_STOR_003__zero_rate_lost_time_claim_is_not_approved(app, client):
    """An approved productivity claim has exactly one MANUAL_CREDIT (§XVIII); none can be posted for $0."""
    ids = _ids(app, client, "ap_csp_p3")
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(app, client, ids, clock)
        put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0"))

        _teacher(client, ids)
        response = client.post(f"/admin/insurance/claim/{claim_id}", data={
            "status": "approved", **{f"approve_hours-{d}": "1" for d in days},
            f"approve_note-{days[0]}": "half"})
        assert response.status_code == 200
        assert "would pay nothing" in response.get_data(as_text=True)

        db.session.expire_all()
        assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "SUBMITTED"
        assert _credits(app, ids) == []
        rows = insurance_claim_service.list_productivity_dates_for_claim(claim_id, class_id=ids["class_id"])
        assert [(r.teacher_approved_hours, r.recognized_payout) for r in rows] == [(None, None)] * 2
