"""Disabling rent stops new rent and strands none — DOM-OBL-001 v3.2 §V.8, §IX.15-16.

Holds the ratified rules:

- disabling rent withdraws an untouched advance rent assessment for a period
  that has not begun; any satisfaction commits that period for its seat, and a
  partly paid remainder stays owed;
- a period paid in advance grants its perks when it begins, not at payment,
  and still does so while rent is disabled;
- reconciliation while rent is disabled schedules no successor and assesses
  nothing new, but late fees on surviving debt keep accruing;
- /rent stays reachable while the seat has rent to view or pay, and is absent
  when rent is disabled and nothing survives;
- paying off the surviving rent does not re-enable rent.

The disable FEAT and the /rent route read the real clock, so the rent lineage
here is built relative to it: a weekly cycle that began five days ago, with the
next period already advance-assessed (preview 3 days).
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from uuid import uuid4

from app.feats.base import FEATContext
from app.feats.class_configuration import execute_disable_feature
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_bill_payment, execute_rent_payment, perks_already_granted
from app.feats.satisfy_obligation_feat import execute_satisfy_obligation_waiver
from app.scheduled_tasks import run_rent_reconciliation_job
from app.models import BillCycle, EntitlementEvent, ObligationAssessment
from app.services import obligations_service
from app.services.class_configuration_query_service import is_feature_enabled
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_read_service import derive_display_status
from app.utils.canonical_temporal_resolver import utc_now
from tests.helpers import temporal
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.classroom_initializer import initialize, initialize_as_student
from tests.helpers.ledger import create_ledger_idempotent_transaction
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom


def _configure_rent(classroom, *, late_penalty=Decimal("0.00"), penalty_type="recurring"):
    """Rent enabled, weekly, cycle 1 begun 5 days ago, cycle 2 advance-assessed."""
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    customize_rent_settings(
        classroom.class_id,
        frequency_type="weekly",
        first_rent_due_date=utc_now() - timedelta(days=5),
        grace_period_days=1,
        rent_amount=Decimal("50.00"),
        bill_preview_enabled=True,
        bill_preview_days=3,
        allow_incremental_payment=True,
        late_penalty_amount=late_penalty,
        late_penalty_type=penalty_type,
        late_penalty_frequency_days=1,
        satisfaction_benefits=[{"entitlement_type": "HALL_PASS", "quantity": 2}],
    )


def _reconcile(classroom, reference):
    return execute_reconcile_rent(
        classroom.class_id,
        reference_time_utc=reference,
        idempotency_key=f"reconcile:{uuid4().hex}",
    )


def _cycles(classroom):
    return (
        BillCycle.query.filter_by(class_id=classroom.class_id, internal_ref=f"rent:{classroom.class_id}")
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )


def _rent_assessment_count(classroom):
    return ObligationAssessment.query.filter_by(
        class_id=classroom.class_id, event_type="ASSESSMENT", obligation_type="RENT"
    ).count()


def _rent_correlation(classroom, seat_id, cycle_number):
    return f"rent:{classroom.class_id}:{seat_id}:cycle:{cycle_number}"


def _fund(classroom, seat_id):
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{uuid4().hex}"):
        create_ledger_idempotent_transaction(
            idempotency_key=f"fund:{uuid4().hex}", seat_id=seat_id,
            class_id=classroom.class_id, amount=Decimal("500.00"),
            account_type="checking", type="payroll", description="Test funding",
        )


def _pay(classroom, seat_id, correlation_id, amount=None):
    result = execute_rent_payment(
        classroom.class_id, seat_id, correlation_id,
        idempotency_key=f"pay:{uuid4().hex}", payment_amount=amount,
    )
    assert result.success, result
    return result


def _disable_rent(classroom):
    result = execute_disable_feature(
        canonical_context=CanonicalContext(
            user_id=classroom.teacher_user.id,
            class_id=classroom.class_id,
            seat_id=classroom.teacher_seat.id,
            actor_role="teacher",
        ),
        class_id=classroom.class_id,
        feature="rent",
        idempotency_key=f"disable:{uuid4().hex}",
    )
    assert result.success, result.error_message
    return result


def _state(correlation_id):
    return obligations_service.get_obligation_state(correlation_id)


def _built(app, *, late_penalty=Decimal("0.00"), penalty_type="recurring"):
    classroom = initialize("chemistry_p1", app)
    with app.app_context():
        _configure_rent(classroom, late_penalty=late_penalty, penalty_type=penalty_type)
        _reconcile(classroom, utc_now())
        cycles = _cycles(classroom)
        assert [c.cycle_number for c in cycles] == [1, 2], "cycle 2 must be advance-assessed"
        assert obligations_service.get_current_bill_cycle(
            classroom.class_id, f"rent:{classroom.class_id}"
        ).cycle_number == 1
    return classroom


def test_disabling_rent_withdraws_untouched_advance_rent_and_keeps_committed_periods(app):
    classroom = _built(app)
    with app.app_context():
        untouched, partial, full = (s.seat.id for s in classroom.students[:3])
        for seat_id in (partial, full):
            _fund(classroom, seat_id)
        _pay(classroom, partial, _rent_correlation(classroom, partial, 2), Decimal("20.00"))
        _pay(classroom, full, _rent_correlation(classroom, full, 2))

        _disable_rent(classroom)

        assert _state(_rent_correlation(classroom, untouched, 2)).is_withdrawn
        partly = _state(_rent_correlation(classroom, partial, 2))
        assert partly.is_outstanding and partly.remaining_amount == Decimal("30.00")
        assert _state(_rent_correlation(classroom, full, 2)).is_satisfied
        # The period in effect is not prevented: its rent stays owed for everyone.
        for seat_id in (untouched, partial, full):
            assert _state(_rent_correlation(classroom, seat_id, 1)).is_outstanding


def test_disabling_rent_partway_through_a_partly_paid_preview_period(app):
    """DOM-OBL-001 §V.8, §IX.15-16: the preview cycle (2) is advance-assessed and
    not yet begun when rent is disabled. A partial payment against it commits
    the period (§V.7's withdrawal clause no longer applies once any satisfaction
    is recorded), so disabling rent must leave the committed part alone, keep
    the unpaid remainder owed and payable, and assess its one late fee
    once its own grace boundary lapses — exactly as for any other surviving
    rent debt (§IX.16)."""
    classroom = _built(app, late_penalty=Decimal("5.00"))
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        correlation_id = _rent_correlation(classroom, seat_id, 2)
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, correlation_id, Decimal("20.00"))

        before = _state(correlation_id)
        assert before.is_outstanding and before.remaining_amount == Decimal("30.00")

        _disable_rent(classroom)

        # The committed part stays: the partial payment is untouched by disablement.
        committed = _state(correlation_id)
        assert committed.is_outstanding
        assert committed.remaining_amount == Decimal("30.00")

        def late_fee_correlations():
            return [
                row.correlation_id
                for row in ObligationAssessment.query.filter_by(
                    class_id=classroom.class_id,
                    obligation_type="LATE_FEE",
                    event_type="ASSESSMENT",
                    source_correlation_id=correlation_id,
                ).order_by(ObligationAssessment.id.asc()).all()
            ]

        assert late_fee_correlations() == [], "cycle 2's grace has not lapsed yet"

        # Reconcile well past cycle 2's own grace boundary, with rent disabled
        # throughout. The surviving debt still takes its late fee.
        # The clock is pinned for this and the payment that follows, so both
        # sit on the same controlled timeline instead of the payment reading
        # the real wall clock while reconciliation is told a later instant.
        second = _cycles(classroom)[1]
        past_grace = temporal.calendar_days_later(
            second.grace_boundary_at, 2, class_id=classroom.class_id
        )
        with temporal.pinned_clock(past_grace):
            _reconcile(classroom, past_grace)
            fees_before_payoff = late_fee_correlations()
            assert len(fees_before_payoff) == 1, "surviving preview-period debt takes its one fee"

            # The remainder stays payable: it is not frozen or wiped by disablement.
            _pay(classroom, seat_id, correlation_id, Decimal("30.00"))

        paid_off = _state(correlation_id)
        assert paid_off.is_satisfied
        assert paid_off.remaining_amount == Decimal("0.00")

        # Paying off the principal must not disturb the late fees already
        # assessed against it: the same assessments remain, each still its own
        # valid, outstanding debt (DOM-OBL-001 §IX.16: already-assessed late
        # fees stand on their own once issued).
        assert late_fee_correlations() == fees_before_payoff
        for late_correlation_id in fees_before_payoff:
            assert obligations_service.get_obligation_state(late_correlation_id).is_outstanding

        # One fee per bill (DOM-OBL-001 §IX.8), however long it stays unpaid.
        later = temporal.calendar_days_later(past_grace, 30, class_id=classroom.class_id)
        with temporal.pinned_clock(later):
            _reconcile(classroom, later)
        assert late_fee_correlations() == fees_before_payoff


def test_period_paid_in_advance_grants_perks_when_it_begins_even_while_disabled(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        correlation_id = _rent_correlation(classroom, seat_id, 2)
        _fund(classroom, seat_id)
        # Nothing is granted while any rent is past due (SPEC-STORE-001 §V.A),
        # so period 1 is paid too.
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 1))
        _pay(classroom, seat_id, correlation_id)
        assert not perks_already_granted(classroom.class_id, correlation_id), (
            "payment during the preview window grants nothing early"
        )

        _disable_rent(classroom)
        _run_job_at(_after_second_due_date(classroom))

        assert perks_already_granted(classroom.class_id, correlation_id)


def test_reconcile_while_rent_is_disabled_schedules_and_assesses_nothing(app):
    classroom = _built(app)
    with app.app_context():
        _disable_rent(classroom)
        before = _rent_assessment_count(classroom)
        second = _cycles(classroom)[1]

        result = _reconcile(classroom, second.next_assessment_at + timedelta(days=8))

        assert result.cycles_created == []
        assert [c.cycle_number for c in _cycles(classroom)] == [1, 2]
        assert _rent_assessment_count(classroom) == before


def test_DOM_OBL_001__a_bill_already_carrying_a_late_fee_gets_none_added_while_disabled(app):
    classroom = _built(app, late_penalty=Decimal("5.00"))
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        late_ref = f"rent:{classroom.class_id}:{seat_id}:late"

        def late_fees():
            return ObligationAssessment.query.filter_by(
                class_id=classroom.class_id, internal_ref=late_ref, event_type="ASSESSMENT"
            ).count()

        accrued_before_disable = late_fees()
        assert accrued_before_disable == 1, "cycle 1's grace lapsed four days ago"

        _disable_rent(classroom)
        _reconcile(classroom, utc_now() + timedelta(days=3))

        assert late_fees() == accrued_before_disable == 1


def test_paying_off_surviving_rent_does_not_re_enable_rent(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        _disable_rent(classroom)
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 1))
        assert _state(_rent_correlation(classroom, seat_id, 1)).is_satisfied

        assert not is_feature_enabled(classroom.class_id, "rent")
        second = _cycles(classroom)[1]
        result = _reconcile(classroom, second.next_assessment_at + timedelta(hours=1))
        assert result.cycles_created == []
        # The last scheduled period has ended and none follows it.
        assert obligations_service.get_current_bill_cycle(
            classroom.class_id, f"rent:{classroom.class_id}",
            reference_time_utc=second.next_assessment_at + timedelta(hours=1),
        ) is None


def test_rent_page_stays_reachable_while_rent_survives_disablement(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    with app.app_context():
        _configure_rent(classroom)
        _reconcile(classroom, utc_now())
        _disable_rent(classroom)
        assert _state(_rent_correlation(classroom, student.seat.id, 1)).is_outstanding

    response = client.get("/student/rent")
    assert response.status_code == 200


def test_rent_page_is_absent_when_rent_is_disabled_and_nothing_survives(client, app):
    classroom, _student = initialize_as_student("chemistry_p1", client, app)
    with app.app_context():
        _configure_rent(classroom)
        _disable_rent(classroom)

    response = client.get("/student/rent")
    assert response.status_code == 404


def test_late_fees_follow_the_policy_frozen_on_their_bill(app):
    """Raising the late penalty does not reach bills issued under the old policy."""
    classroom = _built(app, late_penalty=Decimal("5.00"))
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        issued_under = _cycles(classroom)[0].policy_uuid
        customize_rent_settings(classroom.class_id, late_penalty_amount=Decimal("50.00"))

        _reconcile(classroom, utc_now() + timedelta(days=1))

        fees = ObligationAssessment.query.filter_by(
            class_id=classroom.class_id,
            internal_ref=f"rent:{classroom.class_id}:{seat_id}:late",
            event_type="ASSESSMENT",
        ).all()
        assert len(fees) == 1, "the fee assessed under the frozen policy, once"
        assert {fee.policy_uuid for fee in fees} == {issued_under}
        assert {obligations_service.get_obligation_state(f.correlation_id).assessed_amount for f in fees} == {Decimal("5.00")}


def _after_second_due_date(classroom):
    """An hour after cycle 2's due date has ended, when its perks take over."""
    end = temporal.class_day_bounds(
        classroom.class_id,
        temporal.class_date_of(_cycles(classroom)[1].cycle_boundary_at, classroom.class_id),
    )[1]
    return temporal.shifted(end, hours=1)


