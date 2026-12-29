"""
Obligations Service — DOM-OBL-001

Read-only canonical interface for obligation facts and derived state.
Does not perform writes; FEATs own all mutation.
"""

from __future__ import annotations

import enum
from collections import defaultdict
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from dataclasses import dataclass, field
from decimal import Decimal
from types import SimpleNamespace
from typing import NamedTuple

from app.extensions import db
from app.models import (
    ObligationAssessment, BillCycle, LedgerMechanism, ObligationCommandReservation, Transaction,
)
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION, SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver,
)


class BillCycleLifecycleError(Exception):
    """Raised when a bill-cycle mutation violates the lifecycle (DOM-OBL-001 §V.7).

    Succession (`schedule_next_bill_cycle`) is lawful only for an empty lineage or
    a non-terminal latest cycle whose assessment point has arrived; termination
    raises it for a lineage that does not exist or is out of class scope.
    """


class SuccessionNotDueError(BillCycleLifecycleError):
    """Succession requested before the latest cycle's ``next_assessment_at``."""


class SuccessionAfterTerminalError(BillCycleLifecycleError):
    """Succession requested for a lineage whose latest cycle is terminal."""


class SuccessionReplayMismatchError(Exception):
    """DOM-OBL-001 §V.7 case 2: a known command identity presented with different terms."""


class SuccessionConflictError(Exception):
    """DOM-OBL-001 §V.7 case 3: a different command created the derived successor.

    Never a replay and never a generic uniqueness failure. The command does not
    re-derive against the advanced lineage.
    """


def get_seat_ids_with_self_payments(class_id: str, window_start, window_end) -> set[int]:
    """Return seat ids with a self-originated obligation PAYMENT in ``[start, end)``.

    Read-only DOM-OBL-001 surface consumed by the Interpretation domain
    (SPEC-ITR-001 §6.2 third source): ``ObligationAssessment`` rows with
    ``event_type='PAYMENT'`` whose referenced Ledger row has ``mechanism=SELF``
    are the authoritative record of a student self-paying an obligation. The
    referenced-row provenance is checked by joining ``ledger_transaction_id`` to
    the Ledger; ``Transaction.type`` is never consulted (INV-ITR-015). Scoped by
    ``class_id`` and the half-open completed-cycle window.
    """
    if not class_id or window_start is None or window_end is None:
        return set()
    rows = (
        db.session.query(ObligationAssessment.seat_id)
        .join(Transaction, Transaction.id == ObligationAssessment.ledger_transaction_id)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.event_type == "PAYMENT",
            ObligationAssessment.timestamp >= window_start,
            ObligationAssessment.timestamp < window_end,
            Transaction.mechanism == LedgerMechanism.SELF,
        )
        .distinct()
        .all()
    )
    return {row.seat_id for row in rows if row.seat_id is not None}


class ObligationEventRow(NamedTuple):
    """One obligation event, projected for Interpretation's Q3 read (SPEC-ITR-001 §8).

    A lightweight, read-only projection of an ``assessment_events`` row carrying
    exactly what Q3 is permitted to interpret. ``assessed_amount_cents`` is the
    canonical amount resolved from the upstream policy for ``ASSESSMENT`` events
    (``None`` for satisfaction events); ``ledger_amount_cents`` is the absolute
    magnitude of the referenced Ledger row for ``PAYMENT`` events (``None``
    otherwise). No Ledger ``type`` string is projected (INV-ITR-015).
    """

    correlation_id: str
    obligation_type: str
    event_type: str  # ASSESSMENT | PAYMENT | WAIVED
    timestamp: datetime
    ledger_transaction_id: int | None
    ledger_amount_cents: int | None
    assessed_amount_cents: int | None


def _to_cents(amount: Decimal | None) -> int | None:
    if amount is None:
        return None
    return int((Decimal(amount) * 100).quantize(Decimal("1")))


def get_obligation_events_for_window(
    class_id: str, window_start, window_end
) -> list[ObligationEventRow]:
    """Return the obligation events needed to interpret Q3 over ``[start, end)``.

    The obligation set for the window is the ``ASSESSMENT`` events whose
    ``timestamp`` falls in ``[window_start, window_end)`` (DOM-OBL-001 §VII: one
    ASSESSMENT per correlation). For those obligations, this also returns their
    ``PAYMENT``/``WAIVED`` satisfaction events with ``timestamp < window_end`` —
    the events that determine the obligation's *final status at window end*
    (SPEC-ITR-001 §8.4). Assessment amounts are resolved from the upstream policy
    (:func:`resolve_assessment_amount`); PAYMENT ledger magnitudes are read from
    the referenced ``Transaction`` row. Scoped by ``class_id`` (multi-tenancy).

    This is a pure DOM-OBL read (INV-ARC-007). Interpretation classifies the
    final per-obligation outcome from these facts; it does not itself decide
    satisfaction here.
    """
    if not class_id or window_start is None or window_end is None:
        return []
    start = window_start
    end = window_end

    assessments = (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.event_type == "ASSESSMENT",
            ObligationAssessment.timestamp >= start,
            ObligationAssessment.timestamp < end,
        )
        .all()
    )
    if not assessments:
        return []

    # A withdrawn assessment never became owed (DOM-OBL-001 §V.8), so it is not
    # an obligation Interpretation interprets; it is dropped here rather than
    # taught to the consumer.
    withdrawn = {
        row.correlation_id
        for row in db.session.query(ObligationAssessment.correlation_id).filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.event_type == "WITHDRAWN",
            ObligationAssessment.timestamp < end,
        )
    }
    assessments = [a for a in assessments if a.correlation_id not in withdrawn]
    if not assessments:
        return []
    correlation_ids = {a.correlation_id for a in assessments}

    rows: list[ObligationEventRow] = [
        ObligationEventRow(
            correlation_id=a.correlation_id,
            obligation_type=a.obligation_type,
            event_type="ASSESSMENT",
            timestamp=a.timestamp,
            ledger_transaction_id=None,
            ledger_amount_cents=None,
            assessed_amount_cents=_to_cents(resolve_assessment_amount(a)),
        )
        for a in assessments
    ]

    satisfaction = (
        db.session.query(ObligationAssessment, Transaction.amount_cents)
        .outerjoin(Transaction, Transaction.id == ObligationAssessment.ledger_transaction_id)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.correlation_id.in_(correlation_ids),
            ObligationAssessment.event_type.in_(["PAYMENT", "WAIVED"]),
            ObligationAssessment.timestamp < end,
        )
        .all()
    )
    for event, amount_cents in satisfaction:
        ledger_cents = None
        if event.event_type == "PAYMENT" and amount_cents is not None:
            ledger_cents = abs(int(amount_cents))
        rows.append(
            ObligationEventRow(
                correlation_id=event.correlation_id,
                obligation_type=event.obligation_type,
                event_type=event.event_type,
                timestamp=event.timestamp,
                ledger_transaction_id=event.ledger_transaction_id,
                ledger_amount_cents=ledger_cents,
                assessed_amount_cents=None,
            )
        )
    return rows


