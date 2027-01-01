"""SPEC-ITR-001 §10A: one income classification, and the surfaces that map from it."""

import csv
import io
from decimal import Decimal

import pytest

from app.feats.base import FEATContext
from app.feats.prod import record_payroll_event
from app.services.context_resolver import CanonicalContext
from app.services.income_classification import classify, labor_income_by_seat
from app.services.ledger_settlement_service import settle_balances
from app.services.payroll.read_service import PayrollIncomeFact
from tests.helpers.canonical_classroom import login_student
from tests.helpers.class_domain import enable_class_feature, record_earned_payroll
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.ledger import (
    compensate_ledger_posted_transaction,
    create_ledger_idempotent_transaction,
    create_ledger_pending_transaction,
)
from tests.test_student_detail_attendance_intervals import _detail_url

_PAY = PayrollIncomeFact("payroll", None, None)
_MANUAL = PayrollIncomeFact("manual_credit", "admin_payroll_manual_credit", None)
_CLAIM = PayrollIncomeFact("manual_credit", None, "claim-1")
_CORRECTION = PayrollIncomeFact("manual_credit", "payroll_correction", None)


@pytest.mark.parametrize("type_, cents, fact, origin, expected", [
    ("payroll", 100, _PAY, None, "payroll"),
    ("job_payout", 100, None, None, "jobs"),
    ("manual_payment", 100, _CORRECTION, None, "wage_correction"),
    ("interest", 100, None, None, "passive"),
    ("Interest", 100, None, None, "passive"),
    ("manual_payment", 100, _MANUAL, None, "teacher_injected"),
    ("manual_payment", 100, _CLAIM, None, "compensation"),
    ("insurance_reimbursement", 100, None, "not_income", "compensation"),
    ("Deposit", 100, None, None, "not_income"),
    ("withdrawal", -100, None, None, "not_income"),
    ("job_deposit_return", 100, None, None, "not_income"),
    ("purchase", -100, None, None, "not_income"),
    ("REVERSAL", 100, None, "not_income", "not_income"),  # purchase refund
    ("REVERSAL", -100, _PAY, "payroll", "payroll"),  # nets against its original
    ("payroll", 100, None, None, "unclassified"),  # the type alone is not provenance
    (None, 100, None, None, "unclassified"),
])
def test_SPEC_ITR_001__each_event_has_one_class(type_, cents, fact, origin, expected):
    assert classify(type=type_, amount_cents=cents, payroll_fact=fact, origin_class=origin) == expected


def _seed(classroom):
    """One of each event on the first student. Returns the expected labor-derived total."""
    seat_id, class_id = classroom.students[0].seat.id, classroom.class_id
    teacher = CanonicalContext(classroom.teacher_user.id, class_id, classroom.teacher_seat.id, "teacher")
    kept = record_earned_payroll(classroom, seat_id, key="inc:kept", minutes=10)
    reversed_pay = record_earned_payroll(classroom, seat_id, key="inc:reversed", minutes=20, day=3)
    for key, amount, mechanism, summary in (
        ("manual", "7.00", "TEACHER", {"description": "Payroll", "source": "admin_payroll_manual_credit"}),
        ("claim", "11.00", "SYSTEM", {"description": "Payroll", "insurance_claim_id": "claim-1"}),
        ("fix", "3.00", "SYSTEM", {"description": "x", "source": "payroll_correction"}),
    ):
        record_payroll_event(ctx=teacher, target_seat_id=seat_id, payroll_event_type="manual_credit",
                             correlation_id=f"corr_inc:{key}", idempotency_key=f"inc:{key}",
                             mechanism=mechanism, summary_json=summary, amount=Decimal(amount))
    for key, amount, type_, account in (
        ("interest", "1.00", "Interest", "savings"),
        ("refund-base", "-2.00", "purchase", "checking"),
    ):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"inc:{key}"):
            base = create_ledger_idempotent_transaction(
                idempotency_key=f"inc:{key}:tx", seat_id=seat_id, class_id=class_id,
                amount=Decimal(amount), account_type=account, type=type_, description=key)[0]
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="inc:transfer"):
        create_ledger_pending_transaction(seat_id=seat_id, class_id=class_id, amount=Decimal("4.00"),
                                          account_type="checking", type="Deposit", description="Payroll")
    with FEATContext("FEAT-LED-003", idempotency_key="inc:settle-1"):
        settle_balances(seat_id, class_id)
    for key, original in (("refund", base), ("pay-reversal", reversed_pay)):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"inc:{key}"):
            compensate_ledger_posted_transaction(original, description=key, idempotency_key=f"inc:{key}:tx")
    with FEATContext("FEAT-LED-003", idempotency_key="inc:settle-2"):
        settle_balances(seat_id, class_id)
    # Pending: unrealized.
    record_payroll_event(ctx=teacher, target_seat_id=seat_id, payroll_event_type="manual_credit",
                         correlation_id="corr_inc:pending", idempotency_key="inc:pending",
                         mechanism="SYSTEM", summary_json={"source": "payroll_correction"},
                         amount=Decimal("50.00"))
    expected = kept.amount + Decimal("3.00")
    assert kept.amount > 0 and reversed_pay.amount > 0
    return expected


def test_SPEC_ITR_001__labor_income_nets_reversals_once_and_excludes_the_rest(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    expected = _seed(classroom)
    pair = (classroom.class_id, classroom.students[0].seat.id)

    assert labor_income_by_seat([pair])[pair] == expected


def test_SPEC_ITR_001__every_earnings_surface_shows_labor_income(client, app):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    expected = _seed(classroom)
    enable_class_feature(class_id=classroom.class_id, feature_name="banking")
    student = classroom.students[0]
    shown = f"${expected:.2f}"

    def page(url):
        return client.get(url).get_data(as_text=True)

    detail = page(_detail_url(client, student.seat.public_id))
    export = page("/admin/export-students")
    totals = [row["Total Earnings"] for row in csv.DictReader(io.StringIO(export))]
    figures = {
        "student detail": f'<h3 class="text-success">{shown}</h3>' in detail,
        "student export": f"{expected:.2f}" in totals,
    }
    login_student(client, student)
    figures["payroll page"] = f'text-info">{shown}</h3>' in page("/student/payroll")
    figures["transfer page"] = f'text-primary">{shown}</div>' in page("/student/transfer")
    figures["dashboard week"] = (
        f'<div class="h2 fw-bold text-success mb-0 mt-2">${expected:.0f}</div>'
        in page("/student/dashboard"))

    assert [surface for surface, right in figures.items() if not right] == []
