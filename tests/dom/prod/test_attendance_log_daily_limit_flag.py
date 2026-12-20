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
from app.services.attendance_service import find_daily_limit_excess, list_attendance_intervals
from app.services.context_resolver import CanonicalContext
from app.services.payroll.settings import (
    append_payroll_setting,
    current_daily_limit_seconds,
    current_payroll_setting,
)
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.classroom_initializer import initialize

DAY_1 = date(2027, 3, 2)
DAY_2 = date(2027, 3, 3)
DAY_3 = date(2027, 3, 4)
DAY_4 = date(2027, 3, 5)
DAY_5 = date(2027, 3, 6)
DAY_6 = date(2027, 3, 7)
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


# --- The log reads only the class days its page covers --------------------------------


def _record_directly(classroom, student, *, at, status, reason_code, mechanism):
    """A row as an earlier writer left it, bypassing today's start-tap rules."""
    with FEATContext("FEAT-PROD-001", idempotency_key=f"limit-flag:direct:{student.seat.id}:{at.isoformat()}"):
        db.session.add(AttendanceSession(
            target_seat_id=student.seat.id, class_id=classroom.class_id,
            actor_seat_id=classroom.teacher_seat.id if mechanism == "system" else student.seat.id,
            status=status, reason_code=reason_code, mechanism=mechanism, timestamp=at,
        ))
        db.session.flush()
    db.session.commit()


def _seed_varied_history(classroom):
    """Several class days for two seats, with every shape that crosses a day boundary.

    - DAY_1: three sessions passing the limit; and a return from a pass late that
      night, tapped out after class-local midnight (bounded at its own day's end,
      with no closing row, so flagged on its tap-in).
    - DAY_3: a stale session closed at exactly its day's end, as the start tap did
      before D-2; the closing row sits on DAY_4's first instant but belongs to DAY_3.
    - DAY_4: one session past the limit.
    - DAY_5: a session still open when the log is read on DAY_6.
    """
    a, b = classroom.students[0], classroom.students[1]
    _set_daily_limit(classroom, hours=1, at=_at(classroom, DAY_1, 7))
    _work_day(
        classroom, a,
        (_at(classroom, DAY_1, 9), _at(classroom, DAY_1, 9, 40)),
        (_at(classroom, DAY_1, 10), _at(classroom, DAY_1, 10, 30)),
        (_at(classroom, DAY_1, 11), _at(classroom, DAY_1, 11, 10)),
    )
    _tap(classroom, b, at=_at(classroom, DAY_1, 9))
    _tap(classroom, b, at=_at(classroom, DAY_1, 9, 50), status="inactive",
         reason_code=AttendanceReasonCode.HALL_PASS, hall_pass_id="late-pass")
    _tap(classroom, b, at=_at(classroom, DAY_1, 23), hall_pass_id="late-pass")
    _tap(classroom, b, at=_at(classroom, DAY_2, 0, 30), status="inactive")
    day_3_end = temporal.class_day_bounds(classroom.class_id, DAY_3)[1]
    _record_directly(classroom, a, at=_at(classroom, DAY_3, 12), status="active",
                     reason_code="start_work", mechanism="self")
    _record_directly(classroom, a, at=day_3_end, status="inactive",
                     reason_code="done_for_day", mechanism="system")
    _session(classroom, a, _at(classroom, DAY_4, 9), _at(classroom, DAY_4, 10, 30))
    _session(classroom, b, _at(classroom, DAY_4, 9), _at(classroom, DAY_4, 9, 30))
    _tap(classroom, b, at=_at(classroom, DAY_5, 9))
    return a, b, day_3_end


def _whole_history_excess(classroom, seat_id, *, as_of):
    """The flags as a replay of the seat's whole history gives them (the rule, unbounded)."""
    ctx = _student_ctx(classroom, next(s for s in classroom.students if s.seat.id == seat_id))
    totals, flags = {}, {}
    for interval in list_attendance_intervals(seat_id, classroom.class_id, ctx=ctx, as_of_utc=as_of):
        day = temporal.class_date_of(interval.opened_at, classroom.class_id)
        totals[day] = totals.get(day, 0) + interval.credited_seconds
        limit = current_daily_limit_seconds(classroom.class_id, as_of=interval.opened_at)
        if interval.credited_seconds > 0 and limit and totals[day] > limit:
            flags[interval.closing_event_id or interval.opening_event_id] = (totals[day], limit)
    return flags


