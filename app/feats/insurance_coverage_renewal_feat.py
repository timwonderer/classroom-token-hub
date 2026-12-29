"""FEAT-STOR-007: Insurance Coverage Renewal.

Coordinates the recurring premium lifecycle of one insurance entitlement: assess
each period's premium in advance, attempt automatic payment, and apply the
purchased policy version's nonpayment behavior
(docs/FEATURE-EXECUTION/FEAT-STOR-007_INSURANCE_COVERAGE_RENEWAL.md).

This FEAT owns no persistence. Every mutation is the owning domain's canonical
command, composed inside this one FEAT context:

- succession and termination, assessment and satisfaction — Obligations
  (``schedule_next_bill_cycle``, ``terminate_bill_cycle``, ``assess_obligation``,
  ``satisfy_obligation`` via ``settle_insurance_premium``);
- money — Ledger, through the lawful premium payment path;
- nonpayment expiry — Store (``expire_entitlement``, FEAT-STOR-002).

One run, per entitlement, as of the canonically resolved reference time:

1. **Nonpayment first** (``CANCEL_AFTER_X_DAYS`` only). The deadline is the
   coverage boundary at which the earliest outstanding required premium lapsed,
   or the instant that premium was assessed if later, plus ``cancel_after_days``
   class-local calendar days; later assessments do not reset it. A premium not
   yet assessed is never delinquent. Once the deadline is reached
   with that premium still unsatisfied (as of the deadline), the entitlement
   records ``EXPIRED`` with a
   nonpayment cause effective at the deadline and the lineage is terminated
   with the deadline as its termination instant. ``ACCUMULATE`` never
   terminates for nonpayment.
2. **Superseded or withdrawn version** (§V.A), once succession is due, resolved
   as of that period's scheduled assessment point: a version superseded by an
   edit continues under its latest successor through a new entitlement starting
   at the boundary; a retired version with no successor to continue under stops
   renewing, so coverage ends there. Hiding a version changes nothing here.
3. **Advance assessment** while succession is due: schedule the next period
   (boundaries from anchored recurrence, never from the previous boundary),
   assess its frozen per-period premium, and attempt automatic payment. A
   failed attempt leaves the premium outstanding and still commits the
   succession and assessment.

A period that ended unrecorded or unassessed is **missed** (§V.B): it and every
later period are recorded and not assessed until the teacher chooses Retry or
Skip (``decide_missed_premiums``, §V.C). A lineage whose version history cannot
be resolved is not processed at all.

Idempotent: a rerun finds each step already recorded (succession replays on
its command identity, assessment on its correlation, payment on its Ledger
key) and a run that finds nothing due writes nothing.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from types import SimpleNamespace

from app.extensions import db
from app.feats.assess_obligation_feat import AssessmentRequest, assess_obligation
from app.feats.base import FEATContext, requires_feat_context
from app.feats.insurance_premium_payment_feat import premium_is_affordable, settle_insurance_premium
from app.feats.satisfy_obligation_feat import (
    MISSED_PREMIUM_DECISION,
    SatisfyObligationRequest,
    satisfy_obligation,
)
from app.feats.schedule_next_bill_cycle_feat import (
    ScheduleNextBillCycleRequest,
    schedule_next_bill_cycle,
)
from app.feats.terminate_bill_cycle_feat import TerminateBillCycleRequest, terminate_bill_cycle
from app.models import BillCycle, EntitlementEvent, ObligationAssessment, Seat
from app.services import entitlement_service, obligations_service
from app.services import insurance_definition_service as insurance_defs
from app.services.audit_service import emit_audit_event
from app.services.class_configuration_query_service import verify_teacher_owns_class
from app.services.context_resolver import CanonicalContext
from app.services.identity_service import resolve_teacher_seat_for_class
from app.services.insurance_coverage_service import (
    class_local_date,
    coverage_boundary,
    get_cadence_anchor,
    get_insurance_grant,
    get_terminal_event,
    premium_lineage_ref,
)
from app.services.ledger_balance_query_service import get_available_balance
from app.services.ledger_recovery_service import lock_ledger_seats, lock_recovery_scope
from app.services.obligations_service import SuccessionEligibility
from app.services.policy_reference_service import (
    CANCEL_AFTER_X_DAYS,
    get_insurance_recurring_terms,
)
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


NONPAYMENT_CAUSE = "NONPAYMENT"

VERSION_UNRESOLVED = "VERSION_UNRESOLVED"

RETRY = "RETRY"
SKIP = "SKIP"


@dataclass
class InsuranceRenewalResult:
    """What one renewal run did for one entitlement."""
    entitlement_id: str
    cycles_scheduled: list[int] = field(default_factory=list)  # cycle numbers
    premiums_assessed: list[str] = field(default_factory=list)  # correlation ids
    premiums_autopaid: list[str] = field(default_factory=list)
    premiums_left_outstanding: list[str] = field(default_factory=list)
    terminated_for_nonpayment: bool = False
    nonpayment_deadline: datetime | None = None
    renewal_stopped_at: datetime | None = None  # §V.A: superseded or withdrawn version
    unresolved_policy_uuids: list[str] = field(default_factory=list)
    continued_as: "InsuranceRenewalResult | None" = None  # the continuing entitlement's run
    skipped_reason: str | None = None

    @property
    def wrote_anything(self) -> bool:
        return bool(
            self.cycles_scheduled or self.premiums_assessed
            or self.terminated_for_nonpayment or self.renewal_stopped_at
        )


def premium_correlation_id(entitlement_id: str, cycle_number: int) -> str:
    """Correlation of one renewal premium: one liability per period (§VII.1)."""
    return f"insurance-premium:{entitlement_id}:{cycle_number}"


def succession_command_identity(entitlement_id: str, cycle_number: int) -> str:
    """Command identity for succeeding the lineage into ``cycle_number``.

    The scheduled occurrence is the identity: every retry of the same period's
    succession is the same command and replays, never a later successor.
    """
    return f"insurance-premium:{entitlement_id}:cycle:{cycle_number}"


def _ctx(class_id: str) -> SimpleNamespace:
    return SimpleNamespace(class_id=class_id)


def _lineage_premiums(class_id: str, internal_ref: str) -> list[ObligationAssessment]:
    """The lineage's premium assessments (one per period), oldest period first."""
    return (
        db.session.query(ObligationAssessment)
        .join(BillCycle, BillCycle.id == ObligationAssessment.bill_cycle_id)
        .filter(
            ObligationAssessment.class_id == class_id,
            ObligationAssessment.internal_ref == internal_ref,
            ObligationAssessment.event_type == "ASSESSMENT",
            ObligationAssessment.obligation_type == "INSURANCE_PREMIUM",
        )
        .order_by(BillCycle.cycle_number.asc())
        .all()
    )


