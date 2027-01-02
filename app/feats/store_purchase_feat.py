"""
FEAT-STOR-001: Store Purchase and Entitlement Grant (v4.0)

Orchestrates the complete purchase lifecycle:
- Accepts exact policy_uuid (no discovery/inference)
- Resolves policy and validates per SPEC-STORE-001
- Validates purchase eligibility (is_purchasable, per-student limits, financial)
- Coordinates Ledger purchase resolution
- Creates immutable EntitlementEvent rows (one per unit)
- Handles instant-use coordination if applicable

All mutations (Ledger + EntitlementEvent) succeed or fail together (atomic).

Scope: actual Store products only. Insurance is NOT a store product — it is
acquired through FEAT-OBL-004 (Insurance Policy Purchase / Enrollment) over the
immutable insurance_policies definition. This FEAT rejects any INSURANCE-typed
policy that reaches it.

Contract: Caller is responsible for discovery via the resolver's policy list
primitive. This FEAT accepts exact policy_uuid and executes without inference.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, ROUND_HALF_UP
from typing import Optional
import uuid

from app.extensions import db
from app.feats.base import requires_feat_context, FEATContext, get_correlation_id
from app.services.ledger_resolution_service import (
    build_intended_ledger_plan,
    resolve_intended_ledger_plan,
    apply_resolved_ledger_plan,
)
from app.models import Seat, EntitlementEvent, ClassEconomy
from app.services.context_resolver import CanonicalContext
from app.services.identity_service import require_student_seat_continuity
from app.services.class_configuration_query_service import get_banking_directive
from app.services.class_configuration_query_service import get_rent_settings
from app.services.obligation_view_model import build_student_obligation_view
from app.services.store_policy_resolver import StorePolicyResolver, PolicyNotFound, PolicyParseError, PolicyValidationError
from app.utils.canonical_temporal_resolver import (
    canonical_temporal_resolver,
    CLASS_LEVEL_EVALUATION,
)


class StorePurchaseError(Exception):
    """Raised when purchase validation or execution fails."""
    pass


@dataclass
class StorePurchaseResult:
    """Result of a successful store purchase."""
    success: bool
    correlation_id: str
    quantity_granted: int
    entitlement_ids: list[str] = field(default_factory=list)
    product_id: Optional[str] = None
    error_code: Optional[str] = None
    error_message: Optional[str] = None


def _calculate_debit(policy_config, quantity: int) -> tuple[Decimal, bool]:
    """Return (amount to charge, whether the bulk discount applied).

    The discount triggers on the number of units the student buys, at or above
    the configured threshold, and applies to the whole order rather than only
    the units past the threshold — that is what the item card promises the
    student ("Buy 5+ for 15% off"), and the quoted price and the charged price
    have to agree.

    Rounded to cents, half-up: the ledger stores 2-scale amounts, and banker's
    rounding on a price would surprise a student reading the arithmetic.
    """
    gross = policy_config.price * quantity

    threshold = policy_config.bulk_discount_quantity
    percentage = policy_config.bulk_discount_percentage
    if threshold is None or percentage is None or quantity < threshold:
        return gross, False

    multiplier = (Decimal('100') - Decimal(str(percentage))) / Decimal('100')
    discounted = (gross * multiplier).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    return discounted, True


def execute_store_purchase(
    *,
    canonical_context: CanonicalContext,
    policy_uuid: str,
    quantity: int,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> StorePurchaseResult:
    """
    Execute a lawful store purchase and create entitlement grants.

    Args:
        canonical_context: CanonicalContext with user_id, class_id, seat_id, actor_role
        policy_uuid: Exact policy UUID to resolve and execute against (no inference)
        quantity: Positive integer number of units
        correlation_id: Optional; generated if not provided
        idempotency_key: Optional replay guard

    Returns:
        StorePurchaseResult with success status and granted entitlements

    Contract: Caller is responsible for discovering which policy applies.
    This FEAT accepts the exact policy_uuid and resolves it without inference.

    Whether a grant is consumed at the moment of sale is NOT a caller decision.
    ``SPEC-STORE-001`` §III defines IMMEDIATE_USE as "granted and consumed in the
    same action", so it is a property of the resolved product, derived in Phase 4
    below. It was previously an ``instant_use`` argument defaulting to False,
    which every call site forgot to set — leaving immediate-use items sitting
    unexercised in the student's item list, the state the specification says
    cannot exist.
    """
    # Use decorator's idempotency generation if not provided
    return _execute_store_purchase_impl(
        canonical_context=canonical_context,
        policy_uuid=policy_uuid,
        quantity=quantity,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
    )


@requires_feat_context("FEAT-STOR-001")
def _execute_store_purchase_impl(
    *,
    canonical_context: CanonicalContext,
    policy_uuid: str,
    quantity: int,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> StorePurchaseResult:
    """
    Internal implementation wrapped in @requires_feat_context for context management.

    Exact resolution: accept policy_uuid and resolve without inference.
    """

    # =========================================================================
    # PHASE 1: Read-Only Validation
    # =========================================================================

    # Validate canonical context
    if not canonical_context or not canonical_context.class_id or not canonical_context.seat_id:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="INVALID_CONTEXT",
            error_message="Missing canonical context (class_id, seat_id)",
        )

    # Validate target seat exists and belongs to class
    target_seat = (
        db.session.query(Seat)
        .filter(
            Seat.id == canonical_context.seat_id,
            Seat.class_id == canonical_context.class_id,
        )
        .with_for_update()
        .one_or_none()
    )
    if not target_seat or target_seat.class_id != canonical_context.class_id:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="INVALID_CONTEXT",
            error_message="Target seat not found or not in class scope",
        )

    require_student_seat_continuity(canonical_context)

    from app.services.ledger_recovery_service import lock_recovery_scope
    lock_recovery_scope(canonical_context.class_id,canonical_context.seat_id)

    # Validate quantity
    if not isinstance(quantity, int) or quantity <= 0:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="QUANTITY_NOT_ALLOWED",
            error_message="Quantity must be a positive integer",
        )

    canonical_intent = ("STORE_PURCHASE", policy_uuid, quantity)
    if idempotency_key:
        from app.services.ledger_command_service import replay_reserved_charge
        prior = replay_reserved_charge(
            class_id=canonical_context.class_id, feat_code="FEAT-STOR-001",
            idempotency_key=idempotency_key, seat_id=canonical_context.seat_id,
            actor_seat_id=canonical_context.seat_id, principal_type="purchase",
            canonical_intent=canonical_intent,
        )
        if prior:
            principal = prior["principal"]
            grants = EntitlementEvent.query.filter_by(
                class_id=canonical_context.class_id, target_seat_id=canonical_context.seat_id,
                correlation_id=principal.correlation_id, event_type="GRANTED", acquisition_type="PURCHASE",
            ).all()
            if not grants or any((event.payload or {}).get("policy_uuid") != policy_uuid for event in grants):
                raise ValueError("Accepted purchase grant evidence is unavailable.")
            return StorePurchaseResult(success=True, correlation_id=principal.correlation_id,
                quantity_granted=len(grants), entitlement_ids=[event.entitlement_id for event in grants],
                product_id=grants[0].product_id)

    # =========================================================================
    # Resolve and validate product policy per SPEC-STORE-001
    # =========================================================================

    # Exact resolution: resolve supplied policy_uuid without inference.
    # Caller is responsible for discovering which policy applies.
    try:
        policy_config = StorePolicyResolver.resolve_store_item(policy_uuid)
    except PolicyNotFound:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="POLICY_NOT_FOUND",
            error_message=f"Policy UUID {policy_uuid} not found (may have been deleted)",
        )
    except (PolicyParseError, PolicyValidationError) as e:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="POLICY_INVALID",
            error_message=f"Policy validation failed: {str(e)}",
        )

    # Verify policy belongs to the canonical class scope
    if policy_config.class_id != canonical_context.class_id:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="POLICY_SCOPE_MISMATCH",
            error_message=f"Policy UUID {policy_uuid} belongs to different class ({policy_config.class_id} vs {canonical_context.class_id})",
        )

    # Rent policy owns the late-purchase consequence. Resolve lateness from the
    # canonical obligation projection; while it is late, only a product the
    # teacher explicitly marked as available despite overdue rent may be bought
    # (SPEC-STORE-001 §IV.D). Being rent-linked is not that authorization: a
    # rent perk is granted through its own path and never reaches this FEAT
    # (FEAT-OBL-003 §IV.4). The check is server-side so a hidden or disabled UI
    # control cannot bypass the class policy.
    rent_settings = get_rent_settings(canonical_context.class_id)
    if rent_settings and rent_settings.prevent_purchase_when_late:
        rent_view = build_student_obligation_view(
            canonical_context.seat_id,
            canonical_context.class_id,
            "RENT",
        )
        current_period = rent_view.current_period if rent_view else {}
        is_late = bool(current_period.get("is_late") or current_period.get("is_past_due"))
        if is_late and not policy_config.available_with_overdue_obligations:
            return StorePurchaseResult(
                success=False,
                correlation_id="",
                quantity_granted=0,
                error_code="RENT_PAST_DUE_PURCHASE_BLOCKED",
                error_message="Store purchases are blocked while rent is past due",
            )

    # Validate is_purchasable (FEAT-STOR-001 specific constraint)
    if not policy_config.is_purchasable:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="PRODUCT_NOT_PURCHASABLE",
            error_message=f"Product {policy_config.product_id} is not purchasable",
        )

    if not policy_config.direct_purchase_allowed:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="DIRECT_PURCHASE_NOT_ALLOWED",
            error_message="This item is not available for direct student purchase",
        )

    if policy_config.price is None:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="PRICE_NOT_CONFIGURED",
            error_message="This product has no configured purchase price",
        )

    # Insurance is NOT a store product. It is acquired through FEAT-OBL-004
    # (Insurance Policy Purchase / Enrollment) over the immutable insurance_policies
    # definition — an Obligations action, not a store purchase. This FEAT is the
    # lawful writer of PURCHASE grants for actual Store products only, so reject any
    # INSURANCE-typed policy that reaches here (none should exist: publication of
    # insurance StoreProducts was removed).
    if policy_config.entitlement_type == 'INSURANCE':
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="INSURANCE_NOT_PURCHASABLE_VIA_STORE",
            error_message="Insurance is purchased via FEAT-OBL-004, not the store path",
        )

    # Immediate-use and privilege products cannot hold multiple unexercised
    # units.  Quantity greater than one is therefore not a larger purchase of
    # the same product; it would manufacture inventory the product type cannot
    # represent.  A quantity above one is lawful only for types that hold
    # independent unredeemed units.
    if policy_config.entitlement_type in {'IMMEDIATE_USE', 'PRIVILEGE'} and quantity != 1:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="QUANTITY_NOT_ALLOWED",
            error_message="Immediate-use and privilege products may only be purchased one at a time",
        )

    # A collective goal is one buy-in per student (owner ruling 2026-10-07).
    # Progress counts students, not units, so extra units buy nothing; they
    # only move money. Refuse any quantity but one, and a second buy-in while
    # the student still holds one (enforced below through the holding limit).
    if policy_config.entitlement_type == 'COLLECTIVE_GOAL' and quantity != 1:
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="QUANTITY_NOT_ALLOWED",
            error_message="A collective goal is one buy-in per student",
        )

    # A collective goal closes at its deadline. Past it the goal can no longer
    # be reached, so selling into it would take money for an outcome that cannot
    # occur. The deadline was configured, published, and displayed but never
    # consulted; this is where it binds.
    goal_accepted_at = None
    if policy_config.collective_goal_expires_at is not None:
        temporal_now = goal_accepted_at = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=canonical_context,
            primitive="current_time",
        ).canonical_now_utc
        if not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=canonical_context,
            primitive="later_than",
            candidate=policy_config.collective_goal_expires_at,
            reference=temporal_now,
        ).is_later:
            return StorePurchaseResult(
                success=False,
                correlation_id="",
                quantity_granted=0,
                error_code="COLLECTIVE_GOAL_EXPIRED",
                error_message="This collective goal has passed its deadline and is closed to new purchases",
            )

    if policy_config.entitlement_type == 'COLLECTIVE_GOAL':
        from app.services.store.collective_goals import goal_outcomes
        if goal_outcomes(canonical_context.class_id, [policy_config.product_id]):
            return StorePurchaseResult(
                success=False,
                correlation_id="",
                quantity_granted=0,
                error_code="COLLECTIVE_GOAL_EXPIRED",
                error_message="This collective goal already has an outcome and is closed to new purchases",
            )

    # Each purchased unit is its own entitlement lifecycle (FEAT-STOR-001
    # §VII.E); DOM-STORE-001 forbids a remaining-units counter. There are no
    # bundles (SPEC-STORE-001): several units are bought as a quantity, priced
    # by any bulk discount.
    units_to_grant = quantity

    from app.services.entitlement_service import HoldingLimitExceeded, ensure_within_holding_limit
    try:
        ensure_within_holding_limit(
            class_id=canonical_context.class_id,
            seat_id=canonical_context.seat_id,
            product_lineage_uuid=policy_config.product_id,
            entitlement_type=policy_config.entitlement_type,
            holding_limit=policy_config.holding_limit,
            grant_quantity=units_to_grant,
        )
    except HoldingLimitExceeded as exc:
        if policy_config.entitlement_type == 'COLLECTIVE_GOAL':
            return StorePurchaseResult(
                success=False,
                correlation_id="",
                quantity_granted=0,
                error_code="COLLECTIVE_GOAL_ALREADY_JOINED",
                error_message="This student already holds a buy-in for this collective goal",
            )
        return StorePurchaseResult(
            success=False,
            correlation_id="",
            quantity_granted=0,
            error_code="HOLDING_LIMIT_EXCEEDED",
            error_message=f"This purchase would exceed the holding limit of {exc.holding_limit}",
        )

    # Generate or use provided correlation ID
    corr_id = get_correlation_id() or correlation_id or f"store_purchase_{uuid.uuid4().hex}"

    # =========================================================================
    # PHASE 2: Ledger Execution
    # =========================================================================

    # FEAT-STOR-001 §VI.E: the charge is calculated from authoritative Policy
    # configuration. The bulk discount was published to the student on the item
    # card and then never applied to the debit — the student was quoted one
    # price and charged another. Recompute it here, on the authoritative side,
    # rather than trusting anything the client sent.
    debit_amount, _discount_applied = _calculate_debit(policy_config, quantity)

    intended_plan = build_intended_ledger_plan(
        seat_id=canonical_context.seat_id,
        class_id=canonical_context.class_id,
        debit_amount=debit_amount,
        # Human-facing only. The void path used to parse the item name and the
        # (xN) back out of this string, which tied reversal correctness to
        # wording and — because N could disagree with the granted units — left
        # multi-unit purchases partially reversible. It now resolves the grants through this
        # transaction's correlation_id instead, so the description is free to
        # read however it reads best.
        description=f"Purchase: {policy_config.name or policy_config.product_id} (x{quantity})",
        transaction_type="purchase", actor_seat_id=canonical_context.seat_id,
        target_seat_id=canonical_context.seat_id,mechanism='self',
        source_account="checking",
        target_account="store_purchase",
        canonical_intent=canonical_intent,
    )
    banking_directive = get_banking_directive(canonical_context.class_id)
    ledger_idempotency_key = idempotency_key or f"store-purchase:{corr_id}:ledger-plan"
    # A store purchase needs the money (owner ruling 2026-10-07; SPEC-ECON-003
    # §4.5.1.1). Funding still follows §4.5.1.1A: a full overdraft-protection
    # transfer from savings may cover the shortfall. When nothing can cover it,
    # the purchase is refused before anything posts, and a refused purchase
    # carries no fee, as a declined card purchase would not.
    resolved_plan = resolve_intended_ledger_plan(
        plan=intended_plan,
        banking_directive=banking_directive,
    )
    if debit_amount > 0 and resolved_plan.checking_after < 0:
        return StorePurchaseResult(
            success=False,
            correlation_id=corr_id,
            quantity_granted=0,
            error_code="INSUFFICIENT_FUNDS",
            error_message="Checking, with any overdraft-protection transfer, does not cover this purchase",
        )
    if resolved_plan.outcome == "DENY":
        return StorePurchaseResult(
            success=False,
            correlation_id=corr_id,
            quantity_granted=0,
            error_code="INSUFFICIENT_FUNDS",
            error_message="Purchase denied by Ledger",
        )
    ledger_result = apply_resolved_ledger_plan(
        resolved_plan=resolved_plan,
        idempotency_key=ledger_idempotency_key,
    )
    if not ledger_result.get("accepted", False):
        return StorePurchaseResult(
            success=False,
            correlation_id=corr_id,
            quantity_granted=0,
            error_code="INSUFFICIENT_FUNDS",
            error_message=f"Purchase denied by Ledger: {ledger_result.get('reason', 'unknown')}",
        )

    # =========================================================================
    # PHASE 3: Entitlement Grants (Atomic)
    # =========================================================================

    # Get current timestamp via canonical temporal resolver
    temporal_eval = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=canonical_context,
        primitive="current_time",
    )
    timestamp_utc = temporal_eval.canonical_now_utc

    entitlement_ids = []

    # Derived from the resolved product, never from the caller. SPEC-STORE-001
    # §III: "IMMEDIATE_USE - Granted and consumed in the same action (no
    # expiry)", restated in §V.A as "IMMEDIATE_USE is exercised at the moment of
    # sale". An unexercised IMMEDIATE_USE entitlement is a state the
    # specification does not permit, so consumption is not optional for this
    # type and not available to any other.
    #
    # Resolved here rather than at Phase 4 because the GRANTED payload below
    # records it: the grant and the consumption must agree about what kind of
    # sale this was.
    instant_use = policy_config.entitlement_type == 'IMMEDIATE_USE'

    for _unit_idx in range(units_to_grant):
        entitlement_id = str(uuid.uuid4())

        # Build event payload per DOM-STORE-001 §VII.A.
        #
        # That section is restrictive about what may live here: the payload
        # "SHALL contain only the type-specific authoritative facts necessary to
        # interpret the event" and "SHALL NOT duplicate monetary truth, policy
        # rules, or derived balances" — and entitlement_events "SHALL NOT contain
        # quantity, remaining balance, mutable redemption status, or display
        # metadata."
        #
        # So a purchase records nothing about its unit count here. Each unit is its own
        # entitlement lifecycle (FEAT-STOR-001 §VII.E), and the count of units is
        # recovered by counting rows sharing this correlation_id — a derived
        # quantity, which is exactly why it must not be stored. Likewise the
        # amount charged is the Ledger's truth, not the entitlement's; it is
        # reachable through the same correlation_id.
        #
        # ``policy_uuid`` is the one thing that must be frozen: it is what lets a
        # holder resolve the exact terms they bought under after the teacher
        # supersedes the product.
        event_payload = {
            "instant_use": instant_use,
            "policy_uuid": policy_config.policy_uuid,
        }

        event = EntitlementEvent(
            event_id=str(uuid.uuid4()),
            entitlement_id=entitlement_id,
            class_id=canonical_context.class_id,
            target_seat_id=canonical_context.seat_id,
            actor_seat_id=canonical_context.seat_id,
            product_id=policy_config.product_id,  # Product identifier from resolved policy (per SPEC-STORE-001)
            entitlement_type=policy_config.entitlement_type,  # From resolved policy
            acquisition_type="PURCHASE",
            event_type="GRANTED",
            correlation_id=corr_id,
            payload=event_payload,
            timestamp=timestamp_utc,
        )
        db.session.add(event)
        entitlement_ids.append(entitlement_id)

    db.session.flush()  # Ensure all rows are written before instant-use coordination

    if policy_config.entitlement_type == 'COLLECTIVE_GOAL':
        from app.services.store.collective_goals import record_goals_met
        record_goals_met(canonical_context.class_id, accepted_at=goal_accepted_at)

    # =========================================================================
    # PHASE 4: Instant-Use Coordination (if applicable)
    # =========================================================================

    if instant_use:
        # Create CONSUMED event for each granted entitlement in the same transaction
        for entitlement_id in entitlement_ids:
            consumed_event = EntitlementEvent(
                event_id=str(uuid.uuid4()),
                entitlement_id=entitlement_id,
                class_id=canonical_context.class_id,
                target_seat_id=canonical_context.seat_id,
                actor_seat_id=canonical_context.seat_id,
                product_id=policy_config.product_id,  # From resolved policy
                entitlement_type=policy_config.entitlement_type,  # From resolved policy
                acquisition_type="PURCHASE",
                event_type="CONSUMED",
                correlation_id=corr_id,
                payload={
                    "consumed_at_purchase": True,
                    "purchase_instant_use": True,
                    "policy_uuid": policy_config.policy_uuid,
                },
                timestamp=timestamp_utc,
            )
            db.session.add(consumed_event)

        db.session.flush()

        # DOM-STORE-001 §VIII.E.3: each immediate-use unit is also queued for
        # the teacher, who may still have to deliver it in class. The row is
        # written by FEAT-STOR-002's domain command, in this transaction, the
        # way §X has this FEAT coordinate the instant-use CONSUMED above.
        # Nothing else here writes a pending action: acquiring a delayed item
        # is not submitting a request (DOM-STORE-001 §IX).
        from app.feats.entitlement_lifecycle_feat import record_immediate_use_acknowledgement
        for entitlement_id in entitlement_ids:
            record_immediate_use_acknowledgement(
                class_id=canonical_context.class_id,
                seat_id=canonical_context.seat_id,
                entitlement_id=entitlement_id,
                product_id=policy_config.product_id,
                policy_uuid=policy_config.policy_uuid,
            )
        db.session.flush()

    return StorePurchaseResult(
        success=True,
        correlation_id=corr_id,
        quantity_granted=units_to_grant,
        entitlement_ids=entitlement_ids,
        product_id=policy_config.product_id,  # From resolved policy
        error_code=None,
        error_message=None,
    )
