"""Ledger-owned append-only correction boundary.

Money is reversed. Entitlements are resolved separately. SPEC-OPS-001 §II.3
forbids treating the two as interchangeable forms of undo, and INV-OPS-001
states the prohibition directly: a monetary transaction MUST NOT be voided.
This module owns the append-only monetary correction; the caller owns the
domain-specific entitlement outcome.
"""

from dataclasses import dataclass
from decimal import Decimal

from app.extensions import db
from app.services.ledger_command_service import create_idempotent_transaction, replay_reserved_reversal
from app.models import Transaction, _quantize_currency
from app.services.ledger_provenance_query_service import get_exact_reversal, has_exact_reversal

# FEAT-LED-002 §III.2.1: a compensating transaction persists REVERSAL as its
# type, never the business reason it was raised for.
REVERSAL_TRANSACTION_TYPE = "REVERSAL"

# Every row a reversal writes. Besides the compensating REVERSAL, reversing a
# purchase records the removed item as a $0 ``void_item_removed`` row in the
# same operation (SPEC-OPS-001 §3.5). Both are part of the compensation, which
# is terminal (§3.1, §3.6): neither may be reversed.
REVERSAL_RECORD_TYPES = frozenset({REVERSAL_TRANSACTION_TYPE, "void_item_removed"})

# Entitlement types whose purchase a reversal may revoke with a refund
# (SPEC-OPS-001 §3.4.5, §3.7.1). Reversing a purchase invalidates every
# entitlement it paid for (§3.3): a delayed-use item (FEAT-LED-002 §I), a
# collective-goal buy-in (DOM-STORE-001 §VIII.E.5) and a purchased hall pass
# (owner ruling 2026-10-08; DOM-STORE-001's direct-grant rule governs revoking a
# pass on its own, not propagation from a reversed purchase). The rest are
# excluded: immediate use is CONSUMED at purchase, insurance is never revoked or
# refunded, and a privilege is in force from the moment of purchase, so there is
# no unused value to refund (owner ruling 2026-10-07).
_REVERSIBLE_ENTITLEMENT_TYPES = frozenset({"DELAYED_USE", "COLLECTIVE_GOAL", "HALL_PASS"})


# The complete set of operations a teacher may reverse (FEAT-LED-002 §VI.1),
# keyed by the originating FEAT and the principal effect it writes. Both are
# immutable signed columns. The type alone proves nothing: insurance payouts and
# platform pay corrections are also ``manual_payment``. Neither does the FEAT: a
# penalty may also write an overdraft-protection transfer. Anything absent here,
# including a future FEAT or type, is not reversible.
STORE_PURCHASE = "STORE_PURCHASE"
TEACHER_PENALTY = "TEACHER_PENALTY"
MANUAL_CREDIT = "MANUAL_CREDIT"
_REVERSIBLE_OPERATIONS = {
    ("FEAT-STOR-001", "purchase"): STORE_PURCHASE,
    ("FEAT-LED-006", "penalty"): TEACHER_PENALTY,
    ("FEAT-PROD-003", "manual_payment"): MANUAL_CREDIT,
}


def reversible_operation(transaction) -> str | None:
    """The authorized operation that created this row, or None (not reversible)."""
    return _REVERSIBLE_OPERATIONS.get((transaction.feat_code, transaction.type))


@dataclass(frozen=True)
class ReversalEligibility:
    """Whether a teacher may reverse a transaction, and the teacher-facing reason if not."""

    eligible: bool
    reason: str | None = None
    grants: tuple = ()
    # Set for a manual credit, whose owning command is FEAT-PROD-003.
    payroll_event_id: int | None = None