class PremiumStatus(Enum):
    """What one premium was at the evaluation's cutoff."""
    NOT_ASSESSED = "NOT_ASSESSED"  # CTH had not made it payable yet, due or not
    UNPAID = "UNPAID"  # assessed, not satisfied
    PAID = "PAID"
    WITHDRAWN = "WITHDRAWN"  # never became owed (DOM-OBL-001 §V.8)
    WAIVED = "WAIVED"  # skipped missed premium: nothing owed, nothing paid


@dataclass(frozen=True)
class PremiumEvaluation:
    """One premium judged against its cancellation deadline at one reference time."""
    status: PremiumStatus  # from facts recorded by the deadline or the reference, the earlier
    due: bool  # the coverage boundary it lapses at has arrived
    deadline: datetime | None  # None while not assessed
    deadline_reached: bool


def evaluate_premium(
    class_id: str,
    correlation_id: str,
    *,
    cancel_after_days: int,
    reference_time_utc: datetime,
) -> PremiumEvaluation | None:
    """The one evaluation of a ``CANCEL_AFTER_X_DAYS`` premium; None if no record exists.

    The deadline is the later of the due boundary and the assessment instant,
    plus ``cancel_after_days`` class-local days keeping its local time: nothing
    could be paid before CTH assessed it. An assessment recorded after the
    reference time did not exist then, so that premium is ``NOT_ASSESSED``.
    Payment is collected by ``_attempt_autopay`` at assessment; this reads its
    recorded result and never retries it.
    """
    assessment = obligations_service.get_assessment_for_correlation(correlation_id)
    if assessment is None:
        return None
    due_at = obligations_service.resolve_assessment_due_at(assessment)
    due = not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=due_at, reference=reference_time_utc,
    ).is_later
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=assessment.timestamp, reference=reference_time_utc,
    ).is_later:
        return PremiumEvaluation(PremiumStatus.NOT_ASSESSED, due, None, False)

    assessed_late = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=assessment.timestamp, reference=due_at,
    ).is_later
    deadline = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_ctx(class_id),
        primitive="shift_calendar_days",
        timestamp=assessment.timestamp if assessed_late else due_at,
        days=cancel_after_days,
    ).shifted_timestamp_utc
    deadline_reached = not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=deadline, reference=reference_time_utc,
    ).is_later
    state = obligations_service.get_obligation_state(
        correlation_id, as_of=deadline if deadline_reached else reference_time_utc
    )
    status = (
        PremiumStatus.WITHDRAWN if state.is_withdrawn
        else PremiumStatus.WAIVED if state.is_waived
        else PremiumStatus.PAID if state.is_satisfied
        else PremiumStatus.UNPAID
    )
    return PremiumEvaluation(status, due, deadline, deadline_reached)


