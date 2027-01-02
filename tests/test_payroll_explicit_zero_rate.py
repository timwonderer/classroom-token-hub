"""An explicit zero pay rate is lawful and shown as zero; a blank amount is not zero.

DOM-PROD-001 §XV.11 (what is shown and what is paid cannot diverge) and the owner
ruling of 2026-12-27: nothing substitutes a positive rate for a stored zero,
CWI guidance is absent rather than invented, and nothing else is locked.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.models import RentSettings
from app.services.payroll.settings import current_payroll_setting, payroll_setting_history
from tests.helpers import temporal
from tests.helpers.banking_domain import update_banking_settings
from tests.helpers.browser import launch_chromium
from tests.helpers.canonical_classroom import login_student
from tests.helpers.class_domain import (
    enable_class_feature,
    put_payroll_setting_in_force,
    update_expected_weekly_hours,
    update_payroll_settings,
    update_rent_settings,
)
from tests.helpers.class_request import class_request
from tests.helpers.classroom_initializer import initialize_as_teacher

try:
    from playwright.sync_api import sync_playwright
except ImportError:  # pragma: no cover - environment-dependent dependency
    sync_playwright = None

WARNING = "Pricing guidance unavailable"
ZERO_MESSAGE = "Recommendations are unavailable while the CWI is zero."


def _flashes(client):
    with client.session_transaction() as sess:
        return sess.pop("_flashes", [])


def _teacher(client, app, *, with_payroll_settings=False):
    """The classroom, and the teacher's client stating it on non-safe requests (DOM-IDEN-006 §X.A)."""
    classroom = initialize_as_teacher(
        "chemistry_p1", client, app, with_payroll_settings=with_payroll_settings
    )
    enable_class_feature(class_id=classroom.class_id, feature="payroll")
    return classroom, class_request(client, classroom.class_id)


def _save_rate(client, classroom, amount, mode="simple"):
    day = temporal.class_date_of(temporal.now(), classroom.class_id).isoformat()
    if mode == "simple":
        data = {"simple_pay_rate": amount, "simple_frequency": "weekly", "simple_first_pay_date": day}
    else:
        data = {"adv_pay_amount": amount, "adv_time_unit": "minutes",
                "adv_pay_schedule": "weekly", "adv_first_pay_date": day}
    return update_payroll_settings(client, settings_mode=mode, **data)


@pytest.mark.parametrize("mode", ["simple", "advanced"])
@pytest.mark.parametrize("amount", ["", "abc", "-5", "NaN", "1e40", "0.001"])
def test_DOM_PROD_001__unreadable_pay_amount_is_refused(client, app, mode, amount):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, amount, mode)
    flashes = _flashes(client)
    assert payroll_setting_history(classroom.class_id) == []
    assert any(c == "error" and "pay" in m.lower() for c, m in flashes), flashes


@pytest.mark.parametrize("amount", ["0", "0.00"])
def test_DOM_PROD_001__typed_zero_is_saved_and_warned(client, app, amount):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, amount)
    assert any(c == "success" for c, _ in _flashes(client))
    assert current_payroll_setting(classroom.class_id).pay_rate == Decimal("0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    page = client.get("/admin/payroll").get_data(as_text=True)
    assert WARNING in page
    assert "Payroll settings can still be saved." in page


def test_scheduled_zero_rate_is_not_called_the_current_rate(client, app):
    """A zero rate that has not taken effect leaves today's guidance alone."""
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "15.00")
    _save_rate(client, classroom, "0")
    assert current_payroll_setting(classroom.class_id).pay_rate == Decimal("0.25")
    page = client.get("/admin/payroll").get_data(as_text=True)
    assert "Your current payroll rate results in a CWI of zero" not in page
    assert "Pricing guidance will become unavailable" in page
    # No expected weekly hours yet, so nothing claims guidance is available today.
    assert "stays available" not in page
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    assert "stays available" in client.get("/admin/payroll").get_data(as_text=True)


def test_zero_rate_without_hours_still_asks_for_hours(client, app):
    """A missing input is not a CWI of zero: the teacher is told what to set."""
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    economy = client.get("/admin/economic-engine").get_data(as_text=True)
    assert "Expected weekly hours not set" in economy
    assert WARNING not in economy
    assert "expected weekly hours" in _validate_rent(client).get_json()["message"].lower()


