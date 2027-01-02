"""
FEAT-OBL-001: Rent Payment.

Completes a rent obligation for one seat/cycle atomically, coordinating three
domains under a single FEAT transaction (INV-ARC-021):

  1. Ledger    — post the rent principal debit (canonical write path).
  2. Obligations — record the immutable PAYMENT satisfaction event linked to
                   that ledger transaction (via FEAT-OBL-003).
  3. Store     — grant the RentSettings ``satisfaction_benefits`` PERK
                 entitlements (hall passes) carrying the obligation's
                 correlation_id, so they can later be EXPIRED at the rent
                 boundary by reconciliation.

Idempotency is COMMAND-owned: each payment command carries an ``idempotency_key``
that identifies the individual payment request. The ledger write is keyed by that
command key, and the PAYMENT satisfaction event dedupes on the resulting ledger
transaction. A replay of the SAME command neither re-charges nor re-grants — it
returns the prior outcome. Two DISTINCT commands against the same obligation are
two lawful PARTIAL payments that both persist under the one correlation
("one obligation → one correlation → many PAYMENT events"). Idempotency is never
inferred by counting prior payments. Either a command commits fully or not at all.

Amount semantics: the assessed rent amount is resolved from the upstream policy
via ``assessment.policy_uuid`` (DOM-OBL-001 §V.1). A command may satisfy the full
remaining principal (``payment_amount=None``) or, when RentSettings enables
``allow_incremental_payment``, a partial slice of it. Paid-to-date is the sum of
PAYMENT ledger magnitudes; the obligation is satisfied once that sum reaches the
assessed principal. Satisfaction PERKs are granted exactly once, on the command
that transitions the obligation from underpaid to fully paid.
"""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from app.extensions import db
from app.models import BillCycle, ObligationAssessment, Seat, RentSettings, _quantize_currency
from app.services.tlcp import class_log_ref
from app.services import obligations_service
from app.services.identity_service import resolve_teacher_seat_for_class
from app.services.ledger_balance_query_service import get_available_balance
from app.services.ledger_posting_service import create_pending_transaction_idempotent
from app.services import entitlement_service
from app.services import store_service
from app.services.class_configuration_query_service import get_rent_settings,get_banking_directive,is_feature_disabled_at
from app.services.ledger_resolution_service import build_intended_ledger_plan,resolve_intended_ledger_plan,apply_resolved_ledger_plan
from app.feats.base import get_active_feat_name, requires_feat_context, FEATContext
from app.feats.satisfy_obligation_feat import satisfy_obligation, SatisfyObligationRequest
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION, SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver,
)

logger = logging.getLogger(__name__)



def _bill_period_label(class_id: str, assessment) -> str | None:
    """The class-local days a rent bill covers, e.g. "Sep 25 – Oct 24", else None."""
    cycle = db.session.get(BillCycle, assessment.bill_cycle_id) if assessment.bill_cycle_id else None
    if cycle is None or cycle.cycle_boundary_at is None or cycle.next_assessment_at is None:
        return None

    first = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=class_id),
        primitive="current_evaluation_day",
        reference_time_utc=cycle.cycle_boundary_at,
    ).evaluation_date
    last = obligations_service.last_class_day_before(class_id, cycle.next_assessment_at)
    fmt = lambda d: d.strftime("%b %d").replace(" 0", " ")
    return f"{fmt(first)} – {fmt(last)}"


def rent_payment_description(class_id: str, assessment) -> str:
    """What a student sees for a rent payment: the period it pays for.

    e.g. "Rent: Sep 25 – Oct 24", or "Late fee on rent for Sep 25 – Oct 24" —
    never the obligation's correlation id.
    """
    if assessment.obligation_type == "LATE_FEE":
        source = (
            obligations_service.get_assessment_for_correlation(assessment.source_correlation_id)
            if assessment.source_correlation_id else None
        )
        period = _bill_period_label(class_id, source) if source is not None else None
        return f"Late fee on rent for {period}" if period else "Late fee on rent"
    period = _bill_period_label(class_id, assessment)
    return f"Rent: {period}" if period else "Rent"

@dataclass
class RentPaymentResult:
    """Result of rent payment execution (identity-blind, replay-safe)."""
    success: bool = False
    correlation_id: str | None = None
    transaction_id: int | None = None
    amount_paid: Decimal = Decimal("0.00")  # amount settled by THIS command
    remaining_after: Decimal = Decimal("0.00")  # principal still outstanding after this command
    fully_paid: bool = False  # True iff the obligation is now fully satisfied
    passes_awarded: int = 0
    already_satisfied: bool = False  # obligation was already fully settled before this command
    error_code: str | None = None
    error_message: str | None = None


