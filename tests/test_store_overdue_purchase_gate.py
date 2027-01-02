"""While rent is overdue, only a product marked available despite it may be bought.

SPEC-STORE-001 §IV.D carries overdue purchase permission on one explicit
product flag. The purchase FEAT used to also wave through any product linked
as a rent satisfaction benefit, and the form only offers the flag on
rent-linked items, so the flag could never change an outcome. A rent perk is
granted through FEAT-OBL-003, never through the purchase path, so linkage is
not purchase authorization.
"""

import uuid
from datetime import date, datetime, timezone
from decimal import Decimal
from unittest.mock import patch

import pytest

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_bill_payment
from app.feats.satisfy_obligation_feat import execute_satisfy_obligation_waiver
from app.feats.store_purchase_feat import execute_store_purchase
from app.models import EntitlementEvent, ObligationAssessment, PendingAction, Transaction
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_read_service import derive_display_status
from app.services.interpretation.obligation_outcome import (
    OUTCOME_UNSATISFIED,
    OUTCOME_WAIVED,
    interpret_obligations,
)
from app.services.obligation_view_model import (
    build_class_obligation_summary,
    build_student_obligation_view,
    get_outstanding_rent_by_seat,
)
from app.services.obligations_service import is_rent_bill_satisfied
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, provision_classroom
from tests.helpers.class_domain import (
    customize_rent_settings,
    disable_class_feature,
    enable_class_feature,
)
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.store_products import publish_store_product

pytestmark = [pytest.mark.regression, pytest.mark.preset_classroom]

_FIRST_DUE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
_PAST_GRACE = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


def _rent_class(first_due, late_penalty="0.00", allow_incremental_payment=True, **rent_settings):
    classroom = provision_classroom("chemistry_p1")
    student = classroom.students[0]
    enable_class_feature(class_id=classroom.class_id, feature="rent")
    with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"overdue-gate:fund:{student.seat_id}"):
        create_ledger_idempotent_transaction(
            idempotency_key=f"overdue-gate-fund:{student.seat_id}",
            seat_id=student.seat_id,
            class_id=classroom.class_id,
            amount=Decimal("500.00"),
            account_type="checking",
            type="payroll",
            description="Overdue gate test funding",
        )

    products = {}
    for name, essential in (("linked", False), ("linked_essential", True)):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"overdue-gate:publish:{name}"):
            products[name] = publish_store_product(
                class_id=classroom.class_id,
                entitlement_type="DELAYED_USE",
                created_by_seat_id=classroom.teacher_seat_id,
                name=f"Overdue gate {name}",
                price="5.00",
                available_with_overdue_obligations=essential,
            )
    customize_rent_settings(
        classroom.class_id,
        frequency_type="monthly",
        due_day_of_month=1,
        first_rent_due_date=first_due,
        grace_period_days=rent_settings.pop("grace_period_days", 3),
        rent_amount=rent_settings.pop("rent_amount", Decimal("50.00")),
        late_penalty_amount=Decimal(late_penalty),
        allow_incremental_payment=allow_incremental_payment,
        prevent_purchase_when_late=True,
        **rent_settings,
        satisfaction_benefits=[
            {
                "entitlement_type": "DELAYED_USE",
                "quantity": 1,
                "product_lineage_uuid": product.product_lineage_uuid,
            }
            for product in products.values()
        ],
    )
    execute_reconcile_rent(classroom.class_id, reference_time_utc=first_due)
    db.session.commit()

    return {
        "classroom": classroom,
        "products": products,
        "context": CanonicalContext(
            user_id=student.user_id,
            class_id=classroom.class_id,
            seat_id=student.seat_id,
            actor_role="student",
        ),
    }


@pytest.fixture
def late_class(app):
    with app.app_context():
        # Cycle 1 falls due on 2026-01-01 and is never paid.
        late = _rent_class(_FIRST_DUE)
        context = late["context"]
        rent_view = build_student_obligation_view(context.seat_id, context.class_id, "RENT")
        period = rent_view.current_period if rent_view else {}
        assert period.get("is_late") or period.get("is_past_due"), "fixture must leave rent overdue"
        yield late


