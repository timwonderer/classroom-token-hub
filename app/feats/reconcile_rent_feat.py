"""
FEAT-OBL-002: Scheduled Rent Cycle — canonical rent reconciliation.

This is the SINGLE mechanism that materializes the recurring rent lifecycle for a
class. It is idempotent and safe to run repeatedly (on a schedule or on demand):

  - While Obligations reports the ``rent:{class_id}`` lineage eligible for
    succession (empty, or its current cycle's ``next_assessment_at`` reached),
    request the next cycle through ``schedule_next_bill_cycle`` (DOM-OBL-001
    §V.7); for every successor after cycle 1, expire the PRIOR cycle's PERK hall
    passes at the rent boundary (DOM-OBL-001 §IX.9 / DOM-STORE-001 §VIII.6).
  - Every run, regardless of the above: assess one RENT ASSESSMENT per claimed,
    non-exempt student seat against whichever cycle is now current. A cycle's
    frozen ``policy_uuid`` fixes its TERMS (amount, cadence, penalty, due
    dates) only — never its roster. A seat claimed after the cycle's first
    assessment pass is picked up here on the very next reconciliation, always
    against the CURRENT cycle, never retroactively against one that already
    advanced past before the seat was claimed. Idempotent per (seat, cycle),
    so a roster with nothing new to assess costs nothing extra.
  - A late run that creates several cycles at once (missed scheduler runs) also
    assesses each created cycle whose period has already ended, as the on-time
    run would have: on its own terms, to the seats an on-time run reached while
    the period was open (claimed before it ended, and not only while rent was
    disabled), and not for a period that began while rent was disabled or not
    yet enabled (DOM-OBL-001 §VII.2, §VIII, §IX.15, §IX.16).
  - Runs before the boundary with no roster change, or for a disabled class,
    are no-ops.

Layering (INV-ARC-006 / INV-ARC-021): reconciliation is a FEAT orchestrator. It
reads schedule INTENT from RentSettings, resolves concrete instants through the
Rent schedule producer, and drives the Obligations domain (via the assess and
bill-cycle succession commands) and the Store domain (via entitlement expiry). Each domain
still owns its own mutation; the FEAT only coordinates them under one transaction.

Lineage conventions (greenfield):
  - bill cycle:  internal_ref = "rent:{class_id}", cycle_number = 1, 2, 3, …
  - assessment:  internal_ref = "rent:{class_id}:{seat_id}",
                 correlation_id = "rent:{class_id}:{seat_id}:cycle:{cycle_number}"
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from types import SimpleNamespace

from app.models import RentSettings, Seat
from app.services.tlcp import class_log_ref
from app.services import obligations_service
from app.services import rent_schedule_service
from app.services import entitlement_service
from app.services.identity_service import resolve_teacher_seat_for_class
from app.services.class_configuration_query_service import (
    get_class_feature, get_class_feature_history, get_rent_settings, is_feature_enabled,
)
from app.services.ledger_recovery_service import lock_ledger_seats
from app.feats.base import requires_feat_context, FEATContext
# Obligations DOMAIN commands (plain functions), invoked within THIS FEAT's single
# context — never the execute_* FEAT wrappers (INV-ARC-000 / -021 / -006).
from app.feats.assess_obligation_feat import assess_obligation, AssessmentRequest
from app.feats.schedule_next_bill_cycle_feat import (
    schedule_next_bill_cycle, ScheduleNextBillCycleRequest,
)
from app.services.obligations_service import SuccessionEligibility
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION, SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver,
)

logger = logging.getLogger(__name__)


# Safety bound on catch-up: never materialize more than this many cycles in one
# reconciliation run (guards against a mis-configured tiny frequency looping).
_MAX_CATCHUP_CYCLES = 120

# Safety bound on recurring late-fee accrual: never materialize more than this
# many late-fee periods for a single delinquent rent obligation in one run
# (guards against a mis-configured tiny late_penalty_frequency_days looping).
_MAX_LATE_FEE_PERIODS = 60


@dataclass
class ReconcileRentRequest:
    """Input contract for rent reconciliation."""
    class_id: str
    reference_time_utc: datetime | None = None  # 'now'; defaults to system UTC
    idempotency_key: str | None = None  # names this run; defaults to class + reference instant


@dataclass
class ReconcileRentResult:
    """Outcome summary (identity-blind counts + created cycle numbers)."""
    reason: str
    cycles_created: list[int] = field(default_factory=list)
    assessments_created: int = 0
    perks_expired: int = 0
    late_fees_created: int = 0
    # Cycles whose frozen ``policy_uuid`` resolved to no rent policy row. No new
    # assessment or late fee is created against them (DOM-POL-001 §VII).
    unresolved_policy_cycles: list[int] = field(default_factory=list)


def _rent_roster(class_id: str) -> list[Seat]:
    """Claimed, non-exempt student seats owing rent in this class."""
    return (
        Seat.query.filter(
            Seat.class_id == class_id,
            Seat.role == "student",
            Seat.claimed_at.isnot(None),
            Seat.has_received_rent_exemption.isnot(True),
        )
        .order_by(Seat.id.asc())
        .all()
    )


def _assess_cycle(settings: RentSettings, class_id: str, cycle, *, ended_period: bool = False) -> int:
    """Create one RENT ASSESSMENT per roster seat for ``cycle``. Idempotent.

    ``ended_period`` limits the roster to the seats an on-time run could have
    reached while the period was open (``_on_time_run_reached``): never one
    claimed after it ended, nor one claimed while rent was disabled and not
    re-enabled before it ended.
    """
    created = 0
    for seat in _rent_roster(class_id):
        if ended_period and not _on_time_run_reached(class_id, cycle, seat):
            continue
        internal_ref = f"rent:{class_id}:{seat.id}"
        correlation_id = f"rent:{class_id}:{seat.id}:cycle:{cycle.cycle_number}"
        before = obligations_service.check_idempotency_assessment(internal_ref, correlation_id)
        assess_obligation(
            AssessmentRequest(
                seat_id=seat.id,
                class_id=class_id,
                internal_ref=internal_ref,
                correlation_id=correlation_id,
                obligation_type="RENT",
                policy_uuid=settings.policy_uuid,
                bill_cycle_id=cycle.id,
            ),
            context=None,
        )
        if not before:
            created += 1
    return created


def _expire_prior_cycle_perks(class_id: str, prior_cycle, actor_seat_id: int) -> int:
    """Expire every PERK entitlement granted under the prior cycle's assessments."""
    expired = 0
    prior_assessments = obligations_service.get_assessments_for_bill_cycle(
        prior_cycle.id, obligation_type="RENT"
    )
    for assessment in prior_assessments:
        expired += entitlement_service.expire_rent_perks(
            correlation_id=assessment.correlation_id,
            class_id=class_id,
            actor_seat_id=actor_seat_id,
        )
    return expired


