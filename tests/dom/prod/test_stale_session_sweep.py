"""Regression: a session left open across a day boundary is closed on ITS day.

DOM-PROD-001 §312 requires every ``active`` session to terminate by end of day in
the canonical class timezone, with the ``inactive`` row "recorded using the same
date as the originating ``active`` entry". §314 separately requires a session that
reaches the configured daily limit to close at the limit.

``enforce_daily_limits_job`` implemented only §314, and it evaluated every open
session against *today's* day boundary — clamping the interval start with
``max(active_start, today_start)``. Two defects followed whenever the scheduler
missed a midnight (a stopped dev server, a restart, any outage spanning a day):

1. The prior day's session never received its end-of-day row at all. On the next
   run it was re-read as a session that began at today's 00:00, and the closing
   row was dated TODAY — which then trips the ``done_today`` gate in
   ``app/feats/prod.py`` and locks the student out of working today over a
   session opened yesterday.
2. A class with no configured daily limit was skipped entirely (``if not
   daily_limit: continue``), so §312 was never enforced for it by this job.

The job now evaluates each open session inside the canonical day of its own
``active`` row, and applies §312 whether or not a limit is configured.
"""

from __future__ import annotations

from datetime import timedelta, timezone
from uuid import uuid4

import pytest

from app import db, scheduled_tasks
from app.feats.base import FEATContext
from app.feats.prod import record_attendance_session
from app.models import AttendanceReasonCode, AttendanceSession, PayrollSettings
from app.scheduled_tasks import enforce_daily_limits_job
from app.services import attendance_writer_service, identity_service
from app.services.context_resolver import CanonicalContext
from app.services.payroll.settings import append_payroll_setting, current_payroll_setting
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)
from tests.helpers.classroom_initializer import initialize


def _teacher_ctx(classroom) -> CanonicalContext:
    """Canonical teacher context — the actor the sweep itself writes rows as."""
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


def _now_utc(classroom):
    """Canonical now for the class, per SPEC-TIME-001. Never ``datetime.now()``."""
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_teacher_ctx(classroom),
        primitive="current_time",
    ).canonical_now_utc


def _day_bounds(classroom, reference_time_utc):
    """Day start/end in the canonical class timezone around a given instant.

    Called with a BACKDATED reference in these tests: the whole defect was the
    job resolving these bounds against today instead of the session's own day.
    """
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_teacher_ctx(classroom),
        primitive="evaluation_day_boundaries",
        reference_time_utc=reference_time_utc,
    )


def _stale_tap_in_at(classroom):
    """Noon, class time, two days ago: a session the scheduler never closed.

    Anchored to the class day rather than ``now - 2 days`` so the result does not
    depend on the hour the suite runs. Taken relative to now, a run in the last
    hour before class-local midnight put tap-in + a 1-hour limit past midnight,
    where §312's end of day correctly wins over §314's limit.
    """
    two_days_ago = _day_bounds(classroom, _now_utc(classroom) - timedelta(days=2))
    tap_in_at = two_days_ago.boundary_start_utc + timedelta(hours=12)
    assert tap_in_at < two_days_ago.boundary_end_utc - timedelta(hours=8)
    return tap_in_at


def _tap_in(classroom, seat, *, at):
    """Open an attendance session at ``at`` and leave it open (no tap-out)."""
    record_attendance_session(
        ctx=_teacher_ctx(classroom),
        target_seat_id=seat.id,
        actor_seat_id=classroom.teacher_seat.id,
        mechanism="teacher",
        status="active",
        idempotency_key=f"stale_sweep:active:{classroom.class_id}:{seat.id}",
        reference_time_utc=at,
    )
    db.session.commit()


