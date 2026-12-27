"""Acceptance limits and the rules Jobs answers (DOM-JOB-001 §VIII.1–§VIII.2).

Except for spots, every ``contracts`` argument holds only contracts of the
context's own Seat; a row of another Seat or class is refused. A ``period`` is
the ``(start, end)`` of an allowance period. No outcome gives back what an
acceptance used, so only the rules that name an outcome read events.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from app.services.jobs.contract_state import ContractState, JobEvent, contract_state
from app.services.jobs.cycles import CYCLE_PERIODS, release_cutoff_at
from app.services.jobs.scope import require_class, require_contract_rows, require_own_contracts
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver


def count_spots_used(context, contracts, posting_family_id, cycle_start) -> int:
    require_class(context, *contracts)
    return sum(
        c.posting_family_id == posting_family_id and c.cycle_start == cycle_start for c in contracts
    )


def count_contracts_held(context, contracts, state_by_contract_id) -> int:
    require_own_contracts(context, contracts)
    return sum(
        state_by_contract_id[c.id] in (ContractState.ACTIVE, ContractState.REVISION_REQUIRED) for c in contracts
    )


def _accepted_by(context, contract, at) -> bool:
    return not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="later_than", candidate=contract.accepted_at, reference=at,
    ).is_later


def accepted_in_period(context, contracts, period, at) -> list:
    """Contracts accepted in ``period``, as recorded by ``at``."""
    require_own_contracts(context, contracts)
    start, end = period
    return [
        contract for contract in contracts
        if canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="between_boundaries", candidate=contract.accepted_at,
            start_boundary=start, end_boundary=end,
        ).is_between and _accepted_by(context, contract, at)
    ]


def sum_allowance_used_cents(context, contracts, postings_by_uuid, period, at) -> int:
    """Advertised payouts of the versions accepted (INV-JOB-006), whatever each contract finally paid."""
    used = 0
    for contract in accepted_in_period(context, contracts, period, at):
        posting = postings_by_uuid[contract.policy_uuid]
        require_contract_rows(context, contract, posting=posting)
        used += posting.payout_cents
    return used


def count_quota_used(context, contracts, posting_family_id, period, at) -> int:
    return sum(c.posting_family_id == posting_family_id for c in accepted_in_period(context, contracts, period, at))


def cooldown_end(context, contracts, posting, at) -> datetime | None:
    """When the Seat's cooldown on this posting ends, or None if it has none.

    ``posting`` is the governing version. Its full cooldown cycles follow the
    cycle of the Seat's latest acceptance by ``at``.
    """
    require_own_contracts(context, contracts)
    require_class(context, posting)
    if not posting.cooldown_cycles:
        return None
    starts = [
        c.cycle_start for c in contracts
        if c.posting_family_id == posting.posting_family_id and _accepted_by(context, c, at)
    ]
    if not starts:
        return None
    cycles = posting.cooldown_cycles + 1
    period = CYCLE_PERIODS[posting.job_type]
    if period == "month":
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
            primitive="anchored_recurrence_boundary",
            anchor_date=max(starts), cadence="month", index=cycles, overflow="clamp",
        ).boundary_start_utc
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="shift_calendar_days",
        date=max(starts), days=cycles * (7 if period == "week" else 1),
    ).boundary_start_utc


@dataclass(frozen=True)
class EligibilityCounts:
    rejected: int
    qualifying_releases: int


def eligibility_counts(context, contracts, events_by_contract_id, period, at) -> EligibilityCounts:
    """Over every posting the Seat accepted in ``period``, as decided by ``at``."""
    rejected = qualifying = 0
    for contract in accepted_in_period(context, contracts, period, at):
        events = events_by_contract_id.get(contract.id, ())
        # A family release changes neither count, so the release decision is not needed.
        state = contract_state(context, contract, events, None, at)
        rejected += state == ContractState.REJECTED
        qualifying += state == ContractState.RELEASED and any(
            event.event_type == JobEvent.RELEASE_ADJUDICATED for event in events
        )
    return EligibilityCounts(rejected, qualifying)


def is_eligible(posting, counts) -> bool:
    return (posting.rejection_limit is None or counts.rejected < posting.rejection_limit) and (
        posting.release_limit is None or counts.qualifying_releases < posting.release_limit
    )


class AcceptanceRule(str, Enum):
    """The gates of DOM-JOB-001 §VIII.1 that Jobs answers, in that order."""
    DEADLINE_OPEN = "DEADLINE_OPEN"
    SPOT_LEFT = "SPOT_LEFT"
    NOT_ACCEPTED_THIS_CYCLE = "NOT_ACCEPTED_THIS_CYCLE"
    BELOW_CONTRACT_LIMIT = "BELOW_CONTRACT_LIMIT"
    WITHIN_ALLOWANCE = "WITHIN_ALLOWANCE"
    WITHIN_QUOTA = "WITHIN_QUOTA"
    COOLDOWN_PASSED = "COOLDOWN_PASSED"
    ELIGIBLE = "ELIGIBLE"
    CLOSED_RELEASE_ACKNOWLEDGED = "CLOSED_RELEASE_ACKNOWLEDGED"


def acceptance_rules(
    context,
    cycle,
    at,
    *,
    spots_used,
    accepted_this_cycle,
    contracts_held,
    contract_limit,
    allowance_left_cents,
    quota_used,
    cooldown_ends_at,
    eligible,
    no_release_acknowledged,
) -> dict[AcceptanceRule, bool]:
    """Whether each Jobs rule holds for the posting governing ``cycle``.

    Not a decision to accept. The FEAT adds what other domains answer (Jobs enabled
    and an allowance chosen, Seat claimed, posting available, deposit affordable)
    and decides. ``contract_limit`` and ``allowance_left_cents`` None mean no limit.
    """
    posting = cycle.posting
    before_deadline = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="earlier_than", candidate=at, reference=cycle.deadline_at,
    ).is_earlier
    cooling_down = cooldown_ends_at is not None and canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="earlier_than", candidate=at, reference=cooldown_ends_at,
    ).is_earlier
    cutoff = release_cutoff_at(context, posting, cycle.deadline_at, at)
    release_closed = cutoff is not None and not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="earlier_than", candidate=at, reference=cutoff,
    ).is_earlier
    return {
        AcceptanceRule.DEADLINE_OPEN: before_deadline,
        AcceptanceRule.SPOT_LEFT: spots_used < posting.spots,
        AcceptanceRule.NOT_ACCEPTED_THIS_CYCLE: not accepted_this_cycle,
        AcceptanceRule.BELOW_CONTRACT_LIMIT: contract_limit is None or contracts_held < contract_limit,
        AcceptanceRule.WITHIN_ALLOWANCE:
            allowance_left_cents is None or posting.payout_cents <= allowance_left_cents,
        AcceptanceRule.WITHIN_QUOTA: posting.acceptance_quota is None or quota_used < posting.acceptance_quota,
        AcceptanceRule.COOLDOWN_PASSED: not cooling_down,
        AcceptanceRule.ELIGIBLE: eligible,
        AcceptanceRule.CLOSED_RELEASE_ACKNOWLEDGED: no_release_acknowledged or not release_closed,
    }
