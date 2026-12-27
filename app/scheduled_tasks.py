"""
Scheduled background tasks for Classroom Token Hub.

Contains periodic tasks that run in the background to maintain system state.
"""

import logging
import secrets
from typing import Callable, NamedTuple
from app import rls
from app.feats.base import FEATContextError, requires_feat_context
from app.services.tlcp import class_log_ref, seat_log_ref
# TODO (Phase 4): insurance_billing deleted; move to Obligations domain
# from app.utils.insurance_billing import get_insurance_billing_snapshot


@requires_feat_context("FEAT-PROD-001", key_per_call=True)
def enforce_daily_limits_job():
    """
    Scheduled job that checks active seats and records an inactive PROD event
    when the class daily limit has been reached.

    Runs hourly to ensure limits are enforced even if students close their browser.
    """
    # Compose the Productivity domain command, not the FEAT-PROD-001 entry —
    # this job already owns the envelope and exactly one FEAT executes per
    # invocation (INV-ARC-000 §VIII.2, INV-ARC-021 §V.2).
    from app.extensions import db
    from app.models import AttendanceReasonCode, AttendanceSession, ClassEconomy, Seat
    from app.services.payroll.settings import current_daily_limit_seconds
    from app.services.context_resolver import CanonicalContext
    from app.services.identity_service import resolve_teacher_seat_for_class
    from app.utils.canonical_temporal_resolver import (
        CLASS_LEVEL_EVALUATION,
        canonical_temporal_resolver,
    )
    from sqlalchemy import func
    from sqlalchemy.orm import aliased

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled daily-limit enforcement job")

    try:
        # Only a seat's single LATEST row (by timestamp, then id) says whether it
        # is currently active — the log is append-only (AttendanceSession, see
        # models.py), so an older `active` row can be superseded by a later
        # `inactive` one without ever being touched. Finding that latest row per
        # seat with a window function, filtered to `status == "active"` in the
        # same query, returns only the seats actually open right now — a small,
        # roughly constant set — instead of loading every attendance row this
        # class has ever produced (audit O2).
        latest_per_seat = (
            db.session.query(
                AttendanceSession.target_seat_id.label("seat_id"),
                AttendanceSession.class_id.label("class_id"),
                AttendanceSession.status.label("status"),
                func.row_number().over(
                    partition_by=AttendanceSession.target_seat_id,
                    order_by=(AttendanceSession.timestamp.desc(), AttendanceSession.id.desc()),
                ).label("rn"),
            )
            .subquery()
        )
        active_seats = (
            db.session.query(latest_per_seat.c.seat_id, latest_per_seat.c.class_id)
            .filter(latest_per_seat.c.rn == 1, latest_per_seat.c.status == "active")
            .all()
        )

        # A pass still open ends with its day (DOM-PROD-001 §XI.1): an exit that
        # no active row names, whatever the seat has done since.
        return_row = aliased(AttendanceSession)
        seats_with_open_pass = (
            db.session.query(AttendanceSession.target_seat_id, AttendanceSession.class_id)
            .filter(
                AttendanceSession.reason_code == AttendanceReasonCode.HALL_PASS.value,
                ~db.session.query(return_row.id).filter(
                    return_row.class_id == AttendanceSession.class_id,
                    return_row.target_seat_id == AttendanceSession.target_seat_id,
                    return_row.hall_pass_id == AttendanceSession.hall_pass_id,
                    return_row.status == "active",
                ).exists(),
            )
            .distinct()
            .all()
        )

        seat_ids_by_class_id = {}
        for seat_id, class_id in {tuple(row) for row in [*active_seats, *seats_with_open_pass]}:
            seat_ids_by_class_id.setdefault(class_id, []).append(seat_id)

        checked_count = 0
        closed_count = 0

        for class_id, seat_ids in seat_ids_by_class_id.items():
            with rls.class_context(db.session, class_id):
                class_row = ClassEconomy.query.filter_by(class_id=class_id).first()
                if class_row is None:
                    continue

                # Previously guarded on `class_row.section`, so a class with no
                # section label never had its configured daily limit enforced here
                # at all. The limit is class-scoped policy; the label is not a
                # precondition for it (INV-ARC-014 §V).
                #
                # A missing limit is no longer a reason to skip the class. The
                # end-of-day termination in DOM-PROD-001 §312 is unconditional — it
                # is not contingent on a daily limit being configured — so only the
                # §314 limit arithmetic below is skipped when `daily_limit` is None.
                daily_limit = current_daily_limit_seconds(class_id)

                actor_seat_id = resolve_teacher_seat_for_class(class_id).id
                ctx = CanonicalContext(
                    user_id=class_row.teacher_user_id,
                    class_id=class_id,
                    seat_id=actor_seat_id,
                    actor_role="teacher",
                )
                now_evaluation = canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=ctx,
                    primitive="current_time",
                )
                now_utc = now_evaluation.canonical_now_utc

                # Seat-then-class (INV-LED-015, DOM-LED-001 §VII): each per-seat
                # iteration below runs in its own savepoint (so one seat's failure
                # doesn't abort the whole job), and a successful savepoint keeps
                # its locks for the rest of this OUTER transaction. Locking only
                # {seat_id, actor_seat_id} per iteration is ascending within that
                # pair, but not across iterations: processing seat 3 before seat 1
                # can leave this job holding the (lower) teacher seat while it still
                # has seat 1 ahead of it in the loop, so a concurrent payroll run
                # already holding seat 1 and waiting on the teacher seat deadlocks
                # against this job waiting on seat 1 (CodeRabbit review on PR #1832
                # of commit f0478037). Pre-lock the WHOLE batch -- every seat this
                # job will touch, plus the actor seat -- ascending, once, before any
                # per-seat savepoint opens, exactly as settle_class_payroll_cycle
                # already does for its own student batch.
                #
                # A seat enumerated above can vanish (be deleted) before this runs.
                # The per-seat loop below already tolerates that (its own lookup
                # returns None and it continues), so this batch lock must tolerate
                # it too, rather than raising past the per-seat savepoint boundary
                # and aborting the whole job -- the exact regression this job exists
                # to not reintroduce (Codex review on PR #1832 of commit 0a691213).
                # Lock only the rows that still exist, ascending by id, and skip
                # any seat that is gone by the time this query runs.
                candidate_ids = sorted(set(seat_ids) | {actor_seat_id})
                locked_seats = (
                    Seat.query.filter(Seat.class_id == class_id, Seat.id.in_(candidate_ids))
                    .order_by(Seat.id.asc())
                    .with_for_update()
                    .all()
                )
                existing_ids = {seat.id for seat in locked_seats}
                seat_ids = [sid for sid in seat_ids if sid in existing_ids]

                for seat_id in seat_ids:
                    try:
                        with db.session.begin_nested():
                            checked_count += 1

                            # An unclaimed seat is not an attendance subject, so its
                            # retained open session is left untouched rather than
                            # written to (DOM-IDEN-002 §VIII).
                            seat = Seat.query.filter_by(
                                id=seat_id,
                                class_id=class_id,
                                role="student",
                            ).filter(Seat.claimed_at.isnot(None)).first()
                            if seat is None:
                                continue

                            from app.services.attendance_service import close_due_attendance_intervals
                            closures = close_due_attendance_intervals(ctx=ctx, seat_id=seat_id, as_of_utc=now_utc)
                            closed_count += len(closures)
                            from app.services.attendance_writer_service import close_due_hanging_hall_pass
                            closed_count += len(close_due_hanging_hall_pass(ctx=ctx, seat_id=seat_id, as_of_utc=now_utc))
                    except FEATContextError:
                        # A constitutional violation is never per-seat noise. Swallowing
                        # it here is how this job reported success while closing zero
                        # sessions for eight weeks; let it abort the run and surface.
                        raise
                    except Exception as e:
                        logger.error(
                            "Error checking daily limit for seat %s in class %s: %s",
                            seat_log_ref(seat_id),
                            class_log_ref(class_id),
                            e,
                            exc_info=True,
                        )
                        continue
        logger.info(
            "Daily-limit enforcement job completed. Checked %s active seats, closed %s sessions",
            checked_count,
            closed_count,
        )

    except Exception as e:
        db.session.rollback()
        logger.error(f"Daily-limit enforcement job failed: {e}", exc_info=True)