def _buy(late_class, name):
    return execute_store_purchase(
        canonical_context=late_class["context"],
        policy_uuid=late_class["products"][name].policy_uuid,
        quantity=1,
        idempotency_key=f"overdue-gate-buy:{uuid.uuid4().hex}",
    )


def test_rent_linked_product_without_the_overdue_flag_is_blocked_while_late(app, late_class):
    with app.app_context():
        result = _buy(late_class, "linked")

        assert result.success is False
        assert result.error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"
        classroom = late_class["classroom"]
        seat_id = late_class["context"].seat_id
        assert EntitlementEvent.query.filter_by(
            class_id=classroom.class_id,
            target_seat_id=seat_id,
            product_id=late_class["products"]["linked"].product_lineage_uuid,
        ).count() == 0
        assert Transaction.query.filter_by(
            class_id=classroom.class_id, seat_id=seat_id, type="purchase",
        ).count() == 0


def test_product_marked_available_when_overdue_can_be_bought_while_late(app, late_class):
    with app.app_context():
        result = _buy(late_class, "linked_essential")

        assert result.success is True, result.error_message
        assert result.quantity_granted == 1


def _bill(rented, kind="RENT"):
    context = rented["context"]
    return ObligationAssessment.query.filter_by(
        class_id=context.class_id, seat_id=context.seat_id,
        obligation_type=kind, event_type="ASSESSMENT",
    )


def _pay_first_bill(rented, amount):
    context = rented["context"]
    return execute_rent_bill_payment(
        context.class_id, context.seat_id, _bill(rented).one().correlation_id,
        idempotency_key=f"overdue-gate-pay:{uuid.uuid4().hex}", payment_amount=amount,
    )


def _reconcile_at(rented, instant):
    execute_reconcile_rent(rented["context"].class_id, reference_time_utc=instant)
    db.session.commit()


def _perks(rented):
    context = rented["context"]
    return EntitlementEvent.query.filter_by(
        class_id=context.class_id, target_seat_id=context.seat_id,
        acquisition_type="PERK", event_type="GRANTED",
    ).count()


def test_later_past_due_rent_blocks_after_an_older_bill_is_paid_in_full(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, datetime(2026, 1, 10, 12, tzinfo=timezone.utc))
        _pay_first_bill(rented, Decimal("60.00"))
        _reconcile_at(rented, datetime(2026, 2, 1, 12, tzinfo=timezone.utc))

        assert _buy(rented, "linked").error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"


def _due_day_end(rented, on):
    """24:00 class-local on ``on``; the class is in Los Angeles, so UTC is already the next day."""
    return temporal.class_day_bounds(rented["context"].class_id, on)[1]


