"""Store & Entitlements-owned insurance-claim persistence contracts.

This module is the canonical authority for the *existence, status, basis, and
decision* of an insurance claim (DOM-STORE-001 / FEAT-STOR-003). It owns the
``InsuranceClaim`` lifecycle: ``SUBMITTED → APPROVED/REJECTED``.

Design invariants (see FEAT-STOR-003 §XII / §XVII):

* A claim is correlated to an insurance entitlement lineage but is NEVER
  represented by an ``EntitlementEvent``. Creating or deciding a claim does
  **not** write a ``CONSUMED`` event — the entitlement stays ``GRANTED`` so
  multiple claims may be filed under one active policy.
* Terminal decisions are immutable: only a ``SUBMITTED`` claim may transition.
* No mutable counters. Allowance / weekly-payout / period-payout figures are
  derived by *reading* claim history (a later step), never stored as counters.
* The claim records only product-specific submitted facts. Frozen policy terms
  live in the entitlement/policy lineage, not on the claim.

These functions perform ORM mutations and therefore MUST be invoked inside an
active FEAT context (enforced by ``app.feats.base``). They are the domain layer
composed by FEAT orchestrators, not a public route surface.
"""

from __future__ import annotations

from decimal import Decimal
from datetime import date, datetime
from typing import Iterable, Optional
import uuid

from app.extensions import db
from app.models import (
    ClassEconomy,
    EntitlementEvent,
    InsuranceClaim,
    InsuranceClaimProductivityDate,
    Seat,
    Transaction,
)
from app.services.insurance_coverage_service import ClaimAllocation, class_local_date
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver


# Canonical claim lifecycle states.
SUBMITTED = "SUBMITTED"
APPROVED = "APPROVED"
REJECTED = "REJECTED"
TERMINAL_STATES = frozenset({APPROVED, REJECTED})

_INSURANCE_ENTITLEMENT_TYPE = "INSURANCE"
_TERMINAL_ENTITLEMENT_EVENTS = ("CONSUMED", "EXPIRED", "REVOKED")


class InsuranceClaimServiceError(Exception):
    """Base error for the insurance-claim persistence contract."""


class ClaimEntitlementInvalid(InsuranceClaimServiceError):
    """The referenced entitlement lineage is missing, wrong-type, or terminal."""


class ClaimIdempotencyConflict(InsuranceClaimServiceError):
    """The correlation_id already exists for a different claim context."""


class ClaimNotFound(InsuranceClaimServiceError):
    """No claim exists for the given (claim_id, class_id)."""


class ClaimAlreadyDecided(InsuranceClaimServiceError):
    """Attempted to decide a claim that is already in a terminal state."""


class ProductivityDateConflict(InsuranceClaimServiceError):
    """A class-local date already participates in a PRODUCTIVITY claim lifecycle.

    Enforces the settled one-date-one-lifecycle invariant: within one entitlement
    a date is reserved by at most one SUBMITTED or APPROVED claim.
    Rejection releases the date without deleting its evidence.
    """


class ProductivityAdjudicationError(InsuranceClaimServiceError):
    """A per-date adjudication is malformed (e.g. adjusted hours without a note)."""


def _validate_active_insurance_entitlement(
    *, class_id: str, entitlement_id: str, target_seat_id: int,
    covered_at: Optional[datetime] = None,
) -> EntitlementEvent:
    """Validate the entitlement lineage through the owning Store domain.

    Confirms a GRANTED INSURANCE event exists for the (entitlement_id, class_id,
    target_seat_id) tuple and that the lineage carries no terminal event. Returns
    the GRANTED event so callers can reference its immutable payload.
    """
    granted_event = (
        db.session.query(EntitlementEvent)
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.target_seat_id == target_seat_id,
            EntitlementEvent.event_type == "GRANTED",
        )
        .first()
    )
    if granted_event is None:
        raise ClaimEntitlementInvalid(
            f"No GRANTED entitlement {entitlement_id} for seat {target_seat_id} in class {class_id}"
        )
    if granted_event.entitlement_type != _INSURANCE_ENTITLEMENT_TYPE:
        raise ClaimEntitlementInvalid(
            f"Entitlement {entitlement_id} is {granted_event.entitlement_type}, not INSURANCE"
        )

    terminal = db.session.query(EntitlementEvent).filter(
        EntitlementEvent.entitlement_id == entitlement_id,
        EntitlementEvent.class_id == class_id,
        EntitlementEvent.event_type.in_(_TERMINAL_ENTITLEMENT_EVENTS),
    )
    if covered_at is not None:  # a billing-affected claim: only an end in force then refuses
        terminal = terminal.filter(EntitlementEvent.timestamp <= covered_at)
    terminal_event = terminal.first()
    if terminal_event is not None:
        raise ClaimEntitlementInvalid(
            f"Entitlement {entitlement_id} already terminal: {terminal_event.event_type}"
        )
    return granted_event


