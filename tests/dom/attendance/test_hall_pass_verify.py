"""Public hall-pass verification route tests for the v2 PROD model."""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import event

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.prod import record_attendance_session, record_hall_pass_log
from app.models import AttendanceReasonCode, HallPassSettings, User
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_service import grant_hall_passes
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher


def _current_utc():
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION,
        primitive="current_time",
    ).canonical_now_utc


@pytest.fixture(autouse=True)
def _class_midday():
    """Noon class time from before the classroom exists.

    The page shows only today's passes, and a pass uses the settings in effect
    when it was issued. Just after midnight, "minutes ago" is yesterday, and the
    classroom's default settings take effect later than some of the passes.
    """
    with temporal.pinned_clock(datetime(2026, 11, 4, 20, 0, tzinfo=timezone.utc)):
        yield


def _teacher_ctx(classroom) -> CanonicalContext:
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


def _student_ctx(classroom, index: int = 0) -> CanonicalContext:
    student = classroom.students[index]
    return CanonicalContext(
        user_id=student.user.id,
        class_id=classroom.class_id,
        seat_id=student.seat.id,
        actor_role="student",
    )


def _seed_hall_pass_settings(classroom) -> None:
    """Supersede the class's hall-pass policy (append-only, one IN_USE per class)."""
    predecessor = (
        HallPassSettings.query
        .filter_by(class_id=classroom.class_id, availability_state='IN_USE')
        .first()
    )
    if predecessor is not None:
        predecessor.availability_state = 'RETIRED'
        db.session.flush()

    db.session.add(
        HallPassSettings(
            class_id=classroom.class_id,
            # Tests issue passes as far back as yesterday. A pass is only issued
            # under settings already in effect (FEAT-PROD-002 §III), so these must
            # predate every issue time rather than take effect at insert.
            effective_date=_current_utc() - timedelta(days=2),
            max_queue_limit=50,
            pass_type_payload=[
                {"pass_name": "Bathroom", "max_queue": 50, "consume_pass": True},
                {"pass_name": "Office", "max_queue": 50, "consume_pass": True},
            ],
        )
    )
    db.session.flush()


def _set_verify_token(classroom) -> str:
    with FEATContext("FEAT-IDEN-001", idempotency_key=f"hall-pass-verify:token:{classroom.class_id}"):
        classroom.teacher_user.hall_pass_verify_token = User.generate_verify_token()
        db.session.flush()
    return classroom.teacher_user.hall_pass_verify_token


def _issue_hall_pass(
    classroom,
    *,
    student_index: int = 0,
    hall_pass_id: str,
    destination: str = "Bathroom",
    issued_at=None,
):
    student = classroom.students[student_index]
    correlation_id = f"corr-{hall_pass_id.lower()}"
    with FEATContext("FEAT-BYPASS-LEGACY", correlation_id=f"bypass:{correlation_id}"):
        grant_hall_passes(
            student.seat,
            1,
            correlation_id=correlation_id,
        )

    return record_hall_pass_log(
        ctx=_teacher_ctx(classroom),
        requested_by_seat_id=student.seat.id,
        destination=destination,
        reason="teacher_approved",
        idempotency_key=f"hall-pass-verify:{hall_pass_id}",
        reference_time_utc=issued_at or _current_utc(),
    ).hall_pass_log


def _mark_left(classroom, log, *, student_index: int = 0, at_time=None):
    # Leaving needs a session to leave.
    record_attendance_session(
        ctx=_student_ctx(classroom, student_index),
        status="active",
        reference_time_utc=temporal.shifted(at_time, minutes=-1) if at_time else None,
        idempotency_key=f"start-before-left:{log.id}",
    )
    return record_attendance_session(
        ctx=_student_ctx(classroom, student_index),
        target_seat_id=classroom.students[student_index].seat.id,
        actor_seat_id=classroom.students[student_index].seat.id,
        mechanism="self",
        status="inactive",
        reason=log.destination,
        reason_code=AttendanceReasonCode.HALL_PASS,
        hall_pass_id=log.hall_pass_id,
        idempotency_key=f"hall-pass-verify:left:{log.hall_pass_id}",
        reference_time_utc=at_time or _current_utc(),
    ).session


def _mark_returned(classroom, log, *, student_index: int = 0, at_time=None):
    return record_attendance_session(
        ctx=_student_ctx(classroom, student_index),
        target_seat_id=classroom.students[student_index].seat.id,
        actor_seat_id=classroom.students[student_index].seat.id,
        mechanism="self",
        status="active",
        reason="Return from hall pass",
        hall_pass_id=log.hall_pass_id,
        idempotency_key=f"hall-pass-verify:return:{log.hall_pass_id}",
        reference_time_utc=at_time or _current_utc(),
    ).session


