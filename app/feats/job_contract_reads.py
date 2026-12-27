"""What a student or teacher may do with job postings and contracts (FEAT-JOB-001 §VII–§VIII).

Pure reads that compose what each domain answers: Jobs its rules and rows,
Policies the posting versions, Class Configuration the settings, Identity the
claim, the Economic Engine the allowance and the Ledger the funding
(INV-ARC-021 §V.2, §V.6). A page and a command use the same answer; a command
asks again under its locks. ``context`` is the canonical context, and a student's
answers are about the context's own Seat only.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from enum import Enum

from app.extensions import db
from app.models import Seat, Transaction
from app.services.class_configuration_query_service import (
    economic_engine_effective_at,
    economic_engine_timeline,
    get_banking_directive,
    get_class_feature,
    verify_teacher_owns_class,
)
from app.services.context_resolver import ContextForbidden
from app.services.economic_engine import jobs_allowance, resolve_base
from app.services.job_posting_queries import posting_versions, postings_by_uuid
from app.services.jobs.acceptance import (
    AcceptanceRule,
    EligibilityCounts,
    acceptance_rules,
    cooldown_end,
    count_contracts_held,
    count_quota_used,
    eligibility_counts,
    is_eligible,
    sum_allowance_used_cents,
)
from app.services.jobs.contract_actions import STUDENT_ACTIONS, TEACHER_ACTIONS, open_transitions
from app.services.jobs.contract_history import TeacherHistoryEvent, full_contract_history
from app.services.jobs.contract_money import settlement_return_cents
from app.services.jobs.contract_state import JobEvent
from app.services.jobs.cycles import PostingCycle, posting_cycle
from app.services.jobs.queries import (
    contract_states,
    contracts_by_ids,
    contracts_without_a_decision,
    events_by_contract,
    releases_by_family,
    seat_contracts,
    spots_used,
)
from app.services.ledger_resolution_service import build_intended_ledger_plan, resolve_alternative_ledger_plans
from app.services.payroll.schedule import pay_period_containing
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, canonical_temporal_resolver


def _accepted_postings(class_id, contracts):
    """The exact version each contract accepted, by ``policy_uuid``."""
    return postings_by_uuid(class_id, {c.policy_uuid for c in contracts})


def _claimed_seat_ids(class_id, seat_ids) -> set[int]:
    """``user_id`` is the test of a claim (DOM-IDEN-002 §VIII)."""
    return {seat_id for (seat_id,) in db.session.query(Seat.id).filter(
        Seat.class_id == class_id, Seat.id.in_(seat_ids), Seat.role == "student", Seat.user_id.isnot(None),
    )}


def _holds_seat(context) -> bool:
    """Whether the context's student is the Seat's current claimant, not only a past one."""
    return context.actor_role == "student" and context.user_id is not None and db.session.query(
        db.session.query(Seat.id).filter(
            Seat.class_id == context.class_id, Seat.id == context.seat_id,
            Seat.role == "student", Seat.user_id == context.user_id,
        ).exists()
    ).scalar()


def _require_seat_holder(context) -> None:
    """§XI.4: a Seat's money and state are for whoever holds it now. Call before reading either."""
    if not _holds_seat(context):
        raise ContextForbidden("Only the student who holds this Seat may do this.")


def _require_class_teacher(context) -> None:
    if context.actor_role != "teacher" or not verify_teacher_owns_class(context.class_id, context.user_id):
        raise ContextForbidden("Only the teacher of this class may do this.")


def governing_cycles(context, posting_family_ids, at) -> dict[str, PostingCycle]:
    """Each family's cycle at ``at``: its governing version, start and deadline (DOM-JOB-001 §VII.1).

    A family with no version recorded by then is absent.
    """
    cycles = {
        family_id: posting_cycle(context, rows, at)
        for family_id, rows in posting_versions(context.class_id, posting_family_ids).items()
    }
    return {family_id: cycle for family_id, cycle in cycles.items() if cycle is not None}


# --- contract actions ----------------------------------------------------------

