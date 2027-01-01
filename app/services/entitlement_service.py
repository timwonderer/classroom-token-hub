"""Entitlement service — canonical hall pass balance via EntitlementEvent.

Hall pass balance is derived from the append-only EntitlementEvent log.
No seat-level counter column exists; every read is a live aggregate.
"""

from __future__ import annotations

import secrets

from app.extensions import db
from app.models import ClassEconomy, EntitlementEvent, Seat, StoreProduct
from app.feats.base import generate_correlation_id
from app.services.entitlement_read_service import (
    _STORE_EXPIRING_TYPES,
    ended_entitlement_ids,
    entitlement_past_expiry,
    entitlements_with_pending_action,
    get_entitlement_balance,
    get_entitlement_lineage_terminal_event,
    hall_pass_use_log,
    latest_entitlement_grant,
    pending_action_for_entitlement,
)
from app.utils.canonical_temporal_resolver import (
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)


def can_adjust_hall_passes(ctx) -> bool:
    """Evaluate class-owner teacher authority without mutation (INV-ARC-003)."""
    return bool(
        ctx.actor_role == "teacher"
        and ClassEconomy.query.filter_by(
            class_id=ctx.class_id, teacher_user_id=ctx.user_id,
        ).first()
        and Seat.query.filter_by(
            id=ctx.seat_id, class_id=ctx.class_id, user_id=ctx.user_id, role="teacher",
        ).first()
    )


def get_hall_pass_balance(seat_id: int, class_id: str) -> int:
    """Return the derived hall pass balance for a seat in a class."""
    return get_entitlement_balance(
        seat_id=seat_id,
        class_id=class_id,
        entitlement_type="HALL_PASS",
    )


def lock_hall_pass_holder(seat_id: int, class_id: str) -> Seat:
    """The one serialization point for every write that can end a hall pass.

    A pass ends by use (a hall-pass log, FEAT-PROD-002 §III) or by a REVOKED or
    EXPIRED event, and those live in different tables, so no index can stop an
    approval and a revocation from both ending the same pass. Every such writer
    takes this lock on the holder's seat row first and only then reads whether
    the pass is spent. It is the same row the attendance writers lock.

    Store expiry and redemption requests take it too, for every item type, so
    a request and the expiry sweep cannot both land on one item.
    """
    seat = Seat.query.filter_by(id=seat_id, class_id=class_id).with_for_update().first()
    if seat is None:
        raise ValueError("Hall-pass holder must be a seat in the class.")
    return seat


def require_seat_grant(entitlement_id: str, class_id: str, seat_id: int) -> EntitlementEvent:
    """FEAT-STOR-002 §V: the entitlement exists and belongs to this class and seat."""
    grant = latest_entitlement_grant(entitlement_id, class_id)
    if grant is None or grant.target_seat_id != seat_id:
        raise ValueError("This item is not available.")
    return grant


def _require_endable_by_use_or_withdrawal(grant: EntitlementEvent, payload: dict | None) -> None:
    """CONSUMED and REVOKED: what a waiting request or a passed expiry allows.

    A waiting request is resolved only by the verdict that names it, and a
    request sent in time stays resolvable past expiry (DOM-STORE-001 §IX).
    Otherwise a passed expiry has already ended the item (FEAT-STOR-002 §VIII).
    """
    request = pending_action_for_entitlement(grant.entitlement_id, grant.class_id)
    if request is None:
        if entitlement_past_expiry(grant):
            raise ValueError(f"Entitlement {grant.entitlement_id} has expired")
    elif (payload or {}).get("pending_action_id") != request.pending_action_id:
        raise ValueError(f"Entitlement {grant.entitlement_id} has a request waiting and cannot be ended")


def _boundary_reached(boundary_at, reference_time_utc=None) -> bool:
    """A caller-supplied boundary exists and is not after the reference instant."""
    return boundary_at is not None and not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=boundary_at,
        reference=canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
            reference_time_utc=reference_time_utc).canonical_now_utc,
    ).is_later


