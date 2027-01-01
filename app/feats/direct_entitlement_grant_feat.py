"""
FEAT-STOR-004: Direct Entitlement Grant

Teacher hall-pass adjustments (DOM-STORE-001 §VIII.E.6). They need no catalog
product: adding passes writes GRANTED events, removing unused direct grants
runs under FEAT-STOR-002.
"""

from __future__ import annotations

import hashlib

from app.extensions import db
from app.feats.base import FEATContext
from app.models import Seat, EntitlementEvent
from app.services.context_resolver import CanonicalContext


def execute_hall_pass_adjustment(
    *,
    canonical_context: CanonicalContext,
    target_seat_id: int,
    quantity: int,
    operation: str,
    idempotency_key: str,
) -> int:
    """Apply one replay-safe teacher adjustment without a catalog product."""
    from app.services.entitlement_service import (
        can_adjust_hall_passes, get_hall_pass_balance, grant_hall_passes,
        lock_hall_pass_holder, remove_hall_passes,
    )

    if operation not in {"add", "remove"}:
        raise ValueError("Unsupported hall-pass adjustment operation")
    if type(quantity) is not int or not 1 <= quantity <= 100:
        raise ValueError("Hall-pass quantity must be between 1 and 100 per adjustment")
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise ValueError("An adjustment request identifier is required")
    ctx = canonical_context
    if not can_adjust_hall_passes(ctx):
        raise ValueError("Teacher authority is required")

    # Hall-pass use carries this lineage into a VARCHAR(100) log field.
    correlation_id = f"corr_{hashlib.sha256(idempotency_key.encode()).hexdigest()}"
    feat = "FEAT-STOR-004" if operation == "add" else "FEAT-STOR-002"
    with FEATContext(feat, correlation_id=correlation_id, idempotency_key=idempotency_key):
        # grant_hall_passes / remove_hall_passes below write EntitlementEvent
        # rows that unconditionally reference both target_seat_id and
        # ctx.seat_id (the actor) by foreign key; remove_hall_passes also
        # locks both ascending on its own before touching any grant row. But
        # locking only the target here, ahead of that, still leaves the same
        # half-open window one level up -- the exact shape CodeRabbit flagged
        # in this call site specifically (PR #1832). Lock both, ascending,
        # before any seat-specific work.
        for sid in sorted({target_seat_id, ctx.seat_id}):
            lock_hall_pass_holder(sid, ctx.class_id)
        target = db.session.query(Seat).filter_by(id=target_seat_id, class_id=ctx.class_id).one_or_none()
        if target is None or target.role != "student" or target.claimed_at is None or target.user_id is None:
            raise ValueError("A claimed student seat is required")
        existing = EntitlementEvent.query.filter_by(
            class_id=ctx.class_id, target_seat_id=target.id,
            entitlement_type="HALL_PASS", correlation_id=correlation_id,
        ).all()
        expected_event = "GRANTED" if operation == "add" else "REVOKED"
        if existing:
            if len(existing) != quantity or any(
                event.event_type != expected_event or event.actor_seat_id != ctx.seat_id
                for event in existing
            ):
                raise ValueError("This adjustment request was already used with different inputs")
            return get_hall_pass_balance(target.id, ctx.class_id)
        if operation == "add":
            return grant_hall_passes(
                target, quantity, actor_seat_id=ctx.seat_id,
                correlation_id=correlation_id, acquisition_type="GRANT",
            )
        return remove_hall_passes(
            target, quantity, actor_seat_id=ctx.seat_id, correlation_id=correlation_id,
        )
