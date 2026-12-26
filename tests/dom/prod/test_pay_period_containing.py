"""Allowance periods divide class time without gap or overlap (DOM-JOB-001 §VII.2).

Each history below is walked from the class's first setting: the period that
contains an instant must contain it, and the next period must start exactly
where it ends. That is the whole contract, so it is asserted on every step.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.extensions import db
from app.feats.base import FEATContext
from app.services.payroll.schedule import pay_period_containing
from app.services.payroll.settings import append_payroll_setting
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize


def _class_with(app, settings):
    """A class whose settings are ``(effective date, hour, first payday, schedule)``."""
    class_id = initialize("chemistry_p1", app, with_payroll_settings=False).class_id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"periods:{uuid4()}"):
        for effective, hour, first_payday, schedule in settings:
            at = temporal.class_wall_time(class_id, effective, hour)
            append_payroll_setting(
                class_id=class_id,
                settings_data={
                    "pay_rate": Decimal("1"),
                    "pay_schedule_type": schedule,
                    "first_pay_date": temporal.class_wall_time(class_id, first_payday, 0),
                },
                effective_date=at,
                created_at=at,
            )
    db.session.commit()
    return class_id


def _walk(class_id, start, steps):
    """The boundaries of ``steps`` consecutive periods, checking each period."""
    instant, boundaries = start, [start]
    for _ in range(steps):
        period = pay_period_containing(class_id, instant)
        # Half-open: the instant one period ends is the instant the next starts.
        assert period[0] == instant
        assert temporal.seconds_between(*period) > 0
        assert pay_period_containing(class_id, temporal.shifted(period[1], seconds=-1)) == period
        instant = period[1]
        boundaries.append(instant)
    return boundaries


HISTORIES = {
    # 58 days before the first payday: weekly steps, the last one two days long.
    "long_opening": (
        [(date(2027, 1, 4), 14, date(2027, 3, 3), "weekly")],
        [date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18), date(2027, 1, 25),
         date(2027, 2, 1), date(2027, 2, 8), date(2027, 2, 15), date(2027, 2, 22),
         date(2027, 3, 1), date(2027, 3, 3), date(2027, 3, 10), date(2027, 3, 17)],
    ),
    # The schedule started before the setting did: the first period is cut short.
    "first_payday_already_past": (
        [(date(2027, 1, 6), 9, date(2027, 1, 1), "weekly")],
        [date(2027, 1, 6), date(2027, 1, 8), date(2027, 1, 15), date(2027, 1, 22)],
    ),
    # The successor steps to its own first payday from its own effective date.
    "change_to_a_later_first_payday": (
        [(date(2027, 1, 4), 8, date(2027, 1, 8), "weekly"),
         (date(2027, 1, 22), 0, date(2027, 2, 12), "biweekly")],
        [date(2027, 1, 4), date(2027, 1, 8), date(2027, 1, 15), date(2027, 1, 22),
         date(2027, 2, 5), date(2027, 2, 12), date(2027, 2, 26)],
    ),
    # A successor that takes effect inside a period ends that period.
    "change_inside_a_period": (
        [(date(2027, 1, 1), 0, date(2027, 1, 1), "monthly"),
         (date(2027, 1, 20), 0, date(2027, 1, 20), "weekly")],
        [date(2027, 1, 1), date(2027, 1, 20), date(2027, 1, 27), date(2027, 2, 3)],
    ),
    "several_changes_in_a_row": (
        [(date(2027, 1, 1), 0, date(2027, 1, 1), "weekly"),
         (date(2027, 1, 8), 0, date(2027, 1, 10), "monthly"),
         (date(2027, 1, 10), 0, date(2027, 1, 31), "monthly"),
         (date(2027, 1, 31), 0, date(2027, 1, 31), "monthly")],
        [date(2027, 1, 1), date(2027, 1, 8), date(2027, 1, 10), date(2027, 1, 31),
         date(2027, 3, 1), date(2027, 3, 31)],
    ),
    # US DST starts Sun Mar 14 2027; boundaries stay on class-local midnight.
    "daylight_saving": (
        [(date(2027, 3, 1), 0, date(2027, 3, 22), "weekly")],
        [date(2027, 3, 1), date(2027, 3, 8), date(2027, 3, 15), date(2027, 3, 22), date(2027, 3, 29)],
    ),
}


@pytest.mark.parametrize("name", HISTORIES)
def test_periods_cover_class_time_without_gap_or_overlap(app, name):
    settings, expected = HISTORIES[name]
    class_id = _class_with(app, settings)
    start = temporal.class_wall_time(class_id, settings[0][0], settings[0][1])

    # Every boundary after the start is class-local midnight, across DST too.
    midnights = [temporal.class_wall_time(class_id, day, 0) for day in expected[1:]]
    assert _walk(class_id, start, len(expected) - 1) == [start, *midnights]


def test_a_period_comes_from_one_read_of_the_settings(app):
    """A change committed between two reads could end the period before the instant."""
    class_id = _class_with(app, HISTORIES["change_inside_a_period"][0])
    at = temporal.class_wall_time(class_id, date(2027, 1, 10), 0)
    reads = []

    def record(_conn, _cursor, statement, *_):
        if "FROM payroll_settings" in statement:
            reads.append(statement)

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        assert pay_period_containing(class_id, at) is not None
    finally:
        event.remove(db.engine, "before_cursor_execute", record)
    assert len(reads) == 1


def test_no_period_before_the_first_setting(app):
    class_id = _class_with(app, [(date(2027, 1, 4), 14, date(2027, 1, 8), "weekly")])

    assert pay_period_containing(class_id, temporal.class_wall_time(class_id, date(2027, 1, 4), 13)) is None


def test_another_class_setting_never_bounds_a_period(app):
    class_id = _class_with(app, [(date(2027, 1, 1), 0, date(2027, 1, 1), "monthly")])
    other = initialize("ap_csp_p3", app, with_payroll_settings=False).class_id
    at = temporal.class_wall_time(other, date(2027, 1, 10), 0)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"periods:{uuid4()}"):
        append_payroll_setting(
            class_id=other,
            settings_data={"pay_rate": Decimal("1"), "pay_schedule_type": "weekly", "first_pay_date": at},
            effective_date=at, created_at=at,
        )
    db.session.commit()

    _start, end = pay_period_containing(class_id, temporal.class_wall_time(class_id, date(2027, 1, 5), 12))
    assert temporal.class_date_of(end, class_id) == date(2027, 2, 1)