def allowed_actions(context, contract_ids, at) -> dict[int, frozenset[JobEvent]]:
    """What the context's actor may do on each contract (DOM-JOB-001 §VI.4, §X.4).

    A student sees only contracts their own Seat holds, a teacher those of a class
    they own. Any other contract is absent, and so is one whose Seat is unclaimed.
    """
    class_id = context.class_id
    contracts = contracts_by_ids(class_id, contract_ids, at)
    if context.actor_role == "student":
        mine, claimed = STUDENT_ACTIONS, {context.seat_id} if _holds_seat(context) else set()
    else:
        _require_class_teacher(context)
        mine, claimed = TEACHER_ACTIONS, _claimed_seat_ids(class_id, {c.seat_id for c in contracts})
    contracts = [c for c in contracts if c.seat_id in claimed]
    postings = _accepted_postings(class_id, contracts)
    events = events_by_contract(class_id, contracts)
    releases = releases_by_family(class_id, contracts)
    return {
        c.id: mine & open_transitions(
            context, c, postings[c.policy_uuid], events[c.id], releases.get(c.posting_family_id), at,
        )
        for c in contracts
    }


def teacher_contract_history(context, contract_id, at) -> tuple[TeacherHistoryEvent, ...] | None:
    """One contract's events with all their text, for the teacher who owns its class (§XI.6).

    None unless a claimed Seat of the class holds the contract (§X.4).
    """
    _require_class_teacher(context)
    return full_contract_history(context, contract_id, at)


def contracts_due_return(context, at) -> list[int]:
    """Identifiers of the contracts settlement owes a deposit return (FEAT-JOB-001 §VIII).

    A scheduled run has no actor, so ``context`` needs only the class.
    """
    class_id = context.class_id
    contracts = contracts_without_a_decision(class_id)
    claimed = _claimed_seat_ids(class_id, {c.seat_id for c in contracts})
    returned = {correlation_id for (correlation_id,) in db.session.query(Transaction.correlation_id).filter(
        Transaction.class_id == class_id, Transaction.type == "job_deposit_return",
    )}
    contracts = [c for c in contracts if c.seat_id in claimed and c.correlation_id not in returned]
    postings = _accepted_postings(class_id, contracts)
    events = events_by_contract(class_id, contracts)
    releases = releases_by_family(class_id, contracts)
    return [
        c.id for c in contracts
        if settlement_return_cents(
            context, c, postings[c.policy_uuid], events[c.id], releases.get(c.posting_family_id), at)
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


def allowance_position(context, at) -> AllowancePosition:
    """The context Seat's allowance in the period containing ``at`` (§VII.2–§VII.3; SPEC-ECON-003 §4.10.4)."""
    _require_seat_holder(context)
    class_id = context.class_id
    period = pay_period_containing(class_id, at)
    used = 0
    if period is not None:
        contracts = seat_contracts(class_id, context.seat_id, at)
        used = sum_allowance_used_cents(context, contracts, _accepted_postings(class_id, contracts), period, at)

    timeline = economic_engine_timeline(class_id)
    first_chosen_at = next((
        version.effective_at for version in timeline.versions
        if timeline.at(version.effective_at).jobs_allowance_mode is not None
    ), None)
    if first_chosen_at is None or canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="later_than", candidate=first_chosen_at, reference=at,
    ).is_later:
        return AllowancePosition(AllowanceStatus.NOT_CHOSEN, period, used)
    if period is None:
        return AllowancePosition(AllowanceStatus.NO_PERIOD, None, used)

    start, end = period
    chosen_in_period = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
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

    period_days = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, reference_time_utc=at,
        primitive="calendar_days_between", start=start, end=end,
    ).calendar_days
    limit = jobs_allowance(cwi=base.cwi, allowance_percent=engine.jobs_allowance_rate, period_days=period_days)
    return AllowancePosition(AllowanceStatus.LIMITED, period, used, int(limit * 100))


# --- acceptance ----------------------------------------------------------------

