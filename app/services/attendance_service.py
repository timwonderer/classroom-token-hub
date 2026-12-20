from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import event

from app.extensions import db
from app.models import (
    AttendanceIntervalInvalidation,
    AttendanceReasonCode,
    AttendanceSession,
    HallPassLog,
    PayrollEvent,
    Seat,
)
from app.services.hall_pass_request_queue import list_open_hall_pass_requests
from app.services.hall_pass_status_service import (
    HALL_PASS_STATUS_RETURNED,
    before_current_class_day,
    hall_pass_revoked,
    resolve_hall_pass_lifecycle_status,
)
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    TemporalResolutionError,
    canonical_temporal_resolver,
)


def is_live_session(ctx, row, *, reference_time_utc=None) -> bool:
    """Whether ``row`` is an open session: no active state passes the day boundary,
    so a prior day's ``active`` row is over whether or not the sweep has closed it."""
    return (
        row is not None
        and row.status == "active"
        and not before_current_class_day(ctx, row.timestamp, reference_time_utc=reference_time_utc)
    )


def _canonical_seat_rows(seat_id, class_id):
    """One seat's full canonical row history, memoized for this request only.

    Several readers in this module ran the identical unbounded query --
    ``filter(target_seat_id=X, class_id=Y).order_by(timestamp asc, id asc)``
    -- independently of each other: the interval projection, both day-bounded
    worked-seconds readings, and the status snapshot. One status poll
    (``/api/student-status``, polled roughly every 10 seconds per open tab)
    ran it three or four times over (audit O4).

    Caching it for the lifetime of one request is correct only because the
    sole writer of this table, ``record_attendance_session_command``, drops
    this same cache entry immediately after it flushes a new row for the
    scope it just wrote (see :func:`invalidate_canonical_seat_rows_cache`).
    Outside a request (a scheduled job's ``app.app_context()``, a direct
    service call in a test with no request context) nothing is cached and
    every call queries fresh, exactly as before this change.
    """
    from flask import g, has_request_context

    key = (seat_id, class_id)
    cache = None
    if has_request_context():
        cache = g.setdefault("_attendance_canonical_rows_cache", {})
        if key in cache:
            return cache[key]

    with db.session.no_autoflush:
        rows = (
            AttendanceSession.query.filter(
                AttendanceSession.target_seat_id == seat_id,
                AttendanceSession.class_id == class_id,
            )
            .order_by(AttendanceSession.timestamp.asc(), AttendanceSession.id.asc())
            .all()
        )

    if cache is not None:
        cache[key] = rows
    return rows


def invalidate_canonical_seat_rows_cache(seat_id, class_id):
    """Drop the per-request cache for this scope; call after writing a new row.

    A no-op outside a request context, where nothing is cached in the first
    place.
    """
    from flask import g, has_request_context

    if not has_request_context():
        return
    cache = getattr(g, "_attendance_canonical_rows_cache", None)
    if cache is not None:
        cache.pop((seat_id, class_id), None)


@event.listens_for(db.session, "after_flush")
def _invalidate_attendance_cache_on_any_flush(session, flush_context):
    """Backstop invalidation: catch every write path, not just the one writer.

    ``record_attendance_session_command`` invalidates its own scope directly
    after it flushes. This listener exists for everything else that puts an
    ``AttendanceSession`` row on the session -- in particular, test fixtures
    across the suite construct rows directly (bypassing the FEAT writer, on
    purpose, to produce timelines the writer would normalise) -- so a request
    that reads through more than one of those direct writes can never observe
    a snapshot from before the earlier one.
    """
    changed = set(session.new) | set(session.dirty)
    if not changed:
        return
    scopes = {
        (row.target_seat_id, row.class_id)
        for row in changed
        if isinstance(row, AttendanceSession)
    }
    for seat_id, class_id in scopes:
        invalidate_canonical_seat_rows_cache(seat_id, class_id)


@event.listens_for(db.session, "after_rollback")
def _clear_attendance_cache_on_rollback(session):
    """A flush is visible to later queries in the same transaction, so the
    after_flush listener above can populate the cache with rows a rollback
    then discards. There is no per-scope record of what a rollback undoes,
    so clear the whole per-request cache rather than risk leaving a stale
    entry behind.
    """
    from flask import g, has_request_context

    if not has_request_context():
        return
    cache = getattr(g, "_attendance_canonical_rows_cache", None)
    if cache is not None:
        cache.clear()


