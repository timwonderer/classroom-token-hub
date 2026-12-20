"""Regression (D-2): a tap-in on a new day closes a stale session at its daily limit.

DOM-PROD-001 §XI.1 makes the platform close a prior session automatically in
three cases: when a new ``active`` session starts, at the end of the originating
day, and at the daily limit ("If the session exceeds the set limit, the closing
row shall correct the timestamp so the accumulated time is equal to the set
limit"). §XV.7 resolves the limit from the setting in force when the interval
opened, reduced by work already completed that day, and §XI.1 requires
system-generated transitions to use the class's canonical teacher seat.

The hourly ``enforce_daily_limits_job`` applies all of that. But if the
scheduler missed its runs and the student tapped in on a later day before the
first sweep, the start-tap writer closed the stale session itself at its day
end, ignoring the limit. The seat's latest row was then not ``active``, so the
sweep never looked at it again, and payroll priced a closed interval: a 1-hour
limit paid 12 hours. The start tap now appends the same closure the sweep would
have appended.
"""

from __future__ import annotations

from datetime import date

from app import db
from app.feats.base import FEATContext
from app.feats.prod import record_attendance_session
from app.models import AttendanceReasonCode, AttendanceSession, PayrollSettings
from app.scheduled_tasks import enforce_daily_limits_job
from app.services.attendance_service import list_attendance_intervals
from app.services.context_resolver import CanonicalContext
from app.services.payroll.pricing import price_payable_attendance
from app.services.payroll.settings import append_payroll_setting, current_payroll_setting
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize

DAY_1 = date(2027, 3, 2)
DAY_3 = date(2027, 3, 4)  # two class days later; the scheduler never ran in between
ONE_HOUR = 3600
HALF_HOUR = 1800


def _student_ctx(classroom, student) -> CanonicalContext:
    return CanonicalContext(
        user_id=student.user.id,
        class_id=classroom.class_id,
        seat_id=student.seat.id,
        actor_role="student",
    )


def _at(classroom, on, hour, minute=0):
    return temporal.class_wall_time(classroom.class_id, on, hour, minute)


def _tap(classroom, student, *, at, status="active", **kwargs):
    with temporal.pinned_clock(at):
        record_attendance_session(
            ctx=_student_ctx(classroom, student),
            status=status,
            mechanism="self",
            idempotency_key=f"d2:{student.seat.id}:{status}:{at.isoformat()}",
            **kwargs,
        )
    db.session.commit()


def _configure_daily_limit(classroom, *, hours, at):
    """Put a limit in force from ``at`` (back-dated, before the work it governs)."""
    with temporal.pinned_clock(at):
        current = current_payroll_setting(classroom.class_id)
        data = {field: getattr(current, field) for field in PayrollSettings.SETTING_FIELDS}
        data.update(max_time_per_day=hours, max_time_per_day_unit="hours", pay_rate=0.25)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"d2:limit:{classroom.class_id}"):
            append_payroll_setting(
                class_id=classroom.class_id, settings_data=data,
                effective_date=at, created_at=at,
            )
    db.session.commit()


def _timeline(classroom, student):
    return (
        AttendanceSession.query
        .filter_by(class_id=classroom.class_id, target_seat_id=student.seat.id)
        .order_by(AttendanceSession.timestamp.asc(), AttendanceSession.id.asc())
        .all()
    )


def _intervals(classroom, student, *, as_of):
    return list_attendance_intervals(
        student.seat.id, classroom.class_id, ctx=_student_ctx(classroom, student), as_of_utc=as_of,
    )


def _sweep(*, at):
    with temporal.pinned_clock(at):
        enforce_daily_limits_job()
    db.session.commit()


def _system_closures(classroom, student):
    return [r for r in _timeline(classroom, student) if r.mechanism == "system"]


def test_D2__new_day_tap_in_closes_stale_session_at_the_daily_limit(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _configure_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 8))

    opened_at = _at(classroom, DAY_1, 12)
    _tap(classroom, student, at=opened_at)  # never tapped out; no sweep ran
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9, 30), status="inactive", reason="done_for_day")

    capped_at = _at(classroom, DAY_1, 13)
    stale = _intervals(classroom, student, as_of=_at(classroom, DAY_3, 11))[0]
    assert stale.opened_at == opened_at
    assert stale.closed_at == capped_at
    assert stale.credited_seconds == ONE_HOUR

    closing = db.session.get(AttendanceSession, stale.closing_event_id)
    assert closing.status == "inactive"
    assert closing.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value
    assert closing.mechanism == "system"
    assert closing.actor_seat_id == classroom.teacher_seat.id
    assert closing.class_id == classroom.class_id


