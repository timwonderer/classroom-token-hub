"""
Store Domain View Model Builders — Phase 1 Remediation

Converts raw store item and entitlement data into immutable, presentation-ready
view models per SPEC-UI-001 and INV-ARC-022.

All business logic for rent entitlements, pricing, and collective goal progress
is pre-computed here. Templates receive only formatted display values.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from decimal import Decimal
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from app.extensions import db
from app.models import StoreProduct, EntitlementEvent, RentSettings, ClassEconomy
from app.services import obligations_service
from app.services.insurance_coverage_service import premium_lineage_ref
from app.utils.temporal_display import format_date, format_local_date, format_timestamp
from app.utils.canonical_temporal_resolver import CLASS_LEVEL_EVALUATION, SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver


@dataclass(frozen=True)
class CollectiveProgressView:
    """Pre-computed progress state for collective goal items."""
    item_id: str
    purchase_count: int
    target_count: int
    remaining_count: int
    progress_percent: int
    is_complete: bool
    goal_type: str  # 'fixed' or 'whole_class'
    display_expires_at: str | None  # Pre-formatted expiry date, or None


@dataclass(frozen=True)
class StoreItemCardView:
    """
    Pre-computed view model for a store item card in the browse tab.

    Eliminates all template-level rent entitlement logic (lines 30-39 of student_shop.html).
    All boolean flags and pricing state are pre-calculated.
    """
    # The product lineage — stable across edits. Use this for anything that
    # aggregates over the product (visibility, goal progress, stock).
    item_id: str
    name: str
    description: str | None
    display_price: str  # Pre-formatted as "$X.XX"
    display_regular_price: str  # Pre-formatted as "$X.XX" (used in rent perk badges)
    price_amount: str  # Unformatted decimal string for data attributes
    regular_price_amount: str  # Unformatted decimal string for data attributes
    # The exact version on sale. This is what a purchase must quote back, so
    # the terms the student saw are the terms they are charged.
    policy_uuid: str | None
    item_type: str  # 'immediate', 'delayed', 'collective', 'hall_pass'
    inventory_available: int | None  # None means unlimited
    bulk_discount_enabled: bool
    bulk_discount_quantity: int | None
    bulk_discount_percentage: float | None

    # Rent entitlement flags (pre-computed per audit violations lines 30-39)
    is_privilege_rent_item: bool
    is_per_use_rent_item: bool
    is_hall_pass_item: bool
    is_rent_perk_item: bool
    is_rent_covered: bool  # Rendered with reduced opacity if True
    has_rent_free_purchase: bool
    has_any_rent_free_purchase: bool
    rent_free_units_available: int | None  # None, -1 (unlimited), or count

    # Collective goal (pre-computed per audit violations lines 100-135)
    collective_progress: CollectiveProgressView | None

    # Derived presentation state
    is_out_of_stock: bool  # inventory is not None and <= 0
    button_disabled: bool  # True if out of stock, rent covered, or collective goal joined
    button_text: str  # "Out of Stock", "Already Included", "Joined", or "Purchase"

    @property
    def display_rent_perk_message(self) -> str | None:
        """Return the rent perk badge message, or None if not applicable.

        The message describes units the student already **holds**, so it says
        where to find them. Wording it as a price ("free purchase") invited the
        reading that buying again costs nothing, which was never true.
        """
        if not self.has_any_rent_free_purchase:
            return None
        if self.rent_free_units_available == -1:
            return "Unlimited free uses in My Items"
        if self.rent_free_units_available and self.rent_free_units_available > 0:
            plural = "use" if self.rent_free_units_available == 1 else "uses"
            return f"{self.rent_free_units_available} free {plural} in My Items"
        return None


@dataclass(frozen=True)
class EntitlementCardView:
    """
    Pre-computed view model for a purchased item in the My Items tab.

    Flattens ORM traversals (entitlement.store_item.*) and pre-formats all dates.
    Eliminates template-level ORM access (lines 198-234 of student_shop.html).
    """
    entitlement_id: str
    item_id: str
    item_name: str  # Flattened from ORM: entitlement.store_item.name
    item_type: str  # 'immediate', 'delayed', 'collective', 'hall_pass'
    item_description: str | None  # Flattened from ORM
    status: str  # 'purchased', 'pending', 'processing', etc.
    display_status: str  # Display label: "Ready to Use", "Pending Approval", etc.
    purchased_at: datetime | None
    expires_at: datetime | None
    # Class-time display text, localized through the temporal resolver.
    purchased_at_display: str
    expires_at_display: str
    has_expiry_date: bool
    redemption_prompt: str | None

    # Derived presentation state
    can_redeem_immediately: bool  # immediate items in purchased status
    can_request_redemption: bool  # delayed items in purchased status
    can_use_hall_pass: bool  # hall pass items in purchased status
    is_pending_approval: bool
    is_processing: bool
    is_hall_pass: bool
    status_badge_class: str  # Bootstrap badge class based on status (bg-success, bg-warning, etc.)


def build_store_item_card_view(
    item: StoreProduct,
    class_id: str,
    has_paid_rent: bool,
    rent_item_types_by_lineage: dict[str, Collection[str]],
    rent_free_entitlement_counts: dict[str, int | None],
    collective_progress_by_item: dict[str, CollectiveProgressView] | None = None,
    stock_remaining: int | None = None,
    has_joined_collective_goal: bool = False,
) -> StoreItemCardView:
    """
    Build a pre-computed view model for a store item card.

    Eliminates all {% set %} logic from template (lines 30-39, 100-135).

    Every caller-supplied map is keyed by ``product_lineage_uuid``, not by the
    version's ``policy_uuid``. Rent linkage, goal progress and remaining stock
    are all properties of the *product*; keying them by version would make a
    teacher's edit look like a brand-new product with a fresh goal and full
    shelves.

    Args:
        item: The StoreProduct version currently on sale
        class_id: Class scope for multi-tenancy
        has_paid_rent: Whether current student has paid rent
        rent_item_types_by_lineage: lineage uuid -> rent perk types
        rent_free_entitlement_counts: lineage uuid -> free use count (-1 unlimited)
        collective_progress_by_item: lineage uuid -> pre-computed progress
        stock_remaining: Derived units left, or None when inventory is unlimited
        has_joined_collective_goal: The student already holds a buy-in for this
            collective goal, which is one per student

    Returns:
        Frozen StoreItemCardView ready for template consumption
    """
    lineage = item.product_lineage_uuid

    # Pre-compute all rent entitlement flags (audit violations lines 30-39)
    rent_item_types = rent_item_types_by_lineage.get(lineage, [])
    is_privilege_rent_item = 'privilege' in rent_item_types
    is_per_use_rent_item = 'per_use' in rent_item_types
    is_hall_pass_item = item.item_type == 'hall_pass'
    is_rent_perk_item = (not is_hall_pass_item) and len(rent_item_types) > 0
    is_rent_covered = (
        has_paid_rent and is_privilege_rent_item and not is_per_use_rent_item
    )

    rent_free_units_available = rent_free_entitlement_counts.get(lineage)
    has_rent_free_purchase = (
        rent_free_units_available is not None
        and (rent_free_units_available == -1 or rent_free_units_available > 0)
    )
    has_any_rent_free_purchase = has_rent_free_purchase

    # Pre-compute pricing display (pre-formatted, no Jinja filters)
    #
    # Holding rent-perk units does NOT discount a purchase. A PERK grant
    # (DOM-STORE-001 §A) is an entitlement the student already possesses — it
    # is redeemed from My Items, not re-bought at $0. This branch used to quote
    # $0.00 for anyone holding one, which nothing on the server ever honoured;
    # it was invisible only for as long as purchases failed to debit at all.
    if is_rent_covered:
        # Distinct case: the button is disabled ("Already Included"), so no
        # purchase can be attempted and the zero is a statement, not a quote.
        display_price = "$0.00"
        price_amount = "0.00"
    else:
        display_price = f"${item.price:.2f}"
        price_amount = f"{item.price:.2f}"

    display_regular_price = f"${item.price:.2f}"
    regular_price_amount = f"{item.price:.2f}"

    # Pre-compute inventory state. ``inventory_total`` is the ceiling the
    # teacher configured; what is left is derived from granted entitlements and
    # supplied by the caller, so it is never stored and never drifts.
    is_out_of_stock = stock_remaining is not None and stock_remaining <= 0
    has_joined = item.item_type == 'collective' and has_joined_collective_goal
    collective_progress = None
    if item.item_type == 'collective' and collective_progress_by_item:
        collective_progress = collective_progress_by_item.get(lineage)
    goal_met = collective_progress is not None and collective_progress.is_complete
    button_disabled = is_rent_covered or is_out_of_stock or has_joined or goal_met
    if is_out_of_stock:
        button_text = "Out of Stock"
    elif is_rent_covered:
        button_text = "Already Included"
    elif has_joined:
        button_text = "Joined"
    elif goal_met:
        button_text = "Goal Met"
    else:
        button_text = "Purchase"

    return StoreItemCardView(
        item_id=lineage,
        name=item.name,
        description=item.description,
        display_price=display_price,
        display_regular_price=display_regular_price,
        price_amount=price_amount,
        regular_price_amount=regular_price_amount,
        policy_uuid=item.policy_uuid,
        item_type=item.item_type,
        inventory_available=stock_remaining,
        bulk_discount_enabled=item.bulk_discount_enabled,
        bulk_discount_quantity=item.bulk_discount_quantity,
        bulk_discount_percentage=item.bulk_discount_percentage,
        is_privilege_rent_item=is_privilege_rent_item,
        is_per_use_rent_item=is_per_use_rent_item,
        is_hall_pass_item=is_hall_pass_item,
        is_rent_perk_item=is_rent_perk_item,
        is_rent_covered=is_rent_covered,
        has_rent_free_purchase=has_rent_free_purchase,
        has_any_rent_free_purchase=has_any_rent_free_purchase,
        rent_free_units_available=rent_free_units_available,
        collective_progress=collective_progress,
        is_out_of_stock=is_out_of_stock,
        button_disabled=button_disabled,
        button_text=button_text,
    )


def build_entitlement_card_view(
    entitlement: Any,
    class_id: str,
) -> EntitlementCardView:
    """
    Build a pre-computed view model for a purchased item card.

    Flattens ORM traversals and pre-formats all dates (audit violations lines 198-234).
    Accepts both EntitlementEvent models and SimpleNamespace objects from legacy routes.

    Args:
        entitlement: EntitlementEvent or SimpleNamespace with entitlement data
        class_id: Class scope for multi-tenancy

    Returns:
        Frozen EntitlementCardView ready for template consumption
    """
    # Handle SimpleNamespace objects from legacy routes
    if hasattr(entitlement, 'store_item'):
        # Legacy route object: SimpleNamespace with store_item attribute
        item = entitlement.store_item
        item_name = item.name if item else "Unknown Item"
        item_description = item.description if item else None
        item_type = item.item_type if item else "immediate"
        status = getattr(entitlement, 'status', 'purchased')
        entitlement_id = getattr(entitlement, 'id', 'unknown')
        purchase_date = getattr(entitlement, 'purchase_date', None)
        expiry_date = getattr(entitlement, 'expiry_date', None)
        item_id = item.product_lineage_uuid if item else 0
        redemption_prompt = getattr(item, 'redemption_prompt', None) if item else None
    else:
        # EntitlementEvent model
        payload = getattr(entitlement, 'payload', None) or {}
        item_name = f"Product {getattr(entitlement, 'product_id', 0)}"
        item_description = None
        item_type = getattr(entitlement, 'entitlement_type', 'immediate') or getattr(entitlement, 'acquisition_type', 'immediate')
        status = "purchased"  # Default for GRANTED events
        event_type = getattr(entitlement, 'event_type', 'GRANTED')
        if event_type == "CONSUMED":
            status = "consumed"
        elif event_type == "EXPIRED":
            status = "expired"
        elif event_type == "REVOKED":
            status = "revoked"
        entitlement_id = getattr(entitlement, 'entitlement_id', 'unknown')
        purchase_date = getattr(entitlement, 'timestamp', None)
        expiry_date = payload.get("expiry_date")
        item_id = getattr(entitlement, 'product_id', 0) or 0
        redemption_prompt = payload.get("redemption_prompt")

    # Map status to display label
    status_labels = {
        "purchased": "Ready to Use",
        "pending": "Pending Approval",
        "processing": "Processing",
        "consumed": "Used",
        "expired": "Expired",
        "revoked": "Revoked",
        "denied": "Denied",
    }
    display_status = status_labels.get(status, status.title())

    # The expiry date arrives from the event payload, so it may be an ISO string.
    expires_at = None
    if expiry_date:
        try:
            if isinstance(expiry_date, str):
                expires_at = datetime.fromisoformat(expiry_date.replace("Z", "+00:00"))
            else:
                expires_at = expiry_date
        except (ValueError, TypeError):
            pass
    has_expiry_date = expires_at is not None

    # Derive presentation state
    is_hall_pass = item_type == "hall_pass"
    can_redeem_immediately = (
        item_type == "immediate" and status == "purchased"
    )
    can_request_redemption = (
        item_type == "delayed" and status == "purchased"
    )
    can_use_hall_pass = is_hall_pass and status == "purchased"
    is_pending_approval = status == "pending"
    is_processing = status == "processing"

    # Map status to badge class
    status_badge_classes = {
        "purchased": "bg-success",
        "pending": "bg-warning",
        "processing": "bg-info",
        "consumed": "bg-secondary",
        "expired": "bg-secondary",
        "revoked": "bg-danger",
        "denied": "bg-secondary",
    }
    status_badge_class = status_badge_classes.get(status, "bg-secondary")

    return EntitlementCardView(
        entitlement_id=str(entitlement_id),
        item_id=str(item_id),
        item_name=item_name,
        item_type=item_type,
        item_description=item_description,
        status=status,
        display_status=display_status,
        purchased_at=purchase_date,
        expires_at=expires_at,
        purchased_at_display=format_timestamp(SimpleNamespace(class_id=class_id), purchase_date),
        expires_at_display=format_timestamp(SimpleNamespace(class_id=class_id), expires_at),
        has_expiry_date=has_expiry_date,
        redemption_prompt=redemption_prompt,
        can_redeem_immediately=can_redeem_immediately,
        can_request_redemption=can_request_redemption,
        can_use_hall_pass=can_use_hall_pass,
        is_pending_approval=is_pending_approval,
        is_processing=is_processing,
        is_hall_pass=is_hall_pass,
        status_badge_class=status_badge_class,
    )


def build_collective_progress_view(
    item: StoreProduct,
    purchase_count: int,
    class_size: int | None = None,
    goal_met: bool = False,
) -> CollectiveProgressView:
    """
    Build a pre-computed view model for collective goal progress.

    Pre-computes all calculations (audit violations lines 100-135).

    Args:
        item: The StoreProduct with collective_goal_type and collective_goal_target
        purchase_count: Current number of purchases for this item
        class_size: Total students in class (for 'whole_class' goals)
        goal_met: The recorded outcome; later roster changes do not move it back

    Returns:
        Frozen CollectiveProgressView ready for template consumption
    """
    if item.collective_goal_type == "whole_class":
        target = class_size or 1
    elif item.collective_goal_type == "fixed":
        target = item.collective_goal_target or 1
    else:
        target = 1
    if goal_met:
        target = purchase_count

    remaining = max(0, target - purchase_count)
    progress_percent = min(100, (purchase_count * 100) // target) if target > 0 else 100
    is_complete = goal_met  # the recorded outcome, never the count: after the deadline they can differ

    # Pre-format expiry date (no strftime in template)
    display_expires_at = None
    if item.collective_goal_expires_at:
        display_expires_at = item.collective_goal_expires_at.strftime("%b %d, %Y")

    return CollectiveProgressView(
        item_id=item.product_lineage_uuid,
        purchase_count=purchase_count,
        target_count=target,
        remaining_count=remaining,
        progress_percent=progress_percent,
        is_complete=is_complete,
        goal_type=item.collective_goal_type or "fixed",
        display_expires_at=display_expires_at,
    )


def build_redemption_time_displays(ctx, requests) -> dict[str, str]:
    """Redemption request id -> its submission time."""
    return {req.request_id: format_timestamp(ctx, req.submitted_at) for req in requests}


def build_entitlement_time_displays(ctx, entitlements) -> dict:
    """Entitlement id -> its purchase time."""
    return {ent.id: format_timestamp(ctx, ent.purchase_date) for ent in entitlements}


def build_insurance_claim_time_displays(ctx, claims) -> dict:
    """Insurance claim id -> its filing time."""
    return {claim.claim_id: format_timestamp(ctx, claim.filed_date) for claim in claims}


def build_filed_claim_rows(ctx, claims) -> list[SimpleNamespace]:
    """Insurance claims for the teacher's claim list, times as presentation text."""
    return [
        SimpleNamespace(
            claim_id=claim.claim_id,
            status=claim.status,
            submitted_at_display=(
                format_timestamp(ctx, claim.submitted_at) if claim.submitted_at else "N/A"
            ),
        )
        for claim in claims
    ]


