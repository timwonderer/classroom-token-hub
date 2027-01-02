"""
Obligation View Models — Cross-Domain Composition

Derives presentation-ready obligation status by composing:
- Obligations domain: PAYMENT event references (ledger_transaction_id)
- Ledger domain: authoritative Transaction amounts
- Per DOM-OBL-001 §VIII: paid_amount = sum(Ledger amounts from PAYMENT events)

This is NOT a domain service. It is a composition layer that joins two
authoritative sources for presentation/read-model use.

Routes and templates call this layer to build complete obligation views.
Obligations and Ledger services remain isolated and own their own facts.
"""

from __future__ import annotations

from decimal import Decimal
from dataclasses import dataclass, field, replace
from datetime import datetime
from types import SimpleNamespace

from app.extensions import db
from app.models import ObligationAssessment, Transaction, BillCycle, Seat, ClassEconomy, IdentityProfile, RentSettings
from app.utils.temporal_display import format_date, format_local_date, format_timestamp
from app.services import obligations_service
from app.services.insurance_coverage_service import premium_lineage_ref
from app.utils.economy_policy import frequency_label
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


def get_total_paid_for_obligation(
    correlation_id: str,
    class_id: str,
) -> Decimal:
    """Total applied to one obligation, from the canonical Obligations state.

    Returns 0.00 if the obligation is not found in ``class_id``.
    """
    from app.services import obligations_service

    state = obligations_service.get_obligation_state(correlation_id)
    if state is None or state.class_id != class_id:
        return Decimal('0.00')
    return state.satisfied_amount


# ============================================================================
# Generic Obligation View Models (Any obligation_type: RENT, INSURANCE_PREMIUM, etc.)
# ============================================================================

@dataclass(frozen=True)
class StudentObligationView:
    """Generic student view of any obligation type (RENT, INSURANCE_PREMIUM, FINE, FEE, etc.).

    Answers: "What does this student owe right now, how much have they satisfied,
    when do they move to the next cycle?"

    All fields are derived from obligation_service facts + bill_cycles + ClassConfig.
    Phase 6-7 VERIFIED: All template access goes through view.* namespace only.
    """

    obligation_type: str
    seat_id: int
    class_id: str
    current_block: str  # Period identifier (e.g., 'A', 'B', or class-level identifier)

    # Current period (OWE phase) — Primary status dict
    current_period: dict  # {due_date, grace_end, amount_due, amount_paid, amount_waived, balance, is_paid, is_waived, is_past_due, is_preview, days_until_due, days_overdue, is_late, rent_is_active, total_due, remaining_amount}

    # Period status by block/identifier — keyed dict for multi-period access
    period_status: dict  # {block_id: {same fields as current_period}}

    # Prior obligations (arrears)
    prior_obligations: list  # [{period, amount, status, due_date, is_past_due}]

    # Ledger history (payment/waiver events)
    payment_history: list  # [{date, amount, type, status, correlation_id}]

    # Active waivers for this obligation type
    active_waivers: list  # List of waiver events

    # Computed totals
    totals: dict  # {total_owed, total_paid_all_time, total_waived}

    # Configuration (from ClassConfig, not domain-specific settings)
    settings: dict  # {amount_expected, late_fee, grace_period_days, frequency}

    # Status counts for display (e.g., rent_status_counts)
    status_counts: dict  # {SATISFIED, OUTSTANDING, PAST_DUE}

    # Related LATE_FEE obligations (RENT views only). Each late fee is its OWN
    # immutable obligation with its OWN correlation, linked to the rent it arose
    # from via source_correlation_id. Surfaced as a SEPARATE grouped list — never
    # folded into the rent principal's remaining balance.
    # [{correlation_id, source_correlation_id, amount_due, amount_paid,
    #   remaining_amount, is_paid, is_past_due, due_date}]
    late_fees: list = field(default_factory=list)
    late_fees_total_due: Decimal = Decimal('0.00')  # sum of outstanding late-fee balances

    # Phase 1 display formatting (audit violations: student_rent.html line 142)
    display_current_due_date: str | None = None  # Pre-formatted as "%B %d, %Y" or None
    display_amount_due: str | None = None  # Pre-formatted as "$X.XX"
    display_amount_assessed: str | None = None  # Rent plus its assessed late fees
    display_amount_waived: str | None = None
    display_amount_paid: str | None = None  # Pre-formatted as "$X.XX"
    display_remaining_amount: str | None = None  # Pre-formatted as "$X.XX"


@dataclass(frozen=True)
class ClassObligationSummary:
    """Generic teacher view: status of all students in one class for one obligation type.

    Answers: "Which students OWE, which have SATISFIED, which have MOVED ON?"
    """

    class_id: str
    obligation_type: str
    summary_date: datetime

    # Roll-up counts
    status_breakdown: dict  # {up_to_date, outstanding, past_due_grace, past_due_overdue}

    # Per-student summary
    student_rows: list  # [{seat_id, public_id, student_name, status, due_date, amount_due, amount_paid, balance, days_overdue, is_waived}]

    # Phase 1 display formatting (audit violations: admin_rent_settings.html lines 178, 191)
    display_total_paid: str = "$0.00"  # Pre-formatted sum of all payments
    display_total_unpaid: str = "$0.00"  # Pre-formatted sum of all outstanding
    current_student_count: int = 0  # Count of students current on rent (up_to_date + outstanding)
    behind_student_count: int = 0  # Count of students behind on rent (past_due_grace + past_due_overdue)


def bill_presentation(status: dict, noun: str, past_due_text: str = "Past due, no late fee yet") -> dict:
    """How a bill's state is shown to a student: the one rule rent and premiums share.

    ``tone`` and ``icon`` are for ``ui.badge``; a settled or past-due bill uses the
    colour and icon ``ui.STATUSES`` gives that status.
    """
    days = status.get('days_until_due')
    if status['is_paid'] and status.get('is_waived'):
        tone, header, icon, text = "neutral", "bg-light text-dark", "money_off", "Waived"
    elif status['is_paid']:
        tone, header, icon, text = "success", "bg-success text-white", "check_circle", "Paid"
    elif status.get('is_late'):
        tone, header, icon, text = "danger", "bg-dark text-white", "cancel", "Past due, pay now"
    elif status['is_past_due']:
        tone, header, icon, text = "danger", "bg-danger text-white", "error", past_due_text
    elif not status['rent_is_active']:
        tone, header, icon, text = "primary", "bg-primary text-white", "info", f"No {noun.lower()} is due yet"
    elif days is None:
        tone, header, icon, text = "warning", "bg-warning text-dark", "calendar_today", "Upcoming - Not Yet Paid"
    elif days < 3:
        tone, header, icon, text = "danger", "bg-danger text-white", "warning", "Due, pay soon"
    elif days <= 7:
        tone, header, icon, text = "danger", "bg-danger-subtle text-danger", "schedule", f"{noun} due in {days} days"
    else:
        tone, header, icon, text = "warning", "bg-warning text-dark", "calendar_today", f"{noun} will be due in {days} days"
    border = {"neutral": "", "danger": "border-danger"}.get(tone, f"border-{tone}")
    if status.get('is_late') and not status['is_paid']:
        border = "border-dark"
    return {'tone': tone, 'card_border': border, 'header_class': header, 'icon': icon, 'text': text}