def resolve_assessment_amount(assessment: ObligationAssessment) -> Decimal:
    """Resolve the assessed amount for an assessment event.

    Per DOM-OBL-001 §V.1 and §VII.1, no amount is persisted on
    assessment_events. Amount comes from the upstream policy definition
    addressed by `assessment.policy_uuid`, dispatched by obligation_type.

    Returns Decimal('0.00') when the upstream policy row cannot be
    located (row deleted, policy_uuid unset, or unsupported type). This
    is safe for derived-satisfaction math: an unknown amount treated as
    zero produces `is_satisfied = True` for any non-negative payment,
    which is the same behavior as the pre-remediation stub.
    """
    if assessment is None:
        return Decimal('0.00')

    obligation_type = assessment.obligation_type
    policy_uuid = assessment.policy_uuid

    if obligation_type == 'RENT' and policy_uuid:
        rent = get_rent_settings_for_policy_uuid(policy_uuid)
        if rent and rent.rent_amount is not None:
            return Decimal(str(rent.rent_amount))

    if obligation_type == 'LATE_FEE' and policy_uuid:
        # A LATE_FEE obligation is its own immutable liability that AROSE FROM a
        # delinquent RENT (lineage recorded on `source_correlation_id`). Its
        # amount is the rent policy's configured late penalty, NOT the rent
        # principal. The LATE_FEE assessment carries the same rent policy_uuid so
        # the penalty amount resolves from the same authoritative settings row.
        rent = get_rent_settings_for_policy_uuid(policy_uuid)
        if rent and rent.late_penalty_amount is not None:
            return Decimal(str(rent.late_penalty_amount))

    if obligation_type == 'INSURANCE_PREMIUM' and policy_uuid:
        # The premium is the frozen per-period contract amount of the exact
        # policy version the assessment carries (DOM-POL-001 §VII, frozen by
        # reference; SPEC-ECON-003 §4.4.2). It does not scale with period length.
        from app.services.insurance_definition_service import get_insurance_definition
        policy = get_insurance_definition(policy_uuid, class_id=assessment.class_id)
        if policy is not None and policy.premium is not None:
            return Decimal(str(policy.premium))

    # IMMEDIATE / other types: their upstream contract lives in
    # domain-specific tables not yet centralized here. Callers that need a
    # non-zero amount for those types must resolve upstream and pass
    # explicitly.
    return Decimal('0.00')


def resolve_assessment_due_at(assessment: ObligationAssessment) -> datetime | None:
    """Resolve the "due at" boundary for an assessment event.

    Per DOM-OBL-001 §VII.2, temporal boundaries are owned by
    `bill_cycles`:

    - `bill_cycle.cycle_boundary_at` = the current cycle's own due date D —
      the moment this rent became due.
    - `bill_cycle.next_assessment_at` = pre-set scheduling for when the
      NEXT cycle's due boundary will fire. NOT the current cycle's due
      boundary; do not confuse.

    For cyclic obligations (rent), the due boundary is
    `bill_cycle.cycle_boundary_at`. For immediate charges (§II.C, no
    bill_cycle), the assessment is due at creation time — return the
    event's canonical `timestamp`.

    Returns None only if both bill_cycle lookup fails and no timestamp
    exists on the assessment (should not occur for lawful rows).
    """
    if assessment is None:
        return None

    if assessment.bill_cycle_id:
        cycle = db.session.get(BillCycle, assessment.bill_cycle_id)
        if cycle and cycle.cycle_boundary_at:
            return cycle.cycle_boundary_at

    # Immediate charge (or bill_cycle missing): due at assessment time.
    return assessment.timestamp


class ObligationStatusCode(str, enum.Enum):
    """Derived status of one assessed obligation (DOM-OBL-001 §VIII)."""
    OUTSTANDING = "OUTSTANDING"
    SATISFIED = "SATISFIED"
    WITHDRAWN = "WITHDRAWN"  # never became owed (§V.8); not satisfied, not outstanding


@dataclass(frozen=True)
class ObligationState:
    """The authoritative derived state of one assessed obligation (DOM-OBL-001 §VIII).

    This is the single derivation of paid / outstanding / waived for an
    obligation. Consumers read it (or a narrower read built on it); they do not
    recompute it from assessment events or Ledger rows (INV-ARC-009 §V).
    """
    correlation_id: str
    class_id: str
    seat_id: int
    obligation_type: str
    internal_ref: str
    bill_cycle_id: int | None
    assessed_amount: Decimal
    satisfied_amount: Decimal  # paid magnitude, excluding voided payments
    remaining_amount: Decimal  # zero unless OUTSTANDING
    is_waived: bool
    is_withdrawn: bool
    status: ObligationStatusCode
    due_at: datetime | None

    @property
    def is_satisfied(self) -> bool:
        return self.status is ObligationStatusCode.SATISFIED

    @property
    def is_outstanding(self) -> bool:
        return self.status is ObligationStatusCode.OUTSTANDING

    @property
    def is_payable(self) -> bool:
        return self.status is ObligationStatusCode.OUTSTANDING


@dataclass
class _ClassObligationSnapshot:
    """Every obligation event of one class, loaded at once and grouped by correlation."""
    class_id: str
    events: list = field(default_factory=list)
    assessment: dict = field(default_factory=dict)
    satisfaction: dict = field(default_factory=lambda: defaultdict(list))
    withdrawal: dict = field(default_factory=dict)
    rent_settings: dict = field(default_factory=dict)
    # The identity map holds rows weakly; these references keep them there.
    pinned: list = field(default_factory=list)

    def covers(self, correlation_id: str) -> bool:
        return correlation_id in self.assessment or correlation_id in self.satisfaction \
            or correlation_id in self.withdrawal


_active_snapshot: ContextVar[_ClassObligationSnapshot | None] = ContextVar(
    "class_obligation_snapshot", default=None,
)


def _snapshot_covering(correlation_id: str) -> _ClassObligationSnapshot | None:
    snapshot = _active_snapshot.get()
    return snapshot if snapshot is not None and snapshot.covers(correlation_id) else None


