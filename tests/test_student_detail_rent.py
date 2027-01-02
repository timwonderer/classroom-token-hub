"""Student detail rent status follows the class rent feature and recorded charges.

Regression: the page used to call every student a "Renter", always showed the
Rent tab, and derived "overdue" from a hard-coded 5th-of-month due date even when
the class had rent disabled.
"""
import re
from datetime import date
from decimal import Decimal

import pytest

from app.feats.base import FEATContext
from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.feats.rent_payment_feat import execute_rent_payment
from app.models import ObligationAssessment
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.class_request import class_request
from tests.helpers.ledger import create_ledger_idempotent_transaction


def _detail_html(client, public_id):
    roster = client.get("/admin/students").get_data(as_text=True)
    match = re.search(rf'href="(/admin/students/{re.escape(public_id)}\?nav=[^"]+)"', roster)
    assert match, f"roster did not link to seat {public_id}"
    detail = client.get(match.group(1).replace("&amp;", "&"))
    assert detail.status_code == 200
    return detail.get_data(as_text=True)


def test_rent_disabled_class_shows_no_rent_status(app, client):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        login_teacher(client, classroom)
        public_id = classroom.students[0].seat.public_id

    html = _detail_html(client, public_id)
    assert "Housing:" not in html
    assert 'id="housing-tab"' not in html
    assert "Rent Information" not in html


def test_rent_enabled_class_reports_recorded_charges_only(app, client):
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="rent")
        login_teacher(client, classroom)
        public_id = classroom.students[0].seat.public_id

    html = _detail_html(client, public_id)
    assert "Housing:" not in html
    assert 'id="housing-tab"' in html
    # No assessment exists, so there is no due date or overdue claim to show.
    assert "No rent has been charged to this student yet." in html
    assert "Past due" not in html


def test_rent_tab_shows_recorded_assessment_due_date(app, client):
    from datetime import datetime, timedelta, timezone

    from app.extensions import db
    from app.feats.base import FEATContext
    from app.models import BillCycle, ObligationAssessment

    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        enable_class_feature(class_id=classroom.class_id, feature="rent")
        seat = classroom.students[0].seat
        now_utc = datetime.now(timezone.utc)
        with FEATContext("FEAT-TEST-SETUP", idempotency_key="detail-rent:assessment"):
            cycle = BillCycle(
                class_id=classroom.class_id, internal_ref="rent:monthly", cycle_number=1,
                cycle_boundary_at=now_utc - timedelta(days=1),
                next_assessment_at=now_utc + timedelta(days=30),
            )
            db.session.add(cycle)
            db.session.flush()
            db.session.add(ObligationAssessment(
                correlation_id="detail-rent-assessment", seat_id=seat.id,
                class_id=classroom.class_id, obligation_type="RENT", event_type="ASSESSMENT",
                internal_ref="rent:monthly", bill_cycle_id=cycle.id, timestamp=now_utc,
            ))
        login_teacher(client, classroom)
        public_id = seat.public_id

    html = _detail_html(client, public_id)
    assert "No rent has been charged to this student yet." not in html
    due = re.search(r"Due Date:</td>\s*<td>([^<]*)</td>", html)
    assert due, "rent tab has no due date row"
    # A recorded assessment carries a real due date, formatted rather than N/A.
    assert re.fullmatch(r"[A-Z][a-z]+ \d{2}, \d{4}", due.group(1).strip()), due.group(1)


def _card_text(html):
    # Badge icons are decorative (aria-hidden) ligature names, not text.
    body = re.sub(r'<span class="material-symbols-outlined[^>]*>\w*</span>', " ", html.split("Rent Information", 1)[1])
    return " ".join(re.sub(r"<[^>]+>", " ", body).split())


