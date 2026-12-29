"""
Student routes for Classroom Token Hub.

Contains all student-facing functionality including account setup, dashboard,
financial transactions, shopping, insurance, and rent payment.
"""

import json
import random
import secrets
import re
import uuid
from collections import defaultdict
from calendar import monthrange
from datetime import datetime
from decimal import Decimal, InvalidOperation
from urllib.parse import urlparse
from types import SimpleNamespace

from flask import Blueprint, redirect, url_for, flash, request, session, jsonify, current_app, has_app_context, abort, g
from sqlalchemy import or_, func, select, and_
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
from app.hash_utils import hash_password, verify_password
import pytz

from app.extensions import db, limiter, student_login_identity_limit_key, student_seat_limit_key
from app.services import student_setup
from app.models import (
    Transaction, AttendanceSession, StoreItemVisibility,
    # StoreItemBlock removed — store_item_blocks unauthorized; use store_item_visibility (DOM-STORE-001)
    RentSettings,
    ClassFeature, Issue, Seat, User, UserRole, PendingAction,
    ClassEconomy, IdentityProfile, PayrollEvent, StoreProduct, _quantize_currency
)
from app.auth import (
    admin_required,
    end_signed_in_session,
    establish_student_session,
    get_current_class_id,
    get_current_seat,
    get_current_user,
    find_canonical_user_by_auth_username,
    login_required,
    is_student_account_active,
    SESSION_TIMEOUT_MINUTES,
)
from app.services.context_resolver import ContextResolutionError, resolve_canonical_context
from app.forms import (
    StudentClaimAccountForm, StudentCreateUsernameForm, StudentPinPassphraseForm,
    StudentVerifySavedUsernameForm, StudentLoginForm, StudentCompleteProfileForm, InsuranceClaimForm
)

# Import utility functions
from app.utils.helpers import is_safe_url, loggable_token, render_template_with_fallback as render_template
from app.utils.constants import THEME_PROMPTS
from app.utils.turnstile import verify_turnstile_token
from app.utils.ip_handler import get_real_ip
from app.utils.help_content import HELP_ARTICLES
from app.utils.economy_policy import (
    get_class_feature_settings,
    get_class_feature_settings_for_class,
    resolve_feature_class,
    resolve_feature_class_for_class,
)
from app.access import (
    AccessScopeDenied,
    resolve_scope,
    resolve_student_class_switch_scope,
)
from app.services.attendance_service import get_class_attendance_status
from app.services.class_configuration_query_service import (
    get_class_economy,
    get_class_economy_by_join_code,
    get_current_economic_engine,
)
from app.services.entitlement_read_service import (
    get_entitlement_history,
    get_active_entitlements,
    get_entitlement_status,
    derive_display_status,
    ended_entitlement_ids,
    entitlement_expires_at,
)
from app.services import insurance_definition_service as insurance_defs
from app.services import insurance_coverage_service as insurance_coverage
from app.services.entitlement_read_service import (
    has_active_insurance_coverage,
    has_active_coverage_in_group,
)
from app.feats.purchase_insurance_feat import execute_purchase_insurance
from app.feats.cancel_insurance_feat import execute_cancel_insurance
from app.services.ledger_balance_query_service import (
    get_available_balances,
    get_posted_balance,
)
from app.services.ledger_interest_service import forecast_savings, resolve_savings_policy
from app.services import access_policy_service, store_service
from app.services.entitlement_service import (
    get_hall_pass_balance,
)
from app.services.entitlement_read_service import get_active_entitlements
from app.services.store import collective_goals
from app.services.store.builders import (
    build_store_item_card_view,
    build_entitlement_card_view,
    build_collective_progress_view,
    build_claim_date_max,
    build_coverage_card_dates_display,
    build_insurance_claim_rows,
    build_policy_enrollment_dates_display,
)
from app.services.identity.builders import build_recovery_code_expiry_display
from app.services.ledger.builders import build_transaction_timestamp_displays
from app.services.payroll.builders import build_student_payroll_time_displays
from app.services.support.builders import build_announcement_expiry_displays, build_issue_submitted_displays
from app.services.recovery_service import (
    get_pending_recovery_code_for_seat,
    get_recovery_code_for_seat,
)
from app.services.classroom_setup import create_student_user_for_seat
from app.feats.base import requires_feat_context, FEATContext
from app.feats.rent_payment_feat import execute_rent_payment, execute_rent_bill_payment
from app.feats.transfer_feat import InsufficientFunds, execute_account_transfer
from app.feats.store_purchase_feat import execute_store_purchase
from app.feats.insurance_claim_feat import (
    coverage_effective_start_utc,
    submit_insurance_claim,
    waiting_period_days,
)
from app.services.payroll.settings import current_pay_rate_per_second
from app.utils.join_code import get_display_join_code
from app.utils.canonical_temporal_resolver import (
    CLASS_LEVEL_EVALUATION,
    SYSTEM_LEVEL_EVALUATION,
    canonical_temporal_resolver,
)
from app.utils.seat_scope import transaction_scope_filter, seat_scoped_filter
# TODO (Phase 4): insurance_eligibility deleted; use canonical tools + FEAT-STOR-003
# from app.utils.insurance_eligibility import (
#     compute_waiting_end_class_for_enrollment,
#     evaluate_claim_transaction_eligibility,
#     collect_reimbursed_source_tx_ids,
#     resolve_claim_type,
# )
# TODO (Phase 4): insurance_billing deleted; move to Obligations domain
# from app.utils.insurance_billing import get_insurance_billing_snapshot


def _get_identity_bound_seat_options(user_id: int):
    """Return class options for the canonical student's claimed seats."""
    seat_rows = (
        db.session.query(Seat, ClassEconomy)
        .join(ClassEconomy, ClassEconomy.class_id == Seat.class_id)
        .filter(
            Seat.user_id == user_id,
            Seat.user_id.isnot(None),
            Seat.claimed_at.isnot(None),
            Seat.class_id.isnot(None),
        )
        .order_by(ClassEconomy.display_name.asc(), ClassEconomy.class_id.asc(), Seat.id.asc())
        .all()
    )
    return [
        {
            "seat_id": seat.id,
            "class_id": seat.class_id,
            "join_code": get_display_join_code(class_row.class_id),
            "class_identifier": class_row.display_name or get_display_join_code(class_row.class_id),
            "class_name": class_row.display_name,
        }
        for seat, class_row in seat_rows
    ]


def _reset_student_login_session():
    """Remove transient student login state before redirecting away from auth."""
    session.pop("user_id", None)
    session.pop("current_join_code", None)
    session.pop("login_time", None)
    session.pop("last_activity", None)


def _student_login_failure_message() -> str:
    return "We are having trouble with your account, please try again or ask your teacher for help"


def _student_login_hard_fail(*, student_id: int, reason: str, is_json: bool, status_code: int = 500):
    current_app.logger.error(
        "TLCP-INVARIANT-VIOLATION: %s",
        reason,
        extra={
            "actor_type": "student",
            "actor_public_id": "-",
            "class_public_id": "-",
            "error_class": "InvariantViolation",
            "correlation_version": "v1",
        },
    )
    _reset_student_login_session()
    if is_json:
        return jsonify(status="error", message=_student_login_failure_message()), status_code
    flash(_student_login_failure_message(), "error")
    return redirect(url_for("student.login", next=request.args.get("next")))


def _list_insurance_claims(*, class_id: str, target_seat_id: int, entitlement_id: str | None = None):
    """The seat's insurance claims in this class, newest first, for display.

    Reads ``insurance_claims`` — where FEAT-STOR-003 records every claim and its
    decision. This previously read a legacy pending-action queue that nothing
    writes any more, so students never saw a claim, its status, or its payout.
    """
    from app.models import InsuranceClaim

    query = InsuranceClaim.query.filter(
        InsuranceClaim.class_id == class_id,
        InsuranceClaim.target_seat_id == target_seat_id,
    )
    if entitlement_id is not None:
        query = query.filter(InsuranceClaim.entitlement_id == entitlement_id)

    titles: dict = {}

    def policy_title(ent_id):
        if ent_id not in titles:
            grant = insurance_coverage.get_insurance_grant(class_id, ent_id)
            policy_uuid = ((grant.payload or {}) if grant is not None else {}).get("policy_uuid")
            definition = (
                insurance_defs.get_insurance_definition(policy_uuid, class_id=class_id)
                if policy_uuid else None
            )
            titles[ent_id] = (definition.title if definition is not None else None) or "Insurance"
        return titles[ent_id]

    def incident_at(claim, basis):
        """When the loss happened: the first claimed day (class-local start) or
        the source transaction's time. None falls back to the filing time."""
        from datetime import date

        from app.models import Transaction
        from app.utils.canonical_temporal_resolver import (
            CLASS_LEVEL_EVALUATION,
            canonical_temporal_resolver,
        )

        dates = [
            (d.get("date") if isinstance(d, dict) else d)
            for d in (basis.get("claimed_dates") or [])
        ]
        dates = [d for d in dates if d]  # as the student listed them
        if dates:
            try:
                day = date.fromisoformat(str(dates[0])[:10])
            except ValueError:
                return None
            return canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=SimpleNamespace(class_id=class_id),
                primitive="evaluation_day_boundaries",
                evaluation_date=day,
            ).boundary_start_utc
        txn_id = basis.get("transaction_id")
        if txn_id:
            txn = Transaction.query.filter_by(id=int(txn_id), class_id=class_id).first()
            return txn.timestamp if txn is not None else None
        return None

    rows = []
    for claim in query.order_by(InsuranceClaim.submitted_at.desc()).all():
        basis = claim.claim_basis or {}
        status = {"SUBMITTED": "pending", "APPROVED": "approved", "REJECTED": "rejected"}.get(
            claim.status, (claim.status or "").lower()
        )
        rows.append(SimpleNamespace(
            id=claim.claim_id,
            claim_id=claim.claim_id,
            policy=SimpleNamespace(title=policy_title(claim.entitlement_id)),
            status=status,
            approved_amount=claim.result_amount if status == "approved" else None,
            claim_amount=basis.get("amount"),
            rejection_reason=claim.decision_note if status == "rejected" else None,
            description=basis.get("description") or basis.get("additional_information") or "",
            teacher_notes=claim.decision_note if status == "approved" else None,
            incident_at=incident_at(claim, basis),
            submitted_at=claim.submitted_at,
        ))
    return rows


def _list_available_insurance_entitlements(*, target_seat_id: int, class_id: str, policy_uuid: str | None = None):
    """Return the seat's active INSURANCE entitlements, optionally for one policy.

    An INSURANCE grant carries its governing policy in ``payload["policy_uuid"]``,
    not in ``EntitlementEvent.product_id`` — that column holds a *store product
    lineage* uuid, per its own column comment, and insurance is not sold through
    the store catalog. Passing a policy uuid as ``product_id`` therefore matched
    no rows at all, so this helper reported every holder of valid coverage as
    uncovered. Every other insurance read in this module already resolves through
    the payload (``_active_insurance_entitlement_id``, ``insurance_marketplace``,
    and ``insurance_claim_feat._resolve_claim_policy``); this one now does too.
    """
    grants = get_active_entitlements(
        seat_id=target_seat_id,
        class_id=class_id,
        entitlement_type="INSURANCE",
    )
    if policy_uuid is None:
        return grants
    return [
        grant for grant in grants
        if (grant.payload or {}).get("policy_uuid") == policy_uuid
    ]
from app.utils.display_name_session import (
    get_teacher_display_name_cache,
    upsert_teacher_display_name_cache,
    clear_teacher_display_name_cache,
)
from app.services.tlcp import class_log_ref, has_recent_error_for_actor
from app.services.context_resolver import (
    resolve_canonical_context,
    ContextResolutionError,
    ContextNotEstablished,
    ContextForbidden,
    ContextMismatch,
)

# Create blueprint
student_bp = Blueprint('student', __name__, url_prefix='/student')

@student_bp.errorhandler(ContextForbidden)
@student_bp.errorhandler(ContextMismatch)
def handle_context_forbidden(e):
    current_app.logger.warning(f"Class context resolution failed (403/404 mapping): {e}")
    # Following security disclosure requirements, we hide forbidden/mismatched contexts
    abort(404)

@student_bp.errorhandler(ContextNotEstablished)
def handle_context_not_established(e):
    current_app.logger.info(f"Class context not established: {e}")
    flash("Please select a class to continue.", "info")
    return redirect(url_for('student.select_class_context'))

STUDENT_FEATURE_ENDPOINTS = {
    'student.payroll': 'payroll',
    'student.transfer': 'banking',
    'student.student_insurance': 'insurance',
    'student.purchase_insurance': 'insurance',
    'student.cancel_insurance': 'insurance',
    'student.file_claim': 'insurance',
    'student.pay_insurance_premium': 'insurance',
    'student.view_policy': 'insurance',
    'student.shop': 'store',
    'student.rent': 'rent',
    'student.rent_pay': 'rent',
}


@student_bp.before_request
def enforce_student_feature_gates():
    """Hide disabled student features by returning hard 404 for mapped routes."""
    endpoint = request.endpoint or ""
    feature_name = STUDENT_FEATURE_ENDPOINTS.get(endpoint)
    if not feature_name:
        return None

    # Let auth/session guards run first when no canonical student context exists.
    context = resolve_canonical_context()
    if not context or getattr(context, "actor_role", None) != "student":
        return None

    # Some tests/flows hydrate seat context lazily during route execution.
    # Only enforce here when class context is already resolvable.
    if not context:
        return None

    if not is_feature_enabled(feature_name, context):
        # Disabling a feature stops new obligations; it never makes existing
        # ones unreachable (DOM-OBL-001 §IX.16), so the pages that view and pay
        # them stay open while any survives.
        if feature_name == 'rent' and _has_surviving_rent_state(context):
            return None
        if endpoint in _SURVIVING_PREMIUM_ENDPOINTS and _has_surviving_premium_state(context):
            return None
        abort(404)
    return None

# Tolerance used to match rent rows with their Transaction rows.
# This guards against small timestamp drift without weakening ownership checks.
RENT_PAYMENT_MATCH_TOLERANCE_SECONDS = 300


# -------------------- DATETIME HELPERS --------------------




# -------------------- PERIOD SELECTION HELPERS --------------------

def _find_linked_user_for_student(student: Seat | None) -> User | None:
    if not student or not student.identity_profile or not student.identity_profile.seat_id:
        return None
    return (
        User.query
        .join(Seat, Seat.user_id == User.id)
        .filter(
            Seat.id == student.identity_profile.seat_id,
            Seat.user_id.isnot(None),
        )
        .order_by(Seat.id.asc())
        .first()
    )


def _get_canonical_student_from_context(context) -> Seat | None:
    """Return the seat the request's canonical context names."""
    if not context or not getattr(context, "seat_id", None):
        return None
    return db.session.get(Seat, context.seat_id)


def _get_total_earnings_for_seat(seat_id: int | None, *, class_id: str) -> Decimal:
    if not class_id:
        raise ValueError("class_id is required to total a seat's earnings.")
    if not seat_id:
        return Decimal('0.00')
    query = Transaction.query.filter(
        Transaction.seat_id == seat_id,
        Transaction.class_id == class_id,
        Transaction.amount > 0,
        ~Transaction.description.startswith("Transfer"),
    )
    total = query.with_entities(func.sum(Transaction.amount)).scalar()
    return _quantize_currency(total) if total else Decimal('0.00')






def _get_credential_setup_state():
    """Resolve either an unclaimed seat or a recovery principal, never both."""
    user_ref = session.get('onboarding_user_ref')
    seat_ref = session.get('onboarding_seat_ref')
    if user_ref is not None:
        if seat_ref is not None:
            return None, None
        from app.utils.user_ids import parse_user_id
        user_ref = parse_user_id(user_ref)
        if user_ref is None:
            return None, None
        user = db.session.get(User, user_ref, populate_existing=True)
        from app.feats.identity_feat import recovery_setup_is_valid
        if not recovery_setup_is_valid(user, session.get('recovery_setup_authorization')):
            return None, None
        return None, user
    seat = db.session.get(Seat, seat_ref) if seat_ref is not None else None
    if (not seat or seat.user_id is not None or seat.claimed_at is not None
            or session.get('onboarding_claim_generation') != seat.claim_generation):
        return None, None
    return seat, None


@student_bp.app_errorhandler(student_setup.SetupUnavailable)
def _setup_storage_unavailable(error):
    if request.accept_mimetypes.best == 'application/json':
        return jsonify(verified=False, message="Setup is temporarily unavailable. Please try again."), 503
    return render_template('error_503.html'), 503


@student_bp.app_errorhandler(student_setup.SetupExpired)
def _setup_state_expired(error):
    destination = 'recovery.account_lookup' if session.get('onboarding_user_ref') else 'student.claim_account'
    if request.accept_mimetypes.best == 'application/json':
        return jsonify(verified=False, redirect=url_for(destination)), 409
    flash("Your setup session expired. Please start again.", "setup")
    return redirect(url_for(destination))


@student_bp.after_request
def _private_setup_response(response):
    if request.endpoint in {'student.create_username', 'student.verify_saved_username', 'student.setup_pin_passphrase'}:
        response.headers['Cache-Control'] = 'no-store'
        # HTTPS CSRF checks require a same-origin Referer; disclose nothing cross-origin.
        response.headers['Referrer-Policy'] = 'same-origin'
    return response


USERNAME_RETENTION_MISMATCH_MESSAGE = (
    "That doesn't match your username. Check the copy you saved and try again."
)


def _clear_username_retention_state():
    student_setup.discard(session.pop('student_setup_token', None))
    # Old staging state is discarded, never used as a compatibility path.
    for key in ('generated_username', 'username_generation_id', 'username_retention_proof',
                'username_retention_attempts', 'username_collision'):
        session.pop(key, None)