def get_attendance_session_counts_by_seat(
    class_id: str, window_start, window_end
) -> dict[int, int]:
    """Map ``target_seat_id`` → count of attendance sessions in ``[start, end)``.

    Read-only DOM-PROD-001 surface consumed by the Interpretation domain
    (SPEC-ITR-001 §5.3). ``AttendanceSession`` is the authoritative participation
    fact; Ledger is never consulted for participation (INV-ITR-016). Only seats
    with ≥1 session appear in the mapping — the caller supplies the enrolled
    population and treats absent seats as zero. Scoped by ``class_id`` and the
    half-open completed-cycle window.
    """
    if not class_id or window_start is None or window_end is None:
        return {}
    rows = (
        AttendanceSession.query
        .with_entities(
            AttendanceSession.target_seat_id,
            db.func.count(AttendanceSession.id),
        )
        .filter(
            AttendanceSession.class_id == class_id,
            AttendanceSession.timestamp >= window_start,
            AttendanceSession.timestamp < window_end,
        )
        .group_by(AttendanceSession.target_seat_id)
        .all()
    )
    return {seat_id: int(count) for seat_id, count in rows if seat_id is not None}


def class_has_claimed_student_work(class_id: str) -> bool:
    """Whether any claimed student seat of ``class_id`` has work (DOM-PROD-001 §XIII.7).

    Work is a Start Work session, open or already completed. Every session
    opens with an ``active`` row, so one such row answers both cases; elapsed
    duration plays no part. Only seats claimed *now* count: work kept on a seat
    that was later unclaimed is retained but never displayed (DOM-IDEN-002 §VIII,
    "Participation and Visibility of an Unclaimed Seat", items 2 and 4).
    Read-only and scoped by ``class_id``.
    """
    if not class_id:
        return False
    return db.session.query(
        AttendanceSession.query
        .join(Seat, Seat.id == AttendanceSession.target_seat_id)
        .filter(
            AttendanceSession.class_id == class_id,
            AttendanceSession.status == "active",
            Seat.class_id == class_id,
            Seat.role == "student",
            Seat.user_id.isnot(None),
        )
        .exists()
    ).scalar()


def _pair_active_intervals(rows, *, end_boundary, start_boundary=None):
    intervals = []
    active_start = None
    for row in rows:
        timestamp = row.timestamp
        if row.status == "active":
            active_start = timestamp
            continue
        if row.status == "inactive" and active_start is not None:
            interval_start = active_start
            interval_end = timestamp
            if start_boundary and not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=interval_end, reference=start_boundary).is_later:
                active_start = None
                continue
            # A session belongs wholly to the day it opened on, as it does for payroll.
            if start_boundary and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=interval_start, reference=start_boundary).is_earlier:
                active_start = None
                continue
            if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=interval_end, reference=end_boundary).is_later:
                interval_end = end_boundary
            if not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=interval_end, reference=interval_start).is_earlier:
                intervals.append((interval_start, interval_end))
            active_start = None
    if active_start is not None:
        interval_start = active_start
        interval_end = end_boundary
        opened_earlier = start_boundary and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=interval_start, reference=start_boundary).is_earlier
        if not opened_earlier and not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=interval_end, reference=interval_start).is_earlier:
            intervals.append((interval_start, interval_end))
    return intervals


def _derive_hall_pass_state(seat_id: int, class_id: str, *, ctx):
    """Return the latest non-returned hall-pass display state for a seat/class."""
    pending_requests = [
        request for request in list_open_hall_pass_requests(ctx)
        if request.requested_by_seat_id == seat_id
    ]
    if pending_requests:
        latest_pending = pending_requests[-1]
        return {
            "id": latest_pending.request_id,
            "status": "pending",
            "reason": latest_pending.destination,
        }

    latest_pass = HallPassLog.query.filter_by(
        requested_by_seat_id=seat_id,
        class_id=class_id,
    ).order_by(HallPassLog.timestamp.desc(), HallPassLog.id.desc()).first()
    if latest_pass is None:
        return None

    lifecycle = resolve_hall_pass_lifecycle_status(
        class_id=class_id, seat_id=seat_id, hall_pass_id=latest_pass.hall_pass_id,
    )
    if lifecycle.status == HALL_PASS_STATUS_RETURNED:
        return None
    # A pass ends with the day it left on, whether or not the sweep has run yet.
    if lifecycle.left_row is not None and before_current_class_day(ctx, lifecycle.left_row.timestamp):
        return None
    if hall_pass_revoked(ctx, latest_pass, lifecycle):
        return None
    return {
        "id": latest_pass.id,
        "status": lifecycle.status,
        "reason": latest_pass.destination,
    }