def _days_until(class_id: str, now_utc, due_date) -> int:
    """Whole days left before ``due_date``; zero once it has arrived."""
    ctx = SimpleNamespace(class_id=class_id)
    if not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
        primitive="later_than", candidate=due_date, reference=now_utc,
    ).is_later:
        return 0
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
        primitive="time_until", reference_time_utc=now_utc, target=due_date,
    ).remaining_seconds // 86400


def build_premium_bill_status(class_id: str, entitlement_id: str) -> dict:
    """The premium owed next on a coverage, shaped like the rent bill's current period.

    "Next" is the default payment target (DOM-OBL-001 §VIII). As with a rent
    bill, an assessed and unpaid premium is payable, before or after it is due
    (FEAT-STOR-007 §V).
    """
    state = obligations_service.get_default_payment_target(class_id, premium_lineage_ref(entitlement_id))
    status = {
        'is_paid': state is None, 'is_waived': False, 'is_late': False, 'is_past_due': False,
        'rent_is_active': True, 'days_until_due': None,
        'amount_due': None, 'due_date_display': None,
    }
    if state is not None:
        ctx = SimpleNamespace(class_id=class_id)
        now_utc = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx, primitive="current_time",
        ).canonical_now_utc
        past_due = obligations_service.is_obligation_past_due(state)
        status.update(
            is_past_due=past_due,
            days_until_due=None if past_due else _days_until(class_id, now_utc, state.due_at),
            amount_due=state.remaining_amount,
            due_date_display=format_date(ctx, state.due_at),
        )
    status['group_is_paid'] = status['is_paid']
    status['presentation'] = bill_presentation(status, "Premium", past_due_text="Past due, pay now")
    return status


def build_past_due_notices(class_id: str, seat_id: int) -> list[dict]:
    """What the seat owes that is past due, one entry per obligation lineage.

    A late fee belongs to the bill it arose from (DOM-OBL-001 §IX.8), so both are
    one amount. Nothing here is specific to an obligation type.
    """
    ctx = SimpleNamespace(class_id=class_id)
    with obligations_service.class_obligation_snapshot(class_id) as snapshot:
        bills: dict[str, list] = {}
        for correlation_id, assessment in snapshot.assessment.items():
            if assessment.seat_id != seat_id:
                continue
            state = obligations_service.get_obligation_state(correlation_id)
            if state is not None and state.is_outstanding:
                bills.setdefault(assessment.source_correlation_id or correlation_id, []).append(state)

        notices: dict[tuple, dict] = {}
        for bill_id, states in bills.items():
            past_due = [s.due_at for s in states if obligations_service.is_obligation_past_due(s)]
            if not past_due:
                continue
            root = snapshot.assessment[bill_id]
            notice = notices.setdefault((root.obligation_type, root.internal_ref), {
                'obligation_type': root.obligation_type, 'internal_ref': root.internal_ref,
                'policy_uuid': root.policy_uuid, 'amount': Decimal('0.00'), 'due_at': min(past_due),
            })
            notice['amount'] += sum((s.remaining_amount for s in states), Decimal('0.00'))
            notice['due_at'] = min(notice['due_at'], *past_due)

    return [
        {**n, 'due_date_display': format_date(ctx, n['due_at'])}
        for n in sorted(notices.values(), key=lambda n: (n['due_at'], n['internal_ref']))
    ]


def build_rent_policy_projection(
    settings: RentSettings | None,
    *,
    class_id: str,
    due_date,
    grace_boundary_at,
    now_utc: datetime,
    total_paid: Decimal = Decimal('0.00'),
    has_waiver: bool = False,
    late_fee_due: Decimal = Decimal('0.00'),
) -> dict:
    """Compute the rent projection the student view shows for one bill.

    ``grace_boundary_at`` is the cycle's persisted boundary. The fee instant comes
    from ``obligations_service.late_fee_after``, the same one ``reconcile_rent_feat``
    charges after, so the page cannot disagree with when the fee is charged. It is
    never re-derived from ``grace_period_days``: counting 24-hour days from a
    class-local midnight lands at 23:00 the day before once a DST fall-back
    intervenes, and a later settings change must not move an already
    materialized boundary (INV-CORE-000). ``None`` means the cycle has no grace
    boundary, so reconciliation never charges a late fee and the bill is never
    late.
    """
    amount_due = Decimal(str(settings.rent_amount)) if settings and settings.rent_amount is not None else Decimal('0.00')
    grace_end = obligations_service.late_fee_after(class_id, grace_boundary_at)
    past_grace = bool(grace_end) and canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="later_than",
        candidate=now_utc,
        reference=grace_end,
    ).is_later
    # DOM-OBL-001 §VIII: paid in full or waived is SATISFIED. A bill is one
    # amount, so an assessed late fee still owed (``late_fee_due``) keeps it open.
    principal_settled = has_waiver or (total_paid >= amount_due)
    is_satisfied = principal_settled and late_fee_due <= Decimal('0.00')
    # ``late_fee``/``total_due`` project the fee for display; what was actually
    # charged is its own assessment.
    late_fee = Decimal('0.00')
    if past_grace and not principal_settled:
        late_fee = Decimal(str(settings.late_penalty_amount)) if settings and settings.late_penalty_amount is not None else Decimal('0.00')
    total_due = amount_due + late_fee
    remaining_amount = Decimal('0.00') if principal_settled else amount_due - total_paid
    # Past due once the due date has ended (§VIII); "late" once grace has ended.
    due_is_later, due_has_passed = False, False
    if due_date:
        due_is_later = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="later_than",
            candidate=due_date,
            reference=now_utc,
        ).is_later
        due_has_passed = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="later_than",
            candidate=now_utc,
            reference=obligations_service.past_due_after(class_id, due_date),
        ).is_later
    is_past_due = (not is_satisfied) and due_has_passed
    is_late = (not is_satisfied) and past_grace
    is_preview = (not is_satisfied) and due_is_later
    return {
        'amount_due': amount_due,
        'grace_end': grace_end,
        'late_fee': late_fee,
        'total_due': total_due,
        'remaining_amount': remaining_amount,
        'is_satisfied': is_satisfied,
        'is_past_due': is_past_due,
        'is_late': is_late,
        'is_preview': is_preview,
        'is_preview_period': is_preview,
    }


def _resolve_rent_settings_for_policy_uuid(policy_uuid: str | None) -> RentSettings | None:
    return obligations_service.get_rent_settings_for_policy_uuid(policy_uuid)


