"""A late reconciliation run assesses every rent period it catches up — DOM-OBL-001 §VII.2.

DOM-OBL-001 §VII.2: "when the helper is late, the next scheduled run processes the
due cycle if it still exists and has not been superseded." §VIII: "An assessment
bound to a bill cycle is due at that cycle's ``cycle_boundary_at``, regardless of
when it was assessed."

Reproduces D-1: when the scheduler missed runs, ``reconcile_rent`` created every
missed cycle (succession loops while the lineage is due) but assessed rent only
for the current and upcoming cycle, so a period that had already ended by the
late run kept a bill cycle and no rent, permanently. Probe: four seats, daily
rent, one run after a 54-hour gap gave 4/0/4 assessments for cycles 1/2/3.

Each scenario runs the same class twice where it matters: once late, and once
on time in a second class (the control). A late run must leave each period
billed exactly as on-time runs would have: the same seats, the same amount, the
same due boundary (the cycle's own ``cycle_boundary_at``, never the run time).

Time is pinned through ``tests/helpers/temporal`` so the feature timeline, the
reconciliation and the test agree on "now" (SPEC-TIME-001 §XIII).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.class_configuration import execute_disable_feature
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_payment
from app.models import BillCycle, EntitlementEvent, ObligationAssessment, Seat
from app.services import obligations_service
from app.services.class_configuration_query_service import get_class_feature_history
from app.services.context_resolver import CanonicalContext
from tests.helpers import temporal
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.classroom_initializer import initialize
from tests.helpers.ledger import create_ledger_idempotent_transaction
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3")


def _utc(*parts) -> datetime:
    return datetime(*parts, tzinfo=timezone.utc)


# Classes default to America/Los_Angeles (UTC-8 in January): a daily period for
# class-local date Jan N is [Jan N 08:00Z, Jan N+1 08:00Z).
_SETUP = _utc(2026, 1, 1, 9, 0)
_FIRST_DUE = _utc(2026, 1, 1, 12, 0)
_ROSTER_CLAIMED = _utc(2025, 12, 31, 12, 0)
_T_INITIAL = _utc(2026, 1, 1, 12, 0)          # cycle 1 created and assessed
_T_DAY_2 = _utc(2026, 1, 2, 12, 0)            # on time for cycle 2
_T_LATE = _utc(2026, 1, 3, 18, 0)             # 54 h after _T_INITIAL: cycles 2 and 3 due

_HALL_PASS_GRANTS = [{"entitlement_type": "HALL_PASS", "quantity": 2}]


def _configure_rent(classroom, *, frequency_type="daily", late_penalty=Decimal("0.00"),
                    grace_period_days=1, benefits=None):
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    customize_rent_settings(
        classroom.class_id,
        frequency_type=frequency_type,
        first_rent_due_date=_FIRST_DUE,
        grace_period_days=grace_period_days,
        rent_amount=Decimal("50.00"),
        late_penalty_amount=late_penalty,
        late_penalty_type="once",
        satisfaction_benefits=benefits or [],
    )


def _claim(seat_id, instant):
    """Record when a seat was claimed (the fixture claims every seat at wall-clock time)."""
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"claim:{uuid4().hex}"):
        Seat.query.filter_by(id=seat_id).update({"claimed_at": instant})
        db.session.flush()


def _unclaim(seat_id):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"unclaim:{uuid4().hex}"):
        Seat.query.filter_by(id=seat_id).update({"claimed_at": None})
        db.session.flush()


def _claim_roster(classroom, instant=_ROSTER_CLAIMED):
    for student in classroom.students:
        _claim(student.seat.id, instant)


def _provision(app, key, **rent):
    classroom = initialize(key, app)
    with app.app_context(), temporal.pinned_clock(_SETUP):
        _configure_rent(classroom, **rent)
        _claim_roster(classroom)
    return classroom


def _reconcile(classroom, at):
    with temporal.pinned_clock(at):
        return execute_reconcile_rent(classroom.class_id, reference_time_utc=at)


def _cycles(class_id):
    return (
        BillCycle.query.filter_by(class_id=class_id, internal_ref=f"rent:{class_id}")
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )


def _rent_assessments(class_id, cycle):
    return (
        ObligationAssessment.query.filter_by(
            class_id=class_id, bill_cycle_id=cycle.id,
            event_type="ASSESSMENT", obligation_type="RENT",
        )
        .order_by(ObligationAssessment.seat_id.asc())
        .all()
    )


def _billing_by_cycle(classroom):
    """{cycle_number: sorted [(roster position, amount, due_at)]} for one class.

    Roster position (not seat id) makes two classes comparable.
    """
    position = {s.seat.id: i for i, s in enumerate(classroom.students)}
    billed = {}
    for cycle in _cycles(classroom.class_id):
        rows = []
        for assessment in _rent_assessments(classroom.class_id, cycle):
            state = obligations_service.get_obligation_state(assessment.correlation_id)
            rows.append((position[assessment.seat_id], state.assessed_amount, state.due_at))
        billed[cycle.cycle_number] = sorted(rows)
    return billed


def _late_fees_by_cycle(classroom):
    position = {s.seat.id: i for i, s in enumerate(classroom.students)}
    fees = {}
    for cycle in _cycles(classroom.class_id):
        rows = ObligationAssessment.query.filter_by(
            class_id=classroom.class_id, bill_cycle_id=cycle.id,
            event_type="ASSESSMENT", obligation_type="LATE_FEE",
        ).all()
        fees[cycle.cycle_number] = sorted(
            (position[r.seat_id], obligations_service.get_obligation_state(r.correlation_id).assessed_amount)
            for r in rows
        )
    return fees


def _teacher_context(classroom):
    return CanonicalContext(
        user_id=classroom.teacher_user.id,
        class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id,
        actor_role="teacher",
    )


# --------------------------------------------------------------------------- #
# D-1 reproduction and on-time equivalence
# --------------------------------------------------------------------------- #

def test_DOM_OBL_001__late_run_assesses_every_cycle_it_creates(app):
    """The 54-hour probe: cycles 1/2/3 each carry one RENT assessment per seat."""
    classroom = _provision(app, "chemistry_p1")
    with app.app_context():
        class_id = classroom.class_id
        _reconcile(classroom, _T_INITIAL)

        result = _reconcile(classroom, _T_LATE)

        assert result.cycles_created == [2, 3]
        roster = len(classroom.students)
        assert result.assessments_created == 2 * roster
        cycles = _cycles(class_id)
        assert [c.cycle_number for c in cycles] == [1, 2, 3]
        for cycle in cycles:
            assessments = _rent_assessments(class_id, cycle)
            assert sorted(a.seat_id for a in assessments) == sorted(s.seat.id for s in classroom.students), (
                f"cycle {cycle.cycle_number} is missing rent"
            )
            for a in assessments:
                assert a.correlation_id == f"rent:{class_id}:{a.seat_id}:cycle:{cycle.cycle_number}"
                assert a.internal_ref == f"rent:{class_id}:{a.seat_id}"
                assert a.policy_uuid == cycle.policy_uuid
                state = obligations_service.get_obligation_state(a.correlation_id)
                # Due at the period's own boundary, not when the late run assessed it.
                assert state.due_at == cycle.cycle_boundary_at
                assert state.assessed_amount == Decimal("50.00")


def test_DOM_OBL_001__late_run_bills_each_period_as_on_time_runs_would(app):
    late = _provision(app, "chemistry_p1")
    on_time = _provision(app, "ap_csp_p3")
    with app.app_context():
        _reconcile(late, _T_INITIAL)
        _reconcile(late, _T_LATE)

        _reconcile(on_time, _T_INITIAL)
        _reconcile(on_time, _T_DAY_2)
        _reconcile(on_time, _T_LATE)

        late_cycles = _cycles(late.class_id)
        on_time_cycles = _cycles(on_time.class_id)
        assert [(c.cycle_number, c.cycle_boundary_at, c.next_assessment_at) for c in late_cycles] == [
            (c.cycle_number, c.cycle_boundary_at, c.next_assessment_at) for c in on_time_cycles
        ]
        assert _billing_by_cycle(late) == _billing_by_cycle(on_time)
        assert all(len(rows) == len(late.students) for rows in _billing_by_cycle(late).values())


def test_DOM_OBL_001__rerunning_after_catchup_creates_no_duplicates(app):
    classroom = _provision(app, "chemistry_p1")
    with app.app_context():
        _reconcile(classroom, _T_INITIAL)
        _reconcile(classroom, _T_LATE)
        before = ObligationAssessment.query.filter_by(class_id=classroom.class_id).count()

        replay = _reconcile(classroom, _T_LATE)
        later = _reconcile(classroom, _utc(2026, 1, 3, 23, 0))

        for rerun in (replay, later):
            assert rerun.cycles_created == []
            assert rerun.assessments_created == 0
            assert rerun.reason == "NOOP"
        assert ObligationAssessment.query.filter_by(class_id=classroom.class_id).count() == before


def test_DOM_OBL_001__weekly_late_run_assesses_every_week_it_catches_up(app):
    classroom = _provision(app, "chemistry_p1", frequency_type="weekly")
    with app.app_context():
        _reconcile(classroom, _T_INITIAL)

        result = _reconcile(classroom, _utc(2026, 1, 23, 18, 0))

        assert result.cycles_created == [2, 3, 4]
        for cycle in _cycles(classroom.class_id):
            assert len(_rent_assessments(classroom.class_id, cycle)) == len(classroom.students), (
                f"week {cycle.cycle_number} is missing rent"
            )


def test_DOM_OBL_001__seat_claimed_during_the_gap_is_billed_from_its_own_period(app):
    """An ended period bills the seats an on-time run would have reached: those
    claimed before the period ended, never one claimed after it (operator report,
    2026-09-22: never retroactively against a period that has already ended)."""
    late = _provision(app, "chemistry_p1")
    on_time = _provision(app, "ap_csp_p3")
    claimed_in_cycle_2 = _utc(2026, 1, 2, 20, 0)   # cycle 2: [Jan 2 08Z, Jan 3 08Z)
    claimed_in_cycle_3 = _utc(2026, 1, 3, 12, 0)   # cycle 3: [Jan 3 08Z, Jan 4 08Z)
    with app.app_context():
        for classroom in (late, on_time):
            _unclaim(classroom.students[0].seat.id)
            _unclaim(classroom.students[1].seat.id)
            _reconcile(classroom, _T_INITIAL)

        # On time: hourly runs reach seat 0 inside cycle 2 and seat 1 inside cycle 3.
        _reconcile(on_time, _T_DAY_2)
        _claim(on_time.students[0].seat.id, claimed_in_cycle_2)
        _reconcile(on_time, _utc(2026, 1, 2, 21, 0))
        _claim(on_time.students[1].seat.id, claimed_in_cycle_3)
        _reconcile(on_time, _utc(2026, 1, 3, 13, 0))
        _reconcile(on_time, _utc(2026, 1, 4, 18, 0))

        _claim(late.students[0].seat.id, claimed_in_cycle_2)
        _claim(late.students[1].seat.id, claimed_in_cycle_3)
        # Late: one run after a gap spanning cycles 2, 3 and 4.
        result = _reconcile(late, _utc(2026, 1, 4, 18, 0))
        assert result.cycles_created == [2, 3, 4]

        billed = _billing_by_cycle(late)
        assert billed == _billing_by_cycle(on_time)
        positions = {n: {row[0] for row in rows} for n, rows in billed.items()}
        assert positions[1] == {2, 3}
        assert positions[2] == {0, 2, 3}
        assert positions[3] == {0, 1, 2, 3}
        assert positions[4] == {0, 1, 2, 3}


# --------------------------------------------------------------------------- #
# Surviving-state behavior is unchanged
# --------------------------------------------------------------------------- #

def test_DOM_OBL_001__late_fees_on_caught_up_periods_match_on_time_runs(app):
    late = _provision(app, "chemistry_p1", late_penalty=Decimal("5.00"))
    on_time = _provision(app, "ap_csp_p3", late_penalty=Decimal("5.00"))
    with app.app_context():
        _reconcile(late, _T_INITIAL)
        _reconcile(late, _T_LATE)
        _reconcile(on_time, _T_INITIAL)
        _reconcile(on_time, _T_DAY_2)
        _reconcile(on_time, _T_LATE)
        for classroom in (late, on_time):
            _reconcile(classroom, _utc(2026, 1, 4, 18, 0))

        late_fees = _late_fees_by_cycle(late)
        assert late_fees == _late_fees_by_cycle(on_time)
        roster = len(late.students)
        # Grace is one day after the due date ends: by Jan 4 18Z cycles 1 and 2 are past it, cycle 3 is not.
        assert [len(late_fees[n]) for n in (1, 2, 3)] == [roster, roster, 0]


def test_DOM_OBL_001__late_run_expires_ended_period_perks_and_grants_none_unpaid(app):
    classroom = _provision(app, "chemistry_p1", benefits=_HALL_PASS_GRANTS)
    with app.app_context():
        class_id = classroom.class_id
        seat_id = classroom.students[0].seat.id
        _reconcile(classroom, _T_INITIAL)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
            create_ledger_idempotent_transaction(
                idempotency_key=f"fund-seat:{seat_id}", seat_id=seat_id, class_id=class_id,
                amount=Decimal("100.00"), account_type="checking", type="payroll",
                description="Test funding",
            )
        correlation_id = f"rent:{class_id}:{seat_id}:cycle:1"
        with temporal.pinned_clock(_utc(2026, 1, 2, 13, 0)):
            paid = execute_rent_payment(
                class_id, seat_id, correlation_id, idempotency_key=f"pay:{correlation_id}",
            )
        assert paid.success and paid.passes_awarded == 2

        result = _reconcile(classroom, _T_LATE)

        assert result.cycles_created == [2, 3]
        assert result.perks_expired == 2
        perk_grants = EntitlementEvent.query.filter_by(
            class_id=class_id, target_seat_id=seat_id, acquisition_type="PERK", event_type="GRANTED",
        ).count()
        assert perk_grants == 2  # cycle 1's only: the caught-up periods are unpaid


# --------------------------------------------------------------------------- #
# Bounds: the catch-up cap and periods rent was disabled for
# --------------------------------------------------------------------------- #

def test_DOM_OBL_001__catchup_cap_still_bills_every_cycle_across_runs(app):
    classroom = _provision(app, "chemistry_p1")
    with app.app_context():
        class_id = classroom.class_id
        roster = len(classroom.students)
        _reconcile(classroom, _T_INITIAL)

        # May 10 is day 130 of 2026 in class time: 129 periods are owed.
        first = _reconcile(classroom, _utc(2026, 5, 10, 18, 0))
        assert first.reason == "CATCHUP_BOUND_EXCEEDED"
        assert first.cycles_created == list(range(2, 122))
        assert first.assessments_created == 120 * roster

        second = _reconcile(classroom, _utc(2026, 5, 10, 19, 0))
        assert second.cycles_created == list(range(122, 131))
        assert second.assessments_created == 9 * roster

        cycles = _cycles(class_id)
        assert [c.cycle_number for c in cycles] == list(range(1, 131))
        counts = {c.cycle_number: len(_rent_assessments(class_id, c)) for c in cycles}
        assert set(counts.values()) == {roster}, {n: k for n, k in counts.items() if k != roster}

        third = _reconcile(classroom, _utc(2026, 5, 10, 20, 0))
        assert third.cycles_created == [] and third.assessments_created == 0


def test_DOM_OBL_001__no_rent_for_caught_up_periods_rent_was_disabled_for(app):
    """DOM-OBL-001 §IX.15: no seat owes rent for a period that began while rent
    was disabled. A late run after re-enablement bills the ended periods that
    began while rent was enabled, and none that began while it was disabled."""
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        class_id = classroom.class_id
        # The preset classroom's own rent enablement precedes this scenario's.
        earlier = len(get_class_feature_history(class_id, "rent"))
        with temporal.pinned_clock(_SETUP):
            _configure_rent(classroom)
            _claim_roster(classroom)
        _reconcile(classroom, _T_INITIAL)

        with temporal.pinned_clock(_utc(2026, 1, 2, 6, 0)):     # before cycle 2's boundary
            disabled = execute_disable_feature(
                canonical_context=_teacher_context(classroom), class_id=class_id,
                feature="rent", idempotency_key=f"disable:{uuid4().hex}",
            )
        assert disabled.success, disabled.error_message
        # Re-enable through the fixture path, which skips the CWI readiness gate
        # this provisioned class does not meet; only the timeline row matters here.
        with temporal.pinned_clock(_utc(2026, 1, 3, 18, 0)):    # after cycle 3's boundary
            enable_class_feature(class_id=class_id, feature="rent")
        assert [r.economic_version_id is not None
                for r in get_class_feature_history(class_id, "rent")[earlier:]] == [True, False, True]

        result = _reconcile(classroom, _utc(2026, 1, 5, 18, 0))

        assert result.cycles_created == [2, 3, 4, 5]
        counts = {c.cycle_number: len(_rent_assessments(class_id, c)) for c in _cycles(class_id)}
        roster = len(classroom.students)
        # Periods 2 and 3 began while rent was disabled; 4 began after re-enablement;
        # 5 is the current period.
        assert counts == {1: roster, 2: 0, 3: 0, 4: roster, 5: roster}


def test_DOM_OBL_001__seat_claimed_while_rent_was_disabled_is_billed_as_on_time_runs_would(app):
    """DOM-OBL-001 §IX.16: while rent is disabled, new rent assessment stops. A
    seat claimed during a disabled window inside a period that began enabled is
    billed for that period on time only if rent is re-enabled before the period
    ends; the late run must bill it the same way, not by claim time alone."""
    late = _provision(app, "chemistry_p1")
    on_time = _provision(app, "ap_csp_p3")
    # cycle 2: [Jan 2 08Z, Jan 3 08Z) — disabled mid-period, re-enabled before it ends.
    # cycle 3: [Jan 3 08Z, Jan 4 08Z) — disabled mid-period, still off when it ends.
    disable_2, claim_0, enable_2 = _utc(2026, 1, 2, 12, 0), _utc(2026, 1, 2, 14, 0), _utc(2026, 1, 2, 18, 0)
    disable_3, claim_1, enable_4 = _utc(2026, 1, 3, 12, 0), _utc(2026, 1, 3, 14, 0), _utc(2026, 1, 4, 18, 0)
    run_late = _utc(2026, 1, 4, 20, 0)                  # during cycle 4

    def disable(classroom, at):
        with temporal.pinned_clock(at):
            done = execute_disable_feature(
                canonical_context=_teacher_context(classroom), class_id=classroom.class_id,
                feature="rent", idempotency_key=f"disable:{uuid4().hex}",
            )
        assert done.success, done.error_message

    def enable(classroom, at):
        # Fixture path: skips the CWI readiness gate; only the timeline row matters.
        with temporal.pinned_clock(at):
            enable_class_feature(class_id=classroom.class_id, feature="rent")

    with app.app_context():
        for classroom in (late, on_time):
            _unclaim(classroom.students[0].seat.id)
            _unclaim(classroom.students[1].seat.id)
            _reconcile(classroom, _T_INITIAL)

        # On time: hourly runs; the ones while rent is disabled assess nothing.
        _reconcile(on_time, _utc(2026, 1, 2, 9, 0))
        disable(on_time, disable_2)
        _claim(on_time.students[0].seat.id, claim_0)
        _reconcile(on_time, _utc(2026, 1, 2, 15, 0))
        enable(on_time, enable_2)
        _reconcile(on_time, _utc(2026, 1, 2, 19, 0))
        _reconcile(on_time, _utc(2026, 1, 3, 9, 0))
        disable(on_time, disable_3)
        _claim(on_time.students[1].seat.id, claim_1)
        _reconcile(on_time, _utc(2026, 1, 3, 15, 0))
        _reconcile(on_time, _utc(2026, 1, 4, 9, 0))
        enable(on_time, enable_4)
        _reconcile(on_time, run_late)

        # Late: the same timeline and claims, and one run after the gap.
        disable(late, disable_2)
        _claim(late.students[0].seat.id, claim_0)
        enable(late, enable_2)
        disable(late, disable_3)
        _claim(late.students[1].seat.id, claim_1)
        enable(late, enable_4)
        result = _reconcile(late, run_late)
        assert result.cycles_created == [2, 3, 4]

        billed = _billing_by_cycle(late)
        assert billed == _billing_by_cycle(on_time)
        positions = {n: {row[0] for row in rows} for n, rows in billed.items()}
        assert positions[1] == {2, 3}
        assert positions[2] == {0, 2, 3}        # seat 0: rent came back on before cycle 2 ended
        assert positions[3] == {0, 2, 3}        # seat 1: rent stayed off through cycle 3's end
        assert positions[4] == {0, 1, 2, 3}


def test_DOM_OBL_001__no_rent_for_caught_up_periods_before_rent_was_enabled(app):
    """A first due date earlier than the enablement creates the earlier cycles,
    but no seat owes rent for a period that began before rent was enabled (§IX.15)."""
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        class_id = classroom.class_id
        with temporal.pinned_clock(_utc(2026, 1, 3, 9, 0)):     # during cycle 3
            _configure_rent(classroom)
            _claim_roster(classroom)

        result = _reconcile(classroom, _T_LATE)

        assert result.cycles_created == [1, 2, 3]
        counts = {c.cycle_number: len(_rent_assessments(class_id, c)) for c in _cycles(class_id)}
        assert counts == {1: 0, 2: 0, 3: len(classroom.students)}