def build_claim_review_dates(
    ctx,
    *,
    claim,
    contract,
    source_transaction,
    productivity,
    period_first_day,
    period_last_day,
    period_resets_on,
) -> SimpleNamespace:
    """Presentation text for every date and time on the claim review page.

    Instants (filed, decided, purchase, coverage bought) localize through the
    resolver under ``ctx``; the coverage and period dates and each claimed day
    are already class-local calendar dates and are only formatted. ``days``
    pairs each productivity row with its form key (ISO date) and labels.
    """
    def _short(day):
        return day.strftime("%b %d") if day else None

    return SimpleNamespace(
        filed=format_timestamp(ctx, claim.submitted_at),
        decided=format_timestamp(ctx, claim.decided_at) if claim.decided_at else None,
        purchase=(
            format_timestamp(ctx, source_transaction.timestamp) if source_transaction else None
        ),
        coverage_effective=contract.coverage_effective_date.strftime("%b %d, %Y"),
        coverage_bought=format_date(ctx, contract.coverage_start_utc),
        period_first_day=_short(period_first_day),
        period_last_day=_short(period_last_day),
        period_resets_on=period_resets_on.strftime("%b %d, %Y") if period_resets_on else None,
        days=[
            SimpleNamespace(
                row=row,
                key=row.claim_date.isoformat(),
                label=row.claim_date.strftime("%a, %b %d, %Y"),
                short_label=row.claim_date.strftime("%b %d"),
            )
            for row in (productivity.dates if productivity else [])
        ],
    )