@contextmanager
def class_obligation_snapshot(class_id: str):
    """Answer per-correlation reads for ``class_id`` from one batch load.

    The class-wide rent views derive the state of every assessment the class has
    ever issued; one query per correlation made them grow with every cycle. Inside
    this block the per-correlation getters below, and the Ledger rows and bill
    cycles they reach through the session identity map, come from a handful of
    queries. Correlations outside the class fall through to the normal queries.
    For read paths only: a write inside the block would not be seen.
    """
    if (active := _active_snapshot.get()) is not None and active.class_id == class_id:
        yield active
        return

    from app.models import RentSettings

    events = (
        db.session.query(ObligationAssessment)
        .filter(ObligationAssessment.class_id == class_id)
        .order_by(ObligationAssessment.timestamp.asc(), ObligationAssessment.id.asc())
        .all()
    )
    snapshot = _ClassObligationSnapshot(class_id=class_id, events=events)
    for event in events:
        if event.event_type == 'ASSESSMENT':
            snapshot.assessment.setdefault(event.correlation_id, event)
        elif event.event_type in ('PAYMENT', 'WAIVED'):
            snapshot.satisfaction[event.correlation_id].append(event)
        elif event.event_type == 'WITHDRAWN':
            snapshot.withdrawal.setdefault(event.correlation_id, event)

    # Loaded for the identity map: db.session.get() then serves them without SQL.
    txn_ids = {e.ledger_transaction_id for e in events if e.ledger_transaction_id}
    if txn_ids:
        snapshot.pinned += db.session.query(Transaction).filter(Transaction.id.in_(txn_ids)).all()
    cycle_ids = {e.bill_cycle_id for e in events if e.bill_cycle_id}
    cycles = (
        db.session.query(BillCycle).filter(BillCycle.id.in_(cycle_ids)).all() if cycle_ids else []
    )
    snapshot.pinned += cycles
    policy_uuids = {e.policy_uuid for e in events if e.policy_uuid}
    policy_uuids |= {c.policy_uuid for c in cycles if c.policy_uuid}
    if policy_uuids:
        snapshot.rent_settings = {
            r.policy_uuid: r
            for r in RentSettings.query.filter(RentSettings.policy_uuid.in_(policy_uuids)).all()
        }

    token = _active_snapshot.set(snapshot)
    try:
        yield snapshot
    finally:
        _active_snapshot.reset(token)


def get_rent_settings_for_policy_uuid(policy_uuid: str | None):
    """The RentSettings version a ``policy_uuid`` names, or None."""
    if not policy_uuid:
        return None
    snapshot = _active_snapshot.get()
    if snapshot is not None and policy_uuid in snapshot.rent_settings:
        return snapshot.rent_settings[policy_uuid]
    from app.models import RentSettings
    return RentSettings.query.filter_by(policy_uuid=policy_uuid).first()


def get_assessment_for_correlation(correlation_id: str) -> ObligationAssessment | None:
    """
    Retrieve the original ASSESSMENT event for a correlation.

    Per DOM-OBL-001 §VII: exactly one ASSESSMENT per correlation_id.
    """
    if (snapshot := _snapshot_covering(correlation_id)) is not None:
        return snapshot.assessment.get(correlation_id)
    return (
        db.session.query(ObligationAssessment)
        .filter_by(correlation_id=correlation_id, event_type='ASSESSMENT')
        .first()
    )


def get_obligations_arising_from(source_correlation_id: str) -> list[ObligationAssessment]:
    """Retrieve ASSESSMENT events that AROSE FROM a source obligation.

    Uses the lawful, persisted ``source_correlation_id`` reference — never a
    parsed correlation string. Canonically: the LATE_FEE obligations charged
    against a delinquent RENT share that rent's correlation as their source, so
    this returns a bill's late fees given the rent correlation. Ordered by
    assessment time (oldest first) for stable, chronological settlement/display.
    """
    if not source_correlation_id:
        return []
    return (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.source_correlation_id == source_correlation_id,
            ObligationAssessment.event_type == 'ASSESSMENT',
        )
        .order_by(ObligationAssessment.timestamp.asc(), ObligationAssessment.id.asc())
        .all()
    )


def get_withdrawal_event(correlation_id: str) -> ObligationAssessment | None:
    """The WITHDRAWN event for a correlation, if the assessment was withdrawn (§V.8)."""
    if (snapshot := _snapshot_covering(correlation_id)) is not None:
        return snapshot.withdrawal.get(correlation_id)
    return (
        db.session.query(ObligationAssessment)
        .filter_by(correlation_id=correlation_id, event_type="WITHDRAWN")
        .first()
    )


def get_satisfaction_events(correlation_id: str) -> list[ObligationAssessment]:
    """Retrieve all PAYMENT and WAIVED events for a correlation (in order)."""
    if (snapshot := _snapshot_covering(correlation_id)) is not None:
        return list(snapshot.satisfaction.get(correlation_id, ()))
    return (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.correlation_id == correlation_id,
            ObligationAssessment.event_type.in_(['PAYMENT', 'WAIVED'])
        )
        .order_by(ObligationAssessment.timestamp.asc())
        .all()
    )


def payment_event_magnitude(event: ObligationAssessment) -> Decimal:
    """The amount one PAYMENT event applied: its Ledger magnitude, or zero if voided."""
    if event.event_type != "PAYMENT" or not event.ledger_transaction_id:
        return Decimal("0.00")
    txn = db.session.get(Transaction, event.ledger_transaction_id)
    if txn is None or txn.amount is None:
        return Decimal("0.00")
    return abs(Decimal(str(txn.amount)))


def get_paid_magnitude(correlation_id: str) -> Decimal:
    """Canonical paid amount for an obligation: sum of PAYMENT ledger MAGNITUDES.

    Per DOM-OBL-001 §VIII, paid = sum of the authoritative Ledger amounts from
    PAYMENT events sharing this correlation. Rent payments are posted as NEGATIVE
    debits, so the magnitude (abs) is applied toward the obligation. Multiple
    PAYMENT events (partial payments) accumulate here under one correlation.
    """
    return sum(
        (payment_event_magnitude(event) for event in get_satisfaction_events(correlation_id)),
        Decimal("0.00"),
    )


def get_paid_magnitude_through_event(
    correlation_id: str, boundary_event: ObligationAssessment
) -> Decimal:
    """Sum PAYMENT magnitudes through one immutable satisfaction event."""
    total = Decimal('0.00')
    for event in get_satisfaction_events(correlation_id):
        if event.event_type == 'PAYMENT' and (
            canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION,
                primitive="earlier_than",
                candidate=event.timestamp,
                reference=boundary_event.timestamp,
            ).is_earlier
            or (
                canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION,
                    primitive="same_instant",
                    candidate=event.timestamp,
                    reference=boundary_event.timestamp,
                ).is_same
                and event.id <= boundary_event.id
            )
        ) and event.ledger_transaction_id:
            from app.models import Transaction
            txn = db.session.get(Transaction, event.ledger_transaction_id)
            if txn is not None and txn.amount is not None:
                total += abs(Decimal(str(txn.amount)))
    return total


def get_payment_event_by_ledger(
    ledger_transaction_id: int | None,
) -> ObligationAssessment | None:
    """Return the PAYMENT event referencing a specific ledger transaction, if any.

    A PAYMENT's replay identity is the ledger transaction it settles (the payment
    command's owned, idempotent ledger write). Deduping on this — rather than on
    "any PAYMENT exists for the correlation" — is what allows multiple lawful
    partial payments to coexist under one obligation while each individual payment
    command remains replay-safe.
    """
    if ledger_transaction_id is None:
        return None
    return (
        db.session.query(ObligationAssessment)
        .filter_by(
            ledger_transaction_id=ledger_transaction_id,
            event_type='PAYMENT',
        )
        .first()
    )


