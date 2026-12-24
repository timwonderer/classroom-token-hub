from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from app.feats.base import requires_feat_context
from app.models import EntitlementEvent, StoreProduct, Transaction
from app.services import obligations_service
from app.services.ledger_correction_service import (
    lock_and_resolve_reversal_eligibility,
    resolve_goal_class_reversal,
    reverse_transaction,
)
from app.services.entitlement_service import revoke_reversed_purchase_grants
from app.services.ledger_posting_service import create_pending_transaction
# TODO (Phase 4): store_entitlement_service deleted; must query EntitlementEvent directly
# from app.services.store_entitlement_service import list_entitlement_history
from app.utils.seat_scope import seat_scoped_filter
from app.utils.transaction_idempotency import build_transaction_idempotency_key, void_refund_key


@dataclass
class VoidTransactionResult:
    transaction_id: int
    reversal_transaction_id: int | None


class TransactionNotReversible(ValueError):
    """Raised when a transaction cannot be reversed; the message is teacher-facing."""


class PurchaseNotReversible(TransactionNotReversible):
    """Raised when a Store purchase fails the reversal eligibility gate.

    The message is the teacher-facing reason from
    ``resolve_reversal_eligibility``.
    """


class ObligationTransactionNotVoidable(ValueError):
    """Raised when a void/reversal is attempted on an obligation-related transaction.

    Per SPEC-OPS-001 §VII and INV-OPS-008, obligation-related monetary transactions
    are neither voidable nor reversible. This is determined by provenance, not
    representation. Monetary remediation, where authorized, must occur through a
    new, independently authorized adjustment transaction (INV-OPS-009); it must
    never carry machine semantics asserting reversal of the obligation.
    """
    pass


@requires_feat_context("FEAT-LED-002")
def execute_void_transaction(
    tx: Transaction,
    *,
    correlation_id: str,
    idempotency_key: str,
    reason: str = "ADMIN_CORRECTION",
    actor_seat_id: int | None = None,
) -> VoidTransactionResult:
    """Ledger-led FEAT for transaction void orchestration."""
    return _execute_void_transaction_impl(tx, reason=reason, actor_seat_id=actor_seat_id)


@requires_feat_context("FEAT-LED-002")
def execute_void_transactions(
    transactions: list[Transaction],
    *,
    correlation_id: str,
    idempotency_key: str,
    reason: str = "ADMIN_CORRECTION",
    actor_seat_id: int | None = None,
) -> list[VoidTransactionResult]:
    if transactions:
        class_ids = {tx.class_id for tx in transactions}
        if len(class_ids) != 1:
            raise ValueError("Reversal batch must remain within one class.")
        from app.services.ledger_recovery_service import lock_ledger_seats

        lock_ledger_seats(next(iter(class_ids)), [tx.seat_id for tx in transactions])
    return [
        _execute_void_transaction_impl(tx, reason=reason, actor_seat_id=actor_seat_id)
        for tx in transactions
    ]


def _execute_void_transaction_impl(
    tx: Transaction, *, reason: str, actor_seat_id: int | None = None
) -> VoidTransactionResult:
    # SPEC-OPS-001 §VII / INV-OPS-008: obligation-related monetary transactions are
    # neither voidable nor reversible. Reject at the canonical void/reversal boundary
    # BEFORE any compensating transaction can be created, so no ledger mutation occurs
    # on rejection. Obligation-relatedness is determined by provenance (an obligation
    # event references this ledger transaction), not by transaction representation/type.
    if obligations_service.is_obligation_related_transaction(tx.id, class_id=tx.class_id):
        raise ObligationTransactionNotVoidable(
            f"Transaction #{tx.id} is obligation-related. Under SPEC-OPS-001 "
            "(INV-OPS-008), obligation-related monetary transactions are neither "
            "voidable nor reversible; monetary remediation must be a new, "
            "independently authorized adjustment (INV-OPS-009)."
        )

    # The same decision the Reverse controls render from, taken under lock, so a
    # refusal comes before anything is written.
    eligibility = lock_and_resolve_reversal_eligibility(tx)
    if not eligibility.eligible:
        refusal = PurchaseNotReversible if tx.type == "purchase" else TransactionNotReversible
        raise refusal(eligibility.reason)
    if eligibility.payroll_event_id is not None:
        # FEAT-PROD-003 reverses the payroll event together with the money.
        raise TransactionNotReversible("Reverse this credit from its Reverse button.")

    return _apply_reversal(tx, eligibility.grants, reason=reason, actor_seat_id=actor_seat_id)


