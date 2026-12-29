"""
FEAT-OBL-005: Insurance Cancellation (stop renewal).

Cancellation of a lawfully purchased insurance policy is **stop-renewal**, not a
revoke or refund. Authority (EXPIRED-only model, confirmed against the docs):

- DOM-STORE-001 §1 — insurance ends at cycle boundaries; REVOKED is authorized
  only for non-insurance entitlement types.
- FEAT-STOR-002 §VIII / §IX.C / §XIV — a lawfully purchased insurance entitlement
  SHALL NOT be revoked or refunded; teacher cancellation is prospective; coverage
  is never expired early. (`INSURANCE_NON_REVOCABLE`.)
- DOM-OBL-001 §160/§241/§293 — termination is a terminal bill-cycle row
  (`next_assessment_at = NULL`) that stops future recurrence without rewriting
  prior obligation events.

What this FEAT does (and only this):
- resolve the seat's ACTIVE insurance entitlement for the policy and its premium
  lineage ``insurance:{entitlement_id}`` (DOM-OBL-001 §II.B),
- terminate that lineage at the end of the last committed period
  (DOM-OBL-001 §V.7; DOM-STORE-001 §VIII.E.1 "Stopping renewal"): the current
  period is committed; an advance-assessed next period is committed once any
  payment has been applied to its premium, and otherwise its premium is
  withdrawn in the same transaction (§V.8) and coverage ends at the current
  period's end.

What this FEAT explicitly does NOT do:
- it writes NO `REVOKED` and NO early `EXPIRED` entitlement event, and moves NO
  money (no refund). Coverage remains active and claimable until its cycle
  boundary; the terminal `EXPIRED` disposition lands at that boundary through the
  Store-owned boundary-expiry mechanism (FEAT-STOR-002), never here.

The seat↔lineage binding lives on the `assessment_events` the bill cycle drives
(FEAT-OBL-004 §VIII.5 / §IX; bill cycles are seat-blind). FEAT-OBL-004's §114 hard
invariant guarantees at most one concurrently-active entitlement per
(seat, policy_uuid), so the active lineage resolves unambiguously.

A request made while renewal is behind first records every period begun by the
request instant (FEAT-STOR-007 §VII), then terminates.

Execution model: one FEAT context composing domain commands — never another FEAT
executor (FEAT-CORE-000 §V.1).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.services import obligations_service
from app.services.context_resolver import CanonicalContext
from app.services.entitlement_read_service import get_active_insurance_grant
from app.services.insurance_coverage_service import premium_lineage_ref
from app.feats.base import requires_feat_context
from app.feats.insurance_coverage_renewal_feat import VERSION_UNRESOLVED, renew_insurance_coverage
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
from app.feats.terminate_bill_cycle_feat import (
    terminate_bill_cycle,
    TerminateBillCycleRequest,
)


@dataclass
class InsuranceCancellationResult:
    """Outcome of an insurance cancellation (stop-renewal, replay-safe)."""
    success: bool = False
    correlation_id: str | None = None
    internal_ref: str | None = None
    terminal_cycle_id: int | None = None
    coverage_boundary_at: datetime | None = None
    already_cancelled: bool = False  # lineage was already terminal (idempotent)
    error_code: str | None = None
    error_message: str | None = None


def _resolve_premium_lineages(seat_id: int, class_id: str, policy_uuid: str) -> list[str]:
    """Distinct recurring-premium lineage keys for this seat's coverage of a policy.

    The seat/class/policy binding lives on the INSURANCE_PREMIUM assessment events
    (FEAT-OBL-004 §VIII.5); the bill cycle itself is seat-blind. Returned in
    first-seen (creation) order.
    """
    refs: list[str] = []
    for a in obligations_service.get_assessment_events_for_seat_class(
        seat_id, class_id, obligation_type="INSURANCE_PREMIUM"
    ):
        if a.policy_uuid == policy_uuid and a.internal_ref not in refs:
            refs.append(a.internal_ref)
    return refs


@requires_feat_context("FEAT-OBL-005")
def execute_cancel_insurance(
    *,
    canonical_context: CanonicalContext,
    policy_uuid: str,
    idempotency_key: str,
    target_seat_id: int | None = None,
    correlation_id: str | None = None,
    reference_time_utc: datetime | None = None,
) -> InsuranceCancellationResult:
    """Cancel (stop future premiums on) a seat's active insurance coverage.

    ``target_seat_id`` defaults to the acting seat (student self-cancel); a teacher
    supplies the covered seat. Class scope comes from ``canonical_context``.

    Idempotent: cancelling already-terminated coverage returns success with
    ``already_cancelled = True`` and creates no second terminal cycle.
    """
    class_id = canonical_context.class_id
    seat_id = target_seat_id if target_seat_id is not None else canonical_context.seat_id
    correlation_id = correlation_id or f"insurance-cancel:{idempotency_key}"

    if seat_id is None or class_id is None:
        return InsuranceCancellationResult(
            success=False, correlation_id=correlation_id,
            error_code="NO_CONTEXT",
            error_message="cancellation requires a resolved seat and class",
        )

    # The seat's active coverage for the policy is one entitlement, and its
    # premium lineage derives from that entitlement alone.
    grant = get_active_insurance_grant(seat_id, class_id, policy_uuid)
    active_ref = premium_lineage_ref(grant.entitlement_id) if grant is not None else None
    latest = obligations_service.get_latest_bill_cycle(active_ref) if active_ref else None

    reference = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time", reference_time_utc=reference_time_utc,
    ).canonical_now_utc
    if latest is not None and latest.next_assessment_at is not None and not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=latest.next_assessment_at, reference=reference,
    ).is_later:
        caught_up = renew_insurance_coverage(
            class_id=class_id, entitlement_id=grant.entitlement_id,
            reference_time_utc=reference, begun_only=True,
        )
        if caught_up.skipped_reason == VERSION_UNRESOLVED:
            return InsuranceCancellationResult(
                success=False, correlation_id=correlation_id,
                error_code="RENEWAL_RECONCILIATION_PENDING",
                error_message=(
                    "Insurance renewal reconciliation is pending for this coverage, so it "
                    "cannot be cancelled yet. Nothing has been changed. Please try again "
                    "once renewal has been processed."
                ),
            )
        while caught_up.continued_as is not None:
            caught_up = caught_up.continued_as
        active_ref = premium_lineage_ref(caught_up.entitlement_id)
        latest = obligations_service.get_latest_bill_cycle(active_ref)

    if latest is None or latest.next_assessment_at is None:
        refs = [active_ref] if latest is not None else _resolve_premium_lineages(
            seat_id, class_id, policy_uuid
        )
        latest_seen = latest
        for ref in refs:
            candidate = obligations_service.get_latest_bill_cycle(ref)
            if candidate is not None:
                latest_seen = candidate
        if latest_seen is None:
            return InsuranceCancellationResult(
                success=False, correlation_id=correlation_id,
                error_code="COVERAGE_NOT_FOUND",
                error_message=(
                    f"no INSURANCE_PREMIUM lineage for seat {seat_id} / policy "
                    f"{policy_uuid} in class {class_id}"
                ),
            )
        # Renewal is already stopped (or the coverage already ended).
        return InsuranceCancellationResult(
            success=True, already_cancelled=True, correlation_id=correlation_id,
            internal_ref=latest_seen.internal_ref,
            terminal_cycle_id=latest_seen.id,
            coverage_boundary_at=latest_seen.cycle_boundary_at,
        )

    # Stop-renewal: the domain derives the termination instant (the end of the
    # last committed period) as of the resolved reference time and withdraws an
    # untouched advance premium in the same transaction.
    terminal = terminate_bill_cycle(
        TerminateBillCycleRequest(
            class_id=class_id,
            internal_ref=active_ref,
            reference_time_utc=reference_time_utc,
        ),
        context=None,
    )
    return InsuranceCancellationResult(
        success=True, correlation_id=correlation_id,
        internal_ref=active_ref,
        terminal_cycle_id=terminal.id,
        coverage_boundary_at=terminal.cycle_boundary_at,
    )