def _setup_record(seat, user):
    _, binding = student_setup.scope(seat, user, recovery_authorization=session.get('recovery_setup_authorization'))
    token = session.get('student_setup_token')
    return token, binding, student_setup.read(token, binding)


def _end_setup_staging_transaction():
    """Release the staging locks. The transaction wrote nothing, so roll it back."""
    db.session.rollback()


def _begin_username_setup(seat, user):
    # The staging locks need only cover the Redis write: once the record exists,
    # every destruction path erases it with forget_owner under these same locks.
    # Held to request teardown they deadlocked the after_request trace writer
    # (OPS-DB-001), so the transaction ends here on every path, raises included.
    try:
        _stage_username_setup(seat, user)
    finally:
        _end_setup_staging_transaction()


def _stage_username_setup(seat, user):
    # Serialize staging creation with identity destruction/revocation. A deleted
    # parent must not acquire a new volatile record after its cleanup ran.
    if user is not None:
        user = User.query.filter_by(id=user.id).populate_existing().with_for_update().one_or_none()
        from app.feats.identity_feat import recovery_setup_is_valid
        if not recovery_setup_is_valid(user, session.get('recovery_setup_authorization')):
            raise student_setup.SetupExpired('Setup expired.')
    else:
        from app.services.identity_service import lock_claim_target
        seat = lock_claim_target(
            seat.id, session.get("onboarding_claim_generation"), class_id=seat.class_id,
        ) if seat else None
        if seat is None:
            raise student_setup.SetupExpired('Setup expired.')
    owner, binding = student_setup.scope(seat, user, recovery_authorization=session.get('recovery_setup_authorization'))
    ttl = student_setup.TTL_SECONDS
    if user is not None:
        now_utc = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        expires_at = user.recovery_setup_expires_at
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=expires_at, reference=now_utc,
        ).is_later:
            ttl = min(ttl, canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="time_until",
                reference_time_utc=now_utc, target=expires_at,
            ).remaining_seconds)
        else:
            ttl = 0
    if ttl <= 0:
        raise student_setup.SetupExpired('Setup expired.')
    session['student_setup_token'] = student_setup.begin(owner, binding, ttl)


def _credential_setup_expired_redirect(user):
    """Send a student whose setup state is missing or stale back to its start."""
    if session.get('onboarding_user_ref') is not None and not user:
        session.pop('onboarding_user_ref', None)
        session.pop('recovery_setup_authorization', None)
        flash("Recovery session expired or invalid. Ask your teacher for a new code.", "setup")
        return redirect(url_for('recovery.account_lookup'))
    flash("Please complete previous steps.", "setup")
    return redirect(url_for('student.claim_account'))


def _prime_seat_teacher_display_name_cache(student_user_id: int) -> None:
    """Cache teacher display names in session for this seat-scoped session."""
    from app.models import Seat, ClassEconomy

    seats = Seat.query.filter(
        Seat.user_id == student_user_id,
        Seat.claimed_at.isnot(None),
    ).all()
    class_ids = sorted({seat.class_id for seat in seats if seat.class_id})
    seat_owner_ids = []
    if class_ids:
        classes = ClassEconomy.query.filter(ClassEconomy.class_id.in_(class_ids)).all()
        seat_owner_ids = sorted({c.teacher_user_id for c in classes if c.teacher_user_id})
    if not seat_owner_ids:
        clear_teacher_display_name_cache()
        return

    cache_updates = {str(seat_owner_id): "Teacher" for seat_owner_id in seat_owner_ids}
    upsert_teacher_display_name_cache(cache_updates)


def get_rent_settings_for_context(context):
    """Return rent settings scoped strictly to the current class_id."""
    if not context:
        return None

    if isinstance(context, dict):
        class_id = context.get('class_id')
        policy_uuid = context.get('policy_uuid') or context.get('rent_policy_uuid')
    else:
        class_id = getattr(context, 'class_id', None)
        policy_uuid = getattr(context, 'policy_uuid', None) or getattr(context, 'rent_policy_uuid', None)

    if policy_uuid:
        scoped_policy = RentSettings.query.filter_by(policy_uuid=policy_uuid).first()
        if scoped_policy:
            return scoped_policy
    if not class_id:
        return None
    # bill_cycles carries every obligation family, discriminated by internal_ref.
    # Selecting the class's newest cycle row picks up insurance cycles too, and
    # their policy_uuid names an InsurancePolicy that no rent lookup can resolve.
    # The governing policy is the one frozen on the period in effect now; the
    # latest cycle may be an already-billed future period (DOM-OBL-001 §V.7:
    # the latest cycle is not necessarily current). Before the first period
    # begins, the latest billed cycle is the one whose terms students face.
    from app.services.obligations_service import (
        get_current_bill_cycle,
        get_latest_bill_cycle,
    )
    current_cycle = get_current_bill_cycle(class_id, f"rent:{class_id}") or get_latest_bill_cycle(
        f"rent:{class_id}"
    )
    if not current_cycle or not current_cycle.policy_uuid:
        # Fallback: no BillCycle yet. `rent_settings` is append-only, so this
        # resolves the class's newest IN_USE policy, not an arbitrary row.
        from app.services.class_configuration_query_service import get_rent_settings
        return get_rent_settings(class_id)
    return RentSettings.query.filter_by(policy_uuid=current_cycle.policy_uuid).first()


def _support_actor_public_id(class_context):
    if not class_context:
        return None
    if isinstance(class_context, dict):
        seat_id = class_context.get('seat_id')
    else:
        seat_id = getattr(class_context, 'seat_id', None)
    seat = db.session.get(Seat, seat_id) if seat_id else None
    return seat.public_id if seat else None


def get_feature_settings_for_student(context):
    """
    Get feature settings for the currently logged-in student.

    Returns the class-scoped feature settings for the student's current teacher/period context.

    Args:
        context: the request's canonical context, or None

    Returns:
        dict: Feature settings dictionary with enabled/disabled flags
    """
    if not context:
        return ClassFeature.defaults_dict()

    class_id = context.class_id
    if not class_id:
        return ClassFeature.defaults_dict()

    scoped_features = get_class_feature_settings_for_class(class_id)
    if scoped_features:
        features = dict(scoped_features["features"])
        # A Rent link is reachable only when the class has both the feature flag
        # and the required rent configuration. Keep navigation truthful when a
        # teacher has enabled the flag but has not configured rent yet.
        features["rent_enabled"] = bool(
            (features.get("rent_enabled") and get_rent_settings_for_context(context))
            or _has_surviving_rent_state(context)
        )
        # An owed premium keeps Insurance reachable after it is disabled (§IX.16).
        features["insurance_enabled"] = bool(
            features.get("insurance_enabled") or _has_surviving_premium_state(context)
        )
        return features

    # Return system defaults
    features = ClassFeature.defaults_dict()
    features["rent_enabled"] = bool(features.get("rent_enabled") and get_rent_settings_for_context(context))
    return features


_SURVIVING_PREMIUM_ENDPOINTS = {
    'student.student_insurance', 'student.view_policy', 'student.pay_insurance_premium',
}


def _has_surviving_premium_state(context) -> bool:
    """Whether the seat still has an insurance premium to view or pay (§IX.16)."""
    class_id = getattr(context, "class_id", None) if context else None
    seat_id = getattr(context, "seat_id", None) if context else None
    if not class_id or not seat_id:
        return False
    from app.services.obligations_service import seat_has_surviving_obligations

    return seat_has_surviving_obligations(class_id, seat_id, ("INSURANCE_PREMIUM",))


def _has_surviving_rent_state(context) -> bool:
    """Whether the seat still has rent to view or pay (DOM-OBL-001 §IX.16).

    Disabling rent stops new rent; it never makes existing rent unreachable.
    """
    class_id = getattr(context, "class_id", None) if context else None
    seat_id = getattr(context, "seat_id", None) if context else None
    if not class_id or not seat_id:
        return False
    from app.services.obligations_service import seat_has_surviving_obligations

    return seat_has_surviving_obligations(class_id, seat_id, ("RENT", "LATE_FEE"))


def is_feature_enabled(feature_name, context):
    """
    Check if a specific feature is enabled for the current student context.

    Args:
        feature_name: The feature to check (e.g., 'store', 'insurance', 'rent')
        context: the request's canonical context, or None

    Returns:
        bool: True if feature is enabled, False otherwise
    """
    if not context:
        return False

    class_id = context.class_id
    if not class_id:
        return False

    scoped_feature = resolve_feature_class_for_class(class_id, feature_name)
    return bool(scoped_feature["enabled"]) if scoped_feature else False


def calculate_scoped_balances(seat_id: int | None, class_id: str | None) -> tuple[Decimal, Decimal]:
    """Return seat-scoped balances from the ledger service."""
    if not seat_id or not class_id:
        return Decimal('0.00'), Decimal('0.00')
    return get_available_balances(seat_id, class_id)



# -------------------- STUDENT ONBOARDING --------------------

@student_bp.route('/claim-account', methods=['GET', 'POST'])
@limiter.limit("10 per minute", methods=["POST"])
def claim_account():
    """
    PAGE 1: Claim Account - Verify identity using join code to begin setup.

    Canonical claim flow:
    1. Student enters join code (resolves to class_id)
    2. Student enters full first + last name
    3. If multiple seats match, student enters optional dedupe code
    4. System finds the matching unclaimed Seat (via claim_first_name_hash / claim_last_name_hash)
    5. Stores seat_id in session; no DB writes until setup_pin_passphrase completes
    """
    from app.utils.join_code import format_join_code
    from app.feats.identity_feat import resolve_seat_claim

    form = StudentClaimAccountForm()

    if form.validate_on_submit():
        # Ingress gate: join_code + name is guessable/enumerable, unauthenticated.
        # The route-level @limiter.limit above budgets attempts per IP (audit S6:
        # FEAT-IDEN-001's distinguishing failure responses -- invalid credentials
        # vs. already-claimed -- are intentional claim-flow UX, per operator
        # ruling 2026-10-12, so the mitigation is rate limiting this endpoint
        # rather than collapsing those responses).
        turnstile_token = request.form.get('cf-turnstile-response')
        if not verify_turnstile_token(turnstile_token, get_real_ip()):
            flash("Security verification failed. Please complete the check and try again.", "claim")
            return redirect(url_for('student.claim_account'))

        display_join_code = format_join_code(form.join_code.data)
        first_name = (form.first_name.data or "").strip()
        last_name = form.last_name.data.strip()
        dedupe_code = (form.dedupe_code.data or "").strip().upper()

        # FEAT-IDEN-001 verification phase: resolve credentials to unclaimed seat.
        result = resolve_seat_claim(
            join_code=display_join_code,
            first_name=first_name,
            last_name=last_name,
            dedupe_code=dedupe_code,
        )

        if not result.success:
            flash(result.error_message, "claim")
            return redirect(url_for('student.claim_account'))

        # Store seat reference in session — no DB writes until setup_pin_passphrase completes.
        # User creation and seat binding happen atomically at the end of the setup flow
        # (DOM-IDEN-002 §VIII, seat.user_id stays NULL until claim is fully complete).
        _clear_username_retention_state()
        session['onboarding_seat_ref'] = result.seat_id
        session['onboarding_claim_generation'] = result.claim_generation
        session.pop('onboarding_user_ref', None)
        session.pop('recovery_setup_authorization', None)
        seat = db.session.get(Seat, result.seat_id)
        if seat.claim_generation != result.claim_generation or seat.user_id is not None:
            raise student_setup.SetupExpired('Setup expired.')
        _begin_username_setup(seat, None)
        session.pop('theme_prompt', None)
        session.pop('theme_slug', None)

        return redirect(url_for('student.create_username'))

    return render_template(
        'student_account_claim.html',
        form=form,
        turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
    )


@student_bp.route('/create-username', methods=['GET', 'POST'])
def create_username():
    """PAGE 2: Create Username - Generate themed username."""
    # Require initial-claim or recovery authorization.
    seat, user = _get_credential_setup_state()
    if not seat and not user:
        if session.get('onboarding_user_ref') is not None:
            session.pop('onboarding_user_ref', None)
            session.pop('recovery_setup_authorization', None)
            flash("Recovery session expired or invalid. Ask your teacher for a new code.", "setup")
            return redirect(url_for('recovery.account_lookup'))
        flash("Please claim your account first.", "setup")
        return redirect(url_for('student.claim_account'))
    # A refresh, Back, or resubmitted word is not a new setup session. Only
    # the existing collision path permits replacing a generated username here.
    token, binding, record = _setup_record(seat, user)
    if record['username'] and not record['collision']:
        return redirect(url_for('student.setup_pin_passphrase'))
    # Assign a random theme prompt if not yet in session
    if 'theme_prompt' not in session:
        selected_theme = random.choice(THEME_PROMPTS)
        session['theme_slug'] = selected_theme['slug']
        session['theme_prompt'] = selected_theme['prompt']
    form = StudentCreateUsernameForm()
    if form.validate_on_submit():
        from app.utils.username_generation import build_username, validate_chosen_word
        chosen_word = form.write_in_word.data.strip().lower()
        if not validate_chosen_word(chosen_word):
            flash("Please enter a valid word (3-12 letters, no numbers or spaces).", "setup")
            return redirect(url_for('student.create_username'))
        student_setup.generate(token, binding, lambda: build_username(
            chosen_word, (seat.roster_fingerprint or '') if seat else ''))
        session.pop('theme_prompt', None)
        session.pop('theme_slug', None)
        return redirect(url_for('student.setup_pin_passphrase'))
    return render_template('student_create_username.html', theme_prompt=session['theme_prompt'], form=form)


@student_bp.route('/verify-username', methods=['GET', 'POST'])
def verify_saved_username():
    """Username retention check: the student types back the username they saved.

    The setup page runs this in a modal over the username; the GET page is the
    same check for browsers that cannot run the modal. Either way the server
    decides, and setup cannot finish until it has.
    """
    seat, user = _get_credential_setup_state()
    wants_json = request.accept_mimetypes.best == 'application/json'
    if not seat and not user:
        if wants_json:
            return jsonify(verified=False, redirect=url_for('student.claim_account')), 409
        return _credential_setup_expired_redirect(user)

    token, binding, record = _setup_record(seat, user)
    if not record['username'] or record['completing']:
        raise student_setup.SetupExpired('Setup expired.')
    page_token = request.form.get('retention_page_token') if request.method == 'POST' else secrets.token_urlsafe(32)

    form = StudentVerifySavedUsernameForm()
    if request.method == 'GET':
        return render_template('student_verify_username.html', verify_form=form, error_message=None, retention_page_token=page_token)

    if not form.validate_on_submit():
        if 'csrf_token' in form.errors:
            message = "This page expired. Reload it and try again."
            status = 400
        else:
            # An invalid/empty answer also revokes any earlier proof for this page.
            student_setup.verify(token, binding, page_token, '')
            message = "Type the username you saved."
            status = 200
        if wants_json:
            return jsonify(verified=False, message=message), status
        return render_template('student_verify_username.html', verify_form=form, error_message=message, retention_page_token=page_token), status

    matched, attempts = student_setup.verify(token, binding, page_token, form.saved_username.data)
    # Counts only. Neither the generated nor the typed username is logged.
    current_app.logger.info(
        "username_retention_check outcome=%s attempt=%d flow=%s paste_accommodation=%s",
        "verified" if matched else "mismatch", attempts,
        "recovery" if user else "claim", request.form.get('paste_accommodation') == '1',
    )
    if not matched:
        form.saved_username.data = ""
        if wants_json:
            return jsonify(verified=False, message=USERNAME_RETENTION_MISMATCH_MESSAGE)
        return render_template(
            'student_verify_username.html', verify_form=form,
            error_message=USERNAME_RETENTION_MISMATCH_MESSAGE, retention_page_token=page_token,
        )

    if wants_json:
        return jsonify(verified=True)
    return render_template(
        'student_pin_setup.html', username=None, username_verified=True,
        form=StudentPinPassphraseForm(), verify_form=form, retention_page_token=page_token,
    )