def _configure_daily_limit(class_id, *, daily_limit_hours, idempotency_key, recorded_at):
    """Record the fixture policy before the work it is intended to govern."""
    current = current_payroll_setting(class_id)
    data = {field: getattr(current, field) for field in PayrollSettings.SETTING_FIELDS}
    data.update(max_time_per_day=daily_limit_hours, max_time_per_day_unit="hours", pay_rate=0.25)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=idempotency_key):
        append_payroll_setting(
            class_id=class_id, settings_data=data,
            effective_date=recorded_at, created_at=recorded_at,
        )
    db.session.commit()


def _aware(ts):
    """Coerce a naive DB timestamp to UTC-aware so it can be compared safely."""
    return ts.replace(tzinfo=timezone.utc) if ts.tzinfo is None else ts


def _closing_row(classroom, seat):
    """The EARLIEST inactive row for the seat, or None if the sweep left it open.

    Ordered ascending so a test cannot pass by finding some later closure that
    happens to look right.
    """
    return (
        AttendanceSession.query.filter_by(
            target_seat_id=seat.id,
            class_id=classroom.class_id,
            status="inactive",
        )
        .order_by(AttendanceSession.timestamp.asc(), AttendanceSession.id.asc())
        .first()
    )


def test_DOM_PROD_001__stale_session_closes_at_its_own_day_end(client):
    """No daily limit configured — §312 still applies, unconditionally."""
    classroom = initialize("chemistry_p1", client.application)
    seat = classroom.students[0].seat

    # Tapped in two days ago and never tapped out: the scheduler was down.
    tap_in_at = _stale_tap_in_at(classroom)
    _tap_in(classroom, seat, at=tap_in_at)

    enforce_daily_limits_job()

    close_row = _closing_row(classroom, seat)
    assert close_row is not None, "a session open across a day boundary must be closed"
    assert close_row.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value
    assert close_row.mechanism == "system"
    # The TIMESTAMP is what discriminates §312 from §314 in the persisted record.
    # Both rules write reason_code = done_for_day (DOM-PROD-001 §312/§314), and
    # `AttendanceSession` has no `reason` column — the human-readable reason the
    # job builds reaches the log line only, never the row. So asserting the
    # closure instant is the only way to prove WHICH rule fired: §312 closes at
    # the end of the originating day, never at today's boundary.
    assert _aware(close_row.timestamp) == _day_bounds(classroom, tap_in_at).boundary_end_utc


def test_DOM_PROD_001__stale_session_limit_applies_within_its_own_day(client):
    """With a limit configured, §314's cap is measured from the real tap-in."""
    classroom = initialize("chemistry_p1", client.application)
    seat = classroom.students[0].seat
    daily_limit_hours = 1.0

    tap_in_at = _stale_tap_in_at(classroom)
    _configure_daily_limit(
        classroom.class_id,
        daily_limit_hours=daily_limit_hours,
        idempotency_key="stale_sweep:limit",
        recorded_at=tap_in_at - timedelta(seconds=1),
    )
    _tap_in(classroom, seat, at=tap_in_at)

    enforce_daily_limits_job()

    close_row = _closing_row(classroom, seat)
    assert close_row is not None
    assert close_row.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value
    assert close_row.mechanism == "system"
    # Both §312 and §314 apply here — the day is long over AND the limit was
    # reached — so this pins the precedence: the limit closes the session first.
    # The limit is measured from the actual tap-in, NOT from today's midnight,
    # and the instant is the only persisted evidence of which rule won.
    assert _aware(close_row.timestamp) == tap_in_at + timedelta(hours=daily_limit_hours)
    assert _aware(close_row.timestamp) < _day_bounds(classroom, tap_in_at).boundary_end_utc


