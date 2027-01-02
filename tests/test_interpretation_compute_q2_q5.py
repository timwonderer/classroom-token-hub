"""Slice 8.2b-2 — Q2/Q5 compliant compute vertical.

DB-backed compute over real source-domain facts: Q2 frequency/volume from the
§6.3 student-originated Ledger surface, and Q5 income composition / labor share
over the one income classification (SPEC-ITR-001 §10.2).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from app.extensions import db
from app.feats.base import FEATContext, audit_protected
from app.utils.audit_verifier import PROTECTED_FIELDS_BY_TABLE
from app.models import PayrollEvent, Transaction, TransactionStatus
from app.services.payroll.settings import first_payroll_setting
from app.services.ledger_settlement_service import settle_balances
from app.services.interpretation.compute import compute_partial_payload
from app.services.interpretation.economic_activity import compute_q2
from app.services.interpretation.income_composition import compute_q5
from app.services.interpretation.observation_contract import (
    REQUIRED_SET_V1,
    validate_for_materialization,
    validate_payload_structure,
)
from app.services.ledger_posting_service import create_pending_transaction
from app.utils.canonical_temporal_resolver import utc_now
from tests.helpers.classroom_initializer import initialize


# --------------------------------------------------------------------------- #
# 2. DB-backed Q2 compute                                                     #
# --------------------------------------------------------------------------- #


def _seed_q2_window(classroom):
    """Seed a 2-day window with student-originated and excluded ledger rows.

    Active student-originated seats: A (2 acts) and B (1 act) → 3 acts / 2 seats.
    Excluded: a system-FEAT payroll row (seat C) and a teacher-mechanism row
    (seat D) — neither is student-originated per §6.3, so both are absent from
    Q2's frequency numerator and monetary volume.
    """
    cid = classroom.class_id
    sA, sB, sC, sD = classroom.students
    now = utc_now()
    window_start = now - timedelta(days=2)
    window_end = now + timedelta(hours=1)

    def _tx(feat, corr, seat, amount, mechanism="self", type="manual_payment"):
        with FEATContext(feat, correlation_id=corr, idempotency_key=corr):
            create_pending_transaction(
                seat_id=seat.seat_id, class_id=cid, target_seat_id=seat.seat_id,
                actor_seat_id=seat.seat_id, mechanism=mechanism,
                amount=Decimal(amount), account_type="checking",
                type=type, description="q2",
            )

    # seat A: two student-originated acts (outbound purchase + transfer).
    _tx("FEAT-STOR-001", "q2:A1", sA, "-5.00")
    _tx("FEAT-STOR-001", "q2:A2", sA, "-3.00")
    # seat B: one student-originated act.
    _tx("FEAT-STOR-001", "q2:B1", sB, "-2.00")
    # seat C: payroll row → excluded by §6.3 classifier's closed Transaction.type
    # exclusion set (SYSTEM_ORIGINATED_TYPE_VALUES), not by feat_code.
    _tx("FEAT-LED-004", "q2:C1", sC, "10.00", type="payroll")
    # seat D: teacher-mechanism row → excluded (not SELF).
    _tx("FEAT-ADMN-001", "q2:D1", sD, "5.00", mechanism="teacher")

    return cid, window_start, window_end


def test_q2_frequency_and_volume_reflect_student_originated_rows(app):
    classroom = initialize("chemistry_p1", app)
    cid, start, end = _seed_q2_window(classroom)

    entries = {e["candidate_id"]: e for e in compute_q2(cid, start, end)}

    # Q2-C1: 3 student-initiated acts / (2 active seats × 2 days) = 0.75.
    q2_c1 = entries["Q2-C1"]["value"]
    assert q2_c1["kind"] == "rate"
    assert q2_c1["numerator"] == 3
    assert q2_c1["denominator"] == 4  # 2 active seats × 2 days
    assert q2_c1["unit"] == "transactions_per_active_seat_per_day"
    assert q2_c1["value"] == "0.7500"

    # Q2-C2: sum of |amounts| of the three student-originated rows = 5+3+2 = 10.00.
    q2_c2 = entries["Q2-C2"]["value"]
    assert q2_c2["kind"] == "amount"
    assert q2_c2["unit"] == "tokens"
    assert q2_c2["value"] == "10.00"
    assert entries["Q2-C2"]["normalization_dependency"] is None


# --------------------------------------------------------------------------- #
# 3. DB-backed Q5 compute (labor corroborated by a real PayrollEvent)         #
# --------------------------------------------------------------------------- #


def _seed_q5_window(classroom):
    """Seed one payroll credit (2000c) and one manual credit (500c); total income 2500c."""
    cid = classroom.class_id
    teacher_seat_id = classroom.teacher_seat_id
    sA, sB = classroom.students[:2]
    now = utc_now()
    window_start = now - timedelta(hours=1)
    window_end = now + timedelta(hours=1)
    policy = first_payroll_setting(cid)

    # NOTE: FEATContext normalizes correlation ids to the ``corr_`` prefix
    # (app/feats/base.py §Format Discipline), so the PayrollEvent must share that
    # *normalized* id for corroboration to succeed.
    for key, seat, amount, mechanism, event_type, ledger_type in (
        ("labor", sA, "20.00", "system", "payroll", "payroll"),
        ("manual", sB, "5.00", "teacher", "manual_credit", "manual_payment"),
    ):
        with FEATContext("FEAT-PROD-003", correlation_id=f"q5:{key}", idempotency_key=f"q5:{key}"):
            event = PayrollEvent(
                class_id=cid, target_seat_id=seat.seat_id,
                actor_seat_id=teacher_seat_id, correlation_id=f"corr_q5:{key}",
                idempotency_key=f"q5:{key}:evt",
                policy_uuid=policy.policy_uuid, mechanism="TEACHER",
                payroll_event_type=event_type, recorded_at=now,
            )
            db.session.add(event)
            db.session.flush()
            audit_protected("payroll_event", event, "INSERT", PROTECTED_FIELDS_BY_TABLE["payroll_event"])
            create_pending_transaction(
                seat_id=seat.seat_id, class_id=cid, target_seat_id=seat.seat_id,
                actor_seat_id=teacher_seat_id, mechanism=mechanism,
                amount=Decimal(amount), account_type="checking",
                type=ledger_type, description=key,
            )

    # Income composition counts posted rows only.
    with FEATContext("FEAT-LED-003", correlation_id="q5:settle", idempotency_key="q5:settle"):
        for seat in (sA, sB):
            settle_balances(seat.seat_id, cid)

    return cid, window_start, window_end


def test_q5_composition_and_labor_share_reflect_income_categories(app):
    classroom = initialize("chemistry_p1", app)
    cid, start, end = _seed_q5_window(classroom)

    entries = {e["candidate_id"]: e for e in compute_q5(cid, start, end)}

    q5_c1 = entries["Q5-C1"]["value"]
    assert q5_c1["kind"] == "category_fractions"
    assert [(c["category"], c["numerator"], c["denominator"]) for c in q5_c1["categories"]] == [
        ("jobs", 0, 2500), ("passive", 0, 2500), ("payroll", 2000, 2500), ("teacher_injected", 500, 2500),
    ]

    q5_c2 = entries["Q5-C2"]["value"]
    assert q5_c2["kind"] == "ratio"
    assert (q5_c2["antecedent"], q5_c2["consequent"], q5_c2["value"]) == (2000, 2500, "0.8000")


# --------------------------------------------------------------------------- #
# 4. Coverage: the full payload over the income window is materializable        #
# --------------------------------------------------------------------------- #


def test_full_payload_over_income_window_is_materializable(app):
    classroom = initialize("chemistry_p1", app)
    cid, start, end = _seed_q5_window(classroom)

    payload = compute_partial_payload(cid, start, end)
    assert payload["coverage"]["complete"] is True

    result = validate_payload_structure(payload)
    assert result.complete is True
    assert result.present_ids == REQUIRED_SET_V1
    assert result.missing_ids == frozenset()
    assert result.errors == ()

    validate_for_materialization(payload)