@requires_feat_context("FEAT-LED-002")
def execute_goal_class_reversal(
    *,
    class_id: str,
    product_lineage_uuid: str,
    actor_seat_id: int,
    correlation_id: str,
    idempotency_key: str,
) -> list[VoidTransactionResult]:
    """Reverse a met, unredeemed collective goal for every contributor at once.

    Once met, a goal has no individual reversal. All or nothing, under every
    contributor's seat lock and the class lock purchases take.
    """
    from app.services.ledger_recovery_service import lock_ledger_seats, lock_recovery_scope
    from app.services.store.collective_goals import standing_contributions

    seat_ids = {g.target_seat_id for g in standing_contributions(class_id, product_lineage_uuid)}
    lock_ledger_seats(class_id, seat_ids | {actor_seat_id})
    lock_recovery_scope(class_id, actor_seat_id)
    decision = resolve_goal_class_reversal(class_id, product_lineage_uuid)
    if not decision.eligible:
        raise TransactionNotReversible(decision.reason)
    if {tx.seat_id for tx, _grants in decision.purchases} != seat_ids:
        raise TransactionNotReversible("The goal's contributions just changed. Try again.")
    return [
        _apply_reversal(tx, grants, reason="GOAL_REVERSED_FOR_CLASS", actor_seat_id=actor_seat_id)
        for tx, grants in decision.purchases
    ]


def _apply_reversal(tx, grants, *, reason, actor_seat_id) -> VoidTransactionResult:
    """Post the reversal and revoke what it paid for. The caller has decided eligibility under lock."""
    # "Refund" is permitted as user-facing language for a reversal (§8.2);
    # "void" is not, because voiding money is the thing CTH does not do.
    void_description = f"Refund for transaction #{tx.id} ({reason}): {tx.description}"[:255]

    # A reversal is teacher-directed: its entitlement events and ledger rows name
    # the class teacher seat, not the purchaser (DOM-STORE-001).
    from app.services.identity_service import resolve_teacher_seat_for_class
    actor_seat_id = actor_seat_id or resolve_teacher_seat_for_class(tx.class_id).id

    # A purchase's grants are invalidated in the same operation
    # (SPEC-OPS-001 §3.5, INV-OPS-004).
    if grants:
        revoke_reversed_purchase(
            tx, list(grants), reason="reversal_propagated", actor_seat_id=actor_seat_id
        )

    # One path, settled or not. Money is only ever reversed — a monetary
    # transaction must not be voided (INV-OPS-001), and marking the original
    # void alongside its reversal used to drop an unsettled debit while the
    # credit still posted, returning money that was never taken.
    reversal_tx = reverse_transaction(
        tx,
        idempotency_key=void_refund_key(tx.id),
        description=void_description,
        actor_seat_id=actor_seat_id,
    )

    return VoidTransactionResult(
        transaction_id=tx.id,
        reversal_transaction_id=reversal_tx.id if reversal_tx else None,
    )


def revoke_reversed_purchase(
    tx: Transaction,
    grants: list[EntitlementEvent],
    *,
    reason: str,
    actor_seat_id: int,
) -> None:
    """Invalidate what a reversed purchase granted and record the item removal.

    Every path that reverses a purchase (this FEAT, issue resolution) ends here,
    so the grants and the $0 ``void_item_removed`` row cannot drift apart. The
    caller has already passed ``lock_and_resolve_reversal_eligibility``.
    """
    # Every unit of one purchase shares a lineage. Any version of it answers the
    # question asked here (the name for the item-removal row), so take the newest.
    store_item = (
        StoreProduct.query
        .filter_by(class_id=tx.class_id, product_lineage_uuid=grants[0].product_id)
        .order_by(StoreProduct.created_at.desc())
        .first()
    )
    if not store_item:
        raise ValueError("Purchase item record was not found. This transaction cannot be voided.")

    # Terminate the entitlements. Without this the purchase's units stay
    # GRANTED forever: stock remaining and per-student limits are both derived
    # by counting events, so a correction that only reverses money would
    # silently consume inventory that no student holds.
    #
    # The state written is REVOKED, the same state a directly authorized grant
    # void writes (SPEC-OPS-001 §3.3): the student is left holding nothing
    # either way, so the capability reads identically. What differs is the
    # cause, and INV-OPS-002 requires the cause to stay recoverable — hence the
    # reversed transaction is named in the payload rather than the state.
    revoke_reversed_purchase_grants(
        grants,
        reversed_transaction_id=tx.id,
        reason=reason,
        actor_seat_id=actor_seat_id,
    )

    # Attributed like the REVERSAL row beside it: the reversing teacher, with
    # the purchase's own mechanism (reverse_transaction for a debit).
    create_pending_transaction(
        seat_id=tx.seat_id,
        class_id=tx.class_id,
        target_seat_id=tx.seat_id,
        actor_seat_id=actor_seat_id,
        mechanism=tx.mechanism.value if getattr(tx, "mechanism", None) else "system",
        amount=Decimal('0.00'),
        account_type=tx.account_type or 'checking',
        type='void_item_removed',
        description=f"item removed - {store_item.name}",
        idempotency_key=build_transaction_idempotency_key(
            "void", "purchase", tx.id, "item-removal"
        ),
    )