def find_nonpayment_deadline(
    class_id: str,
    entitlement_id: str,
    *,
    cancel_after_days: int,
    reference_time_utc: datetime,
) -> datetime | None:
    """The reached nonpayment deadline of a ``CANCEL_AFTER_X_DAYS`` lineage, if any.

    Premiums are examined oldest period first; the earliest one that lapsed
    still unsatisfied as of its deadline governs, and its deadline is returned
    once the reference time has reached it. Later assessments do not reset it,
    and a premium satisfied by its own deadline is no longer the earliest
    outstanding one. A withdrawn premium never became owed and never lapses.
    """
    internal_ref = premium_lineage_ref(entitlement_id)
    for assessment in _lineage_premiums(class_id, internal_ref):
        premium = evaluate_premium(
            class_id, assessment.correlation_id,
            cancel_after_days=cancel_after_days,
            reference_time_utc=reference_time_utc,
        )
        if not premium.due:
            return None  # later periods are later still
        if premium.status is not PremiumStatus.UNPAID:
            continue
        return premium.deadline if premium.deadline_reached else None
    return None


def _terminate_for_nonpayment(
    *,
    class_id: str,
    entitlement_id: str,
    grant,
    policy_uuid: str,
    deadline: datetime,
) -> None:
    """FEAT-STOR-007 §VII: EXPIRED effective at the deadline + lineage terminated there."""
    entitlement_service.expire_entitlement(
        entitlement_id=entitlement_id,
        class_id=class_id,
        target_seat_id=grant.target_seat_id,
        actor_seat_id=resolve_teacher_seat_for_class(class_id).id,
        product_id=grant.product_id,
        entitlement_type="INSURANCE",
        acquisition_type=grant.acquisition_type,
        correlation_id=f"insurance-nonpayment:{entitlement_id}",
        payload={
            "source": "FEAT-STOR-007",
            "cause": NONPAYMENT_CAUSE,
            "policy_uuid": policy_uuid,
            "deadline": deadline.isoformat(),
        },
        effective_at=deadline,
    )
    # Terminated with the deadline as its instant. Withdrawal is evaluated as of
    # the deadline — not as of the (possibly late) run — so a period that began
    # after the deadline only because the job ran late is still withdrawn, and a
    # period beginning exactly at the deadline is prevented, not begun
    # (withdraw_assessment, DOM-OBL-001 §IX.15).
    terminate_bill_cycle(
        TerminateBillCycleRequest(
            class_id=class_id,
            internal_ref=premium_lineage_ref(entitlement_id),
            termination_at=deadline,
            reference_time_utc=deadline,
        ),
        context=None,
    )


def _attempt_autopay(
    *,
    class_id: str,
    seat_id: int,
    entitlement_id: str,
    cycle_number: int,
    correlation_id: str,
) -> bool:
    """Pay a freshly assessed premium in full from available funds, or leave it outstanding."""
    state = obligations_service.get_obligation_state(correlation_id)
    if state is None or not state.is_payable:
        return state is not None and state.is_satisfied
    amount = state.remaining_amount
    if amount <= Decimal("0.00"):
        return True
    # The same affordability rule as a manual payment and the purchase's first
    # premium (DOM-OBL-001 §II.C); a premium that cannot be covered stays owed.
    if not premium_is_affordable(
        class_id=class_id,
        seat_id=seat_id,
        amount=amount,
        description="Automatic insurance premium",
        mechanism="system",
        actor_seat_id=resolve_teacher_seat_for_class(class_id).id,
    ):
        return False
    settle_insurance_premium(
        class_id=class_id,
        seat_id=seat_id,
        correlation_id=correlation_id,
        amount=amount,
        ledger_idempotency_key=f"insurance-premium:{entitlement_id}:{cycle_number}:autopay",
        mechanism="system",
        actor_seat_id=resolve_teacher_seat_for_class(class_id).id,
    )
    return True


def continuation_correlation_id(entitlement_id: str) -> str:
    """Correlation of the grant continuing ``entitlement_id`` (one per entitlement)."""
    return f"insurance-continuation:{entitlement_id}"


def _stop_renewal(class_id: str, entitlement_id: str, reference: datetime) -> datetime:
    """End the lineage at the end of its last committed period; return that instant.

    The same Obligations command a student's cancellation uses, so the same
    committed-period and withdrawal rules apply (DOM-STORE-001 §VIII.E.1).
    """
    terminal = terminate_bill_cycle(
        TerminateBillCycleRequest(
            class_id=class_id,
            internal_ref=premium_lineage_ref(entitlement_id),
            reference_time_utc=reference,
        ),
        context=None,
    )
    return terminal.cycle_boundary_at


