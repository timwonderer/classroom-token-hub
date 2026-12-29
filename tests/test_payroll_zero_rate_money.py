"""What an explicit zero pay rate does to money (DOM-PROD-001 §XV.3, §XV.11).

Work is priced by the payroll setting in force when its session closed, and a
stored zero is a rate like any other. Legacy runs, which paid the default rate
for a stored zero, must still replay as they were paid (PROD-PAY-001).

Sessions, payroll runs and balances go through the real teacher routes and the
ledger. The clock is moved so each save, session and run lands where intended.
"""

from __future__ import annotations

from contextlib import contextmanager
from decimal import Decimal

import pytest

from app.feats.base import FEATContext
from app.models import PayrollEvent, Transaction
from app.services.ledger_balance_query_service import get_available_balance
from app.services.payroll.corrections import build_class_correction_proposal
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher
from tests.helpers.class_domain import (
    enable_class_feature,
    put_payroll_setting_in_force,
    tap_in_student,
    tap_out_student,
)
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.payroll_fixture import record_payroll_source_fixture


@contextmanager
def _classroom_at_nine(client, app):
    """A payroll classroom with the clock at 09:00 class time tomorrow."""
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    enable_class_feature(class_id=classroom.class_id, feature="payroll")
    cid = classroom.class_id
    tomorrow = temporal.calendar_days_later(temporal.now(), 1, class_id=cid)
    nine = temporal.class_wall_time(cid, temporal.class_date_of(tomorrow, cid), 9)
    with temporal.movable_clock(nine) as clock:
        yield classroom, clock, lambda minutes: temporal.shifted(nine, minutes=minutes)


def _login(client, classroom, clock):
    """A teacher session whose activity clock reads the moved clock."""
    login_teacher(client, classroom)
    with client.session_transaction() as sess:
        sess["login_time"] = sess["last_activity"] = clock.now.isoformat()


def _work(client, classroom, clock, at, start: int, end: int):
    seat_id = classroom.students[0].seat.id
    for minute, tap in ((start, tap_in_student), (end, tap_out_student)):
        clock.now = at(minute)
        _login(client, classroom, clock)
        response = tap(client, seat_id)
        assert response.status_code == 200, response.get_data(as_text=True)
        # The route answers "success" even when it recorded nothing.
        body = response.get_json()
        assert body.get("tapped_in") or body.get("tapped_out"), body


def _run_payroll(client, classroom, clock, instant):
    clock.now = instant
    _login(client, classroom, clock)
    response = client.post("/admin/run_payroll", data={"idempotency_token": "run"})
    assert response.status_code == 302, response.get_data(as_text=True)


def _paid(classroom) -> tuple[list[Decimal], Decimal]:
    """(payroll ledger amounts, available checking) for the working student."""
    seat_id = classroom.students[0].seat.id
    rows = Transaction.query.filter_by(
        class_id=classroom.class_id, seat_id=seat_id, type="payroll"
    ).all()
    return (
        [Decimal(str(row.amount)) for row in rows],
        get_available_balance(seat_id, classroom.class_id, "checking"),
    )


@pytest.mark.parametrize(
    "rate, credits",
    [(Decimal("0"), []), (Decimal("1.50"), [Decimal("15.00")])],
    ids=["zero_rate_pays_nothing", "positive_rate_control_pays"],
)
def test_DOM_PROD_001__attendance_settlement_pays_the_stored_rate(client, app, rate, credits):
    """Ten worked minutes pay nothing at a stored zero and $15 at $1.50/minute."""
    with _classroom_at_nine(client, app) as (classroom, clock, at):
        put_payroll_setting_in_force(classroom.class_id, pay_rate=rate)
        _work(client, classroom, clock, at, 1, 11)
        before = _paid(classroom)[1]

        _run_payroll(client, classroom, clock, at(20))

        amounts, after = _paid(classroom)
        # The run did settle the session, so an empty ledger is not a refused run.
        assert PayrollEvent.query.filter_by(
            class_id=classroom.class_id,
            target_seat_id=classroom.students[0].seat.id,
            payroll_event_type="payroll",
        ).count() == 1
        assert amounts == credits
        assert after - before == sum(credits, Decimal("0.00"))


@pytest.mark.parametrize(
    "first_rate, second_rate",
    [(Decimal("1.50"), Decimal("0")), (Decimal("0"), Decimal("1.50"))],
    ids=["positive_then_zero", "zero_then_positive"],
)
def test_DOM_PROD_001__each_session_is_paid_at_the_rate_governing_it(
    client, app, first_rate, second_rate
):
    """One run over 10 minutes at $1.50 and 20 at zero (or the reverse)."""
    with _classroom_at_nine(client, app) as (classroom, clock, at):
        put_payroll_setting_in_force(classroom.class_id, pay_rate=first_rate)
        _work(client, classroom, clock, at, 1, 11)
        # A teacher tap-out ends the class day, so the second session is tomorrow.
        day = 24 * 60
        clock.now = at(day)
        put_payroll_setting_in_force(classroom.class_id, pay_rate=second_rate)
        _work(client, classroom, clock, at, day + 1, day + 21)
        before = _paid(classroom)[1]

        _run_payroll(client, classroom, clock, at(day + 30))

        expected = Decimal("10") * first_rate + Decimal("20") * second_rate
        amounts, after = _paid(classroom)
        assert amounts == [expected.quantize(Decimal("0.01"))]
        assert after - before == expected


def test_DOM_PROD_001__legacy_run_at_stored_zero_replays_its_default_rate_payment(client, app):
    """The earlier rule paid $0.25/minute for a stored zero; replaying it matches.

    A replay at zero would disagree with the ledger and flag the student for
    review, so an empty proposal means the original $2.50 was reproduced.
    """
    with _classroom_at_nine(client, app) as (classroom, clock, at):
        cid = classroom.class_id
        seat_id = classroom.students[0].seat.id
        setting = put_payroll_setting_in_force(cid, pay_rate=Decimal("0"))
        _work(client, classroom, clock, at, 1, 11)

        clock.now = at(20)
        key = f"legacy-run:{cid}:{seat_id}"
        with FEATContext("FEAT-PROD-003", correlation_id=key, idempotency_key=key):
            # No settlement_rule in summary_json: this is what marks a legacy run.
            record_payroll_source_fixture(
                class_id=cid, target_seat_id=seat_id,
                actor_seat_id=classroom.teacher_seat_id, correlation_id=key,
                idempotency_key=key, policy_uuid=setting.policy_uuid,
                mechanism="TEACHER", payroll_event_type="payroll", recorded_at=clock.now,
            )
            create_ledger_idempotent_transaction(
                idempotency_key=key, seat_id=seat_id, class_id=cid,
                actor_seat_id=classroom.teacher_seat_id, amount=Decimal("2.50"),
                account_type="checking", type="payroll", description="Legacy payroll",
            )

        assert _paid(classroom)[0] == [Decimal("2.50")]
        assert build_class_correction_proposal(cid).rows == ()
