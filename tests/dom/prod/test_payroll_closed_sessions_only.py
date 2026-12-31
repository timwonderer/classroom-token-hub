"""Regression: payroll settles closed, unpaid sessions only (DOM-PROD-001 §XV.11).

Production incident, 2026-09-28: a teacher ran payroll while students were still
clocked in, then ran it again later. The second run paid almost nobody. The
reader filtered attendance to rows at or after the seat's last payroll event,
which dropped the ``active`` row that opened a still-running session, so the part
of that session after the first run had no start and was never paid, even after
the student clocked out.

The rule now: a session is payable once it has closed after the seat's last
payroll event, and the run in whose window it closes pays all of it. An open
session is never payable, so no session is split across runs and none is paid
twice. A run with nothing closed and unpaid is refused.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
from zoneinfo import ZoneInfo

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.models import (
    AttendanceSession,
    PayrollCycleCompletion,
    PayrollEvent,
    Transaction,
)
from app.scheduled_tasks import run_automatic_payroll_job
from app.services.attendance_service import (
    CLOSED_SESSION_SETTLEMENT_RULE,
    calculate_payable_attendance_seconds,
    calculate_seat_payroll_attendance,
)
from app.services.context_resolver import CanonicalContext
from app.services.ledger_posting_service import create_pending_transaction
from app.services.payroll.schedule import next_payroll_date
from app.services.payroll.settings import (
    first_payroll_setting,
    pay_rate_per_second,
)
from tests.helpers.class_domain import put_payroll_setting_in_force
from app.services.payroll.settlement import (
    NoPayableAttendanceError,
    settle_class_payroll_cycle,
)
from app.utils import canonical_temporal_resolver as resolver_module
from app.utils.canonical_temporal_resolver import utc_now
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.class_request import class_request

# 10:00 PDT on one class-local day; every instant below stays inside that day.
T0 = datetime(2026, 8, 26, 17, 0, tzinfo=timezone.utc)


def _at(minutes: int) -> datetime:
    return T0 + timedelta(minutes=minutes)


def _local_midnight(cid, instant):
    """Class-local midnight of ``instant``'s day: a pay date as the settings form
    stores it, and the grid the anchored schedule runs on (SPEC-TIME-001 §IX.12)."""
    from types import SimpleNamespace
    from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver

    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=SimpleNamespace(class_id=cid),
        primitive="evaluation_day_boundaries", reference_time_utc=instant,
    ).boundary_start_utc


def _attendance(classroom, seat_id: int, *rows) -> None:
    """Append raw timeline rows: ``("active"|"inactive", instant)``.

    Written directly (as the other payroll fixtures do) so a test can produce
    timelines the FEAT would normalise, such as two ``active`` rows in a row.
    """
    cid = classroom.class_id
    with FEATContext(
        "FEAT-PROD-001", correlation_id=f"att:{uuid4()}", idempotency_key=f"att:{uuid4()}"
    ):
        for status, instant in rows:
            db.session.add(AttendanceSession(
                target_seat_id=seat_id, class_id=cid,
                actor_seat_id=classroom.teacher_seat_id, status=status,
                reason_code="start_work" if status == "active" else "done_for_day",
                timestamp=instant,
            ))
        db.session.flush()


def _run(cid: str, boundary: datetime):
    cycle_id = str(uuid4())
    with FEATContext("FEAT-PROD-004", idempotency_key=f"run:{cycle_id}"):
        return settle_class_payroll_cycle(
            class_id=cid, payroll_cycle_id=cycle_id, boundary_utc=boundary,
            run_mechanism="TEACHER",
        )


def _paid(cid: str, seat_id: int) -> Decimal:
    rows = Transaction.query.filter_by(class_id=cid, seat_id=seat_id, type="payroll").all()
    return sum((Decimal(row.amount) for row in rows), Decimal("0.00"))


def _pay_for(cid: str, minutes: int) -> Decimal:
    # The sessions here close before the provisioned setting was recorded, so
    # they are priced by the class's first setting (DOM-PROD-001 §XV.3).
    rate = pay_rate_per_second(first_payroll_setting(cid))
    return (Decimal(minutes * 60) * rate).quantize(Decimal("0.01"))


def _payroll_events(cid: str, seat_id: int):
    return PayrollEvent.query.filter_by(
        class_id=cid, target_seat_id=seat_id, payroll_event_type="payroll"
    ).all()


def test_DOM_PROD_001__session_open_at_a_run_is_paid_in_full_by_the_run_after_it_closes(app):
    """The 2026-09-28 incident: pay mid-session, clock out, pay again."""
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    working, returned = classroom.students[0].seat.id, classroom.students[1].seat.id

    _attendance(classroom, working, ("active", _at(0)))
    # `returned` finishes one session, then starts another before the first run
    # (production seat 161's shape: paid at the run, but already working again).
    _attendance(
        classroom, returned,
        ("active", _at(0)), ("inactive", _at(20)), ("active", _at(25)),
    )

    first = _run(cid, _at(30))
    # Only closed work is settled: the still-working seat gets no event at all.
    assert first.settled_seat_ids == [returned]
    assert _payroll_events(cid, working) == []
    assert _paid(cid, returned) == _pay_for(cid, 20)

    _attendance(classroom, working, ("inactive", _at(50)))
    _attendance(classroom, returned, ("inactive", _at(55)))
    preview = calculate_payable_attendance_seconds(
        working, cid, ctx=classroom_ctx(classroom), as_of_utc=_at(60)
    )
    second = _run(cid, _at(60))

    # Each session is paid whole, exactly once, by the run after it closes,
    # including the part that ran before the first run. The preview named the
    # amount beforehand.
    assert sorted(second.settled_seat_ids) == sorted([working, returned])
    assert preview == 50 * 60
    assert _paid(cid, working) == _pay_for(cid, 50)
    assert _paid(cid, returned) == _pay_for(cid, 20) + _pay_for(cid, 30)


def test_DOM_PROD_001__run_with_nothing_closed_and_unpaid_is_refused(app):
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    _attendance(classroom, seat_id, ("active", _at(0)))

    with pytest.raises(NoPayableAttendanceError):
        _run(cid, _at(30))
    db.session.rollback()
    assert PayrollEvent.query.filter_by(class_id=cid).count() == 0

    # Once that session is paid, an immediate second run has nothing to settle.
    _attendance(classroom, seat_id, ("inactive", _at(40)))
    _run(cid, _at(45))
    with pytest.raises(NoPayableAttendanceError):
        _run(cid, _at(46))
    db.session.rollback()
    assert len(_payroll_events(cid, seat_id)) == 1


def test_DOM_PROD_001__repeated_active_row_continues_the_open_session(app):
    """A second ``active`` while open must not restart the session and drop time."""
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    _attendance(
        classroom, seat_id,
        ("active", _at(0)), ("active", _at(10)), ("inactive", _at(30)),
    )

    attendance = calculate_seat_payroll_attendance(
        seat_id, cid, ctx=classroom_ctx(classroom), as_of_utc=_at(40)
    )
    assert attendance.payable_seconds == 30 * 60
    assert attendance.in_progress_seconds == 0


def test_DOM_PROD_001__run_stamps_the_closed_session_rule(app):
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    _attendance(classroom, seat_id, ("active", _at(0)), ("inactive", _at(10)))

    _run(cid, _at(20))

    (event,) = _payroll_events(cid, seat_id)
    assert event.summary_json["settlement_rule"] == CLOSED_SESSION_SETTLEMENT_RULE


def test_DOM_PROD_001__unproven_historical_partial_membership_blocks_new_settlement(app):
    """Transition: a pre-rule run paid an open session up to its own instant.

    New canonical source-pair settlement cannot manufacture partial membership.
    """
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    _attendance(classroom, seat_id, ("active", _at(0)))

    # A payroll event written by the earlier rule carries no settlement_rule.
    # FEAT-PROD-003 no longer writes one (it derives every payroll amount), so
    # the historical row and its ledger credit are written as a fixture.
    key = f"legacy:{uuid4()}"
    with FEATContext("FEAT-PROD-003", idempotency_key=key):
        legacy = PayrollEvent(
            class_id=cid, target_seat_id=seat_id, actor_seat_id=classroom.teacher_seat_id,
            correlation_id=key, idempotency_key=key,
            policy_uuid=first_payroll_setting(cid).policy_uuid, mechanism="TEACHER",
            payroll_event_type="payroll", recorded_at=_at(30),
            summary_json={"source": "class_payroll_settlement"},
        )
        db.session.add(legacy)
        db.session.flush()
        from app.feats.base import audit_protected
        from app.utils.audit_verifier import PROTECTED_FIELDS_BY_TABLE
        audit_protected("payroll_event", legacy, "INSERT", PROTECTED_FIELDS_BY_TABLE["payroll_event"])
        create_pending_transaction(
            seat_id=seat_id, class_id=cid, target_seat_id=seat_id,
            actor_seat_id=classroom.teacher_seat_id, mechanism="teacher",
            amount=_pay_for(cid, 30), account_type="checking", type="payroll",
            description="Legacy payroll", idempotency_key=key,
        )
        db.session.flush()
    assert "settlement_rule" not in legacy.summary_json

    _attendance(classroom, seat_id, ("inactive", _at(60)))
    from app.services.payroll.settlement import ClassSettlementError
    with pytest.raises(ClassSettlementError, match="Historical partial settlement"):
        _run(cid, _at(70))
    assert _paid(cid, seat_id) == _pay_for(cid, 30)


def test_DOM_PROD_001__sub_second_sessions_do_not_block_the_next_run(app):
    """Production incident, 2026-11-02 to 11-07: payroll refused three classes.

    Since SPEC-TIME-001 1.3 a share's ``seconds`` sums the exact durations and
    truncates once, while each interval's ``credited_seconds`` truncates alone.
    Two 600.6-second sessions froze ``seconds=1201`` over members of 600 + 600,
    and the next run read that frozen evidence as unprovable.
    """
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    _attendance(
        classroom, seat_id,
        ("active", _at(0)), ("inactive", datetime(2026, 8, 26, 17, 10, 0, 600000, tzinfo=timezone.utc)),
        ("active", _at(20)), ("inactive", datetime(2026, 8, 26, 17, 30, 0, 600000, tzinfo=timezone.utc)),
    )
    _run(cid, _at(40))
    [share] = _payroll_events(cid, seat_id)[0].summary_json["pricing"]
    assert (share["seconds"], [i["credited_seconds"] for i in share["intervals"]]) == (1201, [600, 600])

    _attendance(classroom, seat_id, ("active", _at(50)), ("inactive", _at(60)))
    second = _run(cid, _at(70))

    assert second.settled_seat_ids == [seat_id]
    assert len(_payroll_events(cid, seat_id)) == 2


def test_DOM_PROD_001__run_payroll_route_explains_a_refused_run(client):
    app = client.application
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    cid = classroom.class_id
    now = utc_now()
    _attendance(classroom, classroom.students[0].seat.id, ("active", now - timedelta(minutes=5)))

    response = class_request(client, cid).post(
        "/admin/run_payroll",
        data={"idempotency_token": "tok-open-only"},
        headers={"X-Requested-With": "XMLHttpRequest"},
    )

    assert response.status_code == 409
    assert b"Nothing to pay yet" in response.data
    assert PayrollEvent.query.filter_by(class_id=cid).count() == 0
    assert PayrollCycleCompletion.query.filter_by(class_id=cid).count() == 0


@pytest.fixture
def class_local_noon(monkeypatch):
    """Shift the resolver clock to noon of today's class-local day.

    Every active session closes at the class-day boundary (FEAT-PROD-001), so a
    session opened 20 minutes ago would start on the previous day for a run in
    the first 20 minutes after midnight. Shifted, not frozen: two settings rows
    stamped at one instant would collide on uq_payroll_settings_class_effective_created.
    """
    base = resolver_module.datetime
    now = base.now(timezone.utc)
    # The provisioned class's timezone (tests/helpers/canonical_identities.py).
    noon = now.astimezone(ZoneInfo("America/Los_Angeles")).replace(hour=12, minute=0, second=0, microsecond=0)
    offset = noon - now

    class _Shifted(base):
        @classmethod
        def now(cls, tz=None):
            return base.now(tz) + offset

    monkeypatch.setattr(resolver_module, "datetime", _Shifted)


def test_DOM_PROD_001__automatic_payroll_waits_for_a_closed_session(app, class_local_noon):
    classroom = initialize("chemistry_p1", app)
    cid = classroom.class_id
    seat_id = classroom.students[0].seat.id
    now = utc_now()
    occurrence = _local_midnight(cid, now)
    # The first pay date has arrived.
    put_payroll_setting_in_force(cid, first_pay_date=occurrence, pay_schedule_type="biweekly")
    _attendance(classroom, seat_id, ("active", now - timedelta(minutes=20)))

    run_automatic_payroll_job()

    # Deferred, not failed: nothing written, and the occurrence is still due.
    assert PayrollCycleCompletion.query.filter_by(class_id=cid).count() == 0
    assert next_payroll_date(cid) == occurrence

    _attendance(classroom, seat_id, ("inactive", now - timedelta(minutes=2)))
    run_automatic_payroll_job()

    assert PayrollCycleCompletion.query.filter_by(class_id=cid).count() == 1
    assert len(_payroll_events(cid, seat_id)) == 1
    assert next_payroll_date(cid) > occurrence


def classroom_ctx(classroom) -> CanonicalContext:
    return CanonicalContext(
        user_id=classroom.teacher_user_id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat_id,
        actor_role="teacher",
    )
