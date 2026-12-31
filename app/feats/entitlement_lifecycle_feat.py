from __future__ import annotations

from typing import Any

import sqlalchemy as sa

from app.extensions import db
from app.feats.base import requires_feat_context
from app.models import PendingAction


def _require_seat_grant(entitlement_id: str, class_id: str, seat_id: int) -> None:
    """FEAT-STOR-002 §V: the entitlement exists and belongs to this class and seat."""
    from app.services.entitlement_read_service import latest_entitlement_grant

    grant = latest_entitlement_grant(entitlement_id, class_id)
    if grant is None or grant.target_seat_id != seat_id:
        raise ValueError("This item is not available.")


@requires_feat_context("FEAT-STOR-002")
def execute_use_item_immediate(
    *,
    entitlement_id: str,
    class_id: str,
    target_seat_id: int,
    product_id: int,
    entitlement_type: str,
    acquisition_type: str,
    item_type: str,
    details: str | None,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Execute immediate item consumption."""
    from app.services.entitlement_service import consume_entitlement

    _require_seat_grant(entitlement_id, class_id, target_seat_id)

    consume_entitlement(
        entitlement_id=entitlement_id,
        class_id=class_id,
        target_seat_id=target_seat_id,
        actor_seat_id=target_seat_id,
        product_id=product_id,
        entitlement_type=entitlement_type,
        acquisition_type=acquisition_type,
        correlation_id=correlation_id or f"immediate_use_{entitlement_id}",
        payload={
            "outcome": "APPROVED",
            "source": "api.use_item",
            "item_type": item_type,
            "details": details,
        },
    )


@requires_feat_context("FEAT-STOR-002")
def execute_use_item_request(
    *,
    class_id: str,
    seat_id: int,
    entitlement_id: str,
    action_payload: dict[str, Any],
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Create a pending action for item use request.

    Availability is rechecked under the holder lock the expiry sweep also
    takes, so an item cannot gain a request after it has expired.
    """
    from app.services.entitlement_read_service import (
        entitlements_with_pending_action,
        is_entitlement_exercisable,
    )
    from app.services.entitlement_service import lock_hall_pass_holder

    lock_hall_pass_holder(seat_id, class_id)
    _require_seat_grant(entitlement_id, class_id, seat_id)
    if not is_entitlement_exercisable(entitlement_id, class_id):
        raise ValueError("This item has expired or has already been used.")
    if entitlements_with_pending_action(class_id, [entitlement_id]):
        raise ValueError("A request for this item is already waiting for your teacher.")
    pending_action = PendingAction(
        class_id=class_id,
        seat_id=seat_id,
        entitlement_id=entitlement_id,
        correlation_id=correlation_id or idempotency_key or f"pending_{entitlement_id}",
        authoritative_feat="FEAT-STOR-002",
        payload=action_payload,
    )
    db.session.add(pending_action)


def _request_facts(pending_action: PendingAction) -> dict[str, Any]:
    """The request facts a decision carries forward onto its durable event.

    DOM-STORE-001 §VII.B deletes the pending row on resolution, so whatever the
    teacher needs to read the decision later — what the student wrote, when
    they asked — has to travel onto the event that outlives it.
    """
    payload = pending_action.payload or {}
    submitted_at = pending_action.submitted_at
    return {
        "pending_action_id": pending_action.pending_action_id,
        "request_submitted_at": submitted_at.isoformat() if submitted_at else None,
        "details": payload.get("details") or None,
    }


def _lock_pending_action(pending_action: PendingAction) -> PendingAction:
    """Re-select and lock a pending action inside this FEAT's transaction.

    A lock the route took is gone by now: FEAT entry discards the route's
    read-only autobegin transaction (``is_discardable_read_autobegin``) to own
    a real top-level one. So the row is selected again here, by primary key
    and ``FOR UPDATE``, and a concurrent decision on the same request waits on
    it and then finds nothing left. The key is read from the instance's
    identity, so a row deleted meanwhile is not reloaded to learn it.
    """
    identity = sa.inspect(pending_action).identity
    pending_action_id = identity[0] if identity else pending_action.pending_action_id
    locked = (
        PendingAction.query.filter(PendingAction.pending_action_id == pending_action_id)
        .populate_existing()
        .with_for_update()
        .first()
    )
    if locked is None:
        raise ValueError("This pending action has already been resolved")
    return locked


def _lock_unresolved(pending_action: PendingAction, entitlement: Any, ctx: Any) -> PendingAction:
    from app.services.ledger_recovery_service import lock_ledger_seats

    # Seats before the request, the order settling a goal takes them, so the two cannot deadlock.
    lock_ledger_seats(entitlement.class_id, {entitlement.target_seat_id, ctx.seat_id})
    pending_action = _lock_pending_action(pending_action)
    payload = pending_action.payload or {}
    if payload.get("outcome") or payload.get("kind"):
        raise ValueError("Redemption request has already been resolved")
    if (
        pending_action.entitlement_id != entitlement.entitlement_id
        or pending_action.class_id != entitlement.class_id
        or pending_action.seat_id != entitlement.target_seat_id
    ):
        raise ValueError("Redemption request does not belong to this entitlement")
    return pending_action


GOAL_DECISION_REFUSED = (
    "A goal is redeemed or reversed for the whole class from its Store card. Return this request to close it."
)


def _refuse_goal_decision(entitlement: Any) -> None:
    """One student's share is never accepted or denied alone (DOM-STORE-001 §VIII.E.5)."""
    if entitlement.entitlement_type == "COLLECTIVE_GOAL":
        raise ValueError(GOAL_DECISION_REFUSED)


@requires_feat_context("FEAT-STOR-002")
def execute_approve_redemption(
    *,
    entitlement: Any,
    store_item: Any,
    pending_action: PendingAction,
    ctx: Any,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Approve a redemption: record CONSUMED and close the request.

    DOM-STORE-001 §VIII.E.4 records ``CONSUMED`` on successful redemption, and
    §VII.B requires the resolution to write that record and delete the pending
    action in one transaction. The decision is final: once the row is gone
    there is nothing left to decide, and the terminal event forbids another.
    """
    from app.services.entitlement_service import consume_entitlement
    from app.services.redemption_query_service import APPROVAL_SOURCE

    pending_action = _lock_unresolved(pending_action, entitlement, ctx)
    _refuse_goal_decision(entitlement)
    if store_item.item_type == "hall_pass":
        # A hall pass is exercised by Productivity through hall_pass_logs, never
        # by a Store-owned CONSUMED (FEAT-STOR-002 §VII), and its requests are
        # resolved by FEAT-PROD-002. The Store no longer accepts one.
        raise ValueError("Hall-pass requests are resolved from the Hall Passes page.")

    consume_entitlement(
        entitlement_id=entitlement.entitlement_id,
        class_id=entitlement.class_id,
        target_seat_id=entitlement.target_seat_id,
        actor_seat_id=ctx.seat_id,
        product_id=entitlement.product_id,
        entitlement_type=entitlement.entitlement_type,
        acquisition_type=entitlement.acquisition_type,
        correlation_id=pending_action.correlation_id,
        payload={
            "outcome": "APPROVED",
            "source": APPROVAL_SOURCE,
            "item_type": store_item.item_type,
            **_request_facts(pending_action),
        },
    )
    db.session.delete(pending_action)
    db.session.flush()


@requires_feat_context("FEAT-STOR-002")
def execute_goal_redemption(
    *,
    class_id: str,
    product_lineage_uuid: str,
    ctx: Any,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> int:
    """Redeem a met collective goal for the class.

    The reward is shared, so there is no individual redemption (owner ruling
    2026-12-23). The outcome is recorded once for the class, with ``CONSUMED``
    for every claimed contributor or for none; an unclaimed one is consumed by
    ``settle_goal_redemption`` once the seat is claimed again. Returns the number
    consumed now.
    """
    from app.services.store.collective_goals import (
        GOAL_MET, GOAL_REDEEMED, goal_reversal_state, lock_goal, record_goal_outcome,
    )
    from app.services.store_service import retire_lineage

    grants = lock_goal(class_id, product_lineage_uuid, ctx.seat_id)
    if goal_reversal_state(class_id, product_lineage_uuid) != GOAL_MET:
        raise ValueError("Only a goal that has been met and not yet redeemed can be redeemed.")
    record_goal_outcome(class_id, product_lineage_uuid, GOAL_REDEEMED)
    _consume_goal_contributions(grants, actor_seat_id=ctx.seat_id)
    retire_lineage(class_id, product_lineage_uuid)
    return len(grants)


@requires_feat_context("FEAT-STOR-002")
def settle_goal_redemption(
    *,
    class_id: str,
    product_lineage_uuid: str,
    actor_seat_id: int,
    idempotency_key: str,
    correlation_id: str | None = None,
) -> int:
    """Consume the share of contributors who were unclaimed when their goal was redeemed."""
    from app.services.store.collective_goals import GOAL_REDEEMED, goal_reversal_state, lock_goal

    grants = lock_goal(class_id, product_lineage_uuid, actor_seat_id)
    if goal_reversal_state(class_id, product_lineage_uuid) != GOAL_REDEEMED:
        raise ValueError("This goal has not been redeemed for the class.")
    _consume_goal_contributions(grants, actor_seat_id=actor_seat_id)
    return len(grants)


def _consume_goal_contributions(grants, *, actor_seat_id: int) -> None:
    from app.services.entitlement_service import consume_entitlement
    from app.services.redemption_query_service import GOAL_REDEMPTION_SOURCE

    for grant in grants:
        consume_entitlement(
            entitlement_id=grant.entitlement_id,
            class_id=grant.class_id,
            target_seat_id=grant.target_seat_id,
            actor_seat_id=actor_seat_id,
            product_id=grant.product_id,
            entitlement_type=grant.entitlement_type,
            acquisition_type=grant.acquisition_type,
            correlation_id=grant.correlation_id,
            payload={"source": GOAL_REDEMPTION_SOURCE, "item_type": "collective",
                     **close_goal_request(grant)},
        )


def close_goal_request(grant) -> dict[str, Any]:
    """Delete the redemption request a contribution may still have; return its facts.

    Students can no longer ask to use a contribution, but older requests remain
    (DOM-STORE-001 §VII.B). A domain command, called inside the settling FEAT.
    """
    from app.services.entitlement_read_service import pending_action_for_entitlement

    request = pending_action_for_entitlement(grant.entitlement_id, grant.class_id)
    if request is None:
        return {}
    facts = _request_facts(request)
    db.session.delete(request)
    return facts


@requires_feat_context("FEAT-STOR-002")
def execute_deny_redemption(
    *,
    entitlement: Any,
    store_item: Any,
    pending_action: PendingAction,
    ctx: Any,
    decision_note: str | None = None,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Deny a redemption: record REVOKED and close the request.

    While a request waits, the only record is its pending action; the
    entitlement's terminal event is written when the request is resolved
    (owner ruling 2026-10-03): ``CONSUMED`` for an approval, ``REVOKED`` for a
    denial (DOM-STORE-001 §VIII.E.4), nothing for a return.

    A redemption request is a use. Refunds and voids belong to the stage
    before it, while the student holds the item unused (SPEC-OPS-001
    §III–§V). Once the student asks, the teacher decides by the class's own
    norms, which CTH cannot know, so any request may be denied however the
    item was acquired, and a denial moves no money.
    """
    from app.services.entitlement_service import revoke_entitlement
    from app.services.redemption_query_service import DENIAL_SOURCE

    pending_action = _lock_unresolved(pending_action, entitlement, ctx)
    _refuse_goal_decision(entitlement)
    if store_item.item_type == "hall_pass":
        raise ValueError("Hall-pass requests are resolved from the Hall Passes page.")

    note = (decision_note or "").strip() or None
    revoke_entitlement(
        entitlement_id=entitlement.entitlement_id,
        class_id=entitlement.class_id,
        target_seat_id=entitlement.target_seat_id,
        actor_seat_id=ctx.seat_id,
        product_id=entitlement.product_id,
        entitlement_type=entitlement.entitlement_type,
        acquisition_type=entitlement.acquisition_type,
        correlation_id=pending_action.correlation_id,
        payload={
            "outcome": "DENIED",
            "source": DENIAL_SOURCE,
            "item_type": store_item.item_type,
            "decision_note": note[:500] if note else None,
            **_request_facts(pending_action),
        },
    )
    db.session.delete(pending_action)
    db.session.flush()


@requires_feat_context("FEAT-STOR-002")
def execute_return_redemption(
    *,
    entitlement: Any,
    pending_action: PendingAction,
    ctx: Any,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Return a redemption: close the request and give the item back unused.

    The third disposition beside approve and deny (owner ruling 2026-10-03).
    The teacher declines this request without spending the item, so the
    student still holds it and may ask again. No entitlement event is written:
    the entitlement's lifecycle did not move, and DOM-STORE-001 §VII.B deletes
    the pending action on resolution. A returned request therefore leaves no
    durable record of its own.
    """
    pending_action = _lock_unresolved(pending_action, entitlement, ctx)
    db.session.delete(pending_action)
    db.session.flush()


IMMEDIATE_USE_ACKNOWLEDGEMENT = "immediate_use_acknowledgement"


def record_immediate_use_acknowledgement(
    *,
    class_id: str,
    seat_id: int,
    entitlement_id: str,
    product_id: str | None,
    policy_uuid: str | None,
) -> PendingAction:
    """Queue an immediate-use purchase for the teacher (DOM-STORE-001 §VIII.E.3).

    A FEAT-STOR-002 domain command, not a FEAT entry: the purchase FEAT calls
    it inside its own transaction, the same way it coordinates the instant-use
    ``CONSUMED`` (FEAT-STOR-002 §X), so exactly one FEAT executes. The row is a
    reminder: the entitlement is already ``CONSUMED``, and the only resolution
    is the teacher marking it complete.
    """
    pending_action = PendingAction(
        class_id=class_id,
        seat_id=seat_id,
        entitlement_id=entitlement_id,
        correlation_id=f"immediate_use_ack:{class_id}:{entitlement_id}",
        authoritative_feat="FEAT-STOR-002",
        payload={
            "kind": IMMEDIATE_USE_ACKNOWLEDGEMENT,
            "product_id": product_id,
            "policy_uuid": policy_uuid,
        },
    )
    db.session.add(pending_action)
    return pending_action


@requires_feat_context("FEAT-STOR-002")
def execute_complete_immediate_use(
    *,
    pending_action: PendingAction,
    ctx: Any,
    correlation_id: str | None = None,
    idempotency_key: str | None = None,
) -> None:
    """Mark an immediate-use purchase complete: delete its reminder.

    The only resolution an immediate-use pending action has (DOM-STORE-001
    §VIII.E.3). It writes no entitlement event, because the entitlement was
    already ``CONSUMED`` at purchase.
    """
    pending_action = _lock_pending_action(pending_action)
    if (pending_action.payload or {}).get("kind") != IMMEDIATE_USE_ACKNOWLEDGEMENT:
        raise ValueError("This is not an immediate-use purchase.")
    if pending_action.class_id != ctx.class_id:
        raise ValueError("This purchase is not in this class.")
    db.session.delete(pending_action)
    db.session.flush()