def _require_boundary_reached(
    grant: EntitlementEvent, effective_at, rent_boundary_at=None, reference_time_utc=None,
) -> None:
    """EXPIRED needs a finite boundary that has been reached (FEAT-STOR-002 §VIII)."""
    if rent_boundary_at is not None:
        # DOM-OBL-001 §IX.9. The rent boundary is Obligations' fact, so the caller supplies it.
        if grant.acquisition_type != "PERK":
            raise ValueError(f"Entitlement {grant.entitlement_id} is not a rent perk")
        reached = _boundary_reached(rent_boundary_at, reference_time_utc)
    elif grant.entitlement_type == "COLLECTIVE_GOAL":
        from app.services.store.collective_goals import goal_outcomes

        outcomes = goal_outcomes(grant.class_id, [grant.product_id]).get(grant.product_id, set())
        reached = "EXPIRED" in outcomes
    elif grant.entitlement_type == "INSURANCE":
        # The coverage boundary is Obligations' fact, so the caller supplies it.
        reached = _boundary_reached(effective_at)
    else:
        reached = entitlement_past_expiry(grant)
    if not reached:
        raise ValueError(f"Entitlement {grant.entitlement_id} has not reached an expiry boundary")


def _generate_entitlement_id() -> str:
    return f"hpent_{secrets.token_urlsafe(16)}"


class HoldingLimitExceeded(ValueError):
    """A grant would leave the seat holding more of a product than its limit allows."""

    def __init__(self, *, holding_limit: int, on_hand: int, grant_quantity: int):
        self.holding_limit = holding_limit
        self.on_hand = on_hand
        self.grant_quantity = grant_quantity
        super().__init__(
            f"Granting {grant_quantity} would exceed the holding limit of "
            f"{holding_limit} ({on_hand} already held)"
        )


def get_active_holding_quantity(*, class_id: str, seat_id: int, product_lineage_uuid: str) -> int:
    """Count a seat's active entitlements for a product lineage, from every source.

    Possession is derived from immutable events: a GRANTED lineage with no
    CONSUMED, EXPIRED or REVOKED terminal event is still held.
    """
    return get_active_holding_quantities(
        class_id=class_id, seat_id=seat_id, product_lineage_uuids=[product_lineage_uuid]
    ).get(product_lineage_uuid, 0)


def get_active_holding_quantities(
    *, class_id: str, seat_id: int, product_lineage_uuids
) -> dict[str, int]:
    """``get_active_holding_quantity`` for many lineages in one query.

    Returns ``{product_lineage_uuid: held}``, omitting lineages the seat holds
    none of. One definition serves both, so a page listing many products and
    the purchase command cannot disagree about what a student holds.
    """
    lineages = [uuid for uuid in product_lineage_uuids if uuid]
    if not lineages:
        return {}
    events = EntitlementEvent.query.filter(
        EntitlementEvent.class_id == class_id,
        EntitlementEvent.target_seat_id == seat_id,
        EntitlementEvent.product_id.in_(lineages),
    ).all()
    # A used hall pass is ended by its log, not by an event (FEAT-PROD-002 §III).
    terminal = ended_entitlement_ids(
        class_id, {event.entitlement_id for event in events if event.event_type == "GRANTED"}
    )
    held: dict[str, int] = {}
    for event in events:
        if event.event_type == "GRANTED" and event.entitlement_id not in terminal:
            held[event.product_id] = held.get(event.product_id, 0) + 1
    return held


def ensure_within_holding_limit(
    *,
    class_id: str,
    seat_id: int,
    product_lineage_uuid: str | None,
    entitlement_type: str,
    holding_limit: int | None,
    grant_quantity: int,
) -> None:
    """Refuse a grant that would exceed the product's holding limit.

    The limit is source-independent (DOM-STORE-001 §VIII.A): purchase, teacher
    grant and rent perk all count toward it and all are bound by it. A grant
    that would exceed it is refused whole, never trimmed to fit (SPEC-STORE-001
    §V.A), and PRIVILEGE is hard-set to one. The caller must hold the target
    seat's row lock so the count cannot race a concurrent grant.
    """
    # PRIVILEGE is hard-set to one; so is COLLECTIVE_GOAL, one buy-in per
    # student (owner ruling 2026-10-07).
    limit = 1 if entitlement_type in {"PRIVILEGE", "COLLECTIVE_GOAL"} else holding_limit
    if limit is None or not product_lineage_uuid:
        return
    on_hand = get_active_holding_quantity(
        class_id=class_id, seat_id=seat_id, product_lineage_uuid=product_lineage_uuid
    )
    if on_hand + grant_quantity > limit:
        raise HoldingLimitExceeded(
            holding_limit=limit, on_hand=on_hand, grant_quantity=grant_quantity
        )


