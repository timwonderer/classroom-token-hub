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

from app.extensions import db
from app.feats.base import FEATContext
from app.services.payroll.schedule import pay_period_containing
from app.services.payroll.settings import append_payroll_setting
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom


def _class_with(settings):
    """A class whose settings are ``(effective date, hour, first payday, schedule)``."""
    class_id = provision_classroom("tz_pacific_p1", with_payroll_settings=False).class_id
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


def _walk(class_id, start, until):
    """Class-local boundary dates of consecutive periods, checking each one."""
    end_of_walk = temporal.class_wall_time(class_id, until, 0)
    instant, dates = start, [temporal.class_date_of(start, class_id)]
    while instant < end_of_walk:
        period = pay_period_containing(class_id, instant)
        # Half-open: the instant one period ends is the instant the next starts.
        assert period[0] == instant
        assert period[1] > instant
        assert pay_period_containing(class_id, temporal.shifted(period[1], seconds=-1)) == period
        instant = period[1]
        dates.append(temporal.class_date_of(instant, class_id))
    return dates


HISTORIES = {
    # 58 days before the first payday: weekly steps, the last one two days long.
    "long_opening": (
        [(date(2027, 1, 4), 14, date(2027, 3, 3), "weekly")],
        date(2027, 3, 17),
        [date(2027, 1, 4), date(2027, 1, 11), date(2027, 1, 18), date(2027, 1, 25),
         date(2027, 2, 1), date(2027, 2, 8), date(2027, 2, 15), date(2027, 2, 22),
         date(2027, 3, 1), date(2027, 3, 3), date(2027, 3, 10), date(2027, 3, 17)],
    ),
    # The schedule started before the setting did: the first period is cut short.
    "first_payday_already_past": (
        [(date(2027, 1, 6), 9, date(2027, 1, 1), "weekly")],
        date(2027, 1, 22),
        [date(2027, 1, 6), date(2027, 1, 8), date(2027, 1, 15), date(2027, 1, 22)],
    ),
    # The successor steps to its own first payday from its own effective date.
    "change_to_a_later_first_payday": (
        [(date(2027, 1, 4), 8, date(2027, 1, 8), "weekly"),
         (date(2027, 1, 22), 0, date(2027, 2, 12), "biweekly")],
        date(2027, 2, 26),
        [date(2027, 1, 4), date(2027, 1, 8), date(2027, 1, 15), date(2027, 1, 22),
         date(2027, 2, 5), date(2027, 2, 12), date(2027, 2, 26)],
    ),
    # A successor that takes effect inside a period ends that period.
    "change_inside_a_period": (
        [(date(2027, 1, 1), 0, date(2027, 1, 1), "monthly"),
         (date(2027, 1, 20), 0, date(2027, 1, 20), "weekly")],
        date(2027, 2, 3),
        [date(2027, 1, 1), date(2027, 1, 20), date(2027, 1, 27), date(2027, 2, 3)],
    ),
    "several_changes_in_a_row": (
        [(date(2027, 1, 1), 0, date(2027, 1, 1), "weekly"),
         (date(2027, 1, 8), 0, date(2027, 1, 10), "monthly"),
         (date(2027, 1, 10), 0, date(2027, 1, 31), "monthly"),
         (date(2027, 1, 31), 0, date(2027, 1, 31), "monthly")],
        date(2027, 3, 31),
        [date(2027, 1, 1), date(2027, 1, 8), date(2027, 1, 10), date(2027, 1, 31),
         date(2027, 3, 1), date(2027, 3, 31)],
    ),
    # US DST starts Sun Mar 14 2027; boundaries stay on class-local midnight.
    "daylight_saving": (
        [(date(2027, 3, 1), 0, date(2027, 3, 22), "weekly")],
        date(2027, 3, 29),
        [date(2027, 3, 1), date(2027, 3, 8), date(2027, 3, 15), date(2027, 3, 22), date(2027, 3, 29)],
    ),
}


@pytest.mark.parametrize("name", HISTORIES)
def test_periods_cover_class_time_without_gap_or_overlap(app, name):
    settings, until, expected = HISTORIES[name]
    class_id = _class_with(settings)
    start = temporal.class_wall_time(class_id, settings[0][0], settings[0][1])

    assert _walk(class_id, start, until) == expected


def test_no_period_before_the_first_setting(app):
    class_id = _class_with([(date(2027, 1, 4), 14, date(2027, 1, 8), "weekly")])

    assert pay_period_containing(class_id, temporal.class_wall_time(class_id, date(2027, 1, 4), 13)) is None


def test_another_class_setting_never_bounds_a_period(app):
    class_id = _class_with([(date(2027, 1, 1), 0, date(2027, 1, 1), "monthly")])
    other = provision_classroom("ap_csp_p3", with_payroll_settings=False).class_id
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
