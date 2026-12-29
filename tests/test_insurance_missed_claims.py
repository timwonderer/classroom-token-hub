"""Claims around missed insurance billing periods (#2048, plan v5 step 5).

DOM-STORE-001 §VIII.E.1, FEAT-STOR-003 §IV/§XII. Weekly cover bought Sunday
Jan 10 2027 15:00 class time; a 7-day filing window; one claim a week. In the
"outage" the job first runs on Jan 26, so period 2 [Jan 17, Jan 24) is missed.
"""
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import event

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.insurance_claim_feat import (
    describe_claim_contract,
    resolve_insurance_claim,
    submit_insurance_claim,
)
from app.feats.insurance_coverage_renewal_feat import RETRY, SKIP
from app.models import InsuranceClaim, ObligationAssessment
from app.scheduled_tasks import run_insurance_expiry_job
from app.services import insurance_definition_service as defs
from tests.helpers import temporal
from tests.helpers.class_domain import update_expected_weekly_hours
from tests.helpers.classroom_initializer import initialize, initialize_as_teacher
from tests.helpers.ledger import create_ledger_idempotent_transaction
from tests.test_insurance_missed_decisions import World


def _world(app, **terms):
    return World(initialize("chemistry_p1", app), **terms)


def _outage(app, **terms):
    w = _world(app, **terms)
    w.run_job(w.at(26, 9))
    return w


def _loss(w, when, amount="-8.00"):
    with temporal.pinned_clock(when):
        with FEATContext("FEAT-TEST-SETUP", idempotency_key=f"loss:{uuid4().hex}"):
            txn, _ = create_ledger_idempotent_transaction(
                idempotency_key=f"loss:{uuid4().hex}", seat_id=w.seats[0], class_id=w.class_id,
                amount=Decimal(amount), account_type="checking", type="purchase",
                description="Covered loss",
            )
            transaction_id = txn.id
        db.session.commit()
    return transaction_id


def _file(w, when, subject, entitlement=0):
    if not isinstance(subject, dict):
        subject = {"transaction_id": subject}
    with temporal.pinned_clock(when):
        result = submit_insurance_claim(
            canonical_context=w.student_context(w.students[0]),
            entitlement_id=w.entitlements()[entitlement], claim_subject=subject,
            idempotency_key=f"claim:{uuid4().hex}",
        )
        db.session.commit()
    db.session.expire_all()
    return result


def _decide_claim(w, when, claim_id, reason="Billing was interrupted"):
    with temporal.pinned_clock(when):
        result = resolve_insurance_claim(
            canonical_context=w.teacher, claim_id=claim_id, approved=True,
            filing_window_override_reason=reason, idempotency_key=f"resolve:{uuid4().hex}",
        )
        db.session.commit()
    db.session.expire_all()
    return result


def _contract(w, when, claim_id):
    with temporal.pinned_clock(when):
        claim = InsuranceClaim.query.filter_by(class_id=w.class_id, claim_id=claim_id).one()
        return describe_claim_contract(claim, canonical_context=w.teacher)


def _claims(w):
    db.session.expire_all()
    return InsuranceClaim.query.filter_by(class_id=w.class_id).count()


def _productivity(app, client):
    classroom = initialize_as_teacher("chemistry_p1", client, app)
    update_expected_weekly_hours(client, "40")
    db.session.commit()
    w = World(
        classroom, insurance_type="PRODUCTIVITY", claims_per_week_equivalent=None,
        claim_window_days=None, claimable_dates_per_week_equivalent="2",
    )
    w.run_job(w.at(26, 9))
    return w


def _days(*days):
    return {"claimed_dates": [
        {"date": date(2027, 1, d).isoformat(), "hours": "1", "explanation": "Was ill"} for d in days
    ]}


# --------------------------------------------------------------------------- #
# Allocation                                                                   #
# --------------------------------------------------------------------------- #


def test_an_affected_claim_draws_on_the_week_and_period_of_the_event(app):
    w = _outage(app)
    missed = _file(w, w.at(26, 10), _loss(w, w.at(19, 9)))
    assert missed.success, missed.error_message

    contract = _contract(w, w.at(26, 10), missed.claim_id)
    assert (contract.period_start_utc, contract.period_end_utc) == (w.at(17), w.at(24))
    # The filing week's single slot is still free for a loss that was not missed.
    ordinary = _file(w, w.at(26, 11), _loss(w, w.at(25, 9)))
    assert ordinary.success, ordinary.error_message
    assert _contract(w, w.at(26, 11), ordinary.claim_id).period_start_utc == w.at(24)


