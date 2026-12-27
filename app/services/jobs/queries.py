"""Jobs rows of one class, and what they alone say at an instant (DOM-JOB-001 §VI, §VIII.2).

Every function is a pure read. Rows of another class are absent from an answer,
and a read about a list takes the whole list. Whatever also needs a posting's
terms, a claim, a class setting or the Ledger is composed in
``app.feats.job_contract_reads``.
"""

from __future__ import annotations

from collections import defaultdict

from app.extensions import db
from app.models import JobContract, JobContractEvent, JobPostingRelease
from app.services.jobs.acceptance import count_spots_used
from app.services.jobs.contract_state import TERMINAL_EVENT_STATES, ContractState, contract_state


def contracts_by_ids(class_id, contract_ids, at) -> list[JobContract]:
    """Those of the contracts accepted by ``at``."""
    return JobContract.query.filter(
        JobContract.class_id == class_id, JobContract.id.in_(contract_ids), JobContract.accepted_at <= at).all()


def seat_contracts(class_id, seat_id, at) -> list[JobContract]:
    """What the Seat had accepted by ``at``."""
    return JobContract.query.filter(
        JobContract.class_id == class_id, JobContract.seat_id == seat_id, JobContract.accepted_at <= at).all()


def contracts_without_a_decision(class_id) -> list[JobContract]:
    """Contracts no teacher's command has ended, in order."""
    decided = db.session.query(JobContractEvent.id).filter(
        JobContractEvent.class_id == class_id, JobContractEvent.contract_id == JobContract.id,
        JobContractEvent.event_type.in_([event.value for event in TERMINAL_EVENT_STATES]),
    ).exists()
    return JobContract.query.filter(JobContract.class_id == class_id, ~decided).order_by(JobContract.id).all()


def events_by_contract(class_id, contracts) -> dict[int, list]:
    """What the state rules read, and never the text."""
    events = defaultdict(list)
    for row in db.session.query(
        JobContractEvent.class_id, JobContractEvent.contract_id, JobContractEvent.event_number,
        JobContractEvent.event_type, JobContractEvent.occurred_at,
    ).filter(
        JobContractEvent.class_id == class_id, JobContractEvent.contract_id.in_([c.id for c in contracts]),
    ):
        events[row.contract_id].append(row)
    return events


def releases_by_family(class_id, contracts) -> dict[str, JobPostingRelease]:
    rows = JobPostingRelease.query.filter(
        JobPostingRelease.class_id == class_id,
        JobPostingRelease.posting_family_id.in_({c.posting_family_id for c in contracts}),
    )
    return {row.posting_family_id: row for row in rows}


def contract_states(context, contracts, events, at) -> dict[int, ContractState]:
    """Each contract's state at ``at``, by id; ``events`` is ``events_by_contract``'s answer."""
    releases = releases_by_family(context.class_id, contracts)
    return {
        c.id: contract_state(context, c, events[c.id], releases.get(c.posting_family_id), at) for c in contracts
    }


def spots_used(context, cycles, at) -> dict[str, int]:
    """Spots used by ``at`` in each posting family's cycle, unclaimed Seats included (§VIII.2)."""
    contracts = db.session.query(
        JobContract.class_id, JobContract.posting_family_id, JobContract.cycle_start,
    ).filter(
        JobContract.class_id == context.class_id, JobContract.posting_family_id.in_(list(cycles)),
        JobContract.cycle_start.in_({cycle.cycle_start for cycle in cycles.values()}), JobContract.accepted_at <= at,
    ).all()
    return {
        family_id: count_spots_used(context, contracts, family_id, cycle.cycle_start)
        for family_id, cycle in cycles.items()
    }
