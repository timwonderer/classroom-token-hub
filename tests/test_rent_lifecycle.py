"""End-to-end Rent lifecycle tests (canonical entitlement path).

Covers the corrected rent architecture:

  RentSettings (schedule intent)
    -> rent_schedule_service (class-local date arithmetic)
    -> canonical temporal resolver (class-local-date -> UTC materialization only)
    -> BillCycle (resolved concrete instants, materialized ONCE)
    -> reconcile_rent (FEAT-OBL-002, instant comparison, idempotent)
    -> rent_payment_feat (FEAT-OBL-001, Ledger + PAYMENT + PERK grant atomically)

Key invariants asserted:
  - Reconciliation creates cycle 1 + one RENT ASSESSMENT per claimed student,
    idempotently (re-run is a NOOP producing no duplicates).
  - A later RentSettings change does NOT retroactively move an already
    materialized cycle's three boundaries (INV-CORE-000 non-retroactivity).
  - Catch-up advances to cycle 2 and expires the prior cycle's PERK hall passes
    at the rent boundary.
  - rent_payment_feat posts the ledger debit, records the PAYMENT event, and
    grants the configured PERK hall passes; replay is idempotent; and it refuses
    to overdraft (INSUFFICIENT_FUNDS).

Uses the canonical test initializer (SPEC-TEST-001) and injects
``reference_time_utc`` rather than reading any wall clock (SPEC-TIME-001).
"""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal

from app.extensions import db
from app.feats.base import FEATContext
from app.models import (
    BillCycle, ObligationAssessment, ObligationCommandReservation, EntitlementEvent, Seat,
)
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_payment, execute_rent_bill_payment
from app.services import obligations_service
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize
from tests.helpers.class_domain import enable_class_feature, customize_rent_settings
from tests.helpers.ledger import create_ledger_idempotent_transaction
import pytest

# Rent and hall pass settings are prerequisites here: start from the preset classroom database.
pytestmark = pytest.mark.preset_classroom


def _fund_seat(classroom, student, amount=Decimal("100.00")):
    """Fund a seat's checking so rent/late-fee payments can settle."""
    seat_id = student.seat.id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
        create_ledger_idempotent_transaction(
            idempotency_key=f"fund-seat:{seat_id}",
            seat_id=seat_id,
            class_id=classroom.class_id,
            amount=amount,
            account_type="checking",
            type="payroll",
            description="Test funding",
        )


# Deterministic reference instants (all UTC). Class default tz is
# America/Los_Angeles, so a Jan-1 12:00 UTC instant is still Jan 1 class-local.
_FIRST_DUE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
_T_INITIAL = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
_T_BEFORE_BOUNDARY = datetime(2026, 1, 15, 12, 0, tzinfo=timezone.utc)
_T_AFTER_BOUNDARY = datetime(2026, 2, 1, 12, 0, tzinfo=timezone.utc)
# Perks change over once a due date has ended, class time.
_T_DUE_ENDED = datetime(2026, 1, 2, 12, 0, tzinfo=timezone.utc)
_T_NEXT_DUE_ENDED = datetime(2026, 2, 2, 12, 0, tzinfo=timezone.utc)

_HALL_PASS_GRANTS = [{"entitlement_type": "HALL_PASS", "quantity": 2}]


def _setup_rent_class(classroom):
    """Enable rent and configure a deterministic monthly schedule + PERK grants.

    Must be called inside an app context. Customizes the canonical, already
    provisioned RentSettings row (one-rent-policy-per-class invariant).
    """
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    settings = customize_rent_settings(
        classroom.class_id,
        frequency_type="monthly",
        due_day_of_month=1,
        first_rent_due_date=_FIRST_DUE,
        grace_period_days=3,
        rent_amount=Decimal("50.00"),
        satisfaction_benefits=_HALL_PASS_GRANTS,
        # Late fees OFF by default in this baseline (amount == 0 is the disable
        # signal, matching v1). Late-fee tests opt in with an explicit penalty
        # amount so cycle-mechanics tests stay isolated from late-fee accrual.
        late_penalty_amount=Decimal("0.00"),
    )
    return settings


def _rent_assessments(class_id):
    return (
        ObligationAssessment.query.filter_by(
            class_id=class_id, obligation_type="RENT", event_type="ASSESSMENT"
        )
        .order_by(ObligationAssessment.id.asc())
        .all()
    )


def _bill_cycles(class_id):
    return (
        BillCycle.query.filter_by(class_id=class_id)
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )


