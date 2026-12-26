"""Collective-goal state — the single read authority.

Three separate places need to agree on the answer to "has this goal been met?":
the student store (which draws the progress bar), the teacher store (which draws
the same bar per class), and the expiry sweep (which decides whose money gets
returned when a goal lapses). The answer is a recorded class-level outcome
(``goal_outcomes``); the counts here only decide when to record it. Before this module they disagreed: the student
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
from app.feats.base import get_correlation_id
from app.models import CollectiveGoalEvent, EntitlementEvent, Seat, StoreProduct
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
            Seat.user_id.isnot(None),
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
        .join(Seat, Seat.id == EntitlementEvent.target_seat_id)
        .filter(
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.product_id.in_(lineages),
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
            EntitlementEvent.entitlement_type == "COLLECTIVE_GOAL",
            # An unclaimed seat's buy-in is kept but not counted (DOM-IDEN-002 §VIII).
            Seat.user_id.isnot(None),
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


GOAL_OPEN = "OPEN"          # no outcome and before its deadline: contributions still locked
GOAL_MET = "MET"            # only the whole class may be reversed
GOAL_REDEEMED = "REDEEMED"  # redeemed for the class: final, no reversal at all
GOAL_REVERSED = "REVERSED"  # reversed for the class: final
GOAL_CLOSED = "CLOSED"      # ended unmet, or not provably open


def goal_outcomes(class_id: str, lineage_uuids: Collection[str]) -> dict[str, set[str]]:
    """The recorded class-level outcomes per goal; a goal with none is absent."""
    outcomes: dict[str, set[str]] = {}
    for event in CollectiveGoalEvent.query.filter(
        CollectiveGoalEvent.class_id == class_id,
        CollectiveGoalEvent.product_lineage_uuid.in_(list(lineage_uuids)),
    ):
        outcomes.setdefault(event.product_lineage_uuid, set()).add(event.event_type)
    return outcomes


def goal_reversal_state(class_id: str, lineage_uuid: str) -> str:
    """What a teacher may still reverse on this goal.

    A recorded outcome answers on its own. Contributors, roster and target are
    never consulted again, so no later change to them can reopen the goal.
    """
    outcomes = goal_outcomes(class_id, [lineage_uuid]).get(lineage_uuid, set())
    for state in (GOAL_REDEEMED, GOAL_REVERSED, GOAL_MET):
        if state in outcomes:
            return state
    product = newest_goal_version(class_id, lineage_uuid)
    if (
        outcomes or product is None or goal_has_lapsed(product)
        or resolve_goal_target(product, count_class_size(class_id)) <= 0
    ):
        return GOAL_CLOSED
    return GOAL_OPEN


def newest_goal_version(class_id: str, lineage_uuid: str) -> StoreProduct | None:
    return (
        StoreProduct.query
        .filter_by(class_id=class_id, product_lineage_uuid=lineage_uuid, item_type="collective")
        .order_by(StoreProduct.created_at.desc())
        .first()
    )


def goal_became_another_item(class_id: str, lineage_uuid: str) -> bool:
    """Whether the teacher has since turned this goal into an ordinary item."""
    from app.services.store_service import get_current_version

    current = get_current_version(class_id, lineage_uuid)
    return current is not None and current.item_type != "collective"


def goal_has_lapsed(product: StoreProduct, now=None) -> bool:
    """Whether the deadline has passed, now or at the instant a command was accepted."""
    if product.collective_goal_expires_at is None:
        return False
    context = SimpleNamespace(class_id=product.class_id)
    now = now or canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="current_time",
    ).canonical_now_utc
    return not canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="later_than",
        candidate=product.collective_goal_expires_at, reference=now,
    ).is_later


def goal_conditions_hold(product: StoreProduct) -> bool:
    """Whether claimed contributors reach the target right now. Not an outcome."""
    lineage_uuid = product.product_lineage_uuid
    return is_goal_met(
        count_goal_participants(product.class_id, [lineage_uuid]).get(lineage_uuid, 0),
        resolve_goal_target(product, count_class_size(product.class_id)),
    )


def record_goal_outcome(class_id: str, lineage_uuid: str, event_type: str) -> None:
    """Append one class-level outcome. The caller holds the class lock."""
    db.session.add(CollectiveGoalEvent(
        class_id=class_id, product_lineage_uuid=lineage_uuid, event_type=event_type,
        correlation_id=get_correlation_id(),
    ))
    db.session.flush()


def record_goals_met(class_id: str, *, accepted_at=None) -> None:
    """Record MET for every current goal whose conditions now hold.

    Called inside each command that can complete a goal: a contribution, an edit
    to its terms, or a claim, unclaim or removal of a student. The caller holds
    the class lock and has flushed its change. A withdrawn goal is not current: it
    has nowhere to be redeemed from, so it is refunded at its deadline instead.

    A goal past its deadline is never met. ``accepted_at`` is the instant the
    command itself passed the deadline check, so one accepted in time still counts
    if the clock passes the deadline before it reaches here.
    """
    db.session.flush()
    current = StoreProduct.query.filter(
        StoreProduct.class_id == class_id, StoreProduct.item_type == "collective",
        StoreProduct.availability_state != "RETIRED",
    ).all()
    decided = goal_outcomes(class_id, [p.product_lineage_uuid for p in current]) if current else {}
    for product in current:
        if (
            product.product_lineage_uuid not in decided
            and not goal_has_lapsed(product, accepted_at)
            and goal_conditions_hold(product)
        ):
            record_goal_outcome(class_id, product.product_lineage_uuid, GOAL_MET)


def standing_contributions(class_id: str, lineage_uuid: str) -> list[EntitlementEvent]:
    """Purchased buy-ins not withdrawn, oldest first, whoever holds the seat now."""
    return _contributions(("EXPIRED", "REVOKED")).filter(
        EntitlementEvent.class_id == class_id, EntitlementEvent.product_id == lineage_uuid,
    ).all()


def unsettled_contributions(class_id: str, lineage_uuid: str) -> list[EntitlementEvent]:
    """Buy-ins with no terminal event yet, on claimed seats only.

    An unclaimed seat is the subject of no economic event (DOM-IDEN-002 §VIII).
    Its buy-in is left out here and appears once the seat is claimed again.
    """
    return _unsettled().filter(
        EntitlementEvent.class_id == class_id, EntitlementEvent.product_id == lineage_uuid,
    ).all()


def goals_with_unsettled_contributions() -> set[tuple[str, str]]:
    """Every (class, goal) an unsettled buy-in belongs to. For the hourly job only."""
    return {tuple(row) for row in _unsettled().order_by(None).with_entities(
        EntitlementEvent.class_id, EntitlementEvent.product_id).distinct()}


def _unsettled():
    return (
        _contributions(("CONSUMED", "EXPIRED", "REVOKED"))
        .join(Seat, Seat.id == EntitlementEvent.target_seat_id)
        .filter(Seat.user_id.isnot(None))
    )


def _contributions(ended_by: Collection[str]):
    """Buy-ins without one of these terminal events, in every class: the caller adds the scope."""
    ended = aliased(EntitlementEvent)
    return (
        EntitlementEvent.query.filter(
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
            EntitlementEvent.entitlement_type == "COLLECTIVE_GOAL",
            ~db.session.query(ended.event_id).filter(
                ended.class_id == EntitlementEvent.class_id,
                ended.entitlement_id == EntitlementEvent.entitlement_id,
                ended.event_type.in_(ended_by),
            ).correlate(EntitlementEvent).exists(),
        )
        .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
    )


def lock_goal(class_id: str, lineage_uuid: str, actor_seat_id: int) -> list[EntitlementEvent]:
    """Lock a goal for settlement and return the contributions to settle.

    Seats then class, the order a purchase, a claim and a reversal use, so none of
    them can run between the check and the writes.
    """
    from app.services.ledger_recovery_service import lock_ledger_seats, lock_recovery_scope

    seat_ids = {g.target_seat_id for g in unsettled_contributions(class_id, lineage_uuid)}
    lock_ledger_seats(class_id, seat_ids | {actor_seat_id})
    lock_recovery_scope(class_id, actor_seat_id)
    grants = unsettled_contributions(class_id, lineage_uuid)
    if {g.target_seat_id for g in grants} != seat_ids:
        raise ValueError("The goal's contributions just changed. Try again.")
    return grants