def test_restriction_starts_when_the_due_date_ends_and_the_fee_waits_for_grace(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        context = rented["context"]
        class_id = context.class_id
        day_end = _due_day_end(rented, date(2026, 1, 1))

        def period():
            return build_student_obligation_view(context.seat_id, class_id, "RENT").current_period

        with temporal.pinned_clock(temporal.shifted(day_end, seconds=-1)):
            assert _buy(rented, "linked").success is True
            assert period()["is_past_due"] is False and period()["days_until_due"] == 0
        inside_grace = temporal.shifted(day_end, seconds=1)
        _reconcile_at(rented, inside_grace)
        assert _bill(rented, "LATE_FEE").count() == 0
        with temporal.pinned_clock(inside_grace):
            assert _buy(rented, "linked").error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"
            assert period()["is_past_due"] is True and period()["is_late"] is False
            summary = build_class_obligation_summary(class_id, "RENT")
            assert "past_due_grace" in {row["status"] for row in summary.student_rows}


@pytest.mark.parametrize("grace_days", [0, 2])
def test_DOM_OBL_001__grace_counts_from_the_end_of_the_due_date(app, grace_days):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00", grace_period_days=grace_days)
        context = rented["context"]
        class_id = context.class_id
        last_day = date(2026, 1, 1 + grace_days)
        fee_after = _due_day_end(rented, last_day)

        def period():
            return build_student_obligation_view(context.seat_id, class_id, "RENT").current_period

        # Hourly runs up to and including 24:00 of the last grace day charge nothing.
        for instant in (temporal.class_wall_time(class_id, date(2026, 1, 1), 1),
                        temporal.shifted(fee_after, hours=-1), fee_after):
            _reconcile_at(rented, instant)
            assert _bill(rented, "LATE_FEE").count() == 0, instant
            with temporal.pinned_clock(instant):
                assert period()["is_late"] is False
                assert period()["grace_end"] == fee_after
                assert period()["grace_last_day"] == last_day

        for hours in (0, 1, 24):
            instant = temporal.shifted(fee_after, seconds=1, hours=hours)
            _reconcile_at(rented, instant)
            assert _bill(rented, "LATE_FEE").count() == 1, instant
        with temporal.pinned_clock(instant):
            assert period()["is_late"] is True


def test_principal_alone_does_not_lift_but_the_whole_bill_does(app):
    with app.app_context(), temporal.pinned_clock(_PAST_GRACE):
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, datetime(2026, 1, 10, 12, tzinfo=timezone.utc))

        first = _pay_first_bill(rented, Decimal("50.00"))
        assert first.passes_awarded == 0 and _perks(rented) == 0
        assert _buy(rented, "linked").error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"
        period = build_student_obligation_view(
            rented["context"].seat_id, rented["context"].class_id, "RENT").current_period
        assert period["is_paid"] is False and period["is_past_due"] is True

        rest = _pay_first_bill(rented, Decimal("10.00"))
        assert rest.passes_awarded == 2 and _perks(rented) == 2
        assert _buy(rented, "linked").error_code != "RENT_PAST_DUE_PURCHASE_BLOCKED"


def test_DOM_OBL_001__fee_paid_after_the_period_ended_grants_no_perks(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, _PAST_GRACE)
        with temporal.pinned_clock(_PAST_GRACE):
            _pay_first_bill(rented, Decimal("50.00"))

        with temporal.pinned_clock(datetime(2026, 2, 2, 12, tzinfo=timezone.utc)):
            rest = _pay_first_bill(rented, Decimal("10.00"))

        assert rest.success is True and rest.fully_paid is True
        assert rest.passes_awarded == 0 and _perks(rented) == 0


def test_fee_paid_on_a_bill_that_already_has_its_perks_grants_none(app):
    with app.app_context(), temporal.pinned_clock(_PAST_GRACE):
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, _PAST_GRACE)
        # Perks granted on the rent alone, as payments did before the whole-bill rule.
        with patch("app.services.obligations_service.is_rent_bill_satisfied", return_value=True), \
                patch("app.services.obligations_service.seat_has_past_due_obligation", return_value=False):
            assert _pay_first_bill(rented, Decimal("50.00")).passes_awarded == 2

        rest = _pay_first_bill(rented, Decimal("10.00"))

        assert rest.fully_paid is True
        assert rest.passes_awarded == 0 and _perks(rented) == 2


def test_waiving_the_unpaid_rent_lifts_the_restriction(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE)
        context = rented["context"]
        assert _buy(rented, "linked").success is False

        execute_satisfy_obligation_waiver(
            _bill(rented).one().correlation_id, context.class_id, context.seat_id,
            idempotency_key=f"overdue-gate-waive:{uuid.uuid4().hex}",
        )

        result = _buy(rented, "linked")
        assert result.success is True, result.error_message


