"""The teacher rent page's query count must not grow with a class's rent history.

Every rent cycle adds one assessment per student. Deriving each one with its own
queries made GET /admin/rent-settings slower every day it was in use (about 14
queries per assessment, ~5 s in production). The class-wide views now read
through ``obligations_service.class_obligation_snapshot``.
"""
from decimal import Decimal

from sqlalchemy import event

from app.extensions import db
from app.feats.base import FEATContext
from app.models import BillCycle, ObligationAssessment, Seat
from app.services import entitlement_service, obligations_service
from tests.helpers import temporal
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.ledger import record_ledger_fixture
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3")


def _seed_rent_cycles(classroom, first_cycle, count):
    """``count`` rent cycles, one assessment per student each; odd cycles paid,
    and the first cycle's first two students waived and withdrawn."""
    class_id = classroom.class_id
    settings = customize_rent_settings(class_id, rent_amount=Decimal("50.00"))
    base = temporal.now()
    with FEATContext("FEAT-TEST-OBL-SETUP"):
        for n in range(first_cycle, first_cycle + count):
            boundary = temporal.calendar_days_later(base, n - 40, class_id=class_id)
            cycle = BillCycle(
                class_id=class_id, internal_ref=f"rent:{class_id}", cycle_number=n,
                policy_uuid=settings.policy_uuid, cycle_boundary_at=boundary,
                grace_boundary_at=temporal.calendar_days_later(boundary, 3, class_id=class_id),
            )
            db.session.add(cycle)
            db.session.flush()
            for i, student in enumerate(classroom.students):
                corr = f"rent:{class_id}:{n}:{student.seat.id}"
                common = dict(
                    seat_id=student.seat.id, class_id=class_id, internal_ref=cycle.internal_ref,
                    correlation_id=corr, obligation_type="RENT", bill_cycle_id=cycle.id,
                    policy_uuid=settings.policy_uuid,
                )
                db.session.add(ObligationAssessment(event_type="ASSESSMENT", **common))
                if n == 1 and i < 2:
                    db.session.add(ObligationAssessment(
                        event_type=("WAIVED", "WITHDRAWN")[i], **common))
                elif n % 2:
                    txn = record_ledger_fixture(
                        seat_id=student.seat.id, target_seat_id=student.seat.id,
                        actor_seat_id=student.seat.id, class_id=class_id, type="rent_payment",
                        amount=Decimal("-50.00"), mechanism="self",
                    )
                    db.session.add(txn)
                    db.session.flush()
                    db.session.add(ObligationAssessment(
                        event_type="PAYMENT", ledger_transaction_id=txn.id, **common))
        db.session.flush()
    db.session.commit()


def _waive_outstanding(classroom):
    """Nothing past due, so a past-due check has to read the whole history."""
    with FEATContext("FEAT-TEST-OBL-SETUP"):
        for a in ObligationAssessment.query.filter_by(
            class_id=classroom.class_id, event_type="ASSESSMENT"
        ).all():
            if obligations_service.get_obligation_state(a.correlation_id).is_outstanding:
                db.session.add(ObligationAssessment(
                    event_type="WAIVED", seat_id=a.seat_id, class_id=a.class_id,
                    internal_ref=a.internal_ref, correlation_id=a.correlation_id,
                    obligation_type="RENT", bill_cycle_id=a.bill_cycle_id, policy_uuid=a.policy_uuid,
                ))
        db.session.flush()
    db.session.commit()


def _count_queries(app, client, path="/admin/rent-settings"):
    statements = []

    def record(conn, cursor, statement, *args):
        statements.append(statement)

    with app.app_context():
        engine = db.engine
    event.listen(engine, "before_cursor_execute", record)
    try:
        response = client.get(path)
    finally:
        event.remove(engine, "before_cursor_execute", record)
    assert response.status_code == 200
    return len(statements)


def test_rent_settings_query_count_does_not_grow_with_rent_history(app, client):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    with app.app_context():
        enable_class_feature(class_id=classroom.class_id, feature="rent")
        _seed_rent_cycles(classroom, first_cycle=1, count=2)
    short_history = _count_queries(app, client)

    with app.app_context():
        _seed_rent_cycles(classroom, first_cycle=3, count=8)
    long_history = _count_queries(app, client)

    # Per-student name lookups follow who currently owes, so allow one per seat;
    # per-assessment reads would add dozens.
    assert long_history <= short_history + len(classroom.students), (
        f"{short_history} queries with 2 rent cycles, {long_history} with 10"
    )


def test_roster_query_count_does_not_grow_with_rent_history(app, client):
    """Each rent-granted pass asks whether its seat owes past-due rent."""
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    with app.app_context():
        enable_class_feature(class_id=classroom.class_id, feature="rent")
        _seed_rent_cycles(classroom, first_cycle=1, count=2)
        _waive_outstanding(classroom)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="roster-budget:perks"):
            for student in classroom.students:
                entitlement_service.grant_hall_passes(
                    db.session.get(Seat, student.seat.id), 2,
                    actor_seat_id=classroom.teacher_seat_id, acquisition_type="PERK",
                    correlation_id=f"rent:{classroom.class_id}:1:{student.seat.id}",
                    trigger_id=f"roster-budget:{student.seat.id}",
                )
        db.session.commit()
    short_history = _count_queries(app, client, "/admin/students")

    with app.app_context():
        _seed_rent_cycles(classroom, first_cycle=3, count=8)
        _waive_outstanding(classroom)
    long_history = _count_queries(app, client, "/admin/students")

    assert long_history <= short_history + len(classroom.students), (
        f"{short_history} queries with 2 rent cycles, {long_history} with 10"
    )


def test_class_obligation_snapshot_answers_exactly_what_the_direct_reads_do(app):
    classroom = initialize("chemistry_p1", app)
    other = initialize("ap_csp_p3", app)
    with app.app_context():
        _seed_rent_cycles(classroom, first_cycle=1, count=3)
        _seed_rent_cycles(other, first_cycle=1, count=1)
        correlations = sorted({
            a.correlation_id for a in ObligationAssessment.query.all()
        })

        def read_all():
            return {
                corr: (
                    obligations_service.get_obligation_state(corr),
                    [e.id for e in obligations_service.get_satisfaction_events(corr)],
                    getattr(obligations_service.get_withdrawal_event(corr), "id", None),
                )
                for corr in correlations
            }

        direct = read_all()
        with obligations_service.class_obligation_snapshot(classroom.class_id):
            snapshotted = read_all()
            seat_events = obligations_service.get_assessment_events_for_seat_class(
                classroom.students[0].seat.id, classroom.class_id, "RENT")

        assert snapshotted == direct
        assert {s.is_waived for s, _, _ in direct.values()} == {True, False}
        assert any(withdrawal for _, _, withdrawal in direct.values())
        assert [e.id for e in seat_events] == [
            e.id for e in obligations_service.get_assessment_events_for_seat_class(
                classroom.students[0].seat.id, classroom.class_id, "RENT")
        ]
        # The other class's correlations were answered by the normal queries.
        assert any(state.class_id == other.class_id for state, _, _ in snapshotted.values())