def _active_perk_hall_passes(class_id, seat_id):
    """GRANTED PERK HALL_PASS entitlement events with no terminal event yet."""
    granted = (
        EntitlementEvent.query.filter_by(
            class_id=class_id,
            target_seat_id=seat_id,
            entitlement_type="HALL_PASS",
            acquisition_type="PERK",
            event_type="GRANTED",
        )
        .all()
    )
    active = []
    for ev in granted:
        terminal = EntitlementEvent.query.filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_id == ev.entitlement_id,
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        ).first()
        if terminal is None:
            active.append(ev)
    return active


class TestRentReconciliation:
    def test_initial_reconcile_creates_cycle_and_assessments(self, app):
        """First reconcile creates cycle 1 + one RENT ASSESSMENT per claimed seat."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)

            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_INITIAL
            )

            assert result.reason == "CREATED_INITIAL"
            assert result.cycles_created == [1]

            cycles = _bill_cycles(classroom.class_id)
            assert len(cycles) == 1
            assert cycles[0].cycle_number == 1
            assert cycles[0].grace_boundary_at is not None

            assessments = _rent_assessments(classroom.class_id)
            roster_size = len(classroom.students)
            assert roster_size > 0
            assert len(assessments) == roster_size
            # correlation lineage per DOM-OBL-001 convention.
            for a in assessments:
                assert a.correlation_id.endswith(":cycle:1")
                assert a.policy_uuid is not None

    def test_reconcile_is_idempotent(self, app):
        """Re-running reconcile before the boundary is a NOOP with no duplicates."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            first_cycles = len(_bill_cycles(classroom.class_id))
            first_assessments = len(_rent_assessments(classroom.class_id))

            second = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert second.reason == "NOOP"
            assert second.cycles_created == []
            assert second.assessments_created == 0
            assert len(_bill_cycles(classroom.class_id)) == first_cycles
            assert len(_rent_assessments(classroom.class_id)) == first_assessments

    def test_reconcile_requests_each_cycle_as_its_own_succession_command(self, app):
        """Rent creates every cycle through schedule_next_bill_cycle (DOM-OBL-001
        §V.7), cycle 1 included. Each succession is a distinct command named by the
        run (class + reference instant) and the cycle it was evaluated against."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            class_id = classroom.class_id

            execute_reconcile_rent(class_id, reference_time_utc=_T_INITIAL)
            result = execute_reconcile_rent(class_id, reference_time_utc=_T_AFTER_BOUNDARY)
            assert result.cycles_created == [2]

            reservations = (
                ObligationCommandReservation.query.filter_by(class_id=class_id)
                .order_by(ObligationCommandReservation.id.asc())
                .all()
            )
            assert [r.idempotency_key for r in reservations] == [
                f"rent-reconcile:{class_id}:{_T_INITIAL.isoformat()}:after:0",
                f"rent-reconcile:{class_id}:{_T_AFTER_BOUNDARY.isoformat()}:after:1",
            ]
            cycles = _bill_cycles(class_id)
            assert [r.bill_cycle_id for r in reservations] == [c.id for c in cycles]

    def test_reconcile_uses_a_caller_supplied_run_identity(self, app):
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_INITIAL, idempotency_key="rent-run:1"
            )
            [reservation] = ObligationCommandReservation.query.filter_by(
                class_id=classroom.class_id
            ).all()
            assert reservation.idempotency_key == "rent-run:1:after:0"

    def test_settings_change_does_not_move_existing_cycle_boundaries(self, app):
        """A later RentSettings change must not retroactively move cycle 1 boundaries."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)

            cycle1 = _bill_cycles(classroom.class_id)[0]
            frozen_boundary = cycle1.cycle_boundary_at
            frozen_next = cycle1.next_assessment_at
            frozen_grace = cycle1.grace_boundary_at

            # Mutate the schedule intent AFTER the cycle was materialized.
            customize_rent_settings(
                classroom.class_id,
                frequency_type="weekly",
                due_day_of_month=15,
                grace_period_days=10,
            )

            # Re-run reconcile still BEFORE the persisted boundary -> NOOP.
            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )
            assert result.reason == "NOOP"

            db.session.refresh(cycle1)
            assert cycle1.cycle_boundary_at == frozen_boundary
            assert cycle1.next_assessment_at == frozen_next
            assert cycle1.grace_boundary_at == frozen_grace

    def test_catchup_advances_cycle_and_expires_prior_perks(self, app):
        """Catch-up creates cycle 2 and expires the prior cycle's PERK hall passes."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            # Fund the seat and pay cycle-1 rent so PERK hall passes exist.
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-seat:{seat_id}",
                    seat_id=seat_id,
                    class_id=classroom.class_id,
                    amount=Decimal("100.00"),
                    account_type="checking",
                    type="payroll",
                    description="Test funding",
                )
            with temporal.pinned_clock(_T_DUE_ENDED):
                pay = execute_rent_payment(
                    classroom.class_id, seat_id, correlation_id,
                    idempotency_key=f"rent-pay:{correlation_id}:cmd",
                )
            assert pay.success is True
            assert pay.passes_awarded == 2
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 2

            # Advance past the cycle-1 boundary -> cycle 2 + prior-cycle expiry.
            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_NEXT_DUE_ENDED
            )

            assert 2 in result.cycles_created
            assert result.perks_expired >= 2
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 0


class TestRentRosterBackfill:
    """A cycle's frozen ``policy_uuid`` fixes its TERMS (amount, cadence,
    penalty, due dates) -- it must not also freeze its ROSTER. A seat that
    claims after the cycle's first assessment pass must be assessed for the
    CURRENT open cycle on the next reconciliation, never for a cycle that
    already advanced past before they joined, and never silently skipped
    until the cycle after next just because reconciliation ran once already.

    Reproduces a live-test report (2026-09-22): a student who claimed a
    seat the day after rent's cycle 1 was first assessed showed no rent
    obligation at all and would not have gotten one until the cycle
    advanced a month later -- reconcile_rent's genesis/catch-up paths only
    ever assessed the roster at the instant a cycle was created or
    advanced, never on a plain re-run against an already-open cycle.
    """

    def test_seat_claimed_after_initial_reconcile_is_backfilled_into_the_open_cycle(self, app):
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            late_seat_id = classroom.students[0].seat.id

            # Simulate this seat not yet being claimed when cycle 1 was first
            # assessed -- exactly what actually happened live (the seat was
            # claimed one day after reconciliation, not before). Re-fetch the
            # session-attached row rather than mutating the fixture's own
            # ``ProvisionedStudent.seat`` reference, which is a detached
            # snapshot captured at provisioning time -- mutating it silently
            # touches nothing in the database.
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"unclaim:{late_seat_id}"):
                Seat.query.filter_by(id=late_seat_id).update({"claimed_at": None})
                db.session.flush()

            initial = execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            assert initial.reason == "CREATED_INITIAL"
            roster_size = len(classroom.students)
            assessed_seat_ids = {a.seat_id for a in _rent_assessments(classroom.class_id)}
            assert late_seat_id not in assessed_seat_ids
            assert len(assessed_seat_ids) == roster_size - 1

            # The seat claims now, still within cycle 1 (well before its
            # next_assessment_at boundary).
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"claim:{late_seat_id}"):
                Seat.query.filter_by(id=late_seat_id).update({"claimed_at": _T_BEFORE_BOUNDARY})
                db.session.flush()

            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert result.reason == "ROSTER_BACKFILLED"
            assert result.assessments_created == 1
            assert result.cycles_created == []  # never mints a new cycle for this
            assert len(_bill_cycles(classroom.class_id)) == 1

            assessments = _rent_assessments(classroom.class_id)
            assert len(assessments) == roster_size
            late_assessment = next(a for a in assessments if a.seat_id == late_seat_id)
            # Same cycle the rest of the roster was billed under -- not a new
            # cycle, and not retroactively assessed for one that predates them.
            assert late_assessment.correlation_id.endswith(":cycle:1")

    def test_rerun_with_no_roster_change_stays_a_true_noop(self, app):
        """The backfill pass must not turn every idle re-run into a false positive."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)

            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert result.reason == "NOOP"
            assert result.assessments_created == 0


