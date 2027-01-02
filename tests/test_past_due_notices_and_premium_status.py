"""The student dashboard's past-due notices, and how an unpaid premium is shown.

Past due is DOM-OBL-001 §VIII's rule for every obligation: after the class-local
due date has ended and while unsatisfied. Premium cards and pages show the same
states as the rent bill (due soon, past due, paid), with the pay action whenever
an assessed premium is unpaid, before or after it is due.
"""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from decimal import Decimal

import pytest

from app.feats.base import FEATContext
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_bill_payment
from app.feats.satisfy_obligation_feat import execute_satisfy_obligation_waiver
from app.extensions import db
from app.models import ObligationAssessment
from app.services.admin_settings_service import create_rent_settings
from app.services.ledger_balance_query_service import get_available_balance
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.class_domain import (
    customize_rent_settings,
    disable_class_feature,
    enable_class_feature,
)
from tests.helpers.classroom_initializer import initialize
from tests.test_insurance_coverage_renewal_feat import PREVIEW_2, PURCHASE, world  # noqa: F401
from tests.test_student_detail_rent import _detail_html

RENT_NOTICE = "Rent is past due"
PREMIUM_NOTICE = "Insurance premium is past due"


def _at(class_id, month, day, hour=0, year=2027):
    return temporal.class_wall_time(class_id, date(year, month, day), hour)


def _page(client, student, at, path="/student/dashboard"):
    with temporal.pinned_clock(at):
        login_student(client, student)
        response = client.get(path)
        assert response.status_code == 200
        return response.get_data(as_text=True)


def _unpaid_premium(world, **policy):
    """Period 1 paid at purchase; period 2 (due Jan 17 2027) failed autopay."""
    w = world(**policy)
    w.fund(PURCHASE - timedelta(hours=1))
    w.buy()
    w.renew(PREVIEW_2)
    assert w.premium_state(2).is_outstanding
    return w


def _balance(w):
    return get_available_balance(w.seat_id, w.class_id, "checking")


def _add_rent(class_id, late_penalty="0.00", blocks_store=True):
    """A $50.00 rent bill due Jan 1 2027, three days' grace."""
    first_due = _at(class_id, 1, 1, 4)
    # Set up before every instant the tests read at, whatever today's date is.
    with temporal.pinned_clock(_at(class_id, 1, 1)):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"rent-settings:{class_id}"):
            create_rent_settings(class_id=class_id)
        db.session.commit()
        enable_class_feature(class_id=class_id, feature="rent")
        customize_rent_settings(
            class_id, frequency_type="monthly", due_day_of_month=1,
            first_rent_due_date=first_due, grace_period_days=3, rent_amount=50,
            late_penalty_amount=late_penalty, prevent_purchase_when_late=blocks_store,
        )
    execute_reconcile_rent(class_id, reference_time_utc=first_due)
    db.session.commit()


def _rent_bill(class_id, seat_id):
    return ObligationAssessment.query.filter_by(
        class_id=class_id, seat_id=seat_id, obligation_type="RENT", event_type="ASSESSMENT",
    ).one().correlation_id


def test_DOM_OBL_001__rent_notice_starts_when_the_due_date_ends_and_stops_when_paid(client, world):
    w = world()
    _add_rent(w.class_id)
    day_end = _at(w.class_id, 1, 2)

    assert RENT_NOTICE not in _page(client, w.student, temporal.shifted(day_end, seconds=-1))
    late = _page(client, w.student, temporal.shifted(day_end, seconds=1))
    assert RENT_NOTICE in late and "$50.00 of rent" in late
    assert "blocks most Store purchases" in late and 'href="/student/rent"' in late

    w.fund(day_end, "100.00")
    with temporal.pinned_clock(temporal.shifted(day_end, seconds=2)):
        assert execute_rent_bill_payment(
            w.class_id, w.seat_id, _rent_bill(w.class_id, w.seat_id),
            idempotency_key=f"notice-pay:{uuid.uuid4().hex}",
        ).fully_paid
        db.session.commit()
    assert RENT_NOTICE not in _page(client, w.student, temporal.shifted(day_end, seconds=3))


def test_waived_rent_has_no_notice(client, world):
    w = world()
    _add_rent(w.class_id)
    later = _at(w.class_id, 1, 2, 12)
    with temporal.pinned_clock(later):
        execute_satisfy_obligation_waiver(
            _rent_bill(w.class_id, w.seat_id), w.class_id, w.seat_id,
            idempotency_key=f"notice-waive:{uuid.uuid4().hex}",
        )
        db.session.commit()

    assert RENT_NOTICE not in _page(client, w.student, later)


@pytest.mark.parametrize("blocks_store", [True, False])
def test_past_due_rent_is_still_shown_after_rent_is_turned_off(client, world, blocks_store):
    w = world()
    _add_rent(w.class_id, blocks_store=blocks_store)
    with temporal.pinned_clock(_at(w.class_id, 1, 1, 12)):
        disable_class_feature(class_id=w.class_id, feature="rent")
    later = _at(w.class_id, 1, 2, 12)

    page = _page(client, w.student, later)
    assert RENT_NOTICE in page
    assert "Although rent is currently off for your class, you still have overdue bills." in page
    assert ("You may be blocked from using the class store until they are paid off." in page) is blocks_store

    w.fund(later, "100.00")
    with temporal.pinned_clock(temporal.shifted(later, seconds=1)):
        assert execute_rent_bill_payment(
            w.class_id, w.seat_id, _rent_bill(w.class_id, w.seat_id),
            idempotency_key=f"notice-off-pay:{uuid.uuid4().hex}",
        ).fully_paid
        db.session.commit()
    assert RENT_NOTICE not in _page(client, w.student, temporal.shifted(later, seconds=2))


