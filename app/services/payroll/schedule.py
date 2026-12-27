"""The next payroll date, derived and never stored (DOM-PROD-001 §XV.5).

Operator ruling 2026-09-30: the next payroll date comes from ``payroll_settings``
and ``payroll_event`` alone. It is one of

    first_pay_date                              no SYSTEM payroll run yet
    first_pay_date + frequency                  the last SYSTEM run was on first_pay_date
    last SYSTEM payroll occurrence + frequency  otherwise

and all three fall out of :func:`derive_next_payroll_date`: the second is the
third with the first scheduled run as its anchor. Only ``payroll`` events with
``mechanism = SYSTEM`` anchor the schedule. A teacher's run (``TEACHER``), a
``manual_credit`` — including a platform-computed correction recorded as
``SYSTEM`` — and a ``reversal`` never move it.

The anchor is the *scheduled occurrence* a SYSTEM run settled, which the run
records in its events' ``summary_json`` (``SCHEDULED_OCCURRENCE_KEY``); a run's
wall-clock ``recorded_at`` is used only for an event that predates that record.
Anchoring on the occurrence is what keeps paydays from drifting when the hourly
job runs late.

Every payday is a boundary of one recurrence anchored on ``first_pay_date``
(SPEC-TIME-001 §IX.12, ``anchored_recurrence_boundary``). Boundary ``n`` is
computed from the anchor and ``n`` alone, never from the previous boundary, so
nothing drifts: a monthly schedule anchored on Jan 31 runs 1/31 → 3/1 → 3/31 →
5/1 → 5/31 … (``overflow = roll_forward``), and weekly paydays stay on
class-local midnight across DST. The next payroll date is the first boundary
strictly after the last SYSTEM occurrence — or boundary 0 when the schedule has
never run — which is where the three forms above come from.

``pay_schedule_type`` is the whole cadence: ``weekly`` (every week),
``biweekly`` (every second week) or ``monthly`` (calendar month, rolled
forward). Pay frequency is derived from it, never stored as a number of days
(operator ruling 2026-09-30), so there is nothing that can drift from it.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date, datetime
from types import SimpleNamespace

from app.extensions import db
from app.models import PayrollEvent
from app.services.tlcp import class_log_ref
from app.services.payroll.settings import (
    classes_with_payroll_settings,
    current_payroll_setting,
    payroll_setting_history,
    payroll_setting_effective_at,
)
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)

logger = logging.getLogger(__name__)

SCHEDULED_OCCURRENCE_KEY = "scheduled_occurrence"

# Roll a month-end anchor forward, never clamp it back (owner ruling; the same
# overflow insurance coverage uses, SPEC-TIME-001 §IX.12).
PAYROLL_MONTHLY_OVERFLOW = "roll_forward"

# Bounds the search for the first boundary after an instant; a class would need
# to have missed thousands of paydays to reach it.
_MAX_BOUNDARY_STEPS = 10_000


@dataclass(frozen=True)
class PayCadence:
    """How boundary ``n`` of a payroll schedule is computed from its anchor:
    ``unit`` is an ``anchored_recurrence_boundary`` cadence (``week`` or
    ``month``), stepped ``step`` indexes per payday."""

    unit: str
    step: int


_CADENCES = {
    'weekly': PayCadence('week', 1),
    'biweekly': PayCadence('week', 2),
    'monthly': PayCadence('month', 1),
}
PAY_SCHEDULE_TYPES = tuple(_CADENCES)


def pay_cadence(pay_schedule_type: str) -> PayCadence:
    """The cadence ``pay_schedule_type`` names (weekly, biweekly or monthly)."""
    try:
        return _CADENCES[(pay_schedule_type or "").strip().lower()]
    except KeyError:
        raise ValueError(
            f"Unsupported pay schedule {pay_schedule_type!r}; "
            "payroll runs weekly, biweekly or monthly."
        ) from None


def _class_ctx(class_id: str):
    return SimpleNamespace(class_id=class_id)


def schedule_boundary(class_id: str, anchor: date, cadence: PayCadence, n: int, *, at=None) -> datetime:
    """Payday ``n`` (``n >= 0``) of the schedule: class-local midnight, in UTC.

    Computed from the anchor and ``n`` only (SPEC-TIME-001 §IX.12), never from
    payday ``n - 1``. The answer does not depend on ``at``, the instant of a
    command that must not read the clock again.
    """
    extra = {"overflow": PAYROLL_MONTHLY_OVERFLOW} if cadence.unit == "month" else {}
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="anchored_recurrence_boundary",
        anchor_date=anchor,
        cadence=cadence.unit,
        index=cadence.step * n,
        reference_time_utc=at,
        **extra,
    ).boundary_start_utc


def _index_estimate(class_id: str, anchor: date, cadence: PayCadence, instant) -> int:
    """A payday index at or before the first boundary after ``instant``."""
    if cadence.unit == "month":
        local_day = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="current_evaluation_day",
            reference_time_utc=instant,
        ).evaluation_date
        months = (local_day.year - anchor.year) * 12 + (local_day.month - anchor.month)
        return max(0, months // cadence.step - 1)
    weeks = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="calendar_days_between",
        start=schedule_boundary(class_id, anchor, cadence, 0, at=instant),
        end=instant,
        reference_time_utc=instant,
    ).calendar_days // 7
    return max(0, weeks // cadence.step - 1)


def _first_index_after(class_id: str, anchor: date, cadence: PayCadence, instant) -> int:
    """The index of the first payday strictly after ``instant``."""
    n = _index_estimate(class_id, anchor, cadence, instant)
    for _ in range(_MAX_BOUNDARY_STEPS):
        if canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="later_than",
            candidate=schedule_boundary(class_id, anchor, cadence, n, at=instant),
            reference=instant,
            reference_time_utc=instant,
        ).is_later:
            return n
        n += 1
    raise ValueError(f"No payroll boundary found after {instant} for class {class_id}.")


def first_boundary_after(class_id: str, anchor: date, cadence: PayCadence, instant) -> datetime:
    """The first payday strictly after ``instant``."""
    return schedule_boundary(class_id, anchor, cadence, _first_index_after(class_id, anchor, cadence, instant))


def derive_next_payroll_date(
    *,
    class_id: str,
    first_pay_date,
    pay_schedule_type: str,
    last_system_occurrence,
) -> datetime:
    """The next payroll date (DOM-PROD-001 §XV.5). Reads nothing but the class's
    timezone (through the resolver).

    Boundary 0 (``first_pay_date``) until the schedule has run — whether still
    ahead or already arrived, in which case it is due — then the first anchored
    boundary strictly after the last SYSTEM occurrence. A manual run is not an
    input, so it cannot move the date.
    """
    cadence = pay_cadence(pay_schedule_type)
    anchor = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_evaluation_day",
        reference_time_utc=first_pay_date,
    ).evaluation_date
    if last_system_occurrence is None:
        return schedule_boundary(class_id, anchor, cadence, 0)
    return first_boundary_after(class_id, anchor, cadence, last_system_occurrence)


def pay_period_containing(class_id: str, instant) -> tuple[datetime, datetime] | None:
    """The period ``[start, end)`` that contains ``instant``, or None when no
    setting is in force then (DOM-JOB-001 §VII.2).

    From the setting's first payday a period runs between two anchored paydays.
    Before it, periods step forward from the setting's effective date by the same
    cadence, the last one ending at the first payday. No period reaches outside
    the time its setting is in force, so consecutive periods cover the class's
    time without gap or overlap. A payroll run is not an input.
    """
    ctx = _class_ctx(class_id)

    def local_date(timestamp) -> date:
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="current_evaluation_day",
            reference_time_utc=timestamp,
        ).evaluation_date

    def is_later(candidate, reference) -> bool:
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="later_than",
            candidate=candidate,
            reference=reference,
            reference_time_utc=instant,
        ).is_later

    # One read supplies both the setting and its successor: a change committed
    # between two reads could end the period before ``instant``.
    setting, successor_date = None, None
    for row in payroll_setting_history(class_id):
        if not is_later(row.effective_date, instant):
            setting = row
            break
        successor_date = row.effective_date
    if setting is None:
        return None

    cadence = pay_cadence(setting.pay_schedule_type)
    anchor = local_date(setting.first_pay_date)
    limits = [successor_date]
    first_payday = schedule_boundary(class_id, anchor, cadence, 0, at=instant)
    if is_later(first_payday, instant):
        anchor = local_date(setting.effective_date)
        limits.append(first_payday)

    n = _first_index_after(class_id, anchor, cadence, instant)
    # The anchor is at or before ``instant``, so a boundary precedes it (n >= 1).
    start = schedule_boundary(class_id, anchor, cadence, n - 1, at=instant)
    end = schedule_boundary(class_id, anchor, cadence, n, at=instant)
    if is_later(setting.effective_date, start):
        start = setting.effective_date
    for limit in limits:
        if limit is not None and is_later(end, limit):
            end = limit
    return start, end


def class_timezone_name(class_id: str) -> str:
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_time",
    ).temporal_authority


def last_system_payroll_occurrence(class_id: str, *, as_of=None) -> datetime | None:
    """The scheduled occurrence the class's last SYSTEM payroll run settled."""
    query = PayrollEvent.query.filter(
        PayrollEvent.class_id == class_id,
        PayrollEvent.payroll_event_type == "payroll",
        PayrollEvent.mechanism == "SYSTEM",
    )
    if as_of is not None:
        query = query.filter(PayrollEvent.recorded_at <= as_of)
    event = query.order_by(PayrollEvent.recorded_at.desc(), PayrollEvent.id.desc()).first()
    if event is None:
        return None
    recorded = (event.summary_json or {}).get(SCHEDULED_OCCURRENCE_KEY)
    if recorded:
        # Written by settlement as an offset-bearing UTC ISO string, so it parses aware.
        return datetime.fromisoformat(recorded)
    return event.recorded_at