def test_negative_cwi_is_not_ready():
    from app.services.economic_engine import EconomicBase

    def base(cwi):
        return EconomicBase(class_id="c", economic_version_id=None, economy_policy_mode="balanced",
                            expected_weekly_hours=Decimal("10"), hourly_pay_rate=None, cwi=cwi)

    assert base(Decimal("0")).is_ready
    assert not base(Decimal("-150.00")).is_ready
    assert not base(None).is_ready


def test_control__positive_rate_has_no_warning(client, app):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "15.00")
    assert current_payroll_setting(classroom.class_id).pay_rate == Decimal("0.25")
    assert WARNING not in client.get("/admin/payroll").get_data(as_text=True)


def test_DOM_PROD_001__student_sees_the_stored_zero(client, app):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    student_client = app.test_client()
    login_student(student_client, classroom.students[0])
    page = student_client.get("/student/payroll").get_data(as_text=True)
    assert "$0.00" in page
    assert "$0.25" not in page
    assert "$15.00" not in page


def _validate_rent(client):
    return client.post("/admin/api/economy/validate/rent", json={"value": "50", "frequency_type": "monthly"})


@pytest.mark.parametrize("feature", ["rent", "store", "insurance"])
def test_zero_rate_does_not_lock_cwi_features(client, app, feature):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    response = client.post("/admin/feature-settings/update", json={"feature": feature, "enabled": True})
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["status"] == "success"


def test_zero_rate_gives_no_recommendation_and_no_error(client, app):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    response = _validate_rent(client)
    body = response.get_json()
    assert response.status_code == 200
    assert body["is_valid"] is True
    assert body["warnings"] == []
    assert not body.get("recommendations")
    assert "expected weekly hours" not in body["message"].lower()


@pytest.mark.parametrize("url", ["/admin/economic-engine", "/admin/rent-settings", "/admin/store",
                                 "/admin/banking", "/admin/payroll", "/admin/insurance", "/admin/feature-settings"])
def test_zero_rate_pages_render(client, app, url):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    assert client.get(url).status_code == 200


def test_zero_rate_engine_page_says_guidance_is_unavailable(client, app):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    economy = client.get("/admin/economic-engine").get_data(as_text=True)
    assert WARNING in economy
    assert "Expected weekly hours not set" not in economy


def test_zero_rate_resolvers_offer_no_amounts(client, app):
    from app.services.economic_engine import resolve_insurance, resolve_overdraft_fine, resolve_savings, TRANSACTION

    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    cid = classroom.class_id
    assert resolve_insurance(class_id=cid, product=TRANSACTION, coverage_period="weekly").period_premium is None
    assert resolve_overdraft_fine(class_id=cid).flat_fee_lower is None
    assert resolve_savings(class_id=cid, compound_frequency="never").weekly_savings_target is None


def test_control__positive_rate_still_recommends(client, app):
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, "15.00")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    body = _validate_rent(client).get_json()
    assert body["recommendations"]


def test_control__no_payroll_setting_keeps_cwi_features_locked(client, app):
    _, client = _teacher(client, app)
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    response = client.post("/admin/feature-settings/update", json={"feature": "rent", "enabled": True})
    assert response.status_code == 400


def _save_rent(client, classroom, amount):
    return update_rent_settings(
        client, rent_amount=amount, frequency_type="monthly", due_day_of_month="1",
        grace_period_days="0", late_penalty_amount="0", late_penalty_type="once",
        first_rent_due_date=temporal.class_date_of(temporal.now(), classroom.class_id).isoformat(),
    )


def _rent_amount(class_id):
    from app.services.class_configuration_query_service import get_rent_settings

    return get_rent_settings(class_id).rent_amount


@pytest.mark.parametrize("amount", ["", "abc", "-5"])
def test_DOM_OBL_001__unreadable_rent_amount_is_refused(client, app, amount):
    classroom, client = _teacher(client, app, with_payroll_settings=True)
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    _save_rent(client, classroom, "50")
    _flashes(client)
    _save_rent(client, classroom, amount)
    flashes = _flashes(client)
    assert _rent_amount(classroom.class_id) == Decimal("50.00")
    assert RentSettings.query.filter_by(class_id=classroom.class_id).count() == 1
    assert any(c == "error" and "rent amount" in m.lower() for c, m in flashes), flashes


