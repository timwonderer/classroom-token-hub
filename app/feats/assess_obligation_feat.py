"""
FEAT-OBLI-001: Assess Obligation

Creates immutable ASSESSMENT event for lawful obligation.
Per DOM-OBL-001 §IX.1 and FEAT-OBLI-001 §III orchestration.

FEAT-OBL-001 is rent payment, a different workflow one letter away; see
docs/TRACKING/FEAT_REGISTRY_RECONCILIATION_2026-09-19.md §V.
"""

from __future__ import annotations

from datetime import datetime
from dataclasses import dataclass

from sqlalchemy.exc import IntegrityError

from app.extensions import db
from app.models import ObligationAssessment
from app.services import obligations_service
from app.feats.base import requires_feat_context, require_recordable_instant, FEATContext


@dataclass
class AssessmentRequest:
    """Input contract for obligation assessment (FEAT-OBLI-001 §II.1)."""
    seat_id: int
    class_id: str
    internal_ref: str  # Stable lineage key for continuing relationship
    correlation_id: str  # Unique ID for this individual liability
    obligation_type: str  # RENT | INSURANCE_PREMIUM
    source_ref: str | None = None  # Opaque upstream authority reference
    source_version_ref: str | None = None  # Immutable version snapshot
    policy_uuid: str | None = None  # Canonical upstream policy identity (rent amount resolves via this)
    bill_cycle_id: int | None = None  # Link to the recurring reminder cycle this assessment belongs to
    source_correlation_id: str | None = None  # Lawful lineage: the obligation this one AROSE FROM (e.g. LATE_FEE → its RENT)
    recorded_at: datetime | None = None  # One decision instant; never earlier than the command


def assess_obligation(
    request: AssessmentRequest,
    *,
    context: FEATContext,
) -> ObligationAssessment:
    """
    Create immutable ASSESSMENT event for a liability.

    This is the sole legal way to create an obligation under DOM-OBL-001.

    Preconditions:
    - request has valid seat_id, class_id scoped to canonical context
    - internal_ref and correlation_id are lawful per upstream authority
    - correlation_id is globally unique

    Postconditions:
    - exactly one ASSESSMENT row created with event_type='ASSESSMENT'
    - no satisfaction events yet created
    - assessment is immutable

    Raises:
    - ValueError if idempotency check fails (replay safety)
    - ValueError if preconditions violated
    """
    # Phase 1: Verification (read-only)

    # Scope validation: caller MUST resolve seat_id and class_id via CanonicalContext
    # and pass both. Obligations domain only validates within assessment_events/bill_cycles
    # tables per DOM-OBL-001 §VI. Cross-domain Seat validation belongs to caller.

    # Required input validation: per FEAT-OBLI-001 §II.1 (required inputs),
    # checked in the verification phase of §III.1
    if not request.seat_id or not request.class_id:
        raise ValueError("seat_id and class_id are required")
    if not request.internal_ref or not request.correlation_id:
        raise ValueError("internal_ref and correlation_id are required")
    if not request.obligation_type:
        raise ValueError("obligation_type is required")

    # Idempotency: per FEAT-OBLI-001 §IV.3, check for replay safety
    if obligations_service.check_idempotency_assessment(
        request.internal_ref,
        request.correlation_id,
    ):
        # Already exists; this is safe replay per FEAT-OBLI-001 §IV.3
        existing = obligations_service.get_assessment_for_correlation(request.correlation_id)
        return existing

    require_recordable_instant(request.recorded_at)

    # Phase 2: Mutation (atomic transaction)

    assessment = ObligationAssessment(
        seat_id=request.seat_id,
        class_id=request.class_id,
        internal_ref=request.internal_ref,
        correlation_id=request.correlation_id,
        event_type='ASSESSMENT',
        obligation_type=request.obligation_type,
        policy_uuid=request.policy_uuid,
        bill_cycle_id=request.bill_cycle_id,
        source_correlation_id=request.source_correlation_id,
        timestamp=request.recorded_at,  # None: the column default records now
        # ledger_transaction_id is NULL for ASSESSMENT (only filled for PAYMENT)
    )

    # The read above is not exclusive: two reconcile runs (audit F8 — the
    # scheduler losing and regaining ownership without the old run finished,
    # audit O5) can both pass it before either commits. The database-level
    # backstop is uq_assessment_events_internal_ref_correlation_event_type
    # (migration 6a01dc7a606b), scoped to this event_type so it cannot
    # resurrect the blanket correlation_id uniqueness 8a7b6c5d4e3f removed —
    # a PAYMENT or WAIVED row sharing this correlation_id is unaffected. A
    # savepoint lets the loser of the race recover the winner's row and
    # return it, rather than surfacing an IntegrityError to the scheduler.
    savepoint = db.session.begin_nested()
    try:
        db.session.add(assessment)
        db.session.flush()  # Get the ID before commit
        savepoint.commit()
    except IntegrityError:
        savepoint.rollback()
        # Filtered on internal_ref too, not just correlation_id (CodeRabbit
        # review on PR #1536): get_assessment_for_correlation()'s own
        # docstring already treats correlation_id as 1:1 with ASSESSMENT
        # (DOM-OBL-001 §VII), so in the documented contract this can never
        # differ — but the partial index this recovery exists for is keyed
        # on (internal_ref, correlation_id), and matching that same pair
        # here, instead of trusting correlation_id alone, means a caller
        # that ever violated that contract gets a loud re-raised
        # IntegrityError rather than a silently wrong row handed back as
        # the "winner".
        existing = ObligationAssessment.query.filter_by(
            internal_ref=request.internal_ref,
            correlation_id=request.correlation_id,
            event_type='ASSESSMENT',
        ).first()
        if existing is not None:
            return existing
        raise

    # Phase 3: Audit trace
    # Per FEAT-OBLI-001 §V, emit ACT-OBLI-001 via DOM-OPS
    # (OPS audit integration deferred to next phase)

    return assessment


@requires_feat_context("FEAT-OBLI-001")
def execute_assess_obligation(
    seat_id: int,
    class_id: str,
    internal_ref: str,
    correlation_id: str,
    obligation_type: str,
    *,
    source_ref: str | None = None,
    source_version_ref: str | None = None,
    policy_uuid: str | None = None,
    bill_cycle_id: int | None = None,
    source_correlation_id: str | None = None,
) -> ObligationAssessment:
    """
    Public FEAT interface for obligation assessment.

    Callable from routes and other FEATs. Wraps assess_obligation() with
    context and transaction management per requires_feat_context.

    ``source_correlation_id`` records lawful lineage when this obligation AROSE
    FROM another (e.g. a LATE_FEE assessed against a delinquent RENT). It is an
    explicit persisted reference — never inferred by parsing correlation strings.

    Returns the immutable ASSESSMENT row.
    """
    request = AssessmentRequest(
        seat_id=seat_id,
        class_id=class_id,
        internal_ref=internal_ref,
        correlation_id=correlation_id,
        obligation_type=obligation_type,
        source_ref=source_ref,
        source_version_ref=source_version_ref,
        policy_uuid=policy_uuid,
        bill_cycle_id=bill_cycle_id,
        source_correlation_id=source_correlation_id,
    )
    return assess_obligation(request, context=None)
