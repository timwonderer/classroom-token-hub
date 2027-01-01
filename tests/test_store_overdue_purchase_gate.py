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
from app.services.obligation_view_model import build_class_obligation_summary, build_student_obligation_view
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, provision_classroom
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.helpers.store_products import publish_store_product

pytestmark = [pytest.mark.regression, pytest.mark.preset_classroom]

_FIRST_DUE = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)
_PAST_GRACE = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


def _rent_class(first_due, late_penalty="0.00", **rent_settings):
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
        grace_period_days=3,
        rent_amount=Decimal("50.00"),
        late_penalty_amount=Decimal(late_penalty),
        allow_incremental_payment=True,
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


def test_restriction_starts_at_the_due_instant_and_the_fee_waits_for_grace(app):
    with app.app_context():
        rented = _rent_class(_FIRST_DUE, late_penalty="10.00")
        class_id = rented["context"].class_id
        due = temporal.class_wall_time(class_id, date(2026, 1, 1), 0)

        with temporal.pinned_clock(due):
            assert _buy(rented, "linked").success is True
        inside_grace = temporal.shifted(due, hours=24)
        _reconcile_at(rented, inside_grace)
        assert _bill(rented, "LATE_FEE").count() == 0
        with temporal.pinned_clock(inside_grace):
            assert _buy(rented, "linked").error_code == "RENT_PAST_DUE_PURCHASE_BLOCKED"
            period = build_student_obligation_view(
                rented["context"].seat_id, class_id, "RENT").current_period
            assert period["is_past_due"] is True and period["is_late"] is False
            summary = build_class_obligation_summary(class_id, "RENT")
            assert "past_due_grace" in {row["status"] for row in summary.student_rows}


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
        if derive_display_status(grant.entitlement_id) == "purchased"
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


def test_held_perk_ends_at_the_due_instant_not_the_grace_end(app):
    with app.app_context():
        rented = _rent_class(
            _FIRST_DUE, late_penalty="10.00", bill_preview_enabled=True, bill_preview_days=7,
        )
        context = rented["context"]
        due = temporal.class_wall_time(context.class_id, date(2026, 1, 1), 0)
        with temporal.pinned_clock(due):
            _pay_first_bill(rented, Decimal("50.00"))
            assert _open_perks(rented) == 2

        # February's bill is advance-assessed and left unpaid.
        _reconcile_at(rented, datetime(2026, 1, 31, 12, tzinfo=timezone.utc))
        next_due = temporal.class_wall_time(context.class_id, date(2026, 2, 1), 0)
        with temporal.pinned_clock(next_due):
            assert _open_perks(rented) == 2
        # Before the job has run: over for reads, nothing written.
        with temporal.pinned_clock(temporal.shifted(next_due, seconds=1)):
            assert _open_perks(rented) == 0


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