def _filter_filed_in_period(
    query, submitted_from, submitted_before, allocation: Optional[ClaimAllocation] = None
):
    """Narrow a claim query to claims allocated to the half-open period ``[from, before)``.

    A claim allocates at its filing time, or at its covered event when it is
    billing-affected (DOM-STORE-001 §VIII.E.1).
    """
    if allocation is not None and allocation.ranges and submitted_from is not None:
        return _filter_allocated(query, submitted_from, submitted_before, allocation)
    if submitted_from is not None:
        query = query.filter(InsuranceClaim.submitted_at >= submitted_from)
    if submitted_before is not None:
        query = query.filter(InsuranceClaim.submitted_at < submitted_before)
    return query


def _filter_allocated(query, window_from, window_before, allocation: ClaimAllocation):
    filed = InsuranceClaim.submitted_at
    if allocation.insurance_type == "TRANSACTION":
        event = Transaction.timestamp
        affected = db.or_(*(
            db.and_(event >= r.from_utc, event < r.end_utc, filed >= r.end_utc)
            for r in allocation.ranges
        ))
        instant = db.case((affected, event), else_=filed)
        return query.outerjoin(Transaction, db.and_(
            Transaction.class_id == InsuranceClaim.class_id,
            Transaction.id == InsuranceClaim.claim_basis["transaction_id"].as_integer(),
        )).filter(instant >= window_from, instant < window_before)

    dated = db.aliased(InsuranceClaimProductivityDate)
    one_of = lambda *conditions: db.exists().where(dated.claim_id == InsuranceClaim.claim_id, *conditions)
    affected = one_of(db.or_(*(
        db.and_(dated.claim_date >= r.from_date, dated.claim_date < r.end_date, filed >= r.end_utc)
        for r in allocation.ranges
    )))
    in_window = one_of(
        dated.claim_date >= class_local_date(allocation.class_id, window_from),
        dated.claim_date < class_local_date(allocation.class_id, window_before),
    )
    return query.filter(db.or_(
        db.and_(affected, in_window),
        db.and_(~affected, filed >= window_from, filed < window_before),
    ))


def create_claim(
    *,
    class_id: str,
    entitlement_id: str,
    target_seat_id: int,
    actor_seat_id: int,
    correlation_id: str,
    claim_basis: dict,
    submitted_at: Optional[datetime] = None,
    covered_at: Optional[datetime] = None,
) -> InsuranceClaim:
    """Create a SUBMITTED insurance claim against an active entitlement lineage.

    Idempotent on ``correlation_id``: replaying with the same correlation and the
    same (class_id, entitlement_id, target_seat_id) returns the existing claim;
    a mismatch raises :class:`ClaimIdempotencyConflict`.

    Raises :class:`ClaimEntitlementInvalid` if the entitlement lineage does not
    validate through the owning domain.
    """
    if not isinstance(claim_basis, dict):
        raise InsuranceClaimServiceError("claim_basis must be a dict of submitted facts")
    if not correlation_id:
        raise InsuranceClaimServiceError("correlation_id is required for idempotent submission")

    existing = (
        db.session.query(InsuranceClaim)
        .filter(InsuranceClaim.correlation_id == correlation_id)
        .first()
    )
    if existing is not None:
        if (
            existing.class_id != class_id
            or existing.entitlement_id != entitlement_id
            or existing.target_seat_id != target_seat_id
        ):
            raise ClaimIdempotencyConflict(
                f"correlation_id {correlation_id} already exists for a different claim context"
            )
        return existing

    _validate_active_insurance_entitlement(
        class_id=class_id,
        entitlement_id=entitlement_id,
        target_seat_id=target_seat_id,
        covered_at=covered_at,
    )

    claim = InsuranceClaim(
        claim_id=str(uuid.uuid4()),
        class_id=class_id,
        entitlement_id=entitlement_id,
        target_seat_id=target_seat_id,
        actor_seat_id=actor_seat_id,
        status=SUBMITTED,
        correlation_id=correlation_id,
        claim_basis=claim_basis,
        submitted_at=submitted_at or canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time"
        ).canonical_now_utc,
    )
    db.session.add(claim)
    db.session.flush()
    return claim