@pytest.fixture
def verification_context(client):
    classroom = initialize("chemistry_p1", client.application)
    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-verify:settings"):
        _seed_hall_pass_settings(classroom)
    token = _set_verify_token(classroom)
    return {
        "classroom": classroom,
        "teacher": classroom.teacher_user,
        "token": token,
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
    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-verify:null-token"):
        classroom.teacher_user.hall_pass_verify_token = None
        db.session.flush()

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
    now = _current_utc()
    log = _issue_hall_pass(
        classroom,
        hall_pass_id="HP-VERIFY-LEFT",
        issued_at=now - timedelta(minutes=15),
    )
    _mark_left(classroom, log, at_time=now - timedelta(minutes=9))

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
    now = _current_utc()
    log = _issue_hall_pass(
        classroom,
        hall_pass_id="HP-VERIFY-RETURNED",
        destination="Office",
        issued_at=now - timedelta(minutes=30),
    )
    _mark_left(classroom, log, at_time=now - timedelta(minutes=25))
    _mark_returned(classroom, log, at_time=now - timedelta(minutes=10))

    response = _post_verify(client, verification_context["token"], classroom)

    assert response.status_code == 200
    html = response.data.decode()
    assert "Ava Chen" in html
    assert "Returned" in html


def test_DOM_PROD_002__post_verify_no_history_shown(client, verification_context):
    """POST result must not expose a list of passes or internal pass IDs."""
    classroom = verification_context["classroom"]
    log = _issue_hall_pass(classroom, hall_pass_id="HP-VERIFY-NO-HISTORY")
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
    yesterday = _current_utc() - timedelta(days=1)
    log = _issue_hall_pass(
        classroom,
        hall_pass_id="HP-VERIFY-OLD",
        issued_at=yesterday,
    )
    _mark_left(classroom, log, at_time=yesterday + timedelta(minutes=5))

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

    # Anchor every record to today's canonical class-local day so the fixture
    # is deterministic regardless of wall-clock time. Using the same
    # CLASS_LEVEL_EVALUATION authority the verifier uses guarantees these
    # timestamps land inside the window the lookup scans, and it introduces no
    # default/hardcoded timezone.
    day_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_teacher_ctx(classroom),
        primitive="evaluation_day_boundaries",
    )
    day_start = day_bounds.boundary_start_utc

    # Target is the OLDEST record in today's window (day_start + 1 minute).
    target_at = day_start + timedelta(minutes=1)
    target_log = _issue_hall_pass(
        classroom,
        student_index=0,
        hall_pass_id="HP-VERIFY-WINDOW-TARGET",
        issued_at=target_at,
    )
    _mark_left(classroom, target_log, student_index=0, at_time=target_at)

    # 25 padding records for another student, each strictly NEWER than the
    # target but still within the same canonical day (day_start + 2..26 min).
    for i in range(25):
        _issue_hall_pass(
            classroom,
            student_index=1,
            hall_pass_id=f"HP-VERIFY-WINDOW-{i}",
            destination="Office",
            issued_at=day_start + timedelta(minutes=2 + i),
        )

    response = _post_verify(client, verification_context["token"], classroom)

    html = response.data.decode()
    assert response.status_code == 200
    assert "Ava Chen" in html
    assert "No hall pass record found" not in html


def test_DOM_PROD_002__post_verify_input_normalization(client, verification_context):
    """Mixed-case first name and last name should still match class-scoped profile names."""
    classroom = verification_context["classroom"]
    log = _issue_hall_pass(classroom, hall_pass_id="HP-VERIFY-NORMALIZED")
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
    old_token = _set_verify_token(classroom)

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
    _issue_hall_pass(classroom, hall_pass_id='HP-PROFILE-EDIT')
    with FEATContext('FEAT-IDEN-006', idempotency_key='hall-pass:profile-edit'):
        student.profile.first_name = 'Updated'
        db.session.flush()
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
    now = _current_utc()
    older = _issue_hall_pass(
        classroom, hall_pass_id="HP-OLDER", destination="Bathroom",
        issued_at=temporal.shifted(now, minutes=-30),
    )
    _mark_left(classroom, older, at_time=temporal.shifted(now, minutes=-25))
    _mark_returned(classroom, older, at_time=temporal.shifted(now, minutes=-20))
    newer = _issue_hall_pass(
        classroom, hall_pass_id="HP-NEWER", destination="Office",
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
    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-verify:dupe-settings"):
        _seed_hall_pass_settings(classroom)
    token = _set_verify_token(classroom)
    for index in range(students_with_pass):
        _issue_hall_pass(classroom, student_index=index, hall_pass_id=f"HP-DUPE-{index}")

    shared = _post_verify(client, token, classroom, first_name="Alex", last_name="Lee")
    unknown = _post_verify(client, token, classroom, first_name="Nobody", last_name="Zimmer")

    assert shared.status_code == unknown.status_code == 200
    assert _without_csrf(shared.text) == _without_csrf(unknown.text)
    assert "No hall pass record found for today" in shared.text


def test_INV_ARC_019__no_response_says_ambiguous(client):
    classroom = initialize("duplicate_names", client.application)
    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-verify:word-settings"):
        _seed_hall_pass_settings(classroom)
    token = _set_verify_token(classroom)
    url = f"/verify/hallpass/{token}"
    responses = [client.get(url), client.get("/verify/hallpass/not-a-token")]
    for first, last in [("Alex", "Lee"), ("Nobody", "Zimmer"), ("", "")]:
        responses.append(_post_verify(client, token, classroom, first_name=first, last_name=last))
    _issue_hall_pass(classroom, hall_pass_id="HP-WORD-1")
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
    with FEATContext("FEAT-IDEN-001", idempotency_key="hall-pass-verify:other-settings"):
        _seed_hall_pass_settings(other)
    _issue_hall_pass(other, hall_pass_id="HP-OTHER-CLASS", destination="Office")
    student = other.students[0].profile

    response = _post_verify(
        client, verification_context["token"], classroom,
        first_name=student.first_name, last_name=student.last_name,
    )

    assert "No hall pass record found" in response.text


def test_INV_ARC_007__verification_get_and_post_write_nothing(client, verification_context):
    classroom = verification_context["classroom"]
    token = verification_context["token"]
    log = _issue_hall_pass(classroom, hall_pass_id="HP-NO-WRITE-1")
    _mark_left(classroom, log)
    _issue_hall_pass(classroom, hall_pass_id="HP-NO-WRITE-2", destination="Office")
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