def _build_late_fee_rows(seat_id: int, class_id: str, now_utc) -> tuple[list, Decimal]:
    """Compose the seat's LATE_FEE obligations as a SEPARATE grouped list.

    Each late fee is its own immutable obligation with its own correlation and a
    lawful ``source_correlation_id`` back to the rent it arose from. Amounts are
    resolved authoritatively (penalty amount from policy) and paid magnitude is
    the sum of PAYMENT ledger magnitudes — never folded into the rent principal.

    Returns (rows, total_outstanding_balance).
    """
    from app.services import obligations_service

    fee_assessments = obligations_service.get_assessment_events_for_seat_class(
        seat_id=seat_id,
        class_id=class_id,
        obligation_type='LATE_FEE',
    )
    fee_assessment_events = [a for a in fee_assessments if a.event_type == 'ASSESSMENT']

    rows: list = []
    total_outstanding = Decimal('0.00')
    for assessment in fee_assessment_events:
        state = obligations_service.get_obligation_state(assessment.correlation_id)
        amount_due = state.assessed_amount
        amount_paid = state.satisfied_amount
        is_paid = state.is_satisfied
        remaining = state.remaining_amount
        due_date = state.due_at
        is_past_due = obligations_service.is_obligation_past_due(
            state, reference_time_utc=now_utc
        )

        if not is_paid:
            total_outstanding += remaining

        rows.append({
            'correlation_id': assessment.correlation_id,
            'source_correlation_id': assessment.source_correlation_id,
            'amount_due': amount_due,
            'amount_paid': amount_paid,
            'amount_waived': state.waived_amount,
            'remaining_amount': remaining,
            'is_paid': is_paid,
            'is_past_due': is_past_due,
            'due_date': due_date,
        })

    # Oldest first for a stable, chronological display.
    rows.sort(key=lambda r: (r['due_date'] is None, r['due_date']))
    return rows, total_outstanding


def build_empty_student_obligation_view(
    seat_id: int,
    class_id: str,
    obligation_type: str,
    current_block: str = 'A',
    rent_settings=None,
    upcoming_due_date=None,
) -> StudentObligationView:
    """Return a valid empty view for surfaces that need to render a no-assessment state.

    With ``rent_settings``, the view carries the class's rent terms (amount,
    grace, cadence) so a student with no bill yet sees what rent will be, not
    zeros. Nothing is owed: no bill exists until the period is assessed.
    """
    amount = (
        Decimal(str(rent_settings.rent_amount))
        if rent_settings is not None and rent_settings.rent_amount is not None
        else Decimal('0.00')
    )
    return StudentObligationView(
        obligation_type=obligation_type,
        seat_id=seat_id,
        class_id=class_id,
        current_block=current_block,
        current_period={
            'due_date': upcoming_due_date,
            'grace_end': None,
            'amount_due': amount,
            'amount_paid': Decimal('0.00'),
            'amount_waived': False,
            'balance': Decimal('0.00'),
            'remaining_amount': Decimal('0.00'),
            'total_paid': Decimal('0.00'),
            'total_due': Decimal('0.00'),
            'is_paid': False,
            'is_waived': False,
            'is_past_due': False,
            'is_late': False,
            'is_preview': False,
            'is_preview_period': False,
            'rent_is_active': False,
            'days_until_due': None,
            'days_overdue': None,
        },
        period_status={},
        prior_obligations=[],
        payment_history=[],
        active_waivers=[],
        totals={
            'total_owed': Decimal('0.00'),
            'total_paid_all_time': Decimal('0.00'),
            'total_waived': 0,
        },
        settings={
            'amount_expected': amount,
            'late_fee': (
                Decimal(str(rent_settings.late_penalty_amount))
                if rent_settings is not None and rent_settings.late_penalty_amount is not None
                else None
            ),
            'grace_period_days': rent_settings.grace_period_days if rent_settings is not None else 0,
            'frequency': rent_settings.frequency_type if rent_settings is not None else 'monthly',
            'frequency_type': rent_settings.frequency_type if rent_settings is not None else 'monthly',
            'allow_incremental_payment': bool(rent_settings.allow_incremental_payment) if rent_settings is not None else False,
            'custom_frequency_value': rent_settings.custom_frequency_value if rent_settings is not None else None,
            'custom_frequency_unit': rent_settings.custom_frequency_unit if rent_settings is not None else None,
        },
        status_counts={'SATISFIED': 0, 'OUTSTANDING': 0, 'PAST_DUE': 0},
    )


def _select_current_assessment(class_id, assessment_events, late_fee_sources_due, obligations_service, now_utc):
    """The bill a student is shown first; see ``build_student_obligation_view``."""
    if not assessment_events:
        return None

    def due_at(assessment):
        cycle = db.session.get(BillCycle, assessment.bill_cycle_id) if assessment.bill_cycle_id else None
        return (cycle.cycle_boundary_at if cycle else None) or assessment.timestamp

    owing = []
    for assessment in assessment_events:
        state = obligations_service.get_obligation_state(assessment.correlation_id)
        if (state is not None and state.is_outstanding) or assessment.correlation_id in late_fee_sources_due:
            owing.append(assessment)
    if owing:
        return min(owing, key=due_at)

    latest = assessment_events[-1]
    latest_cycle = db.session.get(BillCycle, latest.bill_cycle_id) if latest.bill_cycle_id else None
    if latest_cycle is not None:
        current_cycle = obligations_service.get_current_bill_cycle(
            class_id, latest_cycle.internal_ref, reference_time_utc=now_utc
        )
        if current_cycle is not None:
            for assessment in assessment_events:
                if assessment.bill_cycle_id == current_cycle.id:
                    return assessment
    return latest