def _ensure_product_holding_limit(
    seat: Seat,
    *,
    entitlement_type: str,
    product_lineage_uuid: str | None,
    policy_uuid: str | None,
    grant_quantity: int,
) -> None:
    """Apply the holding limit of the exact product version being granted."""
    if not product_lineage_uuid or not policy_uuid:
        return
    holding_limit = (
        db.session.query(StoreProduct.holding_limit)
        .filter_by(class_id=seat.class_id, policy_uuid=policy_uuid)
        .scalar()
    )
    ensure_within_holding_limit(
        class_id=seat.class_id,
        seat_id=seat.id,
        product_lineage_uuid=product_lineage_uuid,
        entitlement_type=entitlement_type,
        holding_limit=holding_limit,
        grant_quantity=grant_quantity,
    )


def grant_hall_passes(
    seat: Seat,
    quantity: int,
    *,
    actor_seat_id: int | None = None,
    trigger_id: str | None = None,
    correlation_id: str | None = None,
    acquisition_type: str = "GRANT",
    product_lineage_uuid: str | None = None,
    policy_uuid: str | None = None,
) -> int:
    """Grant hall passes by appending one EntitlementEvent per pass.

    Per DOM-STORE-001 §VII and FEAT-STOR-001 §VII.B: one event per unit,
    same correlation_id across the batch.

    Args:
        seat: Target seat receiving passes.
        quantity: Number of passes to grant (must be positive).
        actor_seat_id: Seat performing the action. Defaults to target seat.
        trigger_id: Optional trigger identifier for payload lineage.
        correlation_id: Cross-domain lineage ID. Generated if not provided.
        acquisition_type: GRANT (teacher direct), PURCHASE, or PERK (rent).
        product_lineage_uuid: Store product the passes came from, when the
            grant originates from a catalog item. DOM-STORE-001 §VII.A wants a
            product on every entitlement; a bare teacher-issued pass has none,
            so this stays optional.
        policy_uuid: The exact product version, frozen into the payload so the
            terms can be recovered after the teacher edits the product.
    """
    _VALID_ACQUISITION_TYPES = ("GRANT", "PURCHASE", "PERK")
    if acquisition_type not in _VALID_ACQUISITION_TYPES:
        raise ValueError(f"acquisition_type must be one of {_VALID_ACQUISITION_TYPES}")

    grant_quantity = int(quantity)
    if grant_quantity <= 0:
        raise ValueError("Hall-pass grant quantity must be positive")
    _ensure_product_holding_limit(
        seat,
        entitlement_type="HALL_PASS",
        product_lineage_uuid=product_lineage_uuid,
        policy_uuid=policy_uuid,
        grant_quantity=grant_quantity,
    )

    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    grant_correlation_id = correlation_id or generate_correlation_id()
    resolved_actor = actor_seat_id if actor_seat_id is not None else seat.id
    for index in range(grant_quantity):
        entitlement_id = _generate_entitlement_id()
        event = EntitlementEvent(
            class_id=seat.class_id,
            target_seat_id=seat.id,
            actor_seat_id=resolved_actor,
            entitlement_id=entitlement_id,
            product_id=product_lineage_uuid,
            entitlement_type="HALL_PASS",
            acquisition_type=acquisition_type,
            event_type="GRANTED",
            correlation_id=grant_correlation_id,
            payload={
                "source": "grant_hall_passes",
                "trigger_id": f"{trigger_id}:{index + 1}" if trigger_id else entitlement_id,
                **({"policy_uuid": policy_uuid} if policy_uuid else {}),
            },
            timestamp=now,
        )
        db.session.add(event)
    db.session.flush()
    return get_hall_pass_balance(seat.id, seat.class_id)


_STORE_GRANT_ENTITLEMENT_TYPES = ("IMMEDIATE_USE", "DELAYED_USE", "PRIVILEGE")