def get_obligation_state(
    correlation_id: str,
    *,
    as_of: datetime | None = None,
) -> ObligationState | None:
    """Derive the authoritative state of one obligation (DOM-OBL-001 §VIII).

    ``as_of`` limits the satisfaction facts to those recorded at or before it;
    omitted, every recorded fact counts. Voided payments never count.
    """
    assessment = get_assessment_for_correlation(correlation_id)
    if assessment is None:
        return None

    satisfied_amount = Decimal("0.00")
    is_waived = False
    cutoff = as_of
    for event in get_satisfaction_events(correlation_id):
        if cutoff is not None and canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(assessment.class_id),
            primitive="later_than",
            candidate=event.timestamp,
            reference=cutoff,
        ).is_later:
            continue
        if event.event_type == "PAYMENT":
            satisfied_amount += payment_event_magnitude(event)
        elif event.event_type == "WAIVED":
            is_waived = True

    assessed_amount = resolve_assessment_amount(assessment)
    withdrawal = get_withdrawal_event(correlation_id)
    is_withdrawn = withdrawal is not None and (
        cutoff is None or not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(assessment.class_id),
            primitive="later_than",
            candidate=withdrawal.timestamp,
            reference=cutoff,
        ).is_later
    )
    if is_withdrawn:
        # Never became owed (DOM-OBL-001 §V.8). Deliberately NOT satisfied: a
        # withdrawn future period and a paid, committed one are different outcomes.
        status = ObligationStatusCode.WITHDRAWN
        remaining = Decimal("0.00")
    elif is_waived or satisfied_amount >= assessed_amount:
        status = ObligationStatusCode.SATISFIED
        remaining = Decimal("0.00")
    else:
        status = ObligationStatusCode.OUTSTANDING
        remaining = assessed_amount - satisfied_amount

    return ObligationState(
        correlation_id=correlation_id,
        class_id=assessment.class_id,
        seat_id=assessment.seat_id,
        obligation_type=assessment.obligation_type,
        internal_ref=assessment.internal_ref,
        bill_cycle_id=assessment.bill_cycle_id,
        assessed_amount=assessed_amount,
        satisfied_amount=satisfied_amount,
        remaining_amount=remaining,
        is_waived=is_waived,
        is_withdrawn=is_withdrawn,
        status=status,
        due_at=resolve_assessment_due_at(assessment),
    )


def is_obligation_past_due(
    state: ObligationState,
    *,
    reference_time_utc: datetime | None = None,
) -> bool:
    """Past due = OUTSTANDING and the reference time is after ``due_at``.

    "After" is evaluated through the canonical temporal resolver in the class's
    authority (INV-ARC-015 §VII), never against a database or process clock.
    """
    if not state.is_outstanding or state.due_at is None:
        return False
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=state.class_id),
        primitive="later_than",
        reference_time_utc=reference_time_utc,
        candidate=canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=state.class_id),
            primitive="current_time",
            reference_time_utc=reference_time_utc,
        ).canonical_now_utc,
        reference=state.due_at,
    ).is_later


def get_assessment_events_for_seat_class(
    seat_id: int,
    class_id: str,
    obligation_type: str | None = None,
) -> list[ObligationAssessment]:
    """
    Retrieve all assessment events for a seat in a class.

    Optionally filter by obligation_type (RENT, INSURANCE_PREMIUM).
    Returns in creation order (immutable append-only facts).
    """
    snapshot = _active_snapshot.get()
    if snapshot is not None and snapshot.class_id == class_id:
        return [
            e for e in snapshot.events
            if e.seat_id == seat_id and (not obligation_type or e.obligation_type == obligation_type)
        ]
    query = (
        db.session.query(ObligationAssessment)
        .filter_by(seat_id=seat_id, class_id=class_id)
    )
    if obligation_type:
        query = query.filter_by(obligation_type=obligation_type)

    return query.order_by(ObligationAssessment.timestamp.asc()).all()


def get_bill_cycles_for_internal_ref(internal_ref: str) -> list[BillCycle]:
    """
    Retrieve all bill cycles for an internal reference.

    Per DOM-OBL-001 §VII.3: identity-blind temporal reminder state.
    Returns in cycle number order.
    """
    return (
        db.session.query(BillCycle)
        .filter_by(internal_ref=internal_ref)
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )


def get_latest_bill_cycle(internal_ref: str) -> BillCycle | None:
    """Get the most recent cycle for an internal reference."""
    return (
        db.session.query(BillCycle)
        .filter_by(internal_ref=internal_ref)
        .order_by(BillCycle.cycle_number.desc())
        .first()
    )


def _is_cycle_committed(cycle: BillCycle) -> bool:
    """A not-yet-begun period is committed once any satisfaction is applied (§V.8)."""
    assessments = (
        db.session.query(ObligationAssessment)
        .filter_by(bill_cycle_id=cycle.id, event_type="ASSESSMENT")
        .all()
    )
    return any(get_satisfaction_events(a.correlation_id) for a in assessments)


def get_stop_renewal_instant(
    class_id: str,
    internal_ref: str,
    *,
    reference_time_utc: datetime | None = None,
) -> datetime | None:
    """Where a lineage would end if renewal were stopped now (DOM-OBL-001 §V.7).

    The end of the last committed period: the current period is committed; a
    scheduled, not-yet-begun period (advance assessment) is committed only if
    any satisfaction has been applied to it. None when there is no open lineage
    in this class. Read-only — terminate_bill_cycle uses the same derivation, so
    a preview and the command cannot disagree.
    """
    latest = get_latest_bill_cycle(internal_ref)
    if latest is None or latest.class_id != class_id or latest.next_assessment_at is None:
        return None
    current = get_current_bill_cycle(class_id, internal_ref, reference_time_utc=reference_time_utc)
    if current is None or latest.id == current.id:
        return latest.next_assessment_at
    if _is_cycle_committed(latest):
        return latest.next_assessment_at
    return current.next_assessment_at


def check_idempotency_assessment(
    internal_ref: str,
    correlation_id: str,
) -> bool:
    """
    Check if an assessment already exists for this lineage.

    Per FEAT-OBLI-001: assessment must be idempotent by (internal_ref, correlation_id).
    Returns True if already exists.
    """
    existing = (
        db.session.query(ObligationAssessment)
        .filter_by(
            internal_ref=internal_ref,
            correlation_id=correlation_id,
            event_type='ASSESSMENT',
        )
        .first()
    )
    return existing is not None


