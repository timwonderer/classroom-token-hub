"""
FEAT-OBL-003: Satisfy Obligation

Records lawful satisfaction of an assessed obligation through payment or waiver.
Per DOM-OBL-001 §IX.2 and FEAT-OBL-003 orchestration.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from app.extensions import db
from app.models import BillCycle, ObligationAssessment
from app.services import obligations_service
from app.feats.base import (
    FEATContext, get_active_feat_name, require_recordable_instant, requires_feat_context,
)
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver


# Names the one caller that may waive an insurance premium (FEAT-STOR-007 §V.C).
MISSED_PREMIUM_DECISION = "FEAT-STOR-007:missed-premium-decision"


@dataclass
class SatisfyObligationRequest:
    """Input contract for obligation satisfaction (FEAT-OBL-003 §III)."""
    correlation_id: str  # Identifies the individual liability to satisfy
    class_id: str
    seat_id: int
    method: Literal['PAYMENT', 'WAIVED']  # Satisfaction method
    ledger_transaction_id: int | None = None  # Required for PAYMENT, NULL for WAIVED
    notes: str | None = None  # Optional free-text note (DOM-OBL-001 §VII.1 notes contract)
    recorded_at: datetime | None = None  # One decision instant; never earlier than the command


def _is_skipped_missed_premium(assessment, recorded_at, waiver_authority) -> bool:
    """A premium the teacher's Skip assessed and waives in one act, its period begun.

    The assessment must carry the waiver's own instant, so no premium assessed by
    anything else (the purchase, an advance run, an earlier Retry) can be waived.
    """
    if (
        assessment.obligation_type != 'INSURANCE_PREMIUM'
        or waiver_authority != MISSED_PREMIUM_DECISION
        or get_active_feat_name() != "FEAT-STOR-007"
        or recorded_at is None
    ):
        return False
    cycle = BillCycle.query.filter_by(
        id=assessment.bill_cycle_id, class_id=assessment.class_id
    ).one_or_none()
    if cycle is None:
        return False
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="same_instant",
        candidate=assessment.timestamp, reference=recorded_at,
    ).is_same and not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=cycle.cycle_boundary_at, reference=recorded_at,
    ).is_later


def satisfy_obligation(
    request: SatisfyObligationRequest,
    *,
    context: FEATContext,
    waiver_authority: str | None = None,
) -> ObligationAssessment:
    """
    Record lawful satisfaction of an assessed obligation.

    Per DOM-OBL-001 §IX.2:
    - PAYMENT may occur multiple times for partial payment
    - WAIVED is lawful for rent, and for an insurance premium only under
      MISSED_PREMIUM_DECISION; it closes the outstanding remainder
    - WAIVED creates no Ledger movement

    Preconditions:
    - correlation_id identifies an existing ASSESSMENT
    - method is lawful for the assessment type
    - For PAYMENT: ledger_transaction_id references a lawful Ledger row
    - For PAYMENT: Ledger transaction belongs to same class/seat boundary
    - idempotency_key prevents duplicate satisfaction

    Postconditions:
    - exactly one satisfaction row created with event_type=PAYMENT or WAIVED
    - PAYMENT row references the Ledger transaction
    - WAIVED row has no Ledger reference
    - satisfaction rows are immutable

    Raises:
    - ValueError if preconditions violated
    """
    # Phase 1: Verification (read-only)

    # Retrieve the assessment this satisfies
    assessment = obligations_service.get_assessment_for_correlation(request.correlation_id)
    if not assessment:
        raise ValueError(f"Assessment not found for correlation {request.correlation_id}")

    # Scope validation: assessment must match class/seat
    if assessment.class_id != request.class_id or assessment.seat_id != request.seat_id:
        raise ValueError(
            f"Assessment scope mismatch: expected ({request.seat_id}, {request.class_id}), "
            f"got ({assessment.seat_id}, {assessment.class_id})"
        )

    # A withdrawn assessment never became owed and cannot be satisfied
    # (DOM-OBL-001 §V.8). Checked before the replay lookup: nothing may follow it.
    if obligations_service.get_withdrawal_event(request.correlation_id) is not None:
        raise ValueError(
            f"Assessment {request.correlation_id} was withdrawn and cannot be satisfied"
        )

    # Method validation per FEAT-OBL-003 §IV.3
    if request.method == 'WAIVED':
        if assessment.obligation_type != 'RENT' and not _is_skipped_missed_premium(
            assessment, request.recorded_at, waiver_authority
        ):
            raise ValueError(f"WAIVED is only lawful for RENT; got {assessment.obligation_type}")

    # For PAYMENT, verify Ledger transaction
    if request.method == 'PAYMENT':
        if not request.ledger_transaction_id:
            raise ValueError("PAYMENT method requires ledger_transaction_id")
        # Ledger transaction scope/validity is verified by caller (Ledger FEAT)

    # Idempotency check (FEAT-OBL-003):
    #
    # PAYMENT and WAIVED have DIFFERENT replay identities:
    #
    #   * PAYMENT identity = the ledger transaction it settles. A payment command
    #     owns an idempotent ledger write, so a replay of the same command yields
    #     the same ledger_transaction_id and must return the same PAYMENT event.
    #     Deduping on ledger_transaction_id (NOT on "any PAYMENT for this
    #     correlation") is what lets multiple lawful PARTIAL payments coexist under
    #     one obligation — "one obligation → one correlation → many PAYMENT events".
    #
    #   * WAIVED identity = the correlation. A waiver is a one-time immutable
    #     satisfaction of a specific liability; at most one may exist per obligation.
    if request.method == 'PAYMENT':
        existing = obligations_service.get_payment_event_by_ledger(
            request.ledger_transaction_id
        )
        if existing is not None:
            return existing
    else:  # WAIVED
        if obligations_service.check_idempotency_satisfaction(
            request.correlation_id,
            'WAIVED',
        ):
            existing = (
                db.session.query(ObligationAssessment)
                .filter_by(
                    correlation_id=request.correlation_id,
                    event_type='WAIVED',
                )
                .first()
            )
            return existing

    # Phase 2: Mutation (atomic transaction)

    require_recordable_instant(request.recorded_at)

    # Normalize notes: empty string ≡ NULL per DOM-OBL-001 §VII.1.
    notes_value = (request.notes or '').strip() or None

    satisfaction = ObligationAssessment(
        seat_id=request.seat_id,
        class_id=request.class_id,
        internal_ref=assessment.internal_ref,  # Preserve lineage
        correlation_id=request.correlation_id,  # Link to assessment
        event_type=request.method,  # PAYMENT or WAIVED
        obligation_type=assessment.obligation_type,
        bill_cycle_id=assessment.bill_cycle_id,
        timestamp=request.recorded_at,  # None: the column default records now
        # For PAYMENT, reference the Ledger transaction
        ledger_transaction_id=request.ledger_transaction_id if request.method == 'PAYMENT' else None,
        notes=notes_value,
    )

    db.session.add(satisfaction)
    db.session.flush()

    # Phase 3: Note on derived state
    # Satisfaction status (is_satisfied, is_outstanding, etc.) is derived
    # from immutable assessment + satisfaction event history per DOM-OBL-001 §VIII.
    # It is never persisted as a mutable flag on this row.

    return satisfaction


@requires_feat_context("FEAT-OBL-003")
def execute_satisfy_obligation_payment(
    correlation_id: str,
    class_id: str,
    seat_id: int,
    ledger_transaction_id: int,
) -> ObligationAssessment:
    """
    Public FEAT interface for obligation payment satisfaction.

    Called by Ledger FEAT when a lawful monetary transaction is posted
    toward an obligation.

    The caller (Ledger FEAT) supplies the authoritative ledger_transaction_id
    and must verify scope and lawfulness.

    Returns the immutable PAYMENT satisfaction row.
    """
    request = SatisfyObligationRequest(
        correlation_id=correlation_id,
        class_id=class_id,
        seat_id=seat_id,
        method='PAYMENT',
        ledger_transaction_id=ledger_transaction_id,
    )
    return satisfy_obligation(request, context=None)


@requires_feat_context("FEAT-OBL-003")
def execute_satisfy_obligation_waiver(
    correlation_id: str,
    class_id: str,
    seat_id: int,
    *,
    idempotency_key: str,
    notes: str | None = None,
) -> ObligationAssessment:
    """
    Public FEAT interface for rent obligation waiver.

    Called by authorized administrative route when a teacher lawfully
    waives a rent liability.

    Waiver is rent-only and creates no Ledger movement.

    Args:
        correlation_id: assessment to satisfy
        class_id: canonical class scope
        seat_id: seat owning the assessment
        notes: optional teacher-entered reason, persisted on the WAIVED
               event per DOM-OBL-001 §VII.1 notes contract. NULL/empty
               are equivalent.

    Returns the immutable WAIVED satisfaction row.
    """
    request = SatisfyObligationRequest(
        correlation_id=correlation_id,
        class_id=class_id,
        seat_id=seat_id,
        method='WAIVED',
        ledger_transaction_id=None,
        notes=notes,
    )
    return satisfy_obligation(request, context=None)