def grant_store_entitlements(
    seat: Seat,
    quantity: int,
    *,
    entitlement_type: str,
    product_lineage_uuid: str,
    policy_uuid: str,
    actor_seat_id: int | None = None,
    trigger_id: str | None = None,
    correlation_id: str | None = None,
    acquisition_type: str = "GRANT",
) -> list[str]:
    """Grant non-hall-pass store entitlements without a purchase.

    Used when a student receives a catalog item for a reason other than buying
    it — today, satisfying rent. Per FEAT-STOR-001 §VII.E each unit is its own
    entitlement lifecycle, so ``quantity`` units produce ``quantity`` rows
    sharing one ``correlation_id``; the count is then derivable and is
    deliberately not stored (DOM-STORE-001 §VII.A).

    Hall passes keep their own function because their balance is derived by a
    dedicated reader.

    Returns the entitlement ids created.
    """
    if entitlement_type not in _STORE_GRANT_ENTITLEMENT_TYPES:
        raise ValueError(
            f"entitlement_type must be one of {_STORE_GRANT_ENTITLEMENT_TYPES}"
        )
    if acquisition_type not in ("GRANT", "PURCHASE", "PERK"):
        raise ValueError("acquisition_type must be one of ('GRANT', 'PURCHASE', 'PERK')")
    if not product_lineage_uuid:
        raise ValueError("product_lineage_uuid is required for store entitlements")

    grant_quantity = int(quantity)
    if grant_quantity <= 0:
        raise ValueError("Entitlement grant quantity must be positive")
    _ensure_product_holding_limit(
        seat,
        entitlement_type=entitlement_type,
        product_lineage_uuid=product_lineage_uuid,
        policy_uuid=policy_uuid,
        grant_quantity=grant_quantity,
    )

    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    grant_correlation_id = correlation_id or generate_correlation_id()
    resolved_actor = actor_seat_id if actor_seat_id is not None else seat.id

    entitlement_ids = []
    for index in range(grant_quantity):
        entitlement_id = _generate_entitlement_id()
        entitlement_ids.append(entitlement_id)
        db.session.add(
            EntitlementEvent(
                class_id=seat.class_id,
                target_seat_id=seat.id,
                actor_seat_id=resolved_actor,
                entitlement_id=entitlement_id,
                product_id=product_lineage_uuid,
                entitlement_type=entitlement_type,
                acquisition_type=acquisition_type,
                event_type="GRANTED",
                correlation_id=grant_correlation_id,
                payload={
                    "source": "grant_store_entitlements",
                    "policy_uuid": policy_uuid,
                    "trigger_id": (
                        f"{trigger_id}:{index + 1}" if trigger_id else entitlement_id
                    ),
                },
                timestamp=now,
            )
        )
    db.session.flush()
    return entitlement_ids


def grant_insurance_entitlement(
    seat: Seat,
    policy_uuid: str,
    *,
    actor_seat_id: int | None = None,
    correlation_id: str | None = None,
    granted_at=None,
    continues_entitlement_id: str | None = None,
) -> str:
    """Grant one INSURANCE coverage entitlement (acquisition_type=PURCHASE).

    ``continues_entitlement_id`` marks a continuation after a policy edit
    (DOM-STORE-001 §VIII.E.1): coverage the student already held, carried onto
    the successor version, so no waiting period applies to it.

    ``granted_at`` is the purchase instant the coordinating FEAT resolved
    canonically (the start of the first coverage period, DOM-STORE-001
    §VIII.E.1); omitted, the canonical current time.

    The immutable insurance definition is referenced by ``policy_uuid`` carried in
    the event payload — ``EntitlementEvent.product_id`` names a *store* product
    lineage and is not used for insurance. Policy terms are retrieved later by resolving that
    ``policy_uuid`` (the row is immutable), never snapshotted into the payload
    (DOM-STORE-001 §VII.A forbids duplicating policy rules).

    Idempotent on ``correlation_id``: a replay of the same purchase returns the
    existing grant's ``entitlement_id`` rather than writing a second grant.

    Returns the entitlement_id of the coverage grant.
    """
    if not policy_uuid:
        raise ValueError("grant_insurance_entitlement requires a policy_uuid")

    grant_correlation_id = correlation_id or generate_correlation_id()
    resolved_actor = actor_seat_id if actor_seat_id is not None else seat.id

    existing = (
        EntitlementEvent.query
        .filter_by(
            class_id=seat.class_id,
            target_seat_id=seat.id,
            entitlement_type="INSURANCE",
            event_type="GRANTED",
            correlation_id=grant_correlation_id,
        )
        .first()
    )
    if existing is not None:
        return existing.entitlement_id

    entitlement_id = _generate_entitlement_id()
    event = EntitlementEvent(
        class_id=seat.class_id,
        target_seat_id=seat.id,
        actor_seat_id=resolved_actor,
        entitlement_id=entitlement_id,
        product_id=None,
        entitlement_type="INSURANCE",
        acquisition_type="PURCHASE",
        event_type="GRANTED",
        correlation_id=grant_correlation_id,
        payload={
            "source": "grant_insurance_entitlement",
            "policy_uuid": policy_uuid,
            **({"continues_entitlement_id": continues_entitlement_id} if continues_entitlement_id else {}),
        },
        timestamp=granted_at or canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
    )
    db.session.add(event)
    db.session.flush()
    return entitlement_id