def resolve_reversal_eligibility(transaction) -> ReversalEligibility:
    """The one decision every Reverse control and reversal command uses.

    Read-only: a GET may call this.
    """
    from app.services import obligations_service

    if transaction.type in REVERSAL_RECORD_TYPES:
        return ReversalEligibility(False, "This entry is part of a reversal and can't be reversed.")
    operation = reversible_operation(transaction)
    if operation is None:
        return ReversalEligibility(False, "This kind of transaction can't be reversed.")
    if operation == STORE_PURCHASE:
        return resolve_purchase_resolution_eligibility(transaction)
    if is_compensated(transaction):
        return ReversalEligibility(False, "This transaction has already been reversed.")
    if obligations_service.is_obligation_related_transaction(
        transaction.id, class_id=transaction.class_id
    ):
        return ReversalEligibility(False, "An obligation-related transaction can't be reversed.")
    if operation == TEACHER_PENALTY:
        return ReversalEligibility(True)

    from app.services.payroll.read_service import teacher_manual_credit_event_id

    event_id = teacher_manual_credit_event_id(
        class_id=transaction.class_id, seat_id=transaction.seat_id,
        correlation_id=transaction.correlation_id, idempotency_key=transaction.idempotency_key,
    )
    if event_id is None:
        return ReversalEligibility(False, "Only a credit a teacher entered can be reversed.")
    return ReversalEligibility(True, payroll_event_id=event_id)


def resolve_manual_credit_origin(event) -> Transaction | None:
    """The Ledger credit, if it and its payroll event both prove a teacher's manual credit.

    The provenance half of ``resolve_reversal_eligibility`` entered from the
    payroll side; FEAT-PROD-003 proves the remaining amount itself, under lock.
    """
    from app.services.payroll.read_service import teacher_manual_credit_event_id

    credits = Transaction.query.filter_by(
        class_id=event.class_id, seat_id=event.target_seat_id,
        correlation_id=event.correlation_id, idempotency_key=event.idempotency_key,
        type="manual_payment",
    ).all()
    proven = (
        len(credits) == 1
        and reversible_operation(credits[0]) == MANUAL_CREDIT
        and teacher_manual_credit_event_id(
            class_id=event.class_id, seat_id=event.target_seat_id,
            correlation_id=event.correlation_id, idempotency_key=event.idempotency_key,
        ) == event.id
    )
    return credits[0] if proven else None


def is_compensated(transaction) -> bool:
    """Any accepted compensation, pending or posted, full or partial (DOM-LED-001 §VII.1A)."""
    from app.services.ledger_recovery_service import ledger_origin_locator

    return has_exact_reversal(transaction) or db.session.query(
        Transaction.query.filter_by(
            class_id=transaction.class_id,
            compensation_origin_locator=ledger_origin_locator(transaction),
        ).filter(Transaction.compensation_amount_cents > 0).exists()
    ).scalar()