def _continue_under_successor(
    *,
    class_id: str,
    entitlement_id: str,
    seat: Seat,
    successor,
    boundary: datetime,
    reference: datetime,
) -> str:
    """FEAT-STOR-007 §V.A continuation: a new entitlement under ``successor`` from ``boundary``.

    Its lineage is anchored at the boundary's class-local date. The renewal run of
    the new entitlement assesses its first premium, unless coverage is suspended.
    """
    new_id = entitlement_service.grant_insurance_entitlement(
        seat,
        successor.policy_uuid,
        actor_seat_id=resolve_teacher_seat_for_class(class_id).id,
        correlation_id=continuation_correlation_id(entitlement_id),
        granted_at=boundary,
        continues_entitlement_id=entitlement_id,
    )
    terms = get_insurance_recurring_terms(successor.policy_uuid, class_id=class_id)
    internal_ref = premium_lineage_ref(new_id)
    schedule_next_bill_cycle(
        ScheduleNextBillCycleRequest(
            class_id=class_id,
            internal_ref=internal_ref,
            cycle_boundary_at=boundary,
            next_assessment_at=coverage_boundary(
                class_id,
                anchor_date=class_local_date(class_id, boundary),
                charge_frequency=terms.charge_frequency,
                index=1,
            ),
            idempotency_key=succession_command_identity(new_id, 1),
            policy_uuid=successor.policy_uuid,
            reference_time_utc=reference,
        ),
        context=None,
    )
    return new_id


def _unresolved_version_uuids(class_id: str, latest: BillCycle) -> list[str]:
    """Versions that keep this lineage from being processed (§V.A); empty when resolved."""
    bad = [
        row.policy_uuid
        for row in insurance_defs.find_unresolved_versions(latest.policy_uuid, class_id=class_id)
    ]
    if latest.next_assessment_at is None:
        return bad
    version = insurance_defs.get_insurance_definition(latest.policy_uuid, class_id=class_id)
    if version is not None and canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=version.created_at,
        reference=obligations_service.get_assessment_point(latest),
    ).is_later:
        bad.append(latest.policy_uuid)  # scheduled before the version existed
    return bad


def _continuation_chain_refs(class_id: str, entitlement_id: str) -> list[str]:
    """The lineages of this entitlement and of every entitlement it continues."""
    chain: list[str] = []
    current = entitlement_id
    while current and premium_lineage_ref(current) not in chain:
        chain.append(premium_lineage_ref(current))
        grant = get_insurance_grant(class_id, current)
        current = (grant.payload or {}).get("continues_entitlement_id") if grant else None
    return chain


def _assess_released_cycles(
    *,
    result: InsuranceRenewalResult,
    class_id: str,
    entitlement_id: str,
    seat_id: int,
    reference: datetime,
    begun_only: bool,
) -> None:
    """§V steps 2-3 for every recorded, unassessed period, unless suspended (§V.B).

    Suspension is derived here and never stored: any period of this lineage, or of
    one it continues, that ended without an assessment.
    """
    unassessed = obligations_service.list_unassessed_cycles(
        class_id, _continuation_chain_refs(class_id, entitlement_id)
    )
    for cycle in unassessed:
        if not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=cycle.next_assessment_at, reference=reference,
        ).is_later:
            return
    internal_ref = premium_lineage_ref(entitlement_id)
    for cycle in unassessed:
        if cycle.internal_ref != internal_ref or (begun_only and canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=cycle.cycle_boundary_at, reference=reference,
        ).is_later):
            continue
        correlation_id = premium_correlation_id(entitlement_id, cycle.cycle_number)
        assess_obligation(
            AssessmentRequest(
                seat_id=seat_id,
                class_id=class_id,
                internal_ref=internal_ref,
                correlation_id=correlation_id,
                obligation_type="INSURANCE_PREMIUM",
                policy_uuid=cycle.policy_uuid,
                bill_cycle_id=cycle.id,
            ),
            context=None,
        )
        result.premiums_assessed.append(correlation_id)
        # Automatic payment; a failed attempt is an expected outcome.
        if _attempt_autopay(
            class_id=class_id,
            seat_id=seat_id,
            entitlement_id=entitlement_id,
            cycle_number=cycle.cycle_number,
            correlation_id=correlation_id,
        ):
            result.premiums_autopaid.append(correlation_id)
        else:
            result.premiums_left_outstanding.append(correlation_id)


