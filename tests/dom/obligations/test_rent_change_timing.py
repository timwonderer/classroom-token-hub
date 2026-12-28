"""When a teacher's change to active rent takes effect (DOM-CLASS-003 §VII).

The owner's dated example: monthly rent due the 20th, $50 saved as $80. The
teacher chooses the next charge date or the one after; a charge whose issue
point has passed is never reached, whether or not a run has created it yet.
Bill preview is always on (DOM-POL-001A §V.E).
"""

from __future__ import annotations

import re
from datetime import datetime, timezone
from decimal import Decimal

import pytest

from app.feats.base import FEATContext
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.models import BillCycle, ObligationAssessment, RentSettings
from app.services import obligations_service
from app.services.admin_settings_service import supersede_rent_settings
from app.services.class_configuration_query_service import (
    get_latest_rent_settings, get_rent_settings,
)
from app.services.policy_reference_service import (
    default_rent_preview_days, rent_minimum_period_days,
)
from app.utils.economy_rebalance import get_pending_rebalance_effective_at
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.class_domain import (
    customize_rent_settings, enable_class_feature, record_preview_off_rent,
)
from tests.helpers.classroom_initializer import initialize


def _at(month, day, hour=12):
    return datetime(2027, month, day, hour, tzinfo=timezone.utc)


def _room(app, key="chemistry_p1", *, legacy=False):
    """$50 monthly, due the 20th from Feb 20, 3 days grace; preview 14, or off."""
    room = initialize(key, app)
    with temporal.pinned_clock(_at(1, 2)):
        enable_class_feature(class_id=room.class_id, feature="rent")
        customize_rent_settings(
            room.class_id, frequency_type="monthly", due_day_of_month=20,
            first_rent_due_date=_at(2, 20, 20), grace_period_days=3,
            bill_preview_enabled=True, bill_preview_days=14,
            rent_amount=Decimal("50.00"), late_penalty_amount=Decimal("0.00"),
        )
        if legacy:
            record_preview_off_rent(room.class_id, at=_at(1, 3))
    return room


def _run(room, at):
    with temporal.pinned_clock(at):
        return execute_reconcile_rent(room.class_id, reference_time_utc=at)


def _bills(room):
    """{due month: amount} billed to the first seat."""
    rows = ObligationAssessment.query.filter_by(
        class_id=room.class_id, seat_id=room.students[0].seat.id,
        obligation_type="RENT", event_type="ASSESSMENT",
    ).all()
    out = {}
    for row in rows:
        cycle = BillCycle.query.filter_by(id=row.bill_cycle_id, class_id=room.class_id).one()
        month = temporal.class_date_of(cycle.cycle_boundary_at, room.class_id).month
        out[month] = int(obligations_service.get_obligation_state(row.correlation_id).assessed_amount)
    return out


def _form(client, at, room, **overrides):
    """GET the page at ``at`` and return (html, the form as it would post)."""
    with temporal.pinned_clock(at):
        login_teacher(client, room)
        response = client.get("/admin/rent-settings")
        assert response.status_code == 200
        html = response.data.decode()
    row = get_latest_rent_settings(room.class_id)
    due = temporal.class_date_of(row.first_rent_due_date, room.class_id)
    data = {
        "rent_amount": str(row.rent_amount),
        "frequency_type": row.frequency_type,
        "due_day_of_month": str(row.due_day_of_month),
        "first_rent_due_date": due.isoformat(),
        "grace_period_days": str(row.grace_period_days),
        "late_penalty_amount": str(row.late_penalty_amount),
        "late_penalty_type": row.late_penalty_type,
        "bill_preview_days": re.search(r'name="bill_preview_days"[^>]*?value="(\d+)"', html, re.S).group(1),
    }
    data.update(overrides)
    return html, data


def _dates(html):
    return dict(re.findall(r'data-rent-timing="(\w+)" data-rent-date="([\d-]+)"', html))


def _post(client, at, room, data):
    with temporal.pinned_clock(at):
        login_teacher(client, room)
        return client.post("/admin/rent-settings", data=data)


def _save(client, at, room, timing=None, **overrides):
    html, data = _form(client, at, room, **overrides)
    if timing:
        data.update(change_timing=timing, change_date=_dates(html)[timing])
    assert _post(client, at, room, data).status_code == 302
    return html


def _rows(room):
    return RentSettings.query.filter_by(class_id=room.class_id).count()


# (legacy, day saved, days away, first, following, timing, {month: amount})
_CASES = [
    (False, _at(4, 15), 35, "05-20", "06-20", "immediate", {2: 50, 3: 50, 4: 50, 5: 80, 6: 80}),
    (False, _at(4, 15), 35, "05-20", "06-20", "next_boundary", {2: 50, 3: 50, 4: 50, 5: 50, 6: 80}),
    (False, _at(4, 3), 17, "04-20", "05-20", "immediate", {2: 50, 3: 50, 4: 80, 5: 80, 6: 80}),
    (False, _at(4, 3), 17, "04-20", "05-20", "next_boundary", {2: 50, 3: 50, 4: 50, 5: 80, 6: 80}),
    (True, _at(4, 15), 5, "04-20", "05-20", "immediate", {2: 50, 3: 50, 4: 80, 5: 80, 6: 80}),
    (True, _at(4, 15), 5, "04-20", "05-20", "next_boundary", {2: 50, 3: 50, 4: 50, 5: 80, 6: 80}),
]