def resolve_purchase_resolution_eligibility(
    transaction, *, for_whole_class: bool = False
) -> ReversalEligibility:
    """Decide whether this Store purchase may be reversed.

    It must come from the Store purchase FEAT, not have been reversed, carry no
    obligation provenance (SPEC-OPS-001 §3.7.4), and every grant it paid for must
    be of a reversible type, unused, unexpired and not awaiting a request (§3.4,
    all or nothing). A collective-goal contribution must also still be locked in
    an open goal: unmet and before its deadline. ``for_whole_class`` is set only by
    ``resolve_goal_purchases``, whose callers have established the goal's outcome.
    """
    from app.models import EntitlementEvent
    from app.services import obligations_service

    if transaction is None or reversible_operation(transaction) != STORE_PURCHASE:
        return ReversalEligibility(False, "Only a Store purchase can be reversed from an issue.")
    if has_exact_reversal(transaction):
        return ReversalEligibility(False, "This transaction has already been reversed.")
    if obligations_service.is_obligation_related_transaction(
        transaction.id, class_id=transaction.class_id
    ):
        return ReversalEligibility(
            False, "An obligation-related transaction cannot be reversed."
        )
    if not transaction.correlation_id:
        return ReversalEligibility(False, "This purchase has no traceable item grant.")

    grants = (
        EntitlementEvent.query.filter_by(
            class_id=transaction.class_id,
            target_seat_id=transaction.seat_id,
            correlation_id=transaction.correlation_id,
            acquisition_type="PURCHASE",
            event_type="GRANTED",
        )
        .order_by(EntitlementEvent.timestamp.asc())
        .all()
    )
    if not grants:
        return ReversalEligibility(False, "This purchase has no traceable item grant.")
    if any(grant.entitlement_type == "INSURANCE" for grant in grants):
        # Coverage is never revoked or refunded; it expires (FEAT-STOR-002 §IX.C).
        return ReversalEligibility(False, "Insurance coverage cannot be reversed.")
    if any(grant.entitlement_type not in _REVERSIBLE_ENTITLEMENT_TYPES for grant in grants):
        return ReversalEligibility(
            False, "This kind of item cannot be reversed. Use a manual credit instead."
        )
    # An item with a request still waiting (a hall-pass request or a redemption)
    # is not reversed out from under it (owner ruling 2026-10-09). The teacher
    # resolves the request first without using the item: Return a redemption,
    # or reject (or the student cancels) a hall-pass request. The item is then
    # neither pending nor used, so it can be reversed. Accepting uses it, and
    # denying a redemption revokes it.
    from app.services.entitlement_read_service import (
        ended_entitlement_ids, entitlement_past_expiry, entitlements_with_pending_action,
    )

    # Settling a goal for the class closes its waiting requests itself, so one
    # student's old request, or an unclaimed student's, cannot block everyone.
    waiting = not for_whole_class and entitlements_with_pending_action(
        transaction.class_id, [grant.entitlement_id for grant in grants]
    )
    if waiting:
        # A hall pass is resolved by Productivity on the Hall Passes page, not
        # by the Store's redemption dialog.
        if any(grant.entitlement_type == "HALL_PASS" and grant.entitlement_id in waiting
               for grant in grants):
            return ReversalEligibility(
                False,
                "A hall-pass request for this pass is still waiting. Reject it on the Hall "
                "Passes page first; approving it would use the pass.",
            )
        return ReversalEligibility(
            False,
            "A redemption request for this item is still waiting. Return it first; accepting "
            "or denying it would use or remove the item.",
        )

    # All-or-nothing (§3.4): one used, expired or removed unit refuses the
    # reversal. A used hall pass is ended by its hall-pass log, not an event, and
    # an item past its expiry is gone before the hourly sweep records it.
    if ended_entitlement_ids(
        transaction.class_id, [grant.entitlement_id for grant in grants]
    ) or any(entitlement_past_expiry(grant) for grant in grants):
        return ReversalEligibility(
            False,
            "A used, expired or removed item cannot be reversed. Use a manual credit instead.",
        )
    if any(grant.entitlement_type == "COLLECTIVE_GOAL" for grant in grants):
        if not for_whole_class:
            from app.models import Seat
            from app.services.store.collective_goals import GOAL_OPEN, goal_reversal_state

            state = goal_reversal_state(transaction.class_id, grants[0].product_id)
            if state != GOAL_OPEN:
                return ReversalEligibility(False, _GOAL_REFUSALS[state])
            if db.session.get(Seat, transaction.seat_id).user_id is None:
                return ReversalEligibility(
                    False, "This student's seat is unclaimed, so their account is frozen until it "
                    "is claimed again.")
    return ReversalEligibility(True, None, tuple(grants))


MISSING_PURCHASE_VERSION_MESSAGE = (
    "Something is wrong with this purchase's record on our side, so it cannot be reversed here. "
    "Nothing was changed. File a support ticket to escalate it to the developer."
)


_GOAL_REFUSALS = {
    "OPEN": "This goal has not been met, so reverse a contribution on its own instead.",
    "MET": "This goal has been met. It can only be reversed for the whole class, from the Store page.",
    "REDEEMED": "This goal has been redeemed, so it is final.",
    "REVERSED": "This goal has already been reversed for the whole class.",
    "CLOSED": "This goal has ended, so its contributions are final.",
}


@dataclass(frozen=True)
class GoalClassReversal:
    """Whether a met goal may be reversed for the whole class, and every purchase it covers."""

    eligible: bool
    reason: str | None = None
    purchases: tuple = ()  # (transaction, grants) pairs