def _late_fee_periods_elapsed(settings: RentSettings, grace_boundary_at, now) -> int:
    """How many late-fee periods a delinquent obligation has accrued by ``now``.

    - ``once``: exactly one flat penalty the moment grace lapses.
    - ``recurring``: the first penalty the moment grace lapses, then one more at
      each class-local midnight ``late_penalty_frequency_days`` calendar days
      apart, counted from the grace boundary's class-local date (INV-ARC-015
      §VIII.1: a day is [00:00, 24:00) in class time, never 24 hours), capped by
      ``_MAX_LATE_FEE_PERIODS``.

    The count is DERIVED from elapsed time, never by counting prior late-fee
    events — so it cannot race and is stable across reconciliation replays.
    """
    penalty_type = (settings.late_penalty_type or 'once').strip().lower()
    if penalty_type != 'recurring':
        return 1
    freq_days = settings.late_penalty_frequency_days
    if not freq_days or freq_days <= 0:
        # Recurring configured without a valid cadence → degrade to a single fee.
        return 1
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
        candidate=now, reference=grace_boundary_at,
    ).is_earlier:
        return 0
    class_ctx = SimpleNamespace(class_id=settings.class_id)
    grace_date = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=class_ctx,
        primitive="localize_timestamp", timestamp=grace_boundary_at,
    ).evaluation_date
    periods = 1
    while periods < _MAX_LATE_FEE_PERIODS:
        period_start = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=class_ctx,
            primitive="shift_calendar_days", date=grace_date, days=int(freq_days) * periods,
        ).boundary_start_utc
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
            candidate=now, reference=period_start,
        ).is_earlier:
            break
        periods += 1
    return periods