@dataclass
class RentPaymentRequest:
    """Input contract for rent payment."""
    class_id: str
    seat_id: int
    correlation_id: str  # The specific rent obligation (seat + cycle) to satisfy
    idempotency_key: str  # Identifies THIS payment command; stable on replay
    payment_amount: Decimal | None = None  # None → pay full remaining principal


def requested_amount_problem(amount) -> str | None:
    """Why a requested payment amount is unusable, or None when it is a lawful amount.

    A payment is a positive, finite number of whole cents (DOM-LED-001
    integer-cent effects). It is refused rather than rounded: rounding would pay
    an amount the student never typed, and the resulting Ledger debit would
    disagree with the amount the satisfaction reports.
    """
    try:
        value = amount if isinstance(amount, Decimal) else Decimal(str(amount))
    except (InvalidOperation, ValueError):
        return "Enter a valid payment amount."
    if not value.is_finite():
        return "Enter a valid payment amount."
    if value <= Decimal("0.00"):
        return "Payment amount must be positive"
    # No lawful rent bill approaches this; rejecting it here keeps the
    # quantize() below (and every later Decimal arithmetic on this value)
    # inside its working precision instead of raising InvalidOperation on an
    # absurd exponent (e.g. "1e999999") and turning an invalid amount into a
    # 500 rather than this function's own INVALID_AMOUNT result.
    if value > Decimal("1000000.00"):
        return "Enter a valid payment amount."
    try:
        in_cents = value.quantize(Decimal("0.01"))
    except InvalidOperation:
        return "Enter a valid payment amount."
    if value != in_cents:
        return "Payment amount must be in whole cents."
    return None


def perks_already_granted(class_id: str, correlation_id: str) -> bool:
    """Whether a rent obligation's satisfaction perks were already granted."""
    from app.models import EntitlementEvent

    return (
        EntitlementEvent.query.filter_by(
            class_id=class_id,
            correlation_id=correlation_id,
            acquisition_type="PERK",
            event_type="GRANTED",
        ).first()
        is not None
    )


def _rent_made_grantable_at(class_id: str, seat_id: int, rent_correlation_id: str):
    """The satisfaction that last stood between a paid bill and its perks.

    The later of: the bill being paid or waived in full, and any of the seat's
    other rent bills being cleared after it had become past due. A bill with
    nothing to pay has no satisfaction event and counts from its assessment.
    """
    latest = None
    for event in obligations_service.get_assessment_events_for_seat_class(seat_id, class_id, "RENT"):
        bill_id = event.correlation_id
        if event.event_type != "ASSESSMENT" or not obligations_service.is_rent_bill_satisfied(bill_id):
            continue
        bill_ids = [bill_id] + [
            fee.correlation_id for fee in obligations_service.get_obligations_arising_from(bill_id)
        ]
        cleared_at = None
        for satisfaction in (
            row for each in bill_ids for row in obligations_service.get_satisfaction_events(each)
        ):
            if cleared_at is None or canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=satisfaction.timestamp, reference=cleared_at,
            ).is_later:
                cleared_at = satisfaction.timestamp
        if cleared_at is None and bill_id == rent_correlation_id:
            cleared_at = event.timestamp
        if cleared_at is None or (
            bill_id != rent_correlation_id
            and not obligations_service.rent_changeover_passed(
                class_id, obligations_service.get_obligation_state(bill_id).due_at,
                reference_time_utc=cleared_at,
            )
        ):
            continue
        if latest is None or canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=cleared_at, reference=latest,
        ).is_later:
            latest = cleared_at
    return latest


