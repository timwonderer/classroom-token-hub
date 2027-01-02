"""A student can pay an overdue insurance premium — FEAT-STOR-007 §V.

A premium whose automatic payment failed stays outstanding, and the student may
pay it at any later time (FEAT-STOR-007 §V). The route is passphrase-confirmed
(FEAT-IDEN-002 credential boundary) and stays reachable after insurance is
disabled while a premium survives (DOM-OBL-001 §IX.16).

The premium lineage is built on the renewal tests' controlled 2027 clock; the
HTTP requests run on the real clock, which payment does not depend on.
"""

from __future__ import annotations

from datetime import timedelta

from tests.helpers.canonical_classroom import login_student
from tests.helpers.class_domain import disable_class_feature
from tests.test_insurance_coverage_renewal_feat import PREVIEW_2, PURCHASE, _clock, local, world  # noqa: F401


def _overdue(world):
    """Purchase paid; the advance premium for period 2 failed autopay."""
    w = world()
    w.fund(PURCHASE - timedelta(hours=1))  # exactly the first premium
    w.buy()
    w.renew(PREVIEW_2)
    assert w.premium_state(2).is_outstanding
    return w


def _pay(client, w, passphrase):
    return client.post(
        f"/student/insurance/policy/{w.policy_uuid}/pay-premium",
        data={"passphrase": passphrase},
    )


def test_student_pays_an_overdue_premium_with_their_passphrase(client, world):
    w = _overdue(world)
    w.fund(local(1, 15))
    login_student(client, w.student)

    response = _pay(client, w, w.student.passphrase)

    assert response.status_code == 302
    assert w.premium_state(2).is_satisfied


def test_premium_can_be_paid_on_its_due_date_from_the_insurance_pages(client, world):
    w = _overdue(world)
    w.fund(local(1, 15))
    with _clock(local(1, 17, 18)):
        login_student(client, w.student)
        listing = client.get("/student/insurance").get_data(as_text=True)
        policy = client.get(f"/student/insurance/policy/{w.policy_uuid}").get_data(as_text=True)
        assert "Due, pay soon" in listing and "Past due" not in listing
        assert "Pay premium ($10.00)" in listing and "Pay premium ($10.00)" in policy

        _pay(client, w, w.student.passphrase)
        paid = client.get("/student/insurance").get_data(as_text=True)

    assert w.premium_state(2).is_satisfied
    assert "Due, pay soon" not in paid and "Pay premium" not in paid


def test_premium_payment_refuses_a_wrong_passphrase(client, world):
    w = _overdue(world)
    w.fund(local(1, 15))
    login_student(client, w.student)

    _pay(client, w, "not-the-passphrase")

    assert w.premium_state(2).is_outstanding


def test_overdue_premium_stays_payable_after_insurance_is_disabled(client, world):
    w = _overdue(world)
    w.fund(local(1, 15))
    disable_class_feature(class_id=w.class_id, feature="insurance")
    login_student(client, w.student)

    response = _pay(client, w, w.student.passphrase)

    assert response.status_code == 302
    assert w.premium_state(2).is_satisfied


def test_insurance_page_flags_an_overdue_premium_until_it_is_paid(client, world):
    """The coverage card shows the overdue premium, not "Active", while coverage is paused.

    Built in the past relative to the real clock, which the page reads: bought
    10 days ago (weekly, 3-day preview), period 2 billed 5 days ago with
    autopay failing, and period 2 began before today.
    """
    from app.utils.canonical_temporal_resolver import utc_now

    now = utc_now()
    w = world()
    w.fund(now - timedelta(days=10, hours=1))  # exactly the first premium
    w.buy(at=now - timedelta(days=10))
    w.renew(now - timedelta(days=5))
    assert w.premium_state(2).is_outstanding
    login_student(client, w.student)

    overdue_page = client.get("/student/insurance").get_data(as_text=True)
    assert "Past due, pay now" in overdue_page

    w.fund(now - timedelta(minutes=1))
    _pay(client, w, w.student.passphrase)
    paid_page = client.get("/student/insurance").get_data(as_text=True)
    assert "Past due, pay now" not in paid_page


def test_insurance_page_stays_reachable_but_sells_nothing_while_a_premium_survives(client, world):
    w = _overdue(world)
    disable_class_feature(class_id=w.class_id, feature="insurance")
    login_student(client, w.student)

    page = client.get("/student/insurance")

    assert page.status_code == 200
    html = page.get_data(as_text=True)
    assert "closed to new purchases" in html
    assert 'id="buy-tab"' not in html, "no Buy coverage tab while insurance is off"


def test_cancelled_coverage_shows_its_end_date_not_a_cancel_button(client, world):
    """Live-test finding 66: after cancelling, the card still offered "Cancel
    coverage". A coverage that will not renew now shows its last covered day."""
    from tests.test_insurance_coverage_renewal_feat import _cancel

    w = world()
    w.fund(PURCHASE - timedelta(hours=1))
    w.buy()
    _cancel(w, local(1, 12))  # inside period 1: coverage ends at Jan 17, 2027
    login_student(client, w.student)

    html = client.get("/student/insurance").get_data(as_text=True)

    assert "You cancelled this coverage" in html
    assert "January 16, 2027" in html
    assert "Cancel coverage</button>" not in html
