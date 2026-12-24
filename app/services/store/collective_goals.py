"""Collective-goal state — the single read authority.

Three separate places need to agree on the answer to "has this goal been met?":
the student store (which draws the progress bar), the teacher store (which draws
the same bar per class), and the expiry sweep (which decides whose money gets
returned when a goal lapses). Before this module they disagreed: the student
route counted every ``GRANTED`` event while the teacher route additionally
required ``acquisition_type == "PURCHASE"``. A teacher-issued direct grant
therefore moved the student's bar but not the teacher's.

That disagreement stops being cosmetic the moment a sweep reads it, because the
count decides whether anyone is refunded. The ``PURCHASE`` filter is the correct
one and is what this module applies: a goal is a buy-in, and a seat that did not
pay did not join it (DOM-STORE-001 §5).

Everything here counts over ``product_lineage_uuid``, never ``policy_uuid`` — a
goal belongs to the product, so editing the listing mid-drive must not reset the
class to zero.
"""

from __future__ import annotations

from collections.abc import Collection
from types import SimpleNamespace

from app.extensions import db
from app.models import EntitlementEvent, Seat, StoreProduct
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)
from sqlalchemy.orm import aliased


def count_class_size(class_id: str) -> int:
    """Number of claimed student seats in the class.

    This is the denominator for a ``whole_class`` goal. Unclaimed seats are
    excluded — an empty desk cannot buy in, so counting it would make the goal
    permanently unreachable.
    """
    if not class_id:
        return 0
    return int(
        db.session.query(db.func.count(db.func.distinct(Seat.id)))
        .filter(
            Seat.class_id == class_id,
            Seat.claimed_at.isnot(None),
            Seat.role == "student",
        )
        .scalar()
        or 0
    )


def count_goal_participants(
    class_id: str,
    lineage_uuids: Collection[str],
) -> dict[str, int]:
    """Count distinct seats that have bought into each goal lineage.

    Returns ``{product_lineage_uuid: seat_count}``, omitting lineages with no
    participants. Distinct on ``target_seat_id`` because a collective goal is a
    headcount: buying twice does not make one student into two.

    Only buy-ins that still stand are counted, and the events that withdraw a
    buy-in are ``EXPIRED`` and ``REVOKED``. Once an unmet goal is expired its
    buy-ins receive terminal ``EXPIRED`` events and stop contributing, so the
    goal clears rather than displaying progress for a product that is no longer
    active; a reversal writes ``REVOKED`` and withdraws the buy-in the same way.

    ``CONSUMED`` is deliberately not in that set. It does not withdraw anything —
    it records that a student redeemed their share of a goal that was already
    met. Counting it as a withdrawal made a met goal decay back to unmet as
    students redeemed: 20 of 20 read as 12 of 20 once eight had claimed, and
    ``is_goal_met`` returned False again. The expiry sweep decides refunds from
    this count, so a delivered goal could later read as lapsed and refund
    buy-ins that had already been honoured.
    """
    lineages = [uuid for uuid in lineage_uuids if uuid]
    if not lineages or not class_id:
        return {}

    terminal_event = aliased(EntitlementEvent)
    terminal = (
        db.session.query(terminal_event.event_id)
        .filter(
            terminal_event.class_id == class_id,
            terminal_event.entitlement_id == EntitlementEvent.entitlement_id,
            terminal_event.event_type.in_(("EXPIRED", "REVOKED")),
        )
        .correlate(EntitlementEvent)
    )
    rows = (
        db.session.query(
            EntitlementEvent.product_id,
            db.func.count(db.func.distinct(EntitlementEvent.target_seat_id)).label(
                "seat_count"
            ),
        )
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id.in_(lineages),
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
            ~terminal.exists(),
        )
        .group_by(EntitlementEvent.product_id)
        .all()
    )
    return {row.product_id: int(row.seat_count or 0) for row in rows}


def resolve_goal_target(item: StoreProduct, class_size: int | None) -> int:
    """Resolve how many buy-ins this goal needs.

    A ``whole_class`` target floats with the roster, so it is resolved at read
    time rather than frozen onto the product. A ``fixed`` target is whatever the
    teacher typed.

    Returns 0 when the target cannot be resolved — an unconfigured ``fixed``
    goal, or a ``whole_class`` goal in a class with no claimed seats. Callers
    must treat 0 as "not yet answerable" and never as "already met"; see
    :func:`is_goal_met`.
    """
    if item.collective_goal_type == "whole_class":
        return int(class_size or 0)
    return int(item.collective_goal_target or 0)


