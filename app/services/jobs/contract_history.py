"""The only reads of the text recorded on a contract (DOM-JOB-001 §X.4, §XI).

The student read and the full read are separate on purpose: no argument turns one
into the other. The full read returns text from before the claim and checks no
authority, so only ``app/feats/job_contract_reads.py``, which proves the teacher
owns the class, may call it.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from app.extensions import db
from app.models import JobContract, JobContractEvent, Seat
from app.services.jobs.contract_state import JobEvent
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver


@dataclass(frozen=True)
class StudentHistoryEvent:
    event_number: int
    event_type: JobEvent
    occurred_at: datetime
    amount_cents: int | None
    text: str | None = field(repr=False)
    text_withheld: bool


@dataclass(frozen=True)
class TeacherHistoryEvent:
    event_number: int
    event_type: JobEvent
    occurred_at: datetime
    amount_cents: int | None
    text: str | None = field(repr=False)
    text_before_claim: bool


def student_contract_history(context, at) -> dict[int, tuple[StudentHistoryEvent, ...]]:
    """Events by ``at`` of every contract held by the Seat the context's user now claims, by contract id.

    A contract that is not the Seat's is absent. Text from before the current
    claim is withheld, whoever held the Seat then.
    """
    history = defaultdict(tuple)
    mine = db.and_(JobContract.seat_id == context.seat_id, Seat.user_id == context.user_id)
    for contract_id, claimed_at, event in _rows(context.class_id, at, mine):
        history[contract_id] += () if event is None else (_student_event(context, event, claimed_at, at),)
    return dict(history)


def full_contract_history(context, contract_id, at) -> tuple[TeacherHistoryEvent, ...] | None:
    """Events by ``at`` of one contract, or None unless a claimed Seat of this class holds it."""
    rows = _rows(context.class_id, at, JobContract.id == contract_id)
    if not rows:
        return None
    return tuple(
        TeacherHistoryEvent(
            event.event_number, JobEvent(event.event_type), event.occurred_at, event.amount_cents, event.body,
            text_before_claim=event.body is not None and _before_claim(context, event, claimed_at, at),
        )
        for _, claimed_at, event in rows if event is not None
    )


def _rows(class_id, at, which_contracts) -> list:
    """``(contract id, claimed_at, event or None)`` on claimed Seats, in order.

    One statement, so the claim and the text it governs are read together.
    """
    return db.session.query(JobContract.id, Seat.claimed_at, JobContractEvent).join(
        Seat, db.and_(Seat.id == JobContract.seat_id, Seat.class_id == class_id, Seat.user_id.isnot(None)),
    ).outerjoin(
        JobContractEvent, db.and_(
            JobContractEvent.contract_id == JobContract.id, JobContractEvent.class_id == class_id,
            JobContractEvent.occurred_at <= at,
        ),
    ).filter(
        JobContract.class_id == class_id, JobContract.accepted_at <= at, which_contracts,
    ).order_by(JobContract.id, JobContractEvent.event_number).all()


def _student_event(context, event, claimed_at, at) -> StudentHistoryEvent:
    withheld = event.body is not None and _before_claim(context, event, claimed_at, at)
    return StudentHistoryEvent(
        event.event_number, JobEvent(event.event_type), event.occurred_at, event.amount_cents,
        text=None if withheld else event.body, text_withheld=withheld,
    )


def _before_claim(context, event, claimed_at, at) -> bool:
    # A claim without a recorded instant proves nothing, so it counts as later than the text.
    return claimed_at is None or canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="earlier_than", candidate=event.occurred_at, reference=claimed_at,
    ).is_earlier