def test_DOM_PROD_001__stale_closure_does_not_block_working_today(client):
    """The closing row must not land on today and trip the done_today gate."""
    classroom = initialize("chemistry_p1", client.application)
    seat = classroom.students[0].seat

    # A limit is configured so the §314 path is live: the pre-fix job reached it,
    # clamped the interval to TODAY's midnight, and dated the closure to today.
    tap_in_at = _stale_tap_in_at(classroom)
    _configure_daily_limit(
        classroom.class_id,
        daily_limit_hours=1.0,
        idempotency_key="stale_sweep:blocks_today",
        recorded_at=tap_in_at - timedelta(seconds=1),
    )
    _tap_in(classroom, seat, at=tap_in_at)

    enforce_daily_limits_job()

    now_utc = _now_utc(classroom)
    today = _day_bounds(classroom, now_utc)
    done_today = AttendanceSession.query.filter(
        AttendanceSession.target_seat_id == seat.id,
        AttendanceSession.class_id == classroom.class_id,
        AttendanceSession.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value,
        AttendanceSession.timestamp >= today.boundary_start_utc,
        AttendanceSession.timestamp < today.boundary_end_utc,
    ).count()
    assert done_today == 0, "yesterday's closure must not mark the student done today"

    # And the student can actually start work today.
    record_attendance_session(
        ctx=_teacher_ctx(classroom),
        target_seat_id=seat.id,
        actor_seat_id=classroom.teacher_seat.id,
        mechanism="teacher",
        status="active",
        idempotency_key=f"stale_sweep:today:{classroom.class_id}:{seat.id}",
        reference_time_utc=now_utc,
    )
    db.session.commit()


def _raw_attendance(classroom, seat, *, status, at):
    """Append one raw timeline row at an exact timestamp, bypassing the FEAT writer.

    Needed only to force two rows onto the identical ``timestamp`` so the test
    below can pin the tie-break: ``record_attendance_session`` (used by
    ``_tap_in``) always stamps ``now()``, which two calls never share.
    """
    with FEATContext(
        "FEAT-PROD-001", correlation_id=f"raw-att:{uuid4()}", idempotency_key=f"raw-att:{uuid4()}"
    ):
        row = AttendanceSession(
            target_seat_id=seat.id, class_id=classroom.class_id,
            actor_seat_id=classroom.teacher_seat.id, status=status,
            reason_code="start_work" if status == "active" else AttendanceReasonCode.DONE_FOR_DAY.value,
            timestamp=at,
        )
        db.session.add(row)
        db.session.flush()
    db.session.commit()
    return row


def test_DOM_PROD_001__equal_timestamp_tie_breaks_on_the_higher_id(client):
    """``latest_per_seat`` orders by ``(timestamp desc, id desc)`` (O2's window
    function, app/scheduled_tasks.py). Two rows at the exact same instant are a
    real possibility (e.g. a corrective write replayed at the original time),
    and without the ``id`` tiebreak the window function's choice of "latest" row
    is undefined on a timestamp tie. Insert ``inactive`` then ``active`` at one
    shared instant — the higher id (the ``active`` row) must win, so the stale,
    still-open session is swept per §312 exactly as if it were the sole row.
    """
    classroom = initialize("chemistry_p1", client.application)
    seat = classroom.students[0].seat

    tap_in_at = _stale_tap_in_at(classroom)
    _raw_attendance(classroom, seat, status="inactive", at=tap_in_at)
    active_row = _raw_attendance(classroom, seat, status="active", at=tap_in_at)
    assert active_row.id > AttendanceSession.query.filter_by(
        target_seat_id=seat.id, status="inactive",
    ).one().id, "the active row must be the HIGHER id for this to test the tiebreak"

    enforce_daily_limits_job()

    # Filtered to mechanism="system" (the sweep's own signature) so the row we
    # inserted ourselves above -- also status "inactive", same timestamp --
    # can never be mistaken for the sweep's output.
    close_row = (
        AttendanceSession.query.filter_by(
            target_seat_id=seat.id, class_id=classroom.class_id,
            status="inactive", mechanism="system",
        )
        .order_by(AttendanceSession.timestamp.asc(), AttendanceSession.id.asc())
        .first()
    )
    assert close_row is not None, (
        "the higher-id (active) row must win the timestamp tie, so the sweep "
        "must treat this seat as open and still close it at day end"
    )
    assert close_row.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value
    assert _aware(close_row.timestamp) == _day_bounds(classroom, tap_in_at).boundary_end_utc