def is_goal_met(participant_count: int, target: int) -> bool:
    """Whether a goal has been reached.

    Fails closed on an unresolvable target (``target <= 0``). The alternative —
    treating 0 as satisfied — would make an unconfigured goal read as complete
    and, at sweep time, silently deny refunds to everyone who bought in.
    """
    if target <= 0:
        return False
    return participant_count >= target


GOAL_OPEN = "OPEN"          # unmet and before its deadline: contributions still locked
GOAL_MET = "MET"            # met at some point: only the whole class may be reversed
GOAL_REDEEMED = "REDEEMED"  # redeemed for the class: final, no reversal at all
GOAL_CLOSED = "CLOSED"      # ended unmet, or not provably open


def goal_reversal_state(class_id: str, lineage_uuid: str) -> str:
    """What a teacher may still reverse on this goal (owner ruling 2026-12-23).

    Uses the count, target and deadline the expiry sweep uses, so a goal past its
    deadline is closed even before the sweep has run.
    """
    # A goal is redeemed for the whole class, so one record settles all of it.
    if db.session.query(
        EntitlementEvent.query.filter_by(
            class_id=class_id, product_id=lineage_uuid, event_type="CONSUMED"
        ).exists()
    ).scalar():
        return GOAL_REDEEMED
    product = (
        StoreProduct.query
        .filter_by(class_id=class_id, product_lineage_uuid=lineage_uuid)
        .order_by(StoreProduct.created_at.desc())
        .first()
    )
    if product is None:
        return GOAL_CLOSED
    if goal_was_met(product):
        return GOAL_MET
    if resolve_goal_target(product, count_class_size(class_id)) <= 0:
        return GOAL_CLOSED
    if product.collective_goal_expires_at is not None:
        context = SimpleNamespace(class_id=class_id)
        now = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="current_time",
        ).canonical_now_utc
        if not canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="later_than",
            candidate=product.collective_goal_expires_at, reference=now,
        ).is_later:
            return GOAL_CLOSED
    return GOAL_OPEN


def goal_was_met(product: StoreProduct) -> bool:
    """Whether the goal is met now, or was when its last payment came in."""
    class_id, lineage_uuid = product.class_id, product.product_lineage_uuid
    return is_goal_met(
        count_goal_participants(class_id, [lineage_uuid]).get(lineage_uuid, 0),
        resolve_goal_target(product, count_class_size(class_id)),
    ) or (
        product.collective_goal_type == "whole_class"
        and _whole_class_goal_was_met(class_id, lineage_uuid)
    )


def _whole_class_goal_was_met(class_id: str, lineage_uuid: str) -> bool:
    """Whether some buy-in completed the class as it stood at that moment.

    A whole-class target follows the roster, so a student who joins later makes a
    met goal read as unmet. The payment that met it settled it.
    """
    # One buy-in per seat, oldest first, so the n-th buy-in had n participants.
    return any(
        is_goal_met(participants, Seat.query.filter(
            Seat.class_id == class_id, Seat.role == "student", Seat.claimed_at <= grant.timestamp,
        ).count())
        for participants, grant in enumerate(standing_contributions(class_id, lineage_uuid), start=1)
    )


def frozen_contributor_refusal(class_id: str, seat_ids: Collection[int]) -> str | None:
    """Why nothing may be written on these seats, or None.

    An unclaimed seat is the subject of no economic event (DOM-IDEN-002 §VIII),
    and a goal is settled for everyone or no one, so one refuses the whole.
    """
    if Seat.query.filter(
        Seat.class_id == class_id, Seat.id.in_(seat_ids), Seat.user_id.is_(None),
    ).count():
        return (
            "A student who contributed to this goal has an unclaimed seat. Their account is "
            "frozen until the seat is claimed again, so nothing was changed for anyone."
        )
    return None


def standing_contributions(class_id: str, lineage_uuid: str) -> list[EntitlementEvent]:
    """Purchased buy-ins not withdrawn, oldest first."""
    withdrawn = aliased(EntitlementEvent)
    return (
        EntitlementEvent.query.filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id == lineage_uuid,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
            ~db.session.query(withdrawn.event_id).filter(
                withdrawn.class_id == class_id,
                withdrawn.entitlement_id == EntitlementEvent.entitlement_id,
                withdrawn.event_type.in_(("EXPIRED", "REVOKED")),
            ).correlate(EntitlementEvent).exists(),
        )
        .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
        .all()
    )