@requires_feat_context("FEAT-OPS-001", key_per_call=True)
def database_maintenance_job():
    """
    Scheduled job that performs nightly database maintenance tasks.
    Runs at 2 AM UTC to clean up orphaned entries and maintain data integrity.
    """
    # Import here to avoid circular imports
    from app.extensions import db

    logger = logging.getLogger(__name__)
    logger.info("Starting nightly database maintenance job")

    total_cleaned = 0

    try:
        # Task 1: StoreItemBlock orphan cleanup REMOVED.
        # store_item_blocks table dropped (migration 7c3d4e5f6a7b) — unauthorized per DOM-STORE-001.
        # Canonical replacement: store_item_visibility (seat_id scoped, no block/period key).
        # TODO: Implement store_item_visibility orphan cleanup if needed.
        logger.info("StoreItemBlock cleanup skipped — table dropped (migration 7c3d4e5f6a7b)")

        logger.info(
            "Skipping legacy join_code backfill in nightly maintenance; "
            "records are expected to already be class-scoped."
        )
        logger.info(f"Database maintenance completed. Total orphaned entries cleaned: {total_cleaned}")

    except Exception as e:
        db.session.rollback()
        logger.error(f"Database maintenance job failed: {e}", exc_info=True)

def run_rent_reconciliation_job():
    """Materialize the recurring rent lifecycle for every rent-enabled class.

    Canonical single mechanism (FEAT-OBL-002): for each class this creates the
    initial cycle + assessments on first run, advances successor cycles once a
    cycle's ``next_assessment_at`` has been reached, and expires the prior
    cycle's PERK hall passes at the rent boundary. The whole thing is idempotent,
    so re-running produces no duplicate cycles, assessments, or expiry events.

    Each class is reconciled under its OWN top-level FEAT transaction so a
    failure in one class cannot roll back or block another. This function is
    therefore a plain loop — it must NOT itself hold a FEAT context, which would
    force every class into a single shared correlation/transaction.
    """
    from app.extensions import db
    from app.models import ClassEconomy
    from app.services.class_configuration_query_service import is_feature_enabled
    from app.feats.reconcile_rent_feat import execute_reconcile_rent

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled rent reconciliation job")

    reconciled = 0
    skipped = 0
    failed = 0
    try:
        class_ids = [row.class_id for row in ClassEconomy.query.order_by(ClassEconomy.class_id.asc()).all()]
    except Exception:
        db.session.rollback()
        logger.exception("Rent reconciliation job could not enumerate classes")
        return

    for class_id in class_ids:
        with rls.class_context(db.session, class_id):
            # Class-level rent gate short-circuit (execute_reconcile_rent also guards,
            # but skipping here avoids opening a FEAT transaction for disabled classes).
            try:
                if not is_feature_enabled(class_id, "rent"):
                    skipped += 1
                    continue
                # Each sweep is its own command; DOM-OBL-001 §V.7 succession conflict,
                # not this key, stops two sweeps from deriving the same cycle twice.
                result = execute_reconcile_rent(
                    class_id, idempotency_key=f"rent-reconcile:{class_id}:{secrets.token_hex(12)}"
                )
                reconciled += 1
                if result.cycles_created or result.perks_expired:
                    logger.info(
                        "Rent reconciliation for class %s: reason=%s cycles=%s assessments=%s perks_expired=%s",
                        class_log_ref(class_id),
                        result.reason,
                        result.cycles_created,
                        result.assessments_created,
                        result.perks_expired,
                    )
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception("Rent reconciliation failed for class %s", class_log_ref(class_id))
                continue

    logger.info(
        "Rent reconciliation job completed. Reconciled %s class(es), skipped %s, failed %s",
        reconciled,
        skipped,
        failed,
    )