def check_idempotency_satisfaction(
    correlation_id: str,
    method: str,  # 'PAYMENT' or 'WAIVED'
) -> bool:
    """
    Check if a satisfaction of this type already exists.

    Per FEAT-OBL-003: satisfaction must be idempotent by (correlation_id, method).
    Returns True if already exists.
    """
    existing = (
        db.session.query(ObligationAssessment)
        .filter_by(
            correlation_id=correlation_id,
            event_type=method,
        )
        .first()
    )
    return existing is not None


class SuccessionEligibility(enum.Enum):
    """Succession eligibility of a bill-cycle lineage (DOM-OBL-001 §V.7)."""
    EMPTY = "EMPTY"  # no cycle yet: succession creates cycle 1
    DUE = "DUE"  # non-terminal latest cycle whose next_assessment_at has arrived
    NOT_DUE = "NOT_DUE"  # non-terminal latest cycle, next_assessment_at still ahead
    TERMINAL = "TERMINAL"  # latest cycle is terminal: succession is unlawful


def _class_ctx(class_id: str) -> SimpleNamespace:
    return SimpleNamespace(class_id=class_id)


def get_assessment_point(cycle: BillCycle) -> datetime | None:
    """When the successor of ``cycle`` is assessed (DOM-OBL-001 §V.7).

    ``next_assessment_at − preview``, where ``preview`` is the bill preview
    interval of the immutable policy version ``cycle.policy_uuid`` — the cycle's
    own frozen terms, never the family's current row. A preview of N days places
    the point at class-local midnight N calendar days before the boundary; a
    preview of 0 places it at ``next_assessment_at`` itself. ``None`` for a
    terminal cycle.
    """
    if cycle.next_assessment_at is None:
        return None
    preview_days = 0
    if cycle.policy_uuid:
        from app.services.policy_reference_service import (
            PolicyReferenceNotFound,
            get_bill_preview_days,
        )
        try:
            preview_days = get_bill_preview_days(cycle.policy_uuid, class_id=cycle.class_id)
        except PolicyReferenceNotFound:
            preview_days = 0
    if preview_days <= 0:
        return cycle.next_assessment_at
    return _start_of_class_day_before(cycle.class_id, cycle.next_assessment_at, preview_days)


def _start_of_class_day_before(class_id: str, instant_utc: datetime, days: int) -> datetime:
    """Start of the class-local day ``days`` calendar days before the one holding
    ``instant_utc`` — the day itself, not ``days × 24h``, which lands an hour off
    class midnight whenever a DST change falls in between.

    Composed of resolver primitives only (SPEC-TIME-001 §XII): step to the middle
    of the target day, take that day, take its start. From 00:00 on the start
    day, ``days × 24h`` back then 12h forward is 12:00 on the target day, moved
    by at most the net UTC-offset change between the two days — an hour or two,
    never enough to leave it.
    """
    ctx = _class_ctx(class_id)
    day_start = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
        reference_time_utc=instant_utc,
    ).boundary_start_utc
    midday = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="shift_timestamp",
        timestamp=day_start,
        elapsed_seconds=12 * 3600 - days * 24 * 3600,
    ).shifted_timestamp_utc
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
        reference_time_utc=midday,
    ).boundary_start_utc


def get_succession_eligibility(
    class_id: str,
    internal_ref: str,
    *,
    reference_time_utc: datetime | None = None,
) -> tuple[SuccessionEligibility, BillCycle | None]:
    """Whether a lineage may lawfully be succeeded at the reference time.

    The single authoritative answer, used by ``schedule_next_bill_cycle`` itself
    and by any caller that needs to know before asking (INV-ARC-009 §V: callers
    do not reconstruct domain eligibility). Succession is due once the latest
    cycle's assessment point (:func:`get_assessment_point`) has arrived, evaluated
    through the canonical temporal resolver (INV-ARC-015 §VII). Returns the latest
    cycle read, so the caller derives from the same state it evaluated.
    """
    latest = (
        db.session.query(BillCycle)
        .filter_by(class_id=class_id, internal_ref=internal_ref)
        .order_by(BillCycle.cycle_number.desc())
        .first()
    )
    if latest is None:
        return SuccessionEligibility.EMPTY, None
    if latest.next_assessment_at is None:
        return SuccessionEligibility.TERMINAL, latest
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    not_yet = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="later_than",
        candidate=get_assessment_point(latest),
        reference=reference,
    ).is_later
    return (SuccessionEligibility.NOT_DUE if not_yet else SuccessionEligibility.DUE), latest


def last_class_day_before(class_id: str, exclusive_end_utc: datetime):
    """The class-local day holding the last instant of a period ending at
    ``exclusive_end_utc`` — e.g. the last covered day of ``[start, end)``.

    Composed of resolver primitives only (SPEC-TIME-001 §XII: no calendar
    arithmetic outside the resolver): step back one second, take its day.
    """
    ctx = SimpleNamespace(class_id=class_id)
    last_instant = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="shift_timestamp",
        timestamp=exclusive_end_utc,
        elapsed_seconds=-1,
    ).shifted_timestamp_utc
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_evaluation_day",
        reference_time_utc=last_instant,
    ).evaluation_date


def get_termination_instant(class_id: str, internal_ref: str) -> datetime | None:
    """The lineage's termination instant (§V.7), or ``None`` if not terminated."""
    terminal = (
        db.session.query(BillCycle)
        .filter(
            BillCycle.class_id == class_id,
            BillCycle.internal_ref == internal_ref,
            BillCycle.next_assessment_at.is_(None),
        )
        .order_by(BillCycle.cycle_number.desc())
        .first()
    )
    return terminal.cycle_boundary_at if terminal is not None else None


def get_current_bill_cycle(
    class_id: str,
    internal_ref: str,
    *,
    reference_time_utc: datetime | None = None,
) -> BillCycle | None:
    """The cycle whose period contains the reference time (DOM-OBL-001 §V.7).

    ``cycle_boundary_at ≤ T < next_assessment_at``, among non-terminal cycles,
    and only if the lineage has no termination instant at or before T. The
    latest cycle is NOT a proxy for this: under advance assessment the latest is
    routinely an upcoming cycle whose period has not begun. A scheduled cycle
    that begins at or after the termination instant never becomes current.
    """
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    instant = get_termination_instant(class_id, internal_ref)
    if instant is not None and not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="later_than",
        candidate=instant,
        reference=reference,
    ).is_later:
        return None
    cycles = (
        db.session.query(BillCycle)
        .filter(
            BillCycle.class_id == class_id,
            BillCycle.internal_ref == internal_ref,
            BillCycle.next_assessment_at.isnot(None),
        )
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )
    for cycle in cycles:
        contains = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="between_boundaries",
            reference_time_utc=reference,
            candidate=reference,
            start_boundary=cycle.cycle_boundary_at,
            end_boundary=cycle.next_assessment_at,
        ).is_between
        if contains:
            return cycle
    return None


