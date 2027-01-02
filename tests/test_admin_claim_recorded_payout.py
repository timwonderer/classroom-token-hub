"""A decided insurance claim shows the recorded decision, not a fresh estimate.

DOM-STORE-001 §VII.C (the decision is ``result_amount``; APPROVED/REJECTED are
terminal and immutable) and INV-CORE-000 §III.3 (later configuration or activity
does not restate a past outcome). Expected figures come from the ledger credit.
"""
from __future__ import annotations

import re
from decimal import Decimal

import pytest
from sqlalchemy import event

from app.extensions import db
from app.feats.insurance_claim_feat import productivity_hourly_rate
from app.models import ClassFeature, Transaction
from app.services import insurance_claim_service
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.class_domain import (
    manual_payroll, put_payroll_setting_in_force, update_expected_weekly_hours, update_payroll_settings,
)
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.class_request import class_request
from tests.helpers.insurance_domain import buy_policy, file_claim, publish_policy
from tests.helpers.store_products import publish_and_buy

FUNDING = "test funding"

PURCHASE_COVER = dict(insurance_type="TRANSACTION", premium="10.00", charge_frequency="WEEKLY",
                      bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                      reimbursement_percentage="80", payout_multiple="3",
                      claims_per_week_equivalent="5", claim_window_days="7", title="Basic Cover")
LOST_TIME = dict(insurance_type="PRODUCTIVITY", premium="100.00", charge_frequency="WEEKLY",
                 bill_preview_days=3, nonpayment_mode="ACCUMULATE",
                 reimbursement_percentage="100", payout_multiple="1",
                 claimable_dates_per_week_equivalent="5", title="Lost Time")


def _ids(app, client, key, **kwargs):
    """A classroom from the initializer (SPEC-TEST-001), signed in as its teacher."""
    c = initialize_as_teacher(key, client, app, **kwargs)
    s = c.students[0]
    return dict(classroom=c, class_id=c.class_id, student=s, s_seat=s.seat_id,
                browser=app.test_client())


def _policy(client, ids, submission):
    _teacher(client, ids)
    ids["policy"] = publish_policy(client, ids["class_id"], submission)
    return ids["policy"]


def _buy(client, ids, policy_uuid):
    """The teacher pays the student, who then buys the policy."""
    _teacher(client, ids)
    assert manual_payroll(class_request(client, ids["class_id"]), student_ids=[ids["student"].seat.public_id],
                          description=FUNDING, amount="500.00").status_code == 302
    login_student(ids["browser"], ids["student"])
    return buy_policy(ids["browser"], ids["student"], policy_uuid)


def _loss(client, ids, name):
    """A 20.00 store purchase: the loss a purchase claim is filed against."""
    _teacher(client, ids)
    return publish_and_buy(client, ids["browser"], ids["student"],
                           name=name, price="20.00").transaction_id


def _submit(ids, entitlement_id, data):
    return file_claim(ids["browser"], ids["class_id"], ids["policy"], entitlement_id, data)


def _teacher(client, ids):
    login_teacher(client, ids["classroom"])


def _decide(app, client, ids, claim_id, expected, **data):
    _teacher(client, ids)
    assert class_request(client, ids["class_id"]).post(f"/admin/insurance/claim/{claim_id}", data=data).status_code == 302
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
        ~Transaction.description.contains(FUNDING),  # the teacher's payment that funded the premium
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


@pytest.mark.preset_classroom
def test_DOM_STORE_001__decided_purchase_claim_shows_the_recorded_payout(app, client):
    ids = _ids(app, client, "chemistry_p1")
    entitlement = _buy(client, ids, _policy(client, ids, PURCHASE_COVER))
    claims = []
    for n in range(3):
        txn = _loss(client, ids, f"Lost item {n}")
        claims.append(_submit(ids, entitlement, {"transaction_id": txn}))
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


def _set_pay_rate(client, ids, per_minute):
    """The teacher saves a pay rate; after the first save it waits for the next payday."""
    _teacher(client, ids)
    first_payday = temporal.class_date_of(
        temporal.calendar_days_later(temporal.now(), 14, class_id=ids["class_id"]), ids["class_id"])
    assert update_payroll_settings(
        class_request(client, ids["class_id"]), settings_mode="advanced", adv_pay_amount=per_minute, adv_time_unit="minutes",
        adv_pay_schedule="biweekly", adv_first_pay_date=first_payday.isoformat()).status_code == 302