def run_automatic_payroll_job():
    """Automatic payroll: fire the canonical completion FEAT for every due class.

    Automatic payroll is merely a second *initiation mechanism* for the same
    economic-cycle completion as manual payroll (DOM-PROD-001 §XV). This job owns
    exactly one question — "is this class due for automatic payroll now?" — and
    then becomes just another caller of ``complete_payroll_cycle``, as ``SYSTEM``
    (FEAT-PROD-004 §II.1). It contains no payroll, interpretation, or activation
    logic of its own.

    A class is due when its derived next payroll date is at or before now
    (DOM-PROD-001 §XV.5; ``app.services.payroll.schedule``). Nothing is stored to
    advance: the run's SYSTEM payroll events record the **scheduled occurrence**
    they settled, and that record is what moves the next date on, so a failed
    run simply stays due. The occurrence is also the deterministic command
    identity: every retry of it derives the same idempotency key, while the next
    occurrence derives a different one, so the ``payroll_cycle_completion``
    anchor makes scheduler retries idempotent. Each class runs under its OWN
    top-level FEAT transaction (a plain loop, no shared FEAT context), so one
    class's failure cannot roll back or block another.
    """
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.feats.complete_payroll_cycle import complete_payroll_cycle
    from app.services.payroll.settlement import NoPayableAttendanceError
    from app.models import ClassEconomy
    from app.services.class_configuration_query_service import is_feature_enabled
    from app.services.context_resolver import CanonicalContext
    from app.services.identity_service import resolve_teacher_seat_for_class
    from app.services.payroll.cycle_completion import get_completed_cycle_window
    from app.services.payroll.schedule import due_payroll_occurrences
    from app.utils.canonical_temporal_resolver import (
        CLASS_LEVEL_EVALUATION,
        SYSTEM_LEVEL_EVALUATION,
        canonical_temporal_resolver,
    )

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled automatic-payroll job")

    now = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time"
    ).canonical_now_utc
    try:
        due = due_payroll_occurrences(now=now)
    except Exception:
        db.session.rollback()
        logger.exception("Automatic-payroll job could not enumerate due classes")
        return

    ran = 0
    skipped = 0
    failed = 0
    for class_id, scheduled_occurrence in due:
        with rls.class_context(db.session, class_id):
            try:
                if not is_feature_enabled(class_id, "payroll"):
                    skipped += 1
                    continue
                class_row = db.session.get(ClassEconomy, class_id)
                if class_row is None or not class_row.teacher_user_id:
                    skipped += 1
                    continue

                ctx = CanonicalContext(
                    user_id=class_row.teacher_user_id,
                    class_id=class_id,
                    seat_id=resolve_teacher_seat_for_class(class_id).id,
                    actor_role="teacher",
                )
                boundary_utc = canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=ctx,
                    primitive="current_time",
                ).canonical_now_utc
                cycle_started_at, cycle_completed_at = get_completed_cycle_window(
                    class_id, boundary_utc=boundary_utc
                )

                idempotency_key = f"auto-payroll:{class_id}:{scheduled_occurrence.isoformat()}"
                with FEATContext("FEAT-PROD-004", idempotency_key=idempotency_key):
                    complete_payroll_cycle(
                        ctx=ctx,
                        idempotency_key=idempotency_key,
                        cycle_started_at=cycle_started_at,
                        cycle_completed_at=cycle_completed_at,
                        run_mechanism="SYSTEM",
                        scheduled_occurrence=scheduled_occurrence,
                    )
                ran += 1
            except NoPayableAttendanceError:
                # Nothing closed and unpaid yet. No SYSTEM event is recorded, so the
                # occurrence stays due and the next hourly tick pays it once a
                # student has clocked out; the following payday is still counted
                # from the occurrence, so paydays do not drift.
                skipped += 1
                db.session.rollback()
                logger.info("Automatic payroll for class %s deferred: no payable attendance", class_log_ref(class_id))
                continue
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception("Automatic payroll failed for class %s", class_log_ref(class_id))
                continue

    logger.info(
        "Automatic-payroll job completed. Ran %s class(es), skipped %s, failed %s",
        ran, skipped, failed,
    )


def run_audit_invariant_check_job():
    """Nightly audit chain integrity verification (DOM-OPS-002 §6.3).

    Dispatches one read-only execution per chain scope, each walking its chain
    completely to the head (DOM-OPS-001 INV-OPS-005A), then appends one
    aggregate run record. ``/health/status`` derives ``invariant_verification``
    from that record. Nothing here names a class except by public reference.
    """
    logger = logging.getLogger(__name__)
    logger.info("Starting nightly audit invariant check")
    try:
        from app.feats.job_evidence import verify_scope_records
        from app.utils.audit_verifier import record_verification_run, run_verification_dispatch
        run = run_verification_dispatch(execute=verify_scope_records)
        recorded = record_verification_run(run)
        summary = (
            "Audit invariant check: %d chain(s); verified %d, invalid %d, degraded %d, "
            "dispatch failed %d; evidence %s"
        )
        values = (run.scopes, run.verified, run.invalid, run.degraded, run.dispatch_failed,
                  "recorded" if recorded else "NOT recorded")
        if run.invalid or run.degraded or run.dispatch_failed or not recorded:
            logger.error(summary, *values)
        else:
            logger.info(summary, *values)
    except Exception:
        logger.exception("Audit invariant check job encountered an unhandled error")