def list_missed_cycles(
    class_id: str,
    internal_refs,
    *,
    reference_time_utc: datetime | None = None,
) -> list[BillCycle]:
    """Cycles whose period ended with no assessment recorded before its end.

    One set-based read over the given lineages of one class. A later assessment
    (a retried or skipped premium) does not take a period off this list.
    Terminal cycles have no period and never appear.
    """
    refs = list(internal_refs)
    if not refs:
        return []
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    assessed_in_time = db.session.query(ObligationAssessment.id).filter(
        ObligationAssessment.class_id == BillCycle.class_id,
        ObligationAssessment.bill_cycle_id == BillCycle.id,
        ObligationAssessment.event_type == "ASSESSMENT",
        ObligationAssessment.timestamp < BillCycle.next_assessment_at,
    ).exists()
    return (
        db.session.query(BillCycle)
        .filter(
            BillCycle.class_id == class_id,
            BillCycle.internal_ref.in_(refs),
            BillCycle.next_assessment_at <= reference,  # NULL (terminal) never matches
            ~assessed_in_time,
        )
        .order_by(BillCycle.internal_ref, BillCycle.cycle_number)
        .all()
    )


def list_unassessed_cycles(class_id: str, internal_refs) -> list[BillCycle]:
    """Recorded periods of the given lineages that carry no assessment at all.

    Terminal cycles, and periods beginning at or after their lineage's
    termination instant, are never effective and are left out. One query.
    """
    refs = list(internal_refs)
    if not refs:
        return []
    assessed = db.session.query(ObligationAssessment.id).filter(
        ObligationAssessment.class_id == BillCycle.class_id,
        ObligationAssessment.bill_cycle_id == BillCycle.id,
        ObligationAssessment.event_type == "ASSESSMENT",
    ).exists()
    terminal = db.aliased(BillCycle)
    terminated = db.session.query(terminal.id).filter(
        terminal.class_id == BillCycle.class_id,
        terminal.internal_ref == BillCycle.internal_ref,
        terminal.next_assessment_at.is_(None),
        terminal.cycle_boundary_at <= BillCycle.cycle_boundary_at,
    ).exists()
    return (
        db.session.query(BillCycle)
        .filter(
            BillCycle.class_id == class_id,
            BillCycle.internal_ref.in_(refs),
            BillCycle.next_assessment_at.isnot(None),
            ~assessed,
            ~terminated,
        )
        .order_by(BillCycle.cycle_boundary_at, BillCycle.internal_ref)
        .all()
    )


def list_waived_cycles(class_id: str, internal_ref: str) -> list[BillCycle]:
    """The lineage's cycles whose liability was waived, oldest first."""
    waived = db.session.query(ObligationAssessment.correlation_id).filter(
        ObligationAssessment.class_id == class_id,
        ObligationAssessment.internal_ref == internal_ref,
        ObligationAssessment.event_type == "WAIVED",
    )
    billed = db.session.query(ObligationAssessment.bill_cycle_id).filter(
        ObligationAssessment.class_id == class_id,
        ObligationAssessment.event_type == "ASSESSMENT",
        ObligationAssessment.correlation_id.in_(waived),
    )
    return (
        BillCycle.query.filter(BillCycle.class_id == class_id, BillCycle.id.in_(billed))
        .order_by(BillCycle.cycle_boundary_at)
        .all()
    )


def list_cycles_with_first_assessment(
    class_id: str,
    internal_refs,
    *,
    window_start: datetime,
    window_end: datetime,
) -> list[tuple[BillCycle, datetime | None]]:
    """``(cycle, first assessment instant or None)`` around ``[window_start, window_end)``.

    The non-terminal cycles of the given lineages that overlap the range, plus
    the period (across those lineages) that ended last before it. One query.
    """
    refs = list(internal_refs)
    if not refs:
        return []
    in_refs = BillCycle.internal_ref.in_(refs)
    previous_end = (
        db.session.query(db.func.max(BillCycle.next_assessment_at))
        .filter(BillCycle.class_id == class_id, in_refs, BillCycle.next_assessment_at <= window_start)
        .scalar_subquery()
    )
    first = (
        db.session.query(
            ObligationAssessment.bill_cycle_id.label("cycle_id"),
            db.func.min(ObligationAssessment.timestamp).label("assessed_at"),
        )
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.internal_ref.in_(refs),
            ObligationAssessment.event_type == "ASSESSMENT",
        )
        .group_by(ObligationAssessment.bill_cycle_id)
        .subquery()
    )
    rows = (
        db.session.query(BillCycle, first.c.assessed_at)
        .outerjoin(first, first.c.cycle_id == BillCycle.id)
        .filter(
            BillCycle.class_id == class_id,
            in_refs,
            BillCycle.cycle_boundary_at < window_end,
            db.or_(
                BillCycle.next_assessment_at > window_start,
                BillCycle.next_assessment_at == previous_end,
            ),
        )
        .order_by(BillCycle.cycle_boundary_at, BillCycle.id)
        .all()
    )
    return [(cycle, assessed_at) for cycle, assessed_at in rows]


def are_required_obligations_satisfied(
    class_id: str,
    internal_ref: str,
    *,
    reference_time_utc: datetime | None = None,
    missed_grace_days: int | None = None,
) -> bool:
    """Whether every required obligation of a bill-cycle lineage is satisfied (§VIII).

    Required = every assessment bound to one of the lineage's cycles whose due
    boundary has arrived at the reference time, evaluated against facts recorded
    at or before that time. Not-yet-due (including advance-assessed),
    not-yet-assessed (recorded after the reference time) and WITHDRAWN
    assessments are not required. Product-blind; consumers MUST NOT
    reconstruct this from obligation tables.

    ``missed_grace_days`` (chosen by the consumer from its frozen terms): an
    assessment recorded at or after its own cycle's period end is not required
    until that many class-local days after the assessment.
    """
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    period_ends = dict(
        db.session.query(BillCycle.id, BillCycle.next_assessment_at)
        .filter_by(class_id=class_id, internal_ref=internal_ref)
        .all()
    )
    if not period_ends:
        return True
    assessments = (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.bill_cycle_id.in_(list(period_ends)),
            ObligationAssessment.event_type == "ASSESSMENT",
        )
        .all()
    )
    for assessment in assessments:
        if canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="later_than",
            candidate=assessment.timestamp,
            reference=reference,
        ).is_later:
            continue  # not yet assessed then: nothing was payable
        period_end = period_ends[assessment.bill_cycle_id]
        if (
            missed_grace_days is not None
            and period_end is not None
            and not canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=_class_ctx(class_id),
                primitive="later_than",
                candidate=period_end,
                reference=assessment.timestamp,
            ).is_later
        ):
            deadline = canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=_class_ctx(class_id),
                primitive="shift_calendar_days",
                timestamp=assessment.timestamp,
                days=missed_grace_days,
            ).shifted_timestamp_utc
            if canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=_class_ctx(class_id),
                primitive="later_than",
                candidate=deadline,
                reference=reference,
            ).is_later:
                continue  # billed after its period ended: still within its grace
        state = get_obligation_state(assessment.correlation_id, as_of=reference)
        if state is None or state.is_withdrawn or state.due_at is None:
            continue
        if canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="later_than",
            candidate=state.due_at,
            reference=reference,
        ).is_later:
            continue  # not due yet
        if not state.is_satisfied:
            return False
    return True


