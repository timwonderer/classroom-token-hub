"""Contract state at an instant (DOM-JOB-001 §VI.2–§VI.3).

Pure: rows come in as arguments, nothing is stored and the clock is not read. ``events`` are the
contract's ``job_contract_events``, in any order; ``release`` is its posting
family's ``job_posting_releases`` row, or None.
"""

from __future__ import annotations

from enum import Enum

from app.services.jobs.scope import require_contract_rows
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver


class JobEvent(str, Enum):
    SUBMITTED = "SUBMITTED"
    RETURNED = "RETURNED"
    ACCEPTED = "ACCEPTED"
    REJECTED = "REJECTED"
    RELEASE_REQUESTED = "RELEASE_REQUESTED"
    RELEASE_WITHDRAWN = "RELEASE_WITHDRAWN"
    RELEASE_ADJUDICATED = "RELEASE_ADJUDICATED"
    TEACHER_RELEASED = "TEACHER_RELEASED"
    DEPOSIT_REFUNDED = "DEPOSIT_REFUNDED"


class ContractState(str, Enum):
    ACTIVE = "ACTIVE"
    SUBMITTED = "SUBMITTED"
    REVISION_REQUIRED = "REVISION_REQUIRED"
    RELEASE_REQUESTED = "RELEASE_REQUESTED"
    COMPLETED = "COMPLETED"
    REJECTED = "REJECTED"
    RELEASED = "RELEASED"
    LAPSED = "LAPSED"
    DEFAULTED = "DEFAULTED"


TERMINAL_EVENT_STATES = {
    JobEvent.ACCEPTED: ContractState.COMPLETED,
    JobEvent.REJECTED: ContractState.REJECTED,
    JobEvent.RELEASE_ADJUDICATED: ContractState.RELEASED,
    JobEvent.TEACHER_RELEASED: ContractState.RELEASED,
}


def event_types_recorded_by(context, events, at) -> list:
    """The types of the events recorded at or before ``at``, in order."""
    return [
        event.event_type
        for event in sorted(events, key=lambda event: event.event_number)
        if not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="later_than", candidate=event.occurred_at, reference=at,
        ).is_later
    ]


def contract_state(context, contract, events, release, at) -> ContractState:
    """The first rule of DOM-JOB-001 §VI.3 that matches at instant ``at``."""
    require_contract_rows(context, contract, events, release)
    recorded = event_types_recorded_by(context, events, at)
    for event_type in recorded:
        if event_type in TERMINAL_EVENT_STATES:
            return TERMINAL_EVENT_STATES[event_type]

    if release is not None and _family_release_applies(context, contract, events, release, at):
        return ContractState.RELEASED

    before_deadline = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="earlier_than", candidate=at, reference=contract.deadline_at,
    ).is_earlier

    work = [e for e in recorded if e in (JobEvent.SUBMITTED, JobEvent.RETURNED)]
    if work:
        if work[-1] == JobEvent.SUBMITTED:
            return ContractState.SUBMITTED
        return ContractState.REVISION_REQUIRED if before_deadline else ContractState.LAPSED

    requests = [e for e in recorded if e in (JobEvent.RELEASE_REQUESTED, JobEvent.RELEASE_WITHDRAWN)]
    if requests and requests[-1] == JobEvent.RELEASE_REQUESTED:
        return ContractState.RELEASE_REQUESTED if before_deadline else ContractState.RELEASED

    return ContractState.ACTIVE if before_deadline else ContractState.DEFAULTED


def _family_release_applies(context, contract, events, release, at) -> bool:
    if canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="later_than", candidate=release.released_at, reference=at,
    ).is_later:
        return False
    # At or past its deadline the contract is no longer ACTIVE or RELEASE_REQUESTED,
    # so this also holds "released_at is before the deadline".
    return contract_state(context, contract, events, None, release.released_at) in (
        ContractState.ACTIVE, ContractState.RELEASE_REQUESTED,
    )