def run_insurance_expiry_job():
    """Daily insurance boundary expiry: EXPIRE coverage whose cycle boundary passed.

    The canonical terminal disposition for purchased insurance is EXPIRED at the
    coverage boundary — never REVOKED or refunded (FEAT-STOR-002 §IX.C, DOM-STORE-001
    §1). Coverage stops renewing when its recurring premium lineage is terminated,
    meaning a terminal ``bill_cycles`` row with ``next_assessment_at IS NULL``
    (DOM-OBL-001 §V.7, §VII.2). Two paths write that row today, both through
    ``terminate_bill_cycle``: FEAT-OBL-005 cancellation and FEAT-STOR-007
    nonpayment (``CANCEL_AFTER_X_DAYS``). Teacher offering-cancel is not
    implemented. This job is the Store-owned boundary trigger: it reads
    the bill-cycle table directly for terminal insurance lineages whose
    ``cycle_boundary_at`` has been reached and writes EXPIRED for the matching
    coverage through the FEAT-STOR-002 domain command.

    The work-list is the table itself — terminal rows past boundary — so there is no
    per-entitlement enumeration and no lag: a lineage becomes due the day its
    boundary arrives. Each expiry runs under its OWN top-level FEAT-STOR-002 context
    (isolated failure), and ``expire_entitlement`` is idempotent (an already-EXPIRED
    lineage is a no-op), so re-runs are safe.
    """
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.models import BillCycle
    from app.services import entitlement_service
    from app.services.identity_service import resolve_teacher_seat_for_class
    from app.services.insurance_coverage_service import (
        entitlement_id_for_premium_lineage,
        get_insurance_grant,
        get_terminal_event,
    )
    from app.utils.canonical_temporal_resolver import (
        SYSTEM_LEVEL_EVALUATION,
        canonical_temporal_resolver,
    )

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled insurance boundary-expiry job")

    now = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time"
    ).canonical_now_utc
    try:
        terminal_cycles = (
            BillCycle.query
            .filter(
                BillCycle.next_assessment_at.is_(None),   # terminal — recurrence stopped
                BillCycle.cycle_boundary_at <= now,       # coverage boundary reached
            )
            .order_by(BillCycle.class_id.asc(), BillCycle.id.asc())
            .all()
        )
    except Exception:
        db.session.rollback()
        logger.exception("Insurance expiry job could not enumerate terminal cycles")
        return

    expired = 0
    skipped = 0
    failed = 0
    for cycle in terminal_cycles:
        with rls.class_context(db.session, cycle.class_id):
            try:
                # The premium lineage names its entitlement (DOM-OBL-001 §II.B:
                # ``insurance:{entitlement_id}``). Any other lineage (e.g. rent) is
                # skipped. Resolving by entitlement — not by seat + policy — means a
                # repurchase of the same policy is never expired by its predecessor's
                # terminal row.
                entitlement_id = entitlement_id_for_premium_lineage(cycle.internal_ref)
                grant = (
                    get_insurance_grant(cycle.class_id, entitlement_id)
                    if entitlement_id else None
                )
                if grant is None or get_terminal_event(cycle.class_id, entitlement_id) is not None:
                    # Not insurance, or already expired (e.g. at a nonpayment deadline).
                    skipped += 1
                    continue

                # EXPIRED takes effect at the termination instant (the end of the last
                # committed period, DOM-OBL-001 §V.7), not when this job happened to run.
                # In UTC, so the idempotency key is the same whatever offset the driver returns.
                boundary = canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION,
                    primitive="localize_timestamp",
                    timestamp=cycle.cycle_boundary_at,
                ).local_timestamp
                idempotency_key = (
                    f"insurance-expiry:{grant.entitlement_id}:{boundary.isoformat()}"
                )
                with FEATContext("FEAT-STOR-002", idempotency_key=idempotency_key):
                    entitlement_service.expire_entitlement(
                        entitlement_id=grant.entitlement_id,
                        class_id=cycle.class_id,
                        target_seat_id=grant.target_seat_id,
                        actor_seat_id=resolve_teacher_seat_for_class(cycle.class_id).id,
                        product_id=grant.product_id,
                        entitlement_type="INSURANCE",
                        acquisition_type=grant.acquisition_type,
                        correlation_id=idempotency_key,
                        payload={
                            "source": "run_insurance_expiry_job",
                            "policy_uuid": (grant.payload or {}).get("policy_uuid"),
                        },
                        effective_at=boundary,
                    )
                expired += 1
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception(
                    "Insurance expiry failed for lineage %s", cycle.internal_ref
                )
                continue

    logger.info(
        "Insurance boundary-expiry job completed. Expired %s, skipped %s, failed %s",
        expired, skipped, failed,
    )


def run_insurance_renewal_job():
    """Insurance coverage renewal (FEAT-STOR-007) for every active insurance entitlement.

    For each entitlement without a terminal event: apply the purchased
    version's nonpayment behavior, then — while the lineage's assessment point
    has arrived — schedule the next coverage period, assess its premium, and
    attempt automatic payment. Each entitlement runs under its OWN top-level
    FEAT-STOR-007 context (a plain loop, no shared FEAT context), so one
    entitlement's failure cannot roll back or block another. Idempotent: a
    rerun finds every step already recorded and writes nothing.
    """
    from app.extensions import db
    from app.feats.insurance_coverage_renewal_feat import (
        execute_insurance_coverage_renewal,
        list_renewable_insurance_entitlements,
    )

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled insurance coverage-renewal job")

    try:
        work = list_renewable_insurance_entitlements()
    except Exception:
        db.session.rollback()
        logger.exception("Insurance renewal job could not enumerate entitlements")
        return

    renewed = 0
    terminated = 0
    failed = 0
    for class_id, entitlement_id in work:
        with rls.class_context(db.session, class_id):
            try:
                result = execute_insurance_coverage_renewal(
                    class_id=class_id,
                    entitlement_id=entitlement_id,
                    idempotency_key=f"FEAT-STOR-007:renew:{entitlement_id}",
                )
                if result.cycles_scheduled:
                    renewed += 1
                if result.terminated_for_nonpayment:
                    terminated += 1
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception("Insurance renewal failed for entitlement %s", entitlement_id)
                continue

    logger.info(
        "Insurance coverage-renewal job completed. Renewed %s, terminated for nonpayment %s, failed %s",
        renewed, terminated, failed,
    )