# Stamped into ``payroll_event.summary_json["settlement_rule"]`` by every
# attendance-derived payroll event settled under the closed-session rule. A
# ``payroll`` event without it was settled by the earlier rule, which paid the
# elapsed part of a still-open session; see ``_legacy_paid_through``.
CLOSED_SESSION_SETTLEMENT_RULE = "closed_sessions"


@dataclass(frozen=True)
class SeatPayrollAttendance:
    """What a seat's attendance timeline owes, as of one instant.

    ``payable_seconds`` is closed, unpaid work: exactly what a payroll run at that
    instant settles. ``in_progress_seconds`` is the still-open session, which no
    run pays until it closes. Their sum is everything not yet paid.
    """

    payable_seconds: int
    in_progress_seconds: int

    @property
    def unpaid_seconds(self) -> int:
        return self.payable_seconds + self.in_progress_seconds


@dataclass(frozen=True)
class AttendanceInterval:
    opening_event_id: int
    closing_event_id: int | None
    opened_at: object
    closed_at: object
    credited_seconds: int
    opening_mechanism: str
    closing_mechanism: str | None
    bounded_at_day_end: bool = False

    def __iter__(self):
        return iter((self.opened_at, self.closed_at))

    def as_evidence(self):
        if self.closing_event_id is None:
            raise ValueError("Settlement requires a persisted closing event.")
        return {"opening_event_id": self.opening_event_id,
                "closing_event_id": self.closing_event_id,
                # Frozen into payroll evidence and compared as text: always UTC.
                "opening_timestamp": canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION,
                    primitive="localize_timestamp", timestamp=self.opened_at).local_timestamp.isoformat(),
                "closing_timestamp": canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION,
                    primitive="localize_timestamp", timestamp=self.closed_at).local_timestamp.isoformat(),
                "credited_seconds": self.credited_seconds}


def list_attendance_interval_evidence(seat_id, class_id, *, ctx, as_of_utc=None, source_limit=None):
    """Pure PROD canonical pair projection; system closes are first-class evidence."""
    if ctx.class_id != class_id:
        raise ValueError("Attendance context does not authorize this class.")
    if as_of_utc is None:
        as_of_utc = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx, primitive="current_time").canonical_now_utc
    # Interval endpoints are carried in UTC whatever offset the driver returns.
    as_of_utc = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION,
        primitive="localize_timestamp", timestamp=as_of_utc).local_timestamp
    if source_limit is None:
        # The unbounded case is the one every other reader in this module also
        # runs; share the memoized fetch (audit O4) instead of a fresh query.
        rows = _canonical_seat_rows(seat_id, class_id)
    else:
        if type(source_limit) is not int or not 1 <= source_limit <= 2000:
            raise ValueError("INVALID_INPUT")
        query = AttendanceSession.query.filter_by(
            class_id=class_id, target_seat_id=seat_id
        ).order_by(
            AttendanceSession.timestamp.asc(), AttendanceSession.id.asc()
        ).limit(source_limit + 1)
        with db.session.no_autoflush:
            rows = query.all()
        if len(rows) > source_limit:
            raise ValueError("EVIDENCE_LIMIT_EXCEEDED")
    return tuple(rows), _pair_attendance_rows(rows, ctx=ctx, as_of_utc=as_of_utc)