def _lost_time_ids(app, client):
    """A class paying 0.25 a minute with insurance on, set up on the teacher's pages."""
    ids = _ids(app, client, "ap_csp_p3", with_payroll_settings=False)
    # Lost-time cover needs a READY economy: a pay rate and expected weekly hours.
    _set_pay_rate(client, ids, "0.25")
    assert update_expected_weekly_hours(class_request(client, ids["class_id"]), "40").status_code in (200, 302)
    for feature in {"payroll", "store", "insurance"} - ClassFeature.enabled_names_for_class(ids["class_id"]):
        response = class_request(client, ids["class_id"]).post("/admin/feature-settings/update", json={"feature": feature, "enabled": True})
        assert response.status_code == 200, response.get_data(as_text=True)
    return ids


def _lost_time_claim(client, ids, clock):
    policy = _policy(client, ids, LOST_TIME)
    entitlement = _buy(client, ids, policy)
    start = clock.now
    clock.now = temporal.calendar_days_later(start, 3, class_id=ids["class_id"])
    days = [temporal.class_date_of(temporal.calendar_days_later(start, n, class_id=ids["class_id"]),
                                   ids["class_id"]).isoformat() for n in (1, 2)]
    login_student(ids["browser"], ids["student"])
    claim_id = _submit(ids, entitlement, {
        "claim_date": days, "claim_hours": ["2", "1"], "claim_explanation": ["sick", "sick"]})
    return claim_id, days


def test_INV_CORE_000__approved_lost_time_claim_keeps_its_payout_after_a_pay_change(app, client):
    ids = _lost_time_ids(app, client)
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(client, ids, clock)

        # Control: undecided claims still get the live estimate (3 h x $15).
        assert _shown(_page(client, ids, claim_id)) == [Decimal("45.00")]

        _decide(app, client, ids, claim_id, "APPROVED", status="approved",
                **{f"approve_hours-{days[0]}": "1", f"approve_note-{days[0]}": "half",
                   f"approve_hours-{days[1]}": "1"})
        [paid] = _credits(app, ids)
        _assert_recorded(_page(client, ids, claim_id), paid)

        _set_pay_rate(client, ids, "0.50")
        clock.now = temporal.calendar_days_later(clock.now, 15, class_id=ids["class_id"])
        assert productivity_hourly_rate(ids["class_id"]) == Decimal("30.00")  # the raise is in force
        _assert_recorded(_page(client, ids, claim_id), paid)


def test_DOM_STORE_001__rejected_lost_time_claim_shows_no_payout(app, client):
    ids = _lost_time_ids(app, client)
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(client, ids, clock)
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


@pytest.mark.preset_classroom
def test_INV_ARC_004__claim_page_refuses_another_class_before_reading_the_claim(app, client):
    ids = _ids(app, client, "chemistry_p1")
    entitlement = _buy(client, ids, _policy(client, ids, PURCHASE_COVER))
    claim_id = _submit(ids, entitlement, {"transaction_id": _loss(client, ids, "Lost item")})
    path = f"/admin/insurance/claim/{claim_id}"

    # The same teacher's other class, then another teacher's class (SPEC-TEST-001 §VIII).
    for key in ("ap_csp_p3", "biology_block_a"):
        other = provision_classroom(key)
        login_teacher(client, other)
        for method, kwargs in (("GET", {}), ("POST", {"data": {"status": "approved"}})):
            response, reads = _claim_reads(class_request(client, other.class_id), method, path, **kwargs)
            assert response.status_code == 404
            assert reads and all("insurance_claims.class_id = " in sql for sql in reads)

    db.session.expire_all()
    assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "SUBMITTED"
    assert _credits(app, ids) == []
    _teacher(client, ids)
    assert client.get(path).status_code == 200


def test_FEAT_STOR_003__zero_rate_lost_time_claim_is_not_approved(app, client):
    """An approved productivity claim has exactly one MANUAL_CREDIT (§XVIII); none can be posted for $0."""
    ids = _lost_time_ids(app, client)
    with temporal.movable_clock(temporal.now()) as clock:
        claim_id, days = _lost_time_claim(client, ids, clock)
        put_payroll_setting_in_force(ids["class_id"], pay_rate=Decimal("0"))

        _teacher(client, ids)
        response = class_request(client, ids["class_id"]).post(f"/admin/insurance/claim/{claim_id}", data={
            "status": "approved", **{f"approve_hours-{d}": "1" for d in days},
            f"approve_note-{days[0]}": "half"})
        assert response.status_code == 200
        assert "would pay nothing" in response.get_data(as_text=True)

        db.session.expire_all()
        assert insurance_claim_service.get_claim(claim_id, class_id=ids["class_id"]).status == "SUBMITTED"
        assert _credits(app, ids) == []
        rows = insurance_claim_service.list_productivity_dates_for_claim(claim_id, class_id=ids["class_id"])
        assert [(r.teacher_approved_hours, r.recognized_payout) for r in rows] == [(None, None)] * 2