@student_bp.route('/setup-pin-passphrase', methods=['GET', 'POST'])
def setup_pin_passphrase():
    """PAGE 3: Setup PIN & Passphrase - Secure the account."""
    # Require setup authorization and a generated username
    seat, user = _get_credential_setup_state()
    if not seat and not user:
        return _credential_setup_expired_redirect(user)
    from app.feats.identity_feat import activate_student_credentials

    token, binding, record = _setup_record(seat, user)
    username = student_setup.username(record)
    if not username:
        raise student_setup.SetupExpired('Setup expired.')
    page_token = request.form.get('retention_page_token') if request.method == 'POST' else secrets.token_urlsafe(32)
    username_verified = request.method == 'POST' and record['verified_page'] == page_token and bool(page_token)
    if request.method == 'POST' and not username_verified:
        # Fail closed: a request that skipped the retention check sets nothing.
        flash("Confirm your saved username before setting your PIN and passphrase.", "setup")
        return redirect(url_for('student.setup_pin_passphrase'))

    form = StudentPinPassphraseForm()
    if form.validate_on_submit():
        pin = form.pin.data
        passphrase = form.passphrase.data
        if not pin or not passphrase:
            flash("PIN and passphrase are required.", "setup")
            return redirect(url_for('student.setup_pin_passphrase'))

        # FEAT-IDEN-002: Activate credentials (handles both new claim and recovery paths).
        # FEATContext logs this key. SPEC-SEC-001 V.5 forbids both usernames
        # and lookup digests there; the random generation identifies the request.
        taken = student_setup.take_verified(token, binding, page_token)
        try:
            result = activate_student_credentials(
                setup_token=token, setup_generation=taken['generation'],
                seat_id=seat.id if seat else None,
                claim_generation=session.get("onboarding_claim_generation") if seat else None,
                recovery_authorization=session.get("recovery_setup_authorization") if user else None,
                user_id=user.id if user else None,
                username=student_setup.username(taken),
                pin=pin,
                passphrase=passphrase,
                correlation_id=f"corr_iden_credentials_{uuid.uuid4().hex}",
                idempotency_key=(
                    f"feat:iden:credentials:{'user' if user else 'seat'}:{user.id if user else seat.id}:"
                    f"{taken['generation']}"
                ),
            )
        except Exception:
            student_setup.restore(token, binding, taken)
            raise

        if not result.success:
            student_setup.restore(token, binding, taken, collision=result.error_code == 'USERNAME_TAKEN')
            flash(result.error_message, "setup")
            if result.error_code == "INVALID_RECOVERY_STATE":
                session.pop("onboarding_user_ref", None)
                session.pop("recovery_setup_authorization", None)
                return redirect(url_for("recovery.account_lookup"))
            if result.error_code == "USERNAME_TAKEN":
                return redirect(url_for('student.create_username'))
            return redirect(url_for('student.setup_pin_passphrase'))

        # Clear session onboarding keys
        session.pop('onboarding_seat_ref', None)
        session.pop('onboarding_claim_generation', None)
        session.pop('onboarding_user_ref', None)
        session.pop('recovery_setup_authorization', None)
        session.pop('generated_username', None)
        _clear_username_retention_state()
        # Sign-in takes the passphrase (FEAT-IDEN-002 §Credential boundary);
        # the PIN is for transfers, attendance, and hall passes.
        flash("You're all set! Log in with your new username and passphrase to get started.", "success")
        return redirect(url_for('student.setup_complete'))
    return render_template(
        'student_pin_setup.html',
        # Once verified the page no longer needs to show the username.
        username=None if username_verified else username,
        username_verified=username_verified,
        form=form,
        verify_form=StudentVerifySavedUsernameForm(),
        retention_page_token=page_token,
    )


# -------------------- ADD NEW CLASS --------------------

@student_bp.route('/add-class', methods=['GET', 'POST'])
@login_required
@limiter.limit("60 per minute", key_func=student_seat_limit_key)
def add_class():
    """
    Allow logged-in students to add a new class by entering a join code.

    Each join_code is an independent universe. Credentials entered here
    are matched against the *new* class's own unclaimed roster seat.
    """
    from app.models import Seat
    from app.utils.join_code import format_join_code
    from app.forms import StudentAddClassForm

    context = resolve_canonical_context()
    if not context or getattr(context, "actor_role", None) != "student":
        return redirect(url_for('student.login'))
    student = db.session.get(Seat, context.seat_id)
    if not student:
        return redirect(url_for('student.login'))
    form = StudentAddClassForm()

    def _is_safe_url(target: str) -> bool:
        """
        Wrapper around the shared is_safe_url helper to make the sanitizer
        explicit within this view. Ensures that only same-origin or relative
        URLs are treated as safe redirect targets.
        """
        try:
            return bool(target) and is_safe_url(target)
        except Exception:
            # In case the helper raises for malformed URLs, treat as unsafe.
            return False

    def _get_return_target(default_endpoint: str = 'student.dashboard'):
        """
        Return the safest place to redirect back to after add-class attempts.

        Prioritize an explicit `next` value, fall back to referrer, then dashboard.

        Security: All redirect targets are validated with _is_safe_url() and
        additionally restricted to internal, relative URLs (no scheme or host)
        to prevent open redirect vulnerabilities.
        """
        def _normalize_and_validate_internal_target(raw_target: str) -> str | None:
            """
            Ensure the target is an internal relative URL:
            - strip backslashes, which some browsers treat like slashes
            - disallow any scheme or netloc
            Returns the cleaned path if valid, otherwise None.
            """
            if not raw_target:
                return None
            # Normalize backslashes to reduce browser inconsistencies
            cleaned = raw_target.replace('\\', '')
            parsed = urlparse(cleaned)
            # Require relative URL: no scheme and no netloc
            if parsed.scheme or parsed.netloc:
                return None
            return cleaned

        # 1) Explicit next parameter (form or query string)
        next_url = request.form.get('next') or request.args.get('next')
        if next_url and _is_safe_url(next_url):
            internal_next = _normalize_and_validate_internal_target(next_url)
            if internal_next:
                return internal_next

        # 2) Referrer header, after validation
        ref_url = request.referrer
        if ref_url and _is_safe_url(ref_url):
            internal_ref = _normalize_and_validate_internal_target(ref_url)
            if internal_ref:
                return internal_ref

        # 3) Safe fallback: always use internal route
        return url_for(default_endpoint)

    if form.validate_on_submit():
        from app.feats.identity_feat import bind_authenticated_student_to_class

        display_join_code = format_join_code(form.join_code.data)
        first_name = (form.first_name.data or "").strip()
        last_name = form.last_name.data.strip()
        dedupe_code = (form.dedupe_code.data or "").strip().upper()

        # FEAT-IDEN-005: Bind authenticated student to new class.
        result = bind_authenticated_student_to_class(
            user_id=context.user_id,
            join_code=display_join_code,
            first_name=first_name,
            last_name=last_name,
            dedupe_code=dedupe_code,
            correlation_id=f"corr_iden_bind_{uuid.uuid4().hex}",
            idempotency_key=f"feat:iden:bind-class:{context.user_id}:{display_join_code}",
            principal=getattr(g, "principal_context", None),
        )

        if not result.success:
            category = "warning" if result.error_code in ("SEAT_ALREADY_CLAIMED", "ALREADY_IN_CLASS") else "danger"
            flash(result.error_message, category)
            return redirect(_get_return_target())

        # Switch context to the newly claimed class. bind_authenticated_student_to_class's
        # own FEAT-IDEN-005 context already closed by this point -- a bare
        # attribute set here was never inside any FEAT context and was silently
        # discarded at request teardown (same shape as finding 53's passkey
        # bug), so the class was claimed but never actually became active. Use
        # the same canonical helper the dedicated /switch-class route uses,
        # under its own FEAT context, so the write actually commits.
        new_seat = db.session.get(Seat, result.seat_id)
        if new_seat:
            from app.auth import switch_student_session_context
            with FEATContext(
                "FEAT-IDEN-005",
                idempotency_key=f"feat:iden:activate-added-class:{context.user_id}:{new_seat.class_id}",
            ):
                switch_student_session_context(
                    student,
                    principal=getattr(g, "principal_context", None),
                    class_id=new_seat.class_id,
                    seat_id=new_seat.id,
                    previous_class_id=context.class_id,
                )

        flash("You're in! This class is now your active class.", "success")
        return redirect(url_for('student.dashboard'))

    return render_template('student_add_class.html', form=form)


def _resolve_entitlement_products(class_id: str) -> dict[str, StoreProduct]:
    """Index every product version in a class by both of its identifiers.

    Entitlement history is a list of dicts, not ORM rows, and a page may render
    hundreds of them. Loading the class's products once and indexing them by
    ``policy_uuid`` *and* ``product_lineage_uuid`` turns what would be two
    queries per entitlement into one query per page.

    Both keys are needed because the two answer different questions: the
    version says what the student bought, the lineage says which product it
    was. UUIDs collide across neither, so one dict can safely hold both.
    """
    index: dict[str, StoreProduct] = {}
    products = (
        StoreProduct.query.filter_by(class_id=class_id)
        .order_by(StoreProduct.created_at.asc())
        .all()
    )
    for product in products:
        index[product.policy_uuid] = product
        # Later rows win, so the lineage key lands on the newest version — the
        # right fallback for events written before payloads carried a version.
        index[product.product_lineage_uuid] = product
    return index


def _product_for_entitlement(
    index: dict[str, StoreProduct], entitlement: dict
) -> StoreProduct | None:
    """The product version behind one entitlement-history entry."""
    frozen_uuid = entitlement.get("policy_uuid")
    if frozen_uuid and frozen_uuid in index:
        return index[frozen_uuid]
    return index.get(entitlement.get("product_id"))


# -------------------- STUDENT DASHBOARD --------------------

@student_bp.route('/dashboard')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def dashboard():
    """Student dashboard with balance, attendance, transactions, and quick actions."""
    canonical_context = resolve_canonical_context()
    if not canonical_context:
        raise AccessScopeDenied(reason_code="no_class_scope", message="Please select a class to continue.")
    student = db.session.get(Seat, canonical_context.seat_id)

    try:
        scope = resolve_scope(actor=student, context=canonical_context, selected_class_id=None)
        if canonical_context and scope.class_id != canonical_context.class_id:
            raise AccessScopeDenied(reason_code="foreign_class_scope", message="Please switch to the selected class.")
        access_policy_service.assert_can_view_dashboard(scope)
    except ContextResolutionError:
        raise AccessScopeDenied(reason_code="no_class_scope", message="Please select a class to continue.")
    except AccessScopeDenied as exc:
        flash(exc.message, "error")
        return redirect(url_for("student.select_class_context"))
    except access_policy_service.AccessPolicyDenied as exc:
        flash(exc.message, "error")
        return redirect(url_for('student.login'))

    if not scope.class_id:
        flash("Class context unavailable. Please select a class and retry.", "error")
        return redirect(url_for("student.select_class_context"))
    if not scope.seat_id:
        flash("Seat context unavailable. Please select a class and retry.", "error")
        return redirect(url_for("student.select_class_context"))

    # Canonical ledger scope: seat_id + class_id.
    transactions = Transaction.query.filter_by(
        seat_id=scope.seat_id,
        class_id=scope.class_id,
    ).order_by(Transaction.timestamp.desc()).all()

    # Canonical store purchases scoped to the active seat/class.
    entitlements = []
    product_by_key = _resolve_entitlement_products(scope.class_id)
    for entitlement in get_entitlement_history(seat_id=scope.seat_id, class_id=scope.class_id):
        # Insurance entitlements are governed by InsurancePolicy, not by the
        # store catalog. Skip them so an insurance grant is never rendered as a
        # store item.
        if entitlement["entitlement_type"] == "INSURANCE":
            continue
        item = _product_for_entitlement(product_by_key, entitlement)
        if item is None:
            continue
        entitlements.append(SimpleNamespace(
            id=entitlement["entitlement_id"],
            seat_id=scope.seat_id,
            class_id=scope.class_id,
            store_item=item,
            status=get_entitlement_status(entitlement["entitlement_id"], scope.class_id),
            purchased_at=datetime.fromisoformat(entitlement["timestamp"]),
        ))

    checking_transactions = [tx for tx in transactions if tx.account_type == 'checking']
    savings_transactions = [tx for tx in transactions if tx.account_type == 'savings']

    checking_balance, savings_balance = get_available_balances(scope.seat_id, scope.class_id)
    # The forecast runs the payout job's own daily-balance accrual over the
    # posted balance, on the class's configured terms. A hardcoded APY here is
    # prohibited outright (SPEC-ECON-001 §10, §11), and accrual is posted-only
    # (§9.2).
    savings_forecast = forecast_savings(scope.seat_id, scope.class_id, months=0)
    savings_policy = savings_forecast.policy
    posted_savings_balance = get_posted_balance(scope.seat_id, scope.class_id, 'savings')
    forecast_interest = savings_forecast.next_credit

    attendance_state = get_class_attendance_status(student, class_id=scope.class_id, ctx=scope)
    if 'projected_pay' in attendance_state and attendance_state['projected_pay'] is not None:
        attendance_state['projected_pay'] = float(attendance_state['projected_pay'])
    attendance_state_json = json.dumps(attendance_state, separators=(',', ':'))

    # Compute total unpaid seconds and format as HH:MM:SS for display
    total_unpaid_seconds = attendance_state.get("duration", 0)
    hours, remainder = divmod(total_unpaid_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    total_unpaid_elapsed = f"{int(hours):02}:{int(minutes):02}:{int(seconds):02}"
    # Compute most recent deposit and insurance paid flag
    recent_deposit = student.recent_deposits[0] if student.recent_deposits else None

    # Track seen deposits in session to show notification only once
    if 'seen_deposit_ids' not in session:
        session['seen_deposit_ids'] = []

    # Only show deposit if it hasn't been seen yet
    if recent_deposit and recent_deposit.id not in session['seen_deposit_ids']:
        # Mark as seen
        session['seen_deposit_ids'].append(recent_deposit.id)
        session.modified = True
        # Keep only last 10 seen deposit IDs to prevent session bloat
        session['seen_deposit_ids'] = session['seen_deposit_ids'][-10:]
    else:
        # Don't show if already seen
        recent_deposit = None

    # Get student's active insurance policies (scoped to current class)
    context = {
        'join_code': scope.join_code,
        'user_id': scope.user_id,
        'class_id': scope.class_id,
        'block': scope.block,
        'seat_id': scope.seat_id,
    }
    class_id = scope.class_id
    active_insurance = None

    dashboard_time = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=scope,
        primitive="current_time",
    )
    local_now = dashboard_time.canonical_now
    now_utc = dashboard_time.canonical_now_utc
    # --- DASHBOARD DEBUG LOGGING ---
    current_app.logger.info(
        "DASHBOARD DEBUG: active=%s done=%s seconds=%s",
        attendance_state.get("active"),
        attendance_state.get("done"),
        attendance_state.get("duration"),
    )


    # --- Calculate remaining session time for frontend timer ---
    sle_now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    login_time = datetime.fromisoformat(session['login_time'])  # written aware (isoformat of a UTC instant)
    expiry_time = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
        timestamp=login_time, elapsed_seconds=SESSION_TIMEOUT_MINUTES * 60,
    ).shifted_timestamp_utc
    session_remaining_seconds = 0
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=expiry_time, reference=sle_now,
    ).is_later:
        session_remaining_seconds = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="time_until", reference_time_utc=sle_now, target=expiry_time,
        ).remaining_seconds

    # --- Get feature settings for this student ---
    feature_settings = get_feature_settings_for_student(canonical_context)

    # --- Check for pending recovery request ---
    pending_recovery_code = get_pending_recovery_code_for_seat(student.id, sle_now, class_id=student.class_id)

    # --- Calculate weekly/monthly analytics ---
    from app.models import AttendanceSession as _AttSession
    week_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=scope,
        primitive="evaluation_period_boundaries",
        reference_time_utc=now_utc,
        period="week",
    )
    month_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=scope,
        primitive="evaluation_period_boundaries",
        reference_time_utc=now_utc,
        period="month",
    )
    week_start = week_bounds.boundary_start_utc
    week_end = week_bounds.boundary_end_utc
    month_start = month_bounds.boundary_start_utc

    effective_class_id = class_id
    sessions_this_week = _AttSession.query.filter(
        _AttSession.target_seat_id == student.id,
        _AttSession.class_id == effective_class_id,
        _AttSession.timestamp >= week_start,
        _AttSession.timestamp < week_end,
    ).order_by(_AttSession.timestamp.asc(), _AttSession.id.asc()).all()

    unique_days_tapped = len(
        {
            canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=scope,
                primitive="current_evaluation_day",
                reference_time_utc=s.timestamp,
            ).evaluation_date
            for s in sessions_this_week
        }
    )

    weekly_intervals = []
    active_start = None
    for event in sessions_this_week:
        event_time = event.timestamp
        if event.status == "active":
            active_start = event_time
        elif event.status == "inactive" and active_start is not None:
            weekly_intervals.append((active_start, event_time))
            active_start = None
    if active_start is not None:
        weekly_intervals.append((active_start, now_utc))
    total_minutes_this_week = 0
    if weekly_intervals:
        weekly_elapsed = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=scope,
            primitive="elapsed_duration",
            intervals=weekly_intervals,
        )
        total_minutes_this_week = weekly_elapsed.elapsed_seconds / 60

    def _occurred_in_period(ts, *, start, end):
        if ts is None:
            return False
        evaluation = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=scope,
            primitive="between_boundaries",
            reference_time_utc=now_utc,
            candidate=ts,
            start_boundary=start,
            end_boundary=end,
        )
        return evaluation.is_between

    # Earnings this week/month
    # FIX: Add null check to prevent decimal.InvalidOperation on corrupted data
    earnings_this_week = sum(
        (tx.amount for tx in transactions
        if tx.amount is not None and tx.amount > Decimal('0') and _occurred_in_period(tx.timestamp, start=week_start, end=week_end)),
        Decimal('0.00')
    )
    earnings_this_month = sum(
        (tx.amount for tx in transactions
        if tx.amount is not None and tx.amount > Decimal('0') and _occurred_in_period(tx.timestamp, start=month_start, end=now_utc)),
        Decimal('0.00')
    )

    # Spending this week/month
    # FIX: Add null check to prevent decimal.InvalidOperation on corrupted data
    spending_this_week = abs(sum(
        (tx.amount for tx in transactions
        if tx.amount is not None and tx.amount < Decimal('0') and _occurred_in_period(tx.timestamp, start=week_start, end=week_end)),
        Decimal('0.00')
    ))
    spending_this_month = abs(sum(
        (tx.amount for tx in transactions
        if tx.amount is not None and tx.amount < Decimal('0') and _occurred_in_period(tx.timestamp, start=month_start, end=now_utc)),
        Decimal('0.00')
    ))

    # Get active announcements for this student
    from app.models import Announcement

    announcements = Announcement.query.filter(
        Announcement.is_active.is_(True),
        or_(
            Announcement.expires_at.is_(None),
            Announcement.expires_at > now_utc
        ),
        Announcement.class_id == scope.class_id,
    ).order_by(Announcement.created_at.desc()).all()

    greeting_hour = local_now.hour
    greeting_period = 'morning' if 5 <= greeting_hour < 12 else 'midday' if 12 <= greeting_hour < 17 else 'evening'

    return render_template(
        'student_dashboard.html',
        student=student,
        greeting_period=greeting_period,
        session_remaining_seconds=session_remaining_seconds,
        attendance_state=attendance_state,
        attendance_state_json=attendance_state_json,
        checking_transactions=checking_transactions,
        savings_transactions=savings_transactions,
        entitlements=entitlements,
        recent_transactions=transactions[:5],  # Most recent 5 transactions
        timestamp_displays=build_transaction_timestamp_displays(scope, transactions[:5]),
        now=local_now,
        forecast_interest=float(forecast_interest),
        posted_savings_balance=float(posted_savings_balance),
        savings_annual_rate=savings_policy.annual_rate,
        savings_payout_frequency=savings_policy.payout_frequency,
        recent_deposit=recent_deposit,
        active_insurance=active_insurance,
        unpaid_seconds=total_unpaid_seconds,
        projected_pay=float(attendance_state.get("projected_pay") or 0),
        total_unpaid_elapsed=total_unpaid_elapsed,
        feature_settings=feature_settings,
        # FIX: Pass scoped balances to template instead of using unscoped properties
        checking_balance=float(checking_balance),
        savings_balance=float(savings_balance),
        # user_id is resolved from class context.
        pending_recovery_code=pending_recovery_code,
        pending_recovery_expires_display=build_recovery_code_expiry_display(scope, pending_recovery_code),
        # Weekly/monthly analytics
        unique_days_tapped=unique_days_tapped,
        total_minutes_this_week=int(total_minutes_this_week),
        earnings_this_week=float(round(earnings_this_week, 2)),
        earnings_this_month=float(round(earnings_this_month, 2)),
        spending_this_week=float(round(spending_this_week, 2)),
        spending_this_month=float(round(spending_this_month, 2)),
        announcements=announcements,
        announcement_expiry_displays=build_announcement_expiry_displays(scope.class_id, announcements),
        current_class_id=class_id,
        scoped_total_earnings=_get_total_earnings_for_seat(student.id, class_id=class_id),
        hall_pass_balance=get_hall_pass_balance(student.id, class_id),
    )