class Gate(str, Enum):
    """In the order of DOM-JOB-001 §VIII.1, whose second gate, a claimed Seat, is needed to ask at all."""
    JOBS_READY = "JOBS_READY"
    POSTING_OPEN = "POSTING_OPEN"
    SPOT_LEFT = "SPOT_LEFT"
    NOT_ACCEPTED_THIS_CYCLE = "NOT_ACCEPTED_THIS_CYCLE"
    BELOW_CONTRACT_LIMIT = "BELOW_CONTRACT_LIMIT"
    WITHIN_ALLOWANCE = "WITHIN_ALLOWANCE"
    WITHIN_QUOTA = "WITHIN_QUOTA"
    COOLDOWN_PASSED = "COOLDOWN_PASSED"
    ELIGIBLE = "ELIGIBLE"
    CLOSED_RELEASE_ACKNOWLEDGED = "CLOSED_RELEASE_ACKNOWLEDGED"
    DEPOSIT_AFFORDABLE = "DEPOSIT_AFFORDABLE"


@dataclass(frozen=True)
class AcceptanceCheck:
    cycle: PostingCycle
    gates: dict[Gate, bool]

    @property
    def blocked_by(self) -> Gate | None:
        return next((gate for gate in Gate if not self.gates[gate]), None)


def acceptance_checks(context, posting_family_ids, at, *, no_release_acknowledged) -> dict[str, AcceptanceCheck]:
    """Every gate of DOM-JOB-001 §VIII.1 for the context's Seat on each posting family.

    A family with no version recorded by ``at`` is absent. Refused unless the
    context's student holds the Seat (§VIII.1 gate 2, §XI.4).
    """
    _require_seat_holder(context)
    class_id, seat_id = context.class_id, context.seat_id
    cycles = governing_cycles(context, posting_family_ids, at)
    spots = spots_used(context, cycles, at)
    allowance = allowance_position(context, at)
    contracts = seat_contracts(class_id, seat_id, at)
    events = events_by_contract(class_id, contracts)
    # Without a period the allowance gate already refuses, so there is nothing to count.
    counts = (
        eligibility_counts(context, contracts, events, allowance.period, at)
        if allowance.period else EligibilityCounts(0, 0)
    )
    engine = economic_engine_effective_at(class_id, at)
    held = count_contracts_held(context, contracts, contract_states(context, contracts, events, at))
    jobs_ready = (
        get_class_feature(class_id, "jobs", at) is not None and allowance.status != AllowanceStatus.NOT_CHOSEN
    )
    affordable = _affordable_deposits(
        class_id, seat_id, {cycle.posting.deposit_cents for cycle in cycles.values()}, at)
    checks = {}
    for family_id, cycle in cycles.items():
        posting = cycle.posting
        rules = acceptance_rules(
            context, cycle, at,
            spots_used=spots[family_id],
            accepted_this_cycle=any(
                c.posting_family_id == family_id and c.cycle_start == cycle.cycle_start for c in contracts
            ),
            contracts_held=held,
            contract_limit=engine.jobs_contract_limit if engine else None,
            allowance_left_cents=allowance.left_cents,
            quota_used=(
                count_quota_used(context, contracts, family_id, allowance.period, at) if allowance.period else 0
            ),
            cooldown_ends_at=cooldown_end(context, contracts, posting, at),
            eligible=is_eligible(posting, counts),
            no_release_acknowledged=no_release_acknowledged,
        )
        deadline_open = rules.pop(AcceptanceRule.DEADLINE_OPEN)
        checks[family_id] = AcceptanceCheck(cycle, {
            Gate.JOBS_READY: jobs_ready,
            Gate.POSTING_OPEN: posting.availability_state == "IN_USE" and deadline_open,
            **{Gate(rule.value): holds for rule, holds in rules.items()},
            Gate.DEPOSIT_AFFORDABLE: affordable[posting.deposit_cents],
        })
    return checks


def _affordable_deposits(class_id, seat_id, amounts, at) -> dict[int, bool]:
    """§X.2: the Ledger's own funding rule must leave checking at zero or above."""
    charged = sorted(amounts - {0})
    affordable = {0: True}
    if charged:
        resolved = resolve_alternative_ledger_plans(
            plans=[build_intended_ledger_plan(
                seat_id=seat_id, class_id=class_id, debit_amount=Decimal(cents) / 100,
                description="Job deposit", transaction_type="job_deposit",
                actor_seat_id=seat_id, target_seat_id=seat_id, mechanism="self",
            ) for cents in charged],
            banking_directive=get_banking_directive(class_id, at),
        )
        affordable.update((cents, plan.checking_after >= 0) for cents, plan in zip(charged, resolved))
    return affordable
