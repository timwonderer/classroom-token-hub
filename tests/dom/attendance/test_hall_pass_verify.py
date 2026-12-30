"""Public hall-pass verification route tests for the v2 PROD model."""

from __future__ import annotations

import re
import secrets

import pytest
from flask import current_app
from sqlalchemy import event

from app.extensions import db
from app.models import HallPassLog
from tests.helpers import temporal
from tests.helpers.canonical_classroom import _post, login_student, login_teacher
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher

# Hall passes enabled and saved by the teacher: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3", "biology_block_a", "duplicate_names")


@pytest.fixture(autouse=True)
def _class_midday(app):
    """Noon class time, a few days after the preset teacher saved their settings.

    The page shows only today's passes, and a pass uses the settings in effect
    when it was issued. Just after midnight, "minutes ago" is yesterday, and
    "yesterday" must still fall after the save.
    """
    class_id = initialize("chemistry_p1", app).class_id
    day = temporal.class_date_of(
        temporal.calendar_days_later(temporal.now(), 3, class_id=class_id), class_id)
    with temporal.pinned_clock(temporal.class_wall_time(class_id, day, 12)):
        yield


def _teacher(classroom):
    """The teacher's own browser, signed in and on this class."""
    browser = current_app.test_client()
    login_teacher(browser, classroom)
    return browser


def _student(classroom, index: int = 0):
    """The student's own browser, signed in at the current pinned instant."""
    browser = current_app.test_client()
    login_student(browser, classroom.students[index])
    return browser


def _ok(response):
    assert response.status_code in (200, 302), response.get_data(as_text=True)
    return response


def _verify_token(classroom) -> str:
    return _ok(_post(_teacher(classroom), "/api/hall-pass/verify-token/rotate")).get_json()["token"]


def _issue_hall_pass(classroom, *, student_index: int = 0, destination: str = "Bathroom", issued_at=None):
    """Grant a pass, start work, request it and have the teacher approve it, all at ``issued_at``."""
    student = classroom.students[student_index]
    seat_id, class_id = student.seat_id, classroom.class_id
    with temporal.pinned_clock(issued_at or temporal.now()):
        teacher = _teacher(classroom)
        _ok(_post(teacher, f"/admin/student/{student.seat.public_id}/adjust-hall-pass-entitlements", data={
            "hall_pass_action": "add", "hall_pass_quantity": "1", "request_id": secrets.token_hex(8)}))
        browser = _student(classroom, student_index)
        _ok(_post(browser, "/api/tap", json={"action": "start_work", "pin": student.pin}))
        requested = _ok(_post(browser, "/api/hall-pass/request",
                              json={"destination": destination, "pin": student.pin}))
        _ok(_post(teacher, f"/api/hall-pass/request/{requested.get_json()['hall_pass']['id']}/approve"))
    db.session.expire_all()
    return (HallPassLog.query.filter_by(class_id=class_id, requested_by_seat_id=seat_id)
            .order_by(HallPassLog.id.desc()).first())


def _move(classroom, log, path: str, student_index: int, at_time):
    with temporal.pinned_clock(at_time or temporal.now()):
        _ok(_post(_student(classroom, student_index), path, json={"pass_id": log.id}))


def _mark_left(classroom, log, *, student_index: int = 0, at_time=None):
    _move(classroom, log, "/api/hall-pass/checkout", student_index, at_time)


def _mark_returned(classroom, log, *, student_index: int = 0, at_time=None):
    _move(classroom, log, "/api/hall-pass/checkin", student_index, at_time)


@pytest.fixture
def verification_context(client):
    classroom = initialize("chemistry_p1", client.application)
    return {
        "classroom": classroom,
        "teacher": classroom.teacher_user,
        "token": _verify_token(classroom),
    }


def _post_verify(client, token: str, classroom, *, first_name: str = "Ava", last_name: str = "Chen"):
    return client.post(
        f"/verify/hallpass/{token}",
        data={
            "join_code": classroom.join_code,
            "first_name": first_name,
            "last_name": last_name,
        },
    )


def _without_csrf(html: str) -> str:
    return re.sub(r'name="csrf_token" value="[^"]*"', "", html)


def test_DOM_PROD_002__get_verify_page_valid_token(client, verification_context):
    """GET with a valid token renders the verification form."""
    teacher = verification_context["teacher"]
    response = client.get(f"/verify/hallpass/{verification_context['token']}")

    assert response.status_code == 200
    html = response.data.decode()
    assert "Hall Pass Verification" in html
    assert "Verify" in html
    assert f"teacher_id={teacher.id}" not in html