def get_claim(claim_id: str, *, class_id: str) -> Optional[InsuranceClaim]:
    """Return a single class-scoped claim, or ``None``."""
    return (
        db.session.query(InsuranceClaim)
        .filter(
            InsuranceClaim.claim_id == claim_id,
            InsuranceClaim.class_id == class_id,
        )
        .first()
    )


def deciding_teacher_seat(ctx) -> Optional[Seat]:
    """The acting teacher's Seat if they may decide this class's claims (INV-ARC-003).

    The actor must own the class and hold its teacher Seat; otherwise ``None``.
    """
    if ctx.actor_role != "teacher" or ClassEconomy.query.filter_by(
        class_id=ctx.class_id, teacher_user_id=ctx.user_id,
    ).first() is None:
        return None
    return Seat.query.filter_by(
        id=ctx.seat_id, class_id=ctx.class_id, user_id=ctx.user_id, role="teacher",
    ).first()


def reread_entitlement_claims(*, class_id: str, entitlement_id: str) -> None:
    """Overwrite this session's copies of an entitlement's claims and date rows.

    For a caller that has just taken the entitlement lock: anything it loaded
    earlier may be older than a decision committed while it waited.
    """
    for model in (InsuranceClaim, InsuranceClaimProductivityDate):
        db.session.query(model).filter_by(
            class_id=class_id, entitlement_id=entitlement_id
        ).populate_existing().all()


def list_claims_for_entitlement(
    *,
    class_id: str,
    entitlement_id: str,
    target_seat_id: Optional[int] = None,
    statuses: Optional[Iterable[str]] = None,
    submitted_from: Optional[datetime] = None,
    submitted_before: Optional[datetime] = None,
    allocation: Optional[ClaimAllocation] = None,
) -> list[InsuranceClaim]:
    """List claims for one entitlement lineage, newest first.

    Optionally narrowed to a target seat and/or a set of lifecycle states. This
    read is the basis for later derived projections (weekly claimed hours,
    payouts, remaining allowance) — all computed from immutable claim history.

    ``submitted_from`` / ``submitted_before`` narrow to the claims FILED in one
    coverage period ``[from, before)``: a claim draws on the period containing
    its filing time (FEAT-STOR-003 §XII).
    """
    query = db.session.query(InsuranceClaim).filter(
        InsuranceClaim.class_id == class_id,
        InsuranceClaim.entitlement_id == entitlement_id,
    )
    query = _filter_filed_in_period(query, submitted_from, submitted_before, allocation)
    if target_seat_id is not None:
        query = query.filter(InsuranceClaim.target_seat_id == target_seat_id)
    if statuses is not None:
        query = query.filter(InsuranceClaim.status.in_(list(statuses)))
    return query.order_by(
        InsuranceClaim.submitted_at.desc(), InsuranceClaim.claim_id.desc()
    ).all()


def decide_claim(
    *,
    claim_id: str,
    class_id: str,
    decided_by_seat_id: int,
    approved: bool,
    decided_at: Optional[datetime] = None,
    decision_note: Optional[str] = None,
    filing_window_override_reason: Optional[str] = None,
    result_amount: Optional[Decimal] = None,
    payroll_event_id: Optional[int] = None,
    ledger_transaction_id: Optional[int] = None,
) -> InsuranceClaim:
    """Transition a SUBMITTED claim to a terminal APPROVED/REJECTED state.

    Terminal states are immutable: deciding a claim that is not ``SUBMITTED``
    raises :class:`ClaimAlreadyDecided`. Downstream lineage references
    (``result_amount``, ``payroll_event_id``, ``ledger_transaction_id``) are only
    recorded on approval; they remain ``NULL`` for rejections and for claims that
    have not yet been decided. ``filing_window_override_reason`` is recorded when
    given regardless of ``approved`` (the caller enforces when it is required —
    see the approval gate in ``_resolve_insurance_claim_impl``).
    """
    claim = get_claim(claim_id, class_id=class_id)
    if claim is None:
        raise ClaimNotFound(f"Claim {claim_id} not found in class {class_id}")
    if claim.status != SUBMITTED:
        raise ClaimAlreadyDecided(
            f"Claim {claim_id} is already terminal ({claim.status}); decisions are immutable"
        )

    claim.status = APPROVED if approved else REJECTED
    claim.decided_by_seat_id = decided_by_seat_id
    claim.decided_at = decided_at or canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time"
    ).canonical_now_utc
    claim.decision_note = decision_note
    if filing_window_override_reason:
        claim.filing_window_override_reason = filing_window_override_reason
    if approved:
        claim.result_amount = result_amount
        claim.payroll_event_id = payroll_event_id
        claim.ledger_transaction_id = ledger_transaction_id

    db.session.add(claim)
    db.session.flush()
    return claim