def test_item_already_held_can_still_be_redeemed_while_past_due(app, client):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE)
        student = rented["classroom"].students[0]
        context = rented["context"]
        due = temporal.class_wall_time(context.class_id, date(2026, 1, 1), 0)
        with temporal.pinned_clock(due):
            assert _buy(rented, "linked").success is True
        held = EntitlementEvent.query.filter_by(
            class_id=context.class_id, target_seat_id=context.seat_id, event_type="GRANTED",
        ).one().entitlement_id

        login_student(client, student)
        response = client.post(
            "/api/use-item",
            json={"entitlement_id": held, "passphrase": student.passphrase, "details": "now"},
        )

        assert response.status_code == 200, response.data
        assert PendingAction.query.filter_by(entitlement_id=held).count() == 1


def _open_perks(rented):
    context = rented["context"]
    return len([
        grant for grant in EntitlementEvent.query.filter_by(
            class_id=context.class_id, target_seat_id=context.seat_id,
            acquisition_type="PERK", event_type="GRANTED",
        ).all()
        if derive_display_status(grant.entitlement_id, context.class_id) == "purchased"
    ])


def _pay_bill(rented, bill, amount=Decimal("50.00")):
    context = rented["context"]
    return execute_rent_bill_payment(
        context.class_id, context.seat_id, bill.correlation_id,
        idempotency_key=f"overdue-gate-pay:{uuid.uuid4().hex}", payment_amount=amount,
    )


def _bills_in_order(rented):
    return _bill(rented).order_by(ObligationAssessment.id.asc()).all()


def _second_period(app):
    """January is unpaid and February is the period in effect."""
    rented = _rent_class(_FIRST_DUE)
    _reconcile_at(rented, datetime(2026, 2, 2, 12, tzinfo=timezone.utc))
    return rented


def _first_period_perks_held(**settings):
    """January paid on its due date, February's bill advance-assessed and unpaid."""
    rented = _rent_class(
        _FIRST_DUE, late_penalty="10.00", bill_preview_enabled=True, bill_preview_days=7, **settings,
    )
    january_2 = temporal.class_wall_time(rented["context"].class_id, date(2026, 1, 2), 12)
    with temporal.pinned_clock(january_2):
        _pay_first_bill(rented, Decimal("50.00"))
        assert _open_perks(rented) == 2
    _reconcile_at(rented, datetime(2026, 1, 31, 12, tzinfo=timezone.utc))
    return rented


def test_held_perk_ends_when_the_due_date_ends_not_at_the_grace_end(app):
    with app.app_context():
        rented = _first_period_perks_held()
        day_end = _due_day_end(rented, date(2026, 2, 1))
        with temporal.pinned_clock(temporal.shifted(day_end, seconds=-1)):
            assert _open_perks(rented) == 2
            assert _buy(rented, "linked").success is True
        # Before the job has run: over for reads, nothing written.
        with temporal.pinned_clock(temporal.shifted(day_end, seconds=1)):
            assert _open_perks(rented) == 0
            assert _buy(rented, "linked").error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"


def _waive(rented, bill):
    context = rented["context"]
    execute_satisfy_obligation_waiver(
        bill.correlation_id, context.class_id, context.seat_id,
        idempotency_key=f"overdue-gate-waive:{uuid.uuid4().hex}",
    )


def test_waiver_does_not_bring_back_perks_ended_before_the_job_ran(app):
    with app.app_context():
        rented = _first_period_perks_held()
        with temporal.pinned_clock(temporal.shifted(_due_day_end(rented, date(2026, 2, 1)), seconds=1)):
            _waive(rented, _bills_in_order(rented)[1])

            assert _buy(rented, "linked").success is True
            assert _open_perks(rented) == 0 and _perks(rented) == 2


def test_DOM_OBL_001__waiver_covers_the_late_fee_and_grants_no_perks(app):
    with app.app_context(), temporal.pinned_clock(_PAST_GRACE):
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, _PAST_GRACE)
        bill = _bill(rented).one()

        _waive(rented, bill)
        _reconcile_at(rented, _PAST_GRACE)

        assert is_rent_bill_satisfied(bill.correlation_id)
        assert _bill(rented, "LATE_FEE").count() == 1 and _perks(rented) == 0
        assert _buy(rented, "linked").success is True