def _assess_late_fees(settings: RentSettings, class_id: str, cycle, now) -> int:
    """Assess LATE_FEE obligations for delinquent rent in ``cycle``. Idempotent.

    A late fee is its OWN immutable obligation with its OWN correlation. It is
    linked to the rent obligation it AROSE FROM through the lawful, persisted
    ``source_correlation_id`` reference — never by parsing a derived string.

    Preconditions for any fee to accrue on a seat's rent obligation:
      - the class configures a positive ``late_penalty_amount`` (the enable
        signal, matching v1 where amount > 0 turned penalties on);
      - the cycle's persisted ``grace_boundary_at`` has lapsed by ``now``;
      - the seat's rent obligation for this cycle is still UNSATISFIED (once the
        rent principal is paid or waived, no further penalties accrue — already
        assessed late fees stand as their own debts).
    """
    penalty_amount = settings.late_penalty_amount
    if penalty_amount is None or Decimal(str(penalty_amount)) <= Decimal('0.00'):
        return 0
    grace_boundary_at = getattr(cycle, 'grace_boundary_at', None)
    if grace_boundary_at is None or not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=now, reference=grace_boundary_at).is_later:
        return 0

    periods = _late_fee_periods_elapsed(settings, grace_boundary_at, now)
    if periods <= 0:
        return 0

    created = 0
    for seat in _rent_roster(class_id):
        rent_correlation_id = f"rent:{class_id}:{seat.id}:cycle:{cycle.cycle_number}"
        rent_assessment = obligations_service.get_assessment_for_correlation(rent_correlation_id)
        if rent_assessment is None:
            continue

        # No new penalties once the rent principal is no longer outstanding
        # (paid or waived), per the canonical Obligations state.
        if not obligations_service.get_obligation_state(rent_correlation_id).is_outstanding:
            continue

        late_internal_ref = f"rent:{class_id}:{seat.id}:late"
        for n in range(1, periods + 1):
            late_correlation_id = f"{rent_correlation_id}:late:{n}"
            before = obligations_service.check_idempotency_assessment(
                late_internal_ref, late_correlation_id
            )
            assess_obligation(
                AssessmentRequest(
                    seat_id=seat.id,
                    class_id=class_id,
                    internal_ref=late_internal_ref,
                    correlation_id=late_correlation_id,
                    obligation_type="LATE_FEE",
                    policy_uuid=settings.policy_uuid,
                    bill_cycle_id=cycle.id,
                    source_correlation_id=rent_correlation_id,
                ),
                context=None,
            )
            if not before:
                created += 1
    return created


def _rent_disabled_for_period(class_id: str, boundary, now) -> bool:
    """Whether a recorded disablement prevents the period beginning at ``boundary``.

    DOM-OBL-001 §IX.15: no successor is scheduled for a period rent is disabled
    for. Rent disabled *now* already stops succession (the caller's ``enabled``);
    this covers a disablement recorded to take effect at or before a boundary
    that has not yet arrived. A boundary already passed is catch-up after
    re-enablement, which the current state governs.
    """
    if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=now, reference=boundary).is_later:
        return False
    for row in get_class_feature_history(class_id, "rent"):  # newest first
        if not canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=row.effective_at, reference=boundary).is_later:
            return row.economic_version_id is None
    return False