# ---------------------------------------------------------------------------
# PRODUCTIVITY claim dates (normalized child rows)
# ---------------------------------------------------------------------------
#
# A PRODUCTIVITY claim asserts one or more class-local loss-dates. Each date is a
# normalized ``InsuranceClaimProductivityDate`` row, NOT a JSON list on the parent
# claim. ``student_claimed_hours`` is immutable submitted truth;
# ``teacher_approved_hours`` / ``adjustment_note`` / ``recognized_payout`` are set
# at adjudication. Weekly/period projections are always re-derived from these rows.


def add_productivity_claim_dates(
    *,
    claim: InsuranceClaim,
    dates: Iterable[tuple],
) -> list[InsuranceClaimProductivityDate]:
    """Attach asserted PRODUCTIVITY loss-dates to a SUBMITTED claim.

    ``dates`` is an iterable of ``(claim_date: date, student_claimed_hours,
    student_explanation: str)`` triples. ``student_explanation`` is required,
    student-authored evidence (never fabricated or backfilled). Rows are created
    with adjudication fields NULL. Idempotent replay: if a row for ``(claim_id,
    claim_date)`` already exists, it is returned unchanged (submitted hours and
    explanation are never rewritten).

    Raises :class:`ProductivityDateConflict` if a date is already used by a
    *different* active claim under the same entitlement. The GRANTED row is
    locked here to serialize date reservations, including direct domain callers.
    """
    db.session.query(EntitlementEvent).filter(
        EntitlementEvent.entitlement_id == claim.entitlement_id,
        EntitlementEvent.class_id == claim.class_id,
        EntitlementEvent.event_type == "GRANTED",
    ).with_for_update().one()
    created: list[InsuranceClaimProductivityDate] = []
    for claim_date, student_claimed_hours, student_explanation in dates:
        if not isinstance(claim_date, date):
            raise InsuranceClaimServiceError(
                f"claim_date must be a datetime.date, got {claim_date!r}"
            )
        hours = Decimal(str(student_claimed_hours))
        if hours < Decimal("0"):
            raise InsuranceClaimServiceError("student_claimed_hours must be non-negative")
        explanation = (student_explanation or "").strip()
        if not explanation:
            raise InsuranceClaimServiceError(
                "student_explanation is required for every PRODUCTIVITY claim date"
            )

        # Idempotent replay within the same case.
        same_case = (
            db.session.query(InsuranceClaimProductivityDate)
            .filter(
                InsuranceClaimProductivityDate.claim_id == claim.claim_id,
                InsuranceClaimProductivityDate.claim_date == claim_date,
            )
            .first()
        )
        if same_case is not None:
            created.append(same_case)
            continue

        # Only pending and approved claims reserve a date; history remains intact.
        taken = (
            db.session.query(InsuranceClaimProductivityDate)
            .join(InsuranceClaim, InsuranceClaim.claim_id == InsuranceClaimProductivityDate.claim_id)
            .filter(
                InsuranceClaim.class_id == claim.class_id,
                InsuranceClaim.status.in_([SUBMITTED, APPROVED]),
                InsuranceClaimProductivityDate.class_id == claim.class_id,
                InsuranceClaimProductivityDate.entitlement_id == claim.entitlement_id,
                InsuranceClaimProductivityDate.claim_date == claim_date,
            )
            .first()
        )
        if taken is not None:
            raise ProductivityDateConflict(
                f"Date {claim_date.isoformat()} already backs claim {taken.claim_id} "
                f"under entitlement {claim.entitlement_id}"
            )

        row = InsuranceClaimProductivityDate(
            claim_id=claim.claim_id,
            entitlement_id=claim.entitlement_id,
            class_id=claim.class_id,
            claim_date=claim_date,
            student_claimed_hours=hours,
            student_explanation=explanation,
        )
        db.session.add(row)
        created.append(row)

    db.session.flush()
    return created


