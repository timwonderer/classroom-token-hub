"""``resolve_base(as_of=)`` answers with the versions in force at that instant."""

from datetime import date
from decimal import Decimal

from app.extensions import db
from app.feats.base import FEATContext
from app.models import EconomicEngine
from app.services.economic_engine import resolve_base
from app.services.payroll.settings import append_payroll_setting
from tests.helpers import temporal
from tests.helpers.canonical_classroom import provision_classroom


def test_cwi_and_mode_follow_the_instant_asked_about(app):
    """Pay rate and engine change on different days; each instant sees its own pair."""
    class_id = provision_classroom("tz_pacific_p1", with_payroll_settings=False).class_id
    now = temporal.now()
    days = {n: temporal.calendar_days_later(now, n) for n in (10, 20, 30, 40)}

    with FEATContext("FEAT-TEST-SETUP", idempotency_key="test:as-of:seed"):
        for day, mode, hours in ((10, "tight", 5), (30, "comfortable", 10)):
            db.session.add(EconomicEngine(
                class_id=class_id, economy_policy_mode=mode, expected_weekly_hours=hours,
                created_at=now, effective_at=days[day],
            ))
        for day, rate in ((20, "1"), (40, "2")):
            append_payroll_setting(
                class_id=class_id,
                settings_data={
                    "pay_rate": Decimal(rate), "pay_schedule_type": "weekly",
                    "first_pay_date": temporal.class_wall_time(class_id, date(2027, 1, 1), 0),
                },
                effective_date=days[day], created_at=now,
            )
    db.session.commit()

    def at(day):
        base = resolve_base(class_id, as_of=days[day])
        return base.cwi, base.economy_policy_mode

    assert resolve_base(class_id).cwi is None  # nothing pending leaks into now
    assert at(10) == (None, "tight")  # an engine, but no pay rate yet
    assert at(20) == (Decimal("300.00"), "tight")
    assert at(30) == (Decimal("600.00"), "comfortable")
    assert at(40) == (Decimal("1200.00"), "comfortable")