def test_DOM_PROD_001__session_opened_today_and_under_limit_is_left_open(client):
    """The sweep must not close a live session that is still inside its own day."""
    classroom = initialize("chemistry_p1", client.application)
    seat = classroom.students[0].seat

    now_utc = _now_utc(classroom)
    # Anchored to today's boundary so the seed stays "earlier today" at any hour.
    tap_in_at = max(now_utc - timedelta(minutes=30), _day_bounds(classroom, now_utc).boundary_start_utc)
    _configure_daily_limit(
        classroom.class_id,
        daily_limit_hours=8.0,
        idempotency_key="stale_sweep:generous_limit",
        recorded_at=tap_in_at - timedelta(seconds=1),
    )
    _tap_in(classroom, seat, at=tap_in_at)

    enforce_daily_limits_job()

    assert _closing_row(classroom, seat) is None


def test_INV_ARC_004__one_class_failure_does_not_roll_back_another_classs_closure(client, monkeypatch):
    """S1-F5: the daily-limit closure commits per class."""
    failing = initialize("chemistry_p1", client.application)
    healthy = initialize("ap_csp_p3", client.application)
    for classroom in (failing, healthy):
        _tap_in(classroom, classroom.students[0].seat, at=_stale_tap_in_at(classroom))

    resolve = identity_service.resolve_teacher_seat_for_class

    def _resolve_or_fail(class_id):
        if class_id == failing.class_id:
            raise RuntimeError("injected class failure")
        return resolve(class_id)

    monkeypatch.setattr(identity_service, "resolve_teacher_seat_for_class", _resolve_or_fail)

    enforce_daily_limits_job()
    db.session.rollback()  # only what the job committed counts

    assert _closing_row(healthy, healthy.students[0].seat) is not None
    assert _closing_row(failing, failing.students[0].seat) is None


@pytest.mark.parametrize("failing_position", [0, 1], ids=["failing-first", "healthy-first"])
def test_INV_ARC_004__a_class_failing_after_a_closure_keeps_none_of_it(client, monkeypatch, failing_position):
    """S1-F5: a class that fails part-way keeps no closure; the other class keeps its own."""
    rooms = {
        room.class_id: room
        for room in (initialize(key, client.application) for key in ("chemistry_p1", "ap_csp_p3"))
    }
    for room in rooms.values():
        for student in room.students[:2]:
            _tap_in(room, student.seat, at=_stale_tap_in_at(room))

    close_hall_pass = attendance_writer_service.close_due_hanging_hall_pass
    processed = {}  # class_id -> seats reached, in the order the job takes the classes
    written = []

    def _fail_on_second_seat(*, ctx, seat_id, as_of_utc):
        seats = processed.setdefault(ctx.class_id, [])
        seats.append(seat_id)
        if list(processed).index(ctx.class_id) == failing_position and len(seats) == 2:
            room = rooms[ctx.class_id]
            first = next(s.seat for s in room.students if s.seat.id == seats[0])
            written.append(_closing_row(room, first) is not None)
            raise RuntimeError("injected seat failure")
        return close_hall_pass(ctx=ctx, seat_id=seat_id, as_of_utc=as_of_utc)

    def _unloggable(seat_id):
        # A seat failure is contained per seat; failing its log line fails the class.
        raise RuntimeError("injected class failure")

    monkeypatch.setattr(attendance_writer_service, "close_due_hanging_hall_pass", _fail_on_second_seat)
    monkeypatch.setattr(scheduled_tasks, "seat_log_ref", _unloggable)

    enforce_daily_limits_job()
    db.session.rollback()  # only what the job committed counts

    assert written == [True], "the failing class had written no closure when it failed"
    failing_id = list(processed)[failing_position]
    for class_id, room in rooms.items():
        closed = [_closing_row(room, s.seat) is not None for s in room.students[:2]]
        assert closed == [class_id != failing_id] * 2