class TestRentPayment:
    def test_pay_rent_posts_debit_records_payment_and_grants_perks(self, app):
        """Happy path: ledger debit + PAYMENT event + PERK hall-pass grants."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-seat:{seat_id}",
                    seat_id=seat_id,
                    class_id=classroom.class_id,
                    amount=Decimal("100.00"),
                    account_type="checking",
                    type="payroll",
                    description="Test funding",
                )

            with temporal.pinned_clock(_T_DUE_ENDED):
                result = execute_rent_payment(
                    classroom.class_id, seat_id, correlation_id,
                    idempotency_key=f"rent-pay:{correlation_id}:cmd",
                )

            assert result.success is True, result.error_message
            assert result.already_satisfied is False
            assert result.amount_paid == Decimal("50.00")
            assert result.passes_awarded == 2
            assert result.transaction_id is not None

            payment = ObligationAssessment.query.filter_by(
                correlation_id=correlation_id, event_type="PAYMENT"
            ).first()
            assert payment is not None
            assert payment.ledger_transaction_id == result.transaction_id

            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 2

    def test_pay_rent_is_idempotent_on_replay(self, app):
        """Replaying a satisfied obligation neither re-charges nor re-grants."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-seat:{seat_id}",
                    seat_id=seat_id,
                    class_id=classroom.class_id,
                    amount=Decimal("100.00"),
                    account_type="checking",
                    type="payroll",
                    description="Test funding",
                )

            first = execute_rent_payment(
                classroom.class_id, seat_id, correlation_id,
                idempotency_key=f"rent-pay:{correlation_id}:cmd",
            )
            assert first.success is True

            payment_count_before = ObligationAssessment.query.filter_by(
                correlation_id=correlation_id, event_type="PAYMENT"
            ).count()
            perks_before = len(_active_perk_hall_passes(classroom.class_id, seat_id))

            # Same command key → a true replay of the same payment command.
            second = execute_rent_payment(
                classroom.class_id, seat_id, correlation_id,
                idempotency_key=f"rent-pay:{correlation_id}:cmd",
            )

            assert second.success is True
            assert second.already_satisfied is True

            payment_count_after = ObligationAssessment.query.filter_by(
                correlation_id=correlation_id, event_type="PAYMENT"
            ).count()
            assert payment_count_after == payment_count_before == 1
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == perks_before

    def test_unaffordable_rent_payment_leaves_obligation_unpaid(self, app):
        """DOM-OBL-001 3.3 §II.C / SPEC-ECON-003 §4.5.1.1 (owner ruling 2026-10-07):
        a rent payment the seat cannot cover leaves rent unpaid rather than
        overdrawing checking. No ledger write, no PAYMENT event, no perks."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            result = execute_rent_payment(
                classroom.class_id, seat_id, correlation_id,
                idempotency_key=f"rent-pay:{correlation_id}:cmd",
            )

            assert result.success is False
            assert result.error_code == "INSUFFICIENT_FUNDS"
            assert ObligationAssessment.query.filter_by(
                correlation_id=correlation_id, event_type="PAYMENT"
            ).first() is None
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 0
            from app.services.ledger_balance_query_service import get_available_balances
            checking, savings = get_available_balances(seat_id, classroom.class_id)
            assert checking == Decimal("0.00")
            assert savings == Decimal("0.00")

    def test_rent_payment_uses_full_shortfall_savings_protection(self, app):
        """When protection is enabled and savings can cover the whole shortfall,
        the payment still succeeds via the full-shortfall transfer (§4.5.1.1A),
        not by overdrawing checking."""
        from app.feats.class_configuration.feat_class_005_economic_engine_evolution import execute_evolve_economic_engine
        from app.services.context_resolver import CanonicalContext

        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id
            teacher_ctx = CanonicalContext(
                user_id=classroom.teacher_user.id, class_id=classroom.class_id,
                seat_id=classroom.teacher_seat.id, actor_role="teacher",
            )
            assert execute_evolve_economic_engine(
                canonical_context=teacher_ctx, class_id=classroom.class_id,
                updates={"overdraft_protection_enabled": True}, feature_list=["banking"],
                idempotency_key="rent:protection-test",
            ).success
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund-savings:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-savings-seat:{seat_id}",
                    seat_id=seat_id, class_id=classroom.class_id,
                    amount=Decimal("100.00"), account_type="savings",
                    type="payroll", description="Test savings funding",
                )

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            result = execute_rent_payment(
                classroom.class_id, seat_id, correlation_id,
                idempotency_key=f"rent-pay:{correlation_id}:cmd",
            )

            assert result.success is True, result.error_message
            assert result.fully_paid is True
            from app.services.ledger_balance_query_service import get_available_balances
            checking, savings = get_available_balances(seat_id, classroom.class_id)
            assert checking == Decimal("0.00")
            assert savings == Decimal("50.00")

    def test_rent_payment_rejects_non_whole_cent_amount(self, app):
        """F4: a NaN or sub-cent amount is refused before any mutation, rather
        than raising mid-write or silently rounding to a different amount than
        the one reported paid."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            student = classroom.students[0]
            seat_id = student.seat.id
            _fund_seat(classroom, student)
            customize_rent_settings(classroom.class_id, allow_incremental_payment=True)

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            correlation_id = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            for bad in (
                Decimal("NaN"), Decimal("Infinity"), Decimal("0.001"), Decimal("-5.00"),
                Decimal("1e999999"),  # absurd exponent: quantize() itself must not raise
            ):
                result = execute_rent_payment(
                    classroom.class_id, seat_id, correlation_id,
                    idempotency_key=f"rent-pay:{correlation_id}:bad:{bad}",
                    payment_amount=bad,
                )
                assert result.success is False
                assert result.error_code == "INVALID_AMOUNT"
            assert ObligationAssessment.query.filter_by(
                correlation_id=correlation_id, event_type="PAYMENT"
            ).first() is None