def list_productivity_dates_for_claim(
    claim_id: str, *, class_id: str
) -> list[InsuranceClaimProductivityDate]:
    """All asserted date rows for one claim case, ascending by date."""
    return (
        db.session.query(InsuranceClaimProductivityDate)
        .filter(
            InsuranceClaimProductivityDate.claim_id == claim_id,
            InsuranceClaimProductivityDate.class_id == class_id,
        )
        .order_by(InsuranceClaimProductivityDate.claim_date.asc())
        .all()
    )


def list_productivity_dates_for_entitlement(
    *,
    class_id: str,
    entitlement_id: str,
    submitted_from: Optional[datetime] = None,
    submitted_before: Optional[datetime] = None,
    allocation: Optional[ClaimAllocation] = None,
) -> list[InsuranceClaimProductivityDate]:
    """All asserted date rows across every claim under one entitlement lineage.

    The basis for derived projections (date-allowance used, weekly claimed hours,
    period recognized-payout consumption) — always computed from history, never a
    stored counter. ``submitted_from`` / ``submitted_before`` narrow to the dates
    of claims FILED in one coverage period (FEAT-STOR-003 §XII).
    """
    query = db.session.query(InsuranceClaimProductivityDate).filter(
        InsuranceClaimProductivityDate.class_id == class_id,
        InsuranceClaimProductivityDate.entitlement_id == entitlement_id,
    )
    if submitted_from is not None or submitted_before is not None:
        query = _filter_filed_in_period(
            query.join(
                InsuranceClaim,
                InsuranceClaimProductivityDate.claim_id == InsuranceClaim.claim_id,
            ),
            submitted_from,
            submitted_before,
            allocation,
        )
    return query.order_by(InsuranceClaimProductivityDate.claim_date.asc()).all()


class ProductivityDateWithStatus:
    """A PRODUCTIVITY date row paired with its parent claim's lifecycle status.

    Immutable read projection used to compute the state-sensitive weekly hours
    basis (SUBMITTED = student claimed, APPROVED = teacher approved, REJECTED = 0)
    without the caller re-joining child rows to parent claims.
    """

    __slots__ = ("claim_date", "student_claimed_hours", "teacher_approved_hours", "status")

    def __init__(self, claim_date, student_claimed_hours, teacher_approved_hours, status):
        self.claim_date = claim_date
        self.student_claimed_hours = student_claimed_hours
        self.teacher_approved_hours = teacher_approved_hours
        self.status = status


def list_productivity_dates_with_status_for_entitlement(
    *, class_id: str, entitlement_id: str
) -> list[ProductivityDateWithStatus]:
    """Asserted date rows joined to their parent claim status for one entitlement.

    Powers the weekly claimed-hours projection: each date's contribution depends
    on the owning claim's lifecycle state, which is not stored on the child row.
    """
    rows = (
        db.session.query(
            InsuranceClaimProductivityDate.claim_date,
            InsuranceClaimProductivityDate.student_claimed_hours,
            InsuranceClaimProductivityDate.teacher_approved_hours,
            InsuranceClaim.status,
        )
        .join(
            InsuranceClaim,
            InsuranceClaimProductivityDate.claim_id == InsuranceClaim.claim_id,
        )
        .filter(
            InsuranceClaimProductivityDate.class_id == class_id,
            InsuranceClaimProductivityDate.entitlement_id == entitlement_id,
        )
        .order_by(InsuranceClaimProductivityDate.claim_date.asc())
        .all()
    )
    return [
        ProductivityDateWithStatus(
            claim_date=claim_date,
            student_claimed_hours=student_claimed_hours,
            teacher_approved_hours=teacher_approved_hours,
            status=status,
        )
        for claim_date, student_claimed_hours, teacher_approved_hours, status in rows
    ]