def build_student_obligation_view(
    seat_id: int,
    class_id: str,
    obligation_type: str,
    current_block: str = 'A',  # Period identifier
    *,
    reference_time_utc: datetime | None = None,
) -> StudentObligationView | None:
    """
    Construct a complete obligation view for one student, any obligation type.

    Composes:
    - All assessments for this (seat, class, obligation_type)
    - Satisfaction events (PAYMENT, WAIVED)
    - Bill cycles for temporal boundaries
    - ClassConfig for grace_period
    - Ledger for authoritative payment amounts

    ``reference_time_utc`` is the evaluation instant ("now"); omitted, the
    resolver reads the clock. Tests inject it (SPEC-TIME-001 §XII).

    Returns None if no assessments found.
    """
    from app.services import obligations_service

    # Step 1: Get class-scoped rent settings for the shared rent projection
    class_econ = db.session.query(ClassEconomy).filter_by(class_id=class_id).first()
    if not class_econ:
        return None

    # Canonical class-local "now" (SPEC-TIME-001). Resolved once and reused for
    # every temporal derivation below (projection, days-until-due, days-overdue)
    # so the view is internally consistent and free of raw datetime.now() reads.
    now_utc = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc

    # Step 2: Get all assessments for this (seat, class, obligation_type)
    assessments = obligations_service.get_assessment_events_for_seat_class(
        seat_id=seat_id,
        class_id=class_id,
        obligation_type=obligation_type,
    )

    if not assessments:
        return None

    # Step 3: Separate into ASSESSMENT and (PAYMENT/WAIVED) events. A withdrawn
    # assessment never became owed (DOM-OBL-001 §V.8) and is not shown as a bill.
    assessment_events = [
        a for a in assessments
        if a.event_type == 'ASSESSMENT'
        and obligations_service.get_withdrawal_event(a.correlation_id) is None
    ]
    if not assessment_events:
        return None

    # Step 4: Process each assessment to derive satisfaction
    current_period = {}
    period_status = {}
    prior_obligations = []
    payment_history_all = []
    active_waivers = []
    total_paid_all_time = Decimal('0.00')
    total_waived_count = 0
    status_counts = {'SATISFIED': 0, 'OUTSTANDING': 0, 'PAST_DUE': 0}

    # The bill the student sees and pays first. Under advance assessment the
    # newest bill can be next period's, issued during the preview window, so
    # "newest" would hide an older unpaid bill (DOM-OBL-001 §V.7: latest is not
    # current). Show the oldest bill with anything still owing (its rent or its
    # late fees), matching the default payment target (§VIII); with nothing
    # owing, the bill for the period in effect now; failing that, the newest.
    fee_rows, late_fees_total_due = [], Decimal('0.00')
    if obligation_type == 'RENT':
        fee_rows, late_fees_total_due = _build_late_fee_rows(seat_id, class_id, now_utc)
    late_fee_sources_due = {
        row.get('source_correlation_id') for row in fee_rows if not row['is_paid']
    }
    current_assessment = _select_current_assessment(
        class_id, assessment_events, late_fee_sources_due, obligations_service, now_utc
    )
    current_rent_settings = None
    if current_assessment and current_assessment.bill_cycle:
        current_rent_settings = _resolve_rent_settings_for_policy_uuid(current_assessment.bill_cycle.policy_uuid)

    for idx, assessment in enumerate(assessment_events):
        # Paid / waived come from the canonical Obligations state (DOM-OBL-001
        # §VIII); the event walk below only lists history rows for display.
        state = obligations_service.get_obligation_state(assessment.correlation_id)
        total_paid = state.satisfied_amount
        has_waiver = state.is_waived

        for event in obligations_service.get_satisfaction_events(assessment.correlation_id):
            if event.event_type == 'PAYMENT':
                paid_magnitude = obligations_service.payment_event_magnitude(event)
                if paid_magnitude > Decimal('0.00'):
                    payment_history_all.append({
                        'date': event.timestamp,
                        'amount': paid_magnitude,
                        'type': 'PAYMENT',
                        'status': 'completed',
                        'correlation_id': assessment.correlation_id,
                    })
            elif event.event_type == 'WAIVED':
                total_waived_count += 1
                active_waivers.append(event)
                payment_history_all.append({
                    'date': event.timestamp,
                    'amount': Decimal('0.00'),
                    'type': 'WAIVED',
                    'status': 'completed',
                    'correlation_id': assessment.correlation_id,
                })

        total_paid_all_time += total_paid

        # Get bill_cycle for this assessment to find due_date
        bill_cycle = None
        if assessment.bill_cycle_id:
            bill_cycle = db.session.get(BillCycle, assessment.bill_cycle_id)

        # THIS obligation's due date is the cycle's own boundary (cycle_boundary_at),
        # NOT next_assessment_at (which is when the *next* cycle assesses). Using the
        # next cycle's date here made an already-past-due obligation render as a future
        # "preview / not yet due" period and suppressed the Pay action.
        due_date = bill_cycle.cycle_boundary_at if bill_cycle else assessment.timestamp
        # Honor the cycle's persisted grace boundary (materialized at cycle creation)
        # so a later settings change cannot retroactively move it (INV-CORE-000).
        grace_boundary = getattr(bill_cycle, 'grace_boundary_at', None) if bill_cycle else None
        rent_settings = _resolve_rent_settings_for_policy_uuid(getattr(bill_cycle, 'policy_uuid', None))
        projection = build_rent_policy_projection(
            rent_settings if obligation_type == 'RENT' else None,
            class_id=class_id,
            due_date=due_date,
            grace_boundary_at=grace_boundary,
            now_utc=now_utc,
            total_paid=total_paid,
            has_waiver=has_waiver,
            late_fee_due=sum(
                (row['remaining_amount'] for row in fee_rows
                 if not row['is_paid'] and row['source_correlation_id'] == assessment.correlation_id),
                Decimal('0.00'),
            ),
        )
        amount_due = projection['amount_due'] if obligation_type == 'RENT' else Decimal('0.00')
        grace_end = projection['grace_end']
        late_fee = projection['late_fee']
        remaining_amount = projection['remaining_amount']
        is_satisfied = projection['is_satisfied']
        is_past_due = projection['is_past_due']
        is_late = projection['is_late']
        is_preview = projection['is_preview']
        balance = (amount_due + late_fee) - total_paid if obligation_type == 'RENT' else (Decimal('0.00') - total_paid)

        # Update status counts
        if is_satisfied:
            status_counts['SATISFIED'] += 1
        elif is_past_due:
            status_counts['PAST_DUE'] += 1
        else:
            status_counts['OUTSTANDING'] += 1

        # Whole elapsed days, measured by the resolver (is_preview / is_past_due
        # already establish the sign, so neither measurement can go negative).
        # Zero on the due date itself: due, and not yet past due.
        days_until_due = (
            None if not due_date or is_satisfied or is_past_due
            else _days_until(class_id, now_utc, due_date)
        )

        days_overdue = None
        if is_late and grace_end:
            days_overdue = canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=SimpleNamespace(class_id=class_id),
                primitive="time_since",
                reference_time_utc=now_utc,
                start=grace_end,
            ).elapsed_seconds // 86400

        # The last class day a payment avoids the late fee: the fee is charged
        # once grace_end (00:00 of the following class day) has passed, so
        # "pay by" is the day before it, not grace_end's own date.
        grace_last_day = None
        if grace_end:
            grace_last_day = obligations_service.last_class_day_before(class_id, grace_end)

        period_info = {
            'correlation_id': assessment.correlation_id,
            'due_date': due_date,
            'grace_end': grace_end,
            'grace_last_day': grace_last_day,
            'amount_due': amount_due,
            'amount_paid': total_paid,
            'amount_waived': has_waiver,
            'assessed_amount': state.assessed_amount,
            'waived_amount': state.waived_amount,
            'balance': balance,
            'remaining_amount': remaining_amount,
            'total_paid': total_paid,
            'total_due': amount_due + late_fee if obligation_type == 'RENT' else amount_due,  # Alias for template compatibility
            'is_paid': is_satisfied,
            'is_waived': has_waiver,
            'is_past_due': is_past_due,
            'is_late': is_late,  # past grace: the late fee applies
            'is_preview': is_preview,
            'is_preview_period': is_preview,  # Alias for template
            # An issued bill is payable, including one issued ahead of its
            # period during the preview window (DOM-OBL-001 §V.7).
            'rent_is_active': True,
            'days_until_due': days_until_due,
            'days_overdue': days_overdue,
            'late_fee': late_fee,
        }

        # If this is the current assessment, set as current_period
        if assessment == current_assessment:
            current_period = period_info
            # Add current period to period_status keyed by current_block
            period_status[current_block] = period_info
        else:
            # Prior obligation
            prior_obligations.append({
                # Month of the class-local date, not of the UTC timestamp.
                'period': (
                    canonical_temporal_resolver(
                        CLASS_LEVEL_EVALUATION,
                        canonical_execution_context=SimpleNamespace(class_id=class_id),
                        primitive="current_evaluation_day",
                        reference_time_utc=assessment.timestamp,
                    ).evaluation_date.strftime('%B %Y')
                    if assessment.timestamp else 'Unknown'
                ),
                'amount': amount_due,
                'status': 'waived' if has_waiver else ('paid' if period_info['is_paid'] else 'outstanding'),
                'due_date': due_date,
                'is_past_due': is_past_due,
            })

    # Sort payment_history by date descending
    payment_history_all.sort(key=lambda x: x['date'], reverse=True)

    # Build settings dict (from ClassConfig, not rent/insurance settings)
    settings = {
        'amount_expected': (
            Decimal(str(current_rent_settings.rent_amount))
            if obligation_type == 'RENT' and current_rent_settings and current_rent_settings.rent_amount is not None
            else Decimal('0.00')
        ),
        'late_fee': Decimal(str(current_rent_settings.late_penalty_amount)) if current_rent_settings and current_rent_settings.late_penalty_amount is not None else None,
        'grace_period_days': current_rent_settings.grace_period_days if current_rent_settings else 0,
        'frequency': current_rent_settings.frequency_type if current_rent_settings else 'monthly',
        'frequency_type': current_rent_settings.frequency_type if current_rent_settings else 'monthly',
        'allow_incremental_payment': bool(current_rent_settings.allow_incremental_payment) if current_rent_settings else False,
        'custom_frequency_value': current_rent_settings.custom_frequency_value if current_rent_settings else None,
        'custom_frequency_unit': current_rent_settings.custom_frequency_unit if current_rent_settings else None,
    }

    # Compute totals
    total_owed = Decimal('0.00')
    if current_period:
        total_owed += current_period.get('balance', Decimal('0.00'))
    for prior in prior_obligations:
        if prior['status'] == 'outstanding':
            total_owed += prior['amount']

    totals = {
        'total_owed': total_owed,
        'total_paid_all_time': total_paid_all_time,
        'total_waived': total_waived_count,
    }

    # Related late fees (RENT views only). Each late fee is its own obligation;
    # they are grouped to their originating rent BILL via the lawful
    # source_correlation_id reference. The student sees the current bill as ONE
    # thing: a summed total with the rent principal and its late fees itemized.
    late_fee_rows = fee_rows
    if obligation_type == 'RENT':
        # Attach THIS bill's late fees (lineage == current rent correlation) and
        # the group rollup to current_period, so satisfaction is defined over the
        # whole lineage: the bill is settled once rent + all its late fees are.
        if current_period:
            current_corr = current_period.get('correlation_id')
            bill_fees = [
                row for row in late_fee_rows
                if row.get('source_correlation_id') == current_corr
            ]
            bill_fees_due = sum(
                (row['remaining_amount'] for row in bill_fees if not row['is_paid']),
                Decimal('0.00'),
            )
            group_remaining = current_period['remaining_amount'] + bill_fees_due
            current_period['late_fees'] = bill_fees
            current_period['late_fees_due'] = bill_fees_due
            current_period['group_remaining'] = group_remaining
            current_period['group_is_paid'] = group_remaining <= Decimal('0.00')
            # An assessed late fee is part of the bill's one rent amount.
            for total, own, fee_key in (
                ('group_assessed', 'assessed_amount', 'amount_due'),
                ('group_paid', 'amount_paid', 'amount_paid'),
                ('group_waived', 'waived_amount', 'amount_waived'),
            ):
                current_period[total] = current_period[own] + sum(
                    (row[fee_key] for row in bill_fees), Decimal('0.00')
                )

    return StudentObligationView(
        obligation_type=obligation_type,
        seat_id=seat_id,
        class_id=class_id,
        current_block=current_block,
        current_period=current_period,
        period_status=period_status,
        prior_obligations=prior_obligations,
        payment_history=payment_history_all,
        active_waivers=active_waivers,
        totals=totals,
        settings=settings,
        status_counts=status_counts,
        late_fees=late_fee_rows,
        late_fees_total_due=late_fees_total_due,
    )