def _rent_enabled_at(class_id: str, instant) -> bool:
    """Whether the class feature timeline has rent enabled at ``instant``.

    The domain query decides (INV-ARC-009 §V): ``get_class_feature`` returns the
    newest timeline row taking effect at or before ``instant`` when it enables
    the feature, and ``None`` when that row disables it or there is none yet.
    """
    return get_class_feature(class_id, "rent", effective_at=instant) is not None


def _rent_enabled_during(class_id: str, start, end) -> bool:
    """Whether rent is enabled at any instant of ``[start, end)``.

    The state at ``start`` and at each timeline change inside the window is read
    from the domain query; the history only supplies the instants to ask about.
    """
    if _rent_enabled_at(class_id, start):
        return True
    for row in get_class_feature_history(class_id, "rent"):
        inside = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=row.effective_at, reference=start,
        ).is_later and canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
            candidate=row.effective_at, reference=end,
        ).is_earlier
        if inside and _rent_enabled_at(class_id, row.effective_at):
            return True
    return False


def _on_time_run_reached(class_id: str, cycle, seat) -> bool:
    """Whether on-time runs would have billed ``seat`` for the ended ``cycle``.

    On time, a period is billed to a seat by a run while the period is open
    (``[cycle_boundary_at, next_assessment_at)``), the seat is claimed, and rent
    is enabled: while rent is disabled, new rent assessment stops (DOM-OBL-001
    §IX.16). The caller has already established that rent was enabled at the
    boundary (§IX.15), so a seat claimed before the boundary was reached; a seat
    claimed during the period was reached only if rent was enabled at some
    instant between its claim and the period's end.
    """
    end = cycle.next_assessment_at
    if not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
        candidate=seat.claimed_at, reference=end,
    ).is_earlier:
        return False
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=cycle.cycle_boundary_at, reference=seat.claimed_at,
    ).is_later:
        return True
    return _rent_enabled_during(class_id, seat.claimed_at, end)


def _expire_ended_period_perks(class_id: str, now, actor_seat_id_fn) -> int:
    """Expire the PERK passes of every rent period that has ended by ``now``.

    Perks belong to their period and end at its boundary (DOM-OBL-001 §IX.9) —
    at the period's end, never when a successor is created: under advance
    assessment the successor exists days before the boundary. Idempotent.
    """
    expired = 0
    for cycle in obligations_service.get_bill_cycles_for_internal_ref(f"rent:{class_id}"):
        if cycle.class_id != class_id or cycle.next_assessment_at is None:
            continue
        if canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=cycle.next_assessment_at, reference=now).is_later:
            continue
        expired += _expire_prior_cycle_perks(class_id, cycle, actor_seat_id_fn())
    return expired


def _grant_period_start_perks(class_id: str, cycle) -> int:
    """Grant the perks of a period that was paid before it began (DOM-OBL-001 §IX.13).

    Payment made during the preview window grants nothing early; the perks are
    granted here once that period is current. Idempotent: a correlation that
    already carries a PERK grant is skipped.
    """
    from app.feats.rent_payment_feat import _award_satisfaction_perks, perks_already_granted

    awarded = 0
    for assessment in obligations_service.get_assessments_for_bill_cycle(cycle.id, obligation_type="RENT"):
        state = obligations_service.get_obligation_state(assessment.correlation_id)
        if state is None or not state.is_satisfied or state.is_waived:
            continue
        if perks_already_granted(class_id, assessment.correlation_id):
            continue
        settings = RentSettings.query.filter_by(policy_uuid=assessment.policy_uuid).first()
        seat = Seat.query.filter_by(id=assessment.seat_id, class_id=class_id).first()
        if settings is None or seat is None:
            continue
        awarded += _award_satisfaction_perks(settings, seat, assessment.correlation_id)
    return awarded