def _pair_attendance_rows(rows, *, ctx, as_of_utc):
    """The canonical pairs of ``rows``, one seat's rows in timestamp order, as of ``as_of_utc`` (UTC)."""
    intervals, opening, opening_at, opening_day_end = [], None, None, None
    consumed_closings = set()
    for row in rows:
        if row.id in consumed_closings:
            continue
        timestamp = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION,
            primitive="localize_timestamp", timestamp=row.timestamp).local_timestamp
        if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=timestamp, reference=as_of_utc).is_later:
            break
        if row.status == "active":
            if opening is None:
                opening, opening_at = row, timestamp
                opening_day_end = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
                    primitive="evaluation_day_boundaries", reference_time_utc=timestamp).boundary_end_utc
            elif not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=timestamp, reference=opening_day_end).is_earlier:
                # An unrecorded day-end remains unproven; do not invent an ID.
                end = opening_day_end
                boundary_close = next((candidate for candidate in rows
                    if candidate.id not in consumed_closings and candidate.status == "inactive"
                    and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="same_instant", candidate=candidate.timestamp, reference=end).is_same
                    and candidate.mechanism == "system"
                    and candidate.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value), None)
                intervals.append(AttendanceInterval(opening.id, boundary_close.id if boundary_close else None,
                    opening_at, end,
                    elapsed_attendance_seconds(ctx, [(opening_at, end)]), opening.mechanism,
                    boundary_close.mechanism if boundary_close else None, bounded_at_day_end=True))
                if boundary_close is not None:
                    consumed_closings.add(boundary_close.id)
                opening, opening_at = row, timestamp
                opening_day_end = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
                    primitive="evaluation_day_boundaries", reference_time_utc=timestamp).boundary_end_utc
        elif row.status == "inactive" and opening is not None:
            start = opening_at
            if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=timestamp, reference=start).is_earlier or canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=timestamp, reference=opening_day_end).is_later:
                end = opening_day_end
                intervals.append(AttendanceInterval(opening.id, None, start, end,
                    elapsed_attendance_seconds(ctx, [(start, end)]), opening.mechanism, None,
                    bounded_at_day_end=True))
                opening = None
                continue
            intervals.append(AttendanceInterval(opening.id, row.id, start, timestamp,
                elapsed_attendance_seconds(ctx, [(start, timestamp)]), opening.mechanism, row.mechanism))
            opening = None
    if opening is not None:
        start = opening_at
        end = min(as_of_utc, opening_day_end)
        intervals.append(AttendanceInterval(opening.id, None, start, end,
            elapsed_attendance_seconds(ctx, [(start, end)]), opening.mechanism, None,
            bounded_at_day_end=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="same_instant", candidate=end, reference=opening_day_end).is_same))
    return tuple(intervals)


def list_attendance_intervals(seat_id, class_id, *, ctx, as_of_utc=None):
    """Pure canonical pairs from one scoped source snapshot."""
    return list_attendance_interval_evidence(seat_id, class_id, ctx=ctx, as_of_utc=as_of_utc)[1]


@dataclass(frozen=True)
class DailyLimitExcess:
    """An attendance entry whose class day had run past the daily limit by its end.

    ``day_total_seconds`` is the seat's recorded time that class day through the
    end of this entry's interval; ``daily_limit_seconds`` is the limit in force
    when the interval opened.
    """

    day_total_seconds: int
    daily_limit_seconds: int


def _class_days_window(ctx, timestamps):
    """``[start, end]`` covering, whole, every class day an interval paired with one of these rows opened on.

    An interval belongs to the class day it opened on, and a row closes an
    interval of its own day or, when it sits exactly on a day's first instant,
    of the day before (``_pair_attendance_rows`` accepts a close at the
    opening day's end). The end is inclusive for that reason too.
    """
    def day_bounds(instant):
        return canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
            primitive="evaluation_day_boundaries", reference_time_utc=instant)

    earliest, latest = min(timestamps), max(timestamps)
    start = day_bounds(earliest).boundary_start_utc
    if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="same_instant",
            candidate=earliest, reference=start).is_same:
        start = day_bounds(canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx, primitive="shift_timestamp", timestamp=start,
            elapsed_seconds=-1, reference_time_utc=earliest).shifted_timestamp_utc).boundary_start_utc
    return start, day_bounds(latest).boundary_end_utc