def rent_perks_due(
    class_id: str, seat_id: int, rent_correlation_id: str, *,
    reference_time_utc: datetime | None = None,
) -> bool:
    """Whether a rent bill's perks are to be granted now; one rule for payment and job.

    Only between the end of its due date and the end of the next one (§IX.9), for
    a whole bill paid (not waived), once, with nothing past due. A payment or
    waiver recorded while rent is switched off earns no new grant (§IX.15, owner
    ruling 2027-01-01).
    """
    assessment = obligations_service.get_assessment_for_correlation(rent_correlation_id)
    if assessment is None or not assessment.bill_cycle_id:
        return False
    cycle = db.session.get(BillCycle, assessment.bill_cycle_id)
    if (
        not obligations_service.rent_changeover_passed(
            class_id, cycle.cycle_boundary_at, reference_time_utc=reference_time_utc
        )
        or obligations_service.rent_perk_period_over(
            rent_correlation_id, reference_time_utc=reference_time_utc
        )
        or obligations_service.get_obligation_state(rent_correlation_id).is_waived
        or not obligations_service.is_rent_bill_satisfied(rent_correlation_id)
        or perks_already_granted(class_id, rent_correlation_id)
        or obligations_service.seat_has_past_due_obligation(
            class_id, seat_id, ("RENT", "LATE_FEE"), reference_time_utc=reference_time_utc
        )
    ):
        return False
    grantable_at = _rent_made_grantable_at(class_id, seat_id, rent_correlation_id)
    return grantable_at is not None and not is_feature_disabled_at(class_id, "rent", grantable_at)


def expire_past_due_rent_perks(
    class_id: str, seat_id: int, *, reference_time_utc: datetime | None = None
) -> int:
    """End the rent perks a seat holds once any of its rent is past due.

    Due instant, not grace end. Goes through the same expiry the period boundary
    uses, so a used pass or a waiting request is left alone.
    """
    granted = [
        event.correlation_id
        for event in obligations_service.get_assessment_events_for_seat_class(seat_id, class_id, "RENT")
        if event.event_type == "ASSESSMENT" and perks_already_granted(class_id, event.correlation_id)
    ]
    if not granted:
        return 0
    past_due_since = obligations_service.seat_past_due_since(
        class_id, seat_id, ("RENT", "LATE_FEE"), reference_time_utc=reference_time_utc
    )
    if past_due_since is None:
        return 0
    actor_seat_id = resolve_teacher_seat_for_class(class_id).id
    return sum(
        entitlement_service.expire_rent_perks(
            correlation_id=correlation_id, class_id=class_id, actor_seat_id=actor_seat_id,
            boundary_at=past_due_since, reference_time_utc=reference_time_utc,
        )
        for correlation_id in granted
    )


def _award_satisfaction_perks(settings: RentSettings, seat: Seat, correlation_id: str) -> int:
    """Grant the configured PERK entitlements for a satisfied rent obligation.

    The benefit list is read from ``settings`` — the *frozen* rent policy the
    obligation was assessed under, not the class's current one. That is what
    makes rent-linked store items apply from the next cycle only: a teacher who
    toggles an item today edits a policy version that no open obligation
    references.
    """
    grants = settings.get_satisfaction_benefit_grants()
    if not grants:
        return 0

    actor_seat_id = resolve_teacher_seat_for_class(seat.class_id).id
    awarded = 0
    for grant in grants:
        lineage = grant.get("product_lineage_uuid")
        product = (
            store_service.get_current_version(seat.class_id, lineage)
            if lineage
            else None
        )
        if lineage and product is None:
            # The teacher deleted the product after linking it. Skip rather than
            # fail: rent has already been paid, and refusing the perk must not
            # unwind a settled obligation.
            logger.warning(
                "Rent perk references missing store product lineage=%s class=%s",
                lineage,
                class_log_ref(seat.class_id),
            )
            continue

        try:
            if grant["entitlement_type"] == "HALL_PASS":
                entitlement_service.grant_hall_passes(
                    seat,
                    grant["quantity"],
                    actor_seat_id=actor_seat_id,
                    correlation_id=correlation_id,
                    acquisition_type="PERK",
                    trigger_id=f"rent-perk:{correlation_id}",
                    product_lineage_uuid=lineage,
                    policy_uuid=product.policy_uuid if product else None,
                )
            else:
                entitlement_service.grant_store_entitlements(
                    seat,
                    grant["quantity"],
                    entitlement_type=grant["entitlement_type"],
                    product_lineage_uuid=lineage,
                    policy_uuid=product.policy_uuid,
                    actor_seat_id=actor_seat_id,
                    correlation_id=correlation_id,
                    acquisition_type="PERK",
                    trigger_id=f"rent-perk:{correlation_id}",
                )
        except entitlement_service.HoldingLimitExceeded as exc:
            # FEAT-OBL-003 §IV.4: the refused grant is its own outcome. Rent
            # stays satisfied, and the perk is neither issued nor trimmed.
            logger.warning(
                "Rent perk refused by holding limit lineage=%s class=%s seat=%s "
                "limit=%s on_hand=%s requested=%s",
                lineage,
                class_log_ref(seat.class_id),
                seat.public_id,
                exc.holding_limit,
                exc.on_hand,
                exc.grant_quantity,
            )
            continue
        awarded += grant["quantity"]
    return awarded