def test_DOM_PROD_002__get_verify_page_invalid_token(client):
    """GET with an invalid token returns a generic unavailable response."""
    response = client.get("/verify/hallpass/deadbeef1234deadbeef1234deadbeef1234deadbeef1234deadbeef1234dead")

    assert response.status_code == 404
    html = response.data.decode()
    assert "Verification page not available" in html
    assert "teacher_id" not in html.lower()


def test_DOM_PROD_002__get_verify_page_rejects_null_token_teacher(client):
    """Teacher records with null token must not be publicly reachable."""
    classroom = initialize("biology_block_a", client.application)
    # A teacher who has never generated a link has none.
    assert classroom.teacher_user.hall_pass_verify_token is None

    response = client.get("/verify/hallpass/None")

    assert response.status_code == 404
    assert "Verification page not available" in response.data.decode()


def test_DOM_PROD_002__post_verify_no_match(client, verification_context):
    """POST with a name that does not match any pass returns no_match."""
    response = _post_verify(
        client,
        verification_context["token"],
        verification_context["classroom"],
        first_name="Nonexistent",
        last_name="Zimmer",
    )

    assert response.status_code == 200
    assert "No hall pass record found" in response.data.decode()


def test_DOM_PROD_002__post_verify_match_left(client, verification_context):
    """POST with a matching student who is currently out returns match with status."""
    classroom = verification_context["classroom"]
    now = temporal.now()
    log = _issue_hall_pass(
        classroom,
        issued_at=temporal.shifted(now, minutes=-15),
    )
    _mark_left(classroom, log, at_time=temporal.shifted(now, minutes=-9))

    response = _post_verify(client, verification_context["token"], classroom)

    assert response.status_code == 200
    html = response.data.decode()
    assert "Ava Chen" in html
    assert "Currently Out" in html
    assert "No hall pass record" not in html
    assert f"pass_id={log.id}" not in html
    assert f"/hall-pass/{log.id}" not in html


def test_DOM_PROD_002__post_verify_match_returned(client, verification_context):
    """POST matching a student who has returned shows returned status."""
    classroom = verification_context["classroom"]
    now = temporal.now()
    log = _issue_hall_pass(
        classroom,
        destination="Office",
        issued_at=temporal.shifted(now, minutes=-30),
    )
    _mark_left(classroom, log, at_time=temporal.shifted(now, minutes=-25))
    _mark_returned(classroom, log, at_time=temporal.shifted(now, minutes=-10))

    response = _post_verify(client, verification_context["token"], classroom)

    assert response.status_code == 200
    html = response.data.decode()
    assert "Ava Chen" in html
    assert "Returned" in html


def test_DOM_PROD_002__post_verify_no_history_shown(client, verification_context):
    """POST result must not expose a list of passes or internal pass IDs."""
    classroom = verification_context["classroom"]
    log = _issue_hall_pass(classroom)
    _mark_left(classroom, log)

    response = _post_verify(client, verification_context["token"], classroom)
    html = response.data.decode()

    assert "<table" not in html
    assert f"pass_id={log.id}" not in html
    assert f'"id": {log.id}' not in html


def test_DOM_PROD_002__post_verify_wrong_class_rejected(client, verification_context):
    """POST with a join_code that does not belong to this teacher returns no_match."""
    other_class = initialize("biology_block_a", client.application)
    response = _post_verify(client, verification_context["token"], other_class)

    assert response.status_code == 200
    assert "No hall pass record found" in response.data.decode()


def test_DOM_PROD_002__post_verify_old_pass_not_shown(client, verification_context):
    """Passes outside today's class-local window are not returned."""
    classroom = verification_context["classroom"]
    yesterday = temporal.calendar_days_later(temporal.now(), -1, class_id=classroom.class_id)
    log = _issue_hall_pass(
        classroom,
        issued_at=yesterday,
    )
    _mark_left(classroom, log, at_time=temporal.shifted(yesterday, minutes=5))

    response = _post_verify(client, verification_context["token"], classroom)

    assert response.status_code == 200
    assert "No hall pass record found" in response.data.decode()