def renew_insurance_coverage(
    *,
    class_id: str,
    entitlement_id: str,
    reference_time_utc: datetime | None = None,
    begun_only: bool = False,
) -> InsuranceRenewalResult:
    """Bring one insurance entitlement's premium lineage up to the reference time.

    Domain orchestration composed inside the caller's FEAT context.
    ``begun_only`` records no period beginning after the reference time: a
    student's request to stop renewal catches up only to the request (§VII).
    """
    result = InsuranceRenewalResult(entitlement_id=entitlement_id)
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=_ctx(class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc

    grant = get_insurance_grant(class_id, entitlement_id)
    if grant is None:
        result.skipped_reason = "NOT_GRANTED"
        return result
    if get_terminal_event(class_id, entitlement_id) is not None:
        result.skipped_reason = "TERMINATED"  # nonpayment expiry is not repeated
        return result

    internal_ref = premium_lineage_ref(entitlement_id)
    anchor = get_cadence_anchor(class_id, entitlement_id)
    if anchor is None:
        result.skipped_reason = "NO_LINEAGE"
        return result

    # Seat-then-class, ascending (INV-LED-015, DOM-LED-001 §VII): nonpayment
    # termination below (_terminate_for_nonpayment -> entitlement_service.
    # expire_entitlement) locks {target_seat_id, actor_seat_id} ascending
    # itself, but only once it runs -- by then this function has already
    # taken a target-only lock here. A concurrent teacher-authored event
    # (e.g. payroll) holding the teacher seat and waiting on this student
    # deadlocks against that ordering (Codex review on PR #1832). Take both
    # locks ascending up front so renewal's first lock is never target-only.
    teacher_seat_id = resolve_teacher_seat_for_class(class_id).id
    for sid in sorted({grant.target_seat_id, teacher_seat_id}):
        Seat.query.filter_by(id=sid, class_id=class_id).with_for_update().first()
    # The seat row serializes this seat's money (INV-LED-015) for autopay.
    seat = (
        Seat.query.filter_by(id=grant.target_seat_id, class_id=class_id)
        .with_for_update()
        .first()
    )
    if seat is None:
        result.skipped_reason = "NO_SEAT"
        return result

    _, latest = obligations_service.get_succession_eligibility(
        class_id, internal_ref, reference_time_utc=reference
    )
    if latest is None:
        result.skipped_reason = "NO_LINEAGE"
        return result
    # Before any write: a lineage whose history is unresolved is left alone (§V.A).
    unresolved = _unresolved_version_uuids(class_id, latest)
    if unresolved:
        result.skipped_reason = VERSION_UNRESOLVED
        result.unresolved_policy_uuids = unresolved
        return result

    while True:
        eligibility, latest = obligations_service.get_succession_eligibility(
            class_id, internal_ref, reference_time_utc=reference
        )

        # Terms resolve from the exact version the lineage's cycles carry, never
        # the family's current row (DOM-POL-001A §V.E).
        terms = get_insurance_recurring_terms(latest.policy_uuid, class_id=class_id)

        # (1) Nonpayment first. §V continues until the deadline, so it is
        #     re-examined before every assessment and succession.
        if (
            eligibility is not SuccessionEligibility.TERMINAL
            and terms.nonpayment_mode == CANCEL_AFTER_X_DAYS
        ):
            deadline = find_nonpayment_deadline(
                class_id, entitlement_id,
                cancel_after_days=terms.cancel_after_days,
                reference_time_utc=reference,
            )
            if deadline is not None:
                _terminate_for_nonpayment(
                    class_id=class_id,
                    entitlement_id=entitlement_id,
                    grant=grant,
                    policy_uuid=latest.policy_uuid,
                    deadline=deadline,
                )
                result.terminated_for_nonpayment = True
                result.nonpayment_deadline = deadline
                return result

        # (2) Assess and collect what is recorded, unless a period was missed.
        _assess_released_cycles(
            result=result, class_id=class_id, entitlement_id=entitlement_id,
            seat_id=grant.target_seat_id, reference=reference, begun_only=begun_only,
        )

        if eligibility is SuccessionEligibility.TERMINAL:
            result.skipped_reason = result.skipped_reason or "TERMINATED"
            return result
        if eligibility is not SuccessionEligibility.DUE:
            return result  # the next assessment point is still ahead
        if begun_only and canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=latest.next_assessment_at, reference=reference,
        ).is_later:
            return result

        # (3) §V.A, as of the period's scheduled assessment point, whenever this
        #     runs: a superseded or withdrawn version does not renew. The existing
        #     entitlement keeps its version to the end (DOM-POL-001 §VII).
        point = obligations_service.get_assessment_point(latest)
        version = insurance_defs.get_insurance_definition(latest.policy_uuid, class_id=class_id)
        successor = insurance_defs.get_latest_successor(
            latest.policy_uuid, class_id=class_id, as_of=point
        )

        def withdrawn(row):  # retired by then; hiding never withdraws
            return row.retired_at is not None and not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=row.retired_at, reference=point,
            ).is_later

        if successor is not None and not withdrawn(successor):
            boundary = _stop_renewal(class_id, entitlement_id, point)
            result.renewal_stopped_at = boundary
            new_id = _continue_under_successor(
                class_id=class_id,
                entitlement_id=entitlement_id,
                seat=seat,
                successor=successor,
                boundary=boundary,
                reference=reference,
            )
            # A late run catches the continuing lineage up in the same unit.
            result.continued_as = renew_insurance_coverage(
                class_id=class_id, entitlement_id=new_id,
                reference_time_utc=reference, begun_only=begun_only,
            )
            return result
        if version is None or withdrawn(version):
            result.renewal_stopped_at = _stop_renewal(class_id, entitlement_id, point)
            return result

        # (4) Record the next period; step (2) of the next pass assesses it.
        cycle_number = latest.cycle_number + 1
        start = coverage_boundary(
            class_id, anchor_date=anchor,
            charge_frequency=terms.charge_frequency, index=cycle_number - 1,
        )
        end = coverage_boundary(
            class_id, anchor_date=anchor,
            charge_frequency=terms.charge_frequency, index=cycle_number,
        )
        cycle = schedule_next_bill_cycle(
            ScheduleNextBillCycleRequest(
                class_id=class_id,
                internal_ref=internal_ref,
                cycle_boundary_at=start,
                next_assessment_at=end,
                idempotency_key=succession_command_identity(entitlement_id, cycle_number),
                policy_uuid=latest.policy_uuid,
                reference_time_utc=reference,
            ),
            context=None,
        )
        result.cycles_scheduled.append(cycle.cycle_number)