def resolve_goal_class_reversal(class_id: str, lineage_uuid: str) -> GoalClassReversal:
    """All or nothing: one contribution that cannot be reversed refuses the class.

    Contributions on unclaimed seats are checked too, because they settle later
    and could not be refused then. Read-only: a GET may call this.
    """
    from app.services.store.collective_goals import (
        GOAL_MET, goal_reversal_state, standing_contributions,
    )

    state = goal_reversal_state(class_id, lineage_uuid)
    if state != GOAL_MET:
        return GoalClassReversal(False, _GOAL_REFUSALS[state])
    return resolve_goal_purchases(standing_contributions(class_id, lineage_uuid))


def resolve_goal_purchases(contributions) -> GoalClassReversal:
    """The purchase behind each contribution, or the reason one cannot be reversed."""
    purchases = {}  # by transaction: a historical purchase could buy several units
    for grant in contributions:
        charges = Transaction.query.filter_by(
            class_id=grant.class_id, seat_id=grant.target_seat_id,
            correlation_id=grant.correlation_id, type="purchase",
        ).all()
        if len(charges) != 1:
            return GoalClassReversal(False, "A contribution to this goal has no traceable payment.")
        if charges[0].id in purchases:
            continue  # the first of its units already checked them all
        decision = resolve_purchase_resolution_eligibility(charges[0], for_whole_class=True)
        if not decision.eligible:
            return GoalClassReversal(False, decision.reason)
        purchases[charges[0].id] = (charges[0], decision.grants)
    return GoalClassReversal(True, None, tuple(purchases.values()))


def lock_and_resolve_reversal_eligibility(transaction, *, actor_seat_id) -> ReversalEligibility:
    """``resolve_reversal_eligibility`` for the commands that act on the answer.

    Takes the seat, class and original locks in the common Ledger order
    (DOM-LED-001 §VII). The actor's seat is included because the reversal's own
    rows reference it, which would otherwise lock it after the class. The seat lock is the one hall-pass approval takes, so a
    pass cannot be used meanwhile; the class lock is the one a purchase takes, so
    another student's contribution cannot meet the goal meanwhile.
    """
    from app.services.ledger_recovery_service import (
        ledger_origin_locator, lock_ledger_seats, lock_recovery_scope,
    )

    check_reversal_authorization(actor_seat_id, transaction)
    if transaction.seat_id and transaction.class_id:
        lock_ledger_seats(transaction.class_id, {transaction.seat_id, actor_seat_id})
        lock_recovery_scope(
            transaction.class_id, transaction.seat_id, ledger_origin_locator(transaction)
        )
    eligibility = resolve_reversal_eligibility(transaction)
    # The expiry boundary exists only on the frozen version (FEAT-STOR-002 §VIII), so
    # without it an expiring item cannot be shown to be unexpired. Decided here, not in
    # the page predicate, so the control stays and the teacher is told why.
    from app.services import store_service
    from app.services.entitlement_read_service import _STORE_EXPIRING_TYPES

    for grant in eligibility.grants:
        if (grant.entitlement_type in _STORE_EXPIRING_TYPES
                and store_service.resolve_entitlement_product(grant) is None):
            store_service.record_missing_product_version(grant)
            return ReversalEligibility(False, MISSING_PURCHASE_VERSION_MESSAGE)
    return eligibility


class TransactionAlreadyReversed(Exception):
    """Raised when a transaction that already carries a reversal is reversed again."""


class ReversalNotAuthorized(Exception):
    """Raised when the acting seat may not reverse this transaction."""


def check_reversal_authorization(actor_seat_id, transaction) -> None:
    """Guard required by FEAT-LED-002 §III.1.2 before any ledger mutation.

    SPEC-OPS-001 §XIII: reversal requires explicit governing-domain
    authorization, and absence of prohibition is not authorization. Two things
    are checked, both of which are properties of this boundary rather than of
    any one caller:

    1. An actor is named. A reversal with no actor cannot be audited under
       FEAT-LED-002 §V, which requires the operation attribute an outcome.
    2. The actor stands in the same class as the transaction. `class_id` is the
       isolation boundary, so an actor outside it has no authority over this row
       no matter what role they hold in their own class.

    Route-level checks (that the issue belongs to this class, that the
    transaction belongs to the submitting seat) remain the callers' business.
    They are narrower questions and cannot substitute for this one.
    """
    if actor_seat_id is None:
        raise ReversalNotAuthorized(
            "A reversal must name the acting seat (FEAT-LED-002 §III.1.2)."
        )
    if not transaction.class_id:
        raise ReversalNotAuthorized(
            "A transaction with no class scope cannot be reversed safely."
        )

    from app.models import Seat

    actor_seat = db.session.get(Seat, actor_seat_id)
    if actor_seat is None or actor_seat.class_id != transaction.class_id:
        raise ReversalNotAuthorized(
            "The acting seat is outside the class that owns this transaction."
        )