def next_payroll_date(class_id: str, *, as_of=None) -> datetime | None:
    """The class's next payroll date as known at ``as_of`` (default now).

    ``first_pay_date`` and the frequency come from the setting in force at
    ``as_of``; a pending setting shapes the schedule only once it is in force.
    """
    if as_of is None:
        as_of = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="current_time",
        ).canonical_now_utc
    setting = current_payroll_setting(class_id, as_of=as_of)
    if setting is None:
        return None
    return derive_next_payroll_date(
        class_id=class_id,
        first_pay_date=setting.first_pay_date,
        pay_schedule_type=setting.pay_schedule_type,
        last_system_occurrence=last_system_payroll_occurrence(class_id, as_of=as_of),
    )


def next_payroll_boundary_after(class_id: str, instant) -> datetime | None:
    """The first payroll boundary strictly after ``instant``.

    Normally the next payroll date itself. If that date has already passed but
    its scheduled run has not happened yet, the overdue date already closed the
    cycle ``instant`` falls in, so the boundary is the one after it.
    """
    boundary = next_payroll_date(class_id, as_of=instant)
    if boundary is None or canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="later_than",
        candidate=boundary,
        reference=instant,
    ).is_later:
        return boundary
    setting = current_payroll_setting(class_id, as_of=instant)
    cadence = pay_cadence(setting.pay_schedule_type)
    anchor = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_evaluation_day",
        reference_time_utc=setting.first_pay_date,
    ).evaluation_date
    return first_boundary_after(class_id, anchor, cadence, instant)