def _late_fee_assessments(class_id, seat_id):
    return (
        ObligationAssessment.query.filter_by(
            class_id=class_id, seat_id=seat_id,
            obligation_type="LATE_FEE", event_type="ASSESSMENT",
        )
        .order_by(ObligationAssessment.id.asc())
        .all()
    )


class TestRentLateFees:
    """Late fees are their own immutable obligations that ARISE FROM delinquent rent."""

    def test_late_fee_assessed_once_past_grace_when_rent_unpaid(self, app):
        """Past grace with unpaid rent → one LATE_FEE obligation with its own
        correlation and a lawful source_correlation_id back to the rent."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
            )
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert result.late_fees_created >= 1
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"
            late = _late_fee_assessments(classroom.class_id, seat_id)
            assert len(late) == 1
            # Own identity; lineage is a persisted reference, never string-parsed.
            assert late[0].correlation_id == f"{rent_corr}:late:1"
            assert late[0].source_correlation_id == rent_corr
            assert late[0].bill_cycle_id is not None
            # Amount resolves to the configured penalty, not the rent principal.
            assert obligations_service.resolve_assessment_amount(late[0]) == Decimal("10.00")

    def test_late_fee_once_is_idempotent(self, app):
        """Re-running reconcile past grace does not duplicate the once late fee."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
            )
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)
            again = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert again.late_fees_created == 0
            assert len(_late_fee_assessments(classroom.class_id, seat_id)) == 1

    def test_no_late_fee_when_rent_paid(self, app):
        """A seat that paid its rent accrues no late fee, even past grace."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
            )
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            _fund_seat(classroom, student)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"
            paid = execute_rent_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"rent-pay:{rent_corr}:cmd",
            )
            assert paid.fully_paid is True

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)

            assert len(_late_fee_assessments(classroom.class_id, seat_id)) == 0

    def test_late_fee_recurring_accrues_multiple_periods(self, app):
        """Recurring penalty accrues one obligation per elapsed frequency window."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("5.00"),
                late_penalty_type="recurring",
                late_penalty_frequency_days=3,
            )
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            # Jan 15 is ~11 days past a Jan-4 grace boundary → several 3-day windows.
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)

            late = _late_fee_assessments(classroom.class_id, seat_id)
            assert len(late) >= 2
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"
            # Sequential, well-formed correlations; all share the lawful source ref.
            for n, a in enumerate(late, start=1):
                assert a.correlation_id == f"{rent_corr}:late:{n}"
                assert a.source_correlation_id == rent_corr

    def test_INV_ARC_015__recurring_late_fee_period_starts_at_class_midnight_across_fall_back(self, app):
        """INV-ARC-015 §VIII.1: a recurring late-fee period begins at class-local
        midnight, not after N x 24 hours. Grace lapses at 00:00 PDT on Oct 30;
        with a 3-day cadence the second period begins at 00:00 PST on Nov 2. The
        Nov 1 fall-back makes that 73 hours later, so a 24-hour count ticked an
        hour early, at 23:00 PST on Nov 1."""
        from types import SimpleNamespace
        from app.feats.reconcile_rent_feat import _late_fee_periods_elapsed

        classroom = initialize("chemistry_p1", app)  # America/Los_Angeles
        settings = SimpleNamespace(
            class_id=classroom.class_id,
            late_penalty_type="recurring",
            late_penalty_frequency_days=3,
        )
        grace = datetime(2026, 10, 30, 7, 0, tzinfo=timezone.utc)  # 00:00 PDT Oct 30
        with app.app_context():
            def periods(now):
                return _late_fee_periods_elapsed(settings, grace, now)

            assert periods(grace) == 1
            # 23:30 PST Nov 1: 72.5 h elapsed, but still the class day of Nov 1.
            assert periods(datetime(2026, 11, 2, 7, 30, tzinfo=timezone.utc)) == 1
            # 00:00 PST Nov 2: the class-local midnight 3 days after Oct 30.
            assert periods(datetime(2026, 11, 2, 8, 0, tzinfo=timezone.utc)) == 2
            # 00:00 PST Nov 5 (no DST change): the third period.
            assert periods(datetime(2026, 11, 5, 7, 59, tzinfo=timezone.utc)) == 2
            assert periods(datetime(2026, 11, 5, 8, 0, tzinfo=timezone.utc)) == 3

    def test_late_fee_disabled_when_penalty_amount_zero(self, app):
        """No penalty configured (amount 0) → no late fee obligations at all."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id, late_penalty_amount=Decimal("0.00"),
            )
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            result = execute_reconcile_rent(
                classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY
            )

            assert result.late_fees_created == 0
            assert len(_late_fee_assessments(classroom.class_id, seat_id)) == 0

    def test_late_fee_obligation_is_payable(self, app):
        """A LATE_FEE obligation can be settled through the payment FEAT; it grants
        no satisfaction PERKs (those are a RENT-only benefit)."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
            )
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)
            _fund_seat(classroom, student)

            late = _late_fee_assessments(classroom.class_id, seat_id)[0]
            result = execute_rent_payment(
                classroom.class_id, seat_id, late.correlation_id,
                idempotency_key=f"late-pay:{late.correlation_id}:cmd",
            )

            assert result.success is True, result.error_message
            assert result.fully_paid is True
            assert result.amount_paid == Decimal("10.00")
            assert result.passes_awarded == 0  # late fee grants no perks
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 0