def test_rent_notice_claims_no_store_restriction_the_class_has_not_turned_on(client, world):
    w = world()
    _add_rent(w.class_id, blocks_store=False)

    page = _page(client, w.student, _at(w.class_id, 1, 2, 12))

    assert RENT_NOTICE in page
    assert "Store purchases" not in page and "rent perks" not in page


def test_DOM_OBL_001__premium_notice_starts_when_the_due_date_ends_and_stops_when_paid(client, world):
    w = _unpaid_premium(world)
    day_end = _at(w.class_id, 1, 18)

    assert PREMIUM_NOTICE not in _page(client, w.student, temporal.shifted(day_end, seconds=-1))
    late = _page(client, w.student, temporal.shifted(day_end, seconds=1))
    assert PREMIUM_NOTICE in late and "$10.00 for Cover" in late
    assert "coverage is paused and claims are not accepted" in late
    assert f'href="/student/insurance/policy/{w.policy_uuid}"' in late
    assert RENT_NOTICE not in late

    w.fund(day_end)
    w.pay(temporal.shifted(day_end, seconds=2))
    assert PREMIUM_NOTICE not in _page(client, w.student, temporal.shifted(day_end, seconds=3))


def test_rent_and_premium_notices_show_together_with_the_late_fee_in_rent(client, world):
    w = _unpaid_premium(world)
    _add_rent(w.class_id, late_penalty="10.00")
    later = _at(w.class_id, 1, 19, 12)
    execute_reconcile_rent(w.class_id, reference_time_utc=later)
    db.session.commit()

    page = _page(client, w.student, later)

    assert RENT_NOTICE in page and PREMIUM_NOTICE in page
    assert "$60.00 of rent" in page


def test_another_class_never_sees_the_notices(client, app, world):
    w = _unpaid_premium(world)
    _add_rent(w.class_id)
    other = initialize("ap_csp_p3", app)

    page = _page(client, other.students[0], _at(w.class_id, 1, 19, 12))

    assert RENT_NOTICE not in page and PREMIUM_NOTICE not in page


def test_premium_on_ended_coverage_is_still_owed_and_payable(client, world):
    w = _unpaid_premium(world, nonpayment_mode="CANCEL_AFTER_X_DAYS", cancel_after_days=1)
    later = _at(w.class_id, 1, 21, 12)
    w.renew(later)
    assert w.expired_events()

    page = _page(client, w.student, later)
    assert PREMIUM_NOTICE in page and "That coverage has ended" in page
    policy = _page(client, w.student, later, f"/student/insurance/policy/{w.policy_uuid}")
    assert "Pay premium ($10.00)" in policy


def test_premium_pages_show_the_rent_states_and_offer_payment_while_unpaid(client, world):
    w = _unpaid_premium(world)
    policy_path = f"/student/insurance/policy/{w.policy_uuid}"

    def both(at):
        return [_page(client, w.student, at, path) for path in ("/student/insurance", policy_path)]

    for page in both(PREVIEW_2):
        assert "Premium due in 3 days" in page and "Pay premium ($10.00)" in page
    for page in both(_at(w.class_id, 1, 17, 12)):
        assert "Due, pay soon" in page and "Pay premium ($10.00)" in page
    for page in both(_at(w.class_id, 1, 18, 12)):
        assert "Past due, pay now" in page and "Pay premium ($10.00)" in page

    w.fund(_at(w.class_id, 1, 18, 12))
    w.pay(_at(w.class_id, 1, 18, 13))
    listing, policy = both(_at(w.class_id, 1, 18, 14))
    assert "Paid" in listing and "No premium is waiting to be paid." in policy
    assert "Pay premium" not in listing + policy


def test_FEAT_STOR_007__a_premium_paid_early_is_charged_once_and_covers_the_new_period(client, world):
    w = _unpaid_premium(world)
    early = _at(w.class_id, 1, 15, 12)  # due Jan 17
    w.fund(early, "50.00")
    with temporal.pinned_clock(early):
        login_student(client, w.student)
        response = client.post(
            f"/student/insurance/policy/{w.policy_uuid}/pay-premium",
            data={"passphrase": w.student.passphrase},
        )
    assert response.status_code == 302
    assert w.premium_state(2).is_satisfied
    assert _balance(w) == Decimal("40.00")

    for at in (_at(w.class_id, 1, 17), _at(w.class_id, 1, 18, 12)):
        assert not w.renew(at).wrote_anything
        assert _balance(w) == Decimal("40.00")
        assert w.usable(at)
    assert ObligationAssessment.query.filter_by(
        class_id=w.class_id, internal_ref=w.lineage, event_type="PAYMENT",
    ).count() == 2


def test_teacher_sees_the_same_premium_status_as_rent(client, world):
    w = _unpaid_premium(world)

    def insurance_row(at):
        with temporal.pinned_clock(at):
            login_teacher(client, w.classroom)
            html = _detail_html(client, w.classroom.students[0].seat.public_id)
        return html.split("Insurance:</td>")[1].split("</tr>")[0]

    assert ">Due<" in insurance_row(PREVIEW_2)
    assert ">Past due<" in insurance_row(_at(w.class_id, 1, 18, 12))
    w.fund(_at(w.class_id, 1, 18, 12))
    w.pay(_at(w.class_id, 1, 18, 13))
    assert ">Paid<" in insurance_row(_at(w.class_id, 1, 18, 14))