def run_collective_goal_expiry_job():
    """Close lapsed collective goals, and settle outcomes a contributor is still owed.

    DOM-STORE-001 §VIII.E.5. Two work-lists, both safe to repeat:

    1. Goals with no recorded outcome whose deadline has passed, withdrawn ones
       included, because their contributors still hold money in them. A goal whose
       conditions hold is recorded as met instead of refunded. Every command that
       can complete a goal records that itself; this is the final check.
    2. Goals already redeemed, reversed or expired that have an unsettled
       contribution on a claimed seat: a contributor whose seat was unclaimed at
       the time and has since been claimed again.

    Each goal runs under its own top-level FEAT, so one failure is isolated.
    """
    from app.extensions import db
    from app.feats.collective_goal_expiry_feat import expire_lapsed_collective_goal
    from app.feats.entitlement_lifecycle_feat import settle_goal_redemption
    from app.feats.transaction_void_feat import settle_goal_reversal
    from app.models import CollectiveGoalEvent, StoreProduct
    from app.services.identity_service import resolve_teacher_seat_for_class
    from app.services.store import collective_goals

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled collective-goal expiry job")

    try:
        goals = (
            db.session.query(StoreProduct.class_id, StoreProduct.product_lineage_uuid)
            .filter(StoreProduct.item_type == 'collective')
            .distinct()
            .order_by(StoreProduct.class_id.asc(), StoreProduct.product_lineage_uuid.asc())
            .all()
        )
        recorded = {}
        for event in CollectiveGoalEvent.query.all():
            recorded.setdefault((event.class_id, event.product_lineage_uuid), set()).add(event.event_type)
        unsettled = collective_goals.goals_with_unsettled_contributions()
    except Exception:
        db.session.rollback()
        logger.exception("Collective-goal expiry job could not enumerate goals")
        return

    expired = refunded = settled = unresolved = failed = 0
    for class_id, lineage in goals:
        # Each goal's work runs inside its own class (app/rls.py).
        with rls.class_context(db.session, class_id):
            try:
                outcomes = recorded.get((class_id, lineage), set())
                if outcomes == {collective_goals.GOAL_MET}:
                    continue
                if outcomes and (class_id, lineage) not in unsettled:
                    continue
                product = collective_goals.newest_goal_version(class_id, lineage)
                if not outcomes:
                    if (
                        collective_goals.goal_became_another_item(class_id, lineage)
                        and not collective_goals.standing_contributions(class_id, lineage)
                    ):
                        continue
                    if not collective_goals.goal_has_lapsed(product) and (
                        product.availability_state == "RETIRED"
                        or not collective_goals.goal_conditions_hold(product)
                    ):
                        continue

                command = dict(
                    class_id=class_id, actor_seat_id=resolve_teacher_seat_for_class(class_id).id,
                )
                if collective_goals.GOAL_REDEEMED in outcomes:
                    settled += settle_goal_redemption(
                        product_lineage_uuid=lineage,
                        idempotency_key=f"goal-settle:{class_id}:{lineage}", **command)
                elif collective_goals.GOAL_REVERSED in outcomes:
                    settled += settle_goal_reversal(
                        product_lineage_uuid=lineage,
                        idempotency_key=f"goal-settle:{class_id}:{lineage}", **command)
                else:
                    result = expire_lapsed_collective_goal(
                        product=product, idempotency_key=f"goal-expiry:{class_id}:{lineage}", **command)
                    expired += result.entitlements_expired
                    refunded += result.purchases_refunded
                    unresolved += len(result.unresolved_correlations)
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception(
                    "Collective-goal processing failed for lineage %s in class %s",
                    lineage, class_log_ref(class_id),
                )
                continue

    logger.info(
        "Collective-goal expiry job completed. Expired %s entitlement(s) across "
        "%s refunded purchase(s); settled %s returning contributor(s), %s unresolved "
        "purchase(s) left for review, %s goal(s) failed",
        expired, refunded, settled, unresolved, failed,
    )


def run_ledger_settlement_job():
    """Settle every seat context carrying unsettled ledger activity.

    ``create_pending_transaction`` is the only ledger write boundary and it
    creates every effect PENDING, so settlement is what admits money to posted
    history: it assigns ``posting_sequence`` and advances
    ``LedgerBalanceSnapshot``. Nothing else in the application calls it, which
    means without this job no transaction ever posts, every snapshot stays
    absent, and every posted-balance read answers zero forever.
    """
    from app.services.ledger_settlement_service import settle_pending_transaction_contexts

    logger = logging.getLogger(__name__)
    summary = settle_pending_transaction_contexts()
    logger.info(
        "Ledger settlement sweep completed; settled %s context(s), failed %s context(s)",
        summary["settled_contexts"], summary["failed_contexts"],
    )
    return summary