class TestRentPartialPayments:
    """Partial payments accumulate under ONE obligation correlation."""

    def test_partial_payments_share_one_correlation_and_satisfy(self, app):
        """REQUIRED regression: multiple PAYMENT events may share one assessment
        correlation, and their magnitudes sum to satisfy the obligation."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id, allow_incremental_payment=True,
            )
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            _fund_seat(classroom, student)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            first = execute_rent_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"rent-pay:{rent_corr}:cmd-1",
                payment_amount=Decimal("20.00"),
            )
            second = execute_rent_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"rent-pay:{rent_corr}:cmd-2",
                payment_amount=Decimal("30.00"),
            )

            assert first.success is True and first.fully_paid is False
            assert first.amount_paid == Decimal("20.00")
            assert second.success is True and second.fully_paid is True
            assert second.amount_paid == Decimal("30.00")

            payments = ObligationAssessment.query.filter_by(
                correlation_id=rent_corr, event_type="PAYMENT"
            ).all()
            # Two PAYMENT events, ONE shared correlation.
            assert len(payments) == 2
            assert {p.correlation_id for p in payments} == {rent_corr}
            assert obligations_service.get_paid_magnitude(rent_corr) == Decimal("50.00")

    def test_partial_grants_perks_only_on_fully_paid_transition(self, app):
        """PERKs are awarded exactly once, on the command that completes payment."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id, allow_incremental_payment=True,
            )
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            _fund_seat(classroom, student)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            with temporal.pinned_clock(_T_DUE_ENDED):
                first = execute_rent_payment(
                    classroom.class_id, seat_id, rent_corr,
                    idempotency_key=f"rent-pay:{rent_corr}:cmd-1",
                    payment_amount=Decimal("20.00"),
                )
            assert first.passes_awarded == 0
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 0

            with temporal.pinned_clock(_T_DUE_ENDED):
                second = execute_rent_payment(
                    classroom.class_id, seat_id, rent_corr,
                    idempotency_key=f"rent-pay:{rent_corr}:cmd-2",
                    payment_amount=Decimal("30.00"),
                )
            assert second.passes_awarded == 2
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 2

    def test_partial_rejected_when_incremental_disabled(self, app):
        """A sub-total payment is refused when the class disables incremental pay."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id, allow_incremental_payment=False,
            )
            student = classroom.students[0]
            seat_id = student.seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            _fund_seat(classroom, student)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            result = execute_rent_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"rent-pay:{rent_corr}:cmd",
                payment_amount=Decimal("20.00"),
            )

            assert result.success is False
            assert result.error_code == "PARTIAL_NOT_ALLOWED"
            assert ObligationAssessment.query.filter_by(
                correlation_id=rent_corr, event_type="PAYMENT"
            ).first() is None


class TestRentViewLateFees:
    """The RENT student view surfaces late fees as a SEPARATE grouped list,
    never folded into the rent principal's remaining balance."""

    def test_rent_view_surfaces_late_fees_separately(self, app):
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            from app.services.obligation_view_model import build_student_obligation_view

            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
            )
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)

            view = build_student_obligation_view(
                seat_id=seat_id, class_id=classroom.class_id, obligation_type="RENT",
            )

            # Rent principal remaining is unchanged by the late fee (not folded in).
            assert view.current_period["remaining_amount"] == Decimal("50.00")
            # Late fee surfaced as its own grouped row with lawful lineage.
            assert len(view.late_fees) == 1
            fee = view.late_fees[0]
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"
            assert fee["source_correlation_id"] == rent_corr
            assert fee["amount_due"] == Decimal("10.00")
            assert fee["is_paid"] is False
            assert view.late_fees_total_due == Decimal("10.00")

    def test_rent_view_has_no_late_fees_when_none_assessed(self, app):
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            from app.services.obligation_view_model import build_student_obligation_view

            _setup_rent_class(classroom)  # baseline: late fees off
            seat_id = classroom.students[0].seat.id

            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)

            view = build_student_obligation_view(
                seat_id=seat_id, class_id=classroom.class_id, obligation_type="RENT",
            )

            assert view.late_fees == []
            assert view.late_fees_total_due == Decimal("0.00")