def remove_hall_passes(
    seat: Seat,
    quantity: int,
    *,
    actor_seat_id: int | None = None,
    correlation_id: str | None = None,
) -> int:
    """Revoke unused direct grants only; purchases require Ledger reversal."""
    quantity_to_remove = int(quantity or 0)
    if quantity_to_remove <= 0:
        raise ValueError("Hall-pass removal quantity must be positive")
    # revoke_entitlement below locks {target, actor} ascending on its own, but
    # locking only the target here first still leaves the same half-open
    # window: a concurrent writer could take the (lower-id) actor seat and
    # wait on this target between this lock and revoke_entitlement's own
    # (CodeRabbit review on PR #1832). Lock both here, ascending, up front.
    resolved_actor_seat_id = actor_seat_id if actor_seat_id is not None else seat.id
    for sid in sorted({seat.id, resolved_actor_seat_id}):
        lock_hall_pass_holder(sid, seat.class_id)
    grants = EntitlementEvent.query.filter_by(
        class_id=seat.class_id, target_seat_id=seat.id,
        entitlement_type="HALL_PASS", event_type="GRANTED", acquisition_type="GRANT",
    ).order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc()).all()
    ids = [grant.entitlement_id for grant in grants]
    unavailable = ended_entitlement_ids(seat.class_id, ids) | entitlements_with_pending_action(seat.class_id, ids)
    available = [
        grant for grant in grants
        if grant.entitlement_id not in unavailable and not entitlement_past_expiry(grant)
    ]
    if len(available) < quantity_to_remove:
        raise ValueError(
            "Not enough unused teacher-granted hall passes. Purchased passes, rent perks, "
            "and passes with a request waiting cannot be removed here."
        )
    removal_correlation = correlation_id or generate_correlation_id()
    for grant in available[:quantity_to_remove]:
        revoke_entitlement(
            class_id=seat.class_id, target_seat_id=seat.id,
            actor_seat_id=resolved_actor_seat_id,
            entitlement_id=grant.entitlement_id, product_id=grant.product_id,
            entitlement_type="HALL_PASS", acquisition_type="GRANT",
            correlation_id=removal_correlation, payload={"source": "remove_hall_passes"},
        )
    db.session.flush()
    return get_hall_pass_balance(seat.id, seat.class_id)


def _available_hall_pass_grant(seat_id: int, class_id: str) -> EntitlementEvent | None:
    """Find the oldest exercisable hall pass grant (FIFO)."""
    grants = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.entitlement_type == "HALL_PASS",
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.entitlement_id.isnot(None),
        )
        .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
        .all()
    )
    ids = [grant.entitlement_id for grant in grants]
    # A pass named by a waiting request is reserved for it (owner ruling
    # 2026-10-09): only that request's approval or rejection resolves it.
    unavailable = ended_entitlement_ids(class_id, ids) | entitlements_with_pending_action(class_id, ids)
    for grant in grants:
        # Expired between sweeps still counts as expired (FEAT-STOR-002 §VIII).
        if grant.entitlement_id not in unavailable and not entitlement_past_expiry(grant):
            return grant
    return None


