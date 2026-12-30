"""INV-ARC-004 §V.1: the economy APIs answer only for the active class; owning another is not enough."""

import uuid

from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.class_domain import update_expected_weekly_hours, update_payroll_settings

VALIDATE = "/admin/api/economy/validate/rent"
ANALYZE = "/admin/api/economy/analyze"
MISMATCH = {
    "status": "error",
    "message": "Class scope mismatch. Switch class from the navigation to continue.",
}


def _classes(client, app):
    """Alice's active class, Alice's other class, Brian's class; signed in as Alice on the first.

    The active class comes from the initializer; the other two extend it (SPEC-TEST-001 §VIII).
    """
    rows = []
    for key, rate, hours in (
        ("chemistry_p1", 0.25, "10"),
        ("ap_csp_p3", 0.50, "15"),
        ("biology_block_a", 0.77, "23"),
    ):
        if rows:
            classroom = provision_classroom(key, with_payroll_settings=False)
            login_teacher(client, classroom)
        else:
            classroom = initialize_as_teacher(key, client, app, with_payroll_settings=False)
        # The class's first payroll save, which is in force at once (DOM-CLASS-003 §VII).
        payday = temporal.class_date_of(
            temporal.calendar_days_later(temporal.now(), 14, class_id=classroom.class_id), classroom.class_id)
        assert update_payroll_settings(
            client, settings_mode="advanced", adv_pay_amount=str(rate), adv_time_unit="minutes",
            adv_pay_schedule="biweekly", adv_first_pay_date=payday.isoformat(),
        ).status_code == 302
        assert update_expected_weekly_hours(client, hours).status_code in (200, 302)
        rows.append(classroom)
    login_teacher(client, rows[0])
    return rows


def _assert_refused(client, path, class_id):
    response = client.post(path, json={"value": "100", "class_id": class_id})
    assert (response.status_code, response.get_json()) == (403, MISMATCH)


def test_INV_ARC_004__validate_refuses_another_teachers_class(client, app):
    _, _, brian = _classes(client, app)
    _assert_refused(client, VALIDATE, brian.class_id)


def test_INV_ARC_004__validate_refuses_same_teachers_other_class(client, app):
    _, other, _ = _classes(client, app)
    _assert_refused(client, VALIDATE, other.class_id)


def test_INV_ARC_004__validate_refuses_unknown_class_identically(client, app):
    _classes(client, app)
    _assert_refused(client, VALIDATE, str(uuid.uuid4()))


def test_INV_ARC_004__validate_answers_for_the_active_class(client, app):
    active, _, _ = _classes(client, app)
    omitted = client.post(VALIDATE, json={"value": "100"})
    named = client.post(VALIDATE, json={"value": "100", "class_id": active.class_id})
    assert omitted.status_code == named.status_code == 200
    assert omitted.get_json() == named.get_json()
    breakdown = omitted.get_json()["cwi_breakdown"]
    assert breakdown["pay_rate_per_minute"] == 0.25
    assert breakdown["expected_weekly_hours"] == 10.0


def test_INV_ARC_004__analyze_refuses_any_non_active_class(client, app):
    _, other, brian = _classes(client, app)
    for class_id in (other.class_id, brian.class_id, str(uuid.uuid4())):
        _assert_refused(client, ANALYZE, class_id)
