"""A decided insurance claim shows the recorded decision, not a fresh estimate.

DOM-STORE-001 §VII.C (the decision is ``result_amount``; APPROVED/REJECTED are
terminal and immutable) and INV-CORE-000 §III.3 (later configuration or activity
does not restate a past outcome). Expected figures come from the ledger credit.
"""
from __future__ import annotations

import re
from decimal import Decimal
from uuid import uuid4

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.class_configuration import configure_insurance_definition
from app.feats.insurance_claim_feat import submit_insurance_claim
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.models import EntitlementEvent, InsuranceClaim, Transaction
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom
from tests.helpers.class_domain import enable_class_feature, put_payroll_setting_in_force
from tests.test_admin_insurance_claim_review_route import (
    _fund, _login_by_ids, _make_claimable_txn, _make_policy,
)
from tests.test_insurance_claim_feat import _make_economic_engine_ready


def _ids(app, key):
    with app.app_context():
        c = provision_classroom(key)
        s = c.students[0]
        enable_class_feature(class_id=c.class_id, feature="insurance")
        return dict(class_id=c.class_id, t_user=c.teacher_user.id, t_seat=c.teacher_seat.id,
                    s_user=s.user.id, s_seat=s.seat.id)


def _ctx(ids, role):
    p = "t" if role == "teacher" else "s"
    return CanonicalContext(user_id=ids[p + "_user"], class_id=ids["class_id"],
                            seat_id=ids[p + "_seat"], actor_role=role)


def _buy(app, ids, policy_uuid):
    with app.app_context():
        _fund(seat_id=ids["s_seat"], class_id=ids["class_id"], amount="500.00")
        execute_purchase_insurance(canonical_context=_ctx(ids, "student"), policy_uuid=policy_uuid,
                                   idempotency_key=f"ins:{uuid4().hex}")
        db.session.commit()
        return EntitlementEvent.query.filter_by(
            class_id=ids["class_id"], target_seat_id=ids["s_seat"],
            entitlement_type="INSURANCE", event_type="GRANTED").one().entitlement_id


def _submit(app, ids, entitlement_id, subject):
    with app.app_context():
        result = submit_insurance_claim(canonical_context=_ctx(ids, "student"),
                                        entitlement_id=entitlement_id, claim_subject=subject)
        assert result.success, (result.error_code, result.error_message)
        db.session.commit()
        return result.claim_id


def _teacher(client, ids):
    _login_by_ids(client, user_id=ids["t_user"], class_id=ids["class_id"],
                  seat_id=ids["t_seat"], role="teacher")


def _decide(app, client, ids, claim_id, expected, **data):
    _teacher(client, ids)
    assert client.post(f"/admin/insurance/claim/{claim_id}", data=data).status_code == 302
    with app.app_context():
        assert db.session.get(InsuranceClaim, claim_id).status == expected


def _page(client, ids, claim_id):
    _teacher(client, ids)
    response = client.get(f"/admin/insurance/claim/{claim_id}")
    assert response.status_code == 200
    return response.get_data(as_text=True)


def _credits(app, ids):
    with app.app_context():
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
    assert "of benefits remaining" not in html


def test_DOM_STORE_001__decided_purchase_claim_shows_the_recorded_payout(app, client):
    ids = _ids(app, "chemistry_p1")
    with app.app_context():
        policy = _make_policy(class_id=ids["class_id"], teacher_user_id=ids["t_user"],
                              teacher_seat_id=ids["t_seat"])
    entitlement = _buy(app, ids, policy)
    claims = []
    for _ in range(3):
        with app.app_context():
            txn = _make_claimable_txn(seat_id=ids["s_seat"], class_id=ids["class_id"])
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
    assert "of benefits remaining" not in html


def _lost_time_claim(app, client, ids, clock):
    with app.app_context():
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"eng:{uuid4().hex}"):
            _make_economic_engine_ready(ids["class_id"])
        db.session.commit()
        put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0.25"))
        policy = configure_insurance_definition(
            class_id=ids["class_id"], canonical_context=_ctx(ids, "teacher"),
            correlation_id=f"c{uuid4().hex}", idempotency_key=f"p{uuid4().hex}",
            submission=dict(insurance_type="PRODUCTIVITY", premium="100.00", charge_frequency="WEEKLY",
                            bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                            reimbursement_percentage="100", payout_multiple="1",
                            claimable_dates_per_week_equivalent="5", title="Lost Time")).policy_uuid
        db.session.commit()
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
    ids = _ids(app, "ap_csp_p3")
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(app, client, ids, clock)

        # Control: undecided claims still get the live estimate (3 h x $15).
        assert _shown(_page(client, ids, claim_id)) == [Decimal("45.00")]

        _decide(app, client, ids, claim_id, "APPROVED", status="approved",
                **{f"approve_hours-{days[0]}": "1", f"approve_note-{days[0]}": "half",
                   f"approve_hours-{days[1]}": "1"})
        [paid] = _credits(app, ids)
        _assert_recorded(_page(client, ids, claim_id), paid)

        with app.app_context():
            put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0.50"))
        _assert_recorded(_page(client, ids, claim_id), paid)


def test_DOM_STORE_001__rejected_lost_time_claim_shows_no_payout(app, client):
    ids = _ids(app, "ap_csp_p3")
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(app, client, ids, clock)
        _decide(app, client, ids, claim_id, "REJECTED", status="rejected", rejection_reason="no",
                **{f"approve_hours-{d}": h for d, h in zip(days, ("2", "1"))})
        html = _page(client, ids, claim_id)
        assert _shown(html) == []
        assert 'data-out="payout"' not in html