def test_DOM_OBL_001__statistics_count_an_inherited_fee_waiver_from_when_it_was_recorded(app):
    waived_at = datetime(2026, 1, 20, 12, tzinfo=timezone.utc)
    window_start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    with app.app_context():
        with temporal.pinned_clock(_PAST_GRACE):
            rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
            _reconcile_at(rented, _PAST_GRACE)
        with temporal.pinned_clock(waived_at):
            _waive(rented, _bill(rented).one())
        class_id = rented["context"].class_id
        fee = _bill(rented, "LATE_FEE").one().correlation_id

        def fee_outcome(window_end):
            [row] = [
                r for r in interpret_obligations(class_id, window_start, window_end)
                if r.correlation_id == fee
            ]
            return row.outcome, row.waived_cents, row.unmet_cents, row.n_waived_events

        assert fee_outcome(datetime(2026, 2, 1, tzinfo=timezone.utc)) == (OUTCOME_WAIVED, 1000, 0, 1)
        # Cut off before the waiver, the fee was still owed.
        assert fee_outcome(datetime(2026, 1, 15, tzinfo=timezone.utc)) == (OUTCOME_UNSATISFIED, 0, 1000, 0)
        other = provision_classroom("ap_csp_p3")
        assert interpret_obligations(other.class_id, window_start, waived_at) == []


def test_DOM_OBL_001__a_zero_cost_bill_grants_its_perks_once_when_its_due_date_ends(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, rent_amount=Decimal("0.00"))
        day_end = _due_day_end(rented, date(2026, 1, 1))
        for instant, granted in (
            (day_end, 0),
            (temporal.shifted(day_end, seconds=1), 2),
            (temporal.shifted(day_end, hours=1), 2),
        ):
            with temporal.pinned_clock(instant):
                _reconcile_at(rented, instant)
                assert _perks(rented) == granted


def test_DOM_OBL_001__a_zero_cost_bill_assessed_before_rent_was_disabled_is_honored(app):
    with app.app_context():
        with temporal.pinned_clock(_FIRST_DUE):
            rented = _rent_class(_FIRST_DUE, rent_amount=Decimal("0.00"))
        with temporal.pinned_clock(temporal.shifted(_FIRST_DUE, hours=1)):
            disable_class_feature(class_id=rented["context"].class_id, feature="rent")
        after = temporal.shifted(_due_day_end(rented, date(2026, 1, 1)), hours=1)
        with temporal.pinned_clock(after):
            _reconcile_at(rented, after)
            assert _perks(rented) == 2


def test_DOM_OBL_001__a_bill_with_only_its_fee_left_can_be_waived(app):
    with app.app_context(), temporal.pinned_clock(_PAST_GRACE):
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        _reconcile_at(rented, _PAST_GRACE)
        _pay_first_bill(rented, Decimal("50.00"))
        context = rented["context"]

        def waivable():
            return [
                row for row in get_outstanding_rent_by_seat(context.class_id)
                if row["seat_id"] == context.seat_id
            ]

        [row] = waivable()
        assert row["outstanding_total"] == Decimal("10.00")
        assert row["assessments"][0]["remaining_amount"] == Decimal("10.00")

        _waive(rented, _bill(rented).one())

        assert waivable() == []


def test_DOM_OBL_001__no_second_fee_while_only_the_first_is_unpaid(app):
    with app.app_context():
        rented = _rent_class(
            _FIRST_DUE, late_penalty="10.00",
            late_penalty_type="recurring", late_penalty_frequency_days=2,
        )
        _reconcile_at(rented, datetime(2026, 1, 5, 12, tzinfo=timezone.utc))
        with temporal.pinned_clock(datetime(2026, 1, 5, 12, tzinfo=timezone.utc)):
            _pay_first_bill(rented, Decimal("50.00"))

        _reconcile_at(rented, _PAST_GRACE)

        assert _bill(rented, "LATE_FEE").count() == 1