def pay_rent(
    request: RentPaymentRequest,
    *,
    context: FEATContext,
) -> RentPaymentResult:
    """Satisfy a single rent obligation atomically. Idempotent on replay."""
    class_id = request.class_id
    seat_id = request.seat_id
    correlation_id = request.correlation_id
    idempotency_key = request.idempotency_key

    if not class_id or not seat_id or not correlation_id:
        raise ValueError("pay_rent requires class_id, seat_id, and correlation_id")
    if not idempotency_key:
        raise ValueError("pay_rent requires a command idempotency_key")

    # Phase 1: Verification (read-only)
    if request.payment_amount is not None:
        problem = requested_amount_problem(request.payment_amount)
        if problem is not None:
            return RentPaymentResult(
                success=False, correlation_id=correlation_id,
                error_code="INVALID_AMOUNT", error_message=problem,
            )
    assessment = obligations_service.get_assessment_for_correlation(correlation_id)
    if assessment is None:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="NO_ASSESSMENT",
            error_message=f"No rent assessment for correlation {correlation_id}",
        )
    # This FEAT settles rent-domain obligations: the RENT principal and the
    # LATE_FEE that arose from a delinquent rent. Both resolve their amount from
    # the same RentSettings policy; only RENT carries satisfaction PERKs.
    if assessment.obligation_type not in ("RENT", "LATE_FEE"):
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="NOT_RENT_DOMAIN",
            error_message=f"Obligation {correlation_id} is not a rent-domain obligation",
        )
    if assessment.class_id != class_id or assessment.seat_id != seat_id:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="SCOPE_MISMATCH",
            error_message="Assessment does not belong to this seat/class",
        )

    state = obligations_service.get_obligation_state(correlation_id)
    # A withdrawn assessment never became owed; it is not payable (DOM-OBL-001 §V.8).
    if state.is_withdrawn:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="WITHDRAWN",
            error_message="This bill was withdrawn before its period began and is not owed",
        )
    # A waiver fully closes the obligation regardless of payment.
    if state.is_waived:
        return RentPaymentResult(
            success=True, correlation_id=correlation_id, already_satisfied=True,
            fully_paid=True,
        )

    # The seat row serializes this seat's money (INV-LED-015). Taking it here,
    # before the affordability read below, holds it through the debit write, so
    # a concurrent debit or settlement for the same seat waits for this payment
    # instead of authorizing against the same pre-payment balance.
    seat = (
        Seat.query.filter_by(id=seat_id, class_id=class_id)
        .with_for_update()
        .first()
    )
    if seat is None:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="NO_SEAT", error_message="Seat not found in class scope",
        )

    from app.services.ledger_recovery_service import lock_recovery_scope
    lock_recovery_scope(class_id,seat_id)

    # A same-key replay resolves from this command's own ledger row, and only
    # under the seat lock, so a retry that waited here for its predecessor sees
    # the row that predecessor committed. Recomputing instead would count the
    # committed debit in `paid_before`, get the same row back from the idempotent
    # write, and report the payment a second time against a remaining balance
    # that was never actually paid down.
    ledger_key = f"rent-payment:{idempotency_key}:principal"
    from app.services.ledger_command_service import replay_reserved_charge
    canonical_intent = ("RENT_PAYMENT", correlation_id,
                        str(_quantize_currency(request.payment_amount)) if request.payment_amount is not None else None)
    prior = replay_reserved_charge(class_id=class_id, feat_code=get_active_feat_name(),
        idempotency_key=ledger_key, seat_id=seat_id, actor_seat_id=seat_id,
        principal_type="rent_payment", canonical_intent=canonical_intent)
    prior_debit = prior["principal"] if prior else None
    if prior_debit is not None:
        replay_assessed = obligations_service.resolve_assessment_amount(assessment)
        prior_payment = obligations_service.get_payment_event_by_ledger(prior_debit.id)
        if prior_payment is None:
            raise RuntimeError("FATAL: Rent payment debit has no PAYMENT satisfaction event")
        replay_paid = obligations_service.get_paid_magnitude_through_event(
            correlation_id, prior_payment
        )
        replay_fully_paid = replay_paid >= replay_assessed
        # Reservation replay above binds the requested amount. The accepted
        # debit may be smaller when the original request exceeded remaining rent.
        if request.payment_amount is None and not replay_fully_paid:
            raise ValueError('Replay fingerprint mismatch for full rent payment intent.')
        return RentPaymentResult(
            success=True,
            correlation_id=correlation_id,
            already_satisfied=replay_fully_paid,
            transaction_id=prior_debit.id,
            amount_paid=abs(Decimal(str(prior_debit.amount))),
            remaining_after=max(Decimal("0.00"), replay_assessed - replay_paid),
            fully_paid=replay_fully_paid,
            passes_awarded=0,
        )

    # Resolve the policy THIS OBLIGATION WAS ASSESSED UNDER, not whatever is
    # current. Paying rent settles a liability the student already incurred, so
    # its terms — the incremental-payment allowance and the satisfaction perks —
    # come from the row the assessment froze (DOM-POL-001 §VII: an already-created
    # fact does not re-read the reference library). `rent_settings` is append-only,
    # so a teacher who edits rent between assessment and payment mints a new row;
    # reading the current one here would settle the old bill on the new contract.
    settings = None
    if assessment.policy_uuid:
        settings = RentSettings.query.filter_by(
            policy_uuid=assessment.policy_uuid
        ).first()
    if settings is None:
        # Pre-freeze assessments carry no policy_uuid; fall back to the class's
        # current policy so legacy obligations remain payable.
        settings = get_rent_settings(class_id)
    if settings is None:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="NO_SETTINGS", error_message="Rent settings not found",
        )

    assessed_amount = obligations_service.resolve_assessment_amount(assessment)
    if assessed_amount <= Decimal("0.00"):
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="ZERO_AMOUNT",
            error_message="Assessed rent amount resolves to zero",
        )

    # Paid-to-date is the sum of prior PAYMENT ledger magnitudes for this obligation.
    paid_before = obligations_service.get_paid_magnitude(correlation_id)
    remaining_before = assessed_amount - paid_before
    if remaining_before <= Decimal("0.00"):
        # Already fully satisfied by prior payments — no re-charge, no re-grant.
        return RentPaymentResult(
            success=True, correlation_id=correlation_id, already_satisfied=True,
            fully_paid=True, remaining_after=Decimal("0.00"),
        )

    # Resolve THIS command's payment amount.
    #   * None            → settle the full remaining principal.
    #   * >= remaining    → settle the remaining principal (never overpay).
    #   * < remaining     → lawful only when incremental payment is enabled.
    allow_incremental = bool(getattr(settings, "allow_incremental_payment", False))
    if request.payment_amount is None:
        this_payment = remaining_before
    else:
        requested = Decimal(str(request.payment_amount))
        if requested <= Decimal("0.00"):
            return RentPaymentResult(
                success=False, correlation_id=correlation_id,
                error_code="INVALID_AMOUNT",
                error_message="Payment amount must be positive",
            )
        if requested >= remaining_before:
            this_payment = remaining_before
        elif allow_incremental:
            this_payment = requested
        else:
            return RentPaymentResult(
                success=False, correlation_id=correlation_id,
                error_code="PARTIAL_NOT_ALLOWED",
                error_message="Partial rent payments are not enabled for this class",
            )

    # Business payment slice is authorized above; Ledger resolves shared funding.
    authority_seat_id = resolve_teacher_seat_for_class(class_id).id
    intended=build_intended_ledger_plan(seat_id=seat_id,class_id=class_id,debit_amount=this_payment,
        description=rent_payment_description(class_id,assessment),transaction_type='rent_payment',
        target_seat_id=authority_seat_id,actor_seat_id=seat_id,mechanism='self', canonical_intent=canonical_intent)
    resolved=resolve_intended_ledger_plan(plan=intended,banking_directive=get_banking_directive(class_id))
    # DOM-OBL-001 §II.C / SPEC-ECON-003 §4.5.1.1: a payment the seat cannot cover
    # (checking, with any full overdraft-protection transfer) leaves the rent
    # owed. Nothing has been written yet, so refusing here changes no state.
    if resolved.checking_after < 0:
        return RentPaymentResult(
            success=False, correlation_id=correlation_id,
            error_code="INSUFFICIENT_FUNDS",
            error_message="Checking, with any overdraft-protection transfer, does not cover this payment",
        )
    # Perks that ended at the due instant stay ended even if this payment clears
    # the debt before the scheduled job has recorded their expiry.
    expire_past_due_rent_perks(class_id, seat_id)
    applied = apply_resolved_ledger_plan(resolved_plan=resolved,idempotency_key=ledger_key)
    transaction = applied['principal']
    _created = applied['created']

    # (b) Record the immutable PAYMENT satisfaction linked to that ledger row.
    #     PAYMENT dedupes on ledger_transaction_id, so replaying the same command
    #     yields the same PAYMENT event; partial payments each get their own row
    #     while sharing this obligation's correlation. This is the Obligations
    #     DOMAIN command invoked in THIS FEAT's single context — never the
    #     FEAT-OBL-003 executor (INV-ARC-000 / -021 / -006).
    satisfy_obligation(
        SatisfyObligationRequest(
            correlation_id=correlation_id,
            class_id=class_id,
            seat_id=seat_id,
            method="PAYMENT",
            ledger_transaction_id=transaction.id,
        ),
        context=None,
    )

    # (c) Grant the configured PERK entitlements ONCE — only on the command that
    #     transitions the obligation from underpaid to fully paid.
    fully_paid = (paid_before + this_payment) >= assessed_amount
    newly_fully_paid = fully_paid and (paid_before < assessed_amount) and _created
    # Satisfaction PERKs are a RENT benefit, earned only when the whole bill
    # (rent and its assessed late fees) is satisfied, whichever slice is last.
    bill_id = correlation_id if assessment.obligation_type == "RENT" else assessment.source_correlation_id
    # Nothing is granted before the due date has ended; reconciliation grants then.
    passes_awarded = (
        _award_satisfaction_perks(settings, seat, bill_id)
        if newly_fully_paid and rent_perks_due(class_id, seat.id, bill_id)
        else 0
    )

    remaining_after = max(Decimal("0.00"), assessed_amount - (paid_before + this_payment))
    return RentPaymentResult(
        success=True,
        correlation_id=correlation_id,
        transaction_id=transaction.id,
        amount_paid=this_payment,
        remaining_after=remaining_after,
        fully_paid=fully_paid,
        passes_awarded=passes_awarded,
    )