def get_seat_current_period_state(
    class_id: str,
    internal_ref: str,
    seat_id: int,
    *,
    reference_time_utc: datetime | None = None,
) -> ObligationState | None:
    """One seat's obligation for the period in effect now, or ``None``.

    The period is the lineage's current cycle (temporal, never merely the
    latest). ``None`` when no period is in effect or the seat was not assessed
    for it. Consumers ask "has this seat paid for the current period" here
    rather than re-deriving a period from policy settings.
    """
    cycle = get_current_bill_cycle(class_id, internal_ref, reference_time_utc=reference_time_utc)
    if cycle is None:
        return None
    assessment = (
        db.session.query(ObligationAssessment)
        .filter_by(
            class_id=class_id,
            bill_cycle_id=cycle.id,
            seat_id=seat_id,
            event_type="ASSESSMENT",
        )
        .order_by(ObligationAssessment.id.asc())
        .first()
    )
    if assessment is None:
        return None
    return get_obligation_state(assessment.correlation_id)


def seat_has_surviving_obligations(
    class_id: str,
    seat_id: int,
    obligation_types: tuple[str, ...],
    *,
    reference_time_utc: datetime | None = None,
) -> bool:
    """Whether a seat has obligation state that still needs to be resolvable.

    True when any of the seat's assessments of these types is OUTSTANDING, or is
    bound to a period that has not yet ended (a current or committed period).
    Disabling the creation of new obligations never makes such state
    unreachable (DOM-OBL-001 §IX.16).
    """
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_class_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    assessments = (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.seat_id == seat_id,
            ObligationAssessment.event_type == "ASSESSMENT",
            ObligationAssessment.obligation_type.in_(obligation_types),
        )
        .all()
    )
    for assessment in assessments:
        state = get_obligation_state(assessment.correlation_id)
        if state is None or state.is_withdrawn:
            continue
        if state.is_outstanding:
            return True
        cycle = db.session.get(BillCycle, assessment.bill_cycle_id) if assessment.bill_cycle_id else None
        if cycle is not None and cycle.next_assessment_at is not None and canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=_class_ctx(class_id),
            primitive="later_than",
            candidate=cycle.next_assessment_at,
            reference=reference,
        ).is_later:
            return True
    return False


def get_default_payment_target(class_id: str, internal_ref: str) -> ObligationState | None:
    """The obligation a payment settles when none is selected (DOM-OBL-001 §VIII).

    The oldest OUTSTANDING assessment on the obligation lineage ``internal_ref``,
    by due boundary. Callers do not order assessments themselves.
    """
    assessments = (
        db.session.query(ObligationAssessment)
        .filter_by(class_id=class_id, internal_ref=internal_ref, event_type="ASSESSMENT")
        .all()
    )
    outstanding = [
        state
        for state in (get_obligation_state(a.correlation_id) for a in assessments)
        if state is not None and state.is_outstanding
    ]
    if not outstanding:
        return None
    return min(outstanding, key=lambda st: (st.due_at, st.correlation_id))


def get_obligation_command_reservation(
    class_id: str,
    command_name: str,
    idempotency_key: str,
) -> ObligationCommandReservation | None:
    """Look up a recorded Obligations command by its identity (DOM-OBL-001 §V.7).

    Replay is decided by command identity, never by whether a bill-cycle row of
    a given shape exists.
    """
    return (
        db.session.query(ObligationCommandReservation)
        .filter_by(
            class_id=class_id,
            command_name=command_name,
            idempotency_key=idempotency_key,
        )
        .one_or_none()
    )


# ---- Rent-specific read models (domain-aware projections) ----


def get_assessments_for_bill_cycle(
    bill_cycle_id: int,
    obligation_type: str | None = None,
) -> list[ObligationAssessment]:
    """
    Retrieve ASSESSMENT events linked to a specific bill cycle.

    Per DOM-OBL-001 v2.5: bill_cycles define periods; assessments link via bill_cycle_id FK.
    This is the canonical way to find assessments for a coverage period.

    Args:
        bill_cycle_id: The bill cycle ID
        obligation_type: Optional filter for obligation type (RENT, INSURANCE_PREMIUM, etc.)

    Returns:
        List of ASSESSMENT events (not PAYMENT or WAIVED events)
    """
    query = (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.bill_cycle_id == bill_cycle_id,
            ObligationAssessment.event_type == 'ASSESSMENT',
        )
    )

    if obligation_type:
        query = query.filter(ObligationAssessment.obligation_type == obligation_type)

    return query.order_by(ObligationAssessment.timestamp.asc()).all()


def get_paid_rent_assessments_for_cycle(
    class_id: str,
    coverage_month: int,
    coverage_year: int,
    seat_ids: list[int] | None = None,
) -> list[ObligationAssessment]:
    """Return PAID RENT ASSESSMENT events for a coverage cycle.

    Canonical semantics (DOM-OBL-001 §VII/§VIII): obligations are event-sourced
    and identity-blind by type. A RENT ASSESSMENT is *paid* iff it has at least
    one PAYMENT satisfaction event sharing its correlation_id. The coverage cycle
    is resolved via bill_cycles whose cycle_boundary_at falls in the requested
    (coverage_month, coverage_year), scoped to the class for multi-tenancy.

    Note: this replaces a removed pre-v2.5 helper that was a thin alias returning
    *all* rent assessments regardless of payment. The canonical "paid" filter
    (payment evidence) is applied here so callers observing "has paid rent" get
    the meaning the name promises.

    Args:
        class_id: Class scope (multi-tenancy boundary).
        coverage_month: Calendar month the cycle covers (1-12).
        coverage_year: Calendar year the cycle covers.
        seat_ids: Optional restriction to specific seats.

    Returns:
        List of paid RENT ASSESSMENT events (each exposes .seat, .id,
        .correlation_id), in assessment-timestamp order.
    """
    from sqlalchemy import extract

    matching_bill_cycle_ids = [
        row[0]
        for row in (
            db.session.query(BillCycle.id)
            .filter(
                BillCycle.class_id == class_id,
                extract('month', BillCycle.cycle_boundary_at) == coverage_month,
                extract('year', BillCycle.cycle_boundary_at) == coverage_year,
            )
            .all()
        )
    ]
    if not matching_bill_cycle_ids:
        return []

    query = (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.obligation_type == 'RENT',
            ObligationAssessment.event_type == 'ASSESSMENT',
            ObligationAssessment.bill_cycle_id.in_(matching_bill_cycle_ids),
        )
    )
    if seat_ids:
        query = query.filter(ObligationAssessment.seat_id.in_(seat_ids))

    assessments = query.order_by(ObligationAssessment.timestamp.asc()).all()

    # Canonical paid-filter: keep only assessments with a PAYMENT satisfaction event.
    return [
        assessment
        for assessment in assessments
        if any(
            event.event_type == 'PAYMENT'
            for event in get_satisfaction_events(assessment.correlation_id)
        )
    ]