def count_productivity_date_filings(
    *, class_id, entitlement_id, submitted_from, submitted_before, allocation=None
):
    """Count submitted date assertions, including rejected and incomplete claims."""
    return sum(
        len((claim.claim_basis or {}).get("claimed_dates") or [])
        for claim in list_claims_for_entitlement(
            class_id=class_id, entitlement_id=entitlement_id,
            submitted_from=submitted_from, submitted_before=submitted_before,
            allocation=allocation,
        )
    )


def sum_recognized_payout_for_entitlement(
    *,
    class_id: str,
    entitlement_id: str,
    submitted_from: Optional[datetime] = None,
    submitted_before: Optional[datetime] = None,
    allocation: Optional[ClaimAllocation] = None,
) -> Decimal:
    """Σ of persisted ``recognized_payout`` across the entitlement's date history.

    Period payout consumption for PRODUCTIVITY is the sum of immutable recognized
    payouts, never a reconstruction from live pay rate. The period bounds narrow
    it to claims filed in one coverage period.
    """
    total = Decimal("0.00")
    for row in list_productivity_dates_for_entitlement(
        class_id=class_id,
        entitlement_id=entitlement_id,
        submitted_from=submitted_from,
        submitted_before=submitted_before,
        allocation=allocation,
    ):
        if row.recognized_payout is not None:
            total += row.recognized_payout
    return total


def adjudicate_productivity_claim_dates(
    *,
    claim_id: str,
    class_id: str,
    adjudications: dict,
) -> list[InsuranceClaimProductivityDate]:
    """Record per-date adjudication for a PRODUCTIVITY claim being approved.

    ``adjudications`` maps a ``claim_date`` (``datetime.date``) to a dict of:

    * ``teacher_approved_hours`` — adjudicated hours (defaults to the immutable
      submitted hours when omitted);
    * ``adjustment_note`` — REQUIRED iff approved hours differ from submitted
      hours (including a reject-to-zero of a single date);
    * ``recognized_payout`` — the immutable economic result to persist.

    Every asserted date row for the claim MUST appear in ``adjudications``.
    ``student_claimed_hours`` is never rewritten.

    Raises :class:`ProductivityAdjudicationError` on a missing note where hours
    differ, or on an incomplete/extra adjudication set.
    """
    rows = list_productivity_dates_for_claim(claim_id, class_id=class_id)
    if not rows:
        raise ProductivityAdjudicationError(
            f"Claim {claim_id} has no productivity date rows to adjudicate"
        )

    by_date = {row.claim_date: row for row in rows}
    if set(adjudications.keys()) != set(by_date.keys()):
        raise ProductivityAdjudicationError(
            "Adjudication set must cover exactly the claim's asserted dates "
            f"(expected {sorted(d.isoformat() for d in by_date)}, "
            f"got {sorted(d.isoformat() for d in adjudications)})"
        )

    for claim_date, row in by_date.items():
        entry = adjudications[claim_date]
        approved_raw = entry.get("teacher_approved_hours")
        approved_hours = (
            row.student_claimed_hours
            if approved_raw is None
            else Decimal(str(approved_raw))
        )
        if approved_hours < Decimal("0"):
            raise ProductivityAdjudicationError("teacher_approved_hours must be non-negative")
        # Downward-only adjudication: the teacher recognizes at most what the
        # student asserted. Approving MORE than the immutable submitted hours would
        # let adjudication author a claim the student never made, so it is rejected
        # outright (never silently clamped — that would blur teacher intent).
        if approved_hours > row.student_claimed_hours:
            raise ProductivityAdjudicationError(
                f"Date {claim_date.isoformat()}: approved hours ({approved_hours}) "
                f"exceed the student's claimed hours ({row.student_claimed_hours}); "
                f"teacher adjudication is downward-only"
            )

        note = entry.get("adjustment_note")
        if approved_hours != row.student_claimed_hours and not (note and note.strip()):
            raise ProductivityAdjudicationError(
                f"Date {claim_date.isoformat()}: approved hours ({approved_hours}) "
                f"differ from claimed ({row.student_claimed_hours}) but no "
                f"adjustment_note was provided"
            )

        payout_raw = entry.get("recognized_payout")
        recognized_payout = (
            None if payout_raw is None else Decimal(str(payout_raw))
        )

        row.teacher_approved_hours = approved_hours
        row.adjustment_note = note
        row.recognized_payout = recognized_payout
        db.session.add(row)

    db.session.flush()
    return rows