def build_class_obligation_summary(
    class_id: str,
    obligation_type: str,
) -> ClassObligationSummary | None:
    """
    Construct a summary view of all students' obligations in a class.

    For each seat in class:
    - Call build_student_obligation_view()
    - Extract status
    - Aggregate into status_breakdown buckets

    Returns ClassObligationSummary with roll-up counts and per-student rows.
    """
    from app.services import obligations_service

    # Step 1: List all seats in this class
    class_econ = db.session.query(ClassEconomy).filter_by(class_id=class_id).first()
    if not class_econ:
        return None

    # Claimed student seats only: an unclaimed seat is no economic participant
    # and appears in no teacher-facing count or list (DOM-IDEN-002 §VIII).
    # It also carried no role filter, so the teacher's own seat was counted as
    # a student in the rent summary.
    seats = (
        db.session.query(Seat)
        .filter_by(class_id=class_econ.class_id, role='student')
        .filter(Seat.claimed_at.isnot(None))
        .all()
    )
    if not seats:
        seats = []

    # Step 2: For each seat, build view and extract status
    student_rows = []
    status_counts = {
        'up_to_date': 0,
        'outstanding': 0,
        'past_due_grace': 0,
        'past_due_overdue': 0,
    }

    with obligations_service.class_obligation_snapshot(class_id):
        for seat in seats:
            view = build_student_obligation_view(seat.id, class_id, obligation_type)
            if not view:
                # No obligations for this seat yet
                continue

            current = view.current_period
            if not current:
                continue

            # Map to status bucket
            if current.get('is_paid'):
                status = 'up_to_date'
                status_counts['up_to_date'] += 1
            elif current.get('is_preview'):
                status = 'outstanding'
                status_counts['outstanding'] += 1
            elif current.get('is_late'):
                status = 'past_due_overdue'
                status_counts['past_due_overdue'] += 1
            elif current.get('is_past_due'):
                status = 'past_due_grace'
                status_counts['past_due_grace'] += 1
            else:
                status = 'outstanding'
                status_counts['outstanding'] += 1

            # Get student name from IdentityProfile
            profile = db.session.query(IdentityProfile).filter_by(seat_id=seat.id).first()
            if profile:
                student_name = f"{profile.first_name} {profile.last_name}".strip()
            else:
                student_name = "Unnamed student"

            student_rows.append({
                'seat_id': seat.id,
                'public_id': seat.public_id,
                'student_name': student_name,
                'status': status,
                'due_date': current.get('due_date'),
                'amount_due': current.get('amount_due', Decimal('0.00')),
                'amount_paid': current.get('amount_paid', Decimal('0.00')),
                'balance': current.get('balance', Decimal('0.00')),
                'days_overdue': current.get('days_overdue'),
                'is_waived': current.get('is_waived', False),
            })

    now_utc = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_time",
    ).canonical_now_utc

    return ClassObligationSummary(
        class_id=class_id,
        obligation_type=obligation_type,
        summary_date=now_utc,
        status_breakdown=status_counts,
        student_rows=student_rows,
    )


