"""INV-ARC-004 §V.1: the economy APIs answer only for the active class; owning another is not enough."""

import uuid

from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.class_domain import update_expected_weekly_hours, update_payroll_settings
from tests.helpers.class_request import class_request

VALIDATE = "/admin/api/economy/validate/rent"
ANALYZE = "/admin/api/economy/analyze"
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
            class_request(client, classroom.class_id), settings_mode="advanced", adv_pay_amount=str(rate), adv_time_unit="minutes",
            adv_pay_schedule="biweekly", adv_first_pay_date=payday.isoformat(),
        ).status_code == 302
        assert update_expected_weekly_hours(class_request(client, classroom.class_id), hours).status_code in (200, 302)
        rows.append(classroom)
    login_teacher(client, rows[0])
    return rows


def _assert_body_class_is_not_read(client, active, path, class_id):
    """A ``class_id`` in the body is no scope: the answer is the active class's, whatever it names.

    The request states its class through the intended-class assertion (DOM-IDEN-006 §X.A); one
    naming another class is refused there, before the endpoint runs.
    """
    plain = class_request(client, active.class_id).post(path, json={"value": "100"})
    named = class_request(client, active.class_id).post(path, json={"value": "100", "class_id": class_id})
    assert plain.status_code == named.status_code == 200
    answers = [response.get_json() for response in (plain, named)]
    for answer in answers:  # stamped per request, so never equal
        answer.get("analysis_schedule", {}).pop("last_updated_at", None)
    assert answers[0] == answers[1]
    return answers[1]


def test_INV_ARC_004__validate_never_answers_for_a_class_named_in_the_body(client, app):
    active, other, brian = _classes(client, app)
    for class_id in (brian.class_id, other.class_id, str(uuid.uuid4())):
        breakdown = _assert_body_class_is_not_read(client, active, VALIDATE, class_id)["cwi_breakdown"]
        assert (breakdown["pay_rate_per_minute"], breakdown["expected_weekly_hours"]) == (0.25, 10.0)


def test_INV_ARC_004__request_stating_another_class_is_refused(client, app):
    active, other, _ = _classes(client, app)
    for path in (VALIDATE, ANALYZE):
        response = class_request(client, other.class_id).post(path, json={"value": "100"})
        assert response.status_code == 409


def test_INV_ARC_004__validate_answers_for_the_active_class(client, app):
    active, _, _ = _classes(client, app)
    omitted = class_request(client, active.class_id).post(VALIDATE, json={"value": "100"})
    named = class_request(client, active.class_id).post(VALIDATE, json={"value": "100", "class_id": active.class_id})
    assert omitted.status_code == named.status_code == 200
    assert omitted.get_json() == named.get_json()
    breakdown = omitted.get_json()["cwi_breakdown"]
    assert breakdown["pay_rate_per_minute"] == 0.25
    assert breakdown["expected_weekly_hours"] == 10.0


def test_INV_ARC_004__analyze_never_answers_for_a_class_named_in_the_body(client, app):
    active, other, brian = _classes(client, app)
    for class_id in (other.class_id, brian.class_id, str(uuid.uuid4())):
        _assert_body_class_is_not_read(client, active, ANALYZE, class_id)