@student_bp.route('/payroll')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def payroll():
    """Student payroll page with attendance record, productivity stats, and projected pay."""
    context = resolve_canonical_context()
    # Check if payroll feature is enabled
    if not is_feature_enabled('payroll', context):
        abort(404)

    seat = get_current_seat(context)
    class_id = get_current_class_id(context)
    student = _get_canonical_student_from_context(context)

    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))
    if not class_id:
        flash("Class context unavailable. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))
    effective_class_id = class_id or context.class_id

    class_row = seat.class_economy if seat and seat.class_economy else None
    class_label = (
        (class_row.display_name or class_row.section or class_row.join_code or class_row.class_id)
        if class_row
        else effective_class_id
    )
    # Scope payroll display data to the selected class context only.
    payroll_state = get_class_attendance_status(student, class_id=class_id, ctx=context)

    pay_rate_per_second = current_pay_rate_per_second(class_id)
    pay_rate_per_minute = round(pay_rate_per_second * 60, 2)

    unpaid_seconds = int(payroll_state.get("duration", 0) or 0)
    projected_pay = round((payroll_state.get("projected_pay") or 0), 2)

    from app.models import AttendanceSession as _AttSession

    att_query = _AttSession.query.filter(
        _AttSession.target_seat_id == student.id,
        _AttSession.class_id == effective_class_id,
    )
    recent_sessions = att_query.order_by(_AttSession.timestamp.desc(), _AttSession.id.desc()).limit(20).all()
    attendance_events = recent_sessions
    attendance_start_count = sum(1 for sess in recent_sessions if sess.status == "active")
    attendance_inactive_count = sum(1 for sess in recent_sessions if sess.status == "inactive")

    last_payroll_event = (
        PayrollEvent.query.filter(
            PayrollEvent.class_id == effective_class_id,
            PayrollEvent.target_seat_id == student.id,
            PayrollEvent.payroll_event_type == "payroll",
        )
        .order_by(PayrollEvent.recorded_at.desc(), PayrollEvent.id.desc())
        .first()
    )
    days_since_last_payroll = None
    if last_payroll_event:
        elapsed = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=context,
            primitive="time_since",
            start=last_payroll_event.recorded_at,
        )
        days_since_last_payroll = elapsed.elapsed_seconds // 86400

    return render_template(
        'student_payroll.html',
        student=student,
        class_label=class_label,
        payroll_state=payroll_state,
        unpaid_seconds=unpaid_seconds,
        projected_pay=projected_pay,
        attendance_events=attendance_events,
        attendance_start_count=attendance_start_count,
        attendance_inactive_count=attendance_inactive_count,
        pay_rate_per_minute=pay_rate_per_minute,
        pay_rate_table=[
            ("1 minute", pay_rate_per_minute),
            ("10 minutes", round(pay_rate_per_minute * 10, 2)),
            ("30 minutes", round(pay_rate_per_minute * 30, 2)),
            ("1 hour", round(pay_rate_per_minute * 60, 2)),
            ("2 hours", round(pay_rate_per_minute * 120, 2)),
            ("4 hours", round(pay_rate_per_minute * 240, 2)),
        ],
        scoped_total_earnings=_get_total_earnings_for_seat(student.id, class_id=effective_class_id),
        last_payroll_event=last_payroll_event,
        time_displays=build_student_payroll_time_displays(context, attendance_events[:20], last_payroll_event),
        days_since_last_payroll=days_since_last_payroll,
        feature_settings=get_feature_settings_for_student(context),
    )


# -------------------- FINANCIAL TRANSACTIONS --------------------

@student_bp.route('/transfer', methods=['GET', 'POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def transfer():
    """Transfer funds between checking and savings accounts."""
    # CRITICAL FIX v2: Get full class context (class_id, seat_id, block)
    context = resolve_canonical_context()
    # Check if banking feature is enabled
    if not is_feature_enabled('banking', context):
        abort(404)

    student = _get_canonical_student_from_context(context)

    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    if request.method == 'POST':
        is_json = request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"
        
        # Enforce single-use transfer token to prevent form replay
        submitted_token = request.form.get("transfer_token")
        expected_token = session.pop('transfer_token', None)
        if not expected_token or submitted_token != expected_token:
            message = "This transfer has already been processed or the session is invalid. Please refresh the page and try again."
            if is_json:
                return jsonify(status="error", message=message), 400
            flash(message, "transfer_error")
            return redirect(url_for("student.transfer"))

        pin = request.form.get("pin")
        user = get_current_user(getattr(g, "principal_context", None))
        # User.pin_hash is nullable and recovery clears it. Without this branch,
        # verify_password(pin, '') rejects every PIN such a student can type and
        # the only feedback is "Incorrect PIN" — transfers become permanently
        # unavailable with nothing pointing at the cause.
        if user and not user.pin_hash:
            message = (
                "Your PIN has not been set yet. Set one from your account page, "
                "then try the transfer again."
            )
            if is_json:
                return jsonify(status="error", message=message), 400
            flash(message, "transfer_error")
            return redirect(url_for("student.transfer"))
        if not user or not verify_password(pin, user.pin_hash or ''):
            if is_json:
                return jsonify(status="error", message="Incorrect PIN"), 400
            flash("Incorrect PIN. Transfer canceled.", "transfer_error")
            return redirect(url_for("student.transfer"))

        from_account = request.form.get('from_account')
        to_account = request.form.get('to_account')
        # Convert form input to Decimal for precise financial calculation
        from app.models import _quantize_currency
        amount = _quantize_currency(request.form.get('amount'))

        # The dropdowns only offer 'checking'/'savings', but that is client-side
        # only. A crafted POST with an unknown account name would otherwise reach
        # get_available_balance(), which deliberately raises ValueError for any
        # account_type outside that set (ledger_balance_query_service.py) rather
        # than answering a different question. Reject it here as an ordinary
        # invalid request instead of letting that raise become an HTTP 500.
        if from_account not in ('checking', 'savings') or to_account not in ('checking', 'savings'):
            message = "Invalid account selection."
            if is_json:
                return jsonify(status="error", message=message), 400
            flash(message, "transfer_error")
            return redirect(url_for("student.transfer"))

        # CRITICAL FIX: Calculate balances using canonical seat/class scoping
        checking_balance, savings_balance = calculate_scoped_balances(context.seat_id, context.class_id)
        economic_engine = get_current_economic_engine(context.class_id)

        if from_account == to_account:
            if is_json:
                return jsonify(status="error", message="Cannot transfer to the same account."), 400
            flash("Cannot transfer to the same account.", "transfer_error")
            return redirect(url_for("student.transfer"))
        elif amount <= Decimal('0'):
            if is_json:
                return jsonify(status="error", message="Amount must be greater than 0."), 400
            flash("Amount must be greater than 0.", "transfer_error")
            return redirect(url_for("student.transfer"))
        class_id = context.class_id
        seat_id = context.seat_id
        if not seat_id:
            if is_json:
                return jsonify(status="error", message="No seat assigned in this class."), 400
            flash("No seat assigned in this class.", "transfer_error")
            return redirect(url_for("student.transfer"))

        if from_account == 'checking' and amount > checking_balance:
            # A transfer is a lateral movement between the seat's OWN accounts, not
            # spending. On insufficient funds it is simply invalid: it does not
            # proceed and does NOT incur an NSF fee. An NSF fee is a failed
            # AGREEMENT — money that was meant to leave for a purchase or to meet an
            # obligation — which a same-owner account transfer is not. (Mirrors the
            # savings-insufficient branch below, which already just declines.)
            message = "Insufficient checking funds."
            if is_json:
                return jsonify(status="error", message=message), 400
            flash(message, "transfer_error")
            return redirect(url_for("student.transfer"))
        elif from_account == 'savings' and amount > savings_balance:
            if is_json:
                return jsonify(status="error", message="Insufficient savings funds."), 400
            flash("Insufficient savings funds.", "transfer_error")
            return redirect(url_for("student.transfer"))
        else:
            try:
                with FEATContext(
                    "FEAT-LED-005",
                    idempotency_key=f"feat:transfer:{class_id}:{seat_id}:{uuid.uuid4().hex}",
                ):
                    execute_account_transfer(
                        seat_id=seat_id,
                        class_id=class_id,
                        user_id=context.user_id,
                        amount=amount,
                        from_account=from_account,
                        to_account=to_account,
                    )
                current_app.logger.info(
                    f"Transfer {amount} from {from_account} to {to_account}"
                )
            except InsufficientFunds as e:
                # The checks above ran before the seat row was locked, so a
                # concurrent transfer can have spent the balance in between. The
                # FEAT re-checks under the lock and this is that verdict.
                #
                # The wording is composed here from the exception's structured
                # `from_account`, never from `str(e)`. Rendering an exception's
                # own text into a response is the shape of a stack-trace leak
                # even when the current message happens to be a safe constant:
                # it makes every future edit to that exception a change to what
                # students see. This keeps the two identical in wording to the
                # pre-lock branches above and independent of the raise site.
                db.session.rollback()
                message = f"Insufficient {e.from_account} funds."
                if is_json:
                    return jsonify(status="error", message=message), 400
                flash(message, "transfer_error")
                return redirect(url_for("student.transfer"))
            except SQLAlchemyError as e:
                db.session.rollback()
                current_app.logger.error(
                    f"Transfer failed: {e}", exc_info=True
                )
                if is_json:
                    return jsonify(status="error", message="Transfer failed."), 500
                flash("Transfer failed due to a database error.", "transfer_error")
                return redirect(url_for("student.transfer"))
            if is_json:
                return jsonify(status="success", message="Transfer completed successfully!")
            flash("Transfer completed successfully!", "transfer_success")
            return redirect(url_for('student.dashboard'))

    # CRITICAL FIX v2: Get transactions for display - strict class_id/seat_id scoping.
    transactions = Transaction.query.filter(
        Transaction.seat_id == context.seat_id,
        Transaction.class_id == context.class_id,
    ).order_by(Transaction.timestamp.desc()).all()
    checking_transactions = [t for t in transactions if t.account_type == 'checking']
    savings_transactions = [t for t in transactions if t.account_type == 'savings']

    # Economic Engine is the sole authority for savings policy (SPEC-ECON-001),
    # read through the same resolver the payout command uses so a projection
    # cannot drift from execution (§10).
    policy = resolve_savings_policy(context.class_id)
    settings = policy.engine
    annual_rate = policy.annual_rate
    calculation_type = policy.calculation_type
    compound_frequency = policy.compound_frequency
    payout_frequency = policy.payout_frequency
    monthly_interest_rate = (annual_rate / Decimal('12')) if annual_rate is not None else Decimal('0')

    # Balances shown to the student: available for spend/transfer display.
    checking_balance, savings_balance = calculate_scoped_balances(context.seat_id, context.class_id)

    # Eligibility base and projection MUST use the same POSTED balance and the
    # same math as the runtime payout engine (SPEC-ECON-001 §9.2, §10, §13).
    posted_savings_balance = get_posted_balance(context.seat_id, context.class_id, 'savings')

    # The open payout window's credit and a 12-month projection, both from the
    # payout job's own daily-balance accrual on the class calendar (§9.2, §10).
    savings_forecast = forecast_savings(context.seat_id, context.class_id, months=12)
    forecast_interest = savings_forecast.next_credit
    projection_series = savings_forecast.series
    projection_months = list(range(len(projection_series)))
    projection_balances = [float(b) for b in projection_series]

    import secrets
    transfer_token = secrets.token_hex(16)
    session['transfer_token'] = transfer_token

    return render_template('student_transfer.html',
                         student=student,
                         transactions=transactions,
                         checking_transactions=checking_transactions,
                         savings_transactions=savings_transactions,
                         timestamp_displays=build_transaction_timestamp_displays(
                             context, checking_transactions[:50] + savings_transactions[:50]
                         ),
                         checking_balance=checking_balance,
                         savings_balance=savings_balance,
                         posted_savings_balance=posted_savings_balance,
                         forecast_interest=forecast_interest,
        scoped_total_earnings=_get_total_earnings_for_seat(student.id, class_id=context.class_id),
                         settings=settings,
                         monthly_interest_rate=monthly_interest_rate,
                         annual_interest_rate=annual_rate,
                         calculation_type=calculation_type,
                         compound_frequency=compound_frequency,
                         payout_frequency=payout_frequency,
                         projection_months=projection_months,
                         projection_balances=projection_balances,
                         transfer_token=transfer_token)


# -------------------- INSURANCE --------------------

@student_bp.route('/insurance', endpoint='student_insurance')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def insurance_marketplace():
    """Insurance marketplace - browse and manage policies."""
    # Disabled insurance stays reachable while a premium is owed (DOM-OBL-001
    # §IX.16), with nothing offered for sale.
    context = resolve_canonical_context()
    insurance_for_sale = is_feature_enabled('insurance', context)
    if not insurance_for_sale and not _has_surviving_premium_state(context):
        abort(404)
    from app.services.insurance_policy_service import MARKETING_BADGES, normalize_insurance_type
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    class_id = context.class_id
    seat_id = context.seat_id
    now_utc = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="current_time",
    ).canonical_now_utc

    # Available coverage: IN_USE immutable insurance_policies for this class.
    definitions = insurance_defs.list_insurance_definitions(
        class_id=class_id, availability_states=[insurance_defs.IN_USE]
    )
    available_policies = []
    for d in definitions:
        available_policies.append(
            SimpleNamespace(
                policy_uuid=d.policy_uuid,
                title=d.title or "Insurance policy",
                description=d.description or "",
                marketing_badge=d.marketing_badge,
                insurance_type=d.insurance_type,
                premium=d.premium,
                charge_frequency=d.charge_frequency,
                reimbursement_percentage=d.reimbursement_percentage,
                payout_multiple=d.payout_multiple,
                claim_window_days=d.claim_window_days,
                # The card renders this; without it the whole marketplace page
                # raised UndefinedError on a SimpleNamespace and returned 500.
                waiting_period_days=d.waiting_period_days,
                claims_per_week_equivalent=d.claims_per_week_equivalent,
                claimable_dates_per_week_equivalent=d.claimable_dates_per_week_equivalent,
                tier_name=d.tier_name,
                tier_group=d.tier_group,
                tier_group_id=d.tier_group_id,
                tier_level=d.tier_level,
                owned=has_active_insurance_coverage(seat_id, class_id, d.policy_uuid),
            )
        )

    # Bucket available coverage by tier group so the marketplace presents each group
    # as a set of tiers a student picks ONE of. ``owned`` on a group marks that the
    # seat already holds coverage in it (mutual exclusion; FEAT-CLASS-003 §VIII.3),
    # so the UI can disable the other tiers.
    _grouped: dict = {}
    ungrouped_policies = []
    for p in available_policies:
        if p.tier_group_id:
            _grouped.setdefault(p.tier_group_id, []).append(p)
        else:
            ungrouped_policies.append(p)
    grouped_policies = []
    for name in sorted(_grouped):
        tiers = sorted(_grouped[name], key=lambda t: (t.tier_level or 0))
        grouped_policies.append(SimpleNamespace(
            name=tiers[0].tier_group,
            tiers=tiers,
            owned=has_active_coverage_in_group(seat_id, class_id, name),
        ))

    # Owned coverage: active INSURANCE grants for this seat, resolved to their
    # immutable policy (the entitlement proves acquisition; the policy provides terms).
    owned_coverage = []
    for grant in get_active_entitlements(seat_id, class_id, entitlement_type="INSURANCE"):
        policy_uuid = (grant.payload or {}).get("policy_uuid")
        if not policy_uuid:
            continue
        if get_entitlement_status(grant.entitlement_id, class_id) in ("EXPIRED", "REVOKED"):
            continue
        d = insurance_defs.get_insurance_definition(policy_uuid, class_id=class_id)
        if d is None:
            continue
        claims_open_on, renews_on = _coverage_card_dates(context, grant, d)
        last_covered_day = _last_covered_day(class_id, grant.entitlement_id)
        change = _coverage_change(class_id, grant, d, renews_on, last_covered_day)
        cancel_covers_through = (
            None if last_covered_day else _cancel_covers_through(class_id, grant.entitlement_id)
        )
        starts_on = (
            insurance_coverage.class_local_date(class_id, grant.timestamp)
            if canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
                primitive="later_than", candidate=grant.timestamp, reference=now_utc,
            ).is_later else None
        )
        owned_coverage.append(
            SimpleNamespace(
                entitlement_id=grant.entitlement_id,
                policy_uuid=policy_uuid,
                title=d.title or "Insurance policy",
                description=d.description or "",
                marketing_badge=d.marketing_badge,
                insurance_type=d.insurance_type,
                premium=d.premium,
                charge_frequency=d.charge_frequency,
                reimbursement_percentage=d.reimbursement_percentage,
                payout_multiple=d.payout_multiple,
                claim_window_days=d.claim_window_days,
                waiting_period_days=d.waiting_period_days,
                purchased_at=grant.timestamp,
                # Set while the waiting period runs: the day claims open.
                claims_open_on=claims_open_on,
                # The day the next premium period starts.
                renews_on=renews_on,
                # Claims wait while a begun period is unrecorded.
                claim_pending=_claim_is_pending(class_id, grant, now=now_utc),
                # Derived from the Obligations read (DOM-STORE-001 §VIII.E.1).
                premiums_current=insurance_coverage.are_premiums_current(
                    class_id, grant.entitlement_id
                ),
                # Set once renewal is stopped: the last day the coverage runs.
                last_covered_day=last_covered_day,
                # A continuation granted ahead of its boundary: the day it begins.
                starts_on=starts_on,
                # What happens at the boundary (FEAT-STOR-007 §V.A), else None.
                change=change,
                # If cancelled now: the last day it would still cover. Same
                # derivation the cancel command uses (DOM-OBL-001 §V.7).
                cancel_covers_through=cancel_covers_through,
                **build_coverage_card_dates_display(
                    context,
                    purchased_at=grant.timestamp,
                    starts_on=starts_on,
                    claims_open_on=claims_open_on,
                    renews_on=renews_on,
                    last_covered_day=last_covered_day,
                    change=change,
                    cancel_covers_through=cancel_covers_through,
                ),
            )
        )

    return render_template(
        'student_insurance_marketplace.html',
        student=(
            context.identity_profile.full_name
            if getattr(context, "identity_profile", None) else ""
        ),
        available_policies=available_policies,
        grouped_policies=grouped_policies,
        ungrouped_policies=ungrouped_policies,
        owned_coverage=owned_coverage,
        ended_claimable=[
            SimpleNamespace(
                entitlement_id=grant.entitlement_id,
                policy_uuid=version.policy_uuid,
                title=version.title or "Insurance policy",
            )
            for grant, version in _ended_claimable_grants(seat_id, class_id)
        ],
        insurance_for_sale=insurance_for_sale,
        marketing_badges=MARKETING_BADGES,
        my_claims=build_insurance_claim_rows(
            context, _list_insurance_claims(class_id=class_id, target_seat_id=seat_id)
        ),
        now=now_utc,
    )