# ============================================================================
# Rent-Specific View Models (Phase 5: Read Models and Projections)
# ============================================================================

@dataclass(frozen=True)
class RentAssessmentView:
    """Single rent obligation assessment with derived status."""
    correlation_id: str
    assessment_id: int
    seat_id: int
    class_id: str
    due_at: object  # datetime
    assessed_amount: Decimal
    is_satisfied: bool
    is_outstanding: bool
    is_past_due: bool
    total_paid: Decimal
    amount_waived: bool
    payment_events: list
    waiver_event: object  # ObligationAssessment or None


@dataclass(frozen=True)
class RentStatusView:
    """Aggregated rent status for a seat in a class."""
    seat_id: int
    class_id: str
    all_assessments: list[RentAssessmentView]
    current_period_assessment: RentAssessmentView | None
    current_period_satisfied: bool
    active_waivers: list[object]  # List of WAIVED events
    total_paid_all_periods: Decimal
    total_assessed_all_periods: Decimal
    payment_history: list[object]  # Chronological list of events


def get_outstanding_rent_by_seat(class_id: str) -> list[dict]:
    """
    Per-student outstanding rent projection for the class.

    Returns a list of dicts, one per student who has at least one
    outstanding rent assessment. Each dict:

        {
            'seat_id': int,
            'public_id': str,
            'student_name': str,
            'outstanding_count': int,
            'outstanding_total': Decimal,        # sum of remaining amounts
            'assessments': [                     # oldest → newest
                {
                    'correlation_id': str,
                    'assessment_id': int,
                    'due_at': datetime,
                    'assessed_amount': Decimal,
                    'remaining_amount': Decimal, # rent and late fees still owed
                    'is_past_due': bool,
                },
                ...
            ],
        }

    Per DOM-OBL-001 §V.6: waiver is a one-time satisfaction of a
    specific already-assessed liability. This projection surfaces the
    exact set of bills a teacher can lawfully waive right now: the rent or a
    late fee added to it is still outstanding (§IX.8). Bills settled by
    payment or by prior waiver are excluded.

    Sorted by student_name ascending. Empty list if no student has any
    outstanding rent.
    """
    class_econ = db.session.query(ClassEconomy).filter_by(class_id=class_id).first()
    if not class_econ:
        return []

    # Claimed student seats only (DOM-IDEN-002 §VIII). Rent assessed before an
    # unclaim survives on the seat, so without this filter that seat kept
    # appearing as billable and waivable to the teacher.
    seats = (
        db.session.query(Seat)
        .filter_by(class_id=class_id, role='student')
        .filter(Seat.claimed_at.isnot(None))
        .all()
    )
    rows: list[dict] = []
    with obligations_service.class_obligation_snapshot(class_id):
        for seat in seats:
            assessments = get_rent_assessments_for_seat_class(seat.id, class_id)
            # A bill is one amount (§IX.8): it is listed, and waivable, while the
            # rent or any late fee assessed on it is unpaid.
            fees = [
                (event.source_correlation_id,
                 obligations_service.get_obligation_state(event.correlation_id))
                for event in obligations_service.get_assessment_events_for_seat_class(
                    seat.id, class_id, "LATE_FEE")
                if event.event_type == "ASSESSMENT"
            ]
            outstanding = []
            for a in assessments:
                unpaid = [
                    state for source, state in fees
                    if source == a.correlation_id and state.is_outstanding
                ]
                if a.is_outstanding or unpaid:
                    owed = a.assessed_amount - a.total_paid if a.is_outstanding else Decimal('0.00')
                    outstanding.append((
                        a,
                        owed + sum((state.remaining_amount for state in unpaid), Decimal('0.00')),
                        a.is_past_due or any(
                            obligations_service.is_obligation_past_due(state) for state in unpaid),
                    ))
            if not outstanding:
                continue
            profile = db.session.query(IdentityProfile).filter_by(seat_id=seat.id).first()
            student_name = (
                f"{profile.first_name} {profile.last_name}".strip()
                if profile else "Unnamed student"
            )
            rows.append({
                'seat_id': seat.id,
                'public_id': seat.public_id,
                'student_name': student_name,
                'outstanding_count': len(outstanding),
                'outstanding_total': sum(
                    (owed for _a, owed, _late in outstanding),
                    Decimal('0.00'),
                ),
                'assessments': [
                    {
                        'correlation_id': a.correlation_id,
                        'assessment_id': a.assessment_id,
                        'due_at': a.due_at,
                        'due_at_iso': _utc_iso(a.due_at),
                        'due_on_display': format_date(SimpleNamespace(class_id=class_id), a.due_at) if a.due_at else None,
                        'assessed_amount': a.assessed_amount,
                        'remaining_amount': owed,
                        'is_past_due': past_due,
                    }
                    for a, owed, past_due in outstanding
                ],
            })

    rows.sort(key=lambda r: (r['student_name'].lower(), r['seat_id']))
    return rows