def _short_day(day) -> str | None:
    """'Jan 05' for a class-local date."""
    return day.strftime("%b %d") if day else None


def _medium_day(day) -> str | None:
    """'Jan 05, 2030' for a class-local date."""
    return day.strftime("%b %d, %Y") if day else None


def _long_day(day) -> str | None:
    """'January 5, 2030' for a class-local date (no platform-specific %-d)."""
    return f"{day:%B} {day.day}, {day.year}" if day else None


def build_insurance_claim_rows(ctx, claims) -> list[SimpleNamespace]:
    """Insurance claims as display rows, dates as class-time text."""
    rows = []
    for claim in claims:
        incident_dt = claim.incident_at or claim.submitted_at
        rows.append(SimpleNamespace(
            id=claim.id,
            claim_id=claim.claim_id,
            policy=getattr(claim, "policy", SimpleNamespace(title="Insurance")),
            status=getattr(claim.status, "value", claim.status),
            approved_amount=getattr(claim, "approved_amount", None),
            claim_amount=getattr(claim, "claim_amount", None),
            rejection_reason=getattr(claim, "rejection_reason", None),
            description=getattr(claim, "description", ""),
            teacher_notes=getattr(claim, "teacher_notes", None),
            incident_date=incident_dt,
            filed_date=claim.submitted_at,
            incident_date_display=format_date(ctx, incident_dt),
            filed_date_display=format_date(ctx, claim.submitted_at),
        ))
    return rows