def test_DOM_PROD_002__post_verify_finds_match_beyond_first_20_records(client, verification_context):
    """Matching search must not be truncated by an arbitrary fixed result window.

    The window the lookup must not truncate is the set of *records* scanned
    (HallPassLog rows in today's class-local window), not the set of students
    currently out. So the padding here is 25 approved pass records for another
    student, each newer than the target. They are not marked as departures, so
    they never enter the "currently out" set: the legitimate per-destination
    simultaneous queue limit (enforced at issuance in
    _enforce_hall_pass_settings) is respected — 25 students out to one
    destination at once is an impossible state, not the scenario under test.
    The target pass is the oldest record, so if a fixed result window were ever
    reintroduced on the lookup the oldest matching record would be dropped and
    this test would fail.
    """
    classroom = verification_context["classroom"]

    # Anchor every record to today's class-local day, from the same resolver the
    # verifier uses, so the timestamps land inside the window the lookup scans.
    # 26 passes are out at once, so the teacher first raises the queue limits,
    # two days earlier, on the settings page.
    with temporal.pinned_clock(temporal.calendar_days_later(temporal.now(), -2, class_id=classroom.class_id)):
        _ok(_post(_teacher(classroom), "/api/hall-pass/setup", json={
            "hall_pass_enabled": True, "max_queue_limit": 50, "pass_type_payload": [
                {"pass_name": "Bathroom", "max_queue": 50, "consume_pass": True},
                {"pass_name": "Office", "max_queue": 50, "consume_pass": True}]}))

    day_start, _ = temporal.class_day_bounds(
        classroom.class_id, temporal.class_date_of(temporal.now(), classroom.class_id),
    )

    # Target is the OLDEST record in today's window (day_start + 1 minute).
    target_at = temporal.shifted(day_start, minutes=1)
    target_log = _issue_hall_pass(
        classroom,
        student_index=0,
        issued_at=target_at,
    )
    _mark_left(classroom, target_log, student_index=0, at_time=target_at)

    # 25 padding records for another student, each strictly NEWER than the
    # target but still within the same canonical day (day_start + 2..26 min).
    for i in range(25):
        _issue_hall_pass(
            classroom,
            student_index=1,
            destination="Office",
            issued_at=temporal.shifted(day_start, minutes=2 + i),
        )

    response = _post_verify(client, verification_context["token"], classroom)

    html = response.data.decode()
    assert response.status_code == 200
    assert "Ava Chen" in html
    assert "No hall pass record found" not in html


def test_DOM_PROD_002__post_verify_input_normalization(client, verification_context):
    """Mixed-case first name and last name should still match class-scoped profile names."""
    classroom = verification_context["classroom"]
    log = _issue_hall_pass(classroom)
    _mark_left(classroom, log)

    response = _post_verify(
        client,
        verification_context["token"],
        classroom,
        first_name="  AVA  ",
        last_name=" chen ",
    )

    html = response.data.decode()
    assert response.status_code == 200
    assert "Ava Chen" in html
    assert "Currently Out" in html


def test_DOM_PROD_002__post_verify_malformed_last_name(client, verification_context):
    """POST with invalid or empty last_name returns no_match."""
    classroom = verification_context["classroom"]
    for bad_last_name in ["", "   "]:
        response = _post_verify(
            client,
            verification_context["token"],
            classroom,
            last_name=bad_last_name,
        )

        assert response.status_code == 200
        assert "No hall pass record found" in response.data.decode()


def test_DOM_PROD_002__rotate_token_requires_auth(client, verification_context):
    """Token rotation endpoint requires admin authentication."""
    response = client.post("/api/hall-pass/verify-token/rotate")
    assert response.status_code in [302, 401, 403]


def test_DOM_PROD_002__rotate_token_invalidates_old_token(client):
    """After rotation, old token returns unavailable and new token renders."""
    classroom = initialize_as_teacher("biology_block_a", client, client.application)
    old_token = _ok(client.post("/api/hall-pass/verify-token/rotate")).get_json()["token"]

    response = client.post("/api/hall-pass/verify-token/rotate")
    assert response.status_code == 200
    data = response.get_json()
    assert data["status"] == "success"
    new_token = data["token"]
    assert new_token != old_token

    old_response = client.get(f"/verify/hallpass/{old_token}")
    assert old_response.status_code == 404

    new_response = client.get(f"/verify/hallpass/{new_token}")
    assert new_response.status_code == 200


def test_DOM_PROD_002__token_not_derived_from_teacher_id(verification_context):
    """The public token must not be derived from the teacher's principal id."""
    teacher = verification_context["teacher"]
    token = verification_context["token"]

    assert len(token) == 64
    assert all(c in "0123456789abcdef" for c in token)
    assert token != str(teacher.id)
    assert str(teacher.id).replace("-", "") not in token


def test_profile_edit_changes_verification_without_claim_material(client, verification_context):
    classroom = verification_context['classroom']
    student = classroom.students[0]
    assert student.seat.claim_first_name_hash is None
    _issue_hall_pass(classroom)
    _ok(_post(_teacher(classroom), '/admin/student/edit', data={
        'seat_id': student.seat_id, 'first_name': 'Updated', 'last_name': student.last_name}))
    db.session.expire_all()
    old = _post_verify(client, verification_context['token'], classroom)
    assert 'No hall pass record found' in old.text
    updated = _post_verify(client, verification_context['token'], classroom, first_name='Updated')
    assert 'Updated Chen' in updated.text
    assert classroom.class_id not in updated.text
    assert student.seat.claim_first_name_hash is None