def get_rent_assessments_for_seat_class(
    seat_id: int,
    class_id: str,
) -> list[RentAssessmentView]:
    """
    Get all rent ASSESSMENT events for a seat in a class with derived status.

    Per DOM-OBL-001: Returns immutable assessment facts with computed satisfaction.
    Returns in chronological order (created_at ascending).

    Args:
        seat_id: The seat receiving rent obligations
        class_id: The class scope

    Returns:
        List of RentAssessmentView objects
    """
    from app.services import obligations_service

    # Retrieve all rent ASSESSMENT events for this seat/class
    assessments = obligations_service.get_assessment_events_for_seat_class(
        seat_id=seat_id,
        class_id=class_id,
        obligation_type='RENT'
    )

    result = []
    for assessment in assessments:
        if assessment.event_type != 'ASSESSMENT':
            continue

        # Paid / waived / due come from the canonical Obligations state
        # (DOM-OBL-001 §VIII); this view does not recompute them.
        state = obligations_service.get_obligation_state(assessment.correlation_id)
        payment_events = []
        waiver_event = None
        for event in obligations_service.get_satisfaction_events(assessment.correlation_id):
            if event.event_type == 'PAYMENT':
                payment_events.append(event)
            elif event.event_type == 'WAIVED':
                waiver_event = event

        assessed_amount = state.assessed_amount
        due_at = state.due_at
        is_satisfied = state.is_satisfied
        is_outstanding = state.is_outstanding
        total_paid = state.satisfied_amount
        has_waiver = state.is_waived
        is_past_due = obligations_service.is_obligation_past_due(state)

        view = RentAssessmentView(
            correlation_id=assessment.correlation_id,
            assessment_id=assessment.id,
            seat_id=seat_id,
            class_id=class_id,
            due_at=due_at,
            assessed_amount=assessed_amount,
            is_satisfied=is_satisfied,
            is_outstanding=is_outstanding,
            is_past_due=is_past_due,
            total_paid=total_paid,
            amount_waived=has_waiver,
            payment_events=payment_events,
            waiver_event=waiver_event,
        )
        result.append(view)

    return result


def get_rent_status_projection(
    seat_id: int,
    class_id: str,
    current_period_due_at: object = None,
) -> RentStatusView:
    """
    Get aggregated rent status for a seat in a class.

    Composes:
    - All rent ASSESSMENT events
    - Payment/waiver history
    - Current period identification
    - Derived satisfaction state

    Args:
        seat_id: The seat
        class_id: The class scope
        current_period_due_at: Optional datetime to identify "current" period for display

    Returns:
        Complete rent status projection
    """
    assessments = get_rent_assessments_for_seat_class(seat_id, class_id)

    # Find active waivers
    active_waivers = [a.waiver_event for a in assessments if a.waiver_event]

    # Aggregate totals
    total_paid = sum(a.total_paid for a in assessments)
    total_assessed = sum(a.assessed_amount for a in assessments)

    # Identify current period (if provided)
    current_period_assessment = None
    if current_period_due_at:
        for a in assessments:
            if a.due_at is not None and canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION,
                primitive="same_instant",
                candidate=a.due_at,
                reference=current_period_due_at,
            ).is_same:
                current_period_assessment = a
                break

    # Build chronological payment history from all events
    payment_history = []
    for assessment in assessments:
        payment_history.extend(assessment.payment_events)
        if assessment.waiver_event:
            payment_history.append(assessment.waiver_event)

    # Sort by created_at
    payment_history.sort(key=lambda e: e.created_at if hasattr(e, 'created_at') else '', reverse=True)

    return RentStatusView(
        seat_id=seat_id,
        class_id=class_id,
        all_assessments=assessments,
        current_period_assessment=current_period_assessment,
        current_period_satisfied=(current_period_assessment.is_satisfied if current_period_assessment else False),
        active_waivers=active_waivers,
        total_paid_all_periods=total_paid,
        total_assessed_all_periods=total_assessed,
        payment_history=payment_history,
    )


# ============================================================================
# Phase 1 Display Formatting Helpers (audit violations: pre-format dates/amounts)
# ============================================================================

def add_display_formatting_to_student_obligation_view(
    view: StudentObligationView | None,
) -> StudentObligationView | None:
    """
    Add pre-formatted display fields to StudentObligationView.

    Eliminates template-level date/currency formatting (audit violations:
    student_rent.html line 142 strftime, admin_rent_settings.html nested ORM access).

    Returns a new view with display fields populated.
    """
    if view is None:
        return view

    # Format current period dates and amounts
    display_due_date = None
    if view.current_period and view.current_period.get('due_date'):
        due_date = view.current_period['due_date']
        if isinstance(due_date, datetime):
            # The class-local date: the UTC date of a class-midnight boundary is
            # the previous day in any class east of Greenwich.
            display_due_date = canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=SimpleNamespace(class_id=view.class_id),
                primitive="current_evaluation_day",
                reference_time_utc=due_date,
            ).evaluation_date.strftime("%B %d, %Y")

    display_amount_due = "$0.00"
    if view.current_period and view.current_period.get('amount_due') is not None:
        amount = Decimal(str(view.current_period['amount_due']))
        display_amount_due = f"${amount:.2f}"

    # Whole-bill figures (rent and its late fees); a view without them shows zero.
    period = view.current_period or {}

    def money(key):
        return f"${Decimal(str(period.get(key) or 0)):.2f}"

    # Create new view with display fields populated using dataclasses.replace
    return replace(
        view,
        display_current_due_date=display_due_date,
        display_amount_due=display_amount_due,
        display_amount_assessed=money('group_assessed'),
        display_amount_paid=money('group_paid'),
        display_amount_waived=money('group_waived'),
        display_remaining_amount=money('group_remaining'),
    )


def build_student_rent_page_view(view: StudentObligationView) -> StudentObligationView:
    """The student rent page's view: each date also as class-time display text.

    Adds ``due_date_display`` / ``grace_last_day_display`` to ``current_period``,
    ``due_date_display`` to each late-fee row and ``date_display`` to each
    payment-history row. Rows are copied; the source view is left as built.
    """
    ctx = SimpleNamespace(class_id=view.class_id)

    def fee_row(row):
        return {**row, "due_date_display": format_date(ctx, row.get("due_date"))}

    current = view.current_period
    if current is not None:
        grace_last_day = current.get("grace_last_day")
        current = {
            **current,
            "due_date_display": format_date(ctx, current.get("due_date")),
            # 'Jan 5': a class-local date, no platform-specific %-d.
            "grace_last_day_display": f"{grace_last_day:%b} {grace_last_day.day}" if grace_last_day else None,
        }
        if "late_fees" in current:
            current["late_fees"] = [fee_row(r) for r in current["late_fees"]]
        current["presentation"] = bill_presentation(current, "Rent")
    return replace(
        view,
        current_period=current,
        late_fees=[fee_row(r) for r in view.late_fees],
        payment_history=[{**p, "date_display": format_date(ctx, p.get("date"))} for p in view.payment_history],
    )