def test_rent_cannot_be_paid_without_its_fee_when_part_payment_is_off(app):
    with app.app_context(), temporal.pinned_clock(_PAST_GRACE):
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00", allow_incremental_payment=False)
        _reconcile_at(rented, _PAST_GRACE)

        refused = _pay_first_bill(rented, Decimal("50.00"))
        assert refused.error_code == "PARTIAL_NOT_ALLOWED"
        assert Transaction.query.filter_by(
            class_id=rented["context"].class_id, type="rent_payment").count() == 0

        paid = _pay_first_bill(rented, Decimal("60.00"))
        assert paid.fully_paid is True and paid.amount_paid == Decimal("60.00")


def test_job_ends_a_held_perk_while_other_rent_is_past_due(app, client):
    with app.app_context():
        rented = _second_period(app)
        context = rented["context"]
        february = temporal.class_wall_time(context.class_id, date(2026, 2, 2), 12)
        with temporal.pinned_clock(february):
            # Perks granted with January still owed, as payments did before this rule.
            with patch("app.services.obligations_service.seat_has_past_due_obligation", return_value=False):
                assert _pay_bill(rented, _bills_in_order(rented)[1]).passes_awarded == 2
            hall = _perks(rented)
            assert _open_perks(rented) == 0 and hall == 2

            _reconcile_at(rented, february)

        assert EntitlementEvent.query.filter_by(
            class_id=context.class_id, target_seat_id=context.seat_id,
            acquisition_type="PERK", event_type="EXPIRED",
        ).count() == 2


def test_payment_that_clears_the_debt_does_not_revive_an_ended_perk(app):
    with app.app_context():
        rented = _second_period(app)
        context = rented["context"]
        january, february_bill = _bills_in_order(rented)[:2]
        with temporal.pinned_clock(temporal.class_wall_time(context.class_id, date(2026, 2, 2), 12)):
            with patch("app.services.obligations_service.seat_has_past_due_obligation", return_value=False):
                _pay_bill(rented, february_bill)
            _pay_bill(rented, january)
            assert _open_perks(rented) == 0


def test_no_grant_while_older_rent_is_past_due_then_one_grant(app):
    with app.app_context():
        rented = _second_period(app)
        other = provision_classroom("ap_csp_p3")
        context = rented["context"]
        january, february_bill = _bills_in_order(rented)[:2]
        february = temporal.class_wall_time(context.class_id, date(2026, 2, 2), 12)
        with temporal.pinned_clock(february):
            paid = _pay_bill(rented, february_bill)
            assert paid.fully_paid is True and paid.passes_awarded == 0
            _reconcile_at(rented, february)
            assert _perks(rented) == 0

            assert _pay_bill(rented, january).passes_awarded == 0
            _reconcile_at(rented, february)
            _reconcile_at(rented, temporal.shifted(february, hours=1))

            assert _perks(rented) == 2 and _open_perks(rented) == 2
        assert EntitlementEvent.query.filter_by(class_id=other.class_id).count() == 0


# Owner rulings 2027-01-01: perks change over when the due date ends, with no overlap.

def _perk_expiries(rented):
    context = rented["context"]
    return EntitlementEvent.query.filter_by(
        class_id=context.class_id, target_seat_id=context.seat_id,
        acquisition_type="PERK", event_type="EXPIRED",
    ).count()


def _assert_perks(rented, *, granted, held):
    assert (_perks(rented), _open_perks(rented)) == (granted, held)