@dataclass
class RentBillPaymentResult:
    """Outcome of settling a whole rent bill (rent principal + its late fees)."""
    success: bool = False
    rent_correlation_id: str | None = None
    amount_paid: Decimal = Decimal("0.00")  # total settled across the lineage by this command
    remaining_after: Decimal = Decimal("0.00")  # group balance still outstanding
    fully_paid: bool = False  # True iff the whole lineage is now satisfied
    passes_awarded: int = 0
    per_obligation: list = field(default_factory=list)  # RentPaymentResult per settled obligation
    error_code: str | None = None
    error_message: str | None = None


def _bill_slice_command_key(idempotency_key: str, correlation_id: str) -> str:
    """Per-obligation command key for one slice of a bill payment: a FIXED-LENGTH
    digest of (bill command key, obligation correlation). Command-owned and
    stable on replay (a pure function of stable inputs), distinct per
    obligation, and never a counted sequence. Hashing keeps the downstream
    ledger key within its length bound regardless of how long the
    correlations are. Shared by the replay check and the payment loop so the
    two can never compute different keys for the same slice.
    """
    return "billpay:" + hashlib.sha256(
        f"{idempotency_key}:{correlation_id}".encode()
    ).hexdigest()[:24]


def _bill_slice_already_posted(class_id: str, idempotency_key: str, correlation_id: str) -> bool:
    """Whether this exact bill command already posted a debit for this slice.

    A pure existence read: it names no amount and asserts nothing about
    fingerprint, so it never raises on a legitimate replay. Used only to
    decide whether the aggregate affordability screen below applies.
    """
    from app.models import LedgerCommandReservation

    sub_key = _bill_slice_command_key(idempotency_key, correlation_id)
    ledger_key = f"rent-payment:{sub_key}:principal"
    return (
        LedgerCommandReservation.query.filter_by(
            class_id=class_id, feat_code=get_active_feat_name(), idempotency_key=ledger_key,
        ).first()
        is not None
    )


