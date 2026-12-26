"""Which actions a contract allows (DOM-JOB-001 §VI.4, §VI.5, §X.4).

An action is named by the event it records.
"""

from __future__ import annotations

from app.services.jobs.contract_state import ContractState, JobEvent, contract_state, event_types_recorded_by
from app.services.jobs.cycles import release_cutoff_at
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver

_ACTIONS = {
    "student": {
        ContractState.ACTIVE: {JobEvent.SUBMITTED, JobEvent.RELEASE_REQUESTED},
        ContractState.REVISION_REQUIRED: {JobEvent.SUBMITTED},
        ContractState.RELEASE_REQUESTED: {JobEvent.RELEASE_WITHDRAWN},
    },
    "teacher": {
        ContractState.ACTIVE: {JobEvent.TEACHER_RELEASED},
        ContractState.RELEASE_REQUESTED: {JobEvent.RELEASE_ADJUDICATED, JobEvent.TEACHER_RELEASED},
        ContractState.SUBMITTED: {
            JobEvent.ACCEPTED, JobEvent.REJECTED, JobEvent.RETURNED, JobEvent.TEACHER_RELEASED,
        },
        ContractState.REVISION_REQUIRED: {JobEvent.TEACHER_RELEASED},
        ContractState.DEFAULTED: {JobEvent.DEPOSIT_REFUNDED},
        ContractState.REJECTED: {JobEvent.DEPOSIT_REFUNDED},
    },
}


def lawful_actions(contract, posting, events, release, at, *, actor_role, seat_claimed) -> frozenset[JobEvent]:
    """The actions ``actor_role`` may take at ``at``; ``posting`` is the accepted version."""
    if not seat_claimed:
        return frozenset()
    state = contract_state(contract, events, release, at)
    actions = set(_ACTIONS.get(actor_role, {}).get(state, ()))

    if JobEvent.RELEASE_REQUESTED in actions:
        cutoff = release_cutoff_at(posting, contract.deadline_at)
        if cutoff is None or not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=contract,
            primitive="earlier_than", candidate=at, reference=cutoff,
        ).is_earlier:
            actions.discard(JobEvent.RELEASE_REQUESTED)

    if JobEvent.RETURNED in actions and not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=contract,
        primitive="earlier_than", candidate=at, reference=contract.deadline_at,
    ).is_earlier:
        actions.discard(JobEvent.RETURNED)

    # Nothing to refund when no deposit was paid or it already went back.
    if not posting.deposit_cents or JobEvent.DEPOSIT_REFUNDED in event_types_recorded_by(contract, events, at):
        actions.discard(JobEvent.DEPOSIT_REFUNDED)

    return frozenset(actions)


def text_required(action, state, posting, amount_cents=None) -> bool:
    """Whether ``action`` from ``state`` needs submission text or an explanation (§VI.2)."""
    if action == JobEvent.ACCEPTED:
        return amount_cents < posting.payout_cents
    if action == JobEvent.RELEASE_ADJUDICATED:
        return amount_cents < posting.deposit_cents
    if action == JobEvent.TEACHER_RELEASED:
        return state in (ContractState.SUBMITTED, ContractState.REVISION_REQUIRED)
    return action in (JobEvent.SUBMITTED, JobEvent.RETURNED, JobEvent.REJECTED)