def run_savings_interest_job():
    """Pay each closed savings-interest window for eligible class seats.

    Payout windows are the teacher-configured cadence in class-local time
    (SPEC-ECON-001 §14.1). An hourly tick pays nothing until a window closes,
    then pays that window once; later ticks find it already keyed.
    """
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.models import Seat
    from app.services.ledger_interest_service import apply_savings_interest
    from app.services.ledger_recovery_service import lock_ledger_seats
    from app.utils.canonical_temporal_resolver import (
        SYSTEM_LEVEL_EVALUATION,
        canonical_temporal_resolver,
    )

    # Interest accrues on posted balances only (SPEC-ECON-001 §9.2), so an
    # unsettled ledger presents a zero base and this job underpays silently
    # rather than failing. Two independent interval jobs have no ordering
    # guarantee between them, so the dependency is discharged here instead of
    # being left to registration order.
    # ``or {}``: a caller (e.g. a test isolating the lock-order regression from
    # settlement entirely) may monkeypatch this to a bare no-op returning None.
    settlement_summary = run_ledger_settlement_job() or {}
    # A seat this sweep could not settle still carries its PRIOR posted
    # snapshot, understating its real posted balance. savings_interest's own
    # idempotency key is scoped per (class, seat, payout window) — never per
    # run — so skipping that seat here costs nothing: a later tick, once that
    # seat finally settles, pays its still-open window against the correct
    # balance. Finalizing it now against a stale snapshot instead would
    # underpay it for a window that never gets revisited (#1640).
    failed_seats_by_class: dict[str, set[int]] = {}
    for seat_id, failed_class_id in settlement_summary.get("failed_seat_class_pairs", ()):
        failed_seats_by_class.setdefault(failed_class_id, set()).add(seat_id)

    logger = logging.getLogger(__name__)
    class_ids = [row[0] for row in db.session.query(Seat.class_id).distinct().all()]
    posted = 0
    failed = 0
    skipped_unsettled = 0
    run_key = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time"
    ).canonical_now_utc.strftime("%Y-%m-%dT%H")
    for class_id in class_ids:
        with rls.class_context(db.session, class_id):
            # Claimed student seats only (DOM-IDEN-005 §VII-VIII: participation is
            # lawful only once a Seat is bound to a User). This read carried neither
            # filter, so it paid savings interest to teacher seats and to unclaimed
            # seats holding a savings balance preserved through unclaim — the latter
            # every payout window, forever.
            seats = (
                Seat.query
                .filter(
                    Seat.class_id == class_id,
                    Seat.role == "student",
                    Seat.claimed_at.isnot(None),
                )
                .order_by(Seat.id.asc())
                .all()
            )
            unsettled_seat_ids = failed_seats_by_class.get(class_id, frozenset())
            if unsettled_seat_ids:
                skipped_unsettled += len(unsettled_seat_ids & {seat.id for seat in seats})
                seats = [seat for seat in seats if seat.id not in unsettled_seat_ids]
            try:
                with FEATContext(
                    "FEAT-LED-001",
                    idempotency_key=f"savings-interest-job:{class_id}:{run_key}",
                ):
                    # A class payout must not retain the class economy lock while
                    # acquiring another seat: payroll may already hold that seat.
                    # Lock the complete batch in canonical order before any effect.
                    locked_seats = lock_ledger_seats(class_id, [seat.id for seat in seats])
                    for seat in locked_seats:
                        if seat.role == "student" and seat.claimed_at is not None:
                            posted += len(apply_savings_interest(seat))
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception("Savings-interest payout failed for class %s", class_log_ref(class_id))
    logger.info(
        "Savings-interest job completed; posted %s payout(s), failed %s class(es), "
        "skipped %s seat(s) unsettled this run",
        posted, failed, skipped_unsettled,
    )


SCHEDULED_JOB_MAX_INSTANCES = 1


def run_store_item_expiry_job():
    """Record EXPIRED for Store items whose ``auto_expiry_days`` boundary passed.

    FEAT-STOR-002 §VIII: expiry is lawful once canonical time proves the
    product's finite validity boundary was reached and the lineage has not
    ended. The boundary is ``entitlement_expires_at`` (grant + the frozen
    version's days, class-local); the event is stamped with it, not with the
    moment this sweep ran. A lineage with a redemption request waiting is left
    alone: that request is governed by when it was submitted (DOM-STORE-001
    §IX), and if it is returned unused a later sweep expires it. Each expiry is
    its own FEAT-STOR-002 transaction, keyed by lineage, so a failure is
    isolated and a re-run is a no-op.
    """
    from app.extensions import db
    from app.feats.base import FEATContext
    from app.models import EntitlementEvent, StoreProduct
    from app.services import entitlement_service
    from app.services.entitlement_read_service import (
        _STORE_EXPIRING_TYPES,
        entitlement_expires_at,
        entitlement_past_expiry,
        entitlements_with_pending_action,
        used_hall_pass_ids,
    )
    from app.services.identity_service import resolve_teacher_seat_for_class
    from sqlalchemy.orm import aliased

    logger = logging.getLogger(__name__)
    logger.info("Starting scheduled store item expiry job")

    ended = aliased(EntitlementEvent)
    try:
        # Only versions with an expiry can expire anything, in any state: a
        # holding keeps the terms of the version it was granted under, retired
        # by a later edit or not (FEAT-STOR-002 §VIII).
        expiring_versions = (
            db.session.query(StoreProduct.policy_uuid)
            .filter(StoreProduct.auto_expiry_days > 0)
            .scalar_subquery()
        )
        grants = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.event_type == "GRANTED",
                EntitlementEvent.payload["policy_uuid"].as_string().in_(expiring_versions),
                EntitlementEvent.entitlement_type.in_(_STORE_EXPIRING_TYPES),
                EntitlementEvent.acquisition_type != "PERK",
                ~db.session.query(ended.event_id).filter(
                    ended.entitlement_id == EntitlementEvent.entitlement_id,
                    ended.class_id == EntitlementEvent.class_id,
                    ended.event_type.in_(["CONSUMED", "EXPIRED", "REVOKED"]),
                ).exists(),
            )
            .order_by(EntitlementEvent.class_id.asc(), EntitlementEvent.timestamp.asc())
            .all()
        )
        due = []
        for grant in grants:
            expires_at = entitlement_expires_at(grant)
            if entitlement_past_expiry(grant, expires_at=expires_at):
                due.append((grant, expires_at))
    except Exception:
        db.session.rollback()
        logger.exception("Store item expiry job could not enumerate holdings")
        return

    expired = skipped = failed = 0
    for grant, expires_at in due:
        with rls.class_context(db.session, grant.class_id):
            try:
                ids = [grant.entitlement_id]
                if (
                    entitlements_with_pending_action(grant.class_id, ids)
                    or used_hall_pass_ids(grant.class_id, ids)
                ):
                    skipped += 1
                    continue
                idempotency_key = f"store-expiry:{grant.entitlement_id}"
                with FEATContext("FEAT-STOR-002", idempotency_key=idempotency_key):
                    entitlement_service.expire_entitlement(
                        entitlement_id=grant.entitlement_id,
                        class_id=grant.class_id,
                        target_seat_id=grant.target_seat_id,
                        actor_seat_id=resolve_teacher_seat_for_class(grant.class_id).id,
                        product_id=grant.product_id,
                        entitlement_type=grant.entitlement_type,
                        acquisition_type=grant.acquisition_type,
                        correlation_id=f"corr_{idempotency_key}",
                        payload={
                            "source": "run_store_item_expiry_job",
                            "policy_uuid": (grant.payload or {}).get("policy_uuid"),
                        },
                        effective_at=expires_at,
                    )
                expired += 1
            except Exception:
                failed += 1
                db.session.rollback()
                logger.exception("Store item expiry failed for entitlement %s", grant.entitlement_id)

    logger.info(
        "Store item expiry job completed. Expired %s, skipped %s, failed %s",
        expired, skipped, failed,
    )