# --------------------------------------------------------------------------- #
# §V.C — the teacher's decision on missed premiums                             #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class MissedPeriod:
    """One begun, unassessed period of a suspended entitlement."""
    bill_cycle_id: int
    entitlement_id: str
    seat_id: int
    cycle_number: int
    start_utc: datetime
    end_utc: datetime
    policy_uuid: str
    premium: Decimal


@dataclass(frozen=True)
class MissedOffering:
    """Every missed period of one offering (all versions linked by succession)."""
    offering_id: str  # the root version
    title: str | None
    periods: tuple[MissedPeriod, ...]  # oldest first

    @property
    def cycle_ids(self) -> list[int]:
        return [period.bill_cycle_id for period in self.periods]

    @property
    def student_count(self) -> int:
        return len({period.seat_id for period in self.periods})


def _insurance_grants(class_id: str) -> dict[str, EntitlementEvent]:
    return {
        grant.entitlement_id: grant
        for grant in EntitlementEvent.query.filter_by(
            class_id=class_id, entitlement_type="INSURANCE", event_type="GRANTED",
        )
    }


def list_missed_premiums(class_id: str) -> list[MissedOffering]:
    """What the teacher has to decide, one block per offering. Read-only.

    A removed seat has no grant left, so its cycles are never listed. An
    offering whose version history is unresolved is left out.
    """
    reference = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=_ctx(class_id), primitive="current_time",
    ).canonical_now_utc
    grants = _insurance_grants(class_id)
    unassessed: dict[str, list[BillCycle]] = {}
    for cycle in obligations_service.list_unassessed_cycles(
        class_id, [premium_lineage_ref(e) for e in grants]
    ):
        unassessed.setdefault(cycle.internal_ref, []).append(cycle)
    if not unassessed:
        return []

    def ended(cycle):
        return not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=cycle.next_assessment_at, reference=reference,
        ).is_later

    def suspended(entitlement_id):
        seen = set()
        while entitlement_id in grants and entitlement_id not in seen:
            seen.add(entitlement_id)
            if any(ended(c) for c in unassessed.get(premium_lineage_ref(entitlement_id), [])):
                return True
            entitlement_id = (grants[entitlement_id].payload or {}).get("continues_entitlement_id")
        return False

    versions = {row.policy_uuid: row for row in insurance_defs.list_insurance_definitions(class_id=class_id)}

    def root(policy_uuid):
        seen = set()
        while policy_uuid not in seen and versions[policy_uuid].supersedes_policy_uuid in versions:
            seen.add(policy_uuid)
            policy_uuid = versions[policy_uuid].supersedes_policy_uuid
        return policy_uuid

    periods: dict[str, list[MissedPeriod]] = {}
    for entitlement_id, grant in grants.items():
        own = unassessed.get(premium_lineage_ref(entitlement_id), [])
        if not own or not suspended(entitlement_id):
            continue
        for cycle in own:
            if canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=cycle.cycle_boundary_at, reference=reference,
            ).is_later:
                continue  # not begun: billed normally
            periods.setdefault(root(cycle.policy_uuid), []).append(MissedPeriod(
                bill_cycle_id=cycle.id,
                entitlement_id=entitlement_id,
                seat_id=grant.target_seat_id,
                cycle_number=cycle.cycle_number,
                start_utc=cycle.cycle_boundary_at,
                end_utc=cycle.next_assessment_at,
                policy_uuid=cycle.policy_uuid,
                premium=versions[cycle.policy_uuid].premium,
            ))

    blocks = []
    for offering_id, rows in sorted(periods.items()):
        if insurance_defs.find_unresolved_versions(offering_id, class_id=class_id):
            continue
        newest = next(
            v for v in versions.values()  # newest first
            if root(v.policy_uuid) == offering_id
        )
        blocks.append(MissedOffering(
            offering_id=offering_id,
            title=newest.title,
            periods=tuple(sorted(rows, key=lambda p: (p.start_utc, p.entitlement_id))),
        ))
    return blocks