def get_available_hall_pass_grant(seat_id: int, class_id: str) -> EntitlementEvent | None:
    """Return the oldest usable hall pass (FIFO), writing nothing.

    Approval uses the pass by naming it in ``hall_pass_logs.hall_pass_id``
    (FEAT-PROD-002 §III); no entitlement event is written for the use.
    """
    return _available_hall_pass_grant(seat_id, class_id)


def consume_entitlement(
    *,
    entitlement_id: str,
    class_id: str,
    target_seat_id: int,
    actor_seat_id: int,
    product_id: int | None,
    entitlement_type: str,
    acquisition_type: str,
    correlation_id: str,
    payload: dict | None = None,
    consumed_at=None,
) -> EntitlementEvent:
    """Record a CONSUMED terminal event for a generic entitlement.

    Per DOM-STORE-001 §VIII: terminal events reuse the grant's entitlement_id
    to preserve lineage. Refuses an entitlement the class did not grant to the
    target seat, one already ended or past expiry, and hall passes and insurance.

    ``consumed_at`` is the instant a coordinating purchase gave its grant, so an
    immediate-use item is granted and consumed at one time.
    """
    # Seat-then-class (INV-LED-015, DOM-LED-001 §VII): see expire_entitlement's
    # own comment -- the event this always flushes below carries a foreign key
    # to actor_seat_id as well as target_seat_id, so both must be locked
    # ascending before any seat-specific work, not just target (and not only
    # when entitlement_type == "HALL_PASS").
    for sid in sorted({target_seat_id, actor_seat_id}):
        lock_hall_pass_holder(sid, class_id)
    grant = require_seat_grant(entitlement_id, class_id, target_seat_id)
    # A hall pass is used through hall_pass_logs (FEAT-STOR-002 §VII); insurance
    # is never consumed (DOM-STORE-001 §VIII.B).
    if grant.entitlement_type in ("HALL_PASS", "INSURANCE"):
        raise ValueError(f"A {grant.entitlement_type} entitlement is not consumed by Store")
    terminal = get_entitlement_lineage_terminal_event(entitlement_id, class_id)
    if terminal is not None:
        raise ValueError(
            f"Entitlement {entitlement_id} already has terminal event: "
            f"{terminal.event_type}"
        )
    _require_endable_by_use_or_withdrawal(grant, payload)

    now = consumed_at or canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    event = EntitlementEvent(
        class_id=class_id,
        target_seat_id=target_seat_id,
        actor_seat_id=actor_seat_id,
        entitlement_id=entitlement_id,
        product_id=product_id,
        entitlement_type=entitlement_type,
        acquisition_type=acquisition_type,
        event_type="CONSUMED",
        correlation_id=correlation_id,
        payload=payload,
        timestamp=now,
    )
    db.session.add(event)
    db.session.flush()
    return event