def build_claim_date_max(ctx) -> str:
    """The class's today as an ISO date: the latest day a claim may name.

    The UTC date is yesterday there all morning in any class east of Greenwich.
    """
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx, primitive="current_evaluation_day",
    ).evaluation_date.isoformat()


def build_policy_enrollment_dates_display(ctx, *, purchase_date, coverage_start_date, covered_through) -> dict:
    """Display text for the dates on the student's policy page, and whether coverage has yet to start."""
    coverage_not_started = bool(coverage_start_date) and canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=coverage_start_date,
        reference=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
    ).is_later
    return {
        "coverage_not_started": coverage_not_started,
        # No start date yet also means no claims can be filed.
        "in_waiting_period": not coverage_start_date or coverage_not_started,
        "purchase_date_display": format_date(ctx, purchase_date),
        "coverage_start_date_display": format_date(ctx, coverage_start_date),
        "covered_through_display": _medium_day(covered_through),
    }


def build_coverage_card_dates_display(
    ctx, *, purchased_at, starts_on, claims_open_on, renews_on, last_covered_day, change, cancel_covers_through,
) -> dict:
    """Display text for the dates on an owned-coverage card (class-local dates)."""
    return {
        "purchased_at_display": format_date(ctx, purchased_at) if purchased_at else None,
        "starts_on_display": _short_day(starts_on),
        "starts_on_date_display": _medium_day(starts_on),
        "claims_open_on_display": _short_day(claims_open_on),
        "renews_on_display": _medium_day(renews_on) or "—",
        "last_covered_day_display": _medium_day(last_covered_day),
        "last_covered_day_long_display": _long_day(last_covered_day),
        "cancel_covers_through_display": _long_day(cancel_covers_through),
        "change_on_display": _long_day(getattr(change, "on", None)),
        "change_bill_on_display": (
            f"{change.bill_on:%B} {change.bill_on.day}" if getattr(change, "bill_on", None) else None
        ),
    }