class ScheduledJobSpec(NamedTuple):
    """One scheduled job's registration, declared apart from the scheduler.

    The jobs used to be registered by ten inline ``scheduler.add_job`` calls
    inside ``init_scheduled_tasks``, which is skipped under TESTING and only
    reachable by starting a real BackgroundScheduler. That made "is this job
    registered at all?" untestable — and a settlement sweep that existed as a
    function nobody scheduled is exactly the defect that shipped. Declaring the
    set here lets a test assert membership and ordering without a scheduler.
    """

    id: str
    name: str
    func: Callable[[], object]
    trigger: str
    trigger_kwargs: dict


# Ordering is meaningful where one job depends on another having run: ledger
# settlement precedes savings interest because interest accrues on posted
# balances only. Registration order alone does not enforce that at runtime —
# run_savings_interest_job discharges the dependency itself — but declaring it
# here keeps the relationship visible and assertable.
def purge_stale_teacher_accounts_job():
    from app.services.teacher_lifecycle import purge_stale_teacher_accounts
    return purge_stale_teacher_accounts()


def purge_expired_teacher_signups_job():
    from app.feats.teacher_signup_feat import purge_expired_signups
    from app.feats.base import generate_correlation_id
    return purge_expired_signups(correlation_id=generate_correlation_id(),
        idempotency_key='teacher-signup:purge')


def expire_credential_operations_job():
    """Erase expired credential ceremonies and pending TOTP candidates.

    SPEC-IDEN-002 §V/§VI: pending TOTP material loses authority at the deadline
    and is physically erased by the earliest cleanup execution.
    """
    from app.feats.credential_operations_feat import expire_credential_operations
    from app.feats.base import generate_correlation_id
    return expire_credential_operations(correlation_id=generate_correlation_id())


def close_prior_day_hall_pass_requests_job():
    """Close every class's hall-pass requests whose day has ended (FEAT-PROD-002 §III.A)."""
    from app.extensions import db
    from app.feats.base import FEATContextError, generate_correlation_id
    from app.feats.hall_pass_request_feat import close_prior_day_hall_pass_requests
    from app.models import ClassEconomy
    from app.services.context_resolver import CanonicalContext
    from app.services.hall_pass_request_queue import list_class_ids_with_pending_hall_pass_requests
    from app.services.identity_service import resolve_teacher_seat_for_class

    logger = logging.getLogger(__name__)
    for class_id in list_class_ids_with_pending_hall_pass_requests():
        with rls.class_context(db.session, class_id):
            try:
                class_row = db.session.get(ClassEconomy, class_id)
                close_prior_day_hall_pass_requests(
                    ctx=CanonicalContext(
                        user_id=class_row.teacher_user_id,
                        class_id=class_id,
                        seat_id=resolve_teacher_seat_for_class(class_id).id,
                        actor_role="teacher",
                    ),
                    correlation_id=generate_correlation_id(),
                    idempotency_key=f"hall-pass-request-close:{generate_correlation_id()}",
                )
            except FEATContextError:
                raise
            except Exception as e:
                db.session.rollback()
                logger.error(
                    "Error closing hall-pass requests in class %s: %s",
                    class_log_ref(class_id), e, exc_info=True,
                )


