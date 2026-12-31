"""Student detail rent status follows the class rent feature and recorded charges.

Regression: the page used to call every student a "Renter", always showed the
Rent tab, and derived "overdue" from a hard-coded 5th-of-month due date even when
the class had rent disabled.
"""
import re
from datetime import date
from decimal import Decimal

import pytest

from app.feats.reconcile_rent_feat import execute_reconcile_rent
from app.models import ObligationAssessment
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.class_domain import customize_rent_settings, enable_class_feature
from tests.helpers.class_request import class_request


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

    card = " ".join(re.sub(r"<[^>]+>", " ", detail.split("Rent Information", 1)[1]).split())
    assert re.match(
        r"Current rent period Status: Waived Due Date: January 01, 2026 "
        r"Amount Due: \$50\.00 Paid: \$0\.00 Remaining: \$0\.00", card,
    ), card[:250]
    assert "Rent waived for this period" in rent_page
    assert "Total due for this bill" not in rent_page  # nothing left to pay