def _authorize_reversal_origin(transaction) -> None:
    """Refuse unless the calling FEAT may reverse what this row records.

    The boundary's own default denial, independent of what the caller checked.
    Current conditions (unused, unexpired) are the FEAT's gate, because by now it
    may already have revoked the grants. A manual credit is absent: FEAT-PROD-003
    owns its reversal so the payroll event is reversed with the money.
    """
    from app.feats.base import get_active_feat_name

    feat = get_active_feat_name()
    if feat == "FEAT-LED-002":
        allowed = reversible_operation(transaction) in {STORE_PURCHASE, TEACHER_PENALTY}
    elif feat == "FEAT-SUP-001":
        allowed = reversible_operation(transaction) == STORE_PURCHASE
    elif feat == "FEAT-STOR-002":
        # Refund of a lapsed goal (DOM-STORE-001 §VIII.E.5), authorized by the
        # Store domain rather than by the teacher allowlist.
        allowed = transaction.type == "purchase" and _is_goal_contribution(transaction)
    else:
        allowed = False
    if not allowed:
        raise ReversalNotAuthorized(f"Transaction #{transaction.id} is not authorized for reversal.")


def _is_goal_contribution(transaction) -> bool:
    from app.models import EntitlementEvent

    types = {row.entitlement_type for row in EntitlementEvent.query.filter_by(
        class_id=transaction.class_id, target_seat_id=transaction.seat_id,
        correlation_id=transaction.correlation_id, acquisition_type="PURCHASE", event_type="GRANTED",
    )}
    return types == {"COLLECTIVE_GOAL"}