# Records in assessment_events that are not obligations. An NSF fee is a
# Ledger fee, a side effect of a negative ledger balance; it was written here
# only because it ran through the assessment mechanism. It is one debit, never
# assessed and later satisfied, so it confers no obligation finality on that
# debit, and Ledger reverses it like any other fee (DOM-OBL-001 §II.C). No new
# NSF fee is charged; these rows are history.
NON_OBLIGATION_ASSESSMENT_TYPES = frozenset({"NSF_FEE"})


def is_obligation_related_transaction(transaction_id: int | None, *, class_id: str) -> bool:
    """Return True iff a ledger transaction has obligation provenance.

    Per SPEC-OPS-001 §VII (INV-OPS-008), obligation-relatedness is determined by
    *provenance*, not representation: a monetary transaction is obligation-related
    iff an obligation event (assessment_events) references it via
    ``ledger_transaction_id``. Such transactions are neither voidable nor
    reversible; monetary remediation must be a new, independently authorized
    adjustment (INV-OPS-009).

    A row in ``NON_OBLIGATION_ASSESSMENT_TYPES`` is not an obligation event, so
    its reference makes nothing obligation-related.

    Args:
        transaction_id: Ledger transaction id to test (None → False).
        class_id: Class the transaction belongs to; obligation events are read
            only within it (INV-ARC-002).

    Returns:
        True if any obligation event references this transaction, else False.
    """
    if transaction_id is None:
        return False
    return bool(obligation_related_transaction_ids([transaction_id], class_id=class_id))


def obligation_related_transaction_ids(transaction_ids, *, class_id: str) -> frozenset[int]:
    """``is_obligation_related_transaction`` for many transactions in one query."""
    if not class_id:
        raise ValueError("class_id is required to read obligation provenance")
    ids = [tid for tid in transaction_ids if tid is not None]
    if not ids:
        return frozenset()
    return frozenset(
        row[0]
        for row in db.session.query(ObligationAssessment.ledger_transaction_id)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.ledger_transaction_id.in_(ids),
            ObligationAssessment.obligation_type.notin_(NON_OBLIGATION_ASSESSMENT_TYPES),
        )
        .distinct()
        .all()
    )


def get_payment_events_for_assessment(
    assessment_id: int,
    class_id: str,
) -> list[ObligationAssessment]:
    """
    Retrieve all PAYMENT events for an assessment.

    Per DOM-OBL-001 §VII.1: multiple PAYMENT rows may exist per assessment.
    Returns in creation order.
    """
    assessment = db.session.get(ObligationAssessment, assessment_id)
    if not assessment:
        return []

    return (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.correlation_id == assessment.correlation_id,
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.event_type == 'PAYMENT',
        )
        .order_by(ObligationAssessment.timestamp.asc())
        .all()
    )




def get_rent_payment_history(
    seat_id: int,
    class_id: str,
    limit: int = 24,
) -> list[ObligationAssessment]:
    """
    Retrieve rent-related assessment events (ASSESSMENT, PAYMENT, WAIVED)
    for a seat in reverse chronological order.

    Used for displaying payment history in student rent view.
    Limits to most recent N events.
    """
    return (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.seat_id == seat_id,
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.obligation_type == 'RENT',
        )
        .order_by(ObligationAssessment.timestamp.desc())
        .limit(limit)
        .all()
    )


def get_rent_waivers_for_seat(
    seat_id: int,
    class_id: str,
) -> list[ObligationAssessment]:
    """Retrieve all active rent waivers for a seat in a class."""
    return (
        db.session.query(ObligationAssessment)
        .filter(
            ObligationAssessment.seat_id == seat_id,
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.obligation_type == 'RENT',
            ObligationAssessment.event_type == 'WAIVED',
        )
        .order_by(ObligationAssessment.timestamp.desc())
        .all()
    )


def get_rent_waiver_history_for_class(
    class_id: str,
    limit: int = 100,
) -> list[dict]:
    """Read-only audit list of rent waiver events for a class.

    Per DOM-OBL-001 §V.6 a waiver is an immutable satisfaction of one
    specific assessment. This helper returns that history in reverse
    chronological order (most recent waiver first) so the teacher-facing
    UI can present it as an audit log, not as active state.

    Each row:

        {
            'id': int,                      # WAIVED event id
            'correlation_id': str,          # links back to assessment
            'seat_id': int,
            'waived_at': datetime,          # WAIVED event timestamp
            'due_at': datetime | None,      # from linked bill_cycle
                                            # (assessment_at); None for
                                            # immediate charges
            'notes': str | None,            # teacher-entered reason
                                            # (DOM-OBL-001 §VII.1 notes)
        }

    Downstream renderers may resolve seat_id → student_name and
    correlation_id → assessed_amount via their own view models; those
    are presentation concerns and not persisted on the WAIVED event
    per §VII.1 ("no amount is persisted here").
    """
    from app.models import ObligationAssessment, BillCycle

    q = (
        db.session.query(ObligationAssessment, BillCycle)
        .outerjoin(BillCycle, ObligationAssessment.bill_cycle_id == BillCycle.id)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.obligation_type == 'RENT',
            ObligationAssessment.event_type == 'WAIVED',
        )
        .order_by(ObligationAssessment.timestamp.desc())
        .limit(limit)
    )
    return [
        {
            'id': waiver.id,
            'correlation_id': waiver.correlation_id,
            'seat_id': waiver.seat_id,
            'waived_at': waiver.timestamp,
            'due_at': cycle.cycle_boundary_at if cycle else None,
            'coverage_start_time': cycle.cycle_boundary_at if cycle else None,
            'coverage_end_time': cycle.next_assessment_at if cycle else None,
            'notes': waiver.notes,
        }
        for waiver, cycle in q.all()
    ]


def get_cycle_rent_amount(
    class_id: str,
    coverage_month: int,
    coverage_year: int,
) -> float | None:
    """
    STUB: Get rent amount for a cycle.

    This function DOES NOT BELONG in Obligations domain (violates DOM-OBL-001).
    Rent amount is Class Configuration authority, not Obligations authority.

    An assessment resolves its amount from the ``rent_settings`` row named by the
    ``policy_uuid`` it froze (DOM-OBL-001), not from obligation tables.

    TODO: Remove this function. Rent amount is determined upstream by the rent
    policy's ``policy_uuid`` passed to FEAT-OBLI-001.
    """
    return None