def _cycle_terms(class_id: str, cycle, current_settings: RentSettings, result) -> RentSettings | None:
    """The rent policy that governs new work against ``cycle``, or ``None``.

    A cycle carrying a ``policy_uuid`` is frozen by reference: its terms resolve
    from that exact row and MUST NOT be substituted by a newer or current one
    (DOM-OBL-001 §V.7, DOM-POL-001 §VII). When that row does not resolve, the
    cycle's terms are unknown, so no new assessment or late fee is created
    against it: the cycle is recorded on ``result.unresolved_policy_cycles``
    and logged, and the rest of the run proceeds. Billing it at the current
    terms instead would charge an amount the period never had.

    A cycle with no ``policy_uuid`` predates the frozen reference (DOM-OBL-001
    §V.7: a bill cycle *may* carry one); it has no terms of its own to honour and
    keeps the long-standing behaviour of using the class's current policy.
    """
    if not cycle.policy_uuid:
        return current_settings
    frozen = RentSettings.query.filter_by(
        policy_uuid=cycle.policy_uuid, class_id=class_id
    ).first()
    if frozen is None:
        if cycle.cycle_number not in result.unresolved_policy_cycles:
            result.unresolved_policy_cycles.append(cycle.cycle_number)
            logger.error(
                "reconcile_rent: bill cycle %s (class %s, cycle %s) names rent policy %s, "
                "which does not resolve; no new rent work is created against it",
                cycle.id, class_log_ref(class_id), cycle.cycle_number, cycle.policy_uuid,
            )
    return frozen


def _successor_terms(class_id: str, latest, current_settings: RentSettings, now) -> RentSettings:
    """The terms the successor of ``latest`` binds.

    A period binds, when issued, to the row in force at its due boundary
    (DOM-CLASS-003 §VII). A run that issues it late reads that row as it stood at
    the scheduled issue point, so a change recorded since never reaches it.
    """
    issue_at = obligations_service.get_assessment_point(latest)
    # Nothing is issued while rent is off (§IX.16): such a period is issued at
    # the first re-enablement instead.
    if not _rent_enabled_at(class_id, issue_at):
        for row in reversed(get_class_feature_history(class_id, "rent")):  # oldest first
            after = canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=row.effective_at, reference=issue_at,
            ).is_later and not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=row.effective_at, reference=now,
            ).is_later
            if after and _rent_enabled_at(class_id, row.effective_at):
                issue_at = row.effective_at
                break
    # Never older than the predecessor's terms (its own issue may have been late).
    boundary = latest.next_assessment_at
    previous = RentSettings.query.filter_by(
        policy_uuid=latest.policy_uuid, class_id=class_id
    ).first()
    if previous is not None and previous.rent_configured_at is not None:
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=previous.rent_configured_at, reference=issue_at,
        ).is_later:
            issue_at = previous.rent_configured_at
        effective = previous.rent_effective_at or previous.rent_configured_at
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=effective, reference=boundary,
        ).is_later:
            boundary = effective
    # No dated row at that instant: keep the current policy.
    return get_rent_settings(class_id, as_of=boundary, recorded_by=issue_at) or current_settings


def next_rent_charge_dates(class_id: str) -> tuple[datetime, datetime] | None:
    """Due boundaries of the first rent period not yet issued and the one after.

    ``None`` when rent is not active: no period has been billed, so there is no
    charge to defer. A period whose scheduled issue point has passed counts as
    issued even if no run has created it yet. Pure read (INV-ARC-007).
    """
    cycle = obligations_service.get_latest_bill_cycle(f"rent:{class_id}")
    settings = get_rent_settings(class_id)
    if (cycle is None or cycle.class_id != class_id or cycle.next_assessment_at is None
            or settings is None or not is_feature_enabled(class_id, "rent")):
        return None
    now = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    ctx = SimpleNamespace(class_id=class_id)

    def successor(previous):
        terms = _successor_terms(class_id, previous, settings, now)
        schedule = rent_schedule_service.resolve_cycle_schedule(
            terms, context=ctx,
            due_local_date=rent_schedule_service.local_date_of_instant(ctx, previous.next_assessment_at),
        )
        return SimpleNamespace(
            class_id=class_id, policy_uuid=terms.policy_uuid,
            next_assessment_at=schedule.next_assessment_at,
        )

    for _ in range(_MAX_CATCHUP_CYCLES):
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than",
            candidate=obligations_service.get_assessment_point(cycle), reference=now,
        ).is_later:
            return cycle.next_assessment_at, successor(cycle).next_assessment_at
        cycle = successor(cycle)
    return None