def build_missed_offering_views(ctx, blocks, *, versions) -> list[SimpleNamespace]:
    """The teacher's undecided missed periods as text: one block per offering.

    ``blocks`` come from ``list_missed_premiums``; ``versions`` maps a policy
    UUID of the class to its immutable version.
    """
    views = []
    for block in blocks:
        rows: dict = {}
        for period in block.periods:
            rows.setdefault(
                (period.start_utc, period.end_utc, period.policy_uuid, period.premium), []
            ).append(period.seat_id)
        views.append(SimpleNamespace(
            offering_id=block.offering_id,
            title=block.title or "Insurance policy",
            cycle_ids=block.cycle_ids,
            student_count=block.student_count,
            total=sum((period.premium for period in block.periods), Decimal("0.00")),
            periods=[
                SimpleNamespace(
                    start=format_timestamp(ctx, start),
                    end=format_timestamp(ctx, end),
                    version=versions[policy_uuid].title or "Insurance policy",
                    version_saved=format_date(ctx, versions[policy_uuid].created_at),
                    premium=premium,
                    students=len(set(seats)),
                )
                for (start, end, policy_uuid, premium), seats in rows.items()
            ],
        ))
    return views


def build_filing_interruption_facts(ctx, *, grant, chain, event_at, filed_at, window_days) -> list[str]:
    """What the billing rows prove about filing during a late claim's window.

    Review page only, TRANSACTION claims filed late. States what the rows prove
    and nothing else; no window is extended.
    """
    def local_day(instant):
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
            primitive="localize_timestamp", timestamp=instant,
        ).evaluation_date

    def shifted(days):
        return canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
            primitive="shift_calendar_days", date=local_day(event_at), days=days,
        )

    def later(candidate, reference):
        return canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=candidate, reference=reference,
        ).is_later

    last_day = _medium_day(shifted(int(window_days)).shifted_date)
    rows = obligations_service.list_cycles_with_first_assessment(
        ctx.class_id, [premium_lineage_ref(e) for e in chain],
        window_start=event_at, window_end=shifted(int(window_days) + 1).boundary_start_utc,
    )
    purchased_ref = (
        None if (grant.payload or {}).get("continues_entitlement_id")
        else premium_lineage_ref(grant.entitlement_id)
    )
    facts, previous_missed = [], False
    for cycle, assessed_at in sorted(rows, key=lambda row: row[0].cycle_boundary_at):
        start, end = cycle.cycle_boundary_at, cycle.next_assessment_at
        missed = not later(end, filed_at) and (assessed_at is None or not later(end, assessed_at))
        after_missed, previous_missed = previous_missed, missed
        if after_missed or not later(end, event_at):
            continue
        if cycle.internal_ref == purchased_ref and cycle.cycle_number == 1:
            continue  # billed at purchase
        if missed:
            fact = (
                f"No coverage period was recorded from {format_timestamp(ctx, start)} until at least "
                f"{format_timestamp(ctx, end)}, so this claim could not be filed during that time. "
                f"The filing window ran through {last_day}. When filing became possible again: not recorded."
            )
            if assessed_at is not None:
                fact += f" The premium for that period was billed on {format_timestamp(ctx, assessed_at)}."
            facts.append(fact)
        elif assessed_at is not None and later(assessed_at, start) and later(end, assessed_at):
            facts.append(
                f"Renewal was processed late: this claim could not be filed from "
                f"{format_timestamp(ctx, start)} to {format_timestamp(ctx, assessed_at)}. "
                f"The filing window ran through {last_day}."
            )
    return facts


def build_waived_periods(ctx, entitlement_id: str) -> list[str]:
    """'Jan 17, 2027 to Jan 23, 2027' for each coverage period whose premium was skipped."""
    return [
        f"{format_date(ctx, cycle.cycle_boundary_at)} to "
        f"{_medium_day(obligations_service.last_class_day_before(ctx.class_id, cycle.next_assessment_at))}"
        for cycle in obligations_service.list_waived_cycles(
            ctx.class_id, premium_lineage_ref(entitlement_id)
        )
    ]


def claim_day_label(day) -> str:
    """'Jan 05' for a claimed class-local date, in decision messages."""
    return format_local_date(day, "short")


def build_claim_transaction_choices(ctx, transactions) -> list[tuple[str, str]]:
    """Transaction dropdown choices for a claim, dated in class time (not UTC)."""
    choices = []
    for txn in transactions:
        day = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx,
            primitive="localize_timestamp", timestamp=txn.timestamp,
        ).evaluation_date
        choices.append((str(txn.id), f"{format_local_date(day, 'short')} · ${abs(txn.amount):.2f} · {txn.description or txn.type}"))
    return choices