def _run_job_at(instant):
    with temporal.pinned_clock(instant):
        run_rent_reconciliation_job()


def test_DOM_OBL_001__hourly_job_grants_a_period_paid_before_rent_was_disabled(app):
    classroom = _built(app, late_penalty=Decimal("5.00"))
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        correlation_id = _rent_correlation(classroom, seat_id, 2)
        _fund(classroom, seat_id)
        # Period 1's whole bill, late fees included: nothing of this seat's is past due.
        assert execute_rent_bill_payment(
            classroom.class_id, seat_id, _rent_correlation(classroom, seat_id, 1),
            idempotency_key=f"pay:{uuid4().hex}", payment_amount=None,
        ).fully_paid
        _pay(classroom, seat_id, correlation_id)
        _disable_rent(classroom)
        fees = ObligationAssessment.query.filter_by(
            class_id=classroom.class_id, obligation_type="LATE_FEE"
        ).count()

        _run_job_at(_after_second_due_date(classroom))

        assert perks_already_granted(classroom.class_id, correlation_id)
        # Both bills are settled, so the job adds no fee.
        assert ObligationAssessment.query.filter_by(
            class_id=classroom.class_id, obligation_type="LATE_FEE"
        ).count() == fees


def test_DOM_OBL_001__payment_after_rent_is_disabled_earns_no_new_grant(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        first, second = (_rent_correlation(classroom, seat_id, n) for n in (1, 2))
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, second, Decimal("20.00"))
        _disable_rent(classroom)

        # The period in effect, paid after disablement.
        assert _pay(classroom, seat_id, first).passes_awarded == 0
        # The committed advance period, completed after disablement.
        _pay(classroom, seat_id, second)
        _run_job_at(_after_second_due_date(classroom))

        assert not perks_already_granted(classroom.class_id, first)
        assert not perks_already_granted(classroom.class_id, second)


