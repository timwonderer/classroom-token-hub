"""What Jobs rows and class settings say at an instant (DOM-JOB-001 §VI–§X).

Every function is a pure read of one class and leaves the decision to the rules
in this package, so a page and a command decide alike. Rows of another class are
simply absent from an answer. A read about a list takes the whole list.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace

from app.extensions import db
from app.models import JobContract, JobContractEvent, JobPosting, JobPostingRelease, Seat, Transaction
from app.services.class_configuration_query_service import (
    economic_engine_effective_at,
    economic_engine_timeline,
    get_banking_directive,
    get_class_feature,
)
from app.services.economic_engine import jobs_allowance, resolve_base
from app.services.jobs.acceptance import (
    EligibilityCounts,
    Gate,
    GateResult,
    acceptance_gates,
    cooldown_end,
    count_contracts_held,
    count_quota_used,
    count_spots_used,
    eligibility_counts,
    first_blocking_gate,
    is_eligible,
    sum_allowance_used_cents,
)
from app.services.jobs.contract_actions import lawful_actions
from app.services.jobs.contract_money import settlement_return_cents
from app.services.jobs.contract_state import TERMINAL_EVENT_STATES, ContractState, JobEvent, contract_state
from app.services.jobs.cycles import PostingCycle, posting_cycle
from app.services.ledger_resolution_service import build_intended_ledger_plan, resolve_intended_ledger_plan
from app.services.payroll.schedule import pay_period_containing
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver


# --- rows ----------------------------------------------------------------------

def _seat_contracts(class_id, seat_id) -> list[JobContract]:
    return JobContract.query.filter(JobContract.class_id == class_id, JobContract.seat_id == seat_id).all()


def _accepted_postings(class_id, contracts) -> dict[str, JobPosting]:
    """The exact version each contract accepted, by ``policy_uuid``."""
    rows = JobPosting.query.filter(
        JobPosting.class_id == class_id, JobPosting.policy_uuid.in_({c.policy_uuid for c in contracts}),
    )
    return {row.policy_uuid: row for row in rows}


def _events_by_contract(class_id, contracts) -> dict[int, list]:
    """What the state rules read, and never the text."""
    events = defaultdict(list)
    for row in db.session.query(
        JobContractEvent.contract_id, JobContractEvent.event_number,
        JobContractEvent.event_type, JobContractEvent.occurred_at,
    ).filter(
        JobContractEvent.class_id == class_id, JobContractEvent.contract_id.in_([c.id for c in contracts]),
    ):
        events[row.contract_id].append(row)
    return events


def _releases_by_family(class_id, contracts) -> dict[str, JobPostingRelease]:
    rows = JobPostingRelease.query.filter(
        JobPostingRelease.class_id == class_id,
        JobPostingRelease.posting_family_id.in_({c.posting_family_id for c in contracts}),
    )
    return {row.posting_family_id: row for row in rows}


def _claimed_seat_ids(class_id, seat_ids) -> set[int]:
    """``user_id`` is the test of a claim (DOM-IDEN-002 §VIII)."""
    return {seat_id for (seat_id,) in db.session.query(Seat.id).filter(
        Seat.class_id == class_id, Seat.id.in_(seat_ids), Seat.role == "student", Seat.user_id.isnot(None),
    )}


# --- postings and cycles -------------------------------------------------------

def governing_cycles(class_id, posting_family_ids, at) -> dict[str, PostingCycle]:
    """Each family's cycle at ``at``: its governing version, start and deadline (§VII.1).

    A family with no version recorded by then is absent.
    """
    versions = defaultdict(list)
    # availability_state can change, so a row already in the session is read again.
    for row in JobPosting.query.filter(
        JobPosting.class_id == class_id, JobPosting.posting_family_id.in_(posting_family_ids),
    ).populate_existing():
        versions[row.posting_family_id].append(row)
    cycles = {family_id: posting_cycle(rows, at) for family_id, rows in versions.items()}
    return {family_id: cycle for family_id, cycle in cycles.items() if cycle is not None}


def spots_used(class_id, cycles) -> dict[str, int]:
    """Spots used in each of the ``governing_cycles``, unclaimed Seats included (§VIII.2)."""
    contracts = db.session.query(JobContract.posting_family_id, JobContract.cycle_start).filter(
        JobContract.class_id == class_id, JobContract.posting_family_id.in_(list(cycles)),
        JobContract.cycle_start.in_({cycle.cycle_start for cycle in cycles.values()}),
    ).all()
    return {
        family_id: count_spots_used(contracts, family_id, cycle.cycle_start)
        for family_id, cycle in cycles.items()
    }


# --- contracts -----------------------------------------------------------------

def _states(class_id, contracts, events, at) -> dict[int, ContractState]:
    releases = _releases_by_family(class_id, contracts)
    return {c.id: contract_state(c, events[c.id], releases.get(c.posting_family_id), at) for c in contracts}


def contract_states(class_id, contract_ids, at) -> dict[int, ContractState]:
    contracts = JobContract.query.filter(JobContract.class_id == class_id, JobContract.id.in_(contract_ids)).all()
    return _states(class_id, contracts, _events_by_contract(class_id, contracts), at)


def allowed_actions(class_id, contract_ids, at, *, actor_role) -> dict[int, frozenset[JobEvent]]:
    """What ``actor_role`` may do on each contract (§VI.4); nothing while its Seat is unclaimed.

    It does not check that a student holds the contract.
    """
    contracts = JobContract.query.filter(JobContract.class_id == class_id, JobContract.id.in_(contract_ids)).all()
    postings = _accepted_postings(class_id, contracts)
    events = _events_by_contract(class_id, contracts)
    releases = _releases_by_family(class_id, contracts)
    claimed = _claimed_seat_ids(class_id, {c.seat_id for c in contracts})
    return {
        c.id: lawful_actions(
            c, postings[c.policy_uuid], events[c.id], releases.get(c.posting_family_id), at,
            actor_role=actor_role, seat_claimed=c.seat_id in claimed,
        )
        for c in contracts
    }


def contracts_due_return(class_id, at) -> list[int]:
    """Identifiers of the contracts settlement owes a deposit return (FEAT-JOB-001 §VIII)."""
    ended_by_teacher = db.session.query(JobContractEvent.id).filter(
        JobContractEvent.class_id == class_id, JobContractEvent.contract_id == JobContract.id,
        JobContractEvent.event_type.in_([event.value for event in TERMINAL_EVENT_STATES]),
    ).exists()
    returned = db.session.query(Transaction.id).filter(
        Transaction.class_id == class_id, Transaction.correlation_id == JobContract.correlation_id,
        Transaction.type == "job_deposit_return",
    ).exists()
    contracts = JobContract.query.join(Seat, Seat.id == JobContract.seat_id).filter(
        JobContract.class_id == class_id, Seat.class_id == class_id, Seat.user_id.isnot(None),
        ~ended_by_teacher, ~returned,
    ).order_by(JobContract.id).all()
    postings = _accepted_postings(class_id, contracts)
    events = _events_by_contract(class_id, contracts)
    releases = _releases_by_family(class_id, contracts)
    return [
        c.id for c in contracts
        if settlement_return_cents(
            c, postings[c.policy_uuid], events[c.id], releases.get(c.posting_family_id), at,
            seat_claimed=True, return_posted=False,
        )
    ]


# --- allowance -----------------------------------------------------------------

class AllowanceStatus(str, Enum):
    LIMITED = "LIMITED"
    NO_LIMIT = "NO_LIMIT"
    NOT_CHOSEN = "NOT_CHOSEN"
    NO_PERIOD = "NO_PERIOD"  # no payroll setting is in force
    NO_CWI = "NO_CWI"  # a percentage was chosen before the class had a CWI


@dataclass(frozen=True)
class AllowancePosition:
    status: AllowanceStatus
    period: tuple[datetime, datetime] | None
    used_cents: int
    limit_cents: int | None = None  # set only when LIMITED

    @property
    def left_cents(self) -> int | None:
        """None means no limit. Without a computable allowance nothing is left."""
        if self.status == AllowanceStatus.NO_LIMIT:
            return None
        return max(0, self.limit_cents - self.used_cents) if self.status == AllowanceStatus.LIMITED else 0


def allowance_position(class_id, seat_id, at) -> AllowancePosition:
    """The Seat's allowance in the period containing ``at`` (§VII.2–§VII.3; SPEC-ECON-003 §4.10.4)."""
    context = SimpleNamespace(class_id=class_id)
    period = pay_period_containing(class_id, at)
    used = 0
    if period is not None:
        contracts = _seat_contracts(class_id, seat_id)
        used = sum_allowance_used_cents(contracts, _accepted_postings(class_id, contracts), period)

    timeline = economic_engine_timeline(class_id)
    first_chosen_at = next((
        version.effective_at for version in timeline.versions
        if timeline.at(version.effective_at).jobs_allowance_mode is not None
    ), None)
    if first_chosen_at is None or canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
        primitive="later_than", candidate=first_chosen_at, reference=at,
    ).is_later:
        return AllowancePosition(AllowanceStatus.NOT_CHOSEN, period, used)
    if period is None:
        return AllowancePosition(AllowanceStatus.NO_PERIOD, None, used)

    start, end = period
    chosen_in_period = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
        primitive="later_than", candidate=first_chosen_at, reference=start,
    ).is_later
    binds_at = first_chosen_at if chosen_in_period else start
    engine = timeline.at(binds_at)
    if engine.jobs_allowance_mode is None:
        return AllowancePosition(AllowanceStatus.NOT_CHOSEN, period, used)
    if engine.jobs_allowance_mode == "NO_LIMIT":
        return AllowancePosition(AllowanceStatus.NO_LIMIT, period, used)
    base = resolve_base(class_id, as_of=binds_at)
    if not base.has_cwi:
        return AllowancePosition(AllowanceStatus.NO_CWI, period, used)

    first_day, last_day = (
        canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
            primitive="localize_timestamp", timestamp=boundary,
        ).evaluation_date
        for boundary in (start, end)
    )
    limit = jobs_allowance(
        cwi=base.cwi, allowance_percent=engine.jobs_allowance_rate, period_days=(last_day - first_day).days,
    )
    return AllowancePosition(AllowanceStatus.LIMITED, period, used, int(limit * 100))