def list_blocked_renewals(class_id: str) -> list[tuple[str | None, int]]:
    """``(plan title, students)`` whose renewal an unresolved version history stops. Read-only."""
    ended = {
        row.entitlement_id for row in EntitlementEvent.query.filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == "INSURANCE",
            EntitlementEvent.event_type.in_(["EXPIRED", "REVOKED"]),
        )
    }
    blocked: dict[str | None, set[int]] = {}
    for entitlement_id, grant in _insurance_grants(class_id).items():
        latest = obligations_service.get_latest_bill_cycle(premium_lineage_ref(entitlement_id))
        if (
            entitlement_id in ended or latest is None or latest.next_assessment_at is None
            or not _unresolved_version_uuids(class_id, latest)
        ):
            continue
        version = insurance_defs.get_insurance_definition(latest.policy_uuid, class_id=class_id)
        blocked.setdefault(version.title, set()).add(grant.target_seat_id)
    return sorted(((title, len(seats)) for title, seats in blocked.items()), key=str)


@dataclass
class MissedPremiumDecisionResult:
    success: bool = False
    decided_cycle_ids: list[int] = field(default_factory=list)  # empty on a repeat
    error_code: str | None = None  # NOT_AUTHORIZED | OFFERING_NOT_FOUND | RECONCILIATION_PENDING | STALE_DECISION


def _already_decided(class_id: str, version_uuids: set[str], cycle_ids: list[int], choice: str) -> bool:
    cycles = BillCycle.query.filter(BillCycle.class_id == class_id, BillCycle.id.in_(cycle_ids)).all()
    if len(cycles) != len(cycle_ids):
        return False
    for cycle in cycles:
        assessments = obligations_service.get_assessments_for_bill_cycle(cycle.id)
        if cycle.policy_uuid not in version_uuids or not assessments:
            return False
        state = obligations_service.get_obligation_state(assessments[0].correlation_id)
        if state.is_waived != (choice == SKIP):
            return False
    return True


