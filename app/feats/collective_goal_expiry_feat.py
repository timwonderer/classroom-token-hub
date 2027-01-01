"""Collective-goal expiry with coordinated refund (FEAT-STOR-002).

DOM-STORE-001 §5 requires that a collective-goal entitlement "record ``EXPIRED``
when the goal is not reached by the deadline and coordinate a lawful refund."
Only the purchase-time half of that existed: once a deadline passed the item
stopped selling, but everyone who had already bought in kept a ``GRANTED``
entitlement they could never exercise, and kept paying for it.

This command closes one lapsed goal in one class. It is deliberately narrow:

* **Only unmet goals are swept.** A goal reached before its deadline stays
  ``GRANTED`` — the reward is real and the teacher fulfils it by hand. Expiring
  a met goal would refund students who actually won.
* **Money and entitlement move together.** Both writes happen inside the
  caller's FEAT context, so a failure cannot leave a refunded student still
  holding the entitlement, or an expired student out of pocket.
* **It fails closed per purchase.** If the covering ledger transaction cannot be
  identified, that purchase group is skipped entirely and reported, rather than
  expired unrefunded. Leaving an entitlement ``GRANTED`` is recoverable; taking
  a student's money and giving nothing back is not.

The join between the two domains is ``correlation_id``. A store purchase writes
its ``Transaction`` and its per-unit ``EntitlementEvent`` rows under one
correlation (``store_purchase_feat``), so the events of a single purchase share
a correlation with exactly the transaction that paid for them. A purchase of n
units is n independent entitlement lifecycles under one correlation and one charge, which
is why the refund is issued per correlation group and never per unit — refunding
per unit would return the price n times.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from app.extensions import db
from app.feats.base import requires_feat_context
from app.feats.entitlement_lifecycle_feat import close_goal_request
from app.services.tlcp import class_log_ref
from app.utils.helpers import loggable_token
from app.models import EntitlementEvent, StoreProduct, Transaction
from app.services import entitlement_service, store_service
from app.services.ledger_correction_service import reverse_transaction
from app.services.store import collective_goals

logger = logging.getLogger(__name__)


@dataclass
class GoalExpiryResult:
    """What the sweep did to one goal in one class."""

    product_lineage_uuid: str
    class_id: str
    entitlements_expired: int = 0
    purchases_refunded: int = 0
    # Correlation ids whose covering transaction could not be resolved. These
    # were left untouched — entitlement and money both — and need a human.
    unresolved_correlations: list[str] = field(default_factory=list)


def _find_covering_transaction(grant: EntitlementEvent) -> Transaction | None:
    """Locate the purchase transaction that paid for this grant.

    Matched on correlation, class, seat and type together — correlation alone is
    a shared key, not a promise of scope. A transaction that already carries a
    reversal is not returned: it was refunded by some earlier operation, and a
    second reversal would both pay the student twice and breach the one-reversal
    rule (INV-LED-013, INV-OPS-005).
    """
    if not grant.correlation_id:
        return None
    candidates = (
        Transaction.query.filter(
            Transaction.correlation_id == grant.correlation_id,
            Transaction.class_id == grant.class_id,
            Transaction.seat_id == grant.target_seat_id,
            Transaction.type == "purchase",
        )
        .order_by(Transaction.id.asc())
        .all()
    )
    from app.services.ledger_provenance_query_service import has_exact_reversal
    return next((transaction for transaction in candidates if not has_exact_reversal(transaction)), None)


@requires_feat_context("FEAT-STOR-002")
def expire_lapsed_collective_goal(
    *,
    product: StoreProduct,
    class_id: str,
    actor_seat_id: int,
    idempotency_key: str,
    correlation_id: str | None = None,
    reason: str = "collective_goal_unmet",
) -> GoalExpiryResult:
    """Record that a lapsed goal went unmet, and refund every claimed contributor.

    Decides under the class lock, so a contribution or a roster change that
    commits first is seen. A goal past its deadline with no outcome is expired,
    whatever its roster has become since. Before the deadline, a completion that
    was missed is recorded as met and nobody is refunded. Runs again for a goal already recorded as
    expired: it then refunds only what is still owed, which is how a contributor
    whose seat was unclaimed at the deadline is paid once it is claimed again.

    ``idempotency_key`` and ``correlation_id`` are consumed by
    ``requires_feat_context``, which opens the FEAT envelope; this is the FEAT
    entry, so callers must not wrap it in a context of their own (exactly one
    FEAT executes per invocation — INV-ARC-000 §VIII.2).
    """
    lineage_uuid = product.product_lineage_uuid
    result = GoalExpiryResult(product_lineage_uuid=lineage_uuid, class_id=class_id)

    open_grants = collective_goals.lock_goal(class_id, lineage_uuid, actor_seat_id)
    outcomes = collective_goals.goal_outcomes(class_id, [lineage_uuid]).get(lineage_uuid, set())
    if not outcomes:
        # The version may have been replaced, with a later deadline, while this waited.
        product = collective_goals.newest_goal_version(class_id, lineage_uuid)
        if (
            collective_goals.goal_became_another_item(class_id, lineage_uuid)
            and not collective_goals.standing_contributions(class_id, lineage_uuid)
        ):
            return result
        if not collective_goals.goal_has_lapsed(product):
            # A withdrawn goal cannot be redeemed, so it is never met: it is refunded.
            if product.availability_state != "RETIRED" and collective_goals.goal_conditions_hold(product):
                collective_goals.record_goal_outcome(class_id, lineage_uuid, collective_goals.GOAL_MET)
            return result
        # The deadline decided this goal when it passed without MET on record. Who is
        # in the class now is not evidence of who was then, so it is not consulted.
        collective_goals.record_goal_outcome(class_id, lineage_uuid, "EXPIRED")
        # Terminal at the product level too: it must stop appearing as sellable.
        # An ordinary item the goal was turned into is not the goal, and stays.
        if not collective_goals.goal_became_another_item(class_id, lineage_uuid):
            store_service.retire_lineage(class_id, lineage_uuid)
    elif "EXPIRED" not in outcomes:
        return result

    # A multi-unit purchase is many entitlements under one charge, so refunds are issued per
    # purchase (correlation), not per entitlement.
    by_correlation: dict[str, list[EntitlementEvent]] = {}
    for grant in open_grants:
        by_correlation.setdefault(grant.correlation_id or "", []).append(grant)

    for purchase_correlation_id, grants in by_correlation.items():
        covering_tx = _find_covering_transaction(grants[0]) if purchase_correlation_id else None
        if covering_tx is None:
            # Fail closed. Expiring without refunding would silently keep money
            # for a goal that never happened.
            result.unresolved_correlations.append(purchase_correlation_id or "<missing>")
            logger.error(
                "Collective goal %s in class %s: could not resolve the purchase "
                "transaction for correlation %s; %d entitlement(s) left untouched "
                "for manual review rather than expired unrefunded.",
                lineage_uuid, class_log_ref(class_id), loggable_token(purchase_correlation_id), len(grants),
            )
            continue

        # Money is reversed; only grants are voided (SPEC-OPS-001 §II.1,
        # INV-OPS-001). So there is one path here regardless of whether the
        # charge has settled: append a compensating transaction and leave the
        # original standing as historical fact (§3.2). The student sees this as
        # a refund, which §8.2 permits as user-facing language for a reversal.
        recovery_inputs = {}
        if covering_tx.amount_cents > 0:
            from app.feats.ledger_proof_inputs import positive_reversal_inputs
            recovery_inputs = positive_reversal_inputs(covering_tx)
        bought = store_service.resolve_entitlement_product(grants[0])  # DOM-POL-001 §VII
        if bought is None:
            store_service.record_missing_product_version(grants[0])
        label = "Refund: collective goal not reached"
        reverse_transaction(
            covering_tx,
            idempotency_key=f"goal-expiry-refund:{class_id}:{purchase_correlation_id}",
            description=(f"{label} - {bought.name}" if bought else label)[:255],
            actor_seat_id=actor_seat_id, mechanism="system", **recovery_inputs,
        )
        result.purchases_refunded += 1

        for grant in grants:
            entitlement_service.expire_entitlement(
                entitlement_id=grant.entitlement_id,
                class_id=class_id,
                target_seat_id=grant.target_seat_id,
                actor_seat_id=actor_seat_id,
                product_id=grant.product_id,
                entitlement_type=grant.entitlement_type,
                acquisition_type=grant.acquisition_type,
                correlation_id=purchase_correlation_id,
                payload={
                    "reason": reason,
                    "source": "collective_goal_expiry",
                    # The refund is reachable through this transaction; the
                    # amount is the Ledger's truth and is deliberately not
                    # duplicated here (DOM-STORE-001 §VII.A).
                    "refunded_transaction_id": covering_tx.id,
                    **close_goal_request(grant),
                },
            )
            result.entitlements_expired += 1

    return result