# --- acceptance ----------------------------------------------------------------

@dataclass(frozen=True)
class AcceptanceCheck:
    cycle: PostingCycle
    gates: tuple[GateResult, ...]
    blocked_by: Gate | None


def acceptance_checks(
    class_id, seat_id, posting_family_ids, at, *, no_release_acknowledged,
) -> dict[str, AcceptanceCheck]:
    """Every gate of §VIII.1 for the Seat on each posting family, and the first that blocks.

    A family with no version recorded by ``at`` is absent.
    """
    cycles = governing_cycles(class_id, posting_family_ids, at)
    spots = spots_used(class_id, cycles)
    allowance = allowance_position(class_id, seat_id, at)
    contracts = _seat_contracts(class_id, seat_id)
    events = _events_by_contract(class_id, contracts)
    # Without a period the allowance gate already refuses, so there is nothing to count.
    counts = eligibility_counts(contracts, events, allowance.period, at) if allowance.period else EligibilityCounts(0, 0)
    engine = economic_engine_effective_at(class_id, at)
    shared = dict(
        jobs_enabled=get_class_feature(class_id, "jobs", at) is not None,
        allowance_chosen=allowance.status != AllowanceStatus.NOT_CHOSEN,
        seat_claimed=bool(_claimed_seat_ids(class_id, [seat_id])),
        contracts_held=count_contracts_held(_states(class_id, contracts, events, at).values()),
        contract_limit=engine.jobs_contract_limit if engine else None,
        allowance_left_cents=allowance.left_cents,
        no_release_acknowledged=no_release_acknowledged,
    )
    # The Ledger resolution reads balances on each call, so ask once per amount.
    affordable = {
        cents: _deposit_affordable(class_id, seat_id, cents, at)
        for cents in {cycle.posting.deposit_cents for cycle in cycles.values()}
    }
    checks = {}
    for family_id, cycle in cycles.items():
        gates = acceptance_gates(
            cycle, at, **shared,
            spots_used=spots[family_id],
            accepted_this_cycle=any(
                c.posting_family_id == family_id and c.cycle_start == cycle.cycle_start for c in contracts
            ),
            quota_used=count_quota_used(contracts, family_id, allowance.period) if allowance.period else 0,
            cooldown_ends_at=cooldown_end(contracts, cycle.posting),
            eligible=is_eligible(cycle.posting, counts),
            deposit_affordable=affordable[cycle.posting.deposit_cents],
        )
        checks[family_id] = AcceptanceCheck(cycle, gates, first_blocking_gate(gates))
    return checks


def _deposit_affordable(class_id, seat_id, deposit_cents, at) -> bool:
    """§X.2: the Ledger's own funding rule must leave checking at zero or above."""
    if not deposit_cents:
        return True
    return resolve_intended_ledger_plan(
        plan=build_intended_ledger_plan(
            seat_id=seat_id, class_id=class_id, debit_amount=Decimal(deposit_cents) / 100,
            description="Job deposit", transaction_type="job_deposit",
            actor_seat_id=seat_id, target_seat_id=seat_id, mechanism="self",
        ),
        banking_directive=get_banking_directive(class_id, at),
    ).checking_after >= 0