@pytest.mark.parametrize("paid_on", [date(2026, 1, 31), date(2026, 2, 1)], ids=["preview", "due-date"])
def test_DOM_OBL_001__paid_before_the_due_date_ends_changes_perks_over_when_it_does(app, paid_on):
    with app.app_context():
        rented = _first_period_perks_held()
        class_id = rented["context"].class_id
        paid_at = temporal.class_wall_time(class_id, paid_on, 12)
        day_end = _due_day_end(rented, date(2026, 2, 1))
        with temporal.pinned_clock(paid_at):
            assert _pay_bill(rented, _bills_in_order(rented)[1]).passes_awarded == 0

        for instant in (paid_at, temporal.class_wall_time(class_id, date(2026, 2, 1), 13), day_end):
            with temporal.pinned_clock(instant):
                _reconcile_at(rented, instant)
                _assert_perks(rented, granted=2, held=2)
                assert _perk_expiries(rented) == 0

        after = temporal.shifted(day_end, seconds=1)
        with temporal.pinned_clock(after):
            # Reads agree with the job before it has run.
            _assert_perks(rented, granted=2, held=0)
        for instant in (after, temporal.shifted(day_end, hours=1)):
            with temporal.pinned_clock(instant):
                _reconcile_at(rented, instant)
                _assert_perks(rented, granted=4, held=2)
                assert _perk_expiries(rented) == 2


def test_DOM_OBL_001__unpaid_period_ends_the_old_perks_when_its_due_date_ends(app):
    with app.app_context():
        rented = _first_period_perks_held()
        class_id = rented["context"].class_id
        day_end = _due_day_end(rented, date(2026, 2, 1))
        noon = temporal.class_wall_time(class_id, date(2026, 2, 1), 12)
        with temporal.pinned_clock(noon):
            _reconcile_at(rented, noon)
            _assert_perks(rented, granted=2, held=2)

        for hours in (1, 2):
            instant = temporal.shifted(day_end, hours=hours)
            with temporal.pinned_clock(instant):
                _reconcile_at(rented, instant)
                _assert_perks(rented, granted=2, held=0)
                assert _perk_expiries(rented) == 2


def test_DOM_OBL_001__perk_expiry_is_given_the_end_of_the_due_date_as_its_boundary(app):
    """Both rent paths prove the expiry boundary with the changeover instant."""
    from app.services import entitlement_service

    with app.app_context():
        rented = _first_period_perks_held()
        day_end = _due_day_end(rented, date(2026, 2, 1))
        after = temporal.shifted(day_end, seconds=1)
        with temporal.pinned_clock(after), patch.object(
            entitlement_service, "expire_rent_perks", wraps=entitlement_service.expire_rent_perks
        ) as expire:
            _reconcile_at(rented, after)

        # The period changeover call, then the past-due one.
        assert len(expire.call_args_list) >= 2
        assert {call.kwargs["boundary_at"] for call in expire.call_args_list} == {day_end}


def test_DOM_OBL_001__payment_after_the_due_date_grants_at_once_beside_no_old_perk(app):
    with app.app_context():
        # No fee: January is paid, so only February's own bill is past due.
        rented = _first_period_perks_held()
        after = temporal.shifted(_due_day_end(rented, date(2026, 2, 1)), hours=1)
        with temporal.pinned_clock(after):
            assert _pay_bill(rented, _bills_in_order(rented)[1], Decimal("60.00")).passes_awarded == 2
            _assert_perks(rented, granted=4, held=2)


def test_DOM_OBL_001__waiving_old_rent_grants_only_once_the_due_date_has_ended(app):
    with app.app_context():
        rented = _second_period(app)
        class_id = rented["context"].class_id
        january, february_bill = _bills_in_order(rented)[:2]
        noon = temporal.class_wall_time(class_id, date(2026, 2, 1), 12)
        with temporal.pinned_clock(noon):
            assert _pay_bill(rented, february_bill).passes_awarded == 0
            _waive(rented, january)
            _reconcile_at(rented, noon)
            _assert_perks(rented, granted=0, held=0)

        after = temporal.shifted(_due_day_end(rented, date(2026, 2, 1)), hours=1)
        with temporal.pinned_clock(after):
            _reconcile_at(rented, after)
            _reconcile_at(rented, after)
            _assert_perks(rented, granted=2, held=2)