def _bill_obligations_in_order(class_id: str, seat_id: int, rent_correlation_id: str):
    """The bill's obligations, settlement order: rent principal, then its late
    fees oldest-first. Late fees are located via the lawful source_correlation_id
    reference (never by parsing a correlation string)."""
    rent = obligations_service.get_assessment_for_correlation(rent_correlation_id)
    ordered = []
    if rent is not None:
        ordered.append(rent)
    for fee in obligations_service.get_obligations_arising_from(rent_correlation_id):
        if fee.obligation_type == "LATE_FEE":
            ordered.append(fee)
    return ordered


def pay_rent_bill(
    class_id: str,
    seat_id: int,
    rent_correlation_id: str,
    *,
    idempotency_key: str,
    payment_amount: Decimal | None,
    context: FEATContext,
) -> RentBillPaymentResult:
    """Settle a rent bill as ONE lineage: the rent principal and the late fees
    that arose from it. From the student's perspective this is a single bill;
    mechanically each obligation keeps its own correlation and its own immutable
    PAYMENT events. Satisfaction is defined over the whole lineage — the bill is
    settled once every obligation under it is covered.

    A payment is applied rent-principal-first, then late fees oldest-first. Each
    slice is a per-obligation command whose key is derived from this command's
    key and the obligation's correlation (stable on replay, distinct per
    obligation) — never a counted sequence. ``payment_amount=None`` settles the
    full group balance; a smaller amount is a partial bill payment (lawful only
    when the class enables incremental payment).
    """
    if payment_amount is not None:
        problem = requested_amount_problem(payment_amount)
        if problem is not None:
            return RentBillPaymentResult(
                success=False, rent_correlation_id=rent_correlation_id,
                error_code="INVALID_AMOUNT", error_message=problem,
            )
    obligations = _bill_obligations_in_order(class_id, seat_id, rent_correlation_id)
    if not obligations:
        return RentBillPaymentResult(
            success=False, rent_correlation_id=rent_correlation_id,
            error_code="NO_ASSESSMENT",
            error_message=f"No rent bill for correlation {rent_correlation_id}",
        )

    # Remaining balance per obligation, in settlement order.
    slices = []
    group_remaining = Decimal("0.00")
    for ob in obligations:
        remaining = obligations_service.get_obligation_state(ob.correlation_id).remaining_amount
        slices.append((ob, remaining))
        group_remaining += remaining

    if group_remaining <= Decimal("0.00"):
        return RentBillPaymentResult(
            success=True, rent_correlation_id=rent_correlation_id,
            fully_paid=True, remaining_after=Decimal("0.00"),
        )

    if payment_amount is None:
        budget = group_remaining
    else:
        budget = Decimal(str(payment_amount))
        if budget > group_remaining:
            budget = group_remaining

    # A bill is paid whole or not at all (the command commits fully or not at
    # all), so the whole budget is checked against the seat's funds before any
    # slice posts. Slices are then funded in order against the same balances
    # (sequential full-shortfall protection transfers sum to the aggregate one),
    # so a slice cannot become unaffordable after an earlier slice has posted.
    from app.services.ledger_recovery_service import lock_recovery_scope
    seat = Seat.query.filter_by(id=seat_id, class_id=class_id).with_for_update().first()
    if seat is None:
        return RentBillPaymentResult(
            success=False, rent_correlation_id=rent_correlation_id,
            error_code="NO_SEAT", error_message="Seat not found in class scope",
        )
    lock_recovery_scope(class_id, seat_id)
    # This screens a FRESH command only. A command that already posted any of
    # its slices is a replay (in full or in part, e.g. a prior attempt that
    # posted slice 1 and then failed before slice 2): checking has already
    # moved to reflect that posted debit, so re-screening the ORIGINAL budget
    # against the now-lower balance would wrongly refuse a legitimate replay
    # (its own per-slice pay_rent() call below already replays idempotently,
    # at no new cost). Only a command with no slice posted yet gets the
    # up-front aggregate screen, to avoid starting a sequence that would run
    # out of funds partway through — pay_rent_bill's own commit is not
    # exception-gated, so a mid-sequence failure would otherwise leave an
    # earlier slice's debit posted under an overall failure result.
    # Checked across EVERY obligation in the lineage, not only those still
    # owing money now: a slice this exact command already fully paid shows
    # remaining == 0 and would otherwise look indistinguishable from a slice
    # this command never touched.
    if not any(
        _bill_slice_already_posted(class_id, idempotency_key, ob.correlation_id)
        for ob in obligations
    ):
        funding = resolve_intended_ledger_plan(
            plan=build_intended_ledger_plan(
                seat_id=seat_id, class_id=class_id, debit_amount=budget,
                description="Rent bill", transaction_type="rent_payment",
                target_seat_id=resolve_teacher_seat_for_class(class_id).id,
                actor_seat_id=seat_id, mechanism="self",
            ),
            banking_directive=get_banking_directive(class_id),
        )
        # Rent and its late fees are one amount: without incremental payment the
        # command must cover all of it, not the rent principal alone.
        terms = (
            RentSettings.query.filter_by(policy_uuid=obligations[0].policy_uuid, class_id=class_id).first()
            if obligations[0].policy_uuid else None
        ) or get_rent_settings(class_id)
        if budget < group_remaining and not (terms and terms.allow_incremental_payment):
            return RentBillPaymentResult(
                success=False, rent_correlation_id=rent_correlation_id,
                error_code="PARTIAL_NOT_ALLOWED",
                error_message="Partial rent payments are not enabled for this class",
            )
        if funding.checking_after < 0:
            return RentBillPaymentResult(
                success=False, rent_correlation_id=rent_correlation_id,
                error_code="INSUFFICIENT_FUNDS",
                error_message="Checking, with any overdraft-protection transfer, does not cover this payment",
            )

    # Allocate the budget across obligations in order (rent first, then late fees).
    results: list[RentPaymentResult] = []
    total_paid = Decimal("0.00")
    passes = 0
    remaining_budget = budget
    for ob, remaining in slices:
        if remaining_budget <= Decimal("0.00"):
            break
        if remaining <= Decimal("0.00"):
            continue
        slice_amount = remaining if remaining <= remaining_budget else remaining_budget
        sub_key = _bill_slice_command_key(idempotency_key, ob.correlation_id)
        sub = pay_rent(
            RentPaymentRequest(
                class_id=class_id,
                seat_id=seat_id,
                correlation_id=ob.correlation_id,
                idempotency_key=sub_key,
                payment_amount=slice_amount,
            ),
            context=context,
        )
        results.append(sub)
        if not sub.success:
            return RentBillPaymentResult(
                success=False, rent_correlation_id=rent_correlation_id,
                error_code=sub.error_code, error_message=sub.error_message,
                per_obligation=results,
            )
        total_paid += sub.amount_paid
        passes += sub.passes_awarded
        remaining_budget -= sub.amount_paid

    # Re-read remaining truth from the obligations rather than subtracting
    # total_paid from the pre-loop group_remaining: on a replay, a slice's
    # pay_rent() call returns the amount its ORIGINAL (already-applied)
    # command paid, which group_remaining above already reflects having been
    # paid off. Subtracting it again would double-count that amount and
    # under-report what is actually still owed.
    remaining_after = sum(
        (obligations_service.get_obligation_state(ob.correlation_id).remaining_amount
         for ob in obligations),
        Decimal("0.00"),
    )
    return RentBillPaymentResult(
        success=True,
        rent_correlation_id=rent_correlation_id,
        amount_paid=total_paid,
        remaining_after=remaining_after,
        fully_paid=remaining_after <= Decimal("0.00"),
        passes_awarded=passes,
        per_obligation=results,
    )


