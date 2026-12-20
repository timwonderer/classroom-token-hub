"""The teacher attendance log flags entries whose day ran past the daily limit.

When the scheduler that closes sessions at the daily limit misses its runs, a
student who taps out before the day ends leaves a complete interval that is
longer than the limit allows. That interval stays exactly as recorded: no
historic row is rewritten. Instead ``GET /api/attendance/history`` marks the
entry so the teacher can see it and decide what to do.

The limit is cumulative across every session in the class-timezone day, and it
is the limit in force when the entry opened, not the one in force at review.
The read is pure (INV-ARC-007): it never closes a session or appends a row.
"""

from __future__ import annotations

from datetime import date

from app import db
from app.feats.base import FEATContext
from app.feats.prod import record_attendance_session
from app.models import AttendanceReasonCode, AttendanceSession, PayrollSettings
from app.services.context_resolver import CanonicalContext
from app.services.payroll.settings import append_payroll_setting, current_payroll_setting
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize

DAY_1 = date(2027, 3, 2)
DAY_2 = date(2027, 3, 3)
DAY_3 = date(2027, 3, 4)
ONE_HOUR = 3600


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
    if status == "inactive" and "reason_code" not in kwargs:
        kwargs["reason_code"] = AttendanceReasonCode.DONE_FOR_DAY
    with temporal.pinned_clock(at):
        record_attendance_session(
            ctx=_student_ctx(classroom, student),
            status=status,
            mechanism="self",
            idempotency_key=f"limit-flag:{student.seat.id}:{status}:{at.isoformat()}",
            **kwargs,
        )
    db.session.commit()


def _session(classroom, student, start, end):
    """A complete session the student tapped in to and out of themselves."""
    _tap(classroom, student, at=start)
    _tap(classroom, student, at=end, status="inactive")


def _work_day(classroom, student, *spans):
    """Several sessions in one class day: a hall pass between each, done for the day after the last.

    A student who taps out done for the day cannot start again that day, so a
    second same-day session is the return from a pass.
    """
    for number, (start, end) in enumerate(spans):
        returning = {"hall_pass_id": f"pass-{number - 1}"} if number else {}
        _tap(classroom, student, at=start, **returning)
        if number == len(spans) - 1:
            _tap(classroom, student, at=end, status="inactive")
        else:
            _tap(classroom, student, at=end, status="inactive",
                 reason_code=AttendanceReasonCode.HALL_PASS, hall_pass_id=f"pass-{number}")


def _set_daily_limit(classroom, *, hours, at):
    """Put ``hours`` in force from ``at`` (recorded at ``at``)."""
    with temporal.pinned_clock(at):
        current = current_payroll_setting(classroom.class_id)
        data = {field: getattr(current, field) for field in PayrollSettings.SETTING_FIELDS}
        data.update(max_time_per_day=hours, max_time_per_day_unit="hours", pay_rate=0.25)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"limit-flag:{classroom.class_id}:{at.isoformat()}"):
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


def _history(client, classroom, *, at):
    """The teacher's attendance history as served at ``at``, keyed by row id."""
    with temporal.pinned_clock(at):
        login_teacher(client, classroom)
        response = client.get("/api/attendance/history?page_size=100")
    assert response.status_code == 200, response.get_data(as_text=True)
    body = response.get_json()
    assert body["status"] == "success"
    return {record["id"]: record for record in body["records"]}


def _flagged(records):
    return {row_id for row_id, record in records.items() if record["over_daily_limit"]}


def test_sessions_that_push_the_day_past_the_limit_are_flagged_on_their_tap_out(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))

    _work_day(
        classroom, student,
        (_at(classroom, DAY_1, 9), _at(classroom, DAY_1, 9, 40)),
        (_at(classroom, DAY_1, 10), _at(classroom, DAY_1, 10, 30)),
        (_at(classroom, DAY_1, 11), _at(classroom, DAY_1, 11, 10)),
    )
    in_1, out_1, in_2, out_2, in_3, out_3 = _timeline(classroom, student)

    records = _history(client, classroom, at=_at(classroom, DAY_2, 9))

    assert _flagged(records) == {out_2.id, out_3.id}
    assert records[out_2.id]["day_total_seconds"] == 70 * 60
    assert records[out_2.id]["daily_limit_seconds"] == ONE_HOUR
    assert records[out_3.id]["day_total_seconds"] == 80 * 60
    assert records[out_3.id]["daily_limit_seconds"] == ONE_HOUR
    for row in (in_1, out_1, in_2, in_3):
        assert records[row.id]["over_daily_limit"] is False
        assert "day_total_seconds" not in records[row.id]
        assert "daily_limit_seconds" not in records[row.id]


def test_a_day_under_the_limit_is_not_flagged(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))

    _work_day(
        classroom, student,
        (_at(classroom, DAY_1, 9), _at(classroom, DAY_1, 9, 30)),
        (_at(classroom, DAY_1, 10), _at(classroom, DAY_1, 10, 30)),
    )

    records = _history(client, classroom, at=_at(classroom, DAY_2, 9))

    assert len(records) == 4
    assert _flagged(records) == set()


def test_a_class_with_no_daily_limit_is_never_flagged(client):
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    assert current_payroll_setting(classroom.class_id).max_time_per_day is None

    _session(classroom, student, _at(classroom, DAY_1, 8), _at(classroom, DAY_1, 15))

    records = _history(client, classroom, at=_at(classroom, DAY_2, 9))

    assert len(records) == 2
    assert _flagged(records) == set()