@student_bp.route('/insurance/purchase/<policy_uuid>', methods=['POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def purchase_insurance(policy_uuid):
    """Purchase (enroll in) an insurance policy via FEAT-OBL-004."""
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.student_insurance'))

    passphrase = request.form.get('passphrase', '')
    user = get_current_user(getattr(g, "principal_context", None))
    if not user or not user.passphrase_hash or not verify_password(passphrase, user.passphrase_hash):
        flash("Enter your passphrase to confirm the insurance purchase.", "error")
        return redirect(url_for('student.student_insurance'))

    # A fresh per-request key: a double-submit is caught by POLICY_ALREADY_HELD
    # rather than double-charging, and a lawful re-purchase after cancellation
    # starts a fresh lineage. Kept short so the FEAT's derived correlation/ledger
    # identifiers stay within their column bounds.
    result = execute_purchase_insurance(
        canonical_context=context,
        policy_uuid=policy_uuid,
        idempotency_key=f"ins:{uuid.uuid4().hex}",
    )
    if result.success:
        if result.already_enrolled:
            flash("You already have this coverage.", "info")
        else:
            flash(f"Insurance purchased — first premium of ${result.premium_charged:.2f} paid.", "success")
        return redirect(url_for('student.student_insurance'))

    friendly = {
        "POLICY_ALREADY_HELD": ("You already hold active coverage for this policy.", "info"),
        "POLICY_ALREADY_HELD_IN_GROUP": ("You already hold a plan in this tier group. Cancel it first to switch tiers.", "info"),
        "INSUFFICIENT_FUNDS": ("You don't have enough in checking to pay the first premium.", "error"),
        "INSURANCE_NOT_AVAILABLE_FOR_NEW_COVERAGE": ("That policy is no longer available for new coverage.", "error"),
        "POLICY_NOT_FOUND": ("That insurance policy is not available for this class.", "error"),
    }
    message, category = friendly.get(
        result.error_code,
        (result.error_message or "Insurance purchase could not be completed.", "error"),
    )
    flash(message, category)
    return redirect(url_for('student.student_insurance'))


@student_bp.route('/insurance/cancel/<policy_uuid>', methods=['POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def cancel_insurance(policy_uuid):
    """Cancel (stop renewal on) the student's coverage for a policy via FEAT-OBL-005.

    Cancellation is stop-renewal, not a refund or early termination: coverage and
    benefits continue until the end of the current paid period, then expire
    (FEAT-STOR-002). Insurance is never revoked (FEAT-STOR-002 §IX.C).
    """
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.student_insurance'))

    # FEAT-IDEN-002 §Credential boundary names "cancelling insurance" as a
    # passphrase action, alongside purchasing it. The route previously took a
    # bare confirmation, so the two halves of one decision were held to
    # different standards.
    passphrase = request.form.get('passphrase', '')
    user = get_current_user(getattr(g, "principal_context", None))
    if not user or not user.passphrase_hash or not verify_password(passphrase, user.passphrase_hash):
        flash("Enter your passphrase to confirm the cancellation.", "error")
        return redirect(url_for('student.student_insurance'))

    result = execute_cancel_insurance(
        canonical_context=context,
        policy_uuid=policy_uuid,
        idempotency_key=f"inscancel:{uuid.uuid4().hex}",
    )
    if result.success:
        if result.already_cancelled:
            flash("This coverage is already set to not renew.", "info")
        else:
            flash(
                "Coverage cancelled — it won't renew. Your benefits continue until "
                "the end of the current period.",
                "success",
            )
    elif result.error_code == "COVERAGE_NOT_FOUND":
        flash("You don't hold active coverage for that policy.", "warning")
    else:
        flash(result.error_message or "Cancellation could not be completed.", "error")
    return redirect(url_for('student.student_insurance'))


@student_bp.route('/insurance/policy/<policy_uuid>/pay-premium', methods=['POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def pay_insurance_premium(policy_uuid):
    """Pay the oldest outstanding premium on the student's coverage for a policy.

    FEAT-STOR-007 §V: a premium whose automatic payment failed stays outstanding
    and the student may pay it at any later time, before or after its boundary.
    Payment after coverage ended settles that premium only and never resurrects
    the coverage (DOM-STORE-001 §VIII.E.1). Passphrase-confirmed (FEAT-IDEN-002).
    """
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.student_insurance'))

    passphrase = request.form.get('passphrase', '')
    user = get_current_user(getattr(g, "principal_context", None))
    if not user or not user.passphrase_hash or not verify_password(passphrase, user.passphrase_hash):
        flash("Enter your passphrase to confirm the payment.", "error")
        return redirect(url_for('student.view_policy', policy_uuid=policy_uuid))

    from app.feats.insurance_premium_payment_feat import execute_insurance_premium_payment

    entitlement_id = _insurance_entitlement_owing_premium(context.seat_id, context.class_id, policy_uuid)
    if entitlement_id is None:
        flash("You have no unpaid premium on this policy.", "info")
        return redirect(url_for('student.view_policy', policy_uuid=policy_uuid))

    result = execute_insurance_premium_payment(
        class_id=context.class_id,
        seat_id=context.seat_id,
        entitlement_id=entitlement_id,
        idempotency_key=f"inspay:{uuid.uuid4().hex}",
    )
    if result.success:
        flash(f"Premium of ${result.amount_paid:.2f} paid.", "success")
    elif result.error_code == "INSUFFICIENT_FUNDS":
        flash("You don't have enough in checking to pay this premium.", "error")
    elif result.error_code in ("NOTHING_TO_PAY", "NOT_PAYABLE"):
        flash("You have no unpaid premium on this policy.", "info")
    else:
        flash(result.error_message or "The payment could not be completed.", "error")
    return redirect(url_for('student.view_policy', policy_uuid=policy_uuid))


def _coverage_card_dates(context, grant, definition):
    """(claims_open_on, renews_on) as class-local dates for a coverage card.

    ``claims_open_on`` is set only while the waiting period is still running —
    a loss before it is not covered (insurance_claim_feat.covered_from_utc).
    ``renews_on`` is the start of the next premium period, else None.
    """
    from app.utils.canonical_temporal_resolver import (
        CLASS_LEVEL_EVALUATION,
        canonical_temporal_resolver,
    )

    claims_open_on = None
    wait = waiting_period_days(definition, grant)  # none for a continuation
    if wait > 0:
        open_date, open_utc = coverage_effective_start_utc(
            context, grant.timestamp, wait
        )
        ctx = SimpleNamespace(class_id=context.class_id)
        now = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=ctx, primitive="current_time",
        ).canonical_now_utc
        if canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="later_than",
            candidate=open_utc,
            reference=now,
        ).is_later:
            claims_open_on = open_date

    renews_on = None
    period = insurance_coverage.get_coverage_period(context.class_id, grant.entitlement_id)
    if period is not None and period.end_utc is not None:
        renews_on = insurance_coverage.class_local_date(context.class_id, period.end_utc)
    return claims_open_on, renews_on


def _coverage_change(class_id, grant, definition, renews_on, last_covered_day):
    """What happens to this coverage at its boundary, for its card, or None.

    FEAT-STOR-007 §V.A, so the student sees it before the next premium is billed
    (SPEC-ECON-003 §4.4.2): ``moving`` (the teacher's edit takes over at the
    boundary), ``ending`` (the plan was withdrawn and will not renew),
    ``continued`` (already moved: a new entitlement starts at the boundary) or
    ``withdrawn`` (renewal stopped for a retired plan).
    """
    from app.feats.insurance_coverage_renewal_feat import continuation_correlation_id
    from app.models import EntitlementEvent

    follow_on = EntitlementEvent.query.filter_by(
        class_id=class_id,
        target_seat_id=grant.target_seat_id,
        entitlement_type="INSURANCE",
        event_type="GRANTED",
        correlation_id=continuation_correlation_id(grant.entitlement_id),
    ).first()
    if follow_on is not None:
        return SimpleNamespace(
            kind="continued",
            successor=insurance_defs.get_insurance_definition(
                (follow_on.payload or {}).get("policy_uuid"), class_id=class_id
            ),
            on=insurance_coverage.class_local_date(class_id, follow_on.timestamp),
        )
    successor = insurance_defs.get_latest_successor(definition.policy_uuid, class_id=class_id)
    # Only retirement withdraws; a hidden version still renews and continues.
    successor_available = successor is not None and successor.availability_state != insurance_defs.RETIRED
    withdrawn = definition.availability_state == insurance_defs.RETIRED and not successor_available
    if last_covered_day:
        # Renewal stopped. The job stops it only for a withdrawn plan; with a
        # version to move to, the student cancelled (FEAT-OBL-005).
        return SimpleNamespace(kind="withdrawn") if withdrawn else None
    if successor_available:
        from app.services import obligations_service

        cycle = obligations_service.get_latest_bill_cycle(
            insurance_coverage.premium_lineage_ref(grant.entitlement_id)
        )
        bill_at = obligations_service.get_assessment_point(cycle) if cycle is not None else None
        return SimpleNamespace(
            kind="moving",
            successor=successor,
            on=renews_on,
            bill_on=insurance_coverage.class_local_date(class_id, bill_at) if bill_at else None,
        )
    if withdrawn:
        return SimpleNamespace(kind="ending", on=renews_on)
    return None


def _cancel_covers_through(class_id, entitlement_id):
    """The last class-local day of coverage if renewal were stopped now, else None."""
    from app.services import obligations_service

    instant = obligations_service.get_stop_renewal_instant(
        class_id, insurance_coverage.premium_lineage_ref(entitlement_id)
    )
    if instant is None:
        return None
    return obligations_service.last_class_day_before(class_id, instant)


def _last_covered_day(class_id, entitlement_id):
    """The last class-local day of coverage that will not renew, else None.

    Stopping renewal ends the lineage at a termination instant (DOM-OBL-001
    §V.7); coverage runs through the day before it.
    """
    from app.services import obligations_service

    instant = obligations_service.get_termination_instant(
        class_id, insurance_coverage.premium_lineage_ref(entitlement_id)
    )
    if instant is None:
        return None
    return obligations_service.last_class_day_before(class_id, instant)


def _insurance_entitlement_owing_premium(seat_id, class_id, policy_uuid):
    """The seat's insurance entitlement for this policy with an unpaid premium, else None.

    Includes ended coverage: premium debt for periods that began before the end
    survives it (DOM-STORE-001 §VIII.E.1). Oldest grant first.
    """
    from app.models import EntitlementEvent
    from app.services import obligations_service
    from app.services.insurance_coverage_service import premium_lineage_ref

    grants = (
        EntitlementEvent.query.filter_by(
            class_id=class_id,
            target_seat_id=seat_id,
            entitlement_type="INSURANCE",
            event_type="GRANTED",
        )
        .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
        .all()
    )
    for grant in grants:
        if (grant.payload or {}).get("policy_uuid") != policy_uuid:
            continue
        if obligations_service.get_default_payment_target(
            class_id, premium_lineage_ref(grant.entitlement_id)
        ) is not None:
            return grant.entitlement_id
    return None


def _active_insurance_entitlement_id(seat_id, class_id, policy_uuid):
    """Entitlement_id of the seat's ACTIVE coverage for exactly this policy, else None.

    Class-scoped: iterates the seat's GRANTED INSURANCE entitlements in this class,
    matches the immutable `policy_uuid` the grant references, and excludes lineages
    with a terminal (EXPIRED/REVOKED) event. Fails closed by returning None.
    """
    for grant in get_active_entitlements(seat_id, class_id, entitlement_type="INSURANCE"):
        if (grant.payload or {}).get("policy_uuid") != policy_uuid:
            continue
        if get_entitlement_status(grant.entitlement_id, class_id) in ("EXPIRED", "REVOKED"):
            continue
        return grant.entitlement_id
    return None


def _claim_is_pending(class_id, grant, *, now) -> bool:
    """A begun coverage period is not recorded yet, so no claim can be filed (FEAT-STOR-003)."""
    return insurance_coverage.is_reconciliation_pending(
        class_id, insurance_coverage.continuation_chain(class_id, grant), reference_time_utc=now
    )


def _ended_claimable_grants(seat_id, class_id):
    """Ended coverage a claim may still name: one with a missed billing period."""
    from app.models import EntitlementEvent

    ended = []
    for grant in EntitlementEvent.query.filter_by(
        class_id=class_id, target_seat_id=seat_id,
        entitlement_type="INSURANCE", event_type="GRANTED",
    ).order_by(EntitlementEvent.timestamp.asc()):
        if get_entitlement_status(grant.entitlement_id, class_id) not in ("EXPIRED", "REVOKED"):
            continue
        version = insurance_defs.get_insurance_definition(
            (grant.payload or {}).get("policy_uuid"), class_id=class_id
        )
        if version is not None and insurance_coverage.get_claim_allocation(
            class_id, insurance_coverage.continuation_chain(class_id, grant), version
        ).ranges:
            ended.append((grant, version))
    return ended


def _eligible_claim_transactions(seat_id, class_id, entitlement_id, limit=25):
    """Recent money-out transactions a TRANSACTION policy might cover (FEAT validates).

    Pending and approved claims under this coverage reserve their transaction;
    rejected claims release it. The FEAT independently enforces weekly allowance.
    """
    from app.models import InsuranceClaim
    from app.services.insurance_eligibility_contract import (
        TRANSFER_TYPES, OBLIGATION_TYPES, DISALLOWED_TRANSACTION_TYPES,
    )
    from app.services.obligations_service import obligation_related_transaction_ids
    excluded = TRANSFER_TYPES | OBLIGATION_TYPES | DISALLOWED_TRANSACTION_TYPES
    rows = (
        Transaction.query
        .filter(Transaction.seat_id == seat_id, Transaction.class_id == class_id,
                Transaction.amount < 0)
        .order_by(Transaction.timestamp.desc())
        .limit(80)
        .all()
    )
    already_claimed_txn_ids = {
        (claim.claim_basis or {}).get("transaction_id")
        for claim in InsuranceClaim.query.filter_by(
            class_id=class_id, target_seat_id=seat_id, entitlement_id=entitlement_id,
        ).filter(InsuranceClaim.status.in_(["SUBMITTED", "APPROVED"])).all()
    }
    obligation_related = obligation_related_transaction_ids((t.id for t in rows), class_id=class_id)
    return [
        t for t in rows
        if (t.type or "").lower() not in excluded
        and t.id not in obligation_related
        and t.id not in already_claimed_txn_ids
    ][:limit]


@student_bp.route('/insurance/claim/<policy_uuid>', methods=['GET', 'POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def file_claim(policy_uuid):
    """File an insurance claim against coverage the student currently holds."""
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    class_id = context.class_id
    seat_id = context.seat_id
    student_name = (
        context.identity_profile.full_name
        if getattr(context, "identity_profile", None) else ""
    )

    # Fail closed unless the student CURRENTLY holds this exact coverage, or
    # names ended coverage of theirs that a claim may still draw on.
    ended_entitlement_id = request.args.get("entitlement")
    if ended_entitlement_id:
        entitlement_id = next((
            grant.entitlement_id
            for grant, version in _ended_claimable_grants(seat_id, class_id)
            if grant.entitlement_id == ended_entitlement_id and version.policy_uuid == policy_uuid
        ), None)
    else:
        entitlement_id = _active_insurance_entitlement_id(seat_id, class_id, policy_uuid)
    if entitlement_id is None:
        flash("You don't hold active coverage for that policy.", "error")
        return redirect(url_for('student.student_insurance'))

    policy = insurance_defs.get_insurance_definition(policy_uuid, class_id=class_id)
    if policy is None:
        flash("That insurance policy is not available for this class.", "error")
        return redirect(url_for('student.student_insurance'))

    is_transaction_type = policy.insurance_type == "TRANSACTION"
    is_productivity_type = policy.insurance_type == "PRODUCTIVITY"
    claimable = is_transaction_type or is_productivity_type
    form = InsuranceClaimForm()
    if is_transaction_type:
        eligible = _eligible_claim_transactions(seat_id, class_id, entitlement_id)
        from app.services.store.builders import build_claim_transaction_choices
        form.transaction_id.choices = [("", "Select a transaction…")] + build_claim_transaction_choices(
            g.canonical_context, eligible,
        )
    else:
        form.transaction_id.choices = []  # SelectField requires choices even when unused

    def _claim_subject():
        subject = {"policy_claim_type": policy.insurance_type}
        if is_transaction_type:
            tid = form.transaction_id.data
            subject["transaction_id"] = int(tid) if str(tid or "").isdigit() else None
            # The "Briefly describe what happened" field was rendered and
            # submitted but never read here, so it was silently dropped --
            # the admin review page's "Claim Description" was guaranteed blank
            # for every TRANSACTION claim regardless of what the student typed.
            subject["description"] = (form.description.data or "").strip() or None
        else:
            # PRODUCTIVITY: one or more class-local loss-dates, each with hours and
            # the student's own explanation (evidentiary; FEAT-STOR-003 validates).
            dates = request.form.getlist("claim_date")
            hours = request.form.getlist("claim_hours")
            explanations = request.form.getlist("claim_explanation")
            claimed_dates = []
            for idx, day in enumerate(dates):
                if not (day or "").strip():
                    continue
                claimed_dates.append({
                    "date": day.strip(),
                    "hours": (hours[idx] if idx < len(hours) else "").strip(),
                    "explanation": (explanations[idx] if idx < len(explanations) else "").strip(),
                })
            subject["claimed_dates"] = claimed_dates
            subject["additional_information"] = (form.description.data or "").strip() or None
        return subject

    # One rendered form is one submission (FEAT-STOR-003 §XIII). A resubmit carries
    # the same nonce and is answered with the claim it already filed, before form
    # validation, which would refuse it: a claimed transaction leaves the choices.
    # Changed evidence under the same nonce is refused, as the FEAT refuses it.
    from app.services.insurance_claim_service import list_claims_for_entitlement

    claim_nonce = (request.form.get('claim_nonce') or '').strip()[:64] or uuid.uuid4().hex
    claim_key = f"corr_ins-claim:{entitlement_id}:{claim_nonce}"
    filed = None
    if request.method == 'POST' and claimable:
        filed = next((
            claim for claim in list_claims_for_entitlement(
                class_id=class_id, entitlement_id=entitlement_id, target_seat_id=seat_id,
            )
            if claim.correlation_id == claim_key
        ), None)
    if filed is not None and filed.claim_basis == _claim_subject():
        flash("Insurance claim submitted.", "success")
        return redirect(url_for("student.student_insurance"))
    if filed is not None:
        flash("This form was already used for a different claim. Please start a new claim.", "error")
    elif claimable and form.validate_on_submit():
        claim_subject = _claim_subject()
        result = submit_insurance_claim(
            entitlement_id=entitlement_id,
            canonical_context=context,
            claim_subject=claim_subject,
            correlation_id=claim_key,
            idempotency_key=claim_key,
        )
        if result.success:
            flash("Insurance claim submitted.", "success")
            return redirect(url_for("student.student_insurance"))
        flash(result.error_message or "Your claim could not be submitted.", "error")

    policy_view = SimpleNamespace(
        policy_uuid=policy_uuid,
        title=policy.title or "Insurance policy",
        description=policy.description or "",
        insurance_type=policy.insurance_type,
        premium=policy.premium,
        charge_frequency=policy.charge_frequency,
        reimbursement_percentage=policy.reimbursement_percentage,
        payout_multiple=policy.payout_multiple,
        claim_window_days=policy.claim_window_days,
    )
    prior_claims = build_insurance_claim_rows(
        context,
        _list_insurance_claims(class_id=class_id, target_seat_id=seat_id, entitlement_id=entitlement_id),
    )
    grant = insurance_coverage.get_insurance_grant(class_id, entitlement_id)
    claim_pending = _claim_is_pending(
        class_id, grant,
        now=canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="current_time",
        ).canonical_now_utc,
    )
    from app.feats.insurance_claim_feat import RECONCILIATION_PENDING_MESSAGE

    return render_template(
        'student_file_claim.html',
        pending_message=RECONCILIATION_PENDING_MESSAGE if claim_pending else None,
        claim_action=url_for(
            'student.file_claim', policy_uuid=policy_uuid, entitlement=ended_entitlement_id or None,
        ),
        student=student_name,
        policy=policy_view,
        form=form,
        is_transaction_type=is_transaction_type,
        is_productivity_type=is_productivity_type,
        claimable=claimable,
        prior_claims=prior_claims,
        claim_date_max=build_claim_date_max(context),
        claim_nonce=uuid.uuid4().hex,
    )


@student_bp.route('/insurance/policy/<policy_uuid>')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def view_policy(policy_uuid):
    """View policy details and claims history."""
    from app.services.insurance_policy_service import normalize_insurance_type
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    student_name = (
        context.identity_profile.full_name
        if getattr(context, "identity_profile", None) else ""
    )
    policy = insurance_defs.get_insurance_definition(policy_uuid, class_id=context.class_id)
    if policy is None:
        flash("That insurance policy is not available for this class.", "error")
        return redirect(url_for('student.student_insurance'))
    active_entitlements = _list_available_insurance_entitlements(
        target_seat_id=context.seat_id,
        class_id=context.class_id,
        policy_uuid=policy_uuid,
    )
    entitlement = active_entitlements[0] if active_entitlements else None
    if entitlement is None:
        flash("You do not have an active insurance entitlement for this policy.", "warning")
    placeholder_policy = SimpleNamespace(
        id=policy.policy_uuid,
        title=policy.title or "Insurance policy",
        description=policy.description or "",
        premium=policy.premium,
        charge_frequency=policy.charge_frequency,
        waiting_period_days=int(policy.waiting_period_days or 0),
        max_claims_count=policy.claims_per_week_equivalent,
        claim_type=normalize_insurance_type(policy.insurance_type),
        autopay=True,
        auto_cancel_nonpay_days=policy.cancel_after_days,
        entitlement_item_id=policy.policy_uuid,
        payload={},
    )
    purchase_date = None
    coverage_start_date = None
    # Derived from the Obligations read every render (DOM-STORE-001 §VIII.E.1);
    # never a cached payment flag (FEAT-STOR-007 §X).
    premiums_current = False
    next_payment_due = None
    covered_through = None
    if entitlement is not None:
        premiums_current = insurance_coverage.are_premiums_current(
            context.class_id, entitlement.entitlement_id
        )
        current_period = insurance_coverage.get_coverage_period(
            context.class_id, entitlement.entitlement_id
        )
        next_payment_due = current_period.end_utc if current_period else None
        if next_payment_due is not None:
            # The period is [start, end): its last covered day is the day before
            # the coverage boundary (FEAT-STOR-007 terminology).
            from app.services import obligations_service as _obl
            covered_through = _obl.last_class_day_before(context.class_id, next_payment_due)
        purchase_date = entitlement.timestamp
        _, coverage_start_date = coverage_effective_start_utc(
            context,
            purchase_date,
            waiting_period_days(placeholder_policy, entitlement),
        )
    enrollment = SimpleNamespace(
        id=policy_uuid,
        policy=placeholder_policy,
        contract_title=placeholder_policy.title,
        contract_description=placeholder_policy.description,
        purchase_date=purchase_date,
        coverage_start_date=coverage_start_date,
        premiums_current=premiums_current,
        status="active" if entitlement is not None else "inactive",
        next_payment_due=next_payment_due,
        covered_through=covered_through,
        **build_policy_enrollment_dates_display(
            context,
            purchase_date=purchase_date,
            coverage_start_date=coverage_start_date,
            covered_through=covered_through,
        ),
        # None when the product has no filing deadline (productivity, non-monetary).
        contract_claim_time_limit_days=(
            int(policy.claim_window_days) if policy.claim_window_days is not None else None
        ),
        # The only monetary ceiling is per coverage period: premium × payout multiple.
        contract_period_payout_cap=(
            policy.premium * policy.payout_multiple
            if policy.premium is not None and policy.payout_multiple is not None else None
        ),
        contract_max_claims_count=(
            policy.claimable_dates_per_week_equivalent
            if normalize_insurance_type(policy.insurance_type) == "PRODUCTIVITY"
            else policy.claims_per_week_equivalent
        ),
        contract_allowance_unit=(
            "claimable dates"
            if normalize_insurance_type(policy.insurance_type) == "PRODUCTIVITY" else "claims"
        ),
    )
    from app.services.store.builders import build_waived_periods

    return render_template(
        'student_view_policy.html',
        waived_periods=(
            build_waived_periods(context, entitlement.entitlement_id) if entitlement is not None else []
        ),
        student=student_name,
        enrollment=enrollment,
        claims=build_insurance_claim_rows(
            context,
            _list_insurance_claims(
                class_id=context.class_id,
                target_seat_id=context.seat_id,
                entitlement_id=getattr(entitlement, "entitlement_id", None),
            ),
        ),
    )


# -------------------- SHOPPING --------------------

@student_bp.route('/shop')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def shop():
    """Student shop - browse and purchase items."""
    # CRITICAL FIX v2: Get full class context
    context = resolve_canonical_context()
    # Check if store feature is enabled
    if not is_feature_enabled('store', context):
        abort(404)

    seat = get_current_seat(context)
    class_id = get_current_class_id(context)

    if not context:
        flash("No class selected. Please select a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    if not class_id:
        class_id = context.class_id

    now_db = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="current_time",
    ).canonical_now_utc
    # Only IN_USE versions are sellable, and the partial unique index
    # guarantees at most one per lineage — so this cannot show a student two
    # prices for the same product. A grant-only product is not purchasable
    # and is never offered here (SPEC-STORE-001 §IV.D, §V.A), and a future
    # start date gates sellability at read time (§IV.C).
    items_query = StoreProduct.query.filter(
        StoreProduct.class_id == class_id,
        StoreProduct.availability_state == store_service.IN_USE,
        StoreProduct.direct_purchase_allowed.is_(True),
        or_(
            StoreProduct.activation_at == None,
            StoreProduct.activation_at <= now_db,
        ),
        or_(
            StoreProduct.auto_delist_date == None,
            StoreProduct.auto_delist_date > now_db,
        ),
    )
    items = [
        item for item in items_query.order_by(StoreProduct.name).all()
        if store_service.is_product_visible_to_seat(item.product_lineage_uuid, seat.id)
    ]

    # My Items lists what the student can still use or is waiting on. It read
    # the event history, so a used item showed as two cards, finished items
    # piled up, and anything older than the newest 100 events fell off.
    entitlements = []
    seen_lineages = set()
    product_by_key = _resolve_entitlement_products(class_id)
    # Insurance is governed by InsurancePolicy and hall passes have their own
    # panel (#1705); neither is rendered as a store item here. Finished items
    # are dropped in one query, so status is derived only for what is held.
    grants = [
        grant for grant in get_active_entitlements(seat_id=seat.id, class_id=class_id)
        if grant.entitlement_type not in ("INSURANCE", "HALL_PASS")
    ]
    ended = ended_entitlement_ids(class_id, [grant.entitlement_id for grant in grants])
    grants = sorted(
        (grant for grant in grants if grant.entitlement_id not in ended),
        key=lambda grant: grant.timestamp, reverse=True,
    )
    for grant in grants:
        if grant.entitlement_id in seen_lineages:
            continue
        seen_lineages.add(grant.entitlement_id)
        status = derive_display_status(grant.entitlement_id)
        if status not in ("purchased", "processing"):
            continue
        item = _product_for_entitlement(product_by_key, {
            "policy_uuid": (grant.payload or {}).get("policy_uuid"),
            "product_id": grant.product_id,
        })
        if item is None:
            continue
        entitlements.append(SimpleNamespace(
            id=grant.entitlement_id,
            seat_id=seat.id,
            class_id=class_id,
            store_item=item,
            status=status,
            purchase_date=grant.timestamp,
            expiry_date=entitlement_expires_at(grant),
        ))

    # Check if student has paid rent this month using canonical rent settings only.
    from app.models import RentSettings
    has_paid_rent = False
    rent_item_types_by_lineage = {}

    # v2: scope is class_id + seat_id from canonical context (INV-ARC-019)
    if class_id and context:
        seat_id = context.seat_id
        rent_settings = get_rent_settings_for_context(context)
        if rent_settings:
            # Paid (not waived) for the rent period in effect now, as Obligations
            # derives it (DOM-OBL-001 §VIII); a billed future period does not count.
            if seat_id:
                from app.services.obligations_service import get_seat_current_period_state
                period_state = get_seat_current_period_state(class_id, f"rent:{class_id}", seat_id)
                has_paid_rent = bool(
                    period_state and period_state.is_satisfied and not period_state.is_waived
                )

            # Which products this class's rent currently grants on payment.
            # Read from the rent policy, not from the products themselves, so a
            # mid-cycle change to the linked set cannot alter what the student
            # is looking at right now.
            for benefit in rent_settings.get_satisfaction_benefit_grants():
                lineage = benefit.get("product_lineage_uuid")
                if lineage:
                    rent_item_types_by_lineage.setdefault(lineage, set()).add('privilege')

    # Units the student actually holds, per product. Derived by counting
    # non-terminal PERK grants — never predicted from configuration, so the
    # badge cannot promise a perk that was never granted.
    rent_free_entitlement_counts = {}
    if seat:
        active_entitlements = get_active_entitlements(seat_id=seat.id, class_id=class_id)
        for entitlement in active_entitlements:
            if entitlement.product_id and entitlement.acquisition_type == "PERK":
                rent_free_entitlement_counts[entitlement.product_id] = (
                    rent_free_entitlement_counts.get(entitlement.product_id, 0) + 1
                )

    # Calculate class size for collective goals (count unique students in this class)
    class_size = collective_goals.count_class_size(class_id) if class_id else 0

    # Phase 1: Build collective progress view models (eliminates template-level calculations)
    collective_progress_by_item = {}
    collective_items = [item for item in items if item.item_type == 'collective']
    # Progress is counted over the lineage, so a teacher who edits a collective
    # item mid-drive does not reset the class back to zero. The count itself
    # comes from the shared authority so this bar, the teacher's bar, and the
    # expiry sweep cannot disagree about whether the goal was met.
    collective_lineages = [item.product_lineage_uuid for item in collective_items]
    if collective_lineages and class_id:
        progress_counts = collective_goals.count_goal_participants(
            class_id, collective_lineages
        )
        goal_outcomes = collective_goals.goal_outcomes(class_id, collective_lineages)

        for item in collective_items:
            lineage = item.product_lineage_uuid
            collective_progress_by_item[lineage] = build_collective_progress_view(
                item=item,
                purchase_count=progress_counts.get(lineage, 0),
                class_size=class_size,
                goal_met=collective_goals.GOAL_MET in goal_outcomes.get(lineage, ())
                and collective_goals.GOAL_REVERSED not in goal_outcomes[lineage],
            )

    # Remaining stock for every listed product, in one grouped query rather
    # than one per card.
    sold_by_lineage = store_service.units_sold_by_lineage(
        class_id, [item.product_lineage_uuid for item in items]
    )

    # What a purchase may spend: checking, plus savings when overdraft protection
    # is on. The purchase command applies the same test (SPEC-ECON-003
    # §4.5.1.1A: protection covers a shortfall only in full), so this quote and
    # the server cannot disagree; the server stays the gate.
    from app.services.class_configuration_query_service import get_banking_directive
    from app.services.entitlement_service import get_active_holding_quantities
    checking_available, savings_available = get_available_balances(context.seat_id, class_id)
    spendable = checking_available + (
        savings_available if get_banking_directive(class_id).protection_enabled else 0
    )
    # One query for every collective product on the page, not one per card.
    joined_collective_lineages = set(get_active_holding_quantities(
        class_id=class_id, seat_id=context.seat_id,
        product_lineage_uuids=[item.product_lineage_uuid for item in collective_items],
    ))

    # Phase 1: Build store item card view models (eliminates template-level rent logic)
    store_item_views = []
    for item in items:
        remaining = None
        if item.inventory_total is not None:
            remaining = max(
                0, item.inventory_total - sold_by_lineage.get(item.product_lineage_uuid, 0)
            )
        view = build_store_item_card_view(
            item=item,
            class_id=class_id,
            has_paid_rent=has_paid_rent,
            rent_item_types_by_lineage=rent_item_types_by_lineage,
            rent_free_entitlement_counts=rent_free_entitlement_counts,
            collective_progress_by_item=collective_progress_by_item,
            stock_remaining=remaining,
            has_joined_collective_goal=item.product_lineage_uuid in joined_collective_lineages,
        )
        store_item_views.append(view)

    # Phase 1: Build entitlement card view models (eliminates ORM traversals and date formatting)
    entitlement_views = []
    for entitlement in entitlements:
        # Convert the SimpleNamespace entitlement to an EntitlementEvent for builder
        # (Legacy bridge: construct minimal EntitlementEvent-like data)
        view = build_entitlement_card_view(
            entitlement=entitlement,
            class_id=class_id,
        )
        entitlement_views.append(view)

    current_block = seat.class_economy.section.strip().upper() if seat and seat.class_economy and seat.class_economy.section else ""
    student_display_name = (
        seat.identity_profile.full_name
        if seat and seat.identity_profile
        else ""
    )
    student_display = SimpleNamespace(full_name=student_display_name)

    return render_template(
        'student_shop.html',
        student=student_display,
        items=store_item_views,
        entitlements=entitlement_views,
        class_size=class_size,
        current_block=current_block,
        spendable_amount=f"{max(spendable, 0):.2f}",
    )


# -------------------- RENT --------------------


@student_bp.route('/rent')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def rent():
    """View rent status and payment history (canonical obligation events).

    Per DOM-OBL-001, MAP-UI-001, and MAP-UI-002:
    - Uses generic StudentObligationView builder (works for any obligation_type)
    - Canonical context provides authority (seat_id, class_id)
    - Temporal context provides time interpretation
    - View model contains all aggregation and derivation logic
    - Template receives only the view model, no raw queries
    """
    # Rent is reachable while enabled, and while the seat still has rent to
    # view or pay after it is disabled (DOM-OBL-001 §IX.16).
    # Canonical context (MAP-UI-002 requirement)
    context = resolve_canonical_context()
    if not is_feature_enabled('rent', context) and not _has_surviving_rent_state(context):
        abort(404)

    if not context:
        flash("No class selected. Please choose a class to continue.", "error")
        return redirect(url_for('student.dashboard'))

    seat_id = context.seat_id
    class_id = context.class_id
    if not seat_id or not class_id:
        flash("No seat assigned in this class.", "error")
        return redirect(url_for('student.dashboard'))

    # Get rent settings (Class Configuration authority)
    settings = get_rent_settings_for_context(context)
    if not settings:
        flash("Rent system is currently disabled.", "info")
        return redirect(url_for('student.dashboard'))

    # Get identity display context (MAP-UI-002)
    from app.models import Seat
    student_seat = db.session.get(Seat, seat_id)
    # Derive the current block from the canonical class context, matching the payment route.
    current_block = (student_seat.class_economy.section or '').strip().upper() if student_seat and student_seat.class_economy else ''
    if not current_block:
        current_block = (getattr(settings, 'block', '') or 'A').strip().upper()

    # Build view model from generic obligation service primitives
    from app.services.obligation_view_model import (
        build_empty_student_obligation_view,
        build_student_obligation_view,
        build_student_rent_page_view,
    )

    view = build_student_obligation_view(
        seat_id=seat_id,
        class_id=class_id,
        obligation_type='RENT',
        current_block=current_block,
    )
    if view is None:
        # No bill yet (rent just switched on, or the seat is newly claimed): show
        # the class's rent terms and the first due date still ahead, not zeros.
        upcoming_due = None
        if settings is not None and settings.first_rent_due_date is not None:
            rent_ctx = SimpleNamespace(class_id=class_id)
            first_due = settings.first_rent_due_date
            if canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION,
                canonical_execution_context=rent_ctx,
                primitive="later_than",
                candidate=first_due,
                reference=canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION, canonical_execution_context=rent_ctx, primitive="current_time",
                ).canonical_now_utc,
            ).is_later:
                upcoming_due = first_due
        view = build_empty_student_obligation_view(
            seat_id=seat_id,
            class_id=class_id,
            obligation_type='RENT',
            current_block=current_block,
            rent_settings=settings,
            upcoming_due_date=upcoming_due,
        )

    checking_balance, savings_balance = get_available_balances(seat_id, class_id)

    # Get temporal context for display
    class _TemporalContext:
        def __init__(self, class_id: str):
            self.class_id = class_id

    ctx = _TemporalContext(class_id=class_id)
    now_eval = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_time",
    )
    now_utc = now_eval.canonical_now_utc

    # Per-render command nonce for the pay form: identifies the payment command so
    # a resubmit of THIS rendered form replays idempotently (same nonce), while a
    # fresh render mints a new command. Never derived from prior-payment counting.
    import uuid
    payment_nonce = uuid.uuid4().hex

    # Phase 6-7 VERIFIED: Render template with ONLY view model fields
    # No raw variables passed; all template access via view.* namespace.
    # `feature_settings` is deliberately NOT passed: the inject_feature_settings
    # context processor supplies it, and an explicit kwarg would take precedence
    # over the processor (Flask update_template_context re-applies the caller's
    # values last).
    return render_template(
        'student_rent.html',
        view=build_student_rent_page_view(view),
        checking_balance=checking_balance,
        savings_balance=savings_balance,
        payment_nonce=payment_nonce,
    )


@student_bp.route('/rent/pay/<period>', methods=['POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
def rent_pay(period):
    """Satisfy the student's outstanding rent obligation via the canonical FEAT.

    Per FEAT-OBL-001 (rent_payment_feat), a single PAYMENT satisfies the full
    assessed amount for one obligation (one PAYMENT per correlation). This route
    resolves the seat's outstanding rent assessment (the correlation posted by
    the pay form, validated against the seat's own outstanding set) and delegates
    the entire atomic Ledger + PAYMENT + PERK-grant transaction to the FEAT.

    The route opens no FEAT envelope of its own. ``execute_rent_bill_payment``
    carries ``@requires_feat_context("FEAT-OBL-001")``, so a route-level
    decorator here would make the payment nest inside it and raise
    ``FEATContextError`` — exactly one FEAT executes per request
    (INV-ARC-000 §VIII.2, INV-ARC-021 §V.2), and it is the FEAT's own. The
    route's remaining work is resolution and validation: reads only.
    """
    context = resolve_canonical_context()
    if not context:
        flash("No class selected. Please choose a class to continue.", "error")
        return redirect(url_for('student.dashboard'))
    class_id = context.class_id
    seat_id = context.seat_id
    if not class_id or not seat_id:
        flash("No seat assigned in this class.", "error")
        return redirect(url_for('student.dashboard'))

    from app.models import Seat
    seat = db.session.get(Seat, seat_id)
    if not seat:
        flash("No seat assigned in this class.", "error")
        return redirect(url_for('student.dashboard'))

    settings = get_rent_settings_for_context(context)
    if not settings:
        current_app.logger.info("rent_pay exit: rent settings missing or disabled")
        flash("Rent system is currently disabled.", "error")
        return redirect(url_for('student.dashboard'))

    # Resolve the seat's rent assessments (chronological order). Each rent
    # assessment anchors a BILL — the rent principal plus the late fees that arose
    # from it (linked by source_correlation_id). The student pays the bill as one
    # lineage; the FEAT settles rent-first then its late fees.
    from app.services.obligation_view_model import get_rent_assessments_for_seat_class

    assessments = get_rent_assessments_for_seat_class(seat_id, class_id)
    if not assessments:
        flash("You have no rent to pay right now.", "info")
        return redirect(url_for('student.rent'))

    # Prefer the bill (rent correlation) posted by the pay form; validate it is
    # one of this seat's rent obligations. With no selection, pay the OLDEST bill
    # that still has a balance (DOM-OBL-001 §VIII default payment target) — never
    # the latest, which under advance assessment may be next period's bill while
    # an older one is still owed. A late fee points at the rent bill it arose from.
    posted_correlation = (request.form.get('correlation_id') or '').strip()
    if posted_correlation:
        target = next(
            (a for a in assessments if a.correlation_id == posted_correlation),
            None,
        )
        if target is None:
            flash("That rent bill is no longer available.", "info")
            return redirect(url_for('student.rent'))
        correlation_id = target.correlation_id
    else:
        from app.services.obligations_service import get_default_payment_target

        candidates = [
            state
            for state in (
                get_default_payment_target(class_id, f"rent:{class_id}:{seat_id}"),
                get_default_payment_target(class_id, f"rent:{class_id}:{seat_id}:late"),
            )
            if state is not None
        ]
        if not candidates:
            flash("You have no rent to pay right now.", "info")
            return redirect(url_for('student.rent'))
        oldest = min(candidates, key=lambda st: st.due_at)
        if oldest.obligation_type == 'LATE_FEE':
            from app.services.obligations_service import get_assessment_for_correlation

            fee = get_assessment_for_correlation(oldest.correlation_id)
            correlation_id = fee.source_correlation_id or oldest.correlation_id
        else:
            correlation_id = oldest.correlation_id

    # Command-owned idempotency: the pay form carries a per-render nonce that
    # identifies THIS payment command. It is stable across a resubmit of the same
    # rendered form (double-click / back-button replay → same nonce → idempotent),
    # while a freshly rendered form yields a new nonce (a distinct command). We do
    # NOT derive idempotency by counting prior payments. Absent a posted nonce we
    # mint one for this single request so the ledger write is still keyed.
    import uuid
    posted_nonce = (request.form.get('payment_nonce') or '').strip()
    command_nonce = posted_nonce or uuid.uuid4().hex
    idempotency_key = f"rent-pay:{correlation_id}:{command_nonce}"

    # Optional partial payment amount (lawful only when the class enables it; the
    # FEAT enforces that). Absent/blank → settle the full remaining principal.
    payment_amount = None
    raw_amount = (request.form.get('payment_amount') or '').strip()
    if raw_amount:
        try:
            payment_amount = Decimal(raw_amount)
        except (InvalidOperation, ValueError):
            flash("Enter a valid payment amount.", "error")
            return redirect(url_for('student.rent'))

    current_app.logger.info(
        "rent_pay dispatch: correlation_id=%s",
        loggable_token(correlation_id),
    )

    # Delegate the whole atomic transaction to the canonical FEAT. This settles
    # the bill as one lineage (rent principal + its late fees), applying payment
    # rent-first then late fees oldest-first.
    result = execute_rent_bill_payment(
        class_id,
        seat_id,
        correlation_id,
        idempotency_key=idempotency_key,
        payment_amount=payment_amount,
    )

    if not result.success:
        if result.error_code == "INSUFFICIENT_FUNDS":
            flash(result.error_message or "Insufficient funds to pay this bill.", "error")
        else:
            current_app.logger.info(
                "rent_pay FEAT error: code=%s correlation_id=%s",
                result.error_code,
                loggable_token(correlation_id),
            )
            flash(result.error_message or "Rent payment could not be completed.", "error")
        return redirect(url_for('student.rent'))

    if result.amount_paid <= Decimal("0.00") and result.fully_paid:
        flash("This rent bill has already been settled.", "info")
        return redirect(url_for('student.rent'))

    msg = f"Payment of ${result.amount_paid:.2f} successful!"
    if result.passes_awarded > 0:
        msg += f" You received {result.passes_awarded} hall passes!"
    if not result.fully_paid:
        msg += f" ${result.remaining_after:.2f} remains on this bill."
    flash(msg, "success")
    return redirect(url_for('student.rent'))


# -------------------- AUTHENTICATION --------------------

@student_bp.route('/login', methods=['GET', 'POST'])
# Audit O1: this address-keyed limit counted GET page loads together with
# POST attempts, and a school NAT shares one address across every student
# in the building, so 30 page loads plus 30 attempts exhausted the whole
# school's budget at the 61st request. Scoping to POST frees it from GETs;
# the per-identity limit below is what actually bounds repeated guessing
# against ONE account, independent of how many classmates share the address.
@limiter.limit("60 per minute", methods=["POST"])
@limiter.limit("10 per minute", key_func=student_login_identity_limit_key, methods=["POST"])
def login():
    """Student login with username and passphrase.

    Only a submission runs inside FEAT-IDEN-001; rendering the form must not
    open a FEAT, which commits on exit (INV-ARC-007: GET must be pure).
    """
    form = StudentLoginForm()
    if form.validate_on_submit():
        return _complete_student_login(form)

    # Always display CTA to claim/create account for first-time users
    setup_cta = True
    return render_template('student_login.html', setup_cta=setup_cta, form=form)


@requires_feat_context("FEAT-IDEN-009", key_per_call=True)
def _complete_student_login(form):
    """The validated login submission: authenticate and establish the session."""
    is_json = request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"

    # Verify Turnstile token
    turnstile_token = request.form.get('cf-turnstile-response')
    if not verify_turnstile_token(turnstile_token, get_real_ip()):
        current_app.logger.warning(f"Turnstile verification failed for student login attempt")
        if is_json:
            return jsonify(status="error", message="CAPTCHA verification failed. Please try again."), 403
        flash("CAPTCHA verification failed. Please try again.", "error")
        return redirect(url_for('student.login', next=request.args.get('next')))

    username = form.username.data.strip()
    passphrase = form.passphrase.data.strip()

    user = find_canonical_user_by_auth_username(username, expected_role="student")

    try:
        passphrase_valid = bool(user and verify_password(passphrase, user.passphrase_hash or ''))
        has_claimed_seat = False
        if passphrase_valid:
            has_claimed_seat = Seat.query.filter(
                Seat.user_id == user.id,
                Seat.role == "student",
                Seat.claimed_at.isnot(None),
            ).count() > 0

        if not passphrase_valid or not has_claimed_seat:
            if is_json:
                return jsonify(status="error", message="Invalid credentials"), 401
            flash("Invalid credentials", "error")
            return redirect(url_for('student.login', next=request.args.get('next')))

    except Exception as e:
        db.session.rollback()
        current_app.logger.error("Error during student login authentication")
        if is_json:
            return jsonify(status="error", message="An error occurred during login. Please try again."), 500
        flash("An error occurred during login. Please try again.", "error")
        return redirect(url_for('student.login'))

    # --- Establish canonical session ---
    # Clear old student-specific session keys without wiping the CSRF token.
    _reset_student_login_session()
    session.pop('onboarding_seat_ref', None)
    session.pop('onboarding_claim_generation', None)
    session.pop('onboarding_user_ref', None)
    session.pop('recovery_setup_authorization', None)
    session.pop('generated_username', None)
    clear_teacher_display_name_cache()

    linked_user = user

    # Find all classes this user has claimed seats in.
    seat_options = _get_identity_bound_seat_options(linked_user.id)
    if not seat_options:
        return _student_login_hard_fail(
            student_id=linked_user.id,
            reason="login has no valid class seats.",
            is_json=is_json,
        )

    # Restore the user's previously-selected class if still valid.
    persisted_class_id = getattr(linked_user, "last_active_class_id", None)
    valid_persisted_selection = None
    if persisted_class_id:
        valid_persisted_selection = next(
            (item for item in seat_options if item["class_id"] == persisted_class_id),
            None,
        )
        if valid_persisted_selection is None:
            current_app.logger.error(
                "TLCP-INVARIANT-VIOLATION: login has invalid persisted class %s.",
                class_log_ref(persisted_class_id),
                extra={
                    "actor_type": "student",
                    "actor_public_id": "-",
                    "class_public_id": "-",
                    "error_class": "InvariantViolation",
                    "correlation_version": "v1",
                },
            )

    from app.services.identity_service import clear_student_class_fields, lock_principal, lock_session_target

    # The provisional credential and membership reads choose a lock set only.
    # A classless login never acquires a Seat lock after locking the student.
    expected_lookup, expected_hash = linked_user.username_lookup_hash, linked_user.passphrase_hash
    if valid_persisted_selection is None:
        linked_user = lock_principal(linked_user.id, "student")
    else:
        linked_user = lock_session_target(
            linked_user.id, role="student", class_id=persisted_class_id,
            seat_id=valid_persisted_selection["seat_id"],
        )
    if (linked_user is None or linked_user.username_lookup_hash != expected_lookup
            or linked_user.passphrase_hash != expected_hash
            or linked_user.last_active_class_id != persisted_class_id
            or not Seat.query.filter_by(user_id=linked_user.id, role="student")
            .filter(Seat.claimed_at.isnot(None)).first()):
        if is_json:
            return jsonify(status="error", message="Invalid credentials"), 401
        flash("Invalid credentials", "error")
        return redirect(url_for("student.login"))

    if valid_persisted_selection is None:
        clear_student_class_fields(linked_user)
        # No valid class selection — establish a class-less session and send
        # to the class selector. The surrounding FEAT-IDEN-009 context owns
        # the transaction boundary (identity_service.establish_student_session_fields
        # owns the row write).
        establish_student_session(linked_user)
        return redirect(url_for('student.select_class_context'))

    establish_student_session(
        linked_user, class_id=persisted_class_id, seat_id=valid_persisted_selection["seat_id"],
    )

    _prime_seat_teacher_display_name_cache(linked_user.id)

    if is_json:
        return jsonify(status="success", message="Login successful")

    next_url = request.args.get('next')
    if not is_safe_url(next_url):
        return redirect(url_for('student.dashboard'))
    return redirect(next_url or url_for('student.dashboard'))  # nosec # Safe: validated by is_safe_url()


@student_bp.route('/select-class-context', methods=['GET', 'POST'])
def select_class_context():
    """Explicit class-selection gate when no durable class context exists.

    Not decorated with @login_required because that decorator calls
    resolve_canonical_context(), which raises ContextInvariantViolation when
    last_active_class_id is None — which is exactly the state this route is
    designed to repair. Session authentication is verified via the request's
    principal context and the before_request nonce hook.
    """
    principal = getattr(g, "principal_context", None)
    linked_user = get_current_user(principal)
    if not linked_user:
        return redirect(url_for('student.login'))

    seat_options = _get_identity_bound_seat_options(linked_user.id)
    if not seat_options:
        current_app.logger.critical(
            "P0 INCIDENT: a signed-in student has no surviving seats during class-context gate.",
        )
        session.clear()
        flash("Account scope incident detected. Contact support immediately.", "error")
        return redirect(url_for('student.login'))

    if request.method == 'POST':
        selected_class_id = (request.form.get('class_id') or '').strip()
        allowed_class_ids = {item["class_id"] for item in seat_options}
        if selected_class_id not in allowed_class_ids:
            return _student_login_hard_fail(
                student_id=linked_user.id,
                reason=f"selected invalid class {class_log_ref(selected_class_id)} during class-context switch.",
                is_json=False,
                status_code=302,
            )

        selected_seat = Seat.query.filter(
            Seat.user_id == linked_user.id,
            Seat.class_id == selected_class_id,
            Seat.claimed_at.isnot(None),
        ).first()
        if selected_seat is None:
            return _student_login_hard_fail(
                student_id=linked_user.id,
                reason=f"selected class {class_log_ref(selected_class_id)} but seat context failed to resolve.",
                is_json=False,
                status_code=302,
            )

        # Update canonical DB pointers so resolve_canonical_context() succeeds on next request.
        from app.auth import switch_student_session_context
        with FEATContext(
            "FEAT-IDEN-009",
            idempotency_key=f"feat:iden:select-class-context:{linked_user.id}:{selected_class_id}",
        ):
            switch_student_session_context(
                selected_seat,
                principal=principal,
                class_id=selected_class_id,
                seat_id=selected_seat.id,
                previous_class_id=getattr(getattr(g, "canonical_context", None), "class_id", None),
            )

        return redirect(url_for('student.dashboard'))

    from app.services.identity.builders import build_student_class_selection_view
    student_name = getattr(linked_user, 'display_username', None) or ""
    class_selection_view = build_student_class_selection_view(student_name, seat_options)
    return render_template(
        'student_select_class_context.html',
        class_selection_view=class_selection_view,
    )


@student_bp.route('/logout', methods=['POST'])
@limiter.exempt
def logout():
    """Student logout.

    POST only (CSRF-checked); a GET cannot end a sign-in (INV-ARC-007). Not
    behind login_required: signing out is not class-scoped, so a student with
    no active class can still do it (DOM-IDEN-006 §IX).
    """
    end_signed_in_session()
    flash("You've been logged out.")
    return redirect(url_for('student.login'))


@student_bp.route('/switch-class/<class_public_id>', methods=['POST'])
@login_required
@limiter.limit("30 per minute", key_func=student_seat_limit_key)
@requires_feat_context("FEAT-IDEN-009", key_per_call=True)
def switch_class(class_public_id):
    """Switch to a different class. The URL carries the class's public id
    (DOM-OPS-001 §7: an internal class_id never appears in a URL); it resolves
    to class_id here, and authority is checked against that."""
    from app.models import Seat

    context = resolve_canonical_context()
    student = _get_canonical_student_from_context(context)
    class_id = db.session.query(ClassEconomy.class_id).filter_by(class_public_id=class_public_id).scalar()
    if class_id is None:
        return jsonify(status="error", message="You don't have access to that class."), 403
    try:
        resolved_switch = resolve_student_class_switch_scope(actor=student, class_id=class_id)
        access_policy_service.assert_can_switch_class(resolved_switch.scope)
    except (AccessScopeDenied, access_policy_service.AccessPolicyDenied) as exc:
        return jsonify(status="error", message="You don't have access to that class."), 403
    seat = db.session.get(Seat, resolved_switch.seat_id)
    if seat is None:
        return jsonify(status="error", message="You don't have access to that class."), 403

    # Use canonical session context switch (Logs: SESSION-CONTEXT-SWITCH)
    from app.auth import switch_student_session_context
    from werkzeug.exceptions import Forbidden
    try:
        switch_student_session_context(
            student,
            principal=getattr(g, "principal_context", None),
            class_id=resolved_switch.scope.class_id,
            seat_id=seat.id,
            previous_class_id=context.class_id,
        )
    except Forbidden:
        return jsonify(status="error", message="You don't have access to that class."), 403

    # Get teacher name for response
    teacher_cache = get_teacher_display_name_cache()
    teacher_name = teacher_cache.get(str(resolved_switch.scope.user_id))
    if not teacher_name:
        teacher_name = "Teacher"

    # Get block/period info
    block_display = f"Block {seat.class_economy.section.upper()}" if seat and seat.class_economy and seat.class_economy.section else "Unknown Block"

    return jsonify(
        status="success",
        message=f"Switched to {teacher_name}'s class ({block_display})",
        teacher_name=teacher_name,
        block=seat.class_economy.section if seat and seat.class_economy else None,
        # A page open in the old class (a policy, a bill) may not exist in the new
        # one, so switching always lands on the new class's dashboard.
        redirect_url=url_for('student.dashboard'),
    )


# -------------------- SETUP COMPLETE --------------------
    # Note: This route is not prefixed with /student.

@student_bp.route('/setup-complete')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def setup_complete():
    """Setup completion confirmation page."""
    student = _get_canonical_student_from_context(resolve_canonical_context())
    _ip = student.identity_profile if hasattr(student, 'identity_profile') else None
    return render_template('student_setup_complete.html', student_name=(_ip.first_name if _ip else ""))


# -------------------- HELP AND SUPPORT - ISSUE RESOLUTION SYSTEM --------------------

@student_bp.route('/help-support', methods=['GET'])
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def help_support():
    """Show the student help and support page with issue tracking."""
    class_context = resolve_canonical_context()
    student = db.session.get(Seat, class_context.seat_id) if class_context and getattr(class_context, "seat_id", None) else None

    if not class_context or not student:
        flash("Please select a class first.", "warning")
        return redirect(url_for('student.dashboard'))

    from app.feats.support_lifecycle import requester_issues
    from app.services.support.builders import requester_view

    history_page = requester_issues(class_context, "student").order_by(
        Issue.submitted_at.desc(), Issue.id.desc(),
    ).paginate(page=request.args.get("page", 1, type=int), per_page=20)
    displays = build_issue_submitted_displays(class_context, history_page.items)
    my_issues = [
        {**requester_view(issue, "student"), "submitted_display": displays[issue.id]}
        for issue in history_page.items
    ]

    return render_template('student_help_support_new.html',
                         current_page='help',
                         page_title='Help & Support',
                         my_issues=my_issues,
                         history_page=history_page,
                         help_content=HELP_ARTICLES['student'])


@student_bp.get('/help-support/tickets/<issue_ref>')
@login_required
@limiter.limit("120 per minute", key_func=student_seat_limit_key)
def requester_ticket(issue_ref):
    from app.feats.support_lifecycle import requester_issues
    from app.services.support.builders import requester_view
    from app.utils.opaque_refs import resolve_opaque_ref

    context = resolve_canonical_context()
    issue_id = resolve_opaque_ref("issue", issue_ref)
    if context is None or issue_id is None:
        abort(404)
    issue = requester_issues(context, "student").filter(Issue.id == issue_id).first_or_404()
    return render_template(
        "student_requester_ticket.html", page_title=issue.title,
        ticket=requester_view(issue, "student"),
    )


@student_bp.route('/help-support/submit-issue', methods=['GET', 'POST'])
@login_required
@limiter.limit("60 per minute", key_func=student_seat_limit_key)
def submit_general_issue():
    """Submit a general issue or help request."""
    from app.utils.issue_categories import get_active_categories
    from app.utils.issue_helpers import create_issue
    from app.forms import StudentIssueSubmissionForm

    class_context = resolve_canonical_context()
    student = db.session.get(Seat, class_context.seat_id) if class_context and getattr(class_context, "seat_id", None) else None

    if not class_context:
        flash("Please select a class first.", "warning")
        return redirect(url_for('student.dashboard'))

    form = StudentIssueSubmissionForm()
    actor_public_id = _support_actor_public_id(class_context)
    show_recent_error_option = bool(
        actor_public_id and has_recent_error_for_actor('student', actor_public_id)
    )

    # Populate category choices
    form.category_id.choices = [(0, 'Select an issue type...')] + get_active_categories('general')

    if form.validate_on_submit():
        include_recent_error = request.form.get('include_recent_error') == 'on' if show_recent_error_option else True
        try:
            issue = create_issue(
                actor=student,
                user_id=class_context.user_id,
                class_id=class_context.class_id,
                category_id=form.category_id.data,
                explanation=form.explanation.data,
                expected_outcome=form.expected_outcome.data,
                include_recent_error=include_recent_error,
                correlation_id=f"corr_support_issue_{uuid.uuid4().hex}",
                idempotency_key=f"feat:sup:issue:{class_context.class_id}:general:{class_context.seat_id}:{uuid.uuid4().hex}",
            )

            flash("Your issue has been submitted. Your teacher will review it soon.", "success")
            return redirect(url_for('student.help_support'))

        except Exception as e:
            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error submitting issue: {type(e).__name__}")
            flash("An error occurred while submitting your issue. Please try again.", "error")

    return render_template('student_submit_issue.html',
                         page_title='Report an Issue',
                         form=form,
                         issue_type='general',
                         show_recent_error_option=show_recent_error_option)


@student_bp.route('/help-support/transaction/<int:transaction_id>/report', methods=['GET', 'POST'])
@login_required
@limiter.limit("60 per minute", key_func=student_seat_limit_key)
def report_transaction_issue(transaction_id):
    """Report an issue with a specific transaction."""
    from app.utils.issue_categories import get_active_categories
    from app.utils.issue_helpers import create_issue
    from app.forms import StudentIssueSubmissionForm, TransactionIssueSubmissionForm

    class_context = resolve_canonical_context()
    student = db.session.get(Seat, class_context.seat_id) if class_context and getattr(class_context, "seat_id", None) else None

    if not class_context:
        flash("Please select a class first.", "warning")
        return redirect(url_for('student.dashboard'))

    # Get the transaction and verify it belongs to this student and class
    transaction = Transaction.query.filter_by(
        id=transaction_id,
        seat_id=student.id,
        class_id=class_context.class_id,
    ).first_or_404()

    form = TransactionIssueSubmissionForm()
    actor_public_id = _support_actor_public_id(class_context)
    show_recent_error_option = bool(
        actor_public_id and has_recent_error_for_actor('student', actor_public_id)
    )

    # Populate category choices with general categories
    form.category_id.choices = [(0, 'Select an issue type...')] + get_active_categories('transaction')

    if form.validate_on_submit():
        include_recent_error = request.form.get('include_recent_error') == 'on' if show_recent_error_option else True
        try:
            create_issue(
                actor=student,
                user_id=class_context.user_id,
                class_id=class_context.class_id,
                category_id=form.category_id.data,
                explanation=form.explanation.data,
                expected_outcome=form.expected_outcome.data,
                related_transaction_id=transaction_id,
                related_record_type='transaction',
                include_recent_error=include_recent_error,
                correlation_id=f"corr_support_issue_{uuid.uuid4().hex}",
                idempotency_key=f"feat:sup:issue:{class_context.class_id}:transaction:{transaction_id}:{uuid.uuid4().hex}",
            )

            flash("Your transaction issue has been submitted. Your teacher will review it soon.", "success")
            return redirect(url_for('student.help_support'))

        except Exception as e:
            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error submitting transaction issue: {type(e).__name__}")
            flash("An error occurred while submitting your issue. Please try again.", "error")

    return render_template('student_submit_issue.html',
                         page_title='Report Transaction Issue',
                         form=form,
                         issue_type='transaction',
                         transaction=transaction,
                         transaction_timestamp_display=build_transaction_timestamp_displays(
                             class_context, [transaction]
                         )[transaction.id],
                         show_recent_error_option=show_recent_error_option)


@student_bp.route('/help-support/attendance-session/<int:attendance_session_id>/report', methods=['GET', 'POST'])
@login_required
@limiter.limit("60 per minute", key_func=student_seat_limit_key)
def report_attendance_session_issue(attendance_session_id):
    """Report an issue with a specific attendance session record."""
    from app.utils.issue_categories import get_active_categories
    from app.utils.issue_helpers import create_issue
    from app.forms import StudentIssueSubmissionForm

    class_context = resolve_canonical_context()
    student = db.session.get(Seat, class_context.seat_id) if class_context and getattr(class_context, "seat_id", None) else None

    if not class_context:
        flash("Please select a class first.", "warning")
        return redirect(url_for('student.dashboard'))

    attendance_session = AttendanceSession.query.filter_by(
        id=attendance_session_id,
        target_seat_id=student.id,
        class_id=class_context.class_id,
    ).first_or_404()

    form = StudentIssueSubmissionForm()
    actor_public_id = _support_actor_public_id(class_context)
    show_recent_error_option = bool(
        actor_public_id and has_recent_error_for_actor('student', actor_public_id)
    )

    # Populate category choices with general categories (includes "Clock In/Out Not Working")
    form.category_id.choices = [(0, 'Select an issue type...')] + get_active_categories('general')

    if form.validate_on_submit():
        include_recent_error = request.form.get('include_recent_error') == 'on' if show_recent_error_option else True
        try:
            create_issue(
                actor=student,
                user_id=class_context.user_id,
                class_id=class_context.class_id,
                category_id=form.category_id.data,
                explanation=form.explanation.data,
                expected_outcome=form.expected_outcome.data,
                related_transaction_id=None,
                related_record_type='attendance_session',
                related_record_id=attendance_session_id,
                include_recent_error=include_recent_error,
                correlation_id=f"corr_support_issue_{uuid.uuid4().hex}",
                idempotency_key=f"feat:sup:issue:{class_context.class_id}:attendance:{attendance_session_id}:{uuid.uuid4().hex}",
            )

            flash("Your attendance issue has been submitted. Your teacher will review it soon.", "success")
            return redirect(url_for('student.help_support'))

        except Exception as e:
            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error submitting attendance session issue: {type(e).__name__}")
            flash("An error occurred while submitting your issue. Please try again.", "error")

    return render_template('student_submit_issue.html',
                         page_title='Report Attendance Issue',
                         form=form,
                         issue_type='attendance',
                         attendance_session=attendance_session,
                         show_recent_error_option=show_recent_error_option)


# ================== TEACHER ACCOUNT RECOVERY ==================

@student_bp.route('/verify-recovery/<int:code_id>', methods=['GET', 'POST'])
@login_required
@limiter.limit("60 per minute", key_func=student_seat_limit_key)
def verify_recovery(code_id):
    """
    Student verification page for teacher account recovery.
    Student authenticates with passphrase, then gets a 6-digit code to give to teacher.
    """
    context = resolve_canonical_context()
    student = db.session.get(Seat, context.seat_id) if context and getattr(context, "seat_id", None) else None

    # Get the recovery code request
    recovery_code = get_recovery_code_for_seat(code_id, student.id, class_id=context.class_id) if student else None
    if recovery_code is None:
        flash("Invalid recovery request.", "error")
        return redirect(url_for('student.dashboard'))

    # Check if expired: a recovery deadline is platform time (SLE).
    if canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION,
        primitive="earlier_than",
        candidate=recovery_code.recovery_request.expires_at,
        reference=canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
    ).is_earlier:
        flash("This recovery request has expired.", "error")
        return redirect(url_for('student.dashboard'))
    recovery_expires_display = build_recovery_code_expiry_display(context, recovery_code)

    if request.method == 'POST':
        passphrase = request.form.get('passphrase', '').strip()

        if not passphrase:
            flash("Please enter your passphrase.", "error")
            return render_template('student_verify_recovery.html',
                                 recovery_code=recovery_code,
                                 recovery_expires_display=recovery_expires_display,
                                 student=student)

        # Verify passphrase
        user = get_current_user(getattr(g, "principal_context", None))
        if not user or not user.passphrase_hash or not verify_password(passphrase, user.passphrase_hash):
            current_app.logger.warning("Recovery verification failed: incorrect passphrase for student %s", student.public_id)
            flash("Incorrect passphrase. Please try again.", "error")
            return render_template('student_verify_recovery.html',
                                 recovery_code=recovery_code,
                                 recovery_expires_display=recovery_expires_display,
                                 student=student)

        from app.feats.teacher_recovery_feat import issue_confirmation
        code = issue_confirmation(request_id=recovery_code.recovery_request_id,
            code_id=code_id, class_id=context.class_id, seat_id=student.id, principal_id=user.id, passphrase=passphrase,
            correlation_id=f"teacher-recovery-confirmation:{code_id}",
            idempotency_key=f"teacher-recovery:issue:{code_id}")
        if code is None:
            flash("Recovery confirmation is no longer available.", "error")
            return redirect(url_for('student.dashboard'))
        recovery_code.code_hash = "generated"

        return render_template('student_verify_recovery.html',
                             recovery_code=recovery_code,
                             recovery_expires_display=recovery_expires_display,
                             student=student,
                             generated_code=code,
                             verified=True)

    return render_template('student_verify_recovery.html',
                         recovery_code=recovery_code,
                         recovery_expires_display=recovery_expires_display,
                         student=student)