@pytest.mark.parametrize("late", [False, True], ids=["on_time", "late_issue"])
@pytest.mark.parametrize("legacy,saved,days,first,following,timing,expected", _CASES)
def test_DOM_CLASS_003__teacher_chooses_which_charge_takes_the_new_rent(
    app, client, late, legacy, saved, days, first, following, timing, expected,
):
    room = _room(app, legacy=legacy)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        before = [_at(3, 7), _at(4, 7)] if not legacy else [_at(3, 21)]
        if not late:
            for at in before:
                if at < saved:
                    _run(room, at)

        html = _save(client, saved, room, timing, rent_amount="80.00")

        month = {"04": "April", "05": "May", "06": "June"}
        first_text = f"{month[first[:2]]} {first[3:]}, 2027"
        following_text = f"{month[following[:2]]} {following[3:]}, 2027"
        assert (f"You are changing the terms of your rent. The next charge date is {first_text}, "
                f"which is {days} days away. When would you like this to take effect?") in html
        assert f"Apply on {first_text}</button>" in html
        assert f"Apply on {following_text}</button>" in html

        if not late:
            for at in (_at(4, 7), _at(4, 20), _at(5, 7)):
                if at > saved:
                    _run(room, at)
        _run(room, _at(6, 21))
        assert _bills(room) == expected


@pytest.mark.parametrize("tamper", [
    {}, {"change_timing": "immediate"},
    {"change_timing": "immediate", "change_date": "2027-04-20"},  # passed since the page loaded
    {"change_timing": "whenever", "change_date": "2027-05-20"},
])
def test_DOM_CLASS_003__a_term_change_without_a_valid_choice_writes_nothing(app, client, tamper):
    room = _room(app)
    with app.app_context():
        _run(room, _at(4, 7))
        _, data = _form(client, _at(4, 15), room, rent_amount="80.00")
        before = _rows(room)
        response = _post(client, _at(4, 15), room, {**data, **tamper})
        assert response.status_code == 302
        assert _rows(room) == before
        with client.session_transaction() as session:
            assert "Rent settings were not saved" in str(session["_flashes"])


def test_DOM_CLASS_003__no_choice_is_needed_before_rent_is_active(app, client):
    room = _room(app)
    with app.app_context():
        html = _save(client, _at(1, 5), room, rent_amount="80.00")
        assert "rentChangeModal" not in html
        with temporal.pinned_clock(_at(1, 6)):
            assert get_rent_settings(room.class_id).rent_amount == Decimal("80.00")


def test_DOM_CLASS_003__toggles_apply_at_once_without_a_choice(app, client):
    room = _room(app)
    with app.app_context():
        _run(room, _at(4, 7))
        _save(client, _at(4, 15), room, prevent_purchase_when_late="on")
        with temporal.pinned_clock(_at(4, 15, 13)):
            assert get_rent_settings(room.class_id).prevent_purchase_when_late is True


def test_DOM_CLASS_003__a_pending_row_is_not_current_and_later_saves_keep_it(app, client):
    room = _room(app)
    with app.app_context():
        _run(room, _at(4, 7))
        _save(client, _at(4, 15), room, "immediate", rent_amount="80.00")

        with temporal.pinned_clock(_at(4, 16)):
            assert get_rent_settings(room.class_id).rent_amount == Decimal("50.00")
            assert get_latest_rent_settings(room.class_id).rent_amount == Decimal("80.00")
            pending_at = get_pending_rebalance_effective_at(room.class_id)
            assert temporal.class_date_of(pending_at, room.class_id).isoformat() == "2027-05-20"
            # What the store's rent link does: an unrelated, partial save.
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"link:{room.class_id}"):
                supersede_rent_settings(class_id=room.class_id, updates={"prevent_purchase_when_late": True})
            current = get_rent_settings(room.class_id)
            assert (current.rent_amount, current.prevent_purchase_when_late) == (Decimal("50.00"), True)

        later = get_rent_settings(room.class_id, as_of=_at(5, 21))
        assert (later.rent_amount, later.prevent_purchase_when_late) == (Decimal("80.00"), True)


def test_SPEC_ECON_002__student_rent_page_shows_the_pending_rent(app, client):
    room = _room(app)
    other = _room(app, "ap_csp_p3")
    with app.app_context():
        _run(room, _at(4, 7))
        _run(other, _at(4, 7))
        _save(client, _at(4, 15), room, "next_boundary", rent_amount="80.00")

        with temporal.pinned_clock(_at(4, 16)):
            login_student(client, room.students[0])
            page = client.get("/student/rent").data.decode()
            assert "Rent is changing" in page
            assert "Current rent: <strong>$50.00</strong>" in page
            assert "From June 20, 2027: <strong>$80.00 per month</strong>" in page

            login_student(client, other.students[0])
            assert "Rent is changing" not in client.get("/student/rent").data.decode()
        assert get_latest_rent_settings(other.class_id).rent_amount == Decimal("50.00")