def find_daily_limit_excess(rows, class_id, *, ctx, as_of_utc=None) -> dict[int, DailyLimitExcess]:
    """Which of ``rows`` mark an interval whose class day passed the daily limit, keyed by row id. A pure read.

    DOM-PROD-001 §XI.1 and §XIII.10.

    ``rows`` are attendance rows of ``class_id`` the caller shows (one page of
    the teacher attendance log). The daily limit is cumulative across every
    session of a class-timezone day. For each seat, the recorded intervals are
    grouped by the class day they opened on and walked in order with a running
    total of recorded seconds. An interval is over the limit when that total,
    with it included, exceeds the limit in force at the interval's opening; a
    later limit, raised or lowered, does not change the answer. A class with no
    limit in force flags nothing.

    The interval is reported on its closing row, or on its opening row when it
    has none (a session still open, or a day end no row recorded). Nothing is
    closed or rewritten: an interval that ran long because the closing sweep
    missed its runs stays as recorded, and the teacher decides what to do.

    Only the class days those rows' intervals opened on are replayed, each from
    its first instant to its end, so every interval and running total is the
    one a replay of the seat's whole history gives: pairing that starts at a
    day's first instant ignores only what closes an earlier day's session. The
    rows are fetched in one query and never enter the per-request row cache,
    which holds whole histories only.
    """
    from sqlalchemy import and_, or_

    from app.services.payroll.settings import daily_limit_seconds_lookup

    if ctx.class_id != class_id:
        raise ValueError("Attendance context does not authorize this class.")
    timestamps = {}
    for row in rows:
        if row.target_seat_id and row.class_id == class_id:
            timestamps.setdefault(row.target_seat_id, []).append(row.timestamp)
    if not timestamps:
        return {}
    if as_of_utc is None:
        as_of_utc = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx, primitive="current_time").canonical_now_utc
    as_of_utc = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION,
        primitive="localize_timestamp", timestamp=as_of_utc).local_timestamp
    windows = {seat_id: _class_days_window(ctx, seat_times) for seat_id, seat_times in timestamps.items()}
    with db.session.no_autoflush:
        window_rows = (
            AttendanceSession.query.filter(
                AttendanceSession.class_id == class_id,
                or_(*(
                    and_(
                        AttendanceSession.target_seat_id == seat_id,
                        AttendanceSession.timestamp >= start,
                        AttendanceSession.timestamp <= end,
                    )
                    for seat_id, (start, end) in windows.items()
                )),
            )
            .order_by(AttendanceSession.timestamp.asc(), AttendanceSession.id.asc())
            .all()
        )
    by_seat = {seat_id: [] for seat_id in windows}
    for row in window_rows:
        by_seat[row.target_seat_id].append(row)
    limit_at = daily_limit_seconds_lookup(class_id)

    excess = {}
    for seat_id in sorted(by_seat):
        intervals = _pair_attendance_rows(by_seat[seat_id], ctx=ctx, as_of_utc=as_of_utc)
        day_totals = {}
        for interval in intervals:
            day_start = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
                canonical_execution_context=ctx, primitive="evaluation_day_boundaries",
                reference_time_utc=interval.opened_at).boundary_start_utc
            total = day_totals.get(day_start, 0) + interval.credited_seconds
            day_totals[day_start] = total
            if interval.credited_seconds <= 0:
                continue  # adds no time, so it cannot be what ran over
            limit = limit_at(interval.opened_at)
            if limit and total > limit:
                row_id = interval.closing_event_id or interval.opening_event_id
                excess[row_id] = DailyLimitExcess(day_total_seconds=total, daily_limit_seconds=int(limit))
    return excess


def lock_attendance_seat(seat_id, class_id):
    """Shared serialization point for all attendance and settlement writers."""
    seat = Seat.query.filter_by(id=seat_id, class_id=class_id).with_for_update().first()
    if seat is None:
        raise ValueError("Attendance target seat must belong to the canonical class.")
    return seat


def close_due_attendance_intervals(*, ctx, seat_id, as_of_utc):
    """PROD command: append due system closures within the caller's FEAT transaction."""
    from app.services.attendance_writer_service import record_attendance_session_command
    from app.services.payroll.settings import current_daily_limit_seconds
    # Seat-then-class (INV-LED-015, DOM-LED-001 §VII): a closure this call
    # appends is attributed to ctx.seat_id as actor_seat_id, so locking only
    # the target here -- ahead of knowing whether ctx.seat_id will ever be
    # locked -- fixes the target-before-actor half of the order regardless of
    # which id is smaller. Lock both ascending up front instead, matching the
    # ascending lock payroll now takes on its own actor and target (#1640);
    # callers that already hold both (the payroll/settlement call sites) just
    # re-acquire a lock they already have (Codex review on PR #1832).
    for sid in sorted({seat_id, ctx.seat_id}):
        lock_attendance_seat(sid, ctx.class_id)
    now = as_of_utc
    intervals = list_attendance_intervals(seat_id, ctx.class_id, ctx=ctx, as_of_utc=now)
    created = []
    for interval in intervals:
        if interval.closing_event_id is not None:
            continue
        limit = current_daily_limit_seconds(ctx.class_id, as_of=interval.opened_at)
        bounds = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx, primitive="evaluation_day_boundaries",
            reference_time_utc=interval.opened_at)
        due = bounds.boundary_end_utc
        if limit:
            # A session opened at the day's first instant has no earlier same-day window.
            window_open = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=interval.opened_at, reference=bounds.boundary_start_utc).is_later
            previous = sum(i.credited_seconds for i in intervals
                if i.closing_event_id is not None and window_open and canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION, primitive="between_boundaries", candidate=i.opened_at,
                    start_boundary=bounds.boundary_start_utc, end_boundary=interval.opened_at).is_between)
            remaining = max(0, int(limit) - previous)
            capped = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION,
                canonical_execution_context=ctx, primitive="shift_timestamp",
                timestamp=interval.opened_at, elapsed_seconds=remaining,
                reference_time_utc=now).shifted_timestamp_utc
            due = min(due, capped)
        if not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=due, reference=now).is_later:
            result = record_attendance_session_command(ctx=ctx, status="inactive", target_seat_id=seat_id,
                mechanism="system", reason_code=AttendanceReasonCode.DONE_FOR_DAY,
                reference_time_utc=due,
                idempotency_key=f"system-close:{interval.opening_event_id}:{due.isoformat()}")
            created.append(result.session)
    return tuple(created)