def test_the_event_week_allowance_is_not_multiplied(app):
    w = _outage(app)
    assert _file(w, w.at(26, 10), _loss(w, w.at(19, 9))).success

    again = _file(w, w.at(26, 11), _loss(w, w.at(20, 9)))

    assert again.error_code == "CLAIM_LIMIT_EXCEEDED"


def test_any_approval_order_cannot_overdraw_the_events_period(app):
    w = _outage(app, payout_multiple="1")  # cap 10.00 per period
    first = _file(w, w.at(26, 10), _loss(w, w.at(17, 9)))  # week of Jan 11
    second = _file(w, w.at(26, 11), _loss(w, w.at(19, 9)))  # week of Jan 18
    assert first.success and second.success, (first.error_message, second.error_message)

    newest = _decide_claim(w, w.at(26, 12), second.claim_id)
    oldest = _decide_claim(w, w.at(26, 13), first.claim_id)

    assert (newest.reimbursement_amount, oldest.reimbursement_amount) == (Decimal("8.00"), Decimal("2.00"))


@pytest.mark.parametrize("day, hour, affected", [
    (15, 23, False), (16, 0, True), (23, 23, True), (24, 0, False),
])
def test_the_affected_range_is_the_missed_period_widened_by_the_window(app, day, hour, affected):
    w = _outage(app, claim_window_days="1")  # lower bound: start of Jan 16
    result = _file(w, w.at(26, 10), _loss(w, w.at(day, hour)))
    assert result.success, result.error_message

    start = _contract(w, w.at(26, 10), result.claim_id).period_start_utc

    # An affected claim draws on the event's period; any other on the filing period.
    event_period = w.at(17) if day >= 17 else temporal.class_wall_time(w.class_id, date(2027, 1, 10), 15)
    assert start == (event_period if affected else w.at(24))


def test_a_short_outage_changes_nothing(app):
    w = _world(app)
    w.run_job(w.at(18))  # late, but period 2 is still running
    result = _file(w, w.at(25, 9), _loss(w, w.at(23, 9)))
    assert result.error_code == "RENEWAL_RECONCILIATION_PENDING"  # period 3 not yet recorded
    w.run_job(w.at(25, 10))
    result = _file(w, w.at(25, 11), _loss(w, w.at(23, 10)))
    assert _contract(w, w.at(25, 11), result.claim_id).period_start_utc == w.at(24)


def test_a_missed_period_of_a_successor_reaches_the_predecessors_claim(app):
    """The window is cut at a continuation boundary: the next period is on the new plan."""
    w = _world(app)
    w.configure(w.at(11), supersedes=w.policy, premium="12.00")
    w.run_job(w.at(26, 9))
    with temporal.pinned_clock(w.at(26, 9)):
        run_insurance_expiry_job()

    result = _file(w, w.at(26, 10), _loss(w, w.at(16, 9)), entitlement=0)

    assert result.success, result.error_message


# --------------------------------------------------------------------------- #
# Eligibility                                                                  #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("mode", ["CANCEL_AFTER_X_DAYS", "ACCUMULATE"])
def test_eligibility_is_judged_at_the_event_not_the_filing_state(app, mode):
    extra = {"cancel_after_days": 3} if mode == "CANCEL_AFTER_X_DAYS" else {}
    w = _world(app, funds="10.00", nonpayment_mode=mode, **extra)
    loss = _loss(w, w.at(19, 9))
    w.run_job(w.at(25, 9))
    assert w.decide(w.at(25, 10), RETRY).success  # unpaid: coverage is now paused
    assert not w.usable(w.at(26, 10))

    result = _file(w, w.at(26, 10), loss)

    assert result.success, result.error_message
    later = _file(w, w.at(26, 11), _loss(w, w.at(26, 10)))
    assert later.error_code == "COVERAGE_GATED"  # an ordinary claim keeps ordinary rules


def test_an_event_in_a_genuinely_gated_interval_stays_refused(app):
    """Premium 2 is billed on time and unpaid; period 3 is then missed."""
    w = _world(app, funds="10.00")
    w.run_job(w.at(14))
    loss = _loss(w, w.at(23, 9))  # gated: premium 2 due and unpaid
    w.run_job(w.at(33, 9))  # period 3 missed, which widens back over the loss
    before = _claims(w)

    result = _file(w, w.at(33, 10), loss)

    assert result.error_code == "COVERAGE_GATED"
    assert _claims(w) == before