def test_D2__sweep_after_the_capped_start_tap_writes_nothing(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _configure_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 8))
    _tap(classroom, student, at=_at(classroom, DAY_1, 12))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9, 30), status="inactive", reason="done_for_day")
    rows_before = [r.id for r in _timeline(classroom, student)]

    _sweep(at=_at(classroom, DAY_3, 11))

    assert [r.id for r in _timeline(classroom, student)] == rows_before


def test_D2__payroll_prices_the_capped_interval(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _configure_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 8))
    _tap(classroom, student, at=_at(classroom, DAY_1, 12))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9, 30), status="inactive", reason="done_for_day")
    _sweep(at=_at(classroom, DAY_3, 11))

    as_of = _at(classroom, DAY_3, 11)
    with temporal.pinned_clock(as_of):
        priced = price_payable_attendance(
            student.seat.id, classroom.class_id, ctx=_student_ctx(classroom, student), as_of_utc=as_of,
        )
    credited = sorted(
        source["credited_seconds"] for share in priced.summary() for source in share["intervals"]
    )
    assert credited == [HALF_HOUR, ONE_HOUR]
    assert priced.seconds == ONE_HOUR + HALF_HOUR


def test_D2__without_a_limit_the_stale_session_still_closes_at_its_day_end(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    opened_at = _at(classroom, DAY_1, 12)
    _tap(classroom, student, at=opened_at)
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))

    day_1_end = temporal.class_day_bounds(classroom.class_id, DAY_1)[1]
    stale = _intervals(classroom, student, as_of=_at(classroom, DAY_3, 10))[0]
    assert stale.closed_at == day_1_end
    assert stale.credited_seconds == temporal.seconds_between(opened_at, day_1_end)
    closing = db.session.get(AttendanceSession, stale.closing_event_id)
    assert closing.mechanism == "system"
    assert closing.actor_seat_id == classroom.teacher_seat.id

    _sweep(at=_at(classroom, DAY_3, 10))
    assert len(_system_closures(classroom, student)) == 1


def test_D2__work_before_a_hall_pass_counts_against_the_stale_sessions_limit(client):
    """Returning from a pass opens a new session; the limit covers the whole day."""
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _configure_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 8))
    _tap(classroom, student, at=_at(classroom, DAY_1, 9))
    _tap(classroom, student, at=_at(classroom, DAY_1, 9, 30), status="inactive",
         reason_code=AttendanceReasonCode.HALL_PASS, hall_pass_id="d2-pass")
    _tap(classroom, student, at=_at(classroom, DAY_1, 9, 40), hall_pass_id="d2-pass")
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))

    before_pass, after_pass = _intervals(classroom, student, as_of=_at(classroom, DAY_3, 10))[:2]
    assert before_pass.credited_seconds == HALF_HOUR
    assert after_pass.opened_at == _at(classroom, DAY_1, 9, 40)
    assert after_pass.closed_at == _at(classroom, DAY_1, 10, 10)
    assert after_pass.credited_seconds == HALF_HOUR


def test_D2__hanging_pass_from_a_prior_day_is_left_to_the_sweep(client):
    """A pass still out has no work session to cap; the sweep resolves it as before."""
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _configure_daily_limit(classroom, hours=2, at=_at(classroom, DAY_1, 8))
    _tap(classroom, student, at=_at(classroom, DAY_1, 9))
    _tap(classroom, student, at=_at(classroom, DAY_1, 9, 30), status="inactive",
         reason_code=AttendanceReasonCode.HALL_PASS, hall_pass_id="d2-hanging")
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))
    assert _system_closures(classroom, student) == []

    _sweep(at=_at(classroom, DAY_3, 10))

    day_1_end = temporal.class_day_bounds(classroom.class_id, DAY_1)[1]
    closures = _system_closures(classroom, student)
    assert [(r.status, r.reason_code, r.timestamp) for r in closures] == [
        ("active", "start_work", day_1_end), ("inactive", "done_for_day", day_1_end),
    ]
    credited = [i.credited_seconds for i in _intervals(classroom, student, as_of=_at(classroom, DAY_3, 10))]
    assert credited[0] == HALF_HOUR
    assert sum(credited[:2]) == HALF_HOUR  # the pass's day-end pair is zero-length


def test_D2__closure_is_scoped_to_the_tapping_seats_class(app, client):
    """Another class's open session is neither read nor closed by this tap-in."""
    classroom = initialize("chemistry_p1", app)
    other = initialize("ap_csp_p3", app)
    student, other_student = classroom.students[0], other.students[0]
    _configure_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 8))
    _tap(other, other_student, at=_at(other, DAY_1, 12))
    _tap(classroom, student, at=_at(classroom, DAY_1, 12))
    _tap(classroom, student, at=_at(classroom, DAY_3, 9))

    assert [r.status for r in _timeline(other, other_student)] == ["active"]
    assert len(_system_closures(classroom, student)) == 1
