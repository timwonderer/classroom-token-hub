"""FEAT-PROD-004 — Complete Payroll Cycle orchestration (DOM-PROD-001 §XV, slice 8.3d).

The canonical class-level payroll-run orchestrator and the sole coordination point
for the economic-cycle boundary. It owns nothing but sequencing and atomicity: every
substantive operation underneath it is a separately-certified substrate command.

    run_payroll_cycle(...)               (step numbers are FEAT-PROD-004 §VI's)
      transaction 1: complete_payroll_cycle(...)
        0. resolve_completed_run   ── found → RETURN existing payroll_cycle_id (STOP)
        1. allocate_payroll_cycle_id
        2. settle_class_payroll_cycle           (PROD)
        3. record_run_completion                (replay anchor)
        4. —— commit ——
      transaction 2, only after transaction 1 committed a new run:
        5. compute_partial_payload              (ITR compute — complete 17/17)
           materialize_interpretation_cycle     (ITR — one immutable record)

Three orderings are held as hard invariants:

* **The replay guard is literally first.** A completed replay resolves the
  completion anchor and returns; it does NOT allocate a cycle id, settle, compute a
  timestamp, capture reference_configuration, or invoke ITR. This protects the
  seam 8.2c exposed: a replay never recaptures an advanced configuration.
* **record_run_completion is literally last before commit.** The completion row
  means "payroll for this cycle settled", so if anything before it fails, no
  completion identity survives.
* **Interpretation runs after payroll is committed.** Its failure is logged and
  cannot block or undo payroll (DOM-ITR-001 INV-ITR-008).

It performs no scheduling and no boundary derivation — the lawful cycle window is
supplied by the caller (PROD/orchestration establishes boundary legality,
DOM-CLASS-003). It never calls a domain directly for anything a substrate command
already owns.
"""

from __future__ import annotations

import logging
from typing import NamedTuple

from app.feats.base import FEATContext
from app.services.context_resolver import CanonicalContext
from app.services.interpretation.compute import compute_partial_payload
from app.services.interpretation.materialization import materialize_interpretation_cycle
from app.services.payroll.cycle_completion import (
    allocate_payroll_cycle_id,
    record_run_completion,
    resolve_completed_run,
)
from app.services.payroll.settlement import settle_class_payroll_cycle
from app.services.tlcp import class_log_ref, error_log_ref

logger = logging.getLogger(__name__)


class CompletePayrollCycleResult(NamedTuple):
    """Outcome of a payroll-cycle completion.

    ``created`` is ``True`` for a genuinely new run, ``False`` for a replay that
    resolved an already-completed run. On a replay only ``payroll_cycle_id`` and
    ``created`` are meaningful; the downstream fields are ``None`` because no
    downstream work was performed.
    """

    payroll_cycle_id: str
    created: bool
    settled_seat_ids: list[int] | None = None
    interpretation_record_id: str | None = None
    completion_created: bool | None = None


def complete_payroll_cycle(
    *,
    ctx: CanonicalContext,
    idempotency_key: str,
    cycle_started_at,
    cycle_completed_at,
    run_mechanism: str,
    scheduled_occurrence=None,
) -> CompletePayrollCycleResult:
    """The payroll half of a class-level run: settle and anchor. NO COMMIT.

    Must run inside the caller's ``FEATContext("FEAT-PROD-004", idempotency_key=...)``.
    ``cycle_started_at`` / ``cycle_completed_at`` are the lawful closed-cycle window
    supplied by the caller; ``cycle_completed_at`` is the boundary used for
    settlement. ``run_mechanism`` is ``SYSTEM`` for the automatic schedule —
    which also names the ``scheduled_occurrence`` it settles — and ``TEACHER``
    for the teacher's run (FEAT-PROD-004 §II.1).
    """
    if ctx is None or not getattr(ctx, "class_id", None):
        raise ValueError("complete_payroll_cycle requires a lawful class-bound context")
    if not idempotency_key:
        raise ValueError("complete_payroll_cycle requires an idempotency_key")
    class_id = ctx.class_id

    # 0. REPLAY GUARD — literally first. No domain work, no config read, no id
    #    allocation, no timestamp before this resolves.
    existing = resolve_completed_run(class_id, idempotency_key)
    if existing is not None:
        return CompletePayrollCycleResult(payroll_cycle_id=existing, created=False)

    # 1. Only a genuinely new run allocates a cycle identity.
    payroll_cycle_id = allocate_payroll_cycle_id()

    # 2. PROD — settle the closing cycle, stamping payroll_cycle_id on every event.
    settlement = settle_class_payroll_cycle(
        class_id=class_id,
        payroll_cycle_id=payroll_cycle_id,
        boundary_utc=cycle_completed_at,
        run_mechanism=run_mechanism,
        scheduled_occurrence=scheduled_occurrence,
        actor_ctx=ctx,
    )

    # Nothing is activated at the boundary. A change saved for the next cycle is
    # an effective-dated row in its owning domain's table, in force from its
    # effective date with nothing to activate (DOM-CLASS-003 §VII).

    # 3. Replay anchor — literally last. It exists iff settlement committed.
    completion = record_run_completion(class_id, idempotency_key, payroll_cycle_id)

    # 4. Commit belongs to the caller's FEATContext("FEAT-PROD-004"), exactly once.

    return CompletePayrollCycleResult(
        payroll_cycle_id=payroll_cycle_id,
        created=True,
        settled_seat_ids=list(settlement.settled_seat_ids),
        completion_created=completion.created,
    )


def run_payroll_cycle(
    *,
    ctx: CanonicalContext,
    idempotency_key: str,
    cycle_started_at,
    cycle_completed_at,
    run_mechanism: str,
    scheduled_occurrence=None,
) -> CompletePayrollCycleResult:
    """Execute FEAT-PROD-004: commit payroll, then materialize Interpretation.

    Opens its own FEAT transactions; callers open none. ``interpretation_record_id``
    is ``None`` on a replay or when materialization failed.
    """
    with FEATContext("FEAT-PROD-004", idempotency_key=idempotency_key) as payroll:
        result = complete_payroll_cycle(
            ctx=ctx,
            idempotency_key=idempotency_key,
            cycle_started_at=cycle_started_at,
            cycle_completed_at=cycle_completed_at,
            run_mechanism=run_mechanism,
            scheduled_occurrence=scheduled_occurrence,
        )
    if not result.created:
        return result

    # 5. Payroll is committed. The record gets its own transaction, so nothing
    #    that goes wrong here reaches the payment (DOM-ITR-001 INV-ITR-008). The
    #    writer re-validates completeness and freezes the reference configuration
    #    governing the closed cycle.
    try:
        with FEATContext(
            "FEAT-PROD-004",
            idempotency_key=idempotency_key,
            correlation_id=payroll.correlation_id,
        ):
            record_id = materialize_interpretation_cycle(
                class_id=ctx.class_id,
                payroll_cycle_id=result.payroll_cycle_id,
                cycle_started_at=cycle_started_at,
                cycle_completed_at=cycle_completed_at,
                observations_json=compute_partial_payload(
                    ctx.class_id, cycle_started_at, cycle_completed_at
                ),
            ).record.id
    except Exception as exc:
        logger.error(
            "Interpretation not materialized for class %s cycle %s; payroll is committed: %s",
            class_log_ref(ctx.class_id), result.payroll_cycle_id, error_log_ref(exc),
        )
        return result
    return result._replace(interpretation_record_id=record_id)