class TestRentBillGroupPayment:
    """A rent bill (rent principal + its late fees) settles as one lineage."""

    def _prime_bill_with_late_fee(self, app, classroom):
        """Assess cycle-1 rent + a $10 once late fee for students[0]; fund the seat."""
        _setup_rent_class(classroom)
        customize_rent_settings(
            classroom.class_id,
            late_penalty_amount=Decimal("10.00"),
            late_penalty_type="once",
        )
        student = classroom.students[0]
        seat_id = student.seat.id
        execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
        execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)
        _fund_seat(classroom, student)
        return student, seat_id

    def test_full_bill_payment_settles_rent_and_late_fee(self, app):
        """Paying the bill in full satisfies both obligations; rent grants perks,
        the late fee grants none; the group is fully paid."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            student, seat_id = self._prime_bill_with_late_fee(app, classroom)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            with temporal.pinned_clock(_T_BEFORE_BOUNDARY):
                result = execute_rent_bill_payment(
                    classroom.class_id, seat_id, rent_corr,
                    idempotency_key=f"bill:{rent_corr}:cmd",
                )

            assert result.success is True, result.error_message
            assert result.fully_paid is True
            assert result.amount_paid == Decimal("60.00")  # 50 rent + 10 late fee
            assert result.passes_awarded == 2               # rent perks only
            assert result.remaining_after == Decimal("0.00")

            # Both obligations satisfied under their own correlations.
            assert obligations_service.get_paid_magnitude(rent_corr) == Decimal("50.00")
            assert obligations_service.get_paid_magnitude(f"{rent_corr}:late:1") == Decimal("10.00")

    def test_partial_bill_payment_applies_rent_first(self, app):
        """A partial bill payment settles the rent principal before any late fee."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(
                classroom.class_id,
                late_penalty_amount=Decimal("10.00"),
                late_penalty_type="once",
                allow_incremental_payment=True,
            )
            student = classroom.students[0]
            seat_id = student.seat.id
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_BEFORE_BOUNDARY)
            _fund_seat(classroom, student)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            # Pay $55 of the $60 bill: rent ($50) fully, late fee ($10) partially ($5).
            result = execute_rent_bill_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"bill:{rent_corr}:cmd",
                payment_amount=Decimal("55.00"),
            )

            assert result.success is True, result.error_message
            assert result.fully_paid is False
            assert result.amount_paid == Decimal("55.00")
            assert result.remaining_after == Decimal("5.00")
            assert obligations_service.get_paid_magnitude(rent_corr) == Decimal("50.00")
            assert obligations_service.get_paid_magnitude(f"{rent_corr}:late:1") == Decimal("5.00")

    def test_bill_payment_replay_is_idempotent(self, app):
        """Replaying the same bill command neither re-charges nor re-grants."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            student, seat_id = self._prime_bill_with_late_fee(app, classroom)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"

            first = execute_rent_bill_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"bill:{rent_corr}:cmd",
            )
            assert first.fully_paid is True

            payments_before = ObligationAssessment.query.filter(
                ObligationAssessment.event_type == "PAYMENT",
                ObligationAssessment.correlation_id.in_([rent_corr, f"{rent_corr}:late:1"]),
            ).count()
            perks_before = len(_active_perk_hall_passes(classroom.class_id, seat_id))

            second = execute_rent_bill_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=f"bill:{rent_corr}:cmd",
            )

            assert second.success is True
            assert second.fully_paid is True
            assert second.amount_paid == Decimal("0.00")

            payments_after = ObligationAssessment.query.filter(
                ObligationAssessment.event_type == "PAYMENT",
                ObligationAssessment.correlation_id.in_([rent_corr, f"{rent_corr}:late:1"]),
            ).count()
            assert payments_after == payments_before
            assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == perks_before

    def test_bill_replay_of_partial_payment_is_not_rescreened_against_spent_funds(self, app):
        """A double-click/back-button replay of an already-accepted PARTIAL bill
        payment must return the same outcome, not INSUFFICIENT_FUNDS, even
        though the seat's balance this command itself already spent is now
        lower than the (unchanged) requested amount.

        Regression for a real review finding: the F1-F4 aggregate
        affordability screen in ``pay_rent_bill`` must resolve whether this
        exact command already posted a slice BEFORE re-checking current
        funds — not re-screen the original request against the post-debit
        balance, which would wrongly refuse the command's own accepted
        charge. Uses a single obligation (no late fee) so the per-slice
        amount on replay is bound by the unchanged remaining *budget*, not by
        the obligation's own remaining balance — exactly the "$20 of a $50
        bill, funded with exactly $20" scenario the fix addresses."""
        classroom = initialize("chemistry_p1", app)
        with app.app_context():
            _setup_rent_class(classroom)
            customize_rent_settings(classroom.class_id, allow_incremental_payment=True)
            student = classroom.students[0]
            seat_id = student.seat.id
            execute_reconcile_rent(classroom.class_id, reference_time_utc=_T_INITIAL)
            rent_corr = f"rent:{classroom.class_id}:{seat_id}:cycle:1"
            key = f"bill:{rent_corr}:partial-cmd"

            # Fund exactly the amount this command will request — less than
            # the $50 rent owed — so nothing is left over afterward.
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-seat:{seat_id}",
                    seat_id=seat_id, class_id=classroom.class_id,
                    amount=Decimal("20.00"), account_type="checking",
                    type="payroll", description="Fund exactly the partial payment",
                )

            first = execute_rent_bill_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=key, payment_amount=Decimal("20.00"),
            )
            assert first.success is True, first.error_message
            assert first.fully_paid is False
            assert first.amount_paid == Decimal("20.00")
            assert first.remaining_after == Decimal("30.00")

            from app.services.ledger_balance_query_service import get_available_balances
            checking, _ = get_available_balances(seat_id, classroom.class_id)
            assert checking == Decimal("0.00")  # the $20 is gone; a fresh $20 debit would fail

            # Replay the SAME command (double-click / back-button). It must
            # return the same outcome, not INSUFFICIENT_FUNDS.
            second = execute_rent_bill_payment(
                classroom.class_id, seat_id, rent_corr,
                idempotency_key=key, payment_amount=Decimal("20.00"),
            )
            assert second.success is True, second.error_message
            assert second.amount_paid == first.amount_paid
            assert second.remaining_after == first.remaining_after

            checking_after, _ = get_available_balances(seat_id, classroom.class_id)
            assert checking_after == Decimal("0.00")  # the replay moved no new money