@dataclass(frozen=True)
class SeatPayrollIntervals:
    """The intervals behind :class:`SeatPayrollAttendance`, as of one instant.

    ``payable`` holds the closed, unpaid part of each session a run at that
    instant settles; each interval ends when its session closed, which is the
    instant that decides the setting that prices it (DOM-PROD-001 §XV.3).
    ``in_progress`` is the still-open session, if any. ``unprovable`` identifies
    historical overlaps excluded from estimates and blocked for settlement.
    """

    payable: tuple
    in_progress: tuple
    unprovable: tuple = ()


def calculate_seat_payroll_intervals(
    seat_id: int, class_id: str, *, ctx, as_of_utc=None
) -> SeatPayrollIntervals:
    """The single PROD reading of what a seat's attendance owes (DOM-PROD-001 §XV.11).

    A session is payable once it has closed after the seat's last ``payroll``
    event, and it is paid in full by the payroll window in which it closes. A
    still-open session is never payable. Every session is therefore paid exactly
    once and never split across windows. The payroll run and every unpaid-time
    preview read this function, so what a teacher is shown and what the run pays
    cannot diverge.
    """
    if not seat_id or not class_id:
        raise ValueError("calculate_seat_payroll_attendance requires seat_id and class_id.")
    if as_of_utc is None:
        as_of_utc = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="current_time",
        ).canonical_now_utc

    identified = list_attendance_intervals(seat_id, class_id, ctx=ctx, as_of_utc=as_of_utc)
    closed = [i for i in identified if i.closing_event_id is not None]
    in_progress = next((i for i in reversed(identified) if i.closing_event_id is None), None)

    payroll_events = (
        PayrollEvent.query.with_entities(PayrollEvent.recorded_at, PayrollEvent.summary_json)
        .filter(
            PayrollEvent.class_id == class_id,
            PayrollEvent.target_seat_id == seat_id,
            PayrollEvent.payroll_event_type == "payroll",
            PayrollEvent.recorded_at <= as_of_utc,
        )
        .all()
    )
    historical, settled_pairs, legacy_times = [], set(), []
    invalid_evidence = False
    pair_evidence = {(i.opening_event_id, i.closing_event_id): i.as_evidence()
        for i in closed}
    for event in payroll_events:
        summary = event.summary_json
        if not isinstance(summary, dict):
            invalid_evidence = True
            continue
        if type(summary.get("allocation_version")) is not int or summary.get("allocation_version") != 1:
            historical.append(event)
            if summary.get("settlement_rule") != CLOSED_SESSION_SETTLEMENT_RULE:
                legacy_times.append(event.recorded_at)
            continue
        try:
            shares = summary["pricing"]
            if not isinstance(shares, list) or not shares:
                raise ValueError("Missing frozen pricing shares.")
            for share in shares:
                sources = share["intervals"]
                if not isinstance(sources, list) or not sources:
                    raise ValueError("Invalid frozen membership.")
                # SPEC-TIME-001 1.3: the share sums exact durations and truncates once,
                # so it may exceed its separately truncated members by under a second each.
                if sum(i["credited_seconds"] for i in sources) != share["seconds"] and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="elapsed_duration", intervals=[
                        (datetime.fromisoformat(i["opening_timestamp"]), datetime.fromisoformat(i["closing_timestamp"]))
                        for i in sources]).elapsed_seconds != share["seconds"]:
                    raise ValueError("Invalid frozen membership.")
                for source in sources:
                    key = (source["opening_event_id"], source["closing_event_id"])
                    if key in settled_pairs or pair_evidence.get(key) != source:
                        raise ValueError("Unprovable frozen source pair.")
                    settled_pairs.add(key)
        except (KeyError, TypeError, ValueError, AttributeError, TemporalResolutionError):
            invalid_evidence = True
    paid_through = max((e.recorded_at for e in historical), default=None)
    if invalid_evidence:
        return SeatPayrollIntervals(payable=(), in_progress=(), unprovable=tuple(identified))

    invalidated_pairs = set(db.session.query(AttendanceIntervalInvalidation.opening_event_id, AttendanceIntervalInvalidation.closing_event_id).filter_by(class_id=class_id, target_seat_id=seat_id).all())
    payable, unprovable = [], []
    for interval in closed:
        start, end = interval
        if (interval.opening_event_id, interval.closing_event_id) in settled_pairs or (interval.opening_event_id, interval.closing_event_id) in invalidated_pairs:
            continue
        if paid_through is not None and not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=end, reference=paid_through).is_later:
            continue
        if any(canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=instant, reference=start).is_later and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=instant, reference=end).is_earlier for instant in legacy_times):
            unprovable.append(interval)
            continue
        if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=end, reference=start).is_later:
            payable.append(interval)

    open_intervals = []
    if in_progress is not None:
        start, end = in_progress
        if any(canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=instant, reference=start).is_later and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=instant, reference=end).is_earlier for instant in legacy_times):
            unprovable.append(in_progress)
            start = end
        if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=end, reference=start).is_later:
            open_intervals.append((start, end))

    return SeatPayrollIntervals(payable=tuple(payable), in_progress=tuple(open_intervals), unprovable=tuple(unprovable))