def reverse_transaction(
    transaction, *, description: str, compensation_type: str = "refund",
    idempotency_key: str | None = None, actor_seat_id: int | None = None, banking_directive=None, creation_evidence=(), mechanism: str = "teacher",
):
    """Counteract a monetary transaction by appending a compensating one.

    The original is left standing as historical fact. A reversal may not
    represent it as never having occurred (SPEC-OPS-001 §3.2), so nothing on
    it changes. The new effect identifies its original and preserves the
    economic correlation; scoped effect queries establish reversal uniqueness
    (INV-LED-013, INV-OPS-005).

    This is one path whether or not the charge has settled. Marking the
    original void instead would drop the debit at settlement while the credit
    still posted, handing the student the price of a purchase they made, and
    would leave the balance snapshot permanently at odds with a rebuild from
    history that INV-LED-006 requires to agree.

    ``compensation_type`` records the governing reason (for example,
    ``issue_reversal`` or ``issue_refund``); the persisted ledger type remains
    ``REVERSAL``. The entitlement outcome is deliberately not performed here.
    """
    if not idempotency_key:
        raise ValueError("Ledger corrections require a command idempotency reservation.")

    if transaction.amount_cents > 0 and actor_seat_id is None:
        raise ReversalNotAuthorized("Positive-credit recovery requires the current acting seat.")

    check_reversal_authorization(
        actor_seat_id if actor_seat_id is not None else transaction.actor_seat_id,
        transaction,
    )

    # A reversal is terminal: neither it nor its original may be reversed again
    # (SPEC-OPS-001 §3.6, §3.7.3). The compensating row's own immutable type
    # prevents reversing the compensation itself.
    if transaction.type in REVERSAL_RECORD_TYPES:
        raise ReversalNotAuthorized(
            f"Transaction #{transaction.id} is part of a reversal and cannot be reversed."
        )
    _authorize_reversal_origin(transaction)

    # Serialize every reversal with settlement and other corrections before
    # checking immutable children. The seat/economy/original lock order also
    # covers purchase debits, whose reversals are positive credits.
    from app.feats.base import get_active_feat_name
    from app.services.ledger_recovery_service import lock_recovery_scope, ledger_origin_locator

    lock_recovery_scope(
        transaction.class_id, transaction.seat_id, ledger_origin_locator(transaction)
    )
    existing = get_exact_reversal(transaction)
    if existing is not None:
        if (existing.idempotency_key == idempotency_key
                and existing.feat_code == get_active_feat_name()):
            if existing.compensation_subtype != compensation_type:
                raise ValueError("Replay fingerprint mismatch for reversal compensation subtype.")
            return replay_reserved_reversal(
                original=transaction, principal=existing,
                actor_seat_id=actor_seat_id or transaction.actor_seat_id,
                mechanism=mechanism if transaction.amount_cents > 0 else transaction.mechanism,
                compensation_subtype=compensation_type, idempotency_key=idempotency_key,
            )
        raise TransactionAlreadyReversed(
            f"Transaction #{transaction.id} was already reversed by "
            f"transaction #{existing.id}."
        )

    if transaction.amount_cents > 0:
        if banking_directive is None:
            raise ReversalNotAuthorized('Positive-credit reversal requires Class-owned funding directive.')
        from app.services.ledger_recovery_service import lock_recovery_scope,ledger_origin_locator,get_credit_compensation_proof,resolve_credit_recovery,apply_credit_recovery
        from app.services.ledger_balance_query_service import get_account_posting_boundary
        locator=ledger_origin_locator(transaction)
        lock_recovery_scope(transaction.class_id,transaction.seat_id,locator)
        proof=get_credit_compensation_proof(class_id=transaction.class_id,target_seat_id=transaction.seat_id,
            origin_locator=locator,through_posting_sequence=get_account_posting_boundary(transaction.seat_id,transaction.class_id,transaction.account_type) or 0,creation_evidence=creation_evidence)
        plan=resolve_credit_recovery(proof=proof,recovery_kind='EXACT_REVERSAL',
            correction_intent_locator=f'ledger-reversal:v1:{transaction.id}',banking_directive=banking_directive,
            compensation_type=compensation_type,
            actor_seat_id=actor_seat_id or transaction.actor_seat_id,mechanism=mechanism,description=description)
        return apply_credit_recovery(plan=plan,idempotency_key=idempotency_key)['principal']

    compensation_amount = _quantize_currency(-(transaction.amount or Decimal("0.00")))
    kwargs = dict(
        seat_id=transaction.seat_id, class_id=transaction.class_id,
        target_seat_id=transaction.target_seat_id,
        actor_seat_id=actor_seat_id or transaction.actor_seat_id,
        mechanism=transaction.mechanism,
        amount=compensation_amount,
        account_type=transaction.account_type or "checking",
        # The ledger vocabulary records what this row is; compensation_subtype
        # records why it was raised. Persisting the reason in `type` left the
        # canonical REVERSAL type unrepresented in history (FEAT-LED-002 §III.2.1).
        type=REVERSAL_TRANSACTION_TYPE,
        compensation_subtype=compensation_type,
        description=description, original_transaction_id=transaction.id,
        policy_id=transaction.policy_id,
        # The compensating row inherits the original's economic correlation, on
        # every path: FEAT-LED-002 §II.2 requires the exact original
        # correlation, and SPEC-OPS-001 §3.1A requires REVERSE and REFUND to share
        # it. Leaving it unset let the active FEAT's correlation stand in, which
        # for a scheduled collective-goal refund named an unrelated operation.
        correlation_id=transaction.correlation_id,
    )
    reversal_tx, _created = create_idempotent_transaction(
        idempotency_key=idempotency_key, **kwargs
    )
    db.session.flush()
    return reversal_tx


__all__ = [
    "REVERSAL_TRANSACTION_TYPE",
    "ReversalNotAuthorized",
    "TransactionAlreadyReversed",
    "check_reversal_authorization",
    "lock_and_resolve_reversal_eligibility",
    "resolve_reversal_eligibility",
    "reverse_transaction",
]
