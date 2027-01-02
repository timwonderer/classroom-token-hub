"""Fixture states for student templates.

Presentation contracts mirror what the routes pass: ``SimpleNamespace`` view
objects for insurance, built here from fixed, fictional values.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

from flask import flash

from app.forms import InsuranceClaimForm
from app.services.obligation_view_model import bill_presentation
from tests.a11y_fixtures import register
from tests.a11y_fixtures._layout import student_layout

_NOW = datetime(2030, 1, 15, 12, 0, tzinfo=timezone.utc)
_STUDENT = "Sam Student"


# ---- student_verify_recovery.html ----------------------------------------

def _recovery_code():
    return SimpleNamespace(
        id=1,
        recovery_request=SimpleNamespace(expires_at=_NOW + timedelta(minutes=30)),
    )


def _verify_recovery(*, error: bool = False, verified: bool = False):
    def build():
        if error:
            flash("Incorrect passphrase. Please try again.", "error")
        ctx = {**student_layout(current_page="verify-recovery"),
               "recovery_code": _recovery_code(), "recovery_expires_display": "Jan 15, 2030, 4:30 AM PST",
               "student": _STUDENT}
        if verified:
            ctx.update(generated_code="482916", verified=True)
        return ctx
    return build


register("student_verify_recovery.html", "awaiting-passphrase", _verify_recovery(), path="/student/verify-recovery/1", actor="student")
register("student_verify_recovery.html", "wrong-passphrase", _verify_recovery(error=True), path="/student/verify-recovery/1", actor="student")
register("student_verify_recovery.html", "code-issued", _verify_recovery(verified=True), path="/student/verify-recovery/1", actor="student")


# ---- student_file_claim.html ----------------------------------------------

def _claim_policy(insurance_type: str, **overrides):
    values = dict(
        policy_uuid="policy-a11y-1", title="Lunch Replacement Cover", description="Replaces a lost lunch purchase.",
        insurance_type=insurance_type, premium=5.0, charge_frequency="weekly",
        reimbursement_percentage=80.0, payout_multiple=None, claim_window_days=14,
    )
    values.update(overrides)
    return SimpleNamespace(**values)


_PRIOR_CLAIMS = [
    SimpleNamespace(status="approved", filed_date=_NOW - timedelta(days=9), filed_date_display="Jan 6, 2030",
                    approved_amount=4.0),
    SimpleNamespace(status="pending", filed_date=_NOW - timedelta(days=2), filed_date_display="Jan 13, 2030",
                    approved_amount=None),
]


def _file_claim(insurance_type: str, *, claimable: bool = True, prior=()):
    def build():
        form = InsuranceClaimForm()
        form.transaction_id.choices = (
            [("", "Select a transaction…"), ("11", "Jan 12 · $4.50 · Cafeteria")]
            if insurance_type == "TRANSACTION" else []
        )
        return {
            **student_layout(current_page="insurance"),
            "student": _STUDENT,
            "policy": _claim_policy(insurance_type, **({} if insurance_type == "TRANSACTION" else
                                                       {"reimbursement_percentage": None, "payout_multiple": 3.0})),
            "form": form,
            "is_transaction_type": insurance_type == "TRANSACTION",
            "is_productivity_type": insurance_type == "PRODUCTIVITY",
            "claimable": claimable,
            "prior_claims": list(prior),
            "claim_date_max": "2030-01-15",
        }
    return build


register("student_file_claim.html", "transaction-claim", _file_claim("TRANSACTION", prior=_PRIOR_CLAIMS),
         path="/student/insurance/claim/policy-a11y-1", actor="student")
register("student_file_claim.html", "productivity-claim", _file_claim("PRODUCTIVITY"),
         path="/student/insurance/claim/policy-a11y-1", actor="student")
register("student_file_claim.html", "claim-type-unsupported", _file_claim("OTHER", claimable=False),
         path="/student/insurance/claim/policy-a11y-1", actor="student")


# ---- student_view_policy.html ---------------------------------------------

def _claim_row(claim_id: int, status: str, **extra):
    values = dict(
        id=claim_id, claim_id=f"claim-{claim_id}", policy=SimpleNamespace(title="Lunch Replacement Cover"),
        status=status, approved_amount=None, claim_amount=4.5, rejection_reason=None,
        description="Lunch was lost on the bus.", teacher_notes=None,
        incident_date=_NOW - timedelta(days=5), filed_date=_NOW - timedelta(days=4),
        incident_date_display="Jan 10, 2030", filed_date_display="Jan 11, 2030",
    )
    values.update(extra)
    return SimpleNamespace(**values)


def _premium_status(paid: bool) -> dict:
    status = {"is_paid": paid, "is_past_due": not paid, "rent_is_active": True, "can_pay": not paid,
              "amount_due": None if paid else 5.0, "due_date_display": None if paid else "Jan 12, 2030"}
    return {**status, "presentation": bill_presentation(status, "Premium", "Past due, pay now")}


def _policy_enrollment(*, premiums_current: bool):
    policy = SimpleNamespace(
        id="policy-a11y-1", title="Lunch Replacement Cover", description="Replaces a **lost** lunch purchase.",
        premium=5.0, charge_frequency="weekly", waiting_period_days=3, max_claims_count=2,
        claim_type="TRANSACTION", autopay=True, auto_cancel_nonpay_days=14,
        entitlement_item_id="policy-a11y-1", payload={},
    )
    return SimpleNamespace(
        id="policy-a11y-1", policy=policy, contract_title=policy.title, contract_description=policy.description,
        purchase_date=_NOW - timedelta(days=20),
        coverage_start_date=_NOW - timedelta(days=17) if premiums_current else _NOW + timedelta(days=3),
        premiums_current=premiums_current, status="active",
        premium_status=_premium_status(premiums_current),
        coverage_not_started=not premiums_current, in_waiting_period=not premiums_current,
        next_payment_due=_NOW + timedelta(days=4), covered_through=date(2030, 1, 19),
        purchase_date_display="Dec 26, 2029",
        coverage_start_date_display="Dec 29, 2029" if premiums_current else "Jan 18, 2030",
        covered_through_display="Jan 19, 2030",
        contract_claim_time_limit_days=14, contract_period_payout_cap=15.0,
        contract_max_claims_count=2, contract_allowance_unit="claims",
    )


def _view_policy(*, premiums_current: bool, claims):
    def build():
        return {
            **student_layout(current_page="insurance"),
            "student": _STUDENT, "enrollment": _policy_enrollment(premiums_current=premiums_current),
            "claims": claims, "now": _NOW,
        }
    return build


register("student_view_policy.html", "current-with-claims", _view_policy(premiums_current=True, claims=[
    _claim_row(1, "pending"),
    _claim_row(2, "approved", approved_amount=4.0, teacher_notes="Receipt checked."),
    _claim_row(3, "rejected", rejection_reason="Filed outside the claim window."),
    _claim_row(4, "paid", approved_amount=4.0),
]), path="/student/insurance/policy/policy-a11y-1", actor="student")
register("student_view_policy.html", "premium-overdue-no-claims", _view_policy(premiums_current=False, claims=[]),
         path="/student/insurance/policy/policy-a11y-1", actor="student")

def _closed_requester_ticket():
    return {
        **student_layout(current_page="help"),
        "page_title": "Store purchase",
        "ticket": {
            "title": "Store purchase", "description": "The purchase appeared twice.",
            "expected_outcome": "Correct the duplicate.", "status": "Closed",
            "resolution": "Your teacher corrected the duplicate purchase.",
            "closed": True, "awaiting_review": False,
        },
    }


register("student_requester_ticket.html", "closed-with-resolution", _closed_requester_ticket,
         path="/student/help-support/tickets/issue-ref-a11y-42", actor="student")


# ---- student_rent.html ------------------------------------------------------

def _rent_page(*, late_fee: bool):
    """A past-due bill: before the late fee (inside grace), or with it added."""
    def build():
        due = _NOW - timedelta(days=10)
        fee = {"due_date": due + timedelta(days=4), "due_date_display": "Jan 9, 2030",
               "remaining_amount": 10.0, "amount_due": 10.0, "is_paid": False}
        fees = [fee] if late_fee else []
        total = 60.0 if late_fee else 50.0
        current = {
            "correlation_id": "rent-a11y-1", "is_paid": False, "is_waived": False, "group_is_paid": False,
            "is_late": late_fee, "is_past_due": True, "is_preview_period": False, "rent_is_active": True,
            "days_until_due": None, "due_date": due, "due_date_display": "Jan 5, 2030",
            "grace_last_day": date(2030, 1, 8), "grace_last_day_display": "Jan 8",
            "amount_due": 50.0, "remaining_amount": 50.0, "group_paid": 0, "group_assessed": total,
            "group_remaining": total, "late_fees": fees,
        }
        current["presentation"] = bill_presentation(current, "Rent")
        view = SimpleNamespace(
            current_period=current, current_block="A", active_waivers=[], late_fees=fees,
            late_fees_total_due=10.0 if late_fee else 0, payment_history=[],
            status_counts=SimpleNamespace(SATISFIED=0, OUTSTANDING=0, PAST_DUE=1),
            settings={"frequency_type": "monthly", "grace_period_days": 3, "allow_incremental_payment": True},
        )
        return {
            **student_layout(current_page="rent"),
            "view": view, "checking_balance": 100.0, "savings_balance": 25.0, "payment_nonce": "a11y-nonce",
        }
    return build


register("student_rent.html", "past-due-no-late-fee", _rent_page(late_fee=False),
         path="/student/rent", actor="student")
register("student_rent.html", "past-due-with-late-fee", _rent_page(late_fee=True),
         path="/student/rent", actor="student")
