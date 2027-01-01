"""A late payout run pays what a timely one would have.

SPEC-ECON-001 §9.2/§14.1 (1.6): each day takes the rate and calculation method
of the Economic Engine version in force at its end, and a window is paid under
the payout frequency still in force when it closed. A later change of rate,
method, frequency, or a stop (0%) and restart, reprices nothing.

Driven through the real scheduled job. Teacher changes go through
FEAT-CLASS-005; time comes from ``tests/helpers/temporal.py``.
"""

from decimal import ROUND_HALF_UP, Decimal
from uuid import uuid4

import pytest

from app.feats.base import FEATContext
from app.feats.class_configuration import execute_disable_feature
from app.feats.class_configuration.feat_class_005_economic_engine_evolution import (
    execute_evolve_economic_engine,
)
from app.models import ClassFeature, Transaction
from app.scheduled_tasks import run_savings_interest_job
from app.services.class_configuration_query_service import is_feature_enabled
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.class_request import class_request
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction

RATE = Decimal("0.1733")
D = RATE / Decimal("365")
BALANCE = Decimal("100000.00")  # large enough that compounding shows in cents

COMPOUND = {"interest_calculation_type": "compound", "compound_frequency": "daily"}
SIMPLE = {"interest_calculation_type": "simple", "compound_frequency": "never"}


def _cents(value):
    return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _compounded(days, balance=BALANCE):
    return balance * ((1 + D) ** days - 1)


def _teacher(classroom):
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


class _Class:
    """A weekly-paying class whose first student saves from Monday 00:30."""

    def __init__(self, client, app, calc):
        self.app = app
        self.room = initialize_as_teacher("chemistry_p1", client, app)
        self.seat = self.room.students[0].seat
        enable_class_feature(class_id=self.room.class_id, feature="banking")
        response = class_request(client, self.room.class_id).post(
            "/admin/banking/settings",
            data={"interest_apy": str(RATE * 100), "interest_payout_frequency": "weekly", **calc},
        )
        assert response.status_code == 302, response.data
        with app.app_context():
            _, next_monday = temporal.class_week_bounds(self.room.class_id, temporal.now())
            self.monday = temporal.class_date_of(next_monday, self.room.class_id)
        key = f"fund:{uuid4().hex}"
        with app.app_context(), temporal.pinned_clock(self.at(0, 0, 30)):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=key):
                create_ledger_idempotent_transaction(
                    idempotency_key=key, seat_id=self.seat.id, class_id=self.room.class_id,
                    amount=BALANCE, account_type="savings", type="payroll",
                    description="Funding",
                )
        self.run_job(0, 1)  # settles the deposit

    def at(self, day, hour, minute=0):
        """Class wall time ``day`` days after the first Monday."""
        with self.app.app_context():
            start = temporal.class_wall_time(self.room.class_id, self.monday, 12)
            on = temporal.class_date_of(
                temporal.calendar_days_later(start, day, class_id=self.room.class_id),
                self.room.class_id,
            )
            return temporal.class_wall_time(self.room.class_id, on, hour, minute)

    def change(self, day, hour, **updates):
        with self.app.app_context(), temporal.pinned_clock(self.at(day, hour)):
            result = execute_evolve_economic_engine(
                canonical_context=_teacher(self.room),
                class_id=self.room.class_id,
                updates=updates,
                feature_list=[
                    name for name in ClassFeature.feature_names()
                    if is_feature_enabled(self.room.class_id, name)
                ],
                idempotency_key=f"change:{uuid4().hex}",
            )
            assert result.success, result.error_message

    def run_job(self, day, hour):
        with self.app.app_context(), temporal.pinned_clock(self.at(day, hour)):
            run_savings_interest_job()

    def paid(self):
        with self.app.app_context():
            rows = Transaction.query.filter_by(
                class_id=self.room.class_id, seat_id=self.seat.id, type="Interest"
            ).order_by(Transaction.timestamp, Transaction.id).all()
            return [(row.idempotency_key.split(":")[-1], row.amount) for row in rows]

    def week(self, n):
        with self.app.app_context():
            return temporal.class_date_of(self.at(7 * n, 12), self.room.class_id).isoformat()


@pytest.mark.parametrize("change", [
    {"interest_rate": float(RATE * 2)},
    SIMPLE,
    {"interest_rate": 0.0},
    {"interest_payout_frequency": "monthly"},
], ids=["rate", "method", "stopped", "frequency"])
def test_a_change_after_the_week_closed_does_not_reprice_it(client, app, change):
    school = _Class(client, app, COMPOUND)
    school.change(7, 2, **change)  # week one closed, job not yet run

    school.run_job(9, 1)

    assert school.paid() == [(school.week(0), _cents(_compounded(7)))]


def test_a_method_change_inside_a_week_applies_from_that_day(client, app):
    school = _Class(client, app, COMPOUND)
    school.change(3, 12, **SIMPLE)  # Thursday: Mon-Wed compound, Thu-Sun simple

    school.run_job(7, 1)

    assert school.paid() == [(school.week(0), _cents(_compounded(3) + BALANCE * D * 4))]


def test_stop_and_restart_are_prospective_and_keep_earned_interest(client, app):
    school = _Class(client, app, SIMPLE)
    school.change(9, 12, interest_rate=0.0)  # stop, Wednesday of week two
    school.change(14, 1, interest_rate=float(RATE))  # restart, week three

    school.run_job(21, 1)  # one late run for all three weeks

    assert school.paid() == [
        (school.week(0), _cents(BALANCE * D * 7)),
        (school.week(1), _cents(BALANCE * D * 2)),
        (school.week(2), _cents(BALANCE * D * 7)),
    ]


def test_banking_cannot_be_disabled_by_the_command(client, app):
    room = initialize_as_teacher("chemistry_p1", client, app)
    with app.app_context():
        result = execute_disable_feature(
            canonical_context=_teacher(room), class_id=room.class_id, feature="banking",
            idempotency_key=f"disable:{uuid4().hex}",
        )
        assert result.error_code == "ESSENTIAL_FEATURE"
        assert is_feature_enabled(room.class_id, "banking")