def add_display_formatting_to_class_obligation_summary(
    summary: ClassObligationSummary | None,
) -> ClassObligationSummary | None:
    """
    Add pre-formatted display fields to ClassObligationSummary.

    Pre-formats totals and student counts for display (audit violations:
    admin_rent_settings.html lines 178, 191 ORM property aggregation in template).

    Returns a new summary with display fields populated.
    """
    if summary is None:
        return summary

    # Compute display totals from status_breakdown and student_rows
    total_paid = Decimal('0.00')
    total_unpaid = Decimal('0.00')
    current_student_count = 0
    behind_student_count = 0

    for row in summary.student_rows or []:
        if row.get('amount_paid'):
            total_paid += Decimal(str(row['amount_paid']))
        if row.get('balance') and row['balance'] > 0:
            total_unpaid += Decimal(str(row['balance']))

        # Count students by status (mirrors template filtering at lines 337, 365)
        status = row.get('status')
        if status in ['up_to_date', 'outstanding']:
            current_student_count += 1
        elif status in ['past_due_grace', 'past_due_overdue']:
            behind_student_count += 1

    display_total_paid = f"${total_paid:.2f}"
    display_total_unpaid = f"${total_unpaid:.2f}"

    # Create new summary with display fields using dataclasses.replace
    return replace(
        summary,
        display_total_paid=display_total_paid,
        display_total_unpaid=display_total_unpaid,
        current_student_count=current_student_count,
        behind_student_count=behind_student_count,
    )


def build_rent_first_due_display(ctx, first_rent_due_date) -> dict:
    """The rent page's first due date, read back in the class calendar it was written in.

    Formatting the stored instant directly renders it in UTC, which shows the
    previous local day for a class east of Greenwich; the ISO form feeds the date
    input the teacher re-saves from, so a UTC reading would walk the date backwards
    one day per edit.
    """
    local = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
        primitive="localize_timestamp", timestamp=first_rent_due_date,
    ).evaluation_date
    return {"display": format_local_date(local, "full"), "iso": format_local_date(local, "input")}


def build_rent_period_dates_display(current_period_start, current_period_end, next_due_date) -> dict:
    """Display text for the rent page's current period and next due date (class-local dates)."""
    both = current_period_start and current_period_end
    return {
        "start": format_local_date(current_period_start, "medium") if both else "",
        "end": format_local_date(current_period_end, "medium") if both else "",
        "next_due": format_local_date(next_due_date, "full") or "",
    }


def resolve_rent_policy_deferral(class_id, pending_settings):
    """Describe a saved rent policy that is not yet the one students are billed under.

    ``rent_settings`` is append-only (DOM-POL-001 SS VI.1): a save inserts a new
    immutable row and retires its predecessor. It does not reach into the open
    rent cycle, which froze a ``policy_uuid`` when it was created and keeps
    resolving that row (DOM-POL-001 SS VII). The terms a class is actually billed
    under therefore do not move until ``reconcile_rent`` advances the cycle at
    ``next_assessment_at`` and binds whatever policy is in force by then.

    That deferral is the intended protection: a teacher cannot raise rent on a
    period students are already living through. The page said nothing about it.
    Both the "Current Rent Configuration" card and the settings form render the
    newest ``IN_USE`` row, which after a mid-cycle save is the *pending* policy,
    under a heading calling it current -- so a teacher who raised rent saw the
    new figure echoed back with no indication that no student would be charged
    it this cycle.

    A period is bound to its policy when it is assessed, not when it begins
    (DOM-OBL-001 §V.7 advance assessment), so a billed period that has not begun
    is deferred past too; ``billed_period_started`` tells the page which wording
    applies.

    Returns ``None`` when nothing is deferred: no cycle has been established yet
    (the first save is in force immediately) or the latest billed cycle already
    carries the newest policy.
    """
    if not class_id or pending_settings is None:
        return None

    # The latest cycle is the latest period whose bills are ISSUED: a policy
    # binds when a period is assessed (DOM-OBL-001 §V.7 advance assessment), so
    # a save cannot reach a period that is already billed, even one that has not
    # begun. The pending policy first binds to the period after it.
    cycle = obligations_service.get_latest_bill_cycle(f"rent:{class_id}")
    if cycle is None or not cycle.policy_uuid:
        return None
    if cycle.policy_uuid == pending_settings.policy_uuid:
        return None
    current = obligations_service.get_current_bill_cycle(class_id, f"rent:{class_id}")
    period_started = current is not None and current.id == cycle.id
    enforced = RentSettings.query.filter_by(policy_uuid=cycle.policy_uuid).first()
    if enforced is None:
        return None

    # The instant the successor cycle is minted is the instant the pending policy
    # binds, so it -- not ``cycle_boundary_at`` -- is the effective date to show.
    # A terminal cycle (``next_assessment_at IS NULL``) mints no successor, so
    # there is no boundary at which the pending policy could take effect at all.
    takes_effect_on = None
    if cycle.next_assessment_at is not None:
        # Class timezone, not UTC: this is a class-scoped deadline the teacher
        # reasons about locally, and SPEC-TIME-001 SS CLE is the only authority
        # that knows ``ClassEconomy.class_timezone``.
        takes_effect_on = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="localize_timestamp",
            timestamp=cycle.next_assessment_at,
        ).evaluation_date

    def _terms(policy):
        return {
            'amount': f"${policy.rent_amount:.2f}",
            'cadence': frequency_label(
                policy.frequency_type,
                custom_frequency_value=policy.custom_frequency_value,
                custom_frequency_unit=getattr(policy, 'custom_frequency_unit', None),
            ),
            'grace_period_days': policy.grace_period_days,
            'late_penalty': f"${policy.late_penalty_amount:.2f}",
        }

    return {
        'cycle_number': cycle.cycle_number,
        'is_terminal': cycle.next_assessment_at is None,
        'billed_period_started': period_started,
        'takes_effect_on': takes_effect_on,
        'display_takes_effect_on': (
            format_local_date(takes_effect_on, "full") or ""
        ),
        'enforced': _terms(enforced),
        'pending': _terms(pending_settings),
        'amount_changed': enforced.rent_amount != pending_settings.rent_amount,
    }


def _utc_iso(instant):
    """A UTC ISO-8601 string ('…Z') for sorting and machine-readable attributes."""
    if not instant:
        return None
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="localize_timestamp", timestamp=instant,
    ).local_timestamp.isoformat().replace("+00:00", "Z")


def build_rent_waiver_history_rows(class_id: str, waiver_history_raw) -> list[dict]:
    """Rent waiver audit rows for the teacher's rent page, dates in class time.

    Waiver-event amount is not persisted (DOM-OBL-001 §VII.1), so a row shows the
    seat, when the waived assessment was due and when it was waived.
    """
    ctx = SimpleNamespace(class_id=class_id)
    rows = []
    for row in waiver_history_raw:
        profile = (
            IdentityProfile.query.filter_by(seat_id=row['seat_id'], class_id=class_id).first()
            if row['seat_id'] else None
        )
        rows.append({
            'correlation_id': row['correlation_id'],
            'student_name': (
                f"{profile.first_name} {profile.last_name}".strip() if profile else f"Seat {row['seat_id']}"
            ),
            'due_at_iso': _utc_iso(row['due_at']),
            'due_on_display': format_date(ctx, row['due_at']) if row['due_at'] else None,
            'waived_at_iso': _utc_iso(row['waived_at']),
            'waived_at_display': format_timestamp(ctx, row['waived_at']),
            'notes': row['notes'],
        })
    return rows