def expire_entitlement(
    *,
    entitlement_id: str,
    class_id: str,
    target_seat_id: int,
    actor_seat_id: int,
    product_id: int | None,
    entitlement_type: str,
    acquisition_type: str,
    correlation_id: str,
    payload: dict | None = None,
    effective_at=None,
    rent_boundary_at=None,
    reference_time_utc=None,
) -> EntitlementEvent:
    """Record an EXPIRED terminal event for an entitlement (FEAT-STOR-002 §VIII/§XV).

    ``effective_at`` is the lawful boundary the expiry takes effect at (an
    insurance termination instant or nonpayment deadline, which a scheduled job
    may reach late); the event is stamped with it so usability "at or before a
    reference time" reads the boundary, not the moment the job ran. Omitted,
    the canonical current time.

    ``rent_boundary_at`` is the end of a rent perk's period, judged against
    ``reference_time_utc`` (the rent run's instant; omitted, the current time).
    It proves the boundary only and does not set the event's timestamp.

    Expiration is the lawful terminal disposition when a coverage/validity boundary
    has been reached (FEAT-STOR-002 §VIII). Refuses an entitlement the class did
    not grant to the target seat, and one with no reached boundary. Reuses
    the grant's ``entitlement_id`` to preserve lineage; exactly one terminal event
    per lineage (DOM-STORE-001 §VIII).

    For insurance this is the ONLY lawful terminal disposition — coverage is never
    revoked or refunded (FEAT-STOR-002 §IX.C); it expires at its boundary.

    Idempotent: an already-EXPIRED lineage returns its existing event. A conflicting
    terminal disposition (e.g. REVOKED) fails closed.
    """
    # Seat-then-class (INV-LED-015, DOM-LED-001 §VII): the event this always
    # flushes below carries a foreign key to actor_seat_id as well as
    # target_seat_id, so Postgres takes an implicit FOR KEY SHARE lock on the
    # actor seat at insert time regardless of entitlement_type. Locking only
    # the target (the former scope of the call below, gated to
    # _STORE_EXPIRING_TYPES) left the actor seat -- the teacher's, at every
    # call site -- to be locked later via that implicit check, in whatever
    # order the two ids fall: the same deadlock shape #1640's payroll fix
    # closed elsewhere (Codex review on PR #1832). Lock both ascending,
    # unconditionally, before any seat-specific work.
    for sid in sorted({target_seat_id, actor_seat_id}):
        lock_hall_pass_holder(sid, class_id)
    # A request sent before the boundary stays with the teacher (DOM-STORE-001
    # §IX); the lock above makes that check and a concurrent request mutually
    # exclusive.
    grant = require_seat_grant(entitlement_id, class_id, target_seat_id)
    if grant.entitlement_type in _STORE_EXPIRING_TYPES:
        if entitlements_with_pending_action(class_id, [entitlement_id]):
            raise ValueError(f"Entitlement {entitlement_id} has a request waiting and cannot be ended")
    existing = get_entitlement_lineage_terminal_event(entitlement_id, class_id)
    if existing is not None:
        if existing.event_type == "EXPIRED":
            return existing  # idempotent replay
        raise ValueError(
            f"Entitlement {entitlement_id} already has terminal event: "
            f"{existing.event_type}"
        )
    if hall_pass_use_log(entitlement_id, class_id) is not None:
        raise ValueError(f"Entitlement {entitlement_id} is a hall pass already used")
    _require_boundary_reached(grant, effective_at, rent_boundary_at, reference_time_utc)

    now = effective_at or canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    event = EntitlementEvent(
        class_id=class_id,
        target_seat_id=target_seat_id,
        actor_seat_id=actor_seat_id,
        entitlement_id=entitlement_id,
        product_id=product_id,
        entitlement_type=entitlement_type,
        acquisition_type=acquisition_type,
        event_type="EXPIRED",
        correlation_id=correlation_id,
        payload=payload,
        timestamp=now,
    )
    db.session.add(event)
    db.session.flush()
    return event


def revoke_entitlement(
    *,
    entitlement_id: str,
    class_id: str,
    target_seat_id: int,
    actor_seat_id: int,
    product_id: int | None,
    entitlement_type: str,
    acquisition_type: str,
    correlation_id: str,
    payload: dict | None = None,
) -> EntitlementEvent:
    """Record a REVOKED terminal event for an entitlement.

    Refuses an entitlement the class did not grant to the target seat, one
    already ended or past expiry, and insurance. The caller establishes the
    authority to revoke. One terminal event per lineage (DOM-STORE-001
    §VIII), so a lineage that already terminated fails closed.
    """
    # The event row below always references target_seat_id and actor_seat_id
    # via foreign key, which takes an implicit lock on each at insert time
    # regardless of entitlement_type. Lock both now, ascending, so this never
    # races a payroll/reconciliation writer locking the same seats in order.
    for sid in sorted({target_seat_id, actor_seat_id}):
        lock_hall_pass_holder(sid, class_id)
    grant = require_seat_grant(entitlement_id, class_id, target_seat_id)
    if grant.entitlement_type == "INSURANCE":  # FEAT-STOR-002 §IX.C
        raise ValueError("Insurance coverage is never revoked")
    terminal = get_entitlement_lineage_terminal_event(entitlement_id, class_id)
    if terminal is not None:
        raise ValueError(
            f"Entitlement {entitlement_id} already has terminal event: "
            f"{terminal.event_type}"
        )
    if hall_pass_use_log(entitlement_id, class_id) is not None:
        raise ValueError(f"Entitlement {entitlement_id} is a hall pass already used")
    _require_endable_by_use_or_withdrawal(grant, payload)

    event = EntitlementEvent(
        class_id=class_id,
        target_seat_id=target_seat_id,
        actor_seat_id=actor_seat_id,
        entitlement_id=entitlement_id,
        product_id=product_id,
        entitlement_type=entitlement_type,
        acquisition_type=acquisition_type,
        event_type="REVOKED",
        correlation_id=correlation_id,
        payload=payload,
        timestamp=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
    )
    db.session.add(event)
    db.session.flush()
    return event