@requires_feat_context("FEAT-OBL-001")
def execute_rent_bill_payment(
    class_id: str,
    seat_id: int,
    rent_correlation_id: str,
    *,
    idempotency_key: str,
    payment_amount: Decimal | None = None,
) -> RentBillPaymentResult:
    """Public FEAT interface: settle a rent bill (rent principal + its late fees)
    as one lineage, atomically and idempotently. See ``pay_rent_bill``."""
    return pay_rent_bill(
        class_id, seat_id, rent_correlation_id,
        idempotency_key=idempotency_key,
        payment_amount=payment_amount,
        context=None,
    )


@requires_feat_context("FEAT-OBL-001")
def execute_rent_payment(
    class_id: str,
    seat_id: int,
    correlation_id: str,
    *,
    idempotency_key: str,
    payment_amount: Decimal | None = None,
) -> RentPaymentResult:
    """Public FEAT interface for rent payment.

    Callable from the student rent route and from tests.

    Args:
        class_id, seat_id: canonical scope of the obligation.
        correlation_id: the specific rent obligation (seat + cycle) to satisfy.
        idempotency_key: identifies THIS payment command and is stable on replay.
            It keys the ledger write, so replaying the same command returns the
            same outcome while a distinct command posts a distinct partial debit.
            ``requires_feat_context`` also binds it to the FEAT context.
        payment_amount: None settles the full remaining principal; a smaller value
            is a partial payment (lawful only when the class enables incremental
            payment). Records the PAYMENT event and grants satisfaction PERKs on
            the transition to fully paid — all atomically.
    """
    request = RentPaymentRequest(
        class_id=class_id,
        seat_id=seat_id,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
        payment_amount=payment_amount,
    )
    return pay_rent(request, context=None)