def test_DOM_OBL_001__waiver_after_rent_is_disabled_unblocks_no_grant(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        second = _rent_correlation(classroom, seat_id, 2)
        _fund(classroom, seat_id)
        # Paid while enabled, but cycle 1 stays owed and is past due.
        _pay(classroom, seat_id, second)
        _disable_rent(classroom)
        execute_satisfy_obligation_waiver(
            _rent_correlation(classroom, seat_id, 1), classroom.class_id, seat_id,
            idempotency_key=f"waive:{uuid4().hex}",
        )

        _run_job_at(_after_second_due_date(classroom))

        # The waiver resolves its bill and grants nothing for either period.
        assert _state(_rent_correlation(classroom, seat_id, 1)).is_satisfied
        assert not perks_already_granted(classroom.class_id, _rent_correlation(classroom, seat_id, 1))
        assert not perks_already_granted(classroom.class_id, second)


def _held_perks(classroom, seat_id):
    return sum(
        derive_display_status(grant.entitlement_id, classroom.class_id) == "purchased"
        for grant in EntitlementEvent.query.filter_by(
            class_id=classroom.class_id, target_seat_id=seat_id,
            acquisition_type="PERK", event_type="GRANTED",
        )
    )


def test_DOM_OBL_001__disabling_rent_neither_shortens_nor_extends_held_perks(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 1))
        assert _held_perks(classroom, seat_id) == 2
        after = _after_second_due_date(classroom)

        _disable_rent(classroom)
        assert _state(_rent_correlation(classroom, seat_id, 2)).is_withdrawn

        before = temporal.shifted(after, hours=-2)  # the due date has an hour left
        _run_job_at(before)
        with temporal.pinned_clock(before):
            assert _held_perks(classroom, seat_id) == 2
        with temporal.pinned_clock(after):
            assert _held_perks(classroom, seat_id) == 0