def _log_order(classroom):
    return (
        AttendanceSession.query.filter_by(class_id=classroom.class_id)
        .order_by(AttendanceSession.timestamp.desc(), AttendanceSession.id.desc())
        .all()
    )


def test_every_page_of_the_log_flags_exactly_what_the_whole_history_flags(client):
    classroom = initialize("chemistry_p1", client.application)
    a, b, day_3_end = _seed_varied_history(classroom)
    as_of = _at(classroom, DAY_6, 9)
    expected = {}
    for student in (a, b):
        expected.update(_whole_history_excess(classroom, student.seat.id, as_of=as_of))
    rows = _log_order(classroom)
    boundary_close = next(r for r in rows if r.timestamp == day_3_end)
    # The shapes the bound has to get right are all flagged in the reference.
    assert boundary_close.id in expected
    assert expected[boundary_close.id] == (12 * ONE_HOUR, ONE_HOUR)
    assert len(expected) >= 4

    teacher_ctx = CanonicalContext(
        user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id, actor_role="teacher",
    )
    for page_size in range(1, len(rows) + 1):
        for offset in range(0, len(rows), page_size):
            page = rows[offset:offset + page_size]
            with temporal.pinned_clock(as_of):
                found = find_daily_limit_excess(page, classroom.class_id, ctx=teacher_ctx)
            got = {
                r.id: (found[r.id].day_total_seconds, found[r.id].daily_limit_seconds)
                for r in page if r.id in found
            }
            want = {r.id: expected[r.id] for r in page if r.id in expected}
            assert got == want, (page_size, offset)


def test_a_paged_history_flags_what_one_full_page_flags(client):
    classroom = initialize("chemistry_p1", client.application)
    _seed_varied_history(classroom)
    as_of = _at(classroom, DAY_6, 9)
    full = _history(client, classroom, at=as_of)
    assert _flagged(full)

    paged = {}
    with temporal.pinned_clock(as_of):
        login_teacher(client, classroom)
        page = 1
        while True:
            body = client.get(f"/api/attendance/history?page_size=2&page={page}").get_json()
            assert body["status"] == "success"
            paged.update({record["id"]: record for record in body["records"]})
            if page >= body["total_pages"]:
                break
            page += 1

    assert paged == full


def test_the_bounded_read_replays_only_the_pages_days_and_leaves_the_row_cache_whole(client, monkeypatch):
    """A page of one day replays that day alone; the row cache holds a whole history or nothing."""
    from flask import g

    from app.services import attendance_service

    classroom = initialize("chemistry_p1", client.application)
    a, _, _ = _seed_varied_history(classroom)
    as_of = _at(classroom, DAY_6, 9)
    ctx = _student_ctx(classroom, a)
    latest_day = [r for r in _log_order(classroom) if r.target_seat_id == a.seat.id][:2]
    assert {temporal.class_date_of(r.timestamp, classroom.class_id) for r in latest_day} == {DAY_4}

    replayed = []
    real_pair = attendance_service._pair_attendance_rows

    def spy(rows, **kwargs):
        replayed.extend(rows)
        return real_pair(rows, **kwargs)

    monkeypatch.setattr(attendance_service, "_pair_attendance_rows", spy)
    with client.application.test_request_context(), temporal.pinned_clock(as_of):
        found = find_daily_limit_excess(latest_day, classroom.class_id, ctx=ctx)
        assert (a.seat.id, classroom.class_id) not in g.get("_attendance_canonical_rows_cache", {})
        monkeypatch.setattr(attendance_service, "_pair_attendance_rows", real_pair)
        intervals = list_attendance_intervals(a.seat.id, classroom.class_id, ctx=ctx, as_of_utc=as_of)
    assert intervals == list_attendance_intervals(a.seat.id, classroom.class_id, ctx=ctx, as_of_utc=as_of)
    assert temporal.class_date_of(intervals[0].opened_at, classroom.class_id) == DAY_1
    # DAY_4's rows alone, the DAY_3 close on DAY_4's first instant among them.
    day_4_rows = [r for r in _log_order(classroom) if r.target_seat_id == a.seat.id
                  and temporal.class_date_of(r.timestamp, classroom.class_id) == DAY_4]
    assert len(day_4_rows) == 3
    assert sorted(r.id for r in replayed) == sorted(r.id for r in day_4_rows)
    assert set(found) == {latest_day[0].id}  # 09:00 to 10:30 against the one-hour limit