def test_foreign_capability_rejected_before_profile_read(client, verification_context, monkeypatch):
    from app.services import identity_service
    other = initialize('duplicate_names', client.application)
    def unexpected_read(**kwargs):
        pytest.fail('Foreign class profiles must not be read')
    monkeypatch.setattr(identity_service, 'match_hall_pass_profiles', unexpected_read)
    response = _post_verify(client, verification_context['token'], other)
    assert 'No hall pass record found' in response.text


def test_verification_form_accessibility(client, verification_context):
    from tests.test_accessibility import _audit_html_accessibility
    response = client.get(f"/verify/hallpass/{verification_context['token']}")
    _audit_html_accessibility(response.text)
    assert 'name="join_code"' in response.text
    assert 'name="class_id"' not in response.text


def test_INV_ARC_019__newest_pass_of_the_day_is_shown(client, verification_context):
    classroom = verification_context["classroom"]
    now = temporal.now()
    older = _issue_hall_pass(
        classroom, destination="Bathroom",
        issued_at=temporal.shifted(now, minutes=-30),
    )
    _mark_left(classroom, older, at_time=temporal.shifted(now, minutes=-25))
    _mark_returned(classroom, older, at_time=temporal.shifted(now, minutes=-20))
    newer = _issue_hall_pass(
        classroom, destination="Office",
        issued_at=temporal.shifted(now, minutes=-10),
    )
    _mark_left(classroom, newer, at_time=temporal.shifted(now, minutes=-5))

    response = _post_verify(client, verification_context["token"], classroom)

    assert "Office" in response.text
    assert "Currently Out" in response.text
    assert "Bathroom" not in response.text
    assert "Returned" not in response.text


@pytest.mark.parametrize("students_with_pass", [1, 2])
def test_INV_ARC_019__shared_name_answers_exactly_as_not_found(client, students_with_pass):
    classroom = initialize("duplicate_names", client.application)
    token = _verify_token(classroom)
    for index in range(students_with_pass):
        _issue_hall_pass(classroom, student_index=index)

    shared = _post_verify(client, token, classroom, first_name="Alex", last_name="Lee")
    unknown = _post_verify(client, token, classroom, first_name="Nobody", last_name="Zimmer")

    assert shared.status_code == unknown.status_code == 200
    assert _without_csrf(shared.text) == _without_csrf(unknown.text)
    assert "No hall pass record found for today" in shared.text


def test_INV_ARC_019__no_response_says_ambiguous(client):
    classroom = initialize("duplicate_names", client.application)
    token = _verify_token(classroom)
    url = f"/verify/hallpass/{token}"
    responses = [client.get(url), client.get("/verify/hallpass/not-a-token")]
    for first, last in [("Alex", "Lee"), ("Nobody", "Zimmer"), ("", "")]:
        responses.append(_post_verify(client, token, classroom, first_name=first, last_name=last))
    _issue_hall_pass(classroom)
    responses.append(_post_verify(client, token, classroom, first_name="Alex", last_name="Lee"))

    for response in responses:
        assert "ambiguous" not in response.text.lower()
        assert "uniquely" not in response.text.lower()


@pytest.mark.parametrize("other_class_key", ["ap_csp_p3", "biology_block_a"])
def test_INV_ARC_004__pass_from_another_class_is_not_returned(
    client, verification_context, other_class_key,
):
    classroom = verification_context["classroom"]
    other = initialize(other_class_key, client.application)
    _issue_hall_pass(other, destination="Office")
    student = other.students[0].profile

    response = _post_verify(
        client, verification_context["token"], classroom,
        first_name=student.first_name, last_name=student.last_name,
    )

    assert "No hall pass record found" in response.text


def test_INV_ARC_007__verification_get_and_post_write_nothing(client, verification_context):
    classroom = verification_context["classroom"]
    token = verification_context["token"]
    log = _issue_hall_pass(classroom)
    # Both are approved before the student leaves: nobody can request a pass while out.
    _issue_hall_pass(classroom, destination="Office")
    _mark_left(classroom, log)
    db.session.commit()
    writes = []

    def record(conn, cursor, statement, *args):
        if re.match(r"\s*(insert|update|delete)\b", statement, re.I):
            writes.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        assert client.get(f"/verify/hallpass/{token}").status_code == 200
        assert "Ava Chen" in _post_verify(client, token, classroom).text
    finally:
        event.remove(db.engine, "before_cursor_execute", record)

    assert writes == []
