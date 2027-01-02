"""
Entitlement Read Service — Canonical EntitlementEvent Query Layer (DOM-STORE-001 v4.0)

Derives entitlement state from immutable EntitlementEvent rows.

RESPONSIBILITIES:
- Derive available entitlement balance (granted - consumed - expired - revoked)
- Check if entitlement is exercisable (has no terminal event + not expired)
- Get entitlement history for audit
- Derive claim allowance from policy + event history
- Support cross-domain consumption checks (e.g., hall-pass used by Productivity)

INVARIANT:
- This service does NOT persist mutable counters (uses_remaining, balance, etc.)
- All state is derived from event history
- Safe for read-after-write consistency

Used by:
- Routes needing to display entitlement status
- FEATs validating entitlement exercisability
- Cross-domain services checking consumption state
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace
from typing import Optional

import sqlalchemy as sa

from app.extensions import db
from app.models import EntitlementEvent, HallPassLog
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


def get_seat_ids_with_purchase_grants(
    class_id: str, window_start, window_end
) -> set[int]:
    """Return seat ids with a purchase-acquired entitlement grant in ``[start, end)``.

    Read-only DOM-STORE-001 surface consumed by the Interpretation domain
    (SPEC-ITR-001 §6.2 second source): ``EntitlementEvent`` rows with
    ``acquisition_type='PURCHASE'`` and ``event_type='GRANTED'`` are the
    authoritative record of a student purchase. Per INV-ITR-016 this
    source-domain fact takes precedence over the correlated Ledger row. Scoped
    by ``class_id`` and the half-open completed-cycle window.
    """
    if not class_id or window_start is None or window_end is None:
        return set()
    rows = (
        EntitlementEvent.query
        .with_entities(EntitlementEvent.target_seat_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.acquisition_type == "PURCHASE",
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.timestamp >= window_start,
            EntitlementEvent.timestamp < window_end,
        )
        .distinct()
        .all()
    )
    return {row.target_seat_id for row in rows if row.target_seat_id is not None}


# ---------------------------------------------------------------------------
# Entitlement Balance Derivation
# ---------------------------------------------------------------------------


def get_entitlement_balance(
    seat_id: int,
    class_id: str,
    entitlement_type: str,
    product_id: Optional[str] = None,
    reference_time_utc: Optional[datetime] = None,
) -> int:
    """
    Derive available entitlements from EntitlementEvent history.

    Formula: (GRANTED count) - (CONSUMED + EXPIRED + REVOKED count)

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist
    - entitlement_type must be one of: HALL_PASS, INSURANCE, PRIVILEGE, IMMEDIATE_USE, DELAYED_USE, COLLECTIVE_GOAL
    - reference_time_utc, when given, is the instant expiry is judged at

    Args:
        seat_id: Target seat
        class_id: Class scope
        entitlement_type: Entitlement type (see preconditions)
        product_id: Optional product filter
        reference_time_utc: Time to judge expiry at (default: now)

    Returns:
        Available count as integer (may be negative if overclaimed)

    Purity: Pure (read-only query, deterministic result based on immutable events)
    """
    # Count GRANTED events
    granted = (
        db.session.query(db.func.count(EntitlementEvent.event_id))
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == entitlement_type,
            EntitlementEvent.event_type == "GRANTED",
        )
    )
    if product_id is not None:
        granted = granted.filter(EntitlementEvent.product_id == product_id)

    granted_count = granted.scalar() or 0

    # Count terminal events (consumed, expired, revoked)
    terminal = (
        db.session.query(db.func.count(EntitlementEvent.event_id))
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == entitlement_type,
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        )
    )
    if product_id is not None:
        terminal = terminal.filter(EntitlementEvent.product_id == product_id)

    terminal_count = terminal.scalar() or 0

    # A used hall pass has no terminal event of its own; its log ends it.
    if entitlement_type == "HALL_PASS":
        granted_ids = granted.with_entities(EntitlementEvent.entitlement_id)
        terminal_ids = terminal.with_entities(EntitlementEvent.entitlement_id)
        logged_only = (
            db.session.query(db.func.count(db.distinct(HallPassLog.hall_pass_id)))
            .filter(
                HallPassLog.class_id == class_id,
                HallPassLog.hall_pass_id.in_(granted_ids.scalar_subquery()),
                HallPassLog.hall_pass_id.notin_(terminal_ids.scalar_subquery()),
            )
            .scalar()
            or 0
        )
        terminal_count += logged_only

    # Past its expiry an item is gone before the hourly sweep records it
    # (FEAT-STOR-002 §VIII), unless a request sent in time is still waiting.
    if entitlement_type in _STORE_EXPIRING_TYPES:
        open_grants = granted.with_entities(EntitlementEvent).all()
        ids = [grant.entitlement_id for grant in open_grants]
        if ids:
            closed = ended_entitlement_ids(class_id, ids) | entitlements_with_pending_action(class_id, ids)
            terminal_count += sum(
                1 for grant in open_grants
                if grant.entitlement_id not in closed and entitlement_past_expiry(grant, reference_time_utc)
            )

    return granted_count - terminal_count


def is_entitlement_exercisable(
    entitlement_id: str,
    class_id: str,
    reference_time_utc: Optional[datetime] = None,
) -> bool:
    """
    Check if an entitlement is exercisable (no terminal event + not expired).

    Preconditions:
    - entitlement_id must exist with event_type='GRANTED'
    - class_id must be valid
    - reference_time_utc, when given, is the instant expiry is judged at

    Args:
        entitlement_id: The entitlement lineage ID
        class_id: Class scope
        reference_time_utc: Time to check expiration against (default: now)

    Returns:
        True if the class granted the lineage and it has neither ended nor expired

    Purity: Pure (read-only query)
    """
    # Check if any terminal event exists for this entitlement
    terminal_event = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        )
        .first()
    )

    if terminal_event or hall_pass_use_log(entitlement_id, class_id):
        return False

    grant = (
        EntitlementEvent.query
        .filter_by(entitlement_id=entitlement_id, class_id=class_id, event_type="GRANTED")
        .first()
    )
    return grant is not None and not entitlement_past_expiry(grant, reference_time_utc)


def get_entitlement_history(
    seat_id: int,
    class_id: str,
    product_id: Optional[str] = None,
    limit: int = 100,
    exclude_entitlement_types: tuple[str, ...] = (),
) -> list[dict]:
    """
    Return all EntitlementEvent rows for a seat (audit trail).

    Returns events in reverse chronological order (newest first).

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist
    - limit must be positive integer

    Args:
        seat_id: Target seat
        class_id: Class scope
        product_id: Optional product filter (if provided, only returns events for this product)
        limit: Max rows to return (default 100)
        exclude_entitlement_types: Types excluded before applying the history limit

    Returns:
        List of event dicts (newest first), each containing:
        - event_id, entitlement_id, event_type, acquisition_type, entitlement_type,
          product_id, timestamp (ISO format), correlation_id

    Purity: Pure (read-only query)

    Freshness: Point-in-time snapshot at query time
    """
    query = EntitlementEvent.query.filter(
        EntitlementEvent.target_seat_id == seat_id,
        EntitlementEvent.class_id == class_id,
    )

    if product_id is not None:
        query = query.filter(EntitlementEvent.product_id == product_id)

    if exclude_entitlement_types:
        query = query.filter(EntitlementEvent.entitlement_type.notin_(exclude_entitlement_types))

    query = query.order_by(EntitlementEvent.timestamp.desc()).limit(limit)

    return [
        {
            "event_id": e.event_id,
            "entitlement_id": e.entitlement_id,
            "event_type": e.event_type,
            "acquisition_type": e.acquisition_type,
            "entitlement_type": e.entitlement_type,
            # Product LINEAGE uuid — stable across teacher edits.
            "product_id": e.product_id,
            # The exact product version this entitlement was created under, so
            # a caller can render the terms actually bought rather than the
            # current ones.
            "policy_uuid": (e.payload or {}).get("policy_uuid"),
            "timestamp": e.timestamp.isoformat(),
            "correlation_id": e.correlation_id,
        }
        for e in query.all()
    ]

def get_hall_pass_balance(
    seat_id: int,
    class_id: str,
) -> int:
    """
    Derive the available hall-pass balance for a seat.

    Hall-pass availability is computed from immutable entitlement events only.
    This remains a pure read and does not rely on any mutable counter column.

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist

    Returns:
        Net hall-pass balance for the seat in the class.

    Purity: Pure (read-only query, deterministic result)
    """
    return get_entitlement_balance(
        seat_id=seat_id,
        class_id=class_id,
        entitlement_type="HALL_PASS",
    )
# ---------------------------------------------------------------------------
# Cross-Domain Consumption Checks
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Hall-pass use
# ---------------------------------------------------------------------------
#
# A hall pass is used when, and only when, a ``hall_pass_logs`` row names it in
# ``hall_pass_id`` (FEAT-PROD-002 §III). The log is the only legal consumption
# reference (owner ruling 2026-10-09): using a pass writes nothing to the
# entitlement history, because Productivity is the authoritative consumer and
# Store must not keep a duplicate ``CONSUMED`` row (DOM-STORE-001 §VIII.E.6).
# Approvals made before that ruling also wrote a ``CONSUMED`` event; either one
# marks the pass spent, so history and new use read the same way.
#
# Every reader and writer that asks "has this lineage ended?" for a hall pass
# goes through these, so a used pass is never offered, counted as held,
# expired, revoked or refunded.


def used_hall_pass_ids(class_id: str, entitlement_ids) -> frozenset[str]:
    """The hall passes among ``entitlement_ids`` that a hall-pass log names as used."""
    ids = [eid for eid in entitlement_ids if eid]
    if not ids:
        return frozenset()
    return frozenset(
        row[0]
        for row in db.session.query(HallPassLog.hall_pass_id)
        .filter(HallPassLog.class_id == class_id, HallPassLog.hall_pass_id.in_(ids))
        .distinct()
        .all()
    )


def hall_pass_use_log(entitlement_id: str, class_id: str) -> Optional[HallPassLog]:
    """The hall-pass log that used this pass, if any."""
    if not entitlement_id:
        return None
    return (
        HallPassLog.query
        .filter(HallPassLog.class_id == class_id, HallPassLog.hall_pass_id == entitlement_id)
        .order_by(HallPassLog.timestamp.asc(), HallPassLog.id.asc())
        .first()
    )


def ended_entitlement_ids(class_id: str, entitlement_ids) -> frozenset[str]:
    """Lineages among ``entitlement_ids`` that have ended: a terminal event, or a logged hall-pass use."""
    ids = [eid for eid in entitlement_ids if eid]
    if not ids:
        return frozenset()
    terminal = {
        row[0]
        for row in db.session.query(EntitlementEvent.entitlement_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_id.in_(ids),
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        )
        .all()
    }
    return frozenset(terminal) | used_hall_pass_ids(class_id, ids)


def entitlement_lineage_ended(entitlement_id: str, class_id: str) -> bool:
    """True when the lineage has a terminal event or is a logged, used hall pass."""
    return bool(ended_entitlement_ids(class_id, [entitlement_id]))


def get_entitlement_lineage_terminal_event(
    entitlement_id: str,
    class_id: str,
) -> Optional[EntitlementEvent]:
    """
    Get the terminal event for an entitlement lineage (if any).

    Used by cross-domain services to detect if entitlement has been consumed/expired/revoked.
    Example: Productivity domain checks if hall-pass was consumed before logging usage.

    Preconditions:
    - entitlement_id must exist with event_type='GRANTED'
    - class_id must be valid

    Returns:
        Terminal event object (CONSUMED, EXPIRED, or REVOKED) if one exists, else None

    Purity: Pure (read-only query)

    Cross-Domain Use: Safe for external domains to call (returns immutable event object)
    """
    return (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        )
        .first()
    )


def list_entitlements_for_seat(
    seat_id: int,
    class_id: str,
    entitlement_type: Optional[str] = None,
) -> list[dict]:
    """
    List all entitlements for a seat (all event types: GRANTED, CONSUMED, EXPIRED, REVOKED).

    Used for display, audit, and dashboard purposes.

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist
    - entitlement_type is optional filter

    Args:
        seat_id: Target seat
        class_id: Class scope
        entitlement_type: Optional filter (HALL_PASS, INSURANCE, PRIVILEGE, etc.)

    Returns:
        List of event dicts (newest first), each containing:
        - event_id, entitlement_id, event_type, acquisition_type, entitlement_type,
          product_id, timestamp (ISO format)

    Purity: Pure (read-only query)

    Note: Returns all events for seat regardless of status. Caller should use
          get_entitlement_status() to determine if entitlement is active.
    """
    query = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
        )
        .order_by(EntitlementEvent.timestamp.desc())
    )

    if entitlement_type:
        query = query.filter(EntitlementEvent.entitlement_type == entitlement_type)

    return [
        {
            "event_id": e.event_id,
            "entitlement_id": e.entitlement_id,
            "event_type": e.event_type,
            "acquisition_type": e.acquisition_type,
            "entitlement_type": e.entitlement_type,
            "product_id": e.product_id,
            "timestamp": e.timestamp.isoformat(),
        }
        for e in query.all()
    ]


# ---------------------------------------------------------------------------
# Entitlement Status Derivation
# ---------------------------------------------------------------------------


def get_entitlement_status(
    entitlement_id: str,
    class_id: str,
) -> str:
    """
    Derive the current status of an entitlement from its event history.

    Examines terminal events in order of precedence:
    1. REVOKED (administratively withdrawn)
    2. EXPIRED (time window passed)
    3. CONSUMED (used)
    4. GRANTED (default if no terminal event)

    Preconditions:
    - entitlement_id must exist in EntitlementEvent with event_type='GRANTED'
    - class_id must be valid and scope must match

    Returns:
        'GRANTED', 'CONSUMED', 'EXPIRED', 'REVOKED', or 'UNKNOWN'

    Purity: Pure (read-only query, deterministic result)
    """
    # Check for terminal events in precedence order
    for event_type in ["REVOKED", "EXPIRED", "CONSUMED"]:
        event = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.entitlement_id == entitlement_id,
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.event_type == event_type,
            )
            .first()
        )
        if event:
            return event_type

    # A logged hall pass is used even though it carries no CONSUMED event.
    if hall_pass_use_log(entitlement_id, class_id):
        return "CONSUMED"

    # No terminal event found; check if GRANTED exists
    granted = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
        )
        .first()
    )

    if granted:
        return "GRANTED"

    return "UNKNOWN"


def has_active_insurance_coverage(
    seat_id: int,
    class_id: str,
    policy_uuid: str,
) -> bool:
    """True iff the seat holds a concurrently effective INSURANCE grant for a policy.

    Effective coverage = a GRANTED insurance event referencing ``policy_uuid``
    (carried in the grant payload) whose entitlement lineage has no terminal
    EXPIRED or REVOKED event. Coverage ends only through the coverage lifecycle;
    an INSURANCE entitlement records no CONSUMED event, because claims are
    durable claim state, not entitlement events (DOM-STORE-001 §VIII.E.1).

    This is the derivation behind FEAT-OBL-004's POLICY_ALREADY_HELD invariant:
    a seat may not acquire a second concurrently effective grant for the same
    immutable policy. It is derived from canonical event history, never a flag.
    """
    granted = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == "INSURANCE",
            EntitlementEvent.event_type == "GRANTED",
        )
        .all()
    )
    for grant in granted:
        payload = grant.payload or {}
        if payload.get("policy_uuid") != policy_uuid:
            continue
        terminal = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.entitlement_id == grant.entitlement_id,
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.event_type.in_(["EXPIRED", "REVOKED"]),
            )
            .first()
        )
        if terminal is None:
            return True
    return False


def get_active_insurance_grant(
    seat_id: int,
    class_id: str,
    policy_uuid: str,
) -> Optional[EntitlementEvent]:
    """The seat's concurrently-effective INSURANCE GRANT for a policy, if any.

    Same derivation as ``has_active_insurance_coverage`` (a GRANTED insurance event
    referencing ``policy_uuid`` whose lineage has no EXPIRED/REVOKED terminal;
    insurance records no CONSUMED, DOM-STORE-001 §VIII.E.1), but returns the grant
    event so callers (e.g. the boundary-expiry job) can act on it. Under
    FEAT-OBL-004 §114 there is at most one.

    Purity: Pure (read-only query).
    """
    granted = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == "INSURANCE",
            EntitlementEvent.event_type == "GRANTED",
        )
        .all()
    )
    for grant in granted:
        if (grant.payload or {}).get("policy_uuid") != policy_uuid:
            continue
        terminal = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.entitlement_id == grant.entitlement_id,
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.event_type.in_(["EXPIRED", "REVOKED"]),
            )
            .first()
        )
        if terminal is None:
            return grant
    return None


def has_active_coverage_in_group(
    seat_id: int,
    class_id: str,
    tier_group_id: str,
) -> bool:
    """True iff the seat holds active INSURANCE coverage for ANY policy in a group.

    Tier groups are mutually exclusive: a seat may hold at most one active coverage
    per ``tier_group_id`` (FEAT-CLASS-003 §VIII.3). This scans the seat's active
    (GRANTED, no EXPIRED/REVOKED terminal) insurance grants, resolves each to its
    policy's ``tier_group_id``, and reports whether any matches. Ungrouped policies
    (NULL ``tier_group_id``) never participate in group exclusion.

    Purity: Pure (read-only query).
    """
    from app.models import InsurancePolicy

    if not tier_group_id:
        return False

    granted = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == "INSURANCE",
            EntitlementEvent.event_type == "GRANTED",
        )
        .all()
    )
    for grant in granted:
        policy_uuid = (grant.payload or {}).get("policy_uuid")
        if not policy_uuid:
            continue
        policy = InsurancePolicy.query.filter_by(class_id=class_id, policy_uuid=policy_uuid).one_or_none()
        # Follow explicit definition succession, including the migration predecessor.
        seen = set()
        while policy is not None and policy.tier_group_id != tier_group_id:
            if policy.policy_uuid in seen:
                raise ValueError("Cyclic insurance succession")
            seen.add(policy.policy_uuid)
            policy = InsurancePolicy.query.filter_by(class_id=class_id,
                supersedes_policy_uuid=policy.policy_uuid).order_by(
                    InsurancePolicy.created_at.desc(), InsurancePolicy.policy_uuid.desc()).first()
        if policy is None or policy.tier_group_id != tier_group_id:
            continue
        terminal = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.entitlement_id == grant.entitlement_id,
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.event_type.in_(["EXPIRED", "REVOKED"]),
            )
            .first()
        )
        if terminal is None:
            return True
    return False


def get_active_entitlements(
    seat_id: int,
    class_id: str,
    product_id: Optional[str] = None,
    entitlement_type: Optional[str] = None,
) -> list[EntitlementEvent]:
    """
    Get all GRANTED (active, non-terminal) entitlements for a seat.

    Returns GRANTED events; caller should check for terminal events
    if precise availability is needed.

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist
    - product_id and entitlement_type are optional filters

    Args:
        seat_id: Target seat
        class_id: Class scope
        product_id: Optional product filter
        entitlement_type: Optional entitlement type filter

    Returns:
        List of GRANTED EntitlementEvent objects

    Purity: Pure (read-only query)
    """
    query = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
        )
    )

    if product_id is not None:
        query = query.filter(EntitlementEvent.product_id == product_id)

    if entitlement_type is not None:
        query = query.filter(EntitlementEvent.entitlement_type == entitlement_type)

    return query.all()


# ---------------------------------------------------------------------------
# Store Purchase Query Helpers (Operational Support)
# ---------------------------------------------------------------------------


def get_purchase_count(
    seat_id: int,
    class_id: str,
    product_id: int,
) -> int:
    """
    Count how many times a seat has purchased a specific product.

    Queries GRANTED events with acquisition_type='PURCHASE' for the product.

    Preconditions:
    - seat_id must be valid in class
    - class_id must exist
    - product_id must be valid

    Args:
        seat_id: Target seat
        class_id: Class scope
        product_id: Product identifier

    Returns:
        Number of times this product was purchased by this seat

    Purity: Pure (read-only, deterministic count)
    """
    purchase_count = (
        db.session.query(db.func.count(EntitlementEvent.event_id))
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id == product_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
        )
        .scalar() or 0
    )
    return purchase_count


def get_active_rent_grant(
    seat_id: int,
    class_id: str,
    product_id: int,
    reference_time_utc: Optional[datetime] = None,
) -> Optional[EntitlementEvent]:
    """
    Get an active per-use entitlement from rent (if any).

    Returns the most recent GRANTED event with acquisition_type='PERK' for the product
    that hasn't been CONSUMED yet.

    Args:
        seat_id: Target seat
        class_id: Class scope
        product_id: Product identifier
        reference_time_utc: Optional timestamp for expiration checks

    Returns:
        EntitlementEvent if an active rent grant exists, else None
    """
    # Get GRANTED events with acquisition_type='PERK'
    grant_event = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id == product_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PERK",
        )
        .order_by(EntitlementEvent.timestamp.desc())
        .first()
    )

    if not grant_event:
        return None

    # Check if any older PERK grant is still active; return the newest active grant.
    for candidate in (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id == product_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PERK",
        )
        .order_by(EntitlementEvent.timestamp.desc())
        .all()
    ):
        if not entitlement_lineage_ended(candidate.entitlement_id, class_id):
            return candidate

    return None


def latest_entitlement_grant(entitlement_id: str, class_id: str):
    """Return the most recent GRANTED event for an entitlement lineage."""
    return (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
        )
        .order_by(EntitlementEvent.timestamp.desc(), EntitlementEvent.event_id.desc())
        .first()
    )


# Types whose Store expiry is the purchased version's ``auto_expiry_days``
# (SPEC-STORE-001 §IV). Immediate use has none; insurance and collective goals
# end on their own boundaries.
_STORE_EXPIRING_TYPES = frozenset({"DELAYED_USE", "HALL_PASS", "PRIVILEGE"})


def entitlement_expires_at(grant) -> Optional[datetime]:
    """The instant a granted entitlement stops being exercisable, or None.

    Counted in class-local calendar days from the grant, against the exact
    version frozen on it, so a later edit never moves an existing holding
    (FEAT-STOR-002 §VIII). A rent perk ends at its rent boundary instead
    (SPEC-STORE-001 §IV), and a grant without a frozen version has no provable
    boundary.
    """
    if (
        grant is None
        or grant.acquisition_type == "PERK"
        or grant.entitlement_type not in _STORE_EXPIRING_TYPES
    ):
        return None
    policy_uuid = (grant.payload or {}).get("policy_uuid")
    if not policy_uuid:
        return None
    from app.services.store_service import get_product_version

    version = get_product_version(grant.class_id, policy_uuid)
    if version is None or not version.auto_expiry_days:
        return None
    return canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=grant.class_id),
        primitive="shift_calendar_days",
        timestamp=grant.timestamp,
        days=version.auto_expiry_days,
    ).shifted_timestamp_utc


def entitlement_past_expiry(
    grant, reference_time_utc: Optional[datetime] = None, *, expires_at: Optional[datetime] = None,
) -> bool:
    """True once ``entitlement_expires_at`` has been reached (pass it if already known).

    A rent perk is over once its period's perks have ended, or from the instant any
    of the seat's rent is past due, before the job records either. Obligations
    supplies those facts; a request already waiting stays governed by its submission.
    """
    if grant is not None and grant.acquisition_type == "PERK":
        from app.services.obligations_service import (
            rent_perk_period_over, seat_has_past_due_obligation,
        )

        return (
            rent_perk_period_over(grant.correlation_id, reference_time_utc=reference_time_utc)
            or seat_has_past_due_obligation(
                grant.class_id, grant.target_seat_id, ("RENT", "LATE_FEE"),
                reference_time_utc=reference_time_utc,
            )
        ) and not entitlements_with_pending_action(grant.class_id, [grant.entitlement_id])
    if expires_at is None:
        expires_at = entitlement_expires_at(grant)
    if expires_at is None:
        return False
    context = SimpleNamespace(class_id=grant.class_id)
    now = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=context,
        primitive="current_time",
        reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    return not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=context,
        primitive="later_than",
        candidate=expires_at,
        reference=now,
    ).is_later


def entitlement_terminal_event(entitlement_id: str, class_id: str):
    """Return the most recent terminal event for an entitlement lineage."""
    return (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.entitlement_id == entitlement_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
        )
        .order_by(EntitlementEvent.timestamp.desc(), EntitlementEvent.event_id.desc())
        .first()
    )


def _unresolved_pending_actions():
    """Pending actions still waiting on the entitlement they name.

    An immediate-use purchase's reminder is not an action on the entitlement
    (DOM-STORE-001 §VIII.E.3): the item is already used, so it is excluded.
    Every resolution deletes its row; the outcome filter guards older rows that
    recorded one.
    """
    from app.models import PendingAction

    return PendingAction.query.filter(
        PendingAction.payload["outcome"].as_string().is_(None),
        sa.or_(
            PendingAction.payload["kind"].as_string().is_(None),
            PendingAction.payload["kind"].as_string() != "immediate_use_acknowledgement",
        ),
    )


def pending_action_for_entitlement(entitlement_id: str, class_id: str):
    """Return the latest unresolved PendingAction for an entitlement lineage."""
    from app.models import PendingAction

    return (
        _unresolved_pending_actions()
        .filter(PendingAction.class_id == class_id, PendingAction.entitlement_id == entitlement_id)
        .order_by(PendingAction.submitted_at.desc(), PendingAction.pending_action_id.desc())
        .first()
    )


def entitlements_with_pending_action(class_id: str, entitlement_ids) -> frozenset[str]:
    """``pending_action_for_entitlement`` for many lineages in one query."""
    from app.models import PendingAction

    ids = [eid for eid in entitlement_ids if eid]
    if not ids:
        return frozenset()
    return frozenset(
        row.entitlement_id
        for row in _unresolved_pending_actions()
        .filter(PendingAction.class_id == class_id, PendingAction.entitlement_id.in_(ids))
        .with_entities(PendingAction.entitlement_id)
        .all()
    )


def derive_display_status(entitlement_id: str, class_id: str) -> str:
    """Return the canonical display status for an entitlement lineage.

    This is the UI vocabulary ('processing'/'consumed'/'purchased'), which is
    deliberately distinct from the domain vocabulary that
    ``get_entitlement_status`` returns.
    """
    if pending_action_for_entitlement(entitlement_id, class_id):
        return "processing"
    terminal = entitlement_terminal_event(entitlement_id, class_id)
    if terminal is not None:
        # A denied redemption and a voided item are both REVOKED, and a lapsed
        # one EXPIRED; "used" would misdescribe each.
        if terminal.event_type == "REVOKED" and (terminal.payload or {}).get("outcome") == "DENIED":
            return "denied"
        return {"REVOKED": "revoked", "EXPIRED": "expired"}.get(terminal.event_type, "consumed")
    grant = latest_entitlement_grant(entitlement_id, class_id)
    if grant and hall_pass_use_log(entitlement_id, class_id):
        return "consumed"
    # Past its boundary it is expired whether or not the expiry sweep has
    # written EXPIRED yet. A request already waiting stays governed by its
    # submission (DOM-STORE-001 §IX), so "processing" is decided first.
    if grant and entitlement_past_expiry(grant):
        return "expired"
    if grant:
        return "purchased"
    return "unknown"