def decide_missed_premiums(
    *,
    class_id: str,
    offering_id: str,
    choice: str,
    shown_cycle_ids: list[int],
    canonical_context: CanonicalContext,
    correlation_id: str | None = None,
) -> MissedPremiumDecisionResult:
    """FEAT-STOR-007 §V.C: the teacher's Retry or Skip for one offering, in one transaction.

    Acts on exactly the periods shown, or writes nothing. Lock order: every
    affected student seat and the teacher seat ascending, then the class.
    """
    if choice not in (RETRY, SKIP):
        raise ValueError(f"choice must be {RETRY} or {SKIP}")
    if (
        canonical_context.actor_role != "teacher"
        or canonical_context.class_id != class_id
        or verify_teacher_owns_class(class_id, canonical_context.user_id) is None
    ):
        return MissedPremiumDecisionResult(error_code="NOT_AUTHORIZED")
    versions = insurance_defs.list_offering_versions(offering_id, class_id=class_id)
    version_uuids = {row.policy_uuid for row in versions}
    if not version_uuids:
        return MissedPremiumDecisionResult(error_code="OFFERING_NOT_FOUND")
    offering_id = next(r.policy_uuid for r in versions if r.supersedes_policy_uuid not in version_uuids)
    shown = sorted(set(shown_cycle_ids))
    digest = hashlib.sha256(",".join(map(str, shown)).encode()).hexdigest()
    key = f"insurance-missed:{class_id}:{offering_id}:{choice}:{digest}"

    with FEATContext("FEAT-STOR-007", idempotency_key=key, correlation_id=correlation_id):
        teacher_seat_id = resolve_teacher_seat_for_class(class_id).id
        seat_ids = {
            grant.target_seat_id for grant in _insurance_grants(class_id).values()
            if (grant.payload or {}).get("policy_uuid") in version_uuids
        }
        # Seats before reading, then the class: the order renewal and payment use.
        lock_ledger_seats(class_id, seat_ids | {teacher_seat_id})
        lock_recovery_scope(class_id, teacher_seat_id)

        now = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=_ctx(class_id), primitive="current_time",
        ).canonical_now_utc
        periods = next(
            (b.periods for b in list_missed_premiums(class_id) if b.offering_id == offering_id), ()
        )
        # A begun period the job has not recorded yet: this command never records it.
        unrecorded = False
        for entitlement_id in {p.entitlement_id for p in periods}:
            latest = obligations_service.get_latest_bill_cycle(premium_lineage_ref(entitlement_id))
            if latest.next_assessment_at is not None and not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=latest.next_assessment_at, reference=now,
            ).is_later:
                unrecorded = True

        if shown and not periods and _already_decided(class_id, version_uuids, shown, choice):
            return MissedPremiumDecisionResult(success=True)
        if unrecorded:  # renewal has not caught up: the set is not complete yet
            return MissedPremiumDecisionResult(error_code="RECONCILIATION_PENDING")
        if not shown or sorted(p.bill_cycle_id for p in periods) != shown:
            return MissedPremiumDecisionResult(error_code="STALE_DECISION")

        for period in periods:  # oldest first
            correlation = premium_correlation_id(period.entitlement_id, period.cycle_number)
            recorded_at = now if choice == SKIP else None
            event = assess_obligation(
                AssessmentRequest(
                    seat_id=period.seat_id,
                    class_id=class_id,
                    internal_ref=premium_lineage_ref(period.entitlement_id),
                    correlation_id=correlation,
                    obligation_type="INSURANCE_PREMIUM",
                    policy_uuid=period.policy_uuid,
                    bill_cycle_id=period.bill_cycle_id,
                    recorded_at=recorded_at,
                ),
                context=None,
            )
            if choice == SKIP:
                event = satisfy_obligation(
                    SatisfyObligationRequest(
                        correlation_id=correlation,
                        class_id=class_id,
                        seat_id=period.seat_id,
                        method="WAIVED",
                        notes="Missed billing period skipped by teacher",
                        recorded_at=recorded_at,
                    ),
                    context=None,
                    waiver_authority=MISSED_PREMIUM_DECISION,
                )
            else:
                _attempt_autopay(
                    class_id=class_id,
                    seat_id=period.seat_id,
                    entitlement_id=period.entitlement_id,
                    cycle_number=period.cycle_number,
                    correlation_id=correlation,
                )
            emit_audit_event(
                "insurance_premium_decision",
                event.id,
                "TRANSITION",
                {
                    "choice": choice,
                    "covered_seat_id": period.seat_id,
                    "entitlement_id": period.entitlement_id,
                    "policy_uuid": period.policy_uuid,
                    "bill_cycle_id": period.bill_cycle_id,
                    "cycle_number": period.cycle_number,
                    "period_start": period.start_utc,
                    "period_end": period.end_utc,
                    "amount": period.premium,
                },
                class_id=class_id,
                seat_id=teacher_seat_id,
                actor_type="teacher",
            )
        return MissedPremiumDecisionResult(success=True, decided_cycle_ids=[p.bill_cycle_id for p in periods])


@requires_feat_context("FEAT-STOR-007")
def execute_insurance_coverage_renewal(
    *,
    class_id: str,
    entitlement_id: str,
    reference_time_utc: datetime | None = None,
    idempotency_key: str | None = None,
    correlation_id: str | None = None,
) -> InsuranceRenewalResult:
    """FEAT-STOR-007 executor for one insurance entitlement (one atomic unit)."""
    return renew_insurance_coverage(
        class_id=class_id,
        entitlement_id=entitlement_id,
        reference_time_utc=reference_time_utc,
    )


def list_renewable_insurance_entitlements(class_id: str | None = None) -> list[tuple[str, str]]:
    """``(class_id, entitlement_id)`` of every insurance entitlement with no terminal event.

    The renewal job's work list. Read-only; the FEAT re-checks each one.
    """
    from app.models import EntitlementEvent

    terminal = (
        db.session.query(EntitlementEvent.entitlement_id)
        .filter(EntitlementEvent.event_type.in_(["EXPIRED", "REVOKED"]))
        .subquery()
    )
    query = (
        db.session.query(EntitlementEvent.class_id, EntitlementEvent.entitlement_id)
        .filter(
            EntitlementEvent.entitlement_type == "INSURANCE",
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.entitlement_id.notin_(db.session.query(terminal.c.entitlement_id)),
        )
    )
    if class_id is not None:
        query = query.filter(EntitlementEvent.class_id == class_id)
    return [
        (row.class_id, row.entitlement_id)
        for row in query.order_by(EntitlementEvent.class_id.asc(), EntitlementEvent.entitlement_id.asc())
    ]