def test_funded_rent_replay_preserves_original_principal_and_perks(app):
    from app.feats.class_configuration.feat_class_005_economic_engine_evolution import execute_evolve_economic_engine
    from app.services.context_resolver import CanonicalContext
    from app.models import Transaction
    from tests.helpers.ledger import record_ledger_fixture
    classroom = initialize('chemistry_p1', app)
    _setup_rent_class(classroom)
    seat_id = classroom.students[0].seat.id
    teacher_ctx = CanonicalContext(user_id=classroom.teacher_user.id, class_id=classroom.class_id,
        seat_id=classroom.teacher_seat.id, actor_role='teacher')
    assert execute_evolve_economic_engine(canonical_context=teacher_ctx, class_id=classroom.class_id,
        updates={'overdraft_protection_enabled': True}, feature_list=['banking'],
        idempotency_key='rent:protected').success
    # Perks belong to their period and start once its due date has ended.
    due = temporal.calendar_days_later(temporal.now(), -1)
    customize_rent_settings(classroom.class_id, first_rent_due_date=due)
    execute_reconcile_rent(classroom.class_id, reference_time_utc=due)
    correlation_id = f'rent:{classroom.class_id}:{seat_id}:cycle:1'
    with FEATContext('FEAT-LED-001', idempotency_key='rent:funded-seed'):
        record_ledger_fixture(seat_id=seat_id, class_id=classroom.class_id, amount=Decimal('2.00'))
        record_ledger_fixture(seat_id=seat_id, class_id=classroom.class_id,
            account_type='savings', amount=Decimal('100.00'))
    db.session.commit()
    key = 'rent:funded-replay'
    first = execute_rent_payment(classroom.class_id, seat_id, correlation_id, idempotency_key=key)
    assert first.success and first.passes_awarded == 2
    ledger_key = f'rent-payment:{key}:principal'
    ids = [row.id for row in Transaction.query.filter_by(idempotency_key=ledger_key).all()]
    assert len(ids) == 3
    execute_evolve_economic_engine(canonical_context=teacher_ctx, class_id=classroom.class_id,
        updates={'overdraft_protection_enabled': False}, feature_list=['banking'],
        idempotency_key='rent:unprotected')
    replay = execute_rent_payment(classroom.class_id, seat_id, correlation_id, idempotency_key=key)
    assert replay.success and replay.transaction_id == first.transaction_id
    assert replay.amount_paid == first.amount_paid and replay.passes_awarded == 0
    assert len(_active_perk_hall_passes(classroom.class_id, seat_id)) == 2
    assert [row.id for row in Transaction.query.filter_by(idempotency_key=ledger_key).all()] == ids