def reconcile_rent(
    request: ReconcileRentRequest,
    *,
    context: FEATContext,
) -> ReconcileRentResult:
    """Materialize the rent lifecycle up to ``reference_time_utc``. Idempotent.

    While rent is enabled: succession (advance-assessed at each period's preview
    point, and only while rent is enabled at the successor's boundary) and roster
    assessment. Whether enabled or not: everything needed to resolve surviving
    rent state — perk expiry at ended periods, perks for periods paid in advance,
    and late fees (DOM-OBL-001 §IX.16). Disabling rent never strands a debt.
    """
    class_id = request.class_id
    if not class_id:
        raise ValueError("reconcile_rent requires class_id")

    # Multi-seat balance-dependent command (DOM-LED-001 §VII, the ascending-lock
    # paragraph following INV-LED-017): acquire every affected seat anchor, in
    # ascending seat-ID order, before any class-scoped work. Every assessment,
    # late-fee, and perk-grant insert below (assess_obligation's
    # ObligationAssessment row, in particular) carries a foreign key to both a
    # seat and this class, so Postgres takes an implicit FOR KEY SHARE lock on
    # each referenced row the instant it is inserted. Without locking the whole
    # roster up front, the FIRST such insert pins a KEY SHARE on this class
    # well before every seat in the roster has been touched — the inverse of
    # ledger settlement's seat-then-class order (INV-LED-015), and the
    # production deadlock FEAT-LED-003 (the ledger settlement sweep) exists to
    # close against (#1640).
    #
    # The lock set is every seat in the class, not just the current rent
    # roster (CodeRabbit review on this PR, confirmed real by reading the
    # code): _expire_ended_period_perks -> expire_rent_perks locks each prior
    # cycle's HALL_PASS perk holder by seat id (app/services/
    # entitlement_service.py), and _grant_period_start_perks reads/touches the
    # seat on each current-cycle assessment — both working from historical
    # RENT assessments (get_assessments_for_bill_cycle), which can include a
    # seat no longer in _rent_roster (unclaimed since, or since exempted).
    # Such a seat can carry a lower id than a seat still on the active roster,
    # so locking only the roster can still let the later, unlocked touch pin
    # this class's implicit lock before that seat is held — the same
    # circular wait this fix otherwise closes. Every seat this function can
    # touch is guaranteed to belong to this class (multi-tenancy scoping), so
    # locking the whole class roster, not just the rent-liable subset, is the
    # simplest set provably wide enough.
    #
    # Residual, accepted risk: this lock is a snapshot at entry. A seat
    # claimed into the class after this point, within this same run, is not
    # in the locked set; if later re-queried (_rent_roster is re-read inside
    # _assess_cycle/_assess_late_fees) and then inserted into class-scoped
    # work, it is touched without the ascending-lock protection. The failure
    # mode is a Postgres-detected deadlock aborting one of the two
    # transactions, not data corruption or a stuck lock, and the next
    # scheduled reconciliation run catches the seat up normally.
    lock_ledger_seats(class_id, [seat.id for seat in Seat.query.filter_by(class_id=class_id).all()])

    # A supplied reference_time_utc is validated (aware) and normalized to UTC;
    # without one, the resolver's clock supplies "now".
    now = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        reference_time_utc=request.reference_time_utc,
    ).canonical_now_utc
    enabled = is_feature_enabled(class_id, "rent")

    # The current policy: the terms of a first cycle, which has no scheduled issue
    # point, and of cycles carrying no `policy_uuid`. Every successor takes the
    # terms of its own issue point (`_successor_terms`) and freezes that
    # `policy_uuid` onto itself (DOM-POL-001 §VI.1, §VII).
    settings = get_rent_settings(class_id)
    if settings is None:
        return ReconcileRentResult(reason="NO_SETTINGS" if enabled else "RENT_DISABLED")

    # Lightweight resolver context: the temporal resolver only reads .class_id.
    ctx = SimpleNamespace(class_id=class_id)
    internal_ref_cycle = f"rent:{class_id}"

    result = ReconcileRentResult(reason="NOOP" if enabled else "RENT_DISABLED")

    # Command identity for each succession this run requests. A caller-supplied
    # key names the run; otherwise the run is identified by its class and the
    # reference instant it reconciles to, so a retry of the same run replays
    # rather than racing itself. Each succession step appends the cycle it was
    # evaluated against, which keeps distinct steps of one run distinct commands.
    run_identity = request.idempotency_key or f"rent-reconcile:{class_id}:{now.isoformat()}"

    teacher_seat = {}

    def actor_seat_id():
        if "id" not in teacher_seat:
            teacher_seat["id"] = resolve_teacher_seat_for_class(class_id).id
        return teacher_seat["id"]

    # Succession, repeated while Obligations says the lineage is due. Eligibility
    # is the domain's determination (DOM-OBL-001 §V.7); this loop only asks. The
    # first cycle is not a separate command: an EMPTY lineage is succeeded to 1.
    iterations = 0
    created_cycles = []
    while enabled:
        eligibility, latest = obligations_service.get_succession_eligibility(
            class_id, internal_ref_cycle, reference_time_utc=now
        )
        if eligibility not in (SuccessionEligibility.EMPTY, SuccessionEligibility.DUE):
            break
        if latest is not None:
            iterations += 1
            if iterations > _MAX_CATCHUP_CYCLES:
                result.reason = "CATCHUP_BOUND_EXCEEDED"
                break

        if latest is None:
            terms = settings
            due_local = rent_schedule_service.first_due_local_date(
                terms, context=ctx, reference_time_utc=now
            )
        else:
            terms = _successor_terms(class_id, latest, settings, now)
            # Successor due date is the class-local date of the resolved next_assessment_at.
            due_local = rent_schedule_service.local_date_of_instant(
                ctx, latest.next_assessment_at
            )
        schedule = rent_schedule_service.resolve_cycle_schedule(
            terms, due_local_date=due_local, context=ctx
        )
        # No period is scheduled that a recorded disablement prevents (§IX.15).
        if _rent_disabled_for_period(class_id, schedule.cycle_boundary_at, now):
            break
        evaluated_against = latest.cycle_number if latest is not None else 0
        new_cycle = schedule_next_bill_cycle(
            ScheduleNextBillCycleRequest(
                class_id=class_id,
                internal_ref=internal_ref_cycle,
                cycle_boundary_at=schedule.cycle_boundary_at,
                next_assessment_at=schedule.next_assessment_at,
                grace_boundary_at=schedule.grace_boundary_at,
                policy_uuid=terms.policy_uuid,
                idempotency_key=f"{run_identity}:after:{evaluated_against}",
                reference_time_utc=now,
            ),
            context=None,
        )
        result.cycles_created.append(new_cycle.cycle_number)
        created_cycles.append(new_cycle)
        if latest is None:
            result.reason = "CREATED_INITIAL"
        elif result.reason == "NOOP":
            result.reason = "ADVANCED"

    current = obligations_service.get_current_bill_cycle(
        class_id, internal_ref_cycle, reference_time_utc=now
    )
    latest = obligations_service.get_latest_bill_cycle(internal_ref_cycle)
    upcoming = (
        latest
        if latest is not None
        and latest.next_assessment_at is not None
        and (current is None or latest.id != current.id)
        and canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=latest.cycle_boundary_at, reference=now).is_later
        else None
    )

    # Roster assessment against the current cycle, and against the upcoming one
    # once it has been advance-assessed (operator report, 2026-09-22): the frozen
    # policy_uuid fixes a cycle's TERMS, never its ROSTER. A seat claimed later is
    # picked up on the next run, never retroactively against a period that has
    # already ended. Idempotent per (seat, cycle). New assessment is new work, so
    # it happens only while rent is enabled.
    if enabled:
        # Catch-up (DOM-OBL-001 §VII.2: a late helper's next run processes the
        # due cycle). When runs were missed, succession above creates every
        # missed cycle, and those whose periods have already ended are neither
        # current nor upcoming. Each is billed as the on-time run would have
        # billed it: on its own frozen terms, due at its own boundary (§VIII),
        # to the seats an on-time run reached while the period was open (claimed
        # before it ended, with rent enabled at some point after the claim:
        # §IX.16), and not at all for a period that began while rent was
        # disabled or not yet enabled (§IX.15).
        open_cycle_ids = {cycle.id for cycle in (current, upcoming) if cycle is not None}
        for cycle in created_cycles:
            if cycle.id in open_cycle_ids:
                continue
            if not _rent_enabled_at(class_id, cycle.cycle_boundary_at):
                continue
            cycle_settings = _cycle_terms(class_id, cycle, settings, result)
            if cycle_settings is None:
                continue
            result.assessments_created += _assess_cycle(
                cycle_settings, class_id, cycle, ended_period=True
            )

        for cycle in (current, upcoming):
            if cycle is None:
                continue
            # A seat claimed mid-period is billed on the period's own terms. The
            # policy saved since then governs the first period not yet issued,
            # never one already issued (DOM-CLASS-003 §VII, DOM-POL-001 §VII).
            cycle_settings = _cycle_terms(class_id, cycle, settings, result)
            if cycle_settings is None:
                continue
            backfilled = _assess_cycle(cycle_settings, class_id, cycle)
            result.assessments_created += backfilled
            if backfilled and result.reason == "NOOP":
                result.reason = "ROSTER_BACKFILLED"

    # Surviving-state work runs whether or not rent is enabled (§IX.16).
    result.perks_expired += _expire_ended_period_perks(class_id, now, actor_seat_id)
    if current is not None:
        _grant_period_start_perks(class_id, current)

    # Late-fee accrual: assess penalties on any cycle whose grace boundary has
    # lapsed while its rent is still unsatisfied. Runs over every cycle (not just
    # the current one) so arrears from prior cycles continue to accrue penalties,
    # and is fully idempotent (each late fee has a deterministic correlation).
    # Each bill's late fees follow the policy frozen on its own cycle, never the
    # class's current policy (DOM-POL-001 §VII; INV-CORE-000 non-retroactivity).
    for cycle in obligations_service.get_bill_cycles_for_internal_ref(internal_ref_cycle):
        cycle_settings = _cycle_terms(class_id, cycle, settings, result)
        if cycle_settings is None:
            continue
        result.late_fees_created += _assess_late_fees(cycle_settings, class_id, cycle, now)

    if result.late_fees_created and result.reason in ("NOOP",):
        result.reason = "LATE_FEES_ASSESSED"

    return result


@requires_feat_context("FEAT-OBL-002")
def execute_reconcile_rent(
    class_id: str,
    *,
    reference_time_utc: datetime | None = None,
    idempotency_key: str | None = None,
) -> ReconcileRentResult:
    """Public FEAT interface for rent reconciliation.

    Callable from the scheduled reconciliation path and from tests. Idempotent:
    re-running produces no duplicate cycles, assessments, or expiry events.
    """
    request = ReconcileRentRequest(
        class_id=class_id,
        reference_time_utc=reference_time_utc,
        idempotency_key=idempotency_key,
    )
    return reconcile_rent(request, context=None)