def elapsed_attendance_seconds(ctx, intervals) -> int:
    """Elapsed seconds across ``intervals`` under the canonical temporal resolver.

    No intervals is zero seconds; the resolver refuses an empty list.
    """
    intervals = list(intervals)
    if not intervals:
        return 0
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="elapsed_duration",
        intervals=intervals,
    ).elapsed_seconds


def calculate_seat_payroll_attendance(
    seat_id: int, class_id: str, *, ctx, as_of_utc=None
) -> SeatPayrollAttendance:
    """Seconds of :func:`calculate_seat_payroll_intervals`: payable and in progress."""
    intervals = calculate_seat_payroll_intervals(seat_id, class_id, ctx=ctx, as_of_utc=as_of_utc)
    return SeatPayrollAttendance(
        payable_seconds=elapsed_attendance_seconds(ctx, intervals.payable),
        in_progress_seconds=elapsed_attendance_seconds(ctx, intervals.in_progress),
    )


def calculate_unpaid_attendance_seconds(seat_id: int, class_id: str, *, ctx):
    """Everything not yet paid: closed unpaid work plus the open session."""
    return calculate_seat_payroll_attendance(seat_id, class_id, ctx=ctx).unpaid_seconds


def calculate_payable_attendance_seconds(seat_id: int, class_id: str, *, ctx, as_of_utc=None):
    """Closed unpaid work only: what a payroll run at ``as_of_utc`` settles."""
    return calculate_seat_payroll_attendance(
        seat_id, class_id, ctx=ctx, as_of_utc=as_of_utc
    ).payable_seconds


def calculate_worked_attendance_seconds_for_date(seat_id: int, class_id: str, evaluation_date, *, ctx):
    """Return authoritative worked seconds for one class-local date.

    PRODUCTIVITY consumers receive a duration only; they never interpret
    AttendanceSession rows or reason codes. Still-active sessions are clipped
    at the canonical now so a claim cannot count time that has not elapsed.
    """
    day_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
        evaluation_date=evaluation_date,
    )
    day_start_utc, day_end_utc = day_bounds.boundary_start_utc, day_bounds.boundary_end_utc
    now_evaluation = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_time",
    )
    end_boundary = min(day_end_utc, now_evaluation.canonical_now_utc)
    if not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=end_boundary, reference=day_start_utc).is_later:
        return 0
    canonical_rows = _canonical_seat_rows(seat_id, class_id)
    intervals = _pair_active_intervals(
        canonical_rows,
        start_boundary=day_start_utc,
        end_boundary=end_boundary,
    )
    return elapsed_attendance_seconds(ctx, intervals)