def effective_date_for_new_setting(class_id: str, recorded_at) -> datetime:
    """When a setting saved at ``recorded_at`` takes effect (DOM-CLASS-003 §VII).

    The class's first setting is in force at once. A later one waits for the next
    payroll boundary so it never reprices the open cycle.
    """
    if payroll_setting_effective_at(class_id, recorded_at) is None:
        return recorded_at
    return next_payroll_boundary_after(class_id, recorded_at)


def due_payroll_occurrences(*, now=None) -> list[tuple[str, datetime]]:
    """``(class_id, scheduled_occurrence)`` for every class whose payroll is due.

    Pure read for the automatic-payroll job: due means the derived next payroll
    date is at or before ``now``.

    Each class is derived on its own: a class whose date cannot be derived (no
    boundary within ``_MAX_BOUNDARY_STEPS``, an unreadable ``summary_json``, a
    failed read) is logged and left out, so it cannot keep any other class from
    being paid. The read runs under a SAVEPOINT so a database error in one class
    leaves the session usable for the next.
    """
    if now is None:
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    due = []
    for class_id in classes_with_payroll_settings():
        try:
            with db.session.begin_nested():
                occurrence = next_payroll_date(class_id, as_of=now)
                is_due = occurrence is not None and not canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=_class_ctx(class_id),
                    primitive="later_than",
                    candidate=occurrence,
                    reference=now,
                ).is_later
        except Exception:
            logger.exception("Could not derive the next payroll date for class %s; skipping it", class_log_ref(class_id))
            continue
        if is_due:
            due.append((class_id, occurrence))
    return due