def test_DOM_OBL_001__paying_while_disabled_restores_no_perk_ended_by_overdue_rent(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        second = _rent_correlation(classroom, seat_id, 2)
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 1))
        _pay(classroom, seat_id, second, Decimal("20.00"))
        _disable_rent(classroom)
        after = _after_second_due_date(classroom)
        _run_job_at(after)

        with temporal.pinned_clock(after):
            assert _held_perks(classroom, seat_id) == 0
            assert _pay(classroom, seat_id, second).passes_awarded == 0
        _run_job_at(after)

        with temporal.pinned_clock(after):
            assert _held_perks(classroom, seat_id) == 0
        assert not perks_already_granted(classroom.class_id, second)


def test_DOM_OBL_001__pre_disablement_bill_going_past_due_ends_perks_as_with_rent_on(app):
    classroom = _built(app)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 1))
        _pay(classroom, seat_id, _rent_correlation(classroom, seat_id, 2), Decimal("20.00"))
        _disable_rent(classroom)
        after = _after_second_due_date(classroom)

        # The period changeover falls at the same instant; hold it off so only
        # the unpaid bill can end the perks.
        with patch("app.services.obligations_service.rent_perk_period_over", return_value=False):
            with temporal.pinned_clock(temporal.shifted(after, hours=-2)):
                assert _held_perks(classroom, seat_id) == 2
            with temporal.pinned_clock(after):
                assert _held_perks(classroom, seat_id) == 0


@pytest.mark.parametrize("penalty_type", ["once", "recurring"])
def test_DOM_OBL_001__job_charges_each_unpaid_bill_one_late_fee_while_rent_is_off(app, penalty_type):
    classroom = _built(app, late_penalty=Decimal("5.00"), penalty_type=penalty_type)
    with app.app_context():
        seat_id = classroom.students[0].seat.id
        first, second = (_rent_correlation(classroom, seat_id, n) for n in (1, 2))
        _fund(classroom, seat_id)
        _pay(classroom, seat_id, second, Decimal("20.00"))  # commits the period
        _disable_rent(classroom)

        def fees(bill):
            return ObligationAssessment.query.filter_by(
                class_id=classroom.class_id, obligation_type="LATE_FEE",
                event_type="ASSESSMENT", source_correlation_id=bill,
            ).count()

        assert (fees(first), fees(second)) == (1, 0), "only the first bill is past grace"
        cycle = _cycles(classroom)[1]
        for days in (3, 10, 40):
            _run_job_at(temporal.calendar_days_later(
                cycle.grace_boundary_at, days, class_id=classroom.class_id
            ))
            assert (fees(first), fees(second)) == (1, 1)
        assert [c.cycle_number for c in _cycles(classroom)] == [1, 2]