@pytest.mark.preset_classroom
@pytest.mark.parametrize(
    "paid, late_fee_assessed, waive, status, figures",
    [
        # (assessed, paid, waived, remaining)
        ("0", False, True, "Waived", ("600.00", "0.00", "600.00", "0.00")),
        ("200", False, True, "Waived", ("600.00", "200.00", "400.00", "0.00")),
        ("200", True, False, "Past due", ("650.00", "200.00", "0.00", "450.00")),
        # The fee is part of its bill (DOM-OBL-001 §IX.8), so the waiver covers it.
        ("0", True, True, "Waived", ("650.00", "0.00", "650.00", "0.00")),
    ],
)
def test_rent_card_shows_assessed_paid_waived_and_remaining(
    app, client, paid, late_fee_assessed, waive, status, figures
):
    """Remaining = assessed - paid - waived, from recorded facts (DOM-OBL-001 §VIII)."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        class_id = classroom.class_id
        student = classroom.students[0]
        seat_id = student.seat.id
        enable_class_feature(class_id=class_id, feature="rent")
        due = temporal.class_wall_time(class_id, date(2026, 1, 1), 0)
        customize_rent_settings(
            class_id, frequency_type="monthly", due_day_of_month=1, first_rent_due_date=due,
            grace_period_days=3, rent_amount=Decimal("600.00"), late_penalty_amount=Decimal("50.00"),
            allow_incremental_payment=True,
        )
        execute_reconcile_rent(class_id, reference_time_utc=due)
        bill = ObligationAssessment.query.filter_by(
            class_id=class_id, seat_id=seat_id, event_type="ASSESSMENT", obligation_type="RENT",
        ).one().correlation_id
        if Decimal(paid):
            with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"fund:{seat_id}"):
                create_ledger_idempotent_transaction(
                    idempotency_key=f"fund-seat:{seat_id}", seat_id=seat_id, class_id=class_id,
                    amount=Decimal(paid), account_type="checking", type="payroll", description="Test funding",
                )
            result = execute_rent_payment(
                class_id, seat_id, bill, idempotency_key=f"pay:{bill}", payment_amount=Decimal(paid),
            )
            assert result.success, result.error_message
        if late_fee_assessed:
            execute_reconcile_rent(class_id, reference_time_utc=temporal.class_wall_time(class_id, date(2026, 1, 5), 1))

        login_teacher(client, classroom)
        if waive:
            response = class_request(client, class_id).post(
                "/admin/rent-waiver/add", data={"correlation_ids": bill})
            assert response.status_code == 302
        card = _card_text(_detail_html(client, student.seat.public_id))

    assessed, paid_shown, waived, remaining = figures
    assert card.startswith(
        f"Current rent period Status: {status} Due Date: January 01, 2026 "
        f"Amount Assessed: ${assessed} Paid: ${paid_shown} Waived: ${waived} Remaining: ${remaining}"
    ), card[:250]


@pytest.mark.preset_classroom
def test_waived_past_grace_bill_owes_nothing_on_either_rent_page(app, client):
    """DOM-OBL-001 §VIII: a waived bill is SATISFIED, so no remainder or late fee is shown."""
    with app.app_context():
        classroom = provision_classroom("chemistry_p1")
        class_id = classroom.class_id
        student = classroom.students[0]
        enable_class_feature(class_id=class_id, feature="rent")
        due = temporal.class_wall_time(class_id, date(2026, 1, 1), 0)
        customize_rent_settings(
            class_id, frequency_type="monthly", due_day_of_month=1, first_rent_due_date=due,
            grace_period_days=3, rent_amount=Decimal("50.00"), late_penalty_amount=Decimal("10.00"),
        )
        execute_reconcile_rent(class_id, reference_time_utc=due)
        bill = ObligationAssessment.query.filter_by(
            class_id=class_id, seat_id=student.seat.id, event_type="ASSESSMENT", obligation_type="RENT",
        ).one().correlation_id

        # The real clock: the January bill is long past grace.
        login_teacher(client, classroom)
        waived = class_request(client, class_id).post("/admin/rent-waiver/add", data={"correlation_ids": bill})
        assert waived.status_code == 302
        detail = _detail_html(client, student.seat.public_id)
        login_student(client, student)
        rent_page = client.get("/student/rent").get_data(as_text=True)

    card = _card_text(detail)
    assert re.match(
        r"Current rent period Status: Waived Due Date: January 01, 2026 "
        r"Amount Assessed: \$50\.00 Paid: \$0\.00 Waived: \$50\.00 Remaining: \$0\.00", card,
    ), card[:250]
    assert "Rent waived for this period" in rent_page
    assert "Total due for this bill" not in rent_page  # nothing left to pay