def revoke_reversed_purchase_grants(
    grants: list[EntitlementEvent],
    *,
    reversed_transaction_id: int,
    reason: str,
    actor_seat_id: int,
    request_facts: dict[str, dict],
) -> list[EntitlementEvent]:
    """Revoke every grant a reversed purchase produced (SPEC-OPS-001 §3.3).

    The caller has already passed the reversal eligibility gate (§3.4). The
    payload names the reversed purchase, not the compensating row, so a reader
    can tell a revocation the money compelled from one a teacher chose
    (INV-OPS-002).
    """
    return [
        revoke_entitlement(
            entitlement_id=grant.entitlement_id,
            class_id=grant.class_id,
            target_seat_id=grant.target_seat_id,
            actor_seat_id=actor_seat_id,
            product_id=grant.product_id,
            entitlement_type=grant.entitlement_type,
            acquisition_type=grant.acquisition_type,
            correlation_id=grant.correlation_id,
            payload={"reason": reason, "reversed_transaction_id": reversed_transaction_id,
                     **request_facts[grant.entitlement_id]},
        )
        for grant in grants
    ]


def expire_rent_perks(
    *,
    correlation_id: str,
    class_id: str,
    actor_seat_id: int,
    boundary_at,
    reference_time_utc=None,
) -> int:
    """Expire every perk granted for a rent obligation at its cycle boundary.

    DOM-OBL-001 §IX.9: at a rent boundary, previously granted rent perks expire
    regardless of whether the policy UUID stays the same. DOM-STORE-001 states
    the same for every rent-granted entitlement, and SPEC-STORE-001 §V.A derives
    a rent-linked entitlement's expiration from the rent cycle for every
    rent-linkable type, not only hall passes.

    Finds all active PERK grants sharing the correlation_id from the rent
    obligation and records EXPIRED for each through ``expire_entitlement``.
    ``boundary_at`` is the end of that rent period, from Obligations.

    Returns the count of entitlements expired.
    """
    # Every perk grant's EXPIRED event below references both its target seat
    # and actor_seat_id via foreign key, which takes an implicit lock on each
    # at insert time regardless of entitlement_type. Lock the whole set,
    # ascending, up front so this never races a payroll/reconciliation writer
    # locking the same seats in order.
    target_ids = {
        row[0]
        for row in db.session.query(EntitlementEvent.target_seat_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.correlation_id == correlation_id,
            EntitlementEvent.acquisition_type == "PERK",
            EntitlementEvent.event_type == "GRANTED",
        )
        .distinct()
        .all()
    }
    for sid in sorted(target_ids | {actor_seat_id}):
        lock_hall_pass_holder(sid, class_id)

    # Lock grant rows to serialize concurrent expiration attempts (FOR UPDATE).
    grants = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.correlation_id == correlation_id,
            EntitlementEvent.acquisition_type == "PERK",
            EntitlementEvent.event_type == "GRANTED",
        )
        .with_for_update()
        .all()
    )

    expired_count = 0
    ids = [grant.entitlement_id for grant in grants]
    # A used pass is already spent, and a pass with a request waiting cannot be
    # removed while it waits (owner ruling 2026-10-09); expiry skips both.
    ended = ended_entitlement_ids(class_id, ids) | entitlements_with_pending_action(class_id, ids)
    for grant in grants:
        # A used pass is already spent; expiring it would end it twice.
        if grant.entitlement_id in ended:
            continue
        expire_entitlement(
            entitlement_id=grant.entitlement_id,
            class_id=class_id,
            target_seat_id=grant.target_seat_id,
            actor_seat_id=actor_seat_id,
            product_id=grant.product_id,
            entitlement_type=grant.entitlement_type,
            acquisition_type=grant.acquisition_type,
            correlation_id=correlation_id,
            payload={"source": "expire_rent_perks"},
            rent_boundary_at=boundary_at,
            reference_time_utc=reference_time_utc,
        )
        expired_count += 1

    return expired_count