@pytest.mark.parametrize("amount", ["0", "42.50"])
def test_control__readable_rent_amount_is_saved(client, app, amount):
    classroom, client = _teacher(client, app, with_payroll_settings=True)
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    _save_rent(client, classroom, amount)
    assert _rent_amount(classroom.class_id) == Decimal(amount)


def _rent_page(client):
    response = client.get("/admin/rent-settings")
    assert response.status_code == 200
    return response.get_data(as_text=True)


@pytest.mark.parametrize("rate, warned", [("0.25", True), ("0", False)])
def test_SPEC_ECON_003__saved_rent_is_judged_by_the_cwi_band_only(client, app, rate, warned):
    """The rent page's warning comes from the CWI band; a zero rate has no band, so no warning."""
    classroom, client = _teacher(client, app, with_payroll_settings=True)
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    assert update_expected_weekly_hours(client, "5").status_code in (200, 302)
    put_payroll_setting_in_force(classroom.class_id, pay_rate=Decimal(rate))
    # $0.25 a minute for 5 hours is $75 a week. The removed rule assumed 30 hours a
    # week whatever the class had set, so it accepted this rent: it is over the band
    # for 5 hours and under 80% of the assumed $1800 a month.
    _save_rent(client, classroom, "1000")
    assert _rent_amount(classroom.class_id) == Decimal("1000.00")

    page = _rent_page(client)
    assert ("above the recommended maximum" in page) is warned
    assert "estimated monthly payroll" not in page


def test_zero_rate_with_healthy_banking_is_not_called_balanced(client, app):
    """No warnings because there is nothing to judge is not the same as balanced."""
    classroom, client = _teacher(client, app)
    enable_class_feature(class_id=classroom.class_id, feature="banking")
    _save_rate(client, classroom, "0")
    update_expected_weekly_hours(client, expected_weekly_hours="10")
    update_banking_settings(client, interest_apy="2", interest_payout_frequency="monthly")
    page = client.get("/admin/economic-engine").get_data(as_text=True)
    assert "Savings APY is set to 2.00%" in page  # banking really is healthy
    card = page.split("<span>Economic Balance</span>")[1].split("</h2>")[1].split("</div>")[0]
    assert "Guidance unavailable" in card
    assert "Balanced" not in card


@pytest.mark.parametrize("rate, is_zero", [("0", True), ("15.00", False), (None, False)])
def test_analysis_tells_a_zero_cwi_from_a_missing_input(client, app, rate, is_zero):
    """``None`` leaves the weekly hours unset: unconfigured, but not a CWI of zero."""
    classroom, client = _teacher(client, app)
    _save_rate(client, classroom, rate or "0")
    if rate is not None:
        update_expected_weekly_hours(client, expected_weekly_hours="10")
    body = client.post("/admin/api/economy/analyze", json={}).get_json()
    assert body["status"] == ("success" if rate == "15.00" else "cwi_unconfigured")
    assert body.get("cwi_is_zero", False) is is_zero
    assert (body.get("message") == ZERO_MESSAGE) is is_zero


@pytest.mark.skipif(sync_playwright is None, reason="Playwright Python package is unavailable")
def test_zero_rate_rent_page_does_not_ask_the_teacher_to_retry(client, app):
    """The real rent page, script and API in a browser, with the test client as the server."""
    classroom, teacher = _teacher(client, app)
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    _save_rate(teacher, classroom, "0")
    update_expected_weekly_hours(teacher, expected_weekly_hours="10")

    def serve(route):
        request = route.request
        if not request.url.startswith("http://localhost/"):
            return route.abort()
        response = client.open(request.url[len("http://localhost"):], method=request.method,
                               data=request.post_data_buffer, headers=request.headers)
        route.fulfill(status=response.status_code, headers=dict(response.headers), body=response.get_data())

    with sync_playwright() as playwright:
        try:
            browser = launch_chromium(playwright)
        except Exception as exc:  # pragma: no cover - browser installation varies
            pytest.skip(f"Chromium is unavailable: {exc}")
        with browser:
            page = browser.new_page()
            page.route("**/*", serve)
            page.goto("http://localhost/admin/rent-settings")
            page.wait_for_function("document.querySelector('#cwi-info').textContent.trim() !== ''")
            assert page.text_content("#cwi-info").strip() == ZERO_MESSAGE