def test_the_flag_uses_the_limit_in_force_when_the_entry_opened(client):
    """Raising the limit later does not clear a flag; lowering it does not add one."""
    classroom = initialize("chemistry_p1", client.application)
    over, under = classroom.students[0], classroom.students[1]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))
    _session(classroom, over, _at(classroom, DAY_1, 9), _at(classroom, DAY_1, 10, 30))

    _set_daily_limit(classroom, hours=4, at=_at(classroom, DAY_2, 7))
    _session(classroom, under, _at(classroom, DAY_2, 9), _at(classroom, DAY_2, 11))

    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_3, 7))

    records = _history(client, classroom, at=_at(classroom, DAY_3, 12))

    over_out = _timeline(classroom, over)[-1]
    assert _flagged(records) == {over_out.id}
    assert records[over_out.id]["daily_limit_seconds"] == ONE_HOUR
    assert records[over_out.id]["day_total_seconds"] == 90 * 60


def test_sessions_on_different_class_days_are_not_summed(client):
    """Either side of class-local midnight is two days, even when UTC says one."""
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    assert classroom.economy.class_timezone == "America/Los_Angeles"
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))

    late_start, late_end = _at(classroom, DAY_1, 23), _at(classroom, DAY_1, 23, 50)
    early_start, early_end = _at(classroom, DAY_2, 0, 10), _at(classroom, DAY_2, 1)
    # 100 minutes inside two hours: summed as one day they would pass the limit.
    assert temporal.seconds_between(late_start, early_end) == 2 * ONE_HOUR
    assert temporal.class_date_of(late_start, classroom.class_id) == DAY_1
    assert temporal.class_date_of(early_start, classroom.class_id) == DAY_2
    _session(classroom, student, late_start, late_end)
    _session(classroom, student, early_start, early_end)

    records = _history(client, classroom, at=_at(classroom, DAY_2, 9))

    assert len(records) == 4
    assert _flagged(records) == set()


def test_INV_ARC_007__the_history_read_writes_nothing_even_for_a_session_the_scheduler_missed(client):
    """A stale open session is flagged on its tap-in and left open: the teacher decides."""
    classroom = initialize("chemistry_p1", client.application)
    student = classroom.students[0]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))
    _tap(classroom, student, at=_at(classroom, DAY_1, 9))
    _tap(classroom, student, at=_at(classroom, DAY_1, 11), status="inactive",
         reason_code=AttendanceReasonCode.HALL_PASS, hall_pass_id="stale-pass")
    # Back from the pass and never tapped out; the scheduler never ran.
    _tap(classroom, student, at=_at(classroom, DAY_1, 12), hall_pass_id="stale-pass")

    def snapshot():
        db.session.expire_all()
        return [
            (r.id, r.status, r.timestamp, r.reason_code, r.mechanism, r.actor_seat_id)
            for r in AttendanceSession.query.filter_by(class_id=classroom.class_id)
            .order_by(AttendanceSession.id.asc())
        ]

    before = snapshot()
    total_before = db.session.query(AttendanceSession).count()

    records = _history(client, classroom, at=_at(classroom, DAY_3, 9))

    assert snapshot() == before
    assert db.session.query(AttendanceSession).count() == total_before
    _, first_out, stale_in = _timeline(classroom, student)
    assert _flagged(records) == {first_out.id, stale_in.id}
    assert records[first_out.id]["day_total_seconds"] == 2 * ONE_HOUR
    # The stale session counts to the end of its own day, 12:00 to midnight.
    assert records[stale_in.id]["day_total_seconds"] == 14 * ONE_HOUR
    assert records[stale_in.id]["daily_limit_seconds"] == ONE_HOUR


def test_the_replay_reads_the_class_a_fixed_number_of_times_however_long_the_history(client):
    """Each replayed interval resolves the class timezone; those reads must not each query."""
    from datetime import timedelta

    from sqlalchemy import event

    from app.services.attendance_service import find_daily_limit_excess

    classroom = initialize("chemistry_p1", client.application)
    short_student, long_student = classroom.students[0], classroom.students[1]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))
    for student, days in ((short_student, 2), (long_student, 12)):
        for offset in range(days):
            day = DAY_1 + timedelta(days=offset)
            _session(classroom, student, _at(classroom, day, 9), _at(classroom, day, 9, 30))
    class_id = classroom.class_id
    review_at = _at(classroom, DAY_1 + timedelta(days=20), 9)
    readers = {
        days: (student.seat.id, _student_ctx(classroom, student))
        for student, days in ((short_student, 2), (long_student, 12))
    }
    db.session.commit()

    def class_reads(days):
        seat_id, ctx = readers[days]
        db.session.expunge_all()  # a fresh request starts with nothing in the identity map
        statements = []

        def record(conn, cursor, statement, *args):
            statements.append(statement)

        event.listen(db.engine, "before_cursor_execute", record)
        try:
            with temporal.pinned_clock(review_at):
                find_daily_limit_excess([seat_id], class_id, ctx=ctx)
        finally:
            event.remove(db.engine, "before_cursor_execute", record)
        return sum("FROM classes" in statement for statement in statements)

    assert class_reads(12) == class_reads(2)