@pytest.mark.parametrize("frequency,value,unit,minimum,default", [
    ("monthly", None, None, 28, 14), ("weekly", None, None, 7, 3),
    ("custom", 2, "weeks", 14, 7), ("custom", 10, "days", 10, 5),
    ("custom", 2, "months", 56, 28), ("custom", 2, "days", 2, 1), ("daily", None, None, 1, 0),
])
def test_DOM_POL_001A__rent_preview_default_is_half_the_shortest_period(
    frequency, value, unit, minimum, default,
):
    assert rent_minimum_period_days(frequency, value, unit) == minimum
    assert default_rent_preview_days(minimum) == default


@pytest.mark.parametrize("frequency,days,saved", [
    ("monthly", "0", False), ("monthly", "28", False), ("monthly", "-1", False),
    ("monthly", "27", True), ("monthly", "1", True), ("weekly", "7", False), ("weekly", "6", True),
])
def test_DOM_POL_001A__rent_preview_is_required_to_fit_inside_the_period(
    app, client, frequency, days, saved,
):
    room = _room(app)
    with app.app_context():
        before = _rows(room)
        _, data = _form(client, _at(1, 5), room, frequency_type=frequency, bill_preview_days=days)
        _post(client, _at(1, 5), room, data)
        assert (_rows(room) > before) is saved


# A blank preview takes the default, so only the cadence rule can refuse these.
@pytest.mark.parametrize("frequency,value,unit,saved", [
    ("daily", "1", "days", False), ("custom", "1", "days", False), ("custom", "2", "days", True),
])
def test_DOM_POL_001A__a_one_day_rent_cadence_is_refused(app, client, frequency, value, unit, saved):
    room = _room(app)
    with app.app_context():
        before = _rows(room)
        _, data = _form(client, _at(1, 5), room, frequency_type=frequency,
                        custom_frequency_value=value, custom_frequency_unit=unit, bill_preview_days="")
        _post(client, _at(1, 5), room, data)
        assert (_rows(room) > before) is saved


def test_DOM_POL_001A__preview_off_is_read_as_zero_until_replaced(app):
    room = _room(app, legacy=True)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        _run(room, _at(3, 19))
        assert set(_bills(room)) == {2}
        # Any new row carries preview on; the unused days of an off row are not kept.
        with temporal.pinned_clock(_at(3, 19)):
            row = customize_rent_settings(room.class_id, bill_preview_enabled=False)
        assert (row.bill_preview_enabled, row.bill_preview_days) == (True, 14)


def test_DOM_CLASS_003__preview_off_teacher_is_sent_to_update_that_class_once(app, client):
    room = _room(app, legacy=True)
    other = _room(app, "ap_csp_p3")
    with app.app_context():
        at = _at(1, 5)
        before = _rows(room), _rows(other)
        with temporal.pinned_clock(at):
            login_teacher(client, room)
            response = client.get("/admin/students")
            assert response.status_code == 302
            assert response.headers["Location"].endswith("/admin/rent-settings")
            assert "Update your rent settings" in client.get("/admin/rent-settings").data.decode()
            assert (_rows(room), _rows(other)) == before  # GET writes nothing

            # Credential maintenance, class switching and the other class stay open.
            assert client.get("/admin/passkey/settings").status_code == 200
            login_teacher(client, other)
            assert client.get("/admin/students").status_code == 200
            login_teacher(client, room)
            switched = client.post("/admin/current-class", json={"class_id": other.class_id})
            assert switched.status_code == 200
            login_teacher(client, room)
            assert client.post("/admin/logout").headers["Location"].endswith("/admin/login")

        _save(client, at, room)
        with temporal.pinned_clock(at):
            assert get_latest_rent_settings(room.class_id).bill_preview_days == 14
            login_teacher(client, room)
            assert client.get("/admin/students").status_code == 200
        assert _rows(other) == before[1]


def test_DOM_CLASS_003__legacy_update_of_active_rent_asks_when(app, client):
    """Preview is a term, so saving it unchanged-looking still needs the choice."""
    room = _room(app, legacy=True)
    with app.app_context():
        _run(room, _at(2, 20, 21))
        html, data = _form(client, _at(3, 1), room)
        before = _rows(room)
        _post(client, _at(3, 1), room, data)
        assert _rows(room) == before
        data.update(change_timing="immediate", change_date=_dates(html)["immediate"])
        _post(client, _at(3, 1), room, data)
        assert get_latest_rent_settings(room.class_id).bill_preview_enabled is True
        # Saved, though not yet in force: the page is not demanded again.
        with temporal.pinned_clock(_at(3, 1)):
            assert client.get("/admin/students").status_code == 200