def calculate_worked_attendance_seconds_today(seat_id: int, class_id: str, *, ctx):
    """Return authoritative worked seconds for the CURRENT class-local day.

    Same day-bounded, now-clipped semantics as
    ``calculate_worked_attendance_seconds_for_date`` but anchored to the class's
    current evaluation day. This is the value the student UI labels "Time Today";
    it must never be the unbounded unpaid-since-payroll figure, which can span
    many days when payroll has not run.
    """
    day_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
    )
    day_start_utc, day_end_utc = day_bounds.boundary_start_utc, day_bounds.boundary_end_utc
    now_evaluation = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_time",
    )
    end_boundary = min(day_end_utc, now_evaluation.canonical_now_utc)
    if not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=end_boundary, reference=day_start_utc).is_later:
        return 0
    canonical_rows = _canonical_seat_rows(seat_id, class_id)
    intervals = _pair_active_intervals(
        canonical_rows,
        start_boundary=day_start_utc,
        end_boundary=end_boundary,
    )
    return elapsed_attendance_seconds(ctx, intervals)


def is_done_for_day(seat_id: int, class_id: str, *, ctx, reference_time_utc=None) -> bool:
    """Whether the seat has already recorded ``done_for_day`` in the current
    class-local day.

    A terminal state for the day (DOM-PROD-001): once true, a fresh
    ``start_work`` for this seat/class is refused server-side
    (``record_attendance_session_command``) until the next canonical day. The
    single computation shared by ``get_class_attendance_status`` (page render
    and the polling endpoint) and the tap route (``/api/tap``'s own response),
    which previously computed attendance facts independently and never
    surfaced this one at all.
    """
    day_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
        reference_time_utc=reference_time_utc,
    )
    day_start_utc, day_end_utc = day_bounds.boundary_start_utc, day_bounds.boundary_end_utc
    rows = AttendanceSession.query.filter(
        AttendanceSession.target_seat_id == seat_id,
        AttendanceSession.class_id == class_id,
        AttendanceSession.status == "inactive",
        AttendanceSession.reason_code == AttendanceReasonCode.DONE_FOR_DAY.value,
        AttendanceSession.timestamp >= day_start_utc,
        AttendanceSession.timestamp < day_end_utc,
    ).all()
    if not rows:
        return False
    if any(not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="same_instant", candidate=row.timestamp, reference=day_start_utc).is_same for row in rows):
        return True
    # The prior day's exact end is today's start. Its persisted closing event
    # belongs to the originating pair, not today's terminal state (§XV.7).
    # So does the hanging-pass closure, the only pair a system event opens.
    # Exclude only proven prior-day pairs; orphan/current-day closures still deny.
    prior_day_closings = {
        interval.closing_event_id
        for interval in list_attendance_intervals(
            seat_id, class_id, ctx=ctx, as_of_utc=day_start_utc
        )
        if interval.opening_mechanism == "system" or canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="earlier_than", candidate=interval.opened_at, reference=day_start_utc).is_earlier
    }
    return any(row.id not in prior_day_closings for row in rows)



def get_class_attendance_status(student, *, class_id: str, ctx=None):
    """Return PROD attendance facts for one canonical class scope."""
    if not class_id:
        raise ValueError("get_class_attendance_status requires class_id.")
    if ctx is None:
        raise ValueError("get_class_attendance_status requires CanonicalContext.")

    seat_id = getattr(ctx, "seat_id", None) or getattr(student, "id", None)
    if not seat_id:
        raise ValueError("get_class_attendance_status requires seat_id.")

    seat = Seat.query.filter(
        Seat.id == seat_id,
        Seat.class_id == class_id,
        Seat.role == 'student',
        Seat.claimed_at.isnot(None),
    ).first()
    if seat is None:
        raise ValueError("Seat is not claimed in the requested class scope.")

    rows = _canonical_seat_rows(seat.id, class_id)
    latest = rows[-1] if rows else None
    is_active = is_live_session(ctx, latest)

    done = is_done_for_day(seat.id, class_id, ctx=ctx)
    duration = calculate_unpaid_attendance_seconds(seat.id, class_id, ctx=ctx)
    # "Time Today" must be the day-bounded worked figure, not the unbounded
    # unpaid-since-payroll duration (which can span days if payroll has not run).
    duration_today = calculate_worked_attendance_seconds_today(
        seat.id, class_id, ctx=ctx
    )

    # Local import: app.services.payroll.pricing imports this module, so a
    # top-level import here would be circular.
    from app.services.payroll.pricing import estimate_unpaid_amount

    projected_pay = estimate_unpaid_amount(seat.id, class_id, ctx=ctx)

    return {
        "active": is_active,
        "done": done,
        "duration": duration,
        "duration_today": duration_today,
        "projected_pay": projected_pay,
        "hall_pass": _derive_hall_pass_state(seat.id, class_id, ctx=ctx),
    }