def test_filing_after_expiry_for_an_earlier_event(app):
    w = _outage(app)
    loss = _loss(w, w.at(19, 9))
    assert w.cancel(w.at(26, 10)).success
    with temporal.pinned_clock(w.at(32, 9)):
        run_insurance_expiry_job()
    assessments = ObligationAssessment.query.filter_by(class_id=w.class_id).count()

    result = _file(w, w.at(32, 10), loss)

    assert result.success, result.error_message
    assert ObligationAssessment.query.filter_by(class_id=w.class_id).count() == assessments
    assert len(w.entitlements()) == 1
    refused = _decide_claim(w, w.at(32, 11), result.claim_id, reason=None)  # late: D+7 was Jan 26
    assert refused.error_code == "FILING_WINDOW_OVERRIDE_REQUIRED"
    assert _decide_claim(w, w.at(32, 12), result.claim_id).reimbursement_amount == Decimal("8.00")


def test_an_ordinary_claim_after_expiry_stays_refused(app):
    w = _world(app)
    loss = _loss(w, w.at(12, 9))
    assert w.cancel(w.at(12, 10)).success
    with temporal.pinned_clock(w.at(18, 9)):
        run_insurance_expiry_job()

    assert _file(w, w.at(18, 10), loss).error_code == "ENTITLEMENT_TERMINAL"


def test_pending_reconciliation_is_not_a_rejection(app):
    w = _world(app)
    loss = _loss(w, w.at(19, 9))
    cycles = len(w.cycles())

    result = _file(w, w.at(26, 9), loss)

    assert result.error_code == "RENEWAL_RECONCILIATION_PENDING"
    assert "has not been rejected" in result.error_message
    assert (_claims(w), len(w.cycles())) == (0, cycles)
    w.run_job(w.at(26, 10))
    assert _file(w, w.at(26, 11), loss).success


# --------------------------------------------------------------------------- #
# Dated claims                                                                 #
# --------------------------------------------------------------------------- #


def test_a_dated_claim_is_allocated_to_the_missed_date(app, client):
    w = _productivity(app, client)
    missed = _file(w, w.at(26, 10), _days(19))
    assert missed.success, missed.error_message
    ordinary = _file(w, w.at(26, 11), _days(25, 26))  # the filing week still has both slots
    assert ordinary.success, ordinary.error_message
    assert _contract(w, w.at(26, 11), missed.claim_id).period_start_utc == w.at(17)
    assert _contract(w, w.at(26, 11), missed.claim_id).weekly_consumed == 1


def test_affected_dates_across_periods_are_filed_separately(app, client):
    w = _productivity(app, client)

    result = _file(w, w.at(26, 10), _days(19, 25))

    assert result.error_code == "INVALID_CLAIM_BASIS"
    assert "separate claim" in result.error_message
    assert _claims(w) == 0


# --------------------------------------------------------------------------- #
# Determinism and ordinary reads                                               #
# --------------------------------------------------------------------------- #


def _retire(w):
    w.configure(w.at(26, 12), supersedes=w.policy, premium="12.00")
    w.set_availability(w.at(26, 13), defs.RETIRED)


@pytest.mark.parametrize("operation", [
    lambda w: w.run_job(w.at(33, 9)),
    lambda w: w.decide(w.at(26, 12), RETRY),
    lambda w: w.decide(w.at(26, 12), SKIP),
    lambda w: w.cancel(w.at(26, 12)),
    _retire,
], ids=["renewal", "retry", "skip", "cancel", "edit-and-retire"])
def test_a_filed_claims_allocation_never_moves(app, operation):
    w = _outage(app)
    claim_id = _file(w, w.at(26, 10), _loss(w, w.at(19, 9))).claim_id

    def snapshot(when):
        contract = _contract(w, when, claim_id)
        return (contract.period_start_utc, contract.period_end_utc,
                contract.weekly_consumed, contract.remaining_period_cap)

    before = snapshot(w.at(26, 11))
    operation(w)

    assert snapshot(w.at(34, 9)) == before


@contextmanager
def _statements():
    seen = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        seen.append(statement)

    event.listen(db.engine, "before_cursor_execute", capture)
    try:
        yield seen
    finally:
        event.remove(db.engine, "before_cursor_execute", capture)


def test_an_entitlement_with_no_missed_period_runs_the_ordinary_claim_queries(app):
    w = _world(app, claims_per_week_equivalent="10")
    counts = []
    for n in range(5):
        loss = _loss(w, w.at(11, n + 1))
        with _statements() as seen:
            assert _file(w, w.at(12, n + 1), loss).success
        claim_reads = [s for s in seen if "FROM insurance_claims" in s]
        assert claim_reads and not any("JOIN ledger_transaction" in s for s in claim_reads)
        counts.append(len(seen))
    assert counts[1] == counts[4]  # constant in the number of claims