SCHEDULED_JOB_SPECS: tuple[ScheduledJobSpec, ...] = (
    # The nine hourly jobs below are cron-triggered on distinct minutes of the
    # hour, not `interval, hours=1`. An interval trigger anchors to the instant
    # the job was added — the same moment, for every job, at process start — so
    # all nine became due in the same minute, every hour, for the life of the
    # process (audit O3). A fixed cron minute also means the cadence survives a
    # restart: the previous anchor-to-startup scheme could drift an hour's worth
    # of jobs onto a different minute on every deploy. Relative order is kept
    # (ledger settlement's minute precedes savings interest's).
    ScheduledJobSpec(
        id='expired_teacher_signups',
        name='Delete expired teacher signup staging',
        func=purge_expired_teacher_signups_job,
        trigger='cron',
        trigger_kwargs={'minute': 54},
    ),
    # Hourly: erases pending TOTP seeds of credential operations past their
    # interactive deadline (SPEC-IDEN-002 §VI). Idempotent: a swept row is terminal.
    ScheduledJobSpec(
        id='expire_credential_operations',
        name='Expire credential operations past their deadline',
        func=expire_credential_operations_job,
        trigger='cron',
        trigger_kwargs={'minute': 9},
    ),
    ScheduledJobSpec(
        id='stale_teacher_accounts',
        name='Delete stale teacher accounts',
        func=purge_stale_teacher_accounts_job,
        trigger='cron',
        trigger_kwargs={'minute': 6},
    ),
    ScheduledJobSpec(
        id='close_prior_day_hall_pass_requests',
        name='Close hall-pass requests whose day has ended',
        func=close_prior_day_hall_pass_requests_job,
        trigger='cron',
        trigger_kwargs={'minute': 15},
    ),
    ScheduledJobSpec(
        id='enforce_daily_limits',
        name='Enforce daily attendance limits',
        func=enforce_daily_limits_job,
        trigger='cron',
        trigger_kwargs={'minute': 12},
    ),
    ScheduledJobSpec(
        id='store_item_expiry',
        name='Expire Store items past their expiry',
        func=run_store_item_expiry_job,
        trigger='cron',
        trigger_kwargs={'minute': 3},
    ),
    ScheduledJobSpec(
        id='database_maintenance',
        name='Nightly database maintenance',
        func=database_maintenance_job,
        trigger='cron',
        trigger_kwargs={'hour': 2, 'minute': 0},
    ),
    ScheduledJobSpec(
        id='audit_invariant_check',
        name='Nightly audit chain integrity verification',
        func=run_audit_invariant_check_job,
        trigger='cron',
        trigger_kwargs={'hour': 3, 'minute': 0},
    ),
    # Hourly so cycle boundaries and rent-boundary PERK expiry are materialized
    # promptly across timezones, even when no student visits the rent page.
    # Idempotent per class.
    ScheduledJobSpec(
        id='rent_reconciliation',
        name='Rent lifecycle reconciliation',
        func=run_rent_reconciliation_job,
        trigger='cron',
        trigger_kwargs={'minute': 18},
    ),
    # Fires the canonical completion FEAT only for classes whose derived
    # next payroll date is due; idempotent per scheduled occurrence, so an
    # hourly cadence never double-runs a cycle.
    ScheduledJobSpec(
        id='automatic_payroll',
        name='Automatic payroll (due classes)',
        func=run_automatic_payroll_job,
        trigger='cron',
        trigger_kwargs={'minute': 24},
    ),
    # Hourly, so each coverage period's premium is assessed (and autopaid) at
    # its bill-preview point and a CANCEL_AFTER_X_DAYS deadline is applied
    # promptly across timezones. Idempotent per entitlement and period.
    ScheduledJobSpec(
        id='insurance_renewal',
        name='Insurance coverage renewal',
        func=run_insurance_renewal_job,
        trigger='cron',
        trigger_kwargs={'minute': 30},
    ),
    # Reads the bill-cycle table for terminal insurance lineages whose coverage
    # boundary has passed and writes EXPIRED via FEAT-STOR-002. Idempotent per
    # entitlement/boundary, so a daily cadence never double-expires.
    ScheduledJobSpec(
        id='insurance_expiry',
        name='Insurance boundary expiry',
        func=run_insurance_expiry_job,
        trigger='cron',
        trigger_kwargs={'hour': 4, 'minute': 0},
    ),
    # Hourly, because a goal deadline is a wall-clock instant the teacher chose
    # rather than a daily boundary, and students can see the deadline pass.
    # Skips goals already met and lineages already terminated.
    ScheduledJobSpec(
        id='collective_goal_expiry',
        name='Collective goal expiry and refund',
        func=run_collective_goal_expiry_job,
        trigger='cron',
        trigger_kwargs={'minute': 36},
    ),
    ScheduledJobSpec(
        id='ledger_settlement',
        name='Ledger settlement sweep',
        func=run_ledger_settlement_job,
        trigger='cron',
        trigger_kwargs={'minute': 42},
    ),
    ScheduledJobSpec(
        id='savings_interest_payout',
        name='Savings interest payout',
        func=run_savings_interest_job,
        trigger='cron',
        trigger_kwargs={'minute': 48},
    ),
)


def init_scheduled_tasks(app):
    """
    Initialize and start scheduled tasks.

    Args:
        app: Flask application instance
    """
    from app.extensions import scheduler
    from app.scheduler_ownership import SchedulerOwnershipError, owns_scheduler

    logger = logging.getLogger(__name__)

    # Only the process holding the scheduler lock may run the jobs; see
    # app/scheduler_ownership.py. Refusing here means a stray direct call
    # cannot start a second scheduler either.
    if not owns_scheduler():
        raise SchedulerOwnershipError(
            "init_scheduled_tasks called without the scheduler lock. "
            "Start the scheduler with start_scheduler_when_owner(app)."
        )

    if scheduler.running:
        logger.info("Scheduler already running")
        return

    def in_app_context(job_func):
        def run():
            from app.extensions import db
            with app.app_context():
                # Jobs discover work across classes in system scope, then do each
                # class's work inside that class (rls.class_context), so every write
                # carries its class (app/rls.py, RLS plan section 3.6).
                with rls.system_scope(db.session, rls.SystemOperation.SCHEDULED_JOB):
                    job_func()
        run.__name__ = job_func.__name__
        return run

    for spec in SCHEDULED_JOB_SPECS:
        scheduler.add_job(
            func=in_app_context(spec.func),
            trigger=spec.trigger,
            id=spec.id,
            name=spec.name,
            replace_existing=True,
            max_instances=SCHEDULED_JOB_MAX_INSTANCES,
            **spec.trigger_kwargs,
        )

    # Runs through the same executor as business jobs, but reads no domain data.
    from app.scheduler_health import PROBE_JOB_ID, record_execution
    scheduler.add_job(
        in_app_context(record_execution), "interval", seconds=30,
        id=PROBE_JOB_ID, replace_existing=True, max_instances=1,
        coalesce=True, misfire_grace_time=30,
    )
    scheduler.start()
    logger.info(
        "Scheduled tasks initialized: %s",
        ", ".join(spec.id for spec in SCHEDULED_JOB_SPECS),
    )
