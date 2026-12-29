"""
Admin routes for Classroom Token Hub.
Contains all admin/teacher-facing functionality including dashboard, student management,
store management, insurance, payroll, attendance tracking, and data import/export.
"""

import csv
import html
import io
import json
import os
import re
import base64
import math
import random
import string
import secrets
import threading
import qrcode
import hashlib
from types import SimpleNamespace, MappingProxyType
from calendar import monthrange
from collections import defaultdict
from datetime import date, datetime
from app.utils.canonical_temporal_resolver import (
    canonical_temporal_resolver,
    SYSTEM_LEVEL_EVALUATION,
    CLASS_LEVEL_EVALUATION,
)
from decimal import Decimal, InvalidOperation

from flask import (
    Blueprint, redirect, url_for, flash, request, session,
    jsonify, Response, send_file, current_app, abort, g, make_response
)
from urllib.parse import urlparse
from sqlalchemy import desc, text, or_, and_, func
from sqlalchemy.exc import SQLAlchemyError, IntegrityError
import sqlalchemy as sa
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
import pyotp
import pytz
import bleach
from werkzeug.exceptions import HTTPException, NotFound

from app.extensions import db, limiter, login_account_limit_key, login_totp_replay_limit_key
from app.feats.base import requires_feat_context, FEATContext, InvariantViolation, generate_correlation_id
from app.access.scope import Scope
from app.access import AccessScopeDenied, resolve_scope
from app.models import (
    ClassEconomy, Transaction, AttendanceSession, StoreProduct, StoreItemVisibility,
    # Legacy tap table removed; use attendance_sessions (DOM-PROD-001).
    # StudentItem removed — student_items unauthorized; use store_purchases + redemption_events (DOM-STORE-001)
    # StoreItemBlock removed — store_item_blocks unauthorized; use store_item_visibility (DOM-STORE-001)
    # RedemptionAuditLog / RedemptionAuditAction / RedemptionAuditSource removed — use redemption_events (DOM-STORE-001)
    # Legacy tap reason enum removed with the legacy tap table.
    # StorePurchase, Entitlement, EntitlementConsumption, GrantType, RedemptionEvent, etc. deleted per Phase 2 migration
    RentSettings,
    HallPassLog, HallPassSettings,
    ClassFeature,
    Announcement, Issue, IssueCategory, IssueStatusHistory, IssueResolutionAction, Seat,
    LedgerBalanceSnapshot, User, UserRole, _quantize_currency,
    ObligationAssessment,
    AttendanceReasonCode, IdentityProfile, PayrollEvent,
    EntitlementEvent, InsuranceClaim, InsurancePolicy,
)
from app.auth import (
    admin_required,
    end_signed_in_session,
    establish_teacher_session,
    find_canonical_user_by_auth_username,
    credential_noncompliance,
    get_current_user,
    security_active_tab,
    teacher_credential_gate_response,
)
from app.services.context_resolver import CanonicalContext
from app.forms import (
    AdminLoginForm, AdminSignupForm, AdminTOTPConfirmForm, AdminClassSetupForm, AdminRecoveryForm, AdminResetCredentialsForm, StoreItemForm,
    AdminClaimProcessForm, PayrollSettingsForm,
    ManualPaymentForm, TeacherFineForm
)
# Import utility functions
from app.utils.helpers import safe_redirect_target, generate_anonymous_code, loggable_route, loggable_token, render_template_with_fallback as render_template
from app.utils.join_code import generate_join_code, get_display_join_code
from app.utils.economy_balance import EconomyBalanceChecker
from app.services.payroll.builders import (
    build_correction_paid_label,
    build_payroll_effective_date_text,
)
from app.services.store.builders import claim_day_label
from app.services.obligation_view_model import (
    build_rent_first_due_display,
    build_rent_period_dates_display,
    resolve_rent_policy_deferral,
)
from app.utils.economy_policy import (
    POLICY_MODES,
    frequency_label,
    get_active_policy_mode_for_class,
    get_class_feature_settings_for_class,
    get_class_feature_settings,
    get_feature_settings_row_for_class,
    get_price_recommendation_context,
    get_policy_profile,
    normalize_policy_mode,
    replace_enabled_class_features,
    resolve_class_scope,
    resolve_feature_class_for_class,
)
from app.utils.economy_rebalance import (
    RENT_CHANGE_TYPES,
    execute_rebalance,
    get_pending_rebalance_effective_at,
)

from app.services.announcement_service import (
    create_class_announcement,
    delete_class_announcement,
    update_class_announcement,
)
from app.services import insurance_definition_service as insurance_defs
from app.services.insurance_policy_service import MARKETING_BADGES
from app.services.insurance_premium_helper import build_insurance_premium_helper
from app.feats.class_configuration import (
    configure_insurance_definition,
    set_insurance_definition_availability,
    recommend_insurance_terms,
    InsuranceContractViolation,
)
# TODO (Phase 4): insurance_claim_feat deleted; use FEAT-STOR-003 instead
from app.feats.insurance_claim_feat import (
    InsuranceClaimPolicyError,
    describe_claim_contract,
    resolve_insurance_claim,
)
from app.services import insurance_claim_service
# TODO (Phase 4): store_entitlement_service deleted
# from app.services.store_entitlement_service import get_insurance_claim, get_last_entitlement_end_for_policy_version, derive_display_status
from app.services.classroom_setup import (
    create_teacher,
    delete_seat_with_profile,
)
from app.services import redemption_query_service, store_service
from app.services.tlcp import class_log_ref, seat_log_ref
from app.services.entitlement_read_service import derive_display_status
from app.services.hall_pass_status_service import (
    HALL_PASS_STATUS_LEFT,
    HALL_PASS_STATUS_RETURNED,
    resolve_hall_pass_lifecycle_status,
)
from app.services.store import collective_goals
from app.services.store_service import (
    publish_product,
    supersede_product,
    retire_lineage,
    create_product_block,
    get_live_product,
    get_current_version,
    list_products,
    units_sold_by_lineage,
    StoreServiceError,
)
from app.services.identity.builders import build_recovery_saved_view, build_recovery_status_view
from app.services.support.builders import (
    build_resolution_action_view,
    build_status_history_view,
    build_teacher_issue_view,
    build_teacher_support_report_views,
)
from app.services.view_model_builders import build_identity_profile_view, build_store_management_view, StoreFormContract
from app.services.store.builders import build_claim_review_dates, build_filed_claim_rows
from app.services.store.form_contract import contract_payload, form_field_catalog, resolve_store_form_contract
from app.services.class_configuration_economic_service import build_economic_view
from app.services.class_configuration_query_service import (
    get_class_economy,
    get_class_economy_by_join_code,
    get_all_classes_by_teacher,
    verify_teacher_owns_class,
    get_rent_settings,
    get_current_economic_engine,
    get_hall_pass_settings,
    has_personalized_class,
)
from app.services.class_configuration_view_models import (
    build_economic_policy_dates_view,
    build_feature_settings_page_view,
)
from app.services.identity_service import resolve_teacher_seat_for_class
from app.services.admin_identity_service import delete_admin_account_rows
from app.services.teacher_destruction_proof import (
    DestructionDenied, destruction_scope, verify_manual_destruction,
)
from app.services.teacher_destruction import (
    _destroy_class_scope_rows,
    _destroy_teacher_account_rows,
)
from app.services.teacher_destruction_failure_audit import records_destruction_failure
from app.services.admin_settings_service import (
    create_rent_settings,
    supersede_rent_settings,
)
from app.services.issue_service import create_support_ticket
from app.services.support_operator_access import student_authored_clause
from app.utils.ip_handler import get_real_ip
from app.utils.turnstile import verify_turnstile_token
from app.utils.help_content import HELP_ARTICLES
from app.utils.encryption import encrypt_totp, decrypt_totp
from app.utils.display_name_session import (
    set_admin_display_name_cache,
    clear_admin_display_name_cache,
    clear_teacher_display_name_cache,
)
from app.utils.opaque_refs import make_opaque_ref, resolve_opaque_ref
from app.utils.auth_username import (
    normalize_auth_username,
    build_hashed_username_fields,
)
from app.utils.student_deletion import (
    delete_orphaned_users,
)
from app.utils.seat_scope import seat_scoped_filter, transaction_scope_filter
from app.feats.identity_feat import remove_pending_student_seat
from app.feats.prod import record_attendance_session, record_payroll_event
from app.feats.complete_payroll_cycle import complete_payroll_cycle
from app.services.payroll.settlement import NoPayableAttendanceError, PayrollNotConfiguredError
from app.services.payroll.corrections import (
    CORRECTED,
    NEEDS_REVIEW,
    PROD_PAY_001,
    PROPOSED,
    build_class_correction_proposal,
    plan_class_corrections,
    class_has_pending_correction,
    incident_is_open,
)
from app.services.payroll.cycle_completion import get_completed_cycle_window
from app.feats.direct_entitlement_grant_feat import execute_hall_pass_adjustment
# execute_insurance_claim_resolution removed — insurance_claim_feat.py deleted; insurance feature broken pending DOM-OBL-001 migration
from app.feats.transaction_void_feat import (
    ObligationTransactionNotVoidable,
    TransactionNotReversible,
    execute_goal_class_reversal,
    execute_void_transaction,
    execute_void_transactions,
)
from app.hash_utils import hash_username_lookup
from app.services.ledger_balance_query_service import get_batch_balances_by_class_seat
from app.services.ledger_recovery_service import lock_recovery_scope
from app.services.attendance_service import calculate_unpaid_attendance_seconds, is_live_session
from app.services.payroll.pricing import estimate_payable_amount
from app.services.unpaid_work_notice_view_model import build_unpaid_work_notice_view
from app.services.payroll.schedule import (
    PAY_SCHEDULE_TYPES,
    next_payroll_boundary_after,
    next_payroll_date as derive_class_next_payroll_date,
)
from app.services.payroll.settings import (
    class_has_payroll_settings,
    current_payroll_setting,
    pending_payroll_settings,
    save_payroll_setting,
)
from app.services.hall_pass_request_queue import list_open_hall_pass_requests
from app.services import access_policy_service, obligations_service
from app.services.entitlement_service import get_hall_pass_balance
from app.services import operational_event_service
from app.services.ledger_balance_query_service import get_available_balances
from app.services.admin_identity_service import (
    admin_has_passkeys,
    list_admin_credentials,
)
from app.routes import passkey_management, totp_replacement
from app.services import credential_lifecycle
from app.services.recovery_service import (
    delete_recovery_rows_for_user,
    find_recovery_request_by_resume_pin,
    get_active_recovery_request_for_user,
    get_recovery_request_by_id,
    invalidate_recovery_codes,
    list_recovery_codes_for_request,
)
# TODO (Phase 4): insurance_eligibility deleted; use canonical tools + FEAT-STOR-003
# from app.utils.insurance_eligibility import (
#     collect_reimbursed_source_tx_ids,
#     compute_waiting_end_class_for_enrollment,
#     evaluate_claim_transaction_eligibility,
#     resolve_claim_type,
#     CLAIM_REASON_ALREADY_CLAIMED,
#     CLAIM_REASON_DELAY_USE_EXPIRED,
#     CLAIM_REASON_DELAY_USE_NOT_USED,
#     CLAIM_REASON_HARD_DENY_CATEGORY,
#     CLAIM_REASON_INTERNAL_TRANSFER,
#     CLAIM_REASON_PREMIUM_NOT_CURRENT,
#     CLAIM_REASON_REIMBURSEMENT_ALREADY_EXISTS,
#     CLAIM_REASON_TIME_LIMIT_EXCEEDED,
#     CLAIM_REASON_UNCLASSIFIED_TRANSACTION,
#     CLAIM_REASON_WAITING_PERIOD,
# )
# TODO (Phase 4): store_entitlement_service deleted
# from app.services.store_entitlement_service import get_insurance_claim, list_insurance_claims
import time

# Join code generation constants
MAX_JOIN_CODE_RETRIES = 10  # Maximum attempts to generate a unique join code
FALLBACK_BLOCK_PREFIX_LENGTH = 1  # Number of characters from block name in fallback code
FALLBACK_CODE_MODULO = 10000  # Modulo for timestamp suffix (produces 4-digit number)


# Insurance form mapping for derived claim period storage
FREQUENCY_TO_CLAIM_PERIOD = {
    'weekly': 'week',
    'monthly': 'month',
    'semester': 'semester',
}
# Synthetic roster-import values
PLACEHOLDER_CREDENTIAL = "LEGACY0"  # Synthetic roster-import credential
PLACEHOLDER_FIRST_NAME = "__JOIN_CODE_PLACEHOLDER__"  # Marks synthetic roster entries
PLACEHOLDER_LAST_INITIAL = "P"  # Synthetic roster placeholder initial

# Module-level cache for schema table-name lookups (keyed by DB URL to be app-config safe).
_table_names_cache: dict[str, set[str]] = {}
_table_columns_cache: dict[tuple[str, str], set[str]] = {}
_table_names_cache_lock = threading.Lock()

# Create blueprint
admin_bp = Blueprint('admin', __name__, url_prefix='/admin')


def list_insurance_claims(*, class_id: str) -> list[InsuranceClaim]:
    """Return canonical class-scoped insurance claims for teacher surfaces."""
    return (
        InsuranceClaim.query
        .filter(InsuranceClaim.class_id == class_id)
        .order_by(InsuranceClaim.submitted_at.desc(), InsuranceClaim.claim_id.desc())
        .all()
    )


_BANKING_REDIRECT_QUERY_KEYS = {
    "student",
    "account",
    "type",
    "start_date",
    "end_date",
    "page",
    "settings_block",
}

# The cadence the rent form shows before a policy exists. The frequency select
# marks an option `selected` only from an existing RentSettings row, so with none
# the browser selects the first option; the server-rendered pricing band must
# describe that same cadence or it prices a period the page is not displaying.
DEFAULT_RENT_FREQUENCY = "daily"

ADMIN_FEATURE_ENDPOINTS = {
    "admin.payroll": "payroll",
    "admin.store_management": "store",
    "admin.banking": "banking",
    "admin.rent_settings": "rent",
    "admin.insurance_management": "insurance",
    "admin.hall_pass": "hall_pass",
}

FEATURE_LABELS = {
    "payroll": "Payroll",
    "store": "Store",
    "banking": "Banking",
    "rent": "Rent",
    "insurance": "Insurance",
    "hall_pass": "Hall Pass",
}

ADMIN_FEATURE_PATH_PREFIXES = {
    '/admin/hall-pass': 'hall_pass',
    '/admin/payroll': 'payroll',
    '/admin/store': 'store',
    '/admin/banking': 'banking',
    '/admin/rent-settings': 'rent',
    '/admin/rent-waiver': 'rent',
    '/admin/insurance': 'insurance',
}

def _route_matches_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(f"{prefix}/")


def _get_admin_class_context_redirect_endpoint() -> str:
    for prefix, feature_name in ADMIN_FEATURE_PATH_PREFIXES.items():
        if _route_matches_prefix(request.path, prefix):
            if feature_name == 'store':
                return 'admin.store_management'
            if feature_name == 'payroll':
                return 'admin.payroll'
    return 'admin.dashboard'


def _get_requested_admin_class_id() -> str | None:
    """Resolve request-scoped class_id from an explicit class selector."""
    endpoint = request.endpoint or ''

    if request.method == 'GET':
        class_candidate = request.args.get('class_id')
    elif request.is_json:
        payload = request.get_json(silent=True) or {}
        class_candidate = payload.get('class_id')
    else:
        class_candidate = request.form.get('class_id')

    if class_candidate:
        normalized_class_id = (class_candidate or '').strip()
        if normalized_class_id:
            return normalized_class_id

    return None


def _admin_write_has_join_code_conflict(canonical_context=None) -> bool:
    if canonical_context is None or request.method == 'GET':
        return False

    requested_class_id = _get_requested_admin_class_id()
    if not requested_class_id:
        return False

    session_class_id = (getattr(canonical_context, "class_id", None) or '').strip()
    if not session_class_id:
        return True

    return requested_class_id != session_class_id


def _admin_request_has_join_code_conflict(canonical_context=None) -> bool:
    """Return True when request-supplied class selector disagrees with active class context."""
    if canonical_context is None:
        return False

    requested_class_id = _get_requested_admin_class_id()
    if not requested_class_id:
        return False

    session_class_id = (getattr(canonical_context, "class_id", None) or '').strip()
    if not session_class_id:
        return True

    return requested_class_id != session_class_id


def _route_uses_admin_class_context() -> bool:
    endpoint = request.endpoint or ''
    if not endpoint.startswith('admin.'):
        return False
    if endpoint == 'admin.set_current_class':
        return False
    return any(_route_matches_prefix(request.path, prefix) for prefix in ADMIN_FEATURE_PATH_PREFIXES)


def _route_requires_admin_class_context() -> bool:
    if not _route_uses_admin_class_context():
        return False
    return request.method != 'GET'


def _resolve_admin_class_context(canonical_context=None) -> dict | None:
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        return None

    user_id = canonical_context.user_id
    candidate_class_id = (getattr(canonical_context, "class_id", None) or '').strip() or None
    if not candidate_class_id:
        return None

    class_row = verify_teacher_owns_class(candidate_class_id, user_id)
    if not class_row:
        return None

    return {
        'class_id': class_row.class_id,
        # join_code is an ingress alias (teacher gives it out / student enters
        # it). It is NOT a class identifier for internal screens — use
        # display_name to label the active class on teacher-facing pages.
        'join_code': get_display_join_code(class_row.class_id),
        'display_name': class_row.display_name or get_display_join_code(class_row.class_id),
    }


def _handle_mismatched_admin_class_context(canonical_context):
    current_app.logger.error(
        "Blocked admin write with mismatched class context",
        extra={
            'endpoint': request.endpoint,
            'method': request.method,
            'route': loggable_route(),
            'session_join_code': _get_teacher_user_join_code(canonical_context),
            'requested_class': class_log_ref(_get_requested_admin_class_id()),
        },
    )

    message = "Switch to the selected class before making changes."
    # A fetch() follows a redirect and reads it as success, so it gets JSON too.
    if request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest":
        return jsonify({'status': 'error', 'message': message}), 400

    flash(message, 'error')
    return redirect(url_for(_get_admin_class_context_redirect_endpoint()))


def _handle_missing_admin_class_context(canonical_context):
    """Block class-scoped writes when the teacher has not selected an active class."""
    user_id = canonical_context.user_id if canonical_context else None
    if not user_id:
        return None

    current_class_id = (getattr(canonical_context, "class_id", None) or '').strip()
    if current_class_id:
        return None

    current_app.logger.error(
        "Blocked admin write without class context",
        extra={
            'endpoint': request.endpoint,
            'method': request.method,
            'route': loggable_route(),
        },
    )

    message = "Select a class before making changes."
    if request.is_json:
        return jsonify({'status': 'error', 'message': message}), 400

    flash(message, 'error')
    redirect_endpoint = _get_admin_class_context_redirect_endpoint()
    return redirect(url_for(redirect_endpoint))


# -------------------- FEATURE CAPABILITY BOUNDARY --------------------
#
# A class-local feature surface has exactly three lawful states. The boundary
# MUST distinguish them explicitly and FAIL CLOSED for UNRESOLVED: an absent
# (None) scope is a failure to establish authority, never a licence to render
# the feature (no-phantom-scope). Enforcement signals are emitted as stable,
# copy-independent response headers so tests/clients never couple to page text.

FEATURE_CAPABILITY_ENABLED = "enabled"
FEATURE_CAPABILITY_DISABLED = "disabled"
FEATURE_CAPABILITY_UNRESOLVED = "unresolved"


def _resolve_feature_capability_state(feature_name: str) -> str:
    """Return the capability state of ``feature_name`` for the active class.

    Returns one of ``FEATURE_CAPABILITY_{ENABLED,DISABLED,UNRESOLVED}``.
    ``UNRESOLVED`` means no lawful class scope could be established (missing or
    rejected class context, or the scope resolver could not bind the feature to
    a class). Callers MUST fail closed on ``UNRESOLVED``.
    """
    class_context = getattr(g, "admin_class_context", None)
    if class_context is None or not class_context.get("class_id"):
        return FEATURE_CAPABILITY_UNRESOLVED
    scope = resolve_feature_class_for_class(class_context["class_id"], feature_name)
    if not scope:
        return FEATURE_CAPABILITY_UNRESOLVED
    return (
        FEATURE_CAPABILITY_ENABLED
        if scope["enabled"]
        else FEATURE_CAPABILITY_DISABLED
    )


def _feature_disabled_response(feature_name: str):
    """DISABLED state: render the feature-disabled page (200) with a stable,
    machine-readable enforcement signal (``X-Feature-Disabled``)."""
    body = render_template(
        "admin_feature_disabled.html",
        current_page="feature_disabled",
        feature_name=feature_name,
        feature_label=FEATURE_LABELS.get(
            feature_name, feature_name.replace("_", " ").title()
        ),
    )
    response = make_response(body, 200)
    response.headers["X-Feature-Disabled"] = feature_name
    return response


def _feature_unresolved_response(feature_name: str):
    """UNRESOLVED state: no lawful class scope could be established. Fail CLOSED
    (404) — never render the feature — and emit a stable enforcement signal
    (``X-Feature-Unresolved``)."""
    # Rendered rather than a bare 9-byte "Not Found": that body reached the
    # browser as raw text with no layout, indistinguishable from a proxy or
    # gateway failure, and ``make_response`` bypasses the 404 error handler that
    # would otherwise have produced a real page.
    body = render_template("error_404.html", request_url=request.url)
    response = make_response(body, 404)
    response.headers["X-Feature-Unresolved"] = feature_name
    return response


@admin_bp.before_request
def before_request():
    """
    Set context flags for request safety.

    Mark GET requests as read-only to prevent accidental writes (e.g., balance settlement).
    This interacts with guards in app/utils/banking.py.
    """
    if request.method == 'GET':
        g.read_only = True

    g.admin_class_context = None
    g.admin_join_code = None

    canonical_context = getattr(g, "canonical_context", None)
    # The credential gate must run before any blueprint-level short circuit
    # (class-context handling, disabled-feature pages), which otherwise answer
    # before the view's own @admin_required gets to apply it.
    view = current_app.view_functions.get(request.endpoint or "")
    if (
        getattr(view, "teacher_gated", False)
        and canonical_context is not None
        and getattr(canonical_context, "actor_role", None) == "teacher"
    ):
        gated = teacher_credential_gate_response(canonical_context.user_id)
        if gated is not None:
            return gated
    if canonical_context and _route_uses_admin_class_context():
        context = _resolve_admin_class_context(canonical_context)
        if context:
            g.admin_class_context = context
            g.admin_join_code = context['join_code']

        if _admin_request_has_join_code_conflict(canonical_context):
            return _handle_mismatched_admin_class_context(canonical_context)

        if _route_requires_admin_class_context() and _admin_write_has_join_code_conflict(canonical_context):
            return _handle_mismatched_admin_class_context(canonical_context)

    if _route_requires_admin_class_context() and g.admin_class_context is None:
        response = _handle_missing_admin_class_context(canonical_context)
        if response is not None:
            return response

    feature_name = ADMIN_FEATURE_ENDPOINTS.get(request.endpoint or "")
    if feature_name and request.method == "GET" and canonical_context is not None:
        # Capability boundary: distinguish ENABLED / DISABLED / UNRESOLVED
        # explicitly. FAIL CLOSED for UNRESOLVED — a None scope is a failure to
        # establish authority, never a licence to render the feature.
        #
        # The `canonical_context is not None` condition is an ORDERING fix, not a
        # relaxation. Blueprint before_request hooks run before the view, and
        # therefore before the view's own ``@admin_required`` — so on an expired
        # session `g.canonical_context` is not set yet, every feature resolved as
        # UNRESOLVED, and this gate returned a bare 404 that short-circuited the
        # request before ``admin_required`` could redirect to login. A teacher
        # who timed out and refreshed got "Not Found" on the six pages they use
        # most (payroll, store, banking, rent, insurance, hall pass) while every
        # other admin page correctly sent them to log in.
        #
        # An unauthenticated request is not "unresolved feature scope"; it is
        # "not logged in", and ``admin_required`` refuses it microseconds later.
        # Deferring to it is strictly more accurate. Every AUTHENTICATED request
        # still fails closed exactly as before.
        capability = _resolve_feature_capability_state(feature_name)
        if capability == FEATURE_CAPABILITY_UNRESOLVED:
            return _feature_unresolved_response(feature_name)
        if capability == FEATURE_CAPABILITY_DISABLED:
            return _feature_disabled_response(feature_name)
        # FEATURE_CAPABILITY_ENABLED -> fall through and let the route run.

    return None


# -------------------- HELPER FUNCTIONS --------------------


def _get_admin_feature_name_for_path(path: str) -> str | None:
    for prefix, feature_name in ADMIN_FEATURE_PATH_PREFIXES.items():
        if path == prefix or path.startswith(f"{prefix}/"):
            return feature_name
    return None


def _get_teacher_user_join_code(canonical_context=None) -> str | None:
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        return None
    user_id = canonical_context.user_id
    current_class_id = (getattr(canonical_context, "class_id", None) or '').strip()
    if not current_class_id:
        return None
    class_row = verify_teacher_owns_class(current_class_id, user_id)
    if not class_row:
        return None
    return get_display_join_code(class_row.class_id)


def get_admin_feature_settings_for_class_id(canonical_context=None, class_id: str | None = None) -> dict:
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        return ClassFeature.defaults_dict()

    resolved_class_id = (class_id or getattr(canonical_context, "class_id", None) or "").strip()
    if not resolved_class_id:
        return ClassFeature.defaults_dict()

    class_row = verify_teacher_owns_class(resolved_class_id, canonical_context.user_id)
    if not class_row:
        return ClassFeature.defaults_dict()

    scoped_features = get_class_feature_settings_for_class(class_row.class_id)
    return scoped_features["features"] if scoped_features else ClassFeature.defaults_dict()


def is_admin_feature_enabled(canonical_context: CanonicalContext, feature_name: str) -> bool:
    if canonical_context is None or not getattr(canonical_context, "class_id", None):
        return False
    resolved_class_id = canonical_context.class_id
    scope = resolve_feature_class_for_class(resolved_class_id, feature_name) if resolved_class_id else None
    return bool(scope["enabled"]) if scope else False


def _build_active_feature_scope(feature_name: str, canonical_context=None) -> dict[str, str] | None:
    """Resolve the feature scope for the SINGLE active canonical class.

    A class-local capability may act on exactly one class: the active class of
    the request context (``g.canonical_context.class_id``). Enumerating the
    teacher's other classes here — the old block/multi-class fan-out — is a
    cross-tenant isolation violation (INV-ARC-004 V.1). Teacher ownership is
    necessary but never sufficient: we verify ownership AND bind to the one
    active class. Class switching happens ONLY through the nav-bar context
    switcher (INV-ARC-010); no feature surface may switch or enumerate classes.

    Returns the scope dict for the active class when the feature is enabled
    there, else ``None``.
    """
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        return None
    active_class_id = (getattr(canonical_context, "class_id", None) or "").strip()
    if not active_class_id:
        return None
    class_row = verify_teacher_owns_class(active_class_id, canonical_context.user_id)
    if not class_row:
        return None
    scope = resolve_feature_class_for_class(active_class_id, feature_name)
    if not scope or not scope["enabled"]:
        return None
    normalized_block = (class_row.section or "").strip().upper()
    label = class_row.display_name or (
        f"Period {normalized_block}" if normalized_block else scope["join_code"]
    )
    return {
        'join_code': scope["join_code"],
        'class_id': scope["class_id"],
        'block': normalized_block,
        'label': label,
    }


def get_admin_feature_join_code_options(feature_name: str, canonical_context=None) -> list[dict[str, str]]:
    """Feature scope options for the active class ONLY (at most one entry).

    Historically this enumerated every class owned by the teacher, which powered
    illegal per-feature class selectors (INV-ARC-004 V.1/V.3). It now returns at
    most one entry — the single active canonical class — so no feature surface
    can reconstruct or switch across a teacher's class set. The nav-bar context
    switcher is the sole legal class switcher.
    """
    scope = _build_active_feature_scope(feature_name, canonical_context)
    return [scope] if scope else []


def resolve_admin_feature_join_code(feature_name: str, canonical_context=None) -> str | None:
    scope = _build_active_feature_scope(feature_name, canonical_context)
    return scope['join_code'] if scope else None


def require_admin_feature_scope(
    feature_name: str,
    *,
    canonical_context=None,
    requested_block: str | None = None,
    allow_default: bool = True,
) -> dict:
    """Resolve the active class's feature scope, or 404.

    ``requested_block`` is intentionally IGNORED for class resolution: a
    block/section label is display-only metadata and may never resolve, group,
    or switch classes (INV-ARC-004 V.2). The scope is always bound to the single
    active canonical class of the request context.
    """
    scope = _build_active_feature_scope(feature_name, canonical_context)
    if not scope:
        abort(404)
    return scope


def _find_admin_by_auth_username(username: str):
    """Lookup the canonical admin record by hashed auth username."""
    normalized = normalize_auth_username(username)
    if not normalized:
        return None

    lookup_hash = hash_username_lookup(normalized)
    return User.query.filter_by(
        username_lookup_hash=lookup_hash,
        user_role=UserRole.TEACHER,
    ).first()


def _auth_username_exists(username: str, *, exclude_admin_id: int | None = None) -> bool:
    normalized = normalize_auth_username(username)
    if not normalized:
        return False
    lookup_hash = hash_username_lookup(normalized)
    user = User.query.filter_by(username_lookup_hash=lookup_hash).first()
    if user:
        if exclude_admin_id is not None:
            excluded_admin = db.session.get(User, exclude_admin_id)
            if excluded_admin and excluded_admin.username_lookup_hash == lookup_hash:
                return False
        return True

    admin = _find_admin_by_auth_username(username)
    if not admin:
        return False
    if exclude_admin_id is not None and admin.id == exclude_admin_id:
        return False
    return True



def _build_admin_auth_fields(username: str, *, existing_salt: bytes | None = None) -> tuple[bytes, str, str]:
    return build_hashed_username_fields(username, existing_salt=existing_salt)


# -------------------- DASHBOARD & QUICK ACTIONS --------------------


def _get_teacher_seat_for_class(class_id: str):
    """Return the teacher seat for a class, if present."""
    if not class_id:
        return None
    from app.services.identity_service import resolve_teacher_seat_for_class

    try:
        return resolve_teacher_seat_for_class(class_id)
    except ValueError:
        return None


# NOTE: _populate_policy_from_form was removed. It was dead v1 ORM code (no callers)
# that bound a legacy WTForm.claim_type field and wrote policy.claim_type /
# policy.is_monetary onto the retired v1 InsurancePolicy model. The live edit path
# (edit_insurance_policy) reads request.form directly and persists claim_type into
# policy_payload_json under the canonical taxonomy
# (insurance_policy_service.normalize_insurance_type).

# NOTE: The block-resolution helpers (_get_teacher_blocks, _resolve_block_class_ids,
# _get_class_labels_for_blocks, _get_join_codes_by_block, _get_class_ids_by_block)
# were removed. block/section is display-only metadata and can never resolve to a
# class (one section may map to multiple classes owned by the same teacher).
# Reconstructing "all classes owned by this teacher" from a section label is a
# class-isolation violation. All surfaces now operate on the single active
# canonical class (g.canonical_context.class_id).


def _build_payroll_preview_state(students, context):
    """Aggregate payroll preview data from PROD attendance/payroll facts."""
    students_by_class_id: dict[str, dict[int, Seat]] = defaultdict(dict)

    for student in students:
        class_id = getattr(student, "class_id", None)
        if class_id:
            students_by_class_id[class_id][student.id] = student

    summary_by_class_id: dict[str, dict[int, Decimal]] = {}
    anchor_by_class_id: dict[str, datetime | None] = {}
    updated_at_by_class_id: dict[str, datetime] = {}
    total_summary: dict[int, Decimal] = defaultdict(lambda: Decimal("0.00"))

    for class_id, students_map in students_by_class_id.items():
        class_students = list(students_map.values())

        economy = get_class_economy(class_id)
        if not economy:
            continue

        seat_ids = [seat.id for seat in class_students]
        latest_payroll_events = (
            PayrollEvent.query
            .filter(
                PayrollEvent.class_id == class_id,
                PayrollEvent.target_seat_id.in_(seat_ids),
                PayrollEvent.payroll_event_type == "payroll",
            )
            .order_by(
                PayrollEvent.target_seat_id.asc(),
                PayrollEvent.recorded_at.desc(),
                PayrollEvent.id.desc(),
            )
            .all()
            if seat_ids
            else []
        )
        latest_payroll_by_seat_id = {}
        for event in latest_payroll_events:
            latest_payroll_by_seat_id.setdefault(event.target_seat_id, event)

        anchor = (
            max((event.recorded_at for event in latest_payroll_by_seat_id.values()), default=None)
        )

        summary = {}
        for seat in class_students:
            # What a run now would pay: closed, unpaid sessions only, each at
            # the setting in force when it closed. The run prices through the
            # same module (FEAT-PROD-003), so the estimate and the payout cannot
            # price the same work differently (DOM-PROD-001 §XV.3).
            summary[seat.id] = estimate_payable_amount(
                seat.id, class_id, ctx=context
            )

        anchor_by_class_id[class_id] = anchor
        summary_by_class_id[class_id] = summary
        if anchor is not None:
            updated_at_by_class_id[class_id] = anchor
        for seat_id, amount in summary.items():
            total_summary[seat_id] += Decimal(str(amount))

    latest_updated_at = max(updated_at_by_class_id.values()) if updated_at_by_class_id else None
    return {
        "summary_by_class_id": summary_by_class_id,
        "anchor_by_class_id": anchor_by_class_id,
        "updated_at_by_class_id": updated_at_by_class_id,
        "total_summary": dict(total_summary),
        "latest_updated_at": latest_updated_at,
    }


def _require_payroll_feature_scope_from_request(
    context,
    class_id: str | None = None,
    seat_id: int | None = None,
    *,
    allow_default: bool = True,
) -> dict:
    """Resolve the canonical payroll class scope starting from class_id and seat_id.

    This function implements the V2 authority flow:
    1. Retrieve/resolve class_id and seat_id context.
    2. Load and verify the Seat corresponding to the requested class_id.
    3. Ensure the Seat has teacher role/authority.
    4. Construct the scoped features and options based on the class boundary.
    """
    from flask import request
    from app.models import Seat, ClassFeature
    from app.feats.base import InvariantViolation

    # 1. Resolve canonical context variables from the active canonical context.
    resolved_class_id = class_id
    resolved_seat_id = seat_id
    if (not resolved_class_id or not resolved_seat_id) and context:
        resolved_class_id = resolved_class_id or getattr(context, "class_id", None)
        resolved_seat_id = resolved_seat_id or getattr(context, "seat_id", None)

    if not resolved_class_id:
        raise InvariantViolation("Missing canonical class_id context.")

    if not resolved_seat_id:
        raise InvariantViolation("Missing canonical seat_id context.")

    # 2. Retrieve Seat first to verify against the class_id before anything else
    canonical_seat = Seat.query.filter_by(id=resolved_seat_id).first()
    if not canonical_seat:
        raise InvariantViolation(
            f"Seat not found for seat_id={resolved_seat_id}. "
            "Canonical context construction failed."
        )

    # Verify the seat.seat_id against the class_id before anything else
    if canonical_seat.class_id != resolved_class_id:
        raise InvariantViolation(
            f"Seat class mismatch: seat.class_id={canonical_seat.class_id} != requested class_id={resolved_class_id}"
        )

    # 3. Ensure the Seat has teacher role/authority
    if canonical_seat.role != 'teacher':
        raise InvariantViolation(
            f"Insufficient authority: Seat {canonical_seat.id} is role='{canonical_seat.role}', not 'teacher'."
        )

    class_row = get_class_economy(resolved_class_id)
    available_blocks = [class_row.section] if class_row and class_row.section else []

    resolved_block = available_blocks[0] if available_blocks else None
    if not resolved_block and not allow_default:
        raise InvariantViolation("No blocks found and default block is not allowed.")

    # 5. Verify feature is enabled
    enabled = "payroll" in ClassFeature.enabled_names_for_class(resolved_class_id)

    return {
        'join_code': get_display_join_code(class_row.class_id) if class_row else None,
        'class_id': resolved_class_id,
        'block': resolved_block,
        'teacher_seat': canonical_seat,
        'enabled': enabled,
    }



def _class_exists(class_id):
    """Return True when a class identified by class_id still exists in ClassEconomy."""
    if not class_id:
        return False
    return get_class_economy(class_id) is not None


def _assert_transaction_deletion_allowed(class_id, *, join_code_deletion=False):
    """
    Guardrail: transactions are immutable while the class exists.

    Hard transaction deletion is only allowed from class destruction workflow.
    """
    if not join_code_deletion and _class_exists(class_id):
        raise AssertionError(
            f"Refusing to delete transactions for active class '{class_id}'. "
            "Use student removal or class deletion flows instead."
        )


def _delete_transactions_for_class(class_id, *, join_code_deletion=False):
    """Hard-delete transactions scoped to class_id (class destruction only)."""
    _assert_transaction_deletion_allowed(class_id, join_code_deletion=join_code_deletion)
    return Transaction.query.filter_by(class_id=class_id).delete(synchronize_session=False)


class _DeletionScopeChanged(Exception):
    """The locked state no longer matches the scope the open FEAT owns.

    Destruction dispatch happens before a FEAT opens, from a read that holds no
    lock. That read selects the executor; it never authorizes the destruction.
    Each executor re-evaluates the authoritative state under lock and raises this
    rather than destroying a scope its own FEAT does not cover.
    """


def _lock_class_destruction_scope(*, class_id, context, principal):
    from flask import has_request_context
    from app.services.teacher_destruction import lock_teacher_scope
    from app.services.identity_service import interactive_session_is_current

    if context.class_id != class_id or context.actor_role != "teacher":
        raise _DeletionScopeChanged("Teacher scope changed")
    owner = lock_teacher_scope(context.user_id, class_id=class_id)
    if (not interactive_session_is_current(owner, principal) or
            (has_request_context() and (owner.last_active_class_id != class_id or
                                        owner.last_active_seat_id != context.seat_id))):
        raise _DeletionScopeChanged("Teacher authorization changed")


@requires_feat_context("FEAT-CLASS-006")
def _hard_delete_class_scope(*, class_id, canonical_context, principal, correlation_id, idempotency_key):
    """Public FEAT entry for single-class destruction (FEAT-CLASS-006).

    Envelope over the ``_destroy_class_scope_rows`` domain command. Callers that
    already hold a FEAT context (teacher account destruction) must invoke that
    command directly rather than this wrapper.

    FEAT-CLASS-006 covers destroying a class **while its owning principal
    survives**. Whether that is the lawful outcome depends on whether the class
    holds the principal's last seat, which callers read before this FEAT opens
    and cannot hold still. So the condition is re-evaluated here, under the
    locks, and a class whose destruction would now orphan its principal is
    refused without mutation: that is FEAT-IDEN-007's command, and a principal
    holding no seat anywhere cannot exist (DOM-IDEN-005 §V.6, §VI).
    """
    _lock_class_destruction_scope(class_id=class_id, context=canonical_context, principal=principal)
    if _class_deletion_destroys_principal(canonical_context.user_id, class_id):
        raise _DeletionScopeChanged(
            f"expected=class actual=account class_id={class_id}"
        )
    return _destroy_class_scope_rows(
        class_id=class_id,
        canonical_context=canonical_context,
    )


@records_destruction_failure("interactive")
@requires_feat_context("FEAT-IDEN-007")
def _hard_delete_teacher_account_scope(
    *, canonical_context, entry, data, correlation_id, idempotency_key
):
    def authorize_locked(teacher):
        if entry == "class":
            class_id = canonical_context.class_id
            row = ClassEconomy.query.filter_by(
                class_id=class_id, teacher_user_id=teacher.id,
            ).populate_existing().one_or_none()
            if not row or not _class_deletion_destroys_principal(teacher.id, class_id):
                raise _DeletionScopeChanged
            phrase = _class_delete_confirmation_phrase(row)
        else:
            phrase = _account_delete_confirmation_phrase(canonical_context)
        if _validate_destruction_gate(data, expected_phrase=phrase):
            raise DestructionDenied
        verify_manual_destruction(
            teacher, context=canonical_context, session_nonce=session.get("current_session_nonce"),
            data=data, entry=entry,
        )

    return _execute_manual_destruction(canonical_context, authorize_locked)


class _DestructionAborted(Exception):
    """The domain command failed before the FEAT attempted commit."""


def _execute_manual_destruction(context, authorize_locked):
    try:
        return _destroy_teacher_account_rows(
            canonical_context=context, authorize_locked=authorize_locked,
        )
    except (DestructionDenied, _DeletionScopeChanged, InvariantViolation, HTTPException):
        raise
    except Exception as error:
        raise _DestructionAborted from error


_ACCOUNT_DELETED = "Account deleted. External passkey cleanup is unverified."
_ACCOUNT_DENIED = "Account deletion did not complete. Review the confirmation and enter a fresh authenticator code."
_ACCOUNT_UNKNOWN = "Account deletion could not be confirmed."
_ACCOUNT_FAILED = "Account deletion did not complete."


def _charge_destruction_attempt():
    """Budget authenticated submissions across all three terminal routes."""
    import hmac

    def teacher_key():
        key = current_app.config["SECRET_KEY"]
        if isinstance(key, str):
            key = key.encode()
        return hmac.new(key, f"teacher-destruction:{g.canonical_context.user_id}".encode(),
                        "sha256").hexdigest()

    with limiter.shared_limit("3 per hour", scope="teacher-destruction", key_func=teacher_key):
        pass


def _sanitize_csv_field(value):
    """Prevent CSV injection by prefixing risky leading characters."""

    if value is None:
        return ""

    text = str(value)
    if text.startswith(("=", "+", "-", "@")):
        return f"'{text}"
    return text


def _sanitize_roster_text(value):
    """Normalize inbound roster text before persisting it."""

    if value is None:
        return ""

    text = bleach.clean(str(value), tags=[], attributes={}, strip=True, strip_comments=True)
    return html.unescape(text.strip())


def _get_admin_owned_join_codes(canonical_context):
    """Return active class economies for the current admin via membership."""
    if canonical_context is None or not getattr(canonical_context, "user_id", None):
        return []
    user_id = canonical_context.user_id

    class_ids = [
        class_id
        for (class_id,) in (
            db.session.query(ClassEconomy.class_id)
            .join(Seat, Seat.class_id == ClassEconomy.class_id)
            .filter(Seat.user_id == user_id, Seat.role == 'teacher')
            .distinct()
            .all()
        )
        if class_id
    ]
    return [code for code in (get_display_join_code(class_id) for class_id in class_ids) if code]


def _admin_owns_class(canonical_context, class_id):
    """Return True when the admin has an active seat membership for the class."""
    if canonical_context is None or not getattr(canonical_context, "user_id", None) or not class_id:
        return False
    user_id = canonical_context.user_id

    return db.session.query(
        sa.exists().where(
            sa.and_(
                Seat.user_id == user_id,
                Seat.class_id == class_id,
                Seat.role == 'teacher',
            )
        )
    ).scalar()


def _gate_seconds(value, cast):
    """A gate timer value, or 0 (which fails the gate) when it is unusable.

    `float("nan") < 10` is False, so a non-finite value would satisfy a
    "too short" check; `int(float("inf"))` raises OverflowError, and so does
    `math.isfinite` on an int beyond float range.
    """
    try:
        seconds = cast(value)
        return seconds if math.isfinite(seconds) else 0
    except (TypeError, ValueError, OverflowError):
        return 0


def _validate_destruction_gate(data, expected_phrase):
    """Require timed in-app gate proof for destructive operations."""
    phrase = str((data or {}).get("gate_phrase", "")).strip().upper()
    if phrase != expected_phrase:
        return jsonify({
            "status": "error",
            "message": "Confirmation failed: confirmation phrase did not match."
        }), 400

    countdown_seconds = _gate_seconds((data or {}).get("gate_countdown_seconds", 0), int)
    hold_seconds = _gate_seconds((data or {}).get("gate_hold_seconds", 0), float)

    if countdown_seconds < 30:
        return jsonify({
            "status": "error",
            "message": "Deletion blocked: 30-second safety countdown is required."
        }), 400

    if hold_seconds < 10:
        return jsonify({
            "status": "error",
            "message": "Deletion blocked: 10-second hold is required."
        }), 400

    return None


# ---------------------------------------------------------------------------
# Destruction confirmation presentation (INV-CORE-000 §III.4)
#
# Deletion authority always comes from the canonical context. The helpers below
# produce *human-readable confirmation phrases only*. A display name returned
# here MUST NOT be used for lookup, authorization, or target resolution.
# ---------------------------------------------------------------------------


def _teacher_display_name(canonical_context):
    """Lawful Identity display read for the authenticated teacher.

    Reads the seat-bound ``identity_profiles`` row through the canonical view
    builder. Returns ``None`` when no display identity is resolvable so callers
    can fall back safely — never to an internal ``users.id``.
    """
    seat_id = getattr(canonical_context, "seat_id", None)
    class_id = getattr(canonical_context, "class_id", None)
    if not seat_id or not class_id:
        return None

    profile = build_identity_profile_view(seat_id, class_id)
    if not profile:
        return None

    return (profile.full_name or "").strip() or None


def _account_delete_confirmation_phrase(canonical_context):
    """Confirmation phrase for teacher account deletion.

    Presentation only. Derived from the Identity display read; falls back to a
    non-identity phrase rather than exposing internal identifiers.
    """
    display_name = _teacher_display_name(canonical_context)
    if not display_name:
        return "DELETE MY ACCOUNT"
    return f"DELETE {display_name}'S ACCOUNT".upper()


def _class_display_label(class_row):
    """Lawful Class display read. Presentation only."""
    display_name = (getattr(class_row, "display_name", None) or "").strip()
    if display_name:
        return display_name
    return get_display_join_code(class_row.class_id) or "THIS CLASS"


def _class_delete_confirmation_phrase(class_row):
    """Confirmation phrase for class destruction. Presentation only."""
    return f"DELETE {_class_display_label(class_row)}".upper()


def _class_deletion_destroys_principal(user_id, class_id):
    """True when destroying ``class_id`` leaves this principal with no seat.

    Class teardown destroys the class's seats, including the teacher's
    administrative one. A ``users`` row holding no seat anywhere is an invariant
    violation, so the last seat going means the principal goes with it
    (DOM-IDEN-005 §V.6, §VI — no exception exists for teachers). Deleting a
    teacher's final class is therefore terminal account destruction rather than
    single-class destruction: a different FEAT, and only one may run per request.

    The test is "any seat in any other class", not "any other owned class": a
    teacher seated as a student elsewhere still has a seat to justify existence.
    """
    retained_seat = (
        db.session.query(Seat.id)
        .filter(Seat.user_id == user_id, Seat.class_id != class_id)
        .first()
    )
    return retained_seat is None


_STUDENT_DETAIL_NAV_TTL_SECONDS = 300


def _student_detail_nav_serializer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="cth-student-detail-nav-v1")


def _issue_student_detail_nav_token(*, context, actor_public_id: str, class_id: str | None = None) -> str:
    payload = {
        "actor_public_id": str(actor_public_id),
        "class_id": str(class_id) if class_id else None,
        "user_id": str(getattr(context, "user_id", "") or ""),
    }
    return _student_detail_nav_serializer().dumps(payload)


def _read_student_detail_nav_token(token: str) -> dict | None:
    token = (token or "").strip()
    if not token:
        return None
    try:
        payload = _student_detail_nav_serializer().loads(
            token,
            max_age=_STUDENT_DETAIL_NAV_TTL_SECONDS,
        )
    except (BadSignature, SignatureExpired):
        return None
    return payload if isinstance(payload, dict) else None


def _attendance_interval_page(intervals, *, context, seat_id, class_id, actor_public_id):
    """Paginate completed PROD projections, never a truncated scan timeline.

    The signed chronological cursor is bound to the same principal and target
    as student navigation. Newly recorded attendance cannot shift older pages.
    """
    serializer = URLSafeTimedSerializer(
        current_app.config["SECRET_KEY"], salt="cth-attendance-detail-page-v1"
    )
    scope = {
        "user_id": str(context.user_id),
        "class_id": str(class_id), "seat_id": int(seat_id),
    }
    cursor = request.args.get("attendance_cursor")
    boundary = None
    if cursor:
        try:
            payload = serializer.loads(cursor, max_age=3600)
            if not isinstance(payload, dict) or any(payload.get(k) != v for k, v in scope.items()):
                abort(404)
            key = payload.get("before")
            if not isinstance(key, list) or len(key) != 3:
                abort(404)
            boundary = (datetime.fromisoformat(key[0]), int(key[1]), int(key[2]))
        except (BadSignature, SignatureExpired, ValueError, TypeError, OverflowError):
            abort(404)

    def interval_key(interval):
        return (interval.closed_at, interval.opening_event_id, interval.closing_event_id)

    completed = sorted(
        (interval for interval in intervals if interval.closing_event_id is not None),
        key=interval_key, reverse=True,
    )
    def before_cursor(interval):
        # Lexicographic (closed_at, opening_event_id, closing_event_id) < boundary.
        if canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="same_instant",
            candidate=interval.closed_at, reference=boundary[0],
        ).is_same:
            return interval_key(interval)[1:] < boundary[1:]
        return canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
            candidate=interval.closed_at, reference=boundary[0],
        ).is_earlier

    remaining = [interval for interval in completed if boundary is None or before_cursor(interval)]
    page = remaining[:50]
    nav = _issue_student_detail_nav_token(context=context, actor_public_id=actor_public_id, class_id=class_id)
    base_args = {"actor_public_id": actor_public_id, "nav": nav, "tab": "attendance"}
    older_url = None
    if len(remaining) > 50:
        last_key = interval_key(page[-1])
        token = serializer.dumps({**scope, "before": [last_key[0].isoformat(), last_key[1], last_key[2]]})
        older_url = url_for("admin.student_detail_public", **base_args, attendance_cursor=token, _anchor="attendance")
    newest_url = url_for("admin.student_detail_public", **base_args, _anchor="attendance") if cursor else None
    return page, older_url, newest_url, len(completed)


def _resolve_student_detail_seat(actor_public_id: str, context) -> Seat | None:
    selected_class_id = (getattr(context, "class_id", None) or "").strip()
    # No class scope, no answer. The class filter used to be conditional, so a
    # request without canonical context fell back to the lowest-id seat holding
    # this public_id anywhere in the system — resolving a student out of a class
    # the teacher may not own. Class scope is mandatory, never best-effort.
    if not selected_class_id:
        return None

    return Seat.query.filter(
        Seat.role == "student",
        Seat.public_id == actor_public_id,
        Seat.class_id == selected_class_id,
    ).first()


def _build_student_detail_url(actor_public_id: str, context) -> str | None:
    seat = _resolve_student_detail_seat(str(actor_public_id), context)
    if not seat or not seat.public_id:
        return None
    nav_token = _issue_student_detail_nav_token(
        context=context,
        actor_public_id=seat.public_id,
        class_id=seat.class_id,
    )
    return url_for("admin.student_detail_public", actor_public_id=seat.public_id, nav=nav_token)


def _redirect_to_student_detail(actor_public_id: str, context):
    detail_url = _build_student_detail_url(actor_public_id, context)
    if not detail_url:
        abort(404)
    return redirect(detail_url)


@admin_bp.app_context_processor
def inject_student_detail_url():
    # A template hook the framework calls, so it may read the request's context.
    context = getattr(g, "canonical_context", None)

    def student_detail_url(actor_public_id: str) -> str:
        detail_url = _build_student_detail_url(actor_public_id, context)
        return detail_url or url_for("admin.students")

    return {"student_detail_url": student_detail_url}


def _get_table_names() -> set[str]:
    """Return the set of table names for the current engine, using a module-level cache."""
    db_url = str(db.engine.url)
    with _table_names_cache_lock:
        if db_url not in _table_names_cache:
            # Use the session's own connection rather than acquiring a fresh one from
            # the engine.  Acquiring a separate connection (and returning it) causes
            # SQLAlchemy to issue a ROLLBACK on the shared connection when using
            # StaticPool (e.g. SQLite in-memory during tests), which silently undoes
            # any changes already flushed by the current session.
            conn = db.session.connection()
            inspector = sa.inspect(conn)
            _table_names_cache[db_url] = set(inspector.get_table_names())
        return _table_names_cache[db_url]


def _get_table_columns(table_name: str) -> set[str]:
    """Return the set of column names for a table on the current engine."""
    db_url = str(db.engine.url)
    cache_key = (db_url, table_name)
    with _table_names_cache_lock:
        if cache_key not in _table_columns_cache:
            conn = db.session.connection()
            inspector = sa.inspect(conn)
            _table_columns_cache[cache_key] = {
                column["name"] for column in inspector.get_columns(table_name)
            }
        return _table_columns_cache[cache_key]


# Post-hoc class-timezone confirmation machinery: DELETED — every class is now
# born with a confirmed IANA timezone at creation (classes.class_timezone is
# NOT NULL and immutable). The confirmation modal, session queue, and
# set_class_timezone route only existed because timezone used to be optional.

# _ensure_join_code_anchors: DELETED — v1 bridge function that treated join_code
# as primary identity (violates INV-IDEN-001: class_id is canonical, join_code is alias),
# created classes outside the FEAT layer (violates DOM-CLASS-001: FEAT-CLASS-001 owns
# class creation), and allowed join_code-first class creation (inverted authority).
# Class creation now goes through FEAT-CLASS-001 (classroom_setup.create_class()),
# and existence checks through get_class_economy() guards.

# _generate_unique_teacher_join_code: DELETED — join code generation is internal to
# FEAT-CLASS-001; routes should not generate join codes independently.


# _link_student_to_admin: DELETED — v1 bridge function that violated INV-IDEN-001
# (join_code-first class creation), bypassed FEAT layer, and had a live bug
# (passed user_id int where canonical_context object expected).
# Roster seat provisioning is owned by FEAT-IDEN-006.


def _get_feature_settings(class_id=None):
    """
    Get class-scoped feature settings for a specific class.
    """
    if not class_id:
        return ClassFeature.defaults_dict()
    scoped_features = get_class_feature_settings(None, class_id=class_id)
    if scoped_features:
        return scoped_features["features"]
    return ClassFeature.defaults_dict()


def _build_economy_snapshot_from_analysis(class_id, checker, analysis):
    return {
        "class_id": class_id,
        "policy_mode": checker.policy_mode,
        "analysis_payload": _serialize_economy_analysis_payload(analysis, class_id=class_id),
    }


def _json_safe_value(value):
    if isinstance(value, Decimal):
        if value == value.to_integral_value():
            return int(value)
        return float(value)
    if isinstance(value, (list, tuple)):
        return [_json_safe_value(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_safe_value(item) for key, item in value.items()}
    return value


def _economy_analysis_schedule(snapshot=None, *, class_id, now_utc=None, frozen=True):
    """The class's current analysis windows, in class time (INV-ARC-015 §X.2).

    Week and month are the resolver's calendar periods (SPEC-TIME-001 §IX.11:
    weeks start Monday), never derived here. Without a class there is no class
    time to state, so there is no schedule.
    """
    if not class_id:
        return None

    week, month = (
        canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=SimpleNamespace(class_id=class_id),
            primitive="evaluation_period_boundaries",
            period=period,
            reference_time_utc=now_utc,
        )
        for period in ("week", "month")
    )
    weekly_window_start, next_weekly_refresh = week.boundary_start_utc, week.boundary_end_utc
    monthly_window_start, next_monthly_refresh = month.boundary_start_utc, month.boundary_end_utc
    last_updated = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="localize_timestamp", timestamp=snapshot.effective_at,
    ).local_timestamp if snapshot and snapshot.effective_at else week.canonical_now_utc
    return {
        'frozen': frozen,
        'last_updated_at': last_updated.isoformat(),
        'refresh_timezone': week.display_timezone,
        'weekly_refresh_label': 'Monday 12:00 AM',
        'monthly_refresh_label': '1st of each month 12:00 AM',
        'weekly_window_start_at': weekly_window_start.isoformat(),
        'monthly_window_start_at': monthly_window_start.isoformat(),
        'next_weekly_refresh_at': next_weekly_refresh.isoformat(),
        'next_monthly_refresh_at': next_monthly_refresh.isoformat(),
    }


def _serialize_economy_analysis_payload(analysis, *, class_id, snapshot=None, now_utc=None, frozen=True):
    warnings_by_level = {
        'critical': [],
        'warning': [],
        'info': [],
    }
    warning_items = []

    for warning in analysis.warnings:
        warning_payload = {
            'feature': warning.feature,
            'level': warning.level.value,
            'message': warning.message,
            'current_value': _json_safe_value(warning.current_value),
            'recommended_min': _json_safe_value(warning.recommended_min),
            'recommended_max': _json_safe_value(warning.recommended_max),
            'cwi_ratio': _json_safe_value(warning.cwi_ratio),
        }
        warning_items.append(warning_payload)
        warnings_by_level[warning.level.value].append(warning_payload)

    if analysis.cwi is None:
        # CWI unconfigured — return a stripped payload; consumers must render the
        # "configure expected weekly hours on Economic Engine" warning.
        return {
            'status': 'cwi_unconfigured',
            'cwi': None,
            'is_balanced': False,
            'budget_survival_test_passed': False,
            'weekly_savings': 0,
            'warnings': warnings_by_level,
            'warning_items': warning_items,
            'recommendations': {},
            'cwi_breakdown': None,
            'analysis_schedule': _economy_analysis_schedule(snapshot, class_id=class_id, now_utc=now_utc, frozen=frozen),
        }
    return {
        'status': 'success',
        'cwi': _json_safe_value(analysis.cwi.cwi),
        'is_balanced': analysis.is_balanced,
        'budget_survival_test_passed': analysis.budget_survival_test_passed,
        'weekly_savings': _json_safe_value(analysis.weekly_savings),
        'warnings': warnings_by_level,
        'warning_items': warning_items,
        'recommendations': _json_safe_value(analysis.recommendations),
        'cwi_breakdown': {
            'pay_rate_per_hour': float(analysis.cwi.pay_rate_per_minute) * 60,
            'pay_rate_per_minute': float(analysis.cwi.pay_rate_per_minute),
            'expected_weekly_hours': float(analysis.cwi.expected_weekly_minutes) / 60.0,
            'expected_weekly_minutes': float(analysis.cwi.expected_weekly_minutes),
            'notes': _json_safe_value(analysis.cwi.notes),
        },
        'analysis_schedule': _economy_analysis_schedule(snapshot, class_id=class_id, now_utc=now_utc, frozen=frozen),
    }


def _deserialize_economy_analysis_payload(payload):
    if not payload:
        return None

    warnings = []
    for warning in payload.get('warning_items', []):
        warnings.append(SimpleNamespace(
            feature=warning.get('feature'),
            message=warning.get('message'),
            current_value=warning.get('current_value'),
            recommended_min=warning.get('recommended_min'),
            recommended_max=warning.get('recommended_max'),
            cwi_ratio=warning.get('cwi_ratio'),
            level=SimpleNamespace(value=warning.get('level', 'info')),
        ))

    breakdown = payload.get('cwi_breakdown')
    if payload.get('status') == 'cwi_unconfigured' or not breakdown:
        cwi = None
    else:
        cwi = SimpleNamespace(
            cwi=payload.get('cwi'),
            pay_rate_per_minute=breakdown.get('pay_rate_per_minute'),
            expected_weekly_minutes=breakdown.get('expected_weekly_minutes'),
            notes=breakdown.get('notes') or [],
        )
    return SimpleNamespace(
        cwi=cwi,
        is_balanced=payload.get('is_balanced'),
        budget_survival_test_passed=payload.get('budget_survival_test_passed'),
        weekly_savings=payload.get('weekly_savings'),
        warnings=warnings,
        recommendations=payload.get('recommendations') or {},
        analysis_schedule=payload.get('analysis_schedule') or {},
    )


def _current_economy_snapshot_inputs(checker, payroll_settings, expected_weekly_hours=None):
    pay_rate = Decimal(str(payroll_settings.pay_rate or 0)).quantize(Decimal('0.0001'))
    source_hours = expected_weekly_hours
    if source_hours is None:
        # expected_weekly_hours lives on EconomicEngine (canonical per DOM-CLASS-002).
        # Returns None when unconfigured — snapshot is undefined in that case.
        source_hours = _resolve_expected_weekly_hours(payroll_settings)
    if source_hours is None:
        return None
    hours = Decimal(str(source_hours)).quantize(Decimal('0.01'))
    return {
        'policy_mode': checker.policy_mode,
        'pay_rate': pay_rate,
        'expected_hours': hours,
    }


def _resolve_expected_weekly_hours(payroll_settings) -> float | None:
    """Read expected_weekly_hours from the EconomicEngine governing payroll for this class.

    Returns None when the teacher has not configured a value. CWI is undefined in
    that case; callers must handle None (typically by disabling pricing guidance
    with a warning that expected_weekly_hours must be set on the Economic Engine page).
    """
    from app.services.class_configuration_query_service import resolve_expected_weekly_hours
    class_id = getattr(payroll_settings, 'class_id', None)
    return resolve_expected_weekly_hours(class_id) if class_id else None


def _economy_snapshot_matches_inputs(snapshot, *, expected_inputs):
    if not snapshot:
        return False
    return (
        snapshot.policy_mode == expected_inputs['policy_mode']
        and Decimal(str(snapshot.pay_rate)).quantize(Decimal('0.0001')) == expected_inputs['pay_rate']
        and Decimal(str(snapshot.expected_hours)).quantize(Decimal('0.01')) == expected_inputs['expected_hours']
    )


def _get_frozen_economy_analysis_payload(
    canonical_context,
    checker,
    payroll_settings,
    *,
    rent_settings=None,
    insurance_policies=None,
    fines=None,
    store_items=None,
    expected_weekly_hours=None,
    persist_snapshot=False,
):
    user_id = canonical_context.user_id if canonical_context and getattr(canonical_context, "user_id", None) else None
    expected_inputs = _current_economy_snapshot_inputs(
        checker,
        payroll_settings,
        expected_weekly_hours=expected_weekly_hours,
    )
    class_id = getattr(payroll_settings, "class_id", None)
    if expected_inputs is None:
        # CWI is undefined without expected_weekly_hours on EconomicEngine.
        # Return an empty analysis payload so consumers can render the
        # "configure CWI to enable pricing recommendations" warning.
        payload = {
            'status': 'cwi_unconfigured',
            'cwi': None,
            'warnings': [],
            'snapshot_cached': False,
        }
        return payload, None
    analysis = checker.analyze_economy(
        payroll_settings=payroll_settings,
        rent_settings=rent_settings,
        insurance_policies=insurance_policies,
        fines=fines,
        store_items=store_items,
        expected_weekly_hours=float(expected_inputs['expected_hours']),
    )

    if class_id and expected_weekly_hours is None:
        payload = _serialize_economy_analysis_payload(analysis, class_id=class_id, frozen=True)
        payload['analysis_schedule'] = _economy_analysis_schedule(None, class_id=class_id, frozen=False)
        payload['snapshot_cached'] = False
        return payload, None

    payload = _serialize_economy_analysis_payload(analysis, class_id=class_id, frozen=False)
    payload['snapshot_cached'] = False
    return payload, None


def _resolve_payroll_settings_for_class_id(canonical_context, class_id):
    if not class_id:
        return None
    return current_payroll_setting(class_id)


def _resolve_rent_settings_for_class_id(class_id, policy_uuid=None):
    if policy_uuid:
        scoped_policy = RentSettings.query.filter_by(policy_uuid=policy_uuid).first()
        if scoped_policy:
            return scoped_policy
    if not class_id:
        return None
    # Economic Engine guidance evaluates the latest configured policy. A bill
    # cycle may still point at an older frozen policy, but that historical
    # snapshot must not keep warning against a configuration the teacher has
    # already superseded. Historical obligations resolve their own policy_uuid
    # and do not use this helper.
    latest_policy = get_rent_settings(class_id)
    if latest_policy:
        return latest_policy
    # bill_cycles carries every obligation family, discriminated by internal_ref.
    # Selecting the class's newest cycle row picks up insurance cycles too, and
    # their policy_uuid names an InsurancePolicy that no rent lookup can resolve.
    from app.services.obligations_service import get_latest_bill_cycle
    current_cycle = get_latest_bill_cycle(f"rent:{class_id}")
    if current_cycle and current_cycle.policy_uuid:
        cycled = RentSettings.query.filter_by(policy_uuid=current_cycle.policy_uuid).first()
        if cycled:
            return cycled
    # Fallback: no bill_cycle yet (brand-new class, or rent enabled but
    # never assessed). Return the class's CURRENT rent policy so downstream
    # analyzers (economic engine, pricing recommendations, rebalance planner)
    # can still evaluate the live configuration. Without this fallback,
    # out-of-range rent goes undetected on any class that hasn't hit its first
    # assessment yet. `rent_settings` is append-only, so this must resolve the
    # newest IN_USE row rather than an arbitrary historical one.
    return get_rent_settings(class_id)


def _resolve_economic_engine_for_class_id(class_id):
    if not class_id:
        return None
    return get_current_economic_engine(class_id)


def _format_money(value):
    if value is None:
        return "-"
    return f"${Decimal(str(value)):.2f}"


def _warning_to_alignment(level_value):
    if level_value == 'critical':
        return 'significantly_off'
    if level_value == 'warning':
        return 'slightly_off'
    return 'aligned'


def _max_alignment(statuses):
    rank = {'aligned': 0, 'slightly_off': 1, 'significantly_off': 2}
    return max(statuses, key=lambda item: rank.get(item, 0)) if statuses else 'aligned'


def _warning_feature_prefixes_for_policy(policy):
    title = getattr(policy, 'title', '')
    return {
        f'Insurance: {title}',
        f'Coverage: {title}',
        f'Period Cap: {title}',
        f'Waiting Period: {title}',
    }


def _is_actionable_economy_warning(warning):
    level = getattr(getattr(warning, 'level', None), 'value', None) or getattr(warning, 'level', None)
    return level in {'critical', 'warning'}


def _is_bypassed_economy_warning(warning, rent_settings, insurance_policies, store_items):
    feature = getattr(warning, 'feature', '')
    if feature == 'Rent' and rent_settings and getattr(rent_settings, 'bypass_cwi_warnings', False):
        return True

    for policy in insurance_policies or []:
        if getattr(policy, 'bypass_cwi_warnings', False) and feature in _warning_feature_prefixes_for_policy(policy):
            return True

    for item in store_items or []:
        if getattr(item, 'bypass_cwi_warnings', False) and feature == f'Store Item: {item.name}':
            return True

    return False


def _filter_economy_health_warnings(analysis, rent_settings, insurance_policies, fines, store_items):
    filtered = []
    for warning in analysis.warnings if analysis else []:
        if not _is_actionable_economy_warning(warning):
            continue
        if _is_bypassed_economy_warning(warning, rent_settings, insurance_policies, store_items):
            continue
        filtered.append(warning)

    warnings_by_level = {'critical': [], 'warning': [], 'info': []}
    warnings_by_feature = {}
    for warning in filtered:
        warnings_by_level[warning.level.value].append(warning)
        warnings_by_feature.setdefault(warning.feature, []).append(warning)

    insurance_prefixes = set()
    for policy in insurance_policies or []:
        if getattr(policy, 'bypass_cwi_warnings', False):
            continue
        insurance_prefixes.update(_warning_feature_prefixes_for_policy(policy))

    summary_rows = []

    def add_summary(label, count, link_label, link_href):
        if count <= 0:
            return
        summary_rows.append({
            'label': label,
            'count': count,
            'link_label': link_label,
            'link_href': link_href,
        })

    add_summary(
        'Rent',
        len([w for w in filtered if w.feature == 'Rent']) if rent_settings else 0,
        'Adjust rent',
        url_for('admin.rent_settings') if rent_settings else None,
    )
    add_summary(
        'Insurance',
        len([w for w in filtered if w.feature in insurance_prefixes]),
        'Review insurance',
        url_for('admin.insurance_management'),
    )
    add_summary(
        'Fees',
        len([w for w in filtered if w.feature.startswith('Fine:')]) if fines else 0,
        'Review payroll fines',
        url_for('admin.payroll'),
    )
    add_summary(
        'Store',
        len([w for w in filtered if w.feature.startswith('Store Item:')]) if store_items else 0,
        'Update store',
        url_for('admin.store_management'),
    )

    return filtered, warnings_by_level, warnings_by_feature, summary_rows


def _build_policy_summary(class_scope, analysis, rent_settings, insurance_policies, fines, *, warnings=None):
    # Policy mode is canonical on EconomicEngine (DOM-CLASS-002).
    # FeatureSettings row is still used for `economy_policy_updated_at` display metadata.
    settings_row = get_feature_settings_row_for_class(class_scope.get('class_id'), create=False)
    policy_mode = get_active_policy_mode_for_class(class_scope.get('class_id'))

    categories = []

    def add_category(key, label, warnings):
        if not warnings:
            return
        severity = _max_alignment([_warning_to_alignment(w.level.value) for w in warnings])
        categories.append({
            'key': key,
            'label': label,
            'status': severity,
            'warning_count': len(warnings),
        })

    warning_items = warnings if warnings is not None else (analysis.warnings if analysis else [])
    add_category('rent', 'Rent', [w for w in warning_items if w.feature == 'Rent'] if rent_settings else [])
    add_category(
        'insurance',
        'Insurance',
        [w for w in warning_items if w.feature.startswith(('Insurance:', 'Coverage:', 'Period Cap:', 'Waiting Period:'))] if insurance_policies else []
    )
    add_category('fine', 'Fees', [w for w in warning_items if w.feature.startswith('Fine:')] if fines else [])
    overall_status = _max_alignment([category['status'] for category in categories])

    return {
        'settings_row': settings_row,
        'mode': policy_mode,
        'profile': POLICY_MODES[policy_mode],
        'categories': categories,
        'overall_status': overall_status,
        'is_aligned': overall_status == 'aligned',
        'updated_at': getattr(settings_row, 'economy_policy_updated_at', None),
        'has_pending_economy_change': get_pending_rebalance_effective_at(class_scope.get('class_id')) is not None,
    }


def _extract_pending_rebalance_effective_at(class_id) -> datetime | None:
    """The soonest date a recorded economy change takes effect (DOM-CLASS-003 §X)."""
    return get_pending_rebalance_effective_at(class_id)


def _safe_rebalance_owner_url(endpoint):
    try:
        return url_for(endpoint)
    except RuntimeError:
        # Pure preview unit tests do not create a Flask application context.
        return None


def _honor_cwi_opt_out(row, policy):
    """Keep an opted-out price's calculated range, but offer no change (SPEC-ECON-003 §4.8)."""
    if getattr(policy, 'bypass_cwi_warnings', False):
        del row['change']
        row.update(
            selectable=False,
            advisory_only=True,
            message=f"CWI warnings are turned off for this price. Edit it in {row['owner_label']} to change it.",
        )
    return row


def _build_rebalance_preview(canonical_context, class_id, checker, cwi, rent_settings, insurance_policies, store_items=None):
    preview_items = []

    # Insurance is deliberately advisory here. Premium determines the policy's
    # payout/coverage terms, so changing it from the Economic Engine would
    # silently alter an insurance contract. Surface only out-of-band policies
    # and send the teacher to the owning management flow.
    if insurance_policies:
        from app.services.economic_engine import premium_currency_band, resolve_insurance
        from app.services.insurance_policy_service import normalize_insurance_type
        from app.services.insurance_premium_helper import _AUTHORING_DAYS

        for policy in insurance_policies:
            if policy.premium is None:
                continue
            current = Decimal(str(policy.premium))
            product = normalize_insurance_type(policy.insurance_type)
            # The policy's own billing cadence, not a hardcoded weekly period: a
            # MONTHLY-billed premium must be compared against a MONTHLY-scaled band
            # (SPEC-ECON-003 §4.5.2), the same normalization
            # build_insurance_premium_helper() uses for the authoring form.
            charge_frequency = (str(getattr(policy, 'charge_frequency', None) or 'WEEKLY')).strip().upper()
            authoring_days = _AUTHORING_DAYS.get(charge_frequency, _AUTHORING_DAYS['WEEKLY'])
            recommendation = resolve_insurance(
                product=product,
                cwi=cwi,
                mode=getattr(checker, 'policy_mode', 'default'),
                coverage_period=charge_frequency.lower(),
                covered_calendar_days=None if charge_frequency == 'WEEKLY' else authoring_days,
            )
            if recommendation.cwi is None:
                continue
            minimum, maximum = premium_currency_band(recommendation)
            if minimum <= current <= maximum:
                continue
            preview_items.append({
                'key': f"insurance:{policy.policy_uuid}",
                'label': f"Insurance: {policy.title or policy.tier_name or 'Policy'}",
                'owner_label': 'Insurance',
                'owner_url': _safe_rebalance_owner_url('admin.insurance_management'),
                'current': _format_money(current),
                'recommended': f"{_format_money(minimum)}–{_format_money(maximum)}",
                'apply_by_default': False,
                'selectable': False,
                'advisory_only': True,
                'message': 'Edit this policy in Insurance Management; Economic Engine cannot rebalance insurance premiums.',
            })

    if rent_settings:
        custom_frequency_unit = getattr(rent_settings, 'custom_frequency_unit', None)
        # The same band the rent page quotes and the balance warning judges
        # against. Scaling the already-rounded weekly figure here proposed a
        # rebalance target a cent off the one the page recommends (INV-ARC-022).
        rent_band = checker.rent_band(
            cwi,
            rent_settings.frequency_type,
            rent_settings.custom_frequency_value,
            custom_frequency_unit,
        )
        recommended_amount = rent_band['recommended']
        cadence = frequency_label(
            rent_settings.frequency_type,
            custom_frequency_value=rent_settings.custom_frequency_value,
            custom_frequency_unit=custom_frequency_unit,
        )
        current_amount = Decimal(str(rent_settings.rent_amount or 0))
        # Rebalance is an out-of-range review, not a recommendation-to-midpoint
        # prompt. A value at either canonical boundary is already aligned and
        # must not produce a row merely because it differs from the midpoint.
        if current_amount < rent_band['min'] or current_amount > rent_band['max']:
            preview_items.append(_honor_cwi_opt_out({
                'key': 'rent',
                'label': 'Rent',
                'owner_label': 'Rent',
                'owner_url': _safe_rebalance_owner_url('admin.rent_settings'),
                'current': f"{_format_money(current_amount)} {cadence}",
                'recommended': (
                    f"{_format_money(rent_band['min'])}–{_format_money(rent_band['max'])} {cadence}"
                ),
                'apply_by_default': False,
                'change': {
                    'type': 'rent',
                    'class_id': class_id,
                    'current_value': str(current_amount),
                    'new_value': str(recommended_amount),
                },
                'recommended_value': str(recommended_amount),
                'recommended_min': str(rent_band['min']),
                'recommended_max': str(rent_band['max']),
            }, rent_settings))

        late_penalty = Decimal(str(getattr(rent_settings, 'late_penalty_amount', 0) or 0))
        fine_band = checker.fine_band(cwi)
        if hasattr(rent_settings, 'late_penalty_amount') and (late_penalty < fine_band['min'] or late_penalty > fine_band['max']):
            midpoint = ((fine_band['min'] + fine_band['max']) / Decimal('2')).quantize(Decimal('0.01'))
            preview_items.append(_honor_cwi_opt_out({
                'key': 'rent-late-penalty', 'label': 'Rent: Late penalty',
                'owner_label': 'Rent', 'owner_url': _safe_rebalance_owner_url('admin.rent_settings'),
                'current': _format_money(late_penalty),
                'recommended': f"{_format_money(fine_band['min'])}–{_format_money(fine_band['max'])}",
                'apply_by_default': False, 'recommended_value': str(midpoint),
                'recommended_min': str(fine_band['min']), 'recommended_max': str(fine_band['max']),
                'change': {'type': 'rent_late_penalty', 'class_id': class_id,
                           'current_value': str(late_penalty), 'new_value': str(midpoint)},
            }, rent_settings))

    role_bands = checker.store_role_bands(cwi)
    for product in store_items or []:
        if product.price is None:
            continue
        role = next((key for key in role_bands if key.value == product.economic_role), None)
        band = role_bands.get(role) if role else None
        if not band:
            continue
        current = Decimal(str(product.price))
        if band['min'] <= current <= band['max']:
            continue
        midpoint = ((band['min'] + band['max']) / Decimal('2')).quantize(Decimal('0.01'))
        preview_items.append(_honor_cwi_opt_out({
            'key': f"store:{product.product_lineage_uuid}",
            'label': f"Store: {product.name}",
            'owner_label': 'Store',
            'owner_url': _safe_rebalance_owner_url('admin.store_management'),
            'current': _format_money(current),
            'recommended': f"{_format_money(band['min'])}–{_format_money(band['max'])}",
            'apply_by_default': False,
            'recommended_value': str(midpoint),
            'recommended_min': str(band['min']),
            'recommended_max': str(band['max']),
            'change': {
                'type': 'store_item', 'class_id': class_id,
                'product_lineage_uuid': product.product_lineage_uuid,
                'current_value': str(current), 'new_value': str(midpoint),
            },
        }, product))

    return preview_items


def _load_economy_rebalance_context(canonical_context, class_id):
    """Load class-scoped payroll/rent/insurance settings for economy rebalance.

    Returns (payroll_settings, rent_settings, insurance_policies) for the canonical
    class. All lookups are class_id-authoritative; no v1 block scoping.
    """
    selected_class_id = (class_id or "").strip() or None
    if not selected_class_id:
        raise InvariantViolation("Missing canonical class_id for economy rebalance context.")

    payroll_settings = _resolve_payroll_settings_for_class_id(canonical_context, selected_class_id)
    rent_settings = _resolve_rent_settings_for_class_id(selected_class_id)
    # The insurance definitions offered today: the class's IN_USE rows of its own
    # definition table (DOM-POL-001 §VI.0), not a mirror of them.
    from app.services.insurance_definition_service import IN_USE, list_insurance_definitions
    insurance_policies = list_insurance_definitions(
        class_id=selected_class_id, availability_states=[IN_USE]
    )

    return payroll_settings, rent_settings, insurance_policies


def _check_onboarding_redirect():
    """Onboarding status is derived live — no redirect needed."""
    return None


def _normalize_claim_credentials_for_admin(canonical_context) -> int:
    """No-op: seat claim credential normalization is no longer needed.

    Returns 0 always.
    """
    return 0


def _get_validated_teacher_class_options(user_id: int) -> list[dict]:
    """Return teacher-owned classes validated by canonical seat ownership."""
    if not user_id:
        return []

    class_rows = (
        db.session.query(ClassEconomy.class_id, ClassEconomy.display_name)
        .filter(ClassEconomy.teacher_user_id == user_id)
        .order_by(ClassEconomy.created_at.asc(), ClassEconomy.class_id.asc())
        .all()
    )
    if not class_rows:
        return []

    class_ids = [class_id for class_id, _display_name in class_rows if class_id]
    teacher_seats = {
        seat.class_id: seat
        for seat in Seat.query.filter(
            Seat.class_id.in_(class_ids),
            Seat.user_id == user_id,
            Seat.role == "teacher",
        ).all()
        if seat.class_id
    }
    options = []
    for class_id, display_name in class_rows:
        if not class_id:
            continue
        # Resolve the canonical seat for this class; fail closed if missing.
        seat = teacher_seats.get(class_id)
        if not seat:
            continue
        join_code = get_display_join_code(class_id)
        options.append(
            {
                "class_id": class_id,
                "join_code": join_code,
                "display_name": display_name or join_code or class_id,
                "seat_id": seat.id,
            }
        )
    return options


@admin_bp.route('/select-class-context', methods=['GET', 'POST'])
def select_class_context():
    """Explicit teacher class-selection gate before dashboard access."""
    ctx = getattr(g, "canonical_context", None)
    if not ctx:
        flash("Admin session is invalid. Please log in again.", "error")
        return redirect(url_for("admin.login"))

    # This surface is not behind @admin_required, so it takes the credential gate itself.
    if ctx.actor_role == "teacher":
        gated = teacher_credential_gate_response(ctx.user_id)
        if gated is not None:
            return gated

    raw_options = _get_validated_teacher_class_options(ctx.user_id)
    if not raw_options:
        return redirect(url_for("admin.onboarding"))

    if request.method == "POST":
        # Only the selection runs inside FEAT-IDEN-009; a FEAT commits on exit,
        # and rendering the selector must not (INV-ARC-007: GET must be pure).
        return _apply_teacher_class_selection(ctx, raw_options)

    from app.services.identity.builders import build_admin_class_selection_view
    from app.utils.display_name_session import get_admin_display_name_cache
    admin_name = get_admin_display_name_cache(user_id=ctx.user_id)
    class_selection_view = build_admin_class_selection_view(admin_name, raw_options)
    return render_template(
        "admin_select_class_context.html",
        class_selection_view=class_selection_view,
    )


@requires_feat_context("FEAT-IDEN-009", key_per_call=True)
def _apply_teacher_class_selection(ctx, raw_options):
    """The submitted class selection: move the teacher's canonical pointers."""
    selected_class_id = (request.form.get("class_id") or "").strip()
    selected = next((item for item in raw_options if item["class_id"] == selected_class_id), None)
    if not selected:
        flash("Invalid class selection.", "error")
        from app.services.identity.builders import build_admin_class_selection_view
        from app.utils.display_name_session import get_admin_display_name_cache
        admin_name = get_admin_display_name_cache(user_id=ctx.user_id)
        class_selection_view = build_admin_class_selection_view(admin_name, raw_options)
        return render_template(
            "admin_select_class_context.html",
            class_selection_view=class_selection_view,
        ), 400

    session["last_activity"] = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc.isoformat()
    from app.services.identity_service import lock_session_target, session_is_current
    user = lock_session_target(
        ctx.user_id, class_id=selected["class_id"], seat_id=selected["seat_id"], role="teacher",
    )
    if not session_is_current(user, session.get("current_session_nonce")):
        return redirect(url_for("admin.login"))
    if user:
        # Move BOTH canonical pointers together. Updating last_active_class_id
        # alone leaves last_active_seat_id pointing at the previous class's
        # teacher seat, which the context resolver rejects with ContextMismatch
        # (seat.class_id != last_active_class_id) — the class switch then fails.
        # `selected["seat_id"]` is the teacher seat for the newly chosen class,
        # validated by _get_validated_teacher_class_options.
        from app.services.identity_service import select_teacher_class_fields
        select_teacher_class_fields(user, class_id=selected["class_id"], seat_id=selected["seat_id"])
        # A teacher has a distinct Seat + IdentityProfile per class, so
        # switching classes switches identity. Invalidate the session
        # identity caches carried over from the previous class, then
        # re-establish the display name from the newly selected class's
        # teacher profile so the layout renders the correct identity on the
        # next request (the canonical context is already re-pointed above).
        clear_admin_display_name_cache()
        clear_teacher_display_name_cache()
        new_profile = IdentityProfile.query.filter_by(
            seat_id=selected["seat_id"]
        ).first()
        if new_profile:
            set_admin_display_name_cache(
                user_id=user.id,
                display_name=new_profile.full_name,
            )
    return redirect(url_for("admin.dashboard"))

@admin_bp.route('/')
@admin_required
def dashboard():
    """Admin dashboard with statistics, pending actions, and recent activity."""
    ctx = getattr(g, "canonical_context", None)
    if not ctx:
        flash("Admin session is invalid. Please log in again.", "error")
        return redirect(url_for("admin.login"))

    class_options = _get_validated_teacher_class_options(ctx.user_id)
    current_class_id = (getattr(getattr(g, "canonical_context", None), "class_id", None) or "").strip()
    if not current_class_id:
        if not class_options:
            return redirect(url_for("admin.onboarding"))
        return redirect(url_for("admin.select_class_context"))

    current_class_validated = any(option["class_id"] == current_class_id for option in class_options)
    if not current_class_validated:
        if not class_options:
            return redirect(url_for("admin.onboarding"))
        return redirect(url_for("admin.select_class_context"))

    # Check if teacher needs onboarding
    onboarding_redirect = _check_onboarding_redirect()
    if onboarding_redirect:
        return onboarding_redirect
    current_user_id = ctx.user_id

    temporal_now = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_time",
    )
    now = temporal_now.canonical_now_utc

    # INV-ARC-007: dashboard GET must remain read-only.
    # Daily-limit auto tap-out is handled by scheduled tasks only.

    # V2 canonical single-context invariant: every dashboard metric is scoped to
    # exactly one class — the active canonical class (current_class_id, validated
    # above). Teacher ownership authorizes access to the class but never widens
    # the read to other classes the teacher owns.
    active_class_id = current_class_id

    # Claimed seats only. An unclaimed seat is a teacher-provisioned placeholder
    # whose runtime participation is not activated (DOM-IDEN-005 §VII,
    # INV-CORE-000 §Constraints); unclaim keeps its economic facts but restores
    # that placeholder state. Counting it here reported a student body and an
    # economy value that Banking and Payroll — both scoped to claimed seats —
    # contradicted for the same class.
    seats = Seat.query.filter(
        Seat.class_id == active_class_id,
        Seat.role == 'student',
        Seat.claimed_at.isnot(None),
    ).all()
    total_students = len(seats)

    # Seat-based name lookup for templates (keyed by seat_id)
    seat_profiles = {
        p.seat_id: p for p in
        IdentityProfile.query.filter(
            IdentityProfile.seat_id.in_([s.id for s in seats])
        ).all()
    } if seats else {}

    class_seat_pairs = [(seat.class_id, seat.id) for seat in seats]
    batch_balances = get_batch_balances_by_class_seat(class_seat_pairs)

    # Sum up balances
    total_balance_decimal = Decimal('0.00')
    for bal in batch_balances.values():
        total_balance_decimal += Decimal(bal['checking_cents']) / 100
        total_balance_decimal += Decimal(bal['savings_cents']) / 100

    total_balance = float(total_balance_decimal)
    avg_balance = total_balance / total_students if total_students > 0 else 0

    # Pending actions - count all types of pending approvals (scoped by class_id)
    # Oldest first, the order the queue is worked in. The same reader backs
    # the Store page's Redemptions tab, so the two can never disagree.
    # Both wait on the teacher, so both count: a redemption to decide, or an
    # immediate-use purchase to deliver and mark complete (DOM-STORE-001
    # §VIII.E.3). They share the dashboard's Redemptions list, which shows the
    # five oldest, so only those are built; the totals are counts.
    pending_redemptions = redemption_query_service.list_pending_redemptions(active_class_id, limit=5)
    pending_acknowledgements = redemption_query_service.list_pending_acknowledgements(active_class_id, limit=5)
    pending_redemptions_count = (
        redemption_query_service.get_pending_redemption_count(active_class_id)
        + redemption_query_service.get_pending_acknowledgement_count(active_class_id)
    )
    pending_hall_pass_requests = list_open_hall_pass_requests(ctx)
    pending_hall_passes_count = len(pending_hall_pass_requests)
    pending_insurance_claims = (
        InsuranceClaim.query
        .filter(
            InsuranceClaim.class_id == active_class_id,
            InsuranceClaim.status == 'SUBMITTED',
        )
        .order_by(InsuranceClaim.submitted_at.desc(), InsuranceClaim.claim_id.desc())
        .all()
    )
    pending_insurance_claims_count = len(pending_insurance_claims)
    total_pending_actions = (
        pending_redemptions_count
        + pending_hall_passes_count
        + pending_insurance_claims_count
    )

    # Get recent items for each pending type (limited for display)
    recent_hall_passes = [
        SimpleNamespace(
            id=pending_request.request_id,
            seat_id=pending_request.requested_by_seat_id,
            reason=pending_request.destination,
            request_time=pending_request.requested_at_utc,
        )
        for pending_request in pending_hall_pass_requests[:5]
    ]
    recent_insurance_claims = [
        SimpleNamespace(
            claim_id=claim.claim_id,
            seat_id=claim.target_seat_id,
            description=(claim.claim_basis or {}).get('description', 'Insurance claim'),
            claim_amount=(claim.claim_basis or {}).get('amount') or claim.result_amount,
            filed_date=claim.submitted_at,
        )
        for claim in pending_insurance_claims[:5]
    ]

    recent_redemptions = sorted(
        pending_redemptions + pending_acknowledgements,
        key=lambda view: (view.submitted_at is not None, view.submitted_at),
    )[:5]

    # Recent transactions (limited to 5 for display)
    # Claimed seats only, like every other figure on this page. `seats` above is
    # already the claimed roster for this class.
    claimed_seat_ids = [seat.id for seat in seats]
    recent_transactions = (
        Transaction.query
        .filter(Transaction.class_id == active_class_id)
        .filter(Transaction.seat_id.in_(claimed_seat_ids) if claimed_seat_ids else sa.false())
        .order_by(Transaction.timestamp.desc())
        .limit(5)
        .all()
    )
    # "Today" is the class-local day (INV-ARC-015 §VIII.1), not the UTC day.
    today_start_db = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=SimpleNamespace(class_id=active_class_id),
        primitive="evaluation_day_boundaries",
    ).boundary_start_utc
    total_transactions_today = (
        Transaction.query
        .filter(Transaction.class_id == active_class_id)
        .filter(Transaction.seat_id.in_(claimed_seat_ids) if claimed_seat_ids else sa.false())
        .filter(
            Transaction.timestamp >= today_start_db,
            )
        .count()
    )

    # Recent PROD attendance facts for the active canonical class.
    raw_logs = (
        db.session.query(AttendanceSession, Seat, IdentityProfile, ClassEconomy)
        .join(Seat, AttendanceSession.target_seat_id == Seat.id)
        .outerjoin(
            IdentityProfile,
            sa.and_(
                IdentityProfile.seat_id == AttendanceSession.target_seat_id,
                IdentityProfile.class_id == AttendanceSession.class_id,
            ),
        )
        .join(ClassEconomy, AttendanceSession.class_id == ClassEconomy.class_id)
        .filter(
            AttendanceSession.class_id == ctx.class_id,
            # Attendance kept from before an unclaim stays on the seat but is no
            # longer displayed (DOM-IDEN-002 §VIII).
            Seat.role == "student",
            Seat.claimed_at.isnot(None),
        )
        .order_by(AttendanceSession.timestamp.desc(), AttendanceSession.id.desc())
        .limit(5)
        .all()
    )
    recent_logs = []
    for log, seat, profile, class_row in raw_logs:
        recent_logs.append({
            'id': log.id,
            'seat_id': log.target_seat_id,
            'student_name': (profile.full_name if profile else 'Unknown'),
            'period': class_row.section or '',
            'timestamp': log.timestamp,
            'reason': log.reason_code,
            'status': log.status
        })

    # --- Payroll Info (class-scoped via canonical seats) ---
    payroll_preview = _build_payroll_preview_state(seats, g.canonical_context)
    payroll_summary = payroll_preview["total_summary"]
    payroll_updated_at = payroll_preview["latest_updated_at"]
    total_payroll_estimate = sum(payroll_summary.values())

    # The next payroll date is derived, never stored (DOM-PROD-001 §XV.5): the
    # same derivation the automatic-payroll job fires on, so this card cannot
    # state a schedule the scheduler will not run.
    #
    # This previously projected a date from the last payroll run (+14 days) and,
    # with no runs to project from, invented "the next Friday". None is a
    # legitimate answer and the template renders it as "Not scheduled": an
    # unconfigured schedule must not display as a scheduled one, the same rule
    # `/health/status` holds by reporting UNKNOWN rather than healthy.
    next_payroll_date = derive_class_next_payroll_date(active_class_id) if active_class_id else None

    # v2: DOB-based recovery setup prompt is disabled.
    show_recovery_setup = False

    # Prompt teachers to upgrade insurance policies to the new tiered design.
    show_insurance_tier_prompt = False
    show_insurance_tier_prompt = False

    # DOM-PROD-001 §XV.6: composed by the view model from the owning domains.
    unpaid_work_notice = build_unpaid_work_notice_view(active_class_id)

    # INV-ARC-022 §V.8: every time reaches the template as text.
    from app.services.ledger.builders import build_transaction_time_displays
    from app.services.payroll.builders import (
        add_hall_pass_time_displays, build_attendance_time_displays, build_payroll_schedule_time_displays,
    )
    from app.services.store.builders import build_insurance_claim_time_displays, build_redemption_time_displays
    add_hall_pass_time_displays(ctx, recent_hall_passes)

    return render_template(
        'admin_dashboard.html',
        **_missed_premium_notice(ctx, class_options),
        **build_payroll_schedule_time_displays(
            ctx, next_payroll_date=next_payroll_date, payroll_updated_at=payroll_updated_at,
        ),
        redemption_time_displays=build_redemption_time_displays(ctx, recent_redemptions),
        insurance_claim_time_displays=build_insurance_claim_time_displays(ctx, recent_insurance_claims),
        transaction_time_displays=build_transaction_time_displays(ctx, recent_transactions),
        attendance_time_displays=build_attendance_time_displays(ctx, [log for log, *_ in raw_logs]),
        show_recovery_setup=show_recovery_setup,
        # Quick stats
        total_students=total_students,
        total_balance=total_balance,
        avg_balance=avg_balance,
        total_pending_actions=total_pending_actions,
        pending_redemptions_count=pending_redemptions_count,
        pending_hall_passes_count=pending_hall_passes_count,
        pending_insurance_claims_count=pending_insurance_claims_count,
        total_transactions_today=total_transactions_today,
        # Payroll info
        total_payroll_estimate=total_payroll_estimate,
        payroll_updated_at=payroll_updated_at,
        next_payroll_date=next_payroll_date,
        # Limited data for cards
        recent_redemptions=recent_redemptions,
        recent_hall_passes=recent_hall_passes,
        recent_insurance_claims=recent_insurance_claims,
        recent_transactions=recent_transactions,
        recent_logs=recent_logs,
        # Lookup table (v2: keyed by seat_id → IdentityProfile)
        seat_profiles=seat_profiles,
        show_insurance_tier_prompt=show_insurance_tier_prompt,
        payroll_correction_pending=class_has_pending_correction(active_class_id),
        unpaid_work_notice=unpaid_work_notice,
        current_page="dashboard"
    )


@admin_bp.route('/notices/unpaid-work/dismiss', methods=['POST'])
@admin_required
def dismiss_unpaid_work_notice():
    """Record that the class's teacher dismissed the unpaid-work notice (FEAT-CLASS-008).

    The class is the active canonical class. The form's ``class_id`` is the class
    the notice was rendered for; it is checked against the active class and
    refused on mismatch, never used to pick one. The FEAT does not re-check the
    notice's condition: a dismissal after payroll setup is recorded harmlessly
    (DOM-PROD-001 §XV.6).
    """
    from app.feats.class_configuration import execute_acknowledge_unpaid_work_notice
    from app.forms import DismissUnpaidWorkNoticeForm
    from app.services.unpaid_work_notice_view_model import RETURN_PAGES

    form = DismissUnpaidWorkNoticeForm()
    return_endpoint = RETURN_PAGES.get((form.next.data or '').strip(), 'admin.dashboard')
    if not form.validate_on_submit():
        flash("That request expired. Reload the page and try again.", "error")
        return redirect(url_for(return_endpoint))

    ctx = g.canonical_context
    class_id = (getattr(ctx, "class_id", None) or "").strip()
    posted_class_id = (form.class_id.data or "").strip()
    if not class_id or posted_class_id != class_id:
        flash("Switch to the selected class before making changes.", "error")
        return redirect(url_for(return_endpoint))
    if verify_teacher_owns_class(class_id, ctx.user_id) is None:
        abort(403)

    result = execute_acknowledge_unpaid_work_notice(canonical_context=ctx, class_id=class_id)
    if not result.success:
        current_app.logger.warning(
            "FEAT-CLASS-008 refused: %s", result.error_code,
        )
        abort(403)
    flash("Got it. This notice won't appear again for this class.", "success")
    return redirect(url_for(return_endpoint))


# -------------------- AUTHENTICATION --------------------

@admin_bp.route('/login', methods=['GET', 'POST'])
@limiter.limit("10 per minute")
def login():
    """Admin login with TOTP authentication.

    Opening this page changes no session (INV-ARC-007); a successful sign-in
    replaces whatever principal the session held.
    """
    form = AdminLoginForm()
    if form.validate_on_submit():
        # Ingress gate: username is guessable/enumerable and this is an
        # unauthenticated entry point (widget was rendering here already via
        # the global turnstile_site_key context processor, but nothing was
        # ever verifying it server-side).
        turnstile_token = request.form.get('cf-turnstile-response')
        if not verify_turnstile_token(turnstile_token, get_real_ip()):
            flash("Security verification failed. Please complete the check and try again.", "error")
            return render_template("admin_login.html", form=form)
        # The per-account and replay budgets (audit S5) are charged only once
        # Turnstile has passed: as route decorators they would run in
        # Flask-Limiter's before_request hook, ahead of the Turnstile check
        # above, letting an attacker spend a known account's whole budget
        # with no token at all. limiter.limit() used as a context manager
        # checks and increments on __enter__ (its __exit__ is a no-op), so
        # this block need not wrap the rest of the function.
        with limiter.limit("5 per 5 minutes", key_func=login_account_limit_key()), \
                limiter.limit("1 per 2 minutes", key_func=login_totp_replay_limit_key()):
            pass
        username = normalize_auth_username(form.username.data)
        totp_code = form.totp_code.data.strip()
        user = find_canonical_user_by_auth_username(username, expected_role="teacher")
        if user:
            try:
                decrypted_secret = decrypt_totp(user.totp_secret_encrypted)
            except (TypeError, ValueError):
                current_app.logger.warning("Admin login failed: invalid encrypted TOTP secret")
                decrypted_secret = None

            if decrypted_secret:
                try:
                    totp_valid = pyotp.TOTP(decrypted_secret).verify(totp_code, valid_window=1)
                except (TypeError, ValueError):
                    totp_valid = False
                if totp_valid:
                    attempt_token = secrets.token_urlsafe(32)
                    user_id, generation = user.id, user.credential_generation
                    lookup = user.username_lookup_hash
                    with FEATContext(
                        "FEAT-IDEN-009",
                        idempotency_key=f"identity:teacher-login:{user.id}:{attempt_token}",
                    ):
                        from app.services.teacher_lifecycle import record_teacher_sign_in
                        from app.services.credential_lifecycle import evaluate_totp_code
                        from app.services.identity_service import lock_principal, lock_session_target
                        user = lock_principal(user_id, "teacher")
                        if (not user or user.credential_generation != generation
                                or user.username_lookup_hash != lookup or not evaluate_totp_code(user, totp_code)):
                            flash("Invalid credentials or TOTP code.", "error")
                            return redirect(url_for("admin.login"))
                        class_options = []
                        if not (user.last_active_class_id and user.last_active_seat_id):
                            class_options = _get_validated_teacher_class_options(user.id)
                            if len(class_options) == 1:
                                target = class_options[0]
                                if not lock_session_target(user.id, role="teacher", class_id=target["class_id"],
                                                           seat_id=target["seat_id"]) or not evaluate_totp_code(user, totp_code):
                                    flash("Invalid credentials or TOTP code.", "error")
                                    return redirect(url_for("admin.login"))
                        user = record_teacher_sign_in(user.id)
                        session.clear()
                        establish_teacher_session(user)
                        login_at = canonical_temporal_resolver(
                            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
                        ).canonical_now_utc.isoformat()
                        session["login_time"] = login_at
                        session["last_activity"] = login_at
                        session["admin_auth_username"] = username
                        _login_display = user.get_display_username()
                        if user.last_active_seat_id:
                            _seat = db.session.get(Seat, user.last_active_seat_id)
                            if _seat and _seat.identity_profile:
                                _login_display = _seat.identity_profile.full_name
                        set_admin_display_name_cache(user_id=user.id, display_name=_login_display)
                        flash("Admin login successful.")
                        next_url = safe_redirect_target(
                            request.args.get("next"), url_for("admin.dashboard")
                        )
                        # If user already has a last_active_class_id, go straight to dashboard
                        if user.last_active_class_id and user.last_active_seat_id:
                            return redirect(next_url)

                        if not class_options:
                            return redirect(url_for("admin.onboarding"))

                        if len(class_options) == 1:
                            only_class = class_options[0]
                            from app.services.identity_service import select_teacher_class_fields
                            select_teacher_class_fields(
                                user, class_id=only_class["class_id"], seat_id=only_class["seat_id"],
                            )
                            return redirect(next_url)

                        return redirect(url_for("admin.select_class_context"))
        flash("Invalid credentials or TOTP code.", "error")
        return redirect(url_for("admin.login", next=request.args.get("next")))
    return render_template("admin_login.html", form=form)



@admin_bp.route('/signup', methods=['GET', 'POST'])
def signup():
    """
    Teacher signup — 3-step class-first flow.

    Step 1 (GET /signup): Class creation form (class name, section, teacher display name).
    Step 1 (POST /signup with signup_step=class_setup): Validates and stages
        encrypted class/display data on the server; no identity is created.
    Step 2 (POST /signup with username, no totp_code): Username validation, generates TOTP secret,
        shows QR code.
    Step 3 (POST /signup with totp_code): Validates TOTP, atomically creates
        User + Class + teacher Seat + class-scoped display profile, then redirects.
    """
    is_json = request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"

    # ---- Determine which step we're on ----
    signup_step = request.form.get("signup_step", "")
    is_totp_submission = "totp_code" in request.form and signup_step != "class_setup"
    is_class_setup = signup_step == "class_setup"

    # ---- STEP 1: Class creation ----
    if request.method == "GET" or (request.method == "POST" and is_class_setup):
        from app.forms import AdminClassSetupForm
        form = AdminClassSetupForm()

        if request.method == "POST" and form.validate_on_submit():
            # Validate ToS
            if request.form.get("tos_agreed") != "true":
                flash("You must agree to the Terms of Service and Privacy Policy.", "error")
                return redirect(url_for("admin.signup"))

            # Validate Turnstile
            turnstile_token = request.form.get("cf-turnstile-response") or request.form.get("turnstile_token")
            if not verify_turnstile_token(turnstile_token, get_real_ip()):
                flash("Security verification failed. Please complete Turnstile and try again.", "error")
                return redirect(url_for("admin.signup"))

            class_display_name = form.class_display_name.data.strip()
            section = (form.section.data or "").strip() or None
            # "Your display name" is one label over two boxes; the backend stores
            # a first + last name. Same two-box capture as the authenticated
            # add-class path.
            teacher_first_name = form.first_name.data.strip()
            teacher_last_name = form.last_name.data.strip()

            # Timezone is a required creation step: validate/canonicalize now so
            # the class is staged born-confirmed. Fail closed on a bad value.
            from app.services.classroom_setup import canonicalize_class_timezone
            try:
                class_timezone = canonicalize_class_timezone(form.class_timezone.data)
            except ValueError:
                flash("Please choose a valid time zone for your class.", "error")
                return render_template(
                    "admin_signup_class.html",
                    form=form,
                    timezone_choices=pytz.common_timezones,
                    turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
                )

            # Stage only. The class, teacher, seat, and profile are created
            # together after username and TOTP verification.
            from app.feats.teacher_signup_feat import stage_signup
            session['teacher_signup_nonce'] = stage_signup(
                previous_nonce=session.get('teacher_signup_nonce'),
                metadata=dict(class_display_name=class_display_name, section=section,
                    teacher_first_name=teacher_first_name, teacher_last_name=teacher_last_name,
                    class_timezone=class_timezone),
                correlation_id=generate_correlation_id(), idempotency_key='teacher-signup:stage')

            # Render step 2 (username form)
            form = AdminSignupForm()
            return render_template(
                "admin_signup.html",
                form=form,
                turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
            )

        # GET (and invalid step-1 POST fall-through): show step 1 (class creation)
        return render_template(
            "admin_signup_class.html",
            form=form,
            timezone_choices=pytz.common_timezones,
            turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
        )

    # ---- Guard: steps 2/3 require class context from step 1 ----
    from app.feats.teacher_signup_feat import read_signup, prepare_totp, complete_signup
    pending = read_signup(session.get('teacher_signup_nonce'))
    if pending is None:
        flash("Please start by creating your class.", "error")
        return redirect(url_for("admin.signup"))

    # ---- STEP 2: Username ----
    if not is_totp_submission:
        form = AdminSignupForm()
        if form.validate_on_submit():
            # Ingress gate: step 1's Turnstile pass only proves a human reached
            # this session once. Nothing else re-checks it, so a session that
            # cleared step 1 could otherwise loop this step to enumerate
            # usernames indefinitely.
            turnstile_token = request.form.get('cf-turnstile-response')
            if not verify_turnstile_token(turnstile_token, get_real_ip()):
                flash("Security verification failed. Please complete the check and try again.", "error")
                return render_template(
                    "admin_signup.html",
                    form=form,
                    turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
                )

            username = normalize_auth_username(form.username.data)

            if _auth_username_exists(username):
                flash("Username is not available. Please choose another.", "error")
                return render_template(
                    "admin_signup.html",
                    form=form,
                    turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
                )

            totp_secret = prepare_totp(nonce=session.get('teacher_signup_nonce'), username=username,
                correlation_id=generate_correlation_id(), idempotency_key='teacher-signup:totp')
            if not totp_secret:
                flash("Session expired. Please start over.", "error")
                return redirect(url_for("admin.signup"))

            totp_uri = pyotp.totp.TOTP(totp_secret).provisioning_uri(name=username, issuer_name="Classroom Economy Admin")
            img = qrcode.make(totp_uri)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            buf.seek(0)
            img_b64 = base64.b64encode(buf.read()).decode("utf-8")

            totp_form = AdminTOTPConfirmForm()
            totp_form.username.data = username
            from app.services.identity.builders import build_totp_setup_view
            totp_view = build_totp_setup_view(totp_secret, img_b64, [])
            return render_template(
                "admin_signup_totp.html",
                form=totp_form,
                totp_view=totp_view,
                turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
            )
        # Invalid form submission — re-render step 2
        return render_template(
            "admin_signup.html",
            form=form,
            turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
        )

    # ---- STEP 3: TOTP verification → create User → bind to class ----
    form = AdminTOTPConfirmForm()
    if not form.validate_on_submit():
        flash("Invalid submission. Please try again.", "error")
        return redirect(url_for("admin.signup"))

    username = normalize_auth_username(form.username.data)
    totp_code = form.totp_code.data.strip()
    totp_secret = pending.get("totp_secret")

    if not totp_secret or pending.get("username") != username:
        flash("Session expired. Please start over.", "error")
        return redirect(url_for("admin.signup"))

    def _rerender_totp_step(flash_message):
        flash(flash_message, "error")
        totp_uri = pyotp.totp.TOTP(totp_secret).provisioning_uri(name=username, issuer_name="Classroom Economy Admin")
        img = qrcode.make(totp_uri)
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        buf.seek(0)
        img_b64 = base64.b64encode(buf.read()).decode("utf-8")
        totp_form = AdminTOTPConfirmForm()
        totp_form.username.data = username
        from app.services.identity.builders import build_totp_setup_view
        totp_view = build_totp_setup_view(totp_secret, img_b64, [])
        return render_template(
            "admin_signup_totp.html",
            form=totp_form,
            totp_view=totp_view,
            turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
        )

    # Ingress gate: this is the actual account-creation commit. Same reasoning
    # as step 2 -- one upfront Turnstile pass must not license unlimited
    # attempts at the terminal step of the flow. Re-render step 3 (not a
    # redirect to step 1) so a failed check doesn't discard the username/TOTP
    # progress already staged this session.
    turnstile_token = request.form.get('cf-turnstile-response')
    if not verify_turnstile_token(turnstile_token, get_real_ip()):
        return _rerender_totp_step("Security verification failed. Please complete the check and try again.")

    # Verify TOTP
    totp = pyotp.TOTP(totp_secret)
    if not totp.verify(totp_code):
        return _rerender_totp_step("Invalid TOTP code. Please try again.")

    # Check ToS
    tos_agreed = request.form.get("tos_agreed") == "true"
    if not tos_agreed:
        flash("You must agree to the Terms of Service and Privacy Policy.", "error")
        return redirect(url_for("admin.signup"))

    try:
        completed = complete_signup(nonce=session.get('teacher_signup_nonce'),
            username=username, totp_code=totp_code, correlation_id=generate_correlation_id(),
            idempotency_key='teacher-signup:complete')
    except ValueError:
        flash("Username is not available. Please choose another.", "error")
        return redirect(url_for("admin.signup"))
    if not completed:
        flash("Session expired. Please start over.", "error")
        return redirect(url_for("admin.signup"))
    session.pop('teacher_signup_nonce', None)

    flash("Account created successfully! Please log in with your username and authenticator.", "success")
    return redirect(url_for("admin.login"))


@admin_bp.route('/recover', methods=['GET', 'POST'])
@limiter.limit("5 per hour", methods=["POST"])  # GET only renders the form; only POST resolves guessable (join_code, username) pairs
def recover():
    from app.feats.teacher_recovery_feat import MIN_CLAIMED_STUDENTS_PER_CLASS, begin_attempt
    form = AdminRecoveryForm()
    if request.method == 'POST' and form.validate_on_submit():
        # Ingress gate: (join_code, username) pairs are guessable/enumerable
        # and this is the unauthenticated entry point of the whole recovery flow.
        turnstile_token = request.form.get('cf-turnstile-response')
        if not verify_turnstile_token(turnstile_token, get_real_ip()):
            flash("Security verification failed. Please complete the check and try again.", "error")
            return render_template(
                'admin_recover.html', form=form,
                recovery_min_students=MIN_CLAIMED_STUDENTS_PER_CLASS,
                turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
            )
        joins, usernames = request.form.getlist('join_code[]'), request.form.getlist('student_username[]')
        if joins and len(joins) == len(usernames):
            result = begin_attempt(pairs=list(zip(joins, usernames)),
                current_request_id=session.get('recovery_request_id'),
                attempt_nonce=session.get('teacher_recovery_attempt_nonce'), correlation_id=generate_correlation_id(),
                idempotency_key='teacher-recovery:begin')
            if result:
                session['recovery_request_id'] = result['id']
                session['teacher_recovery_attempt_nonce'] = result['nonce']
                if result['existing']:
                    return redirect(url_for('admin.recovery_status'))
                return render_template('admin_recovery_prepare.html', class_refs=result['class_refs'])
        flash('Unable to begin recovery. Check all entries or resume your existing recovery attempt.', 'error')
    return render_template(
        'admin_recover.html', form=form,
        recovery_min_students=MIN_CLAIMED_STUDENTS_PER_CLASS,
        turnstile_site_key=current_app.config.get("TURNSTILE_SITE_KEY"),
    )


@admin_bp.route('/recovery/select-class', methods=['POST'])
@limiter.limit('30 per hour')
def recovery_select_class():
    from app.feats.teacher_recovery_feat import select_class_recipients
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    classroom = ClassEconomy.query.filter_by(class_public_id=str(data.get('class_ref', ''))).first()
    success = select_class_recipients(request_id=session.get('recovery_request_id'),
        attempt_nonce=session.get('teacher_recovery_attempt_nonce'), class_id=classroom.class_id if classroom else None,
        correlation_id=generate_correlation_id(), idempotency_key='teacher-recovery:select-class')
    return jsonify(ready=success)


@admin_bp.route('/recovery/submit-class-code', methods=['POST'])
@limiter.limit('10 per hour')
def recovery_submit_class_code():
    from app.feats.teacher_recovery_feat import confirm_class
    data = request.get_json(silent=True)
    data = data if isinstance(data, dict) else {}
    classroom = ClassEconomy.query.filter_by(class_public_id=str(data.get('class_ref', ''))).first()
    received = confirm_class(request_id=session.get('recovery_request_id'),
        attempt_nonce=session.get('teacher_recovery_attempt_nonce'), class_id=classroom.class_id if classroom else None,
        code=str(data.get('code','')).strip(), correlation_id=generate_correlation_id(),
        idempotency_key='teacher-recovery:submit-class-code')
    return jsonify(received=received)


@admin_bp.route('/recovery-status', methods=['GET'])
def recovery_status():
    from app.feats.teacher_recovery_feat import attempt_status
    status = attempt_status(session.get('recovery_request_id'), session.get('teacher_recovery_attempt_nonce'))
    if status is None:
        flash('Recovery is unavailable. Resume or begin recovery again.', 'error')
        return redirect(url_for('admin.recover'))
    return render_template(
        'admin_recovery_status.html',
        # Recovery deadlines are system time (SPEC-TIME-001 §IV, §X): shown in UTC.
        status=build_recovery_status_view(None, status),
    )


def _render_teacher_recovery_setup(form, authorized):
    secret, username = authorized['secret'], authorized['username']
    uri = pyotp.TOTP(secret).provisioning_uri(name=username, issuer_name="Classroom Economy Admin")
    buf = io.BytesIO()
    qrcode.make(uri).save(buf, format='PNG')
    return render_template('admin_reset_credentials.html', form=form, show_qr=True,
        qr_b64=base64.b64encode(buf.getvalue()).decode('utf-8'), totp_secret=secret, new_username=username)


@admin_bp.route('/reset-credentials', methods=['GET', 'POST'])
@limiter.limit("10 per hour")
def reset_credentials():
    """
    Reset teacher username and TOTP after verifying student recovery codes.
    Security: On ANY failed attempt, ALL codes are invalidated and must be regenerated.
    Rate limited to prevent brute force attempts on recovery codes.
    """
    recovery_request_id = session.get('recovery_request_id')
    if not recovery_request_id:
        flash("No active recovery request found.", "error")
        return redirect(url_for('admin.recover'))

    recovery_request = get_recovery_request_by_id(recovery_request_id)
    if not recovery_request or recovery_request.status != 'pending' or not canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than",
        candidate=recovery_request.expires_at,
        reference=canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        ).canonical_now_utc,
    ).is_later:
        flash("Invalid or expired recovery request.", "error")
        return redirect(url_for('admin.recover'))

    form = AdminResetCredentialsForm()
    if request.method == 'POST' and form.validate_on_submit():
        from app.feats.teacher_recovery_feat import authorize_setup
        result = authorize_setup(request_id=recovery_request.id,
            attempt_nonce=session.get('teacher_recovery_attempt_nonce'),
            username=form.new_username.data, correlation_id=generate_correlation_id(),
            idempotency_key=f"teacher-recovery:authorize:{recovery_request.id}")
        if not result:
            session.pop('teacher_recovery_setup_nonce', None)
            flash("Recovery could not be verified. Collect fresh codes for every class and try again, or restart if the attempt expired.", "error")
            return redirect(url_for('admin.recovery_status'))
        totp_secret, new_username = result['secret'], result['username']
        session['teacher_recovery_setup_nonce'] = result['nonce']
        return _render_teacher_recovery_setup(form, result)

    from app.feats.teacher_recovery_feat import read_setup
    authorized = read_setup(recovery_request.id, session.get('teacher_recovery_setup_nonce'))
    if authorized:
        return _render_teacher_recovery_setup(form, authorized)

    return redirect(url_for('admin.recovery_status'))


@admin_bp.route('/confirm-reset', methods=['POST'])
@limiter.limit("10 per hour")
def confirm_reset():
    from app.feats.teacher_recovery_feat import complete_setup
    request_id = session.get('recovery_request_id')
    success = complete_setup(request_id=request_id,
        nonce=session.get('teacher_recovery_setup_nonce'),
        totp_code=request.form.get('totp_code', '').strip(),
        correlation_id=generate_correlation_id(),
        idempotency_key=f"teacher-recovery:complete:{request_id}") if request_id else False
    if not success:
        flash("Recovery could not be completed. Check the authenticator code or restart recovery.", "error")
        return redirect(url_for('admin.reset_credentials'))
    session.clear()
    flash("Your account has been reset. Sign in with your new username and authenticator code.", "success")
    return redirect(url_for('admin.login'))


@admin_bp.route('/save-recovery-progress', methods=['POST'])
@limiter.limit("10 per hour")
def save_recovery_progress():
    from app.feats.teacher_recovery_feat import save_progress
    request_id = session.get('recovery_request_id')
    pin = save_progress(request_id=request_id, attempt_nonce=session.get('teacher_recovery_attempt_nonce'),
        username='', correlation_id=generate_correlation_id(), idempotency_key='teacher-recovery:save')
    if pin is None:
        flash('Recovery progress could not be saved.', 'error')
        return redirect(url_for('admin.recover'))
    return render_template('admin_recovery_saved.html', resume_pin=pin, codes_saved=0,
        # Recovery deadlines are system time (SPEC-TIME-001 §IV, §X): shown in UTC.
        recovery=build_recovery_saved_view(None, get_recovery_request_by_id(request_id)))


@admin_bp.route('/resume-credentials', methods=['GET', 'POST'])
@limiter.limit("10 per hour")
def resume_credentials():
    """
    Resume recovery process with a previously saved PIN.
    """
    if request.method == 'GET':
        # Show PIN entry form
        return render_template("admin_resume_credentials.html")

    # Ingress gate: a bare 6-digit PIN (1,000,000 combinations) with no
    # session precondition is the single most guessable secret on the whole
    # recovery surface -- this endpoint had no Turnstile at all before now.
    turnstile_token = request.form.get('cf-turnstile-response')
    if not verify_turnstile_token(turnstile_token, get_real_ip()):
        flash("Security verification failed. Please complete the check and try again.", "error")
        return render_template("admin_resume_credentials.html")

    # POST: Verify PIN and load saved progress
    resume_pin = request.form.get('resume_pin', '').strip()

    if not resume_pin or len(resume_pin) != 6 or not resume_pin.isdigit():
        flash("Please enter a valid 6-digit resume PIN.", "error")
        return render_template("admin_resume_credentials.html")

    from app.feats.teacher_recovery_feat import resume_attempt
    result = resume_attempt(pin=resume_pin, correlation_id=generate_correlation_id(), idempotency_key='teacher-recovery:resume')
    if not result:
        flash('Invalid or expired resume PIN.', 'error')
        return render_template('admin_resume_credentials.html')
    session['recovery_request_id'] = result['id']
    session['teacher_recovery_attempt_nonce'] = result['nonce']
    session.pop('teacher_recovery_setup_nonce', None)
    return redirect(url_for('admin.recovery_status'))


@admin_bp.route('/setup-recovery', methods=['GET', 'POST'])
@admin_required
def setup_recovery():
    """v2: recovery setup no longer collects DOB."""
    if request.method == 'POST':
        flash("Recovery setup is already enabled without date-of-birth requirements.", "success")
        return redirect(url_for('admin.dashboard'))
    from app.feats.teacher_recovery_feat import MIN_CLAIMED_STUDENTS_PER_CLASS
    return render_template('admin_setup_recovery.html', recovery_min_students=MIN_CLAIMED_STUDENTS_PER_CLASS)


@admin_bp.route('/customizations', methods=['GET', 'POST'])
@admin_required
def customizations():
    """Teacher account customizations - configure display name and class labels."""
    ctx = g.canonical_context
    user_id = ctx.user_id
    seat_id = ctx.seat_id
    from app.models import User, Seat, IdentityProfile
    admin = db.session.get(User, user_id)
    if not admin:
        abort(404)

    teacher_seat = db.session.get(Seat, seat_id) if seat_id else None
    teacher_profile = teacher_seat.identity_profile if teacher_seat else None

    if request.method == 'POST':
        form_pairs = sorted((key, value) for key, value in request.form.items())
        payload_hash = hashlib.sha256(repr(form_pairs).encode("utf-8")).hexdigest()[:16]
        idempotency_key = f"feat:iden:admin-settings:{user_id}:{payload_hash}"

        db.session.rollback()
        with FEATContext("FEAT-IDEN-001", idempotency_key=idempotency_key):
            admin = db.session.get(User, user_id)
            teacher_seat = db.session.get(Seat, seat_id) if seat_id else None
            teacher_profile = teacher_seat.identity_profile if teacher_seat else None

            first_name = request.form.get('first_name', '').strip()
            last_name = request.form.get('last_name', '').strip()
            if teacher_profile:
                if first_name:
                    teacher_profile.first_name = first_name
                if last_name:
                    teacher_profile.last_name = last_name
            elif teacher_seat and first_name:
                teacher_profile = IdentityProfile(
                    seat_id=teacher_seat.id,
                    class_id=teacher_seat.class_id,
                    profile_type='teacher',
                    first_name=first_name,
                    last_name=last_name or '',
                )
                db.session.add(teacher_profile)

            class_id = ctx.class_id
            if class_id:
                cls = db.session.get(ClassEconomy, class_id)
                if cls:
                    new_display_name = request.form.get('class_display_name', '').strip()
                    new_section = request.form.get('class_section', '').strip()
                    cls.display_name = new_display_name if new_display_name else None
                    cls.section = new_section if new_section else None

        display_name = teacher_profile.full_name if teacher_profile else admin.get_display_username()
        set_admin_display_name_cache(user_id=admin.id, display_name=display_name)
        flash("Settings updated successfully!", "success")
        return redirect(url_for('admin.customizations'))

    # GET: Show settings form (scoped to current class)
    current_class = db.session.get(ClassEconomy, ctx.class_id) if ctx.class_id else None

    from app.services.identity.builders import build_account_created_on
    return render_template(
        'admin_customizations.html',
        admin=admin,
        account_created_on=build_account_created_on(ctx, admin),
        teacher_profile=teacher_profile,
        teacher_public_id=teacher_seat.public_id if teacher_seat else None,
        current_class=current_class,
        current_page='customizations',
        page_title='Class Customizations'
    )


@admin_bp.route('/logout', methods=['POST'])
def logout():
    """Admin logout.

    POST only, so the global CSRFProtect checks the token: a GET cannot end
    anyone's sign-in (INV-ARC-007). Voids the sign-in on the users row too.
    """
    clear_admin_display_name_cache()
    end_signed_in_session()
    flash("Logged out.")
    return redirect(url_for("admin.login"))


# -------------------- Rent privilege helpers --------------------

# NOTE: _build_rent_privileges_by_block was removed. It reconstructed rent
# privileges across a teacher's blocks (a block -> multiple-class fan-out), which
# is a class-isolation violation. block/section is display-only metadata and can
# never resolve to a class. Rent privileges are now computed per active class via
# _get_rent_privileges_for_student below, scoped to g.canonical_context.class_id.


def _get_rent_privileges_for_student(student, class_id, seat_id):
    """Return the privilege entitlements a student actually holds in this class.

    This reads granted entitlements rather than predicting them from rent
    configuration. The previous version listed every privilege the *policy*
    promised whenever the student's rent looked paid, so a teacher who added a
    rent-linked item mid-cycle immediately saw it credited to students who had
    never received it, and a grant that failed left no trace at all.

    ``acquisition_type`` already records why the student has the thing —
    ``PERK`` for a rent grant, ``PURCHASE`` for a shop purchase — so the source
    label is read off the event instead of being inferred.
    """
    rent_privileges = []
    if not class_id:
        return rent_privileges

    if not seat_id and student and student.identity_profile:
        seat_id = student.identity_profile.seat_id
    if not seat_id:
        return rent_privileges

    granted = EntitlementEvent.query.filter(
        EntitlementEvent.target_seat_id == seat_id,
        EntitlementEvent.class_id == class_id,
        EntitlementEvent.event_type == "GRANTED",
        EntitlementEvent.entitlement_type == "PRIVILEGE",
        EntitlementEvent.acquisition_type.in_(["PURCHASE", "PERK"]),
    ).all()
    if not granted:
        return rent_privileges

    # Drop anything already consumed, expired, or revoked, and any hall pass a
    # hall-pass log has used.
    from app.services.entitlement_read_service import ended_entitlement_ids

    terminal_ids = ended_entitlement_ids(class_id, [e.entitlement_id for e in granted])

    seen_lineages = set()
    for event in granted:
        if event.entitlement_id in terminal_ids:
            continue
        if event.product_id in seen_lineages:
            continue
        product = store_service.resolve_entitlement_product(event)
        if product is None:
            continue
        seen_lineages.add(event.product_id)
        rent_privileges.append({
            'name': product.name,
            'description': product.description,
            'source': 'rent' if event.acquisition_type == 'PERK' else 'purchased',
        })

    return rent_privileges


# -------------------- STUDENT MANAGEMENT --------------------

@admin_bp.route('/students')
@admin_required
def students():
    """Render the Student Management roster for the active canonical class.

    The page is served from one view model (MAP-UI-002): the route resolves
    scope and delegates, rather than assembling parallel per-seat dictionaries
    for the template to join.
    """
    from app.feats.teacher_recovery_feat import MIN_CLAIMED_STUDENTS_PER_CLASS
    from app.services.roster_view_model import build_class_roster_view

    current_class_id = (getattr(g.canonical_context, "class_id", None) or "").strip()
    if not current_class_id:
        # Class isolation (INV-ARC-004 §V.1): never substitute an arbitrary class
        # from the teacher's class set for the active class.
        flash("Select a class to manage its students.", "info")
        return redirect(url_for('admin.dashboard'))

    roster = build_class_roster_view(
        class_id=current_class_id,
        teacher_user_id=g.canonical_context.user_id,
        recovery_min_students=MIN_CLAIMED_STUDENTS_PER_CLASS,
        privilege_resolver=_get_rent_privileges_for_student,
    )
    if roster is None:
        flash("Select a class to manage its students.", "info")
        return redirect(url_for('admin.dashboard'))

    return render_template(
        'admin_students.html',
        roster=roster,
        current_page="students",
    )


@admin_bp.route('/current-class', methods=['POST'])
@admin_required
def set_current_class():
    """Set the current class using class_id as the backend session reference."""
    data = request.get_json(silent=True) or {}
    class_id = (data.get('class_id') or '').strip()
    if not class_id:
        return jsonify({'status': 'error', 'message': 'Class ID required'}), 400

    user_id = g.canonical_context.user_id
    class_row = verify_teacher_owns_class(class_id, user_id)
    if class_row is None:
        return jsonify({'status': 'error', 'message': 'Access denied'}), 403

    # Resolve the teacher's canonical seat in the target class. Both pointers must
    # move together: setting last_active_class_id without last_active_seat_id leaves
    # the seat pointing at the previous class, and the context resolver then rejects
    # the mismatch (ContextMismatch) — the switch silently fails on the next request.
    target_seat = Seat.query.filter_by(
        class_id=class_id, user_id=user_id, role="teacher"
    ).first()
    if target_seat is None:
        return jsonify({'status': 'error', 'message': 'Access denied'}), 403

    try:
        idempotency_key = f"feat:iden:set-current-class:{user_id}:{class_id}"
        with FEATContext("FEAT-IDEN-009", idempotency_key=idempotency_key):
            from app.services.identity_service import select_teacher_class_fields
            from app.services.identity_service import lock_session_target, session_is_current
            user = lock_session_target(user_id, class_id=class_id, seat_id=target_seat.id, role="teacher")
            if not session_is_current(user, session.get("current_session_nonce")):
                return jsonify({"status": "error", "message": "Access denied"}), 403
            select_teacher_class_fields(user, class_id=class_id, seat_id=target_seat.id)
            db.session.flush()
    except Exception:
        current_app.logger.error(
            "Failed to switch current class to %s", class_log_ref(class_id)
        )
        return jsonify({'status': 'error', 'message': 'Unable to switch classes right now.'}), 500

    # A page open in the old class (a policy, a student, a claim) may not exist
    # in the new one, so switching always lands on the new class's dashboard.
    return jsonify({'status': 'success', 'redirect_url': url_for('admin.dashboard')}), 200


# set_class_timezone route: DELETED — class timezone is now set once at creation
# (classes.class_timezone is NOT NULL and immutable). There is no post-hoc
# confirmation or re-set path.


def _reversible_transactions(transactions):
    """``{transaction id: eligibility}`` for the rows a teacher may reverse.

    Read-only, so the GET may call it. The commands gate on the same function,
    so a control is offered only where the action would accept it.
    """
    from app.services.ledger_correction_service import resolve_reversal_eligibility

    decisions = ((tx.id, resolve_reversal_eligibility(tx)) for tx in transactions)
    return {tx_id: decision for tx_id, decision in decisions if decision.eligible}


@admin_bp.route('/students/<string:actor_public_id>')
@admin_required
def student_detail_public(actor_public_id):
    """View detailed information for a specific student via public-id URL."""
    user_id = g.canonical_context.user_id
    current_class_id = g.canonical_context.class_id
    if not current_class_id:
        abort(404)
    nav_payload = _read_student_detail_nav_token(request.args.get('nav', ''))
    if not nav_payload:
        abort(404)

    # The token is bound to the teacher it was issued to. A token without a
    # principal, or from before users.id became a UUID, matches no one.
    if not user_id or str(nav_payload.get("user_id") or "") != str(user_id):
        abort(404)
    expected_public_id = str(nav_payload.get("actor_public_id") or "")
    expected_class_id = str(nav_payload.get("class_id") or "")
    if expected_public_id != actor_public_id:
        abort(404)

    scoped_seat = (
        Seat.query
        .join(ClassEconomy, ClassEconomy.class_id == Seat.class_id)
        .filter(
            Seat.public_id == actor_public_id,
            Seat.role == "student",
            ClassEconomy.teacher_user_id == user_id,
        )
        .first()
    )
    if not scoped_seat or not scoped_seat.user_id:
        abort(404)
    if expected_class_id and str(scoped_seat.class_id or "") != expected_class_id:
        abort(404)
    # DOM-IDEN-006: student detail must be scoped to the active canonical class
    if current_class_id and str(scoped_seat.class_id or "") != str(current_class_id):
        abort(404)

    student = scoped_seat
    class_id = scoped_seat.class_id
    seat_id = scoped_seat.id

    # Phase 6-7: Build canonical identity view model
    identity_view = build_identity_profile_view(seat_id, class_id)
    if not identity_view:
        abort(404)

    tx_scope = sa.and_(Transaction.seat_id == seat_id, Transaction.class_id == class_id)

    # Attendance context uses the canonical PROD session backend.
    # Rent is a class feature; its status comes from recorded rent assessments,
    # the same obligation view the student rent page and Rent roster use.
    rent_scope = resolve_feature_class_for_class(class_id, 'rent')
    rent_enabled = bool(rent_scope and rent_scope.get("enabled"))
    rent_view = None
    if rent_enabled:
        from app.services.obligation_view_model import (
            add_display_formatting_to_student_obligation_view,
            build_student_obligation_view,
        )
        rent_view = add_display_formatting_to_student_obligation_view(
            build_student_obligation_view(seat_id, class_id, 'RENT')
        )

    transactions_query = Transaction.query.filter(tx_scope)

    transactions = transactions_query.order_by(Transaction.timestamp.desc()).all()
    reversible_transactions = _reversible_transactions(transactions)
    _entitlement_query = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.target_seat_id == seat_id,
            EntitlementEvent.class_id == class_id,
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.product_id.isnot(None),
        )
    )
    _entitlements_raw = _entitlement_query.order_by(EntitlementEvent.timestamp.desc()).all()
    store_purchases = [
        SimpleNamespace(
            id=ent.entitlement_id,
            seat_id=ent.target_seat_id,
            class_id=ent.class_id,
            store_item=store_service.resolve_entitlement_product(ent),
            store_item_id=ent.product_id,
            status=derive_display_status(ent.entitlement_id),
            purchased_at=ent.timestamp,
            purchase_date=ent.timestamp,
            expiry_date=None,
            quantity=1,
        )
        for ent in _entitlements_raw
    ]
    from app.services.attendance_service import (
        list_attendance_interval_evidence, calculate_seat_payroll_intervals,
    )
    attendance_rows, interval_projections = list_attendance_interval_evidence(
        seat_id, class_id, ctx=g.canonical_context,
    )
    attendance_estimate_incomplete = bool(calculate_seat_payroll_intervals(
        seat_id, class_id, ctx=g.canonical_context,
    ).unprovable)
    class_section = (
        scoped_seat.class_economy.section
        if scoped_seat and scoped_seat.class_economy and scoped_seat.class_economy.section
        else ""
    )
    attendance_display_rows = [
        SimpleNamespace(
            id=row.id,
            timestamp=row.timestamp,
            status=row.status,
            period=class_section,
            reason=row.reason_code,
        )
        for row in attendance_rows
    ]
    latest_attendance_event = attendance_display_rows[-1] if attendance_display_rows else None
    # INV-ARC-007 / DOM-PROD-001: reads compose authoritative domain queries;
    # this route only formats their conclusions and original evidence.
    from app.services.payroll_interval_provenance import (
        payroll_interval_memberships, payroll_provenance_history_limitations,
    )
    from app.services.ledger_payroll_allocation import payroll_allocation_proof, get_payroll_credit_evidence_records
    from app.feats.attendance_interval_invalidation_feat import ledger_creation_proofs
    from app.services.ledger_balance_query_service import get_account_posting_boundary
    from app.utils.audit_verifier import verify_record_creation_lineage
    interval_page, attendance_older_url, attendance_newest_url, attendance_completed_count = _attendance_interval_page(
        interval_projections, context=g.canonical_context, seat_id=seat_id, class_id=class_id, actor_public_id=actor_public_id,
    )
    memberships = payroll_interval_memberships(seat_id, class_id, ctx=g.canonical_context)
    proofs = {}
    historical_details = {}
    historical_denial = None
    if any(m.get('status') == 'historical_unavailable' or m.get('requires_reconstruction') for m in memberships.values()):
        from app.feats.attendance_interval_invalidation_feat import historical_attendance_interval_details
        try:
            historical_details = historical_attendance_interval_details(ctx=g.canonical_context,target_seat_id=seat_id)
        except ValueError as exc:
            historical_denial = getattr(exc,'evidence_reason',str(exc))
    source_events_by_id = {row.id: row for row in attendance_rows}
    paired_source_ids = set()

    def interval_sources(interval):
        # Only PROD-selected endpoint IDs prove this pair. Other original scans
        # remain visible separately; temporal proximity cannot assign them to it.
        ids = [interval.opening_event_id]
        if interval.closing_event_id is not None:
            ids.append(interval.closing_event_id)
        return [source_events_by_id[event_id] for event_id in ids]

    for interval in interval_projections:
        paired_source_ids.update(row.id for row in interval_sources(interval))

    from app.models import AttendanceIntervalInvalidation
    invalidated_pairs = {(r.opening_event_id,r.closing_event_id) for r in AttendanceIntervalInvalidation.query.filter_by(class_id=class_id,target_seat_id=seat_id).all()}

    def display_interval(interval):
        minutes, seconds = divmod(interval.credited_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        duration_label = f"{hours}h {minutes}m {seconds}s" if hours else f"{minutes}m {seconds}s"
        membership = memberships.get((interval.opening_event_id, interval.closing_event_id), {})
        status = membership.get("status", "unpaid")
        event = membership.get("event")
        amount = pricing_inputs = None
        original_records = ()
        # Temporal proximity is an evidence limitation, never proven membership.
        if status == "historical_unavailable" or membership.get("requires_reconstruction"):
            status = "historical_unavailable"
            event = None
            reconstructed = historical_details.get((interval.opening_event_id,interval.closing_event_id))
            if reconstructed:
                status = reconstructed['status']
                amount = Decimal(reconstructed['allocated_cents'])/100
                originals = reconstructed['original_events']
                original_records = originals
                event = SimpleNamespace(id=originals[0].event_id,recorded_at=originals[0].recorded_at) if originals else None
                pricing_inputs = {'allocation_version':reconstructed['allocation_version'], 'pay_rate_per_minute':None}
        if status == "recorded":
            if event.id not in proofs:
                if verify_record_creation_lineage("payroll_event", event, class_id):
                    proofs[event.id] = payroll_allocation_proof(class_id=class_id, target_seat_id=seat_id,
                        correlation_id=event.correlation_id, idempotency_key=event.idempotency_key,
                        allocation_version=(event.summary_json or {}).get("allocation_version"),
                        pricing=membership["pricing"], originating_actor_seat_id=event.actor_seat_id,
                        originating_mechanism=event.mechanism,
                        through_posting_sequence=get_account_posting_boundary(seat_id, class_id, "checking"),
                        creation_evidence=ledger_creation_proofs(get_payroll_credit_evidence_records(class_id=class_id,
                            target_seat_id=seat_id, correlation_id=event.correlation_id, idempotency_key=event.idempotency_key), class_id))
                else:
                    proofs[event.id] = {"status": "provenance_unavailable", "allocations": {}}
            proof = proofs[event.id]
            status = proof["status"]
            if status == "verified":
                amount = Decimal(proof["allocations"][(interval.opening_event_id, interval.closing_event_id)]) / 100
                share = next(share for share in membership["pricing"] if any(
                    source["opening_event_id"] == interval.opening_event_id and source["closing_event_id"] == interval.closing_event_id
                    for source in share["intervals"]))
                pricing_inputs = {"pay_rate_per_minute": share["pay_rate_per_minute"], "allocation_version": 1}
        labels = {
            "unpaid": ("Unpaid", "Eligible", "Earnings will be confirmed at payroll; no settled contribution is recorded."),
            "historical_unavailable": ("Historical contribution unavailable", "Settlement evidence requires review", "The historical payroll reconstruction could not be validated. Review its source records before correcting this interval."),
            "provenance_unavailable": ("Contribution unavailable", "Settlement evidence requires review", "Original settlement evidence cannot be verified. Automatic partial correction is blocked."),
            "pending": ("Payroll recorded · Pending posting", "Included in recorded payroll", "Payroll is recorded but its credit has not posted. A paid contribution is not yet available."),
            "zero_cent": ("Recorded · $0.00", "Recorded payroll contribution", "This interval belongs to an original payroll record whose reproduced amount is zero."),
            "verified": ("Paid", "Historically settled", "This contribution is validated against the original attendance, historical pricing, and posted payroll credit."),
        }
        label, eligibility, message = labels[status]
        if status == 'historical_unavailable':
            explanations = {
                'INTEGRITY_FAILURE':'The payroll amount or financial evidence disagrees with the reconstructed attendance. No automatic correction is available.',
                'PRIOR_RECOVERY_UNAVAILABLE':'An earlier payroll recovery cannot be assigned unambiguously to its payment. Review that recovery before correcting this interval.',
                'AMBIGUOUS_SETTING':'The payroll setting used for this work cannot be selected unambiguously.',
                'MISSING_SETTING':'The payroll setting used for this work is unavailable.',
                'MISSING_OR_AMBIGUOUS_SETTING':'The payroll setting used for this work cannot be selected unambiguously.',
                'RECORDED_PRICING_MISMATCH':'The retained pricing inputs disagree with the attendance selected for this payroll window.',
                'RECORDED_MEMBERSHIP_MISMATCH':'The retained work-session membership disagrees with the original payroll window.',
                'TOPUP_MEMBERSHIP_UNAVAILABLE':'The attendance covered by an earlier payroll correction cannot be established.',
                'COMPENSATION_MEMBERSHIP_UNAVAILABLE':'An earlier payroll recovery cannot be assigned to its original payment.',
                'UNKNOWN_SETTLEMENT_RULE':'The original payroll calculation rule cannot be identified.',
                'TIED_PAYROLL_BOUNDARY':'Two payroll records have the same boundary; the original window cannot be selected unambiguously.',
                'CONFLICTING_SELECTION':'The attendance sources do not form an unambiguous historical payroll window.',
                'EVIDENCE_LIMIT_EXCEEDED':'This attendance history exceeds the automatic reconstruction limit.',
            }
            message = explanations.get(historical_denial,message)
        is_invalidated = (interval.opening_event_id,interval.closing_event_id) in invalidated_pairs
        if is_invalidated:
            eligibility = "Ineligible · Invalidated"
        action_url = url_for("admin.attendance_interval_invalidation", actor_public_id=actor_public_id, nav=request.args.get("nav")) if interval.closing_event_id and not is_invalidated and status in {"unpaid","verified","zero_cent"} else None
        return SimpleNamespace(**interval.__dict__, duration_label=duration_label,
            source_events=interval_sources(interval), amount=amount, settlement_label=label,
            eligibility_label=eligibility, evidence_message=message, pricing_inputs=pricing_inputs,
            payroll_event_id=event.id if event else None, payroll_recorded_at=event.recorded_at if event else None,
            payroll_history_url=None, original_payroll_records=original_records, correction_url=action_url)

    attendance_intervals = [display_interval(interval) for interval in interval_page]
    attendance_open_intervals = [display_interval(interval) for interval in interval_projections if interval.closing_event_id is None]
    attendance_unpaired_events = [row for row in attendance_rows if row.id not in paired_source_ids]
    attendance_historical_evidence_limited = (
        historical_denial is not None
        or any((value['status']=='historical_unavailable' or value.get('requires_reconstruction')) and key not in historical_details
            for key,value in memberships.items())
        or (not memberships and payroll_provenance_history_limitations(seat_id,class_id,ctx=g.canonical_context))
    )

    scoped_seat = (
        Seat.query
        .join(IdentityProfile, IdentityProfile.seat_id == Seat.id)
        .filter(IdentityProfile.id == student.identity_profile.id, Seat.class_id == class_id)
        .first()
        if class_id else None
    )

    # Derive the student's current insurance from class-scoped entitlement
    # history. Claims/consumptions do not end coverage; EXPIRED and REVOKED do.
    active_insurance = None
    if class_id and scoped_seat:
        insurance_grants = (
            EntitlementEvent.query
            .filter(
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.target_seat_id == scoped_seat.id,
                EntitlementEvent.entitlement_type == 'INSURANCE',
                EntitlementEvent.event_type == 'GRANTED',
            )
            .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
            .all()
        )
        for grant in insurance_grants:
            terminal = EntitlementEvent.query.filter(
                EntitlementEvent.class_id == class_id,
                EntitlementEvent.entitlement_id == grant.entitlement_id,
                EntitlementEvent.event_type.in_(['EXPIRED', 'REVOKED']),
            ).first()
            if terminal:
                continue
            policy_uuid = (grant.payload or {}).get('policy_uuid')
            policy = (
                InsurancePolicy.query.filter_by(
                    policy_uuid=policy_uuid,
                    class_id=class_id,
                ).first()
                if policy_uuid else None
            )
            if policy:
                # Derived from the Obligations read, never a cached flag
                # (DOM-STORE-001 §VIII.E.1, FEAT-STOR-007 §X).
                from app.services.insurance_coverage_service import are_premiums_current
                active_insurance = SimpleNamespace(
                    policy=policy,
                    premiums_current=are_premiums_current(class_id, grant.entitlement_id),
                )
                break

    # CRITICAL: Get scoped balances for current class_id + seat_id only.
    scoped_checking_balance = 0
    scoped_savings_balance = 0
    scoped_total_earnings = 0

    if class_id and scoped_seat:
        from app.services.ledger_balance_query_service import get_available_balance
        scoped_checking_balance = get_available_balance(scoped_seat.id, class_id, 'checking')
        scoped_savings_balance = get_available_balance(scoped_seat.id, class_id, 'savings')
    else:
        current_app.logger.warning(
            "Missing canonical class/seat scope for student_detail student=%s.",
            student.public_id,
        )

    # Get active rent privileges (per-period items)
    rent_privileges = _get_rent_privileges_for_student(student, class_id, None)
    hall_pass_balance = get_hall_pass_balance(student.id, class_id)

    class_row = scoped_seat.class_economy if scoped_seat and scoped_seat.class_economy else None
    class_display_label = (
        (class_row.section or class_row.display_name or class_row.class_id)
        if class_row
        else "Current Class"
    )

    payroll_events = (
        PayrollEvent.query
        .filter(
            PayrollEvent.class_id == class_id,
            PayrollEvent.target_seat_id == seat_id,
        )
        .order_by(PayrollEvent.recorded_at.desc(), PayrollEvent.id.desc())
        .limit(50)
        .all()
    )
    payroll_event_history = _build_payroll_event_display_rows(
        ctx=g.canonical_context,
        payroll_events=payroll_events,
        class_label=class_display_label,
    )
    # A verified interval link must lead to the same Ledger-proven credit,
    # rather than the older payroll display's correlation-only heuristic.
    for row in payroll_event_history:
        proof = proofs.get(row["payroll_event_id"])
        if proof and proof["status"] == "verified":
            row["amount"] = Decimal(proof["transaction"].amount)
            row["display_amount"] = f"${row['amount']:.2f}"
    visible_payroll_ids = {row["payroll_event_id"] for row in payroll_event_history[:20]}
    for interval in attendance_intervals:
        if interval.settlement_label == "Paid" and interval.payroll_event_id in visible_payroll_ids:
            interval.payroll_history_url = url_for("admin.student_detail_public",
                actor_public_id=actor_public_id,
                nav=_issue_student_detail_nav_token(
                    context=g.canonical_context, actor_public_id=actor_public_id, class_id=class_id),
                tab="payroll", _anchor=f"payroll-event-{interval.payroll_event_id}")
    scoped_total_earnings = float(
        sum(
            Decimal(row.get("amount") or 0)
            for row in payroll_event_history
        )
    )

    if any(row.get('amount') is None for row in payroll_event_history):
        scoped_total_earnings = None

    # CRITICAL: Fetch current class Join Code for Account Recovery display.
    join_codes = {}
    if class_row and class_row.join_code:
        join_codes[class_display_label] = class_row.join_code

    _student_user = db.session.get(User, student.user_id) if student.user_id else None
    reset_code_is_active = bool(
        _student_user
        and _student_user.reset_code
        and _student_user.reset_code_expires_at
        and not canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
            candidate=_student_user.reset_code_expires_at,
            reference=canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="current_time",
            ).canonical_now_utc,
        ).is_earlier
    )
    # Phase 6-7: identity fields sourced from view model (not raw ORM attributes)
    student_has_completed_setup = bool(_student_user and _student_user.username_hash)
    reset_code = _student_user.reset_code if _student_user else None
    reset_code_expires_at = _student_user.reset_code_expires_at if _student_user else None

    # INV-ARC-022 §V.8: every time reaches the template as text.
    from app.services.identity.builders import build_reset_code_expiry_display
    from app.services.ledger.builders import build_transaction_time_displays
    from app.services.payroll.builders import (
        add_attendance_interval_time_displays, add_payroll_event_time_displays, build_attendance_time_displays,
    )
    from app.services.store.builders import build_entitlement_time_displays
    detail_ctx = g.canonical_context
    add_attendance_interval_time_displays(detail_ctx, attendance_intervals + attendance_open_intervals)
    add_payroll_event_time_displays(detail_ctx, payroll_event_history)

    # Phase 6-7 VERIFIED: identity_view passes all name/notes fields via view model namespace
    return render_template('student_detail.html',
                         student=student,
                         identity_view=identity_view,
                         student_has_completed_setup=student_has_completed_setup,
                         reset_code=reset_code,
                         **build_reset_code_expiry_display(detail_ctx, reset_code_expires_at),
                         reset_code_is_active=reset_code_is_active,
                         join_codes=join_codes,
                         transactions=transactions,
                         transaction_time_displays=build_transaction_time_displays(detail_ctx, transactions),
                         reversible_transactions=reversible_transactions,
                         entitlements=store_purchases,
                         entitlement_time_displays=build_entitlement_time_displays(detail_ctx, store_purchases),
                         latest_attendance_event=latest_attendance_event,
                         attendance_events=attendance_display_rows,
                         attendance_time_displays=build_attendance_time_displays(detail_ctx, attendance_rows),
                         attendance_intervals=attendance_intervals,
                         attendance_open_intervals=attendance_open_intervals,
                         attendance_unpaired_events=attendance_unpaired_events,
                         attendance_completed_count=attendance_completed_count,
                         attendance_older_url=attendance_older_url,
                         attendance_newest_url=attendance_newest_url,
                         attendance_historical_evidence_limited=attendance_historical_evidence_limited,
                         attendance_estimate_incomplete=attendance_estimate_incomplete,
                         active_insurance=active_insurance,
                         scoped_checking_balance=scoped_checking_balance,
                         scoped_savings_balance=scoped_savings_balance,
                         scoped_total_earnings=scoped_total_earnings,
                         payroll_event_history=payroll_event_history,
                         hall_pass_balance=hall_pass_balance,
                         hall_pass_adjustment_request_id=secrets.token_urlsafe(24),
                         current_join_code=None,
                         current_class_id=class_id,
                         rent_privileges=rent_privileges,
                         rent_enabled=rent_enabled,
                         rent_view=rent_view)


def _hall_pass_adjustment_error_message(error):
    """Return only reviewed validation messages across HTTP (INV-ARC-005)."""
    messages = (
        "Hall-pass quantity must be between 1 and 100 per adjustment",
        "This adjustment request was already used with different inputs",
        "Not enough unused teacher-granted hall passes. Purchased passes, rent perks, "
        "and passes with a request waiting cannot be removed here.",
    )
    for message in messages:
        if str(error) == message:
            return message
    return "Unable to adjust hall passes. Please try again or contact support."


@admin_bp.route('/student/<seat_public_id>/adjust-hall-pass-entitlements', methods=['POST'])
@admin_required
def adjust_hall_pass_entitlements(seat_public_id):
    """Grant or remove hall-pass entitlements for a student.

    The URL names the seat by its public id (DOM-OPS-001 §7); it resolves only
    within the teacher's active class, never across their other classes.
    """
    canonical_context = getattr(g, "canonical_context", None)
    if not canonical_context:
        abort(403)

    target_seat = Seat.query.filter_by(
        public_id=seat_public_id, class_id=getattr(canonical_context, "class_id", None),
    ).first()
    if not target_seat:
        abort(404)

    # Verify teacher owns this class
    if not verify_teacher_owns_class(target_seat.class_id, canonical_context.user_id):
        abort(404)

    action = (request.form.get('hall_pass_action') or '').strip().lower()
    quantity = request.form.get('hall_pass_quantity', type=int)

    if quantity is None or quantity <= 0 or action not in {"add", "remove"}:
        flash("Choose Add or Remove and enter a positive hall-pass quantity.", "error")
        return _redirect_to_student_detail(target_seat.public_id, g.canonical_context)

    student_name = target_seat.identity_profile.full_name if target_seat.identity_profile else "Unnamed student"

    request_id = (request.form.get('request_id') or '').strip()
    if not request_id or len(request_id) > 128:
        flash("Reload the page before adjusting hall passes.", "error")
        return _redirect_to_student_detail(target_seat.public_id, g.canonical_context)
    try:
        execute_hall_pass_adjustment(
            canonical_context=canonical_context, target_seat_id=target_seat.id,
            quantity=quantity, operation=action,
            idempotency_key=f"hall-pass-adjust:{canonical_context.class_id}:{target_seat.id}:{request_id}",
        )
    except ValueError as exc:
        flash(_hall_pass_adjustment_error_message(exc), "error")
    else:
        verb = "Added" if action == "add" else "Removed"
        flash(f"{verb} {quantity} hall pass(es) for {student_name}.", "success")
    return _redirect_to_student_detail(target_seat.public_id, g.canonical_context)


@admin_bp.route('/student/edit', methods=['POST'])
@admin_required
@requires_feat_context("FEAT-IDEN-006")
def edit_student():
    """Edit student basic information."""
    seat_id = request.form.get('seat_id', type=int)
    canonical_context = getattr(g, "canonical_context", None)
    user_id = canonical_context.user_id
    current_class_id = (getattr(canonical_context, "class_id", None) or "").strip()

    if not seat_id:
        abort(404)
    if not current_class_id:
        abort(404)

    student = db.session.get(Seat, seat_id)
    if not student:
        # Not accessible by this admin
        abort(404)
    if student.class_id != current_class_id:
        abort(404)
    if not verify_teacher_owns_class(current_class_id, user_id):
        abort(404)

    # An unclaimed seat is a roster placeholder whose stored name IS the claim
    # key (DOM-IDEN-002 §VIII). Editing the display profile here would leave
    # those hashes matching the old name while the roster showed the new one,
    # and the seat could then only be claimed under a name the teacher can no
    # longer see. Display-name edits do not regenerate claim artifacts, so the
    # edit itself is refused: the roster offers no edit control for these seats,
    # and removing and re-adding the seat is the supported correction.
    if student.claimed_at is None or student.user_id is None:
        abort(404)

    # Get form data
    new_first_name = request.form.get('first_name', '').strip()
    last_name_input = request.form.get('last_name', '').strip()
    if not new_first_name or not last_name_input:
        flash("First name and last name are required.", "error")
        return _redirect_to_student_detail(student.public_id, g.canonical_context)
    notes_input = request.form.get('notes', '').strip()
    student_profile = student.identity_profile
    if student_profile is None:
        flash("Student display profile is missing.", "error")
        return redirect(url_for('admin.students'))

    # Detect profile changes without changing seat identity or claim material.
    current_first_name = student_profile.first_name or ""
    current_last_name = student_profile.last_name or ""
    current_notes = student_profile.notes or ""
    name_changed = (
        new_first_name != current_first_name
        or last_name_input != current_last_name
        or notes_input != current_notes
    )

    student_profile.first_name = new_first_name
    student_profile.last_name = last_name_input
    student_profile.notes = notes_input or None

    try:
        if name_changed:
            flash(f"Successfully updated {student_profile.full_name}'s information.", "success")
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"FAILED TO EDIT STUDENT EXCEPTION: {e}")
        current_app.logger.error("Error updating student %s", seat_log_ref(seat_id))
        flash("Error updating student due to internal error", "error")
        return redirect(url_for('admin.students'))

    return redirect(url_for('admin.students'))


def _reset_code_teacher_key():
    return f"reset-code:teacher:{getattr(getattr(g, 'principal_context', None), 'user_id', None)}"


def _reset_code_student_key():
    user_id = getattr(getattr(g, 'principal_context', None), 'user_id', None)
    return f"reset-code:teacher:{user_id}:seat:{request.form.get('seat_id', '')}"


@admin_bp.route('/student/reset-code', methods=['POST'])
@admin_required
@limiter.limit("5 per hour", key_func=_reset_code_student_key)
@limiter.limit("20 per hour", key_func=_reset_code_teacher_key)
def generate_student_reset_code():
    """Issue a student reset code under FEAT-IDEN-003 (DOM-IDEN-002 §IX Step 1).

    Its own request, not a side effect of the roster edit form: roster editing
    runs under FEAT-IDEN-006, and a FEAT may not execute inside another
    (FEAT-CORE-000 §V.1). Limits follow FEAT-IDEN-003 §VIII, keyed on the
    teacher rather than the client address.
    """
    from app.feats.identity_feat import generate_teacher_reset_code

    seat_id = request.form.get('seat_id', type=int)
    if not seat_id:
        flash("Select a student first.", "error")
        return redirect(url_for('admin.students'))

    result = generate_teacher_reset_code(
        canonical_context=g.canonical_context,
        seat_id=seat_id,
        correlation_id=generate_correlation_id(),
        idempotency_key=f"identity:reset-code:{g.canonical_context.class_id}:{seat_id}:{uuid.uuid4().hex}",
        principal=getattr(g, "principal_context", None),
    )
    if not result.success:
        flash(result.error_message, "error")
        if result.error_code == "INVALID_SEAT_STATE":
            seat = Seat.query.filter_by(id=seat_id, class_id=g.canonical_context.class_id).first()
            if seat is not None:
                return _redirect_to_student_detail(seat.public_id, g.canonical_context)
        return redirect(url_for('admin.students'))

    flash(f"Reset code generated for {result.display_name or 'this student'}: {result.code} — "
          f"Expires in 10 minutes. Give this code to the student.", "warning")
    # The code is already issued; if the seat vanished since (a concurrent
    # delete), land on the roster rather than failing the request.
    seat = Seat.query.filter_by(id=seat_id, class_id=g.canonical_context.class_id).first()
    if seat is None:
        return redirect(url_for('admin.students'))
    return _redirect_to_student_detail(seat.public_id, g.canonical_context)


def _student_deletion_plan(context, seat_ids):
    try:
        ids = {int(value) for value in seat_ids}
    except (ValueError, TypeError):
        abort(400)
    if not ids or not _admin_owns_class(context, context.class_id):
        abort(404)
    rows = Seat.query.filter_by(class_id=context.class_id, role="student").all()
    if not ids.issubset({row.id for row in rows}):
        abort(404)
    destroys_class = ids == {row.id for row in rows}
    destroys_account = destroys_class and _class_deletion_destroys_principal(context.user_id, context.class_id)
    if destroys_account:
        phrase = "DELETE TEACHER ACCOUNT"
        warning = "These are the last students in your only class. Deleting them permanently deletes this class, your teacher account, and all associated data. You will be signed out."
    elif destroys_class:
        phrase = "DELETE CLASS"
        warning = "These are the last students in this class. Deleting them permanently deletes the class and all its data. Your other classes and teacher account remain."
    else:
        phrase = "DELETE STUDENTS"
        warning = f"Permanently delete {len(ids)} student seat(s) and their data in this class. Their seats in other classes remain."
    return dict(student_ids=sorted(ids), class_deleted=destroys_class,
                account_deleted=destroys_account, expected_phrase=phrase, warning=warning)


@admin_bp.route('/students/deletion-preview', methods=['POST'])
@admin_required
def student_deletion_preview():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        abort(400)
    context = g.canonical_context
    plan = _student_deletion_plan(context, data.get('student_ids', []))
    if plan['account_deleted']:
        plan['destruction_scope'] = destruction_scope(
            db.session.get(User, context.user_id), entry='roster', class_id=context.class_id,
            seat_ids=plan['student_ids'],
        )
    return jsonify(plan)


# Roster deletion terminates at one of three scopes, and each scope is a
# different destructive command owned by a different FEAT: removing seats is
# Identity provisioning's inverse (FEAT-IDEN-006), emptying the last roster
# destroys the class universe (FEAT-CLASS-006), and doing that to the teacher's
# final class destroys the principal itself (FEAT-IDEN-007, HIGH). Running all
# three under FEAT-IDEN-006 recorded the most destructive operation in the
# system under a MED provisioning FEAT.
_DELETION_SCOPE_SEATS = "seats"
_DELETION_SCOPE_CLASS = "class"
_DELETION_SCOPE_ACCOUNT = "account"


def _deletion_scope(plan):
    """Name the terminal scope a deletion plan describes."""
    if plan['account_deleted']:
        return _DELETION_SCOPE_ACCOUNT
    if plan['class_deleted']:
        return _DELETION_SCOPE_CLASS
    return _DELETION_SCOPE_SEATS


def _locked_deletion_plan(context, seat_ids, *, principal, expected_scope):
    """Re-derive the deletion plan inside the executing transaction.

    DOM-CLASS-001 §Terminal Roster Deletion requires ownership, the selected
    seats, and whether class/account destruction follows to be re-evaluated
    inside the locked execution transaction; this plan — not the preview that
    chose the FEAT — is the authority for what gets destroyed.

    The preview runs before any lock is held, so a concurrent claim, provision,
    or delete can move the terminal scope between selecting a FEAT and executing
    under it. When that happens the open FEAT is the wrong authority for the
    command the plan now describes, so this fails closed rather than destroying
    a wider scope than the FEAT attests to.
    """
    # Serialize roster-empty decisions and parent destruction with new membership.
    _lock_class_destruction_scope(class_id=context.class_id, context=context, principal=principal)
    plan = _student_deletion_plan(context, seat_ids)
    actual_scope = _deletion_scope(plan)
    if actual_scope != expected_scope:
        raise _DeletionScopeChanged(
            f"expected={expected_scope} actual={actual_scope}"
        )
    return plan


def _deletion_result(plan):
    return dict(status="success", class_deleted=plan['class_deleted'],
                account_deleted=plan['account_deleted'], deleted_count=len(plan['student_ids']),
                message=_ACCOUNT_DELETED if plan['account_deleted'] else
                        "Class and its data deleted." if plan['class_deleted'] else "Selected students deleted.",
                redirect=url_for('admin.login') if plan['account_deleted'] else
                         url_for('admin.dashboard') if plan['class_deleted'] else url_for('admin.students'))


@requires_feat_context("FEAT-IDEN-006")
def _execute_seat_deletion(*, context, seat_ids, data, require_gate,
                           principal, correlation_id, idempotency_key):
    """Remove the selected student seats. The class and the principal survive."""
    plan = _locked_deletion_plan(context, seat_ids, principal=principal, expected_scope=_DELETION_SCOPE_SEATS)
    if require_gate:
        error = _validate_destruction_gate(data, expected_phrase=plan['expected_phrase'])
        if error:
            return error
    from app.feats.job_evidence import signed_seat_destruction
    from app.utils.student_deletion import remove_student_from_teacher_scope
    for seat_id in plan['student_ids']:
        with signed_seat_destruction(context.class_id, seat_id):
            remove_student_from_teacher_scope(seat_id, context.user_id, context.class_id)
    # The students who remain may complete a whole-class goal.
    collective_goals.record_goals_met(context.class_id)
    return _deletion_result(plan)


@requires_feat_context("FEAT-CLASS-006")
def _execute_class_scope_deletion(*, context, seat_ids, data, require_gate,
                                  principal, correlation_id, idempotency_key):
    """Deleting the final seats destroys the class universe; the principal survives."""
    plan = _locked_deletion_plan(context, seat_ids, principal=principal, expected_scope=_DELETION_SCOPE_CLASS)
    # Class destruction is gated unconditionally, whatever the caller asked for.
    error = _validate_destruction_gate(data, expected_phrase=plan['expected_phrase'])
    if error:
        return error
    _destroy_class_scope_rows(class_id=context.class_id, canonical_context=context)
    return _deletion_result(plan)


@records_destruction_failure("interactive")
@requires_feat_context("FEAT-IDEN-007")
def _execute_account_scope_deletion(*, context, seat_ids, data, require_gate,
                                    principal, correlation_id, idempotency_key):
    """The final seats in the teacher's only class: the principal cannot survive it."""
    def authorize_locked(teacher):
        nonlocal plan
        # The common account command already holds all teacher, Seat and Class locks.
        plan = _student_deletion_plan(context, seat_ids)
        if _deletion_scope(plan) != _DELETION_SCOPE_ACCOUNT:
            raise _DeletionScopeChanged
        if _validate_destruction_gate(data, expected_phrase=plan['expected_phrase']):
            raise DestructionDenied
        verify_manual_destruction(
            teacher, context=context, session_nonce=session.get('current_session_nonce'),
            data=data, entry='roster', seat_ids=plan['student_ids'],
        )

    plan = None
    _execute_manual_destruction(context, authorize_locked)
    return _deletion_result(plan)


def _deletion_executor(scope, context):
    """Select one executor and independent idempotency key per request."""
    if scope == _DELETION_SCOPE_ACCOUNT:
        return _execute_account_scope_deletion, uuid.uuid4().hex
    if scope == _DELETION_SCOPE_CLASS:
        return _execute_class_scope_deletion, f"class:destroy:{context.class_id}"
    return _execute_seat_deletion, f"identity:roster-delete:{uuid.uuid4().hex}"


def _dispatch_student_deletion(seat_ids, data, context, principal, *, require_gate, form_response=False):
    from app.feats.base import InvariantViolation
    # This preview holds no lock and authorizes nothing. It decides exactly one
    # thing: which FEAT opens. The executor re-derives the plan under lock and
    # refuses if the scope has moved (DOM-CLASS-001 §Terminal Roster Deletion).
    executor, idempotency_key = _deletion_executor(
        _deletion_scope(_student_deletion_plan(context, seat_ids)), context
    )
    if executor is _execute_account_scope_deletion and data.get("destruction_scope"):
        _charge_destruction_attempt()
    try:
        result = executor(
            context=context, principal=principal, seat_ids=seat_ids, data=data, require_gate=require_gate,
            correlation_id=generate_correlation_id(), idempotency_key=idempotency_key,
        )
    except DestructionDenied:
        return jsonify(status="error", message=_ACCOUNT_DENIED), 400
    except _DeletionScopeChanged as change:
        db.session.rollback()
        current_app.logger.warning(
            "Roster deletion refused: scope changed under lock (%s) seats=%s",
            change, ",".join(seat_log_ref(seat_id) for seat_id in seat_ids),
        )
        message = ("This class changed while the delete was being confirmed. "
                   "Nothing was deleted — reload the roster and try again.")
        if form_response:
            flash(message, "error")
            return redirect(url_for('admin.students'))
        return jsonify(status="error", message=message), 409
    except (HTTPException, InvariantViolation):
        if executor is _execute_account_scope_deletion:
            return jsonify(status="error", message=_ACCOUNT_FAILED), 409
        raise
    except _DestructionAborted:
        return jsonify(status="error", message=_ACCOUNT_FAILED), 500
    except Exception:
        db.session.rollback()
        if executor is _execute_account_scope_deletion:
            return jsonify(status="error", message=_ACCOUNT_UNKNOWN), 500
        # Seat public ids locate the records; never log decrypted profile names (INV-ARC-005).
        current_app.logger.exception(
            "Error deleting student seats=%s", ",".join(seat_log_ref(seat_id) for seat_id in seat_ids)
        )
        message = "Could not delete the selected students. Nothing was deleted."
        if form_response:
            flash(message, "error")
            return redirect(url_for('admin.students'))
        return jsonify(status="error", message=message), 500
    if not isinstance(result, dict):
        return result
    if result['account_deleted']:
        session.clear()
        flash(_ACCOUNT_DELETED, 'success')
    elif result['class_deleted']:
        session.pop('class_id', None)
        session.pop('seat_id', None)
    if form_response:
        flash(result['message'], 'success')
        return redirect(result['redirect'])
    return jsonify(result)


@admin_bp.route('/student/unclaim', methods=['POST'])
@admin_required
def unclaim_student():
    from app.feats.identity_feat import roster_action_message, unclaim_student_seat
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict) or data.get('confirmation') != 'UNCLAIM':
        return jsonify(status='error', message='Confirm Unclaim before continuing.'), 400
    if type(data.get('seat_id')) is not int:
        return jsonify(status='error', message='Select a valid seat.'), 400
    try:
        seat_id = data['seat_id']
        generation = data.get('claim_generation')
        if type(generation) is not int:
            raise ValueError('Refresh the roster before unclaiming this seat.')
        result = unclaim_student_seat(canonical_context=g.canonical_context,
            seat_id=seat_id, expected_generation=generation,
            first_name=data.get('first_name'), last_name=data.get('last_name'),
            correlation_id=generate_correlation_id(),
            idempotency_key=f"identity:unclaim:{seat_id}:{generation}", principal=getattr(g, "principal_context", None))
    except (ValueError, TypeError) as error:
        message = (roster_action_message(error, 'Unclaim could not be completed.')
                   if isinstance(error, ValueError) else 'Select a valid seat.')
        return jsonify(status='error', message=message), 400
    except LookupError:
        return jsonify(status='error', message='Student seat not found in this class.'), 404
    return jsonify(result)


@admin_bp.route('/students/bulk-delete', methods=['POST'])
@admin_required
def bulk_delete_students():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        abort(400)
    return _dispatch_student_deletion(
        data.get('student_ids', []), data, g.canonical_context, getattr(g, "principal_context", None),
        require_gate=True,
    )


# NOTE: The legacy `/students/delete-block` endpoint was removed. Block/section
# is display-only and cannot identify a class (one section may map to multiple
# classes), so deletion must always target an explicit canonical class_id via
# the join-code deletion route below.


# One rule only: a second rule `/join-code` (DELETE) was registered first, so
# url_for built it and the Delete Class page POSTed there and got 405.
@admin_bp.route('/join-code/delete', methods=['POST'])
@admin_required
def delete_join_code():
    """Hard-delete the *active* class economy and every record scoped to it.

    The class being destroyed is determined exclusively by the canonical
    context. A form-supplied ``join_code`` (or any other alias) is ignored for
    target selection — resolving a destruction target from a public alias is a
    cross-tenant isolation violation (INV-CORE-000 §III.1, INV-ARC-004 §V.1).
    """
    data = request.get_json(silent=True) or request.form
    if not isinstance(data, dict):
        abort(400)
    user_id = g.canonical_context.user_id
    class_id = (getattr(g.canonical_context, "class_id", None) or "").strip() or None

    if not class_id:
        return jsonify({
            "status": "error",
            "message": "No active class is selected."
        }), 400

    class_row = verify_teacher_owns_class(class_id, user_id)
    if not class_row or not _admin_owns_class(g.canonical_context, class_id):
        return jsonify({"status": "error", "message": "Class not found or access denied."}), 403

    # Class display name is presentation only — it never selects the target.
    display_label = _class_display_label(class_row)

    # Unconditional. There is no alias-echo shortcut around the timed gate.
    gate_error = _validate_destruction_gate(
        data, expected_phrase=_class_delete_confirmation_phrase(class_row)
    )
    if gate_error:
        return gate_error

    terminal = _class_deletion_destroys_principal(user_id, class_id)
    if terminal and data.get("destruction_scope"):
        _charge_destruction_attempt()
    if not terminal and data.get("destruction_scope"):
        return jsonify(status="error", message="Class scope changed. Reload and confirm again."), 409
    try:
        if terminal:
            # This class holds the principal's last seat, so the principal cannot
            # survive it (DOM-IDEN-005 §VI). That is FEAT-IDEN-007, not
            # FEAT-CLASS-006.
            _hard_delete_teacher_account_scope(
                canonical_context=g.canonical_context,
                entry="class", data=data,
                correlation_id=generate_correlation_id(),
                idempotency_key=uuid.uuid4().hex,
            )
            session.clear()
            flash(_ACCOUNT_DELETED, "success")
            return jsonify(status="success", account_deleted=True,
                           redirect=url_for("admin.login"), message=_ACCOUNT_DELETED)

        _hard_delete_class_scope(
            class_id=class_id,
            canonical_context=g.canonical_context,
            principal=getattr(g, "principal_context", None),
            correlation_id=generate_correlation_id(),
            idempotency_key=f"class:destroy:{class_id}",
        )
        return jsonify({
            "status": "success",
            "message": f"{display_label} and all scoped records were permanently deleted."
        })
    except DestructionDenied:
        return jsonify(status="error", message=_ACCOUNT_DENIED), 400
    except _DeletionScopeChanged as change:
        # Between the pre-FEAT read and the locks, this became the principal's
        # last class. FEAT-CLASS-006 does not destroy principals, so nothing was
        # touched; the teacher must re-confirm against the real consequence,
        # whose confirmation phrase is the stronger one.
        db.session.rollback()
        current_app.logger.warning(
            "Class destruction refused: scope changed under lock (%s)", change
        )
        return jsonify({
            "status": "error",
            "message": (
                "Class scope changed while deletion was being confirmed. "
                "Nothing was deleted — reload the page and confirm again."
            ),
        }), 409
    except InvariantViolation:
        db.session.rollback()
        if terminal:
            return jsonify(status="error", message=_ACCOUNT_FAILED), 409
        raise
    except _DestructionAborted:
        return jsonify(status="error", message=_ACCOUNT_FAILED), 500
    except Exception:
        db.session.rollback()
        message = _ACCOUNT_UNKNOWN if terminal else "Class deletion could not be confirmed."
        return jsonify(status="error", message=message), 500


def _cle_context(class_id):
    """Execution context for a CLE evaluation of one class.

    The temporal behaviour these helpers encode is a property of the class, so
    they need only its id.
    """
    return SimpleNamespace(class_id=class_id)


def _rent_cycles(class_id):
    """(current, upcoming) rent bill cycles, as Obligations resolves them.

    ``current`` is the period in effect now (DOM-OBL-001 §V.7: temporal, not
    merely the latest row). ``upcoming`` is an already-issued period that has
    not begun (advance assessment), else ``None``.
    """
    ref = f"rent:{class_id}"
    current = obligations_service.get_current_bill_cycle(class_id, ref)
    latest = obligations_service.get_latest_bill_cycle(ref)
    upcoming = None
    if (
        latest is not None
        and latest.next_assessment_at is not None
        and (current is None or latest.id != current.id)
        and latest.class_id == class_id
    ):
        upcoming = latest
    return current, upcoming


def _next_rent_boundary_date(class_id, context):
    """Class-local date of the next rent coverage boundary, or ``None``."""
    current, upcoming = _rent_cycles(class_id)
    if upcoming is not None:
        return canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="localize_timestamp", timestamp=upcoming.cycle_boundary_at).evaluation_date
    if current is not None and current.next_assessment_at is not None:
        return canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=context, primitive="localize_timestamp", timestamp=current.next_assessment_at).evaluation_date
    return None


# -------------------- STORE MANAGEMENT --------------------

def _local_date_of_end_of_day(instant, class_id):
    """Recover the local date a stored end-of-class-day instant was written from.

    The day boundary's end is exclusive — the next local day's midnight — so the
    instant's day is the class day holding the period's last instant
    (``obligations_service.last_class_day_before``), not its own. Taking
    ``.date()`` of the stored datetime instead depends on the database session's
    timezone, and on a UTC server shows the following day, which a save then
    persists: each edit moved the date a day later.

    Resolved through CLE to match the writer's CLE ``evaluation_day_boundaries``. The two must use the same
    authority: a CLE writer paired with an SLE reader would shift the date every
    time a teacher opened and re-saved the form, which is the same class of bug
    the paragraph above describes.
    """
    if not instant:
        return None
    return obligations_service.last_class_day_before(_cle_context(class_id).class_id, instant)

import uuid

def generate_collective_goal_instance_code():
    return str(uuid.uuid4())


def _rent_link_entitlement_type(item_type: str) -> str | None:
    """The entitlement type a rent grant of this item type produces, if rent-linkable.

    Derived from the Store's rent-linkable set and the resolver's one item-type
    mapping, so the form, the publication seam and this translation cannot
    disagree about which types rent may grant (SPEC-STORE-001 §V.A).
    """
    from app.services.store_policy_resolver import StorePolicyResolver

    if item_type not in store_service._RENT_LINKABLE_ITEM_TYPES:
        return None
    return StorePolicyResolver._ITEM_TYPE_TO_ENTITLEMENT_TYPE.get(item_type)


def _store_definition_from_form(form, context) -> dict:
    """Translate the store form into a product-version definition.

    Every field here is immutable once written; ``availability_state`` is
    supplied separately by the caller because it is the one thing a saved row
    may still change.
    """
    is_collective = form.item_type.data == 'collective'
    return {
        'name': form.name.data,
        'description': form.description.data,
        'item_type': form.item_type.data,
        'price': form.price.data,
        'economic_role': form.economic_role.data,
        'inventory_total': form.inventory.data,
        'holding_limit': 1 if form.item_type.data == 'privilege' else form.holding_limit.data,
        # Non-rent-linked products are always directly purchasable. This option
        # only has meaning when Rent provisions the same lineage.
        'direct_purchase_allowed': bool(form.direct_purchase_allowed.data) if form.is_rent_linked.data else True,
        'available_with_overdue_obligations': (
            bool(form.available_with_overdue_obligations.data)
            if (not form.is_rent_linked.data or form.direct_purchase_allowed.data)
            else False
        ),
        # The start date is the teacher's local date. Combining it with UTC
        # midnight put the item on sale the previous local evening for any class
        # west of Greenwich; the delist date below is its CLE end-of-day counterpart.
        'activation_at': canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
            primitive="evaluation_day_boundaries", evaluation_date=form.activation_date.data,
        ).boundary_start_utc if form.activation_date.data else None,
        'auto_delist_date': (
            canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
                primitive="evaluation_day_boundaries", evaluation_date=form.auto_delist_date.data,
            ).boundary_end_utc
            if form.auto_delist_date.data and (not form.is_rent_linked.data or form.direct_purchase_allowed.data)
            else None
        ),
        'auto_expiry_days': form.auto_expiry_days.data if form.item_type.data in {'delayed', 'privilege', 'hall_pass'} else None,
        'is_long_term_goal': bool(form.is_long_term_goal.data),
        'bypass_cwi_warnings': bool(form.bypass_cwi_warnings.data),
        'bulk_discount_enabled': False if form.item_type.data in {'privilege', 'collective'} else bool(form.bulk_discount_enabled.data),
        'bulk_discount_quantity': (
            form.bulk_discount_quantity.data if form.bulk_discount_enabled.data else None
        ),
        'bulk_discount_percentage': (
            form.bulk_discount_percentage.data if form.bulk_discount_enabled.data else None
        ),
        'collective_goal_type': form.collective_goal_type.data if is_collective else None,
        'collective_goal_target': form.collective_goal_target.data if is_collective else None,
        'collective_goal_expires_at': (
            canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
                primitive="evaluation_day_boundaries", evaluation_date=form.collective_goal_expires_at.data,
            ).boundary_end_utc
            if is_collective and form.collective_goal_expires_at.data else None
        ),
        # Issued at publication. A future start date no longer hides the version
        # (activation_at gates sellability at read time), so nothing would ever
        # come back later to issue a code that was withheld here.
        'collective_goal_instance_code': generate_collective_goal_instance_code() if is_collective else None,
        'redemption_prompt': (
            form.redemption_prompt.data
            if form.redemption_prompt_enabled.data and form.item_type.data in store_service._PROMPTABLE_ITEM_TYPES
            else None
        ),
    }


def _rent_link_for_lineage(class_id: str, product_lineage_uuid: str) -> dict | None:
    """The current rent benefit granting this product, if any."""
    settings = get_rent_settings(class_id)
    if not settings:
        return None
    for benefit in settings.get_satisfaction_benefit_grants():
        if benefit.get('product_lineage_uuid') == product_lineage_uuid:
            return benefit
    return None


def _apply_rent_link_from_form(form, *, class_id: str, product_lineage_uuid: str) -> None:
    """Record the store form's rent-link choice on the class's rent policy.

    The linkage is deliberately stored on ``RentSettings.satisfaction_benefits``
    rather than on the product. Rent is versioned and an assessment freezes the
    ``policy_uuid`` it was raised under, so writing the link here means a
    teacher who adds or removes a rent-linked item today is editing a policy
    version that no open obligation references — which is exactly the promised
    behaviour that the change applies from the next cycle only. A flag on the
    product would instead be a live read, reaching backwards into cycles
    already underway.

    Does nothing when the item is not rent linked and was not rent linked
    before, so ordinary store edits do not mint pointless rent versions.
    """
    settings = get_rent_settings(class_id)
    existing = settings.get_satisfaction_benefit_grants() if settings else []
    others = [
        benefit for benefit in existing
        if benefit.get('product_lineage_uuid') != product_lineage_uuid
    ]
    was_linked = len(others) != len(existing)

    if not form.is_rent_linked.data:
        if not was_linked:
            return
        updated = others
    else:
        entitlement_type = _rent_link_entitlement_type(form.item_type.data)
        if entitlement_type is None:
            raise StoreServiceError(
                f"'{form.item_type.data}' items cannot be granted for paying rent."
            )
        updated = others + [{
            'entitlement_type': entitlement_type,
            'quantity': int(form.rent_linked_quantity.data or 1),
            'product_lineage_uuid': product_lineage_uuid,
        }]

    supersede_rent_settings(
        class_id=class_id,
        updates={'satisfaction_benefits': updated or None},
    )


def _validate_rent_link_effective_date(form, class_id: str, context) -> None:
    """Validate the Store rent-link date against the next Rent cycle boundary."""
    if form.is_rent_linked.data and form.item_type.data == 'collective':
        raise ValueError('Collective Goals cannot be rent-linked.')
    if not form.is_rent_linked.data or not form.activation_date.data:
        return
    settings = get_rent_settings(class_id)
    if settings is None:
        raise ValueError('Rent settings are required for a rent-linked item.')
    # Both sides are class-local calendar dates; the boundary is read from the
    # rent bill cycles Obligations has scheduled, never re-derived from policy
    # settings (DOM-OBL-001 §V.7).
    next_cycle_date = _next_rent_boundary_date(class_id, context)
    effective_date = form.activation_date.data
    local_today = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=context,
        primitive="current_evaluation_day",
    ).evaluation_date
    if effective_date < local_today or (next_cycle_date and effective_date > next_cycle_date):
        raise ValueError('Rent-link effective date must be between today and the next rent-cycle start date.')


def _validate_essential_overdue_access(form, class_id: str) -> None:
    """Re-check the live overdue-purchase policy before allowing overdue access.

    SPEC-STORE-001 §IV.C: the permission applies to a directly purchasable
    product under the class's specified-item policy, whether or not it is also
    rent-linked.
    """
    if not form.available_with_overdue_obligations.data:
        return
    if form.is_rent_linked.data and not form.direct_purchase_allowed.data:
        raise ValueError('Essential purchase access requires an item students can purchase directly.')
    settings = get_rent_settings(class_id)
    if not settings or not settings.prevent_purchase_when_late:
        raise ValueError('Essential purchase access is available only while Rent prevents overdue purchases.')


@admin_bp.route('/store', methods=['GET', 'POST'])
@admin_required
def store_management():
    """Manage store items - view, create, edit, delete.

    No route-level FEAT envelope: the GET path is a pure read (INV-ARC-007),
    and the POST path opens exactly one — ``FEAT-SETTINGS-001``, below —
    because the store catalog is class configuration, not a purchase. The
    former ``@requires_feat_context("FEAT-STOR-001")`` decorator (Store
    Purchase) made that inner context nest and raise ``FEATContextError``.
    """
    user_id = g.canonical_context.user_id
    feature_options = get_admin_feature_join_code_options('store', canonical_context=g.canonical_context)
    current_class_id = g.canonical_context.class_id
    selected_scope = next((option for option in feature_options if option.get('class_id') == current_class_id), None)
    if not selected_scope:
        abort(404)
    form = StoreItemForm()
    form.local_today = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context,
        primitive="current_evaluation_day",
    ).evaluation_date
    active_form_contract = resolve_store_form_contract(
        item_type=form.item_type.data or 'immediate',
        rent_linked=bool(form.is_rent_linked.data),
        direct_purchase=True,
        rent_prevents_purchase_when_late=bool((get_rent_settings(selected_scope['class_id']) or None) and get_rent_settings(selected_scope['class_id']).prevent_purchase_when_late),
        collective_goal_band=get_policy_profile(get_active_policy_mode_for_class(selected_scope['class_id']))['ratios']['collective_goal'],
    )

    _policy_profile = get_policy_profile(get_active_policy_mode_for_class(selected_scope['class_id']))
    collective_goal_band = _policy_profile['ratios']['collective_goal']

    # Display-only label map for the single active class. block/section is
    # never a scoping key; this is a pure {section -> display_name} lookup for
    # the one canonical class in scope (selected_scope['class_id']).
    _active_ce = get_class_economy(selected_scope['class_id'])
    class_labels_by_block = {}
    if _active_ce and (_active_ce.section or "").strip():
        class_labels_by_block[(_active_ce.section or "").strip().upper()] = (
            _active_ce.display_name or (_active_ce.section or "").strip().upper()
        )

    if form.validate_on_submit():
        try:
            _validate_rent_link_effective_date(form, selected_scope['class_id'], g.canonical_context)
            _validate_essential_overdue_access(form, selected_scope['class_id'])
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('admin.store_management'))
        payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "class_id": selected_scope["class_id"],
                    "name": form.name.data,
                    "item_type": form.item_type.data,
                    "price": str(form.price.data),
                    "activation_date": form.activation_date.data,
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]
        idempotency_key = f"feat:store:item-create:{selected_scope['class_id']}:{payload_hash}"

        item_name = form.name.data
        try:
            with FEATContext("FEAT-SETTINGS-001", idempotency_key=idempotency_key):
                # One row, published once. There is no longer a catalog record
                # to create and a policy to publish afterwards — the version IS
                # the record, so an item can no longer exist unsellable.
                # Always IN_USE. A future start date is carried by activation_at,
                # which gates sellability at read time (SPEC-STORE-001 §IV.C);
                # HIDDEN is a teacher's withdrawal, and nothing un-hides a row
                # when its start date arrives.
                new_item = publish_product(
                    actor_seat_id=resolve_teacher_seat_for_class(selected_scope["class_id"]).id,
                    class_id=selected_scope['class_id'],
                    definition=_store_definition_from_form(form, g.canonical_context),
                    availability_state=store_service.IN_USE,
                )
                _apply_rent_link_from_form(
                    form,
                    class_id=selected_scope['class_id'],
                    product_lineage_uuid=new_item.product_lineage_uuid,
                )
        except StoreServiceError as exc:
            flash(f"'{item_name}' could not be put on sale: {exc}", "error")
            return redirect(url_for('admin.store_management'))
        flash(f"'{item_name}' has been added to the store.", "success")
        return redirect(url_for('admin.store_management'))

    # Current versions only. RETIRED rows are prior versions and withdrawn
    # products; they stay in the table so entitlements sold under them remain
    # resolvable, but they are not part of the teacher's catalog view.
    items = list_products(selected_scope['class_id'])
    items.sort(key=lambda item: (item.name or '').lower())

    # Get store statistics for overview tab
    total_items = len(items)
    active_items = len([i for i in items if i.availability_state == store_service.IN_USE])
    total_purchases = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.class_id == selected_scope['class_id'],
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
        )
        .count()
    )

    # Redemption requests: waiting ones as a queue, decided ones as history.
    # One reader owns both, because a decided request lives on the entitlement
    # event its decision wrote, not in pending_actions (DOM-STORE-001 §VII.B).
    pending_redemptions = redemption_query_service.list_pending_redemptions(selected_scope['class_id'])
    resolved_redemptions = redemption_query_service.list_resolved_redemptions(selected_scope['class_id'])
    pending_acknowledgements = redemption_query_service.list_pending_acknowledgements(selected_scope['class_id'])

    # Get recent purchases (all statuses, ordered by purchase date)
    recent_purchases = []
    recent_entitlements = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.class_id == selected_scope['class_id'],
            EntitlementEvent.event_type == "GRANTED",
            EntitlementEvent.acquisition_type == "PURCHASE",
            # Insurance grants are also GRANTED/PURCHASE but carry no store
            # product; product_id is what names a store product lineage.
            EntitlementEvent.product_id.isnot(None),
        )
        .order_by(EntitlementEvent.timestamp.desc())
        .limit(10)
        .all()
    )
    for entitlement in recent_entitlements:
        item = store_service.resolve_entitlement_product(entitlement)
        if item is None:
            continue
        seat = db.session.get(Seat, entitlement.target_seat_id)
        profile = seat.identity_profile if seat else None

        # Extract quantity from payload (defaults to 1 if not present)
        payload = entitlement.payload or {}
        quantity_total = payload.get('quantity_total', 1)

        recent_purchases.append(SimpleNamespace(
            id=entitlement.entitlement_id,
            student_name=profile.full_name if profile else 'Unknown',
            class_id=entitlement.class_id,
            store_item=item,
            status=derive_display_status(entitlement.entitlement_id),
            purchased_at=entitlement.timestamp,
            purchase_date=entitlement.timestamp,
            quantity=quantity_total,
        ))

    collective_progress_by_item = {}
    from app.services.ledger_correction_service import resolve_goal_class_reversal

    met_goals = {}  # lineage -> why the class actions are blocked, or None
    collective_items = [item for item in items if item.item_type == 'collective']
    if collective_items:
        _ce = get_class_economy(selected_scope['class_id'])
        class_economy_rows = [_ce] if _ce else []
        join_code_to_block = {}
        join_code_to_label = {}

        # Count unique claimed seats per class
        class_size = collective_goals.count_class_size(selected_scope['class_id'])

        for ce_row in class_economy_rows:
            if not ce_row.class_id:
                continue
            display_join_code = get_display_join_code(ce_row.class_id)
            if not display_join_code:
                continue
            join_code_to_block.setdefault(display_join_code, (ce_row.section or '').strip().upper())
            join_code_to_label.setdefault(display_join_code, ce_row.display_name or display_join_code)

        # Goal progress belongs to the product, not to any one version of it,
        # so it is counted per lineage. Counting per policy_uuid would reset
        # the goal to zero every time the teacher saved an edit. The count comes
        # from the shared authority so this bar, the student's bar, and the
        # expiry sweep cannot disagree about whether the goal was met.
        collective_item_ids = [item.product_lineage_uuid for item in collective_items]
        counts_lookup = collective_goals.count_goal_participants(
            selected_scope['class_id'], collective_item_ids
        )
        outcomes = collective_goals.goal_outcomes(selected_scope['class_id'], collective_item_ids)

        for item in collective_items:
            applicable_join_codes = list(join_code_to_block.keys())

            per_class = []
            for jc in sorted(applicable_join_codes):
                count = counts_lookup.get(item.product_lineage_uuid, 0)
                target = collective_goals.resolve_goal_target(item, class_size)
                # Met is a recorded fact; later roster changes do not move the bar back.
                is_met = collective_goals.GOAL_MET in outcomes.get(item.product_lineage_uuid, ())
                if is_met:
                    target = count
                per_class.append({
                    'join_code': jc,
                    'class_label': join_code_to_label.get(jc, jc),
                    'count': count,
                    'target': target,
                    'remaining': max(0, target - count),
                    'percent': 100 if is_met else min(100, int((count / target) * 100)) if target > 0 else 0,
                    'is_complete': is_met,
                })
            collective_progress_by_item[item.product_lineage_uuid] = per_class
            if outcomes.get(item.product_lineage_uuid) == {collective_goals.GOAL_MET}:
                met_goals[item.product_lineage_uuid] = resolve_goal_class_reversal(
                    selected_scope['class_id'], item.product_lineage_uuid
                ).reason

    # Which products this class's rent currently grants on payment. Read from
    # the rent policy, which is where the linkage lives now — the product no
    # longer carries a flag, because a flag there would be a live read into
    # cycles already underway.
    _rent_settings = get_rent_settings(selected_scope['class_id'])
    rent_managed_item_ids = {
        benefit['product_lineage_uuid']
        for benefit in (_rent_settings.get_satisfaction_benefit_grants() if _rent_settings else [])
        if benefit.get('product_lineage_uuid')
    }

    # Group recent purchases by product lineage for template iteration. Keying
    # by version would split one product's purchase history across every edit
    # the teacher has ever made.
    purchases_by_lineage = {}
    for purchase in recent_purchases:
        if purchase.store_item is not None:
            lineage = purchase.store_item.product_lineage_uuid
            purchases_by_lineage.setdefault(lineage, []).append(purchase)

    # Add purchases list to each item for template access
    for item in items:
        item.purchases = purchases_by_lineage.get(item.product_lineage_uuid, [])
        # The deadline is stored as the exclusive end of the chosen class day,
        # so the day to show is the one before that instant, not its own date.
        item.collective_goal_last_day = _local_date_of_end_of_day(
            item.collective_goal_expires_at, class_id=selected_scope['class_id']
        )

    # Build economic view from Class Configuration domain
    economic_view = build_economic_view(selected_scope['class_id'])

    view = build_store_management_view(
        items=items,
        total_items=total_items,
        active_items=active_items,
        total_purchases=total_purchases,
        pending_redemptions=pending_redemptions,
        recent_purchases=recent_purchases,
        class_labels_by_block=class_labels_by_block,
        rent_managed_item_ids=rent_managed_item_ids,
        collective_progress_by_item=collective_progress_by_item,
        resolved_redemptions=resolved_redemptions,
        pending_acknowledgements=pending_acknowledgements,
        economic=economic_view,
        selected_scope=selected_scope,
        feature_options=feature_options,
        form_contract=StoreFormContract(
            item_type_rules=MappingProxyType(store_service.item_type_field_rules()),
            collective_goal_band=MappingProxyType(collective_goal_band),
            rent_prevents_purchase_when_late=bool(_rent_settings and _rent_settings.prevent_purchase_when_late),
        ),
        temporal_context=g.canonical_context,
    )

    return render_template(
        'admin_store.html',
        form=form,
        view=view,
        met_goals=met_goals,
        current_page="store",
        item_type_field_rules=dict(view.form_contract.item_type_rules),
        rent_prevents_purchase_when_late=view.form_contract.rent_prevents_purchase_when_late,
        collective_goal_band=view.form_contract.collective_goal_band,
        store_form_contracts=contract_payload(
            rent_prevents_purchase_when_late=view.form_contract.rent_prevents_purchase_when_late,
            collective_goal_band=dict(view.form_contract.collective_goal_band),
            cwi=view.economic.display_context.get('cwi'),
        ),
        form_field_catalog=form_field_catalog(
            rent_prevents_purchase_when_late=view.form_contract.rent_prevents_purchase_when_late,
            collective_goal_band=dict(view.form_contract.collective_goal_band),
            cwi=view.economic.display_context.get('cwi'),
        ),
        active_form_contract=active_form_contract,
    )


@admin_bp.route('/store/edit/<product_lineage_uuid>', methods=['GET', 'POST'])
@admin_required
def edit_store_item(product_lineage_uuid):
    """Edit a store product by publishing a new version of it.

    Nothing is rewritten. A save retires the version currently on sale and
    mints its successor in the same lineage, so students holding entitlements
    bought under the old terms keep those terms (DOM-STORE-001 §VII) while the
    shop starts selling the new ones. Derived quantities — units sold,
    collective-goal progress, per-seat visibility — hang off the lineage and
    therefore survive the edit untouched.

    The route is keyed by lineage rather than by version: the teacher is
    editing *the product*, and which version is current is the store's
    business, not the URL's.

    Envelope rationale as in :func:`store_management`: the single FEAT is the
    inner ``FEAT-SETTINGS-001``, and a route decorator would nest inside it.
    """
    selected_scope = require_admin_feature_scope(
        'store',
        canonical_context=g.canonical_context,
    )
    item = get_current_version(selected_scope['class_id'], product_lineage_uuid)
    if item is None:
        abort(404)

    # Persisted values seed the form on GET only. On POST a field the browser
    # did not send (a control hidden and disabled for this item type) must read
    # as absent, not fall back to the stored value and be refused as an
    # inapplicable field.
    form = StoreItemForm(obj=item) if request.method == 'GET' else StoreItemForm()
    form.local_today = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context,
        primitive="current_evaluation_day",
    ).evaluation_date

    rent_link = _rent_link_for_lineage(selected_scope['class_id'], product_lineage_uuid)

    if request.method == 'GET':
        # activation_at is the class's local midnight for the chosen date, so read
        # it back through CLE. Reading it in UTC (as this did) showed the previous
        # day for any class west of Greenwich, and a save then persisted that —
        # each edit walked the start date one day earlier.
        form.activation_date.data = None if item.activation_at is None else canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context, primitive="localize_timestamp", timestamp=item.activation_at).evaluation_date
        form.auto_delist_date.data = _local_date_of_end_of_day(
            item.auto_delist_date, class_id=g.canonical_context.class_id)
        form.inventory.data = item.inventory_total
        form.holding_limit.data = item.holding_limit
        form.direct_purchase_allowed.data = bool(item.direct_purchase_allowed)
        form.redemption_prompt_enabled.data = bool(item.redemption_prompt)
        form.is_rent_linked.data = rent_link is not None
        form.rent_linked_quantity.data = rent_link['quantity'] if rent_link else None
        # Convert stored datetimes to dates for the DateFields
        if item.collective_goal_expires_at:
            form.collective_goal_expires_at.data = _local_date_of_end_of_day(
                item.collective_goal_expires_at, class_id=g.canonical_context.class_id)

    edit_policy_profile = get_policy_profile(get_active_policy_mode_for_class(selected_scope['class_id']))
    edit_form_contract = StoreFormContract(
        item_type_rules=MappingProxyType(store_service.item_type_field_rules()),
        collective_goal_band=MappingProxyType(edit_policy_profile['ratios']['collective_goal']),
        rent_prevents_purchase_when_late=bool((get_rent_settings(selected_scope['class_id']) or None) and get_rent_settings(selected_scope['class_id']).prevent_purchase_when_late),
    )
    active_form_contract = resolve_store_form_contract(
        item_type=form.item_type.data or 'immediate',
        rent_linked=bool(form.is_rent_linked.data),
        direct_purchase=(not form.is_rent_linked.data) or bool(form.direct_purchase_allowed.data),
        rent_prevents_purchase_when_late=edit_form_contract.rent_prevents_purchase_when_late,
        collective_goal_band=dict(edit_form_contract.collective_goal_band),
    )

    if form.validate_on_submit():
        try:
            _validate_rent_link_effective_date(form, selected_scope['class_id'], g.canonical_context)
            _validate_essential_overdue_access(form, selected_scope['class_id'])
        except ValueError as exc:
            flash(str(exc), 'error')
            return redirect(url_for('admin.edit_store_item', product_lineage_uuid=product_lineage_uuid))
        payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "product_lineage_uuid": product_lineage_uuid,
                    "class_id": selected_scope["class_id"],
                    "name": form.name.data,
                    "item_type": form.item_type.data,
                    "price": str(form.price.data),
                    "activation_date": form.activation_date.data,
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]
        idempotency_key = (
            f"feat:store:item-edit:{selected_scope['class_id']}"
            f":{product_lineage_uuid}:{payload_hash}"
        )

        item_name = form.name.data
        try:
            with FEATContext("FEAT-SETTINGS-001", idempotency_key=idempotency_key):
                current = get_current_version(selected_scope['class_id'], product_lineage_uuid)
                if current is None:
                    abort(404)
                definition = _store_definition_from_form(form, g.canonical_context)

                # A collective goal keeps its instance code across an edit;
                # a fresh one is issued only when the goal is being restarted
                # (revived from hidden, or newly made collective), because the
                # code is what separates one run of the goal from the next.
                if form.item_type.data == 'collective':
                    was_live = current.availability_state == store_service.IN_USE
                    if was_live and current.collective_goal_instance_code:
                        definition['collective_goal_instance_code'] = (
                            current.collective_goal_instance_code
                        )

                successor = supersede_product(
                    current=current,
                    definition=definition,
                    actor_seat_id=resolve_teacher_seat_for_class(
                        selected_scope['class_id']
                    ).id,
                )
                _apply_rent_link_from_form(
                    form,
                    class_id=selected_scope['class_id'],
                    product_lineage_uuid=product_lineage_uuid,
                )
                item_name = successor.name
        except StoreServiceError as exc:
            flash(f"'{item_name}' could not be updated: {exc}", "error")
            return redirect(url_for('admin.store_management'))
        flash(f"'{item_name}' has been updated.", "success")
        return redirect(url_for('admin.store_management'))
    payroll_settings = current_payroll_setting(selected_scope['class_id'])
    return render_template(
        'admin_edit_item.html',
        form=form,
        item=item,
        current_page="store",
        payroll_settings=payroll_settings,
        expected_weekly_hours=_resolve_expected_weekly_hours(payroll_settings) if payroll_settings else None,
        selected_feature_scope=selected_scope,
        item_type_field_rules=dict(edit_form_contract.item_type_rules),
        rent_prevents_purchase_when_late=edit_form_contract.rent_prevents_purchase_when_late,
        collective_goal_band=edit_form_contract.collective_goal_band,
        store_form_contracts=contract_payload(
            rent_prevents_purchase_when_late=edit_form_contract.rent_prevents_purchase_when_late,
            collective_goal_band=dict(edit_form_contract.collective_goal_band),
            cwi=build_economic_view(selected_scope['class_id']).display_context.get('cwi'),
        ),
        form_field_catalog=form_field_catalog(
            rent_prevents_purchase_when_late=edit_form_contract.rent_prevents_purchase_when_late,
            collective_goal_band=dict(edit_form_contract.collective_goal_band),
            cwi=build_economic_view(selected_scope['class_id']).display_context.get('cwi'),
        ),
        active_form_contract=active_form_contract,
    )


@admin_bp.route('/item/deactivate/<product_lineage_uuid>', methods=['POST'])
@admin_required
def delete_store_item(product_lineage_uuid):
    """Withdraw a product from the store.

    Every version in the lineage is retired, which is what "deleted" means for
    an append-only catalog: nothing is destroyed, so entitlements sold under
    any version stay resolvable, but no version is sellable again.

    A rent-linked product is no longer refused here. Rent Settings does not own
    store items anymore — the linkage is a benefit entry on the rent policy —
    so withdrawing the product also removes that entry, and the removal takes
    effect from the next rent cycle like every other rent change.

    Envelope rationale as in :func:`store_management`: the single FEAT is the
    inner ``FEAT-SETTINGS-001``, and a route decorator would nest inside it.
    """
    selected_scope = require_admin_feature_scope(
        'store',
        canonical_context=g.canonical_context,
    )
    item = get_current_version(selected_scope['class_id'], product_lineage_uuid)
    if item is None:
        abort(404)
    item_name = item.name
    idempotency_key = (
        f"feat:store:item-retire:{selected_scope['class_id']}:{product_lineage_uuid}"
    )
    try:
        with FEATContext("FEAT-SETTINGS-001", idempotency_key=idempotency_key):
            # The class lock a contribution takes, so the goal cannot be met meanwhile.
            lock_recovery_scope(selected_scope['class_id'], g.canonical_context.seat_id)
            retire_lineage(selected_scope['class_id'], product_lineage_uuid)
            _unlink_product_from_rent(selected_scope['class_id'], product_lineage_uuid)
    except StoreServiceError as exc:
        flash(f"'{item_name}' could not be withdrawn: {exc}", "error")
        return redirect(url_for('admin.store_management'))
    flash(f"'{item_name}' has been withdrawn and hidden from new purchases.", "success")
    return redirect(url_for('admin.store_management'))


@admin_bp.route('/store/goal/<product_lineage_uuid>/redeem', methods=['POST'])
@admin_required
def redeem_goal_for_class(product_lineage_uuid):
    """Record that the class received a met goal's reward (FEAT-STOR-002)."""
    from app.feats.entitlement_lifecycle_feat import execute_goal_redemption

    class_id = require_admin_feature_scope(
        'store', canonical_context=g.canonical_context,
    )['class_id']
    if not StoreProduct.query.filter_by(
        class_id=class_id, product_lineage_uuid=product_lineage_uuid,
    ).count():
        abort(404)
    try:
        execute_goal_redemption(
            class_id=class_id, product_lineage_uuid=product_lineage_uuid, ctx=g.canonical_context,
            idempotency_key=f"feat:stor:goal-redeem:{class_id}:{product_lineage_uuid}",
        )
    except ValueError as exc:
        db.session.rollback()
        flash(str(exc), "error")
    else:
        flash("Goal marked as redeemed for the class.", "success")
    return redirect(url_for('admin.store_management'))


@admin_bp.route('/store/goal/<product_lineage_uuid>/reverse', methods=['POST'])
@admin_required
def reverse_goal_for_class(product_lineage_uuid):
    """Refund and void every contribution to a met goal (FEAT-LED-002 §VI.1.2)."""
    selected_scope = require_admin_feature_scope(
        'store',
        canonical_context=g.canonical_context,
    )
    class_id = selected_scope['class_id']
    if not StoreProduct.query.filter_by(
        class_id=class_id, product_lineage_uuid=product_lineage_uuid,
    ).count():
        abort(404)
    command = f"feat:ledger:goal-reverse:{class_id}:{product_lineage_uuid}:{uuid.uuid4().hex}"
    try:
        reversed_count = len(execute_goal_class_reversal(
            class_id=class_id, product_lineage_uuid=product_lineage_uuid,
            actor_seat_id=g.canonical_context.seat_id,
            correlation_id=command[-32:], idempotency_key=command,
        ))
    except TransactionNotReversible as exc:
        db.session.rollback()
        flash(str(exc), "error")
    except Exception:
        db.session.rollback()
        current_app.logger.exception("Class goal reversal failed")
        flash("The goal could not be reversed. No changes were made.", "error")
    else:
        flash(f"Goal reversed for the class. {reversed_count} student(s) refunded.", "success")
    return redirect(url_for('admin.store_management'))


@admin_bp.route('/store/hard-delete/<product_lineage_uuid>', methods=['POST'])
@admin_required
def hard_delete_store_item(product_lineage_uuid):
    """Hard item deletion is restricted to the join-code deletion workflow."""
    selected_scope = require_admin_feature_scope(
        'store',
        canonical_context=g.canonical_context,
    )
    item = get_current_version(selected_scope['class_id'], product_lineage_uuid)
    if item is None:
        abort(404)
    flash(
        f"Hard deletion for '{item.name}' is disabled. Withdraw items instead, "
        "or delete the class join code for full scoped cleanup.",
        "error",
    )
    return redirect(url_for('admin.store_management'))


def _unlink_product_from_rent(class_id: str, product_lineage_uuid: str) -> None:
    """Drop a product from the class's rent benefits, if it is listed there."""
    settings = get_rent_settings(class_id)
    if not settings:
        return
    existing = settings.get_satisfaction_benefit_grants()
    remaining = [
        benefit for benefit in existing
        if benefit.get('product_lineage_uuid') != product_lineage_uuid
    ]
    if len(remaining) == len(existing):
        return
    supersede_rent_settings(
        class_id=class_id,
        updates={'satisfaction_benefits': remaining or None},
    )


# -------------------- RENT SETTINGS --------------------


def _calculate_base_rent_amount(rent_settings: RentSettings, current_year: int, current_month: int) -> Decimal:
    """
    Normalize the configured rent amount to a monthly view based on frequency type.

    For 'daily', we use the actual number of days in the current month for accuracy.
    For 'weekly', we approximate 4 weeks per month.
    For 'custom', we scale based on the custom frequency configuration.
    For all other types, we use the configured amount as-is.

    Args:
        rent_settings: RentSettings object with frequency configuration
        current_year: Year to calculate for (used for accurate day count)
        current_month: Month to calculate for (used for accurate day count)

    Returns:
        Base rent amount normalized to monthly view
    """
    base_amount = rent_settings.rent_amount

    if rent_settings.frequency_type == 'daily':
        # Use actual number of days in the month for accuracy
        days_in_month = Decimal(monthrange(current_year, current_month)[1])
        return rent_settings.rent_amount * days_in_month

    if rent_settings.frequency_type == 'weekly':
        # Approximation: 4 weeks per month
        return rent_settings.rent_amount * Decimal('4')

    if rent_settings.frequency_type == 'custom':
        # Approximate a monthly amount based on custom frequency configuration
        unit = getattr(rent_settings, 'custom_frequency_unit', None)
        value = getattr(rent_settings, 'custom_frequency_value', None)
        try:
            if value and value > 0:
                from app.models import _quantize_currency
                normalized_unit = str(unit).lower().rstrip('s') if unit else None
                if normalized_unit == 'day':
                    # Every N days -> scale to days per month
                    days_in_month = monthrange(current_year, current_month)[1]
                    return _quantize_currency(rent_settings.rent_amount * Decimal(days_in_month) / Decimal(value))
                elif normalized_unit == 'week':
                    # Every N weeks -> scale to ~4 weeks per month
                    return _quantize_currency(rent_settings.rent_amount * Decimal('4') / Decimal(value))
                elif normalized_unit == 'month':
                    # Every N months -> monthly share of that amount
                    return _quantize_currency(rent_settings.rent_amount / Decimal(value))
        except (TypeError, ValueError, ZeroDivisionError):
            # If anything goes wrong, fall back to the base amount
            pass

    return base_amount


@admin_bp.route('/rent-settings', methods=['GET', 'POST'])
@admin_required
def rent_settings():
    """Configure rent settings.

    No FEAT envelope on the route itself. The GET path is a pure read
    (INV-ARC-007) and needs none; the POST path opens exactly one —
    ``FEAT-SETTINGS-001``, below — because rent policy configuration is Class
    Configuration authority, not Obligations mutation (MAP-UI-001).

    This route previously carried ``@requires_feat_context("FEAT-OBL-003")``
    (Obligations / Satisfy Obligation, then mislabelled "Scheduled Insurance
    Cycle" in the registry), which made the POST open a
    second, nested context and fail outright with ``FEATContextError``: a
    teacher could not change rent at all. The decorator could not simply be
    re-pointed at the right FEAT either, since ``requires_feat_context`` reads
    ``idempotency_key`` from ``kwargs`` — which a Flask view never receives —
    and would have discarded the payload-derived key computed below.
    """
    user_id = g.canonical_context.user_id
    current_class_id = (getattr(g.canonical_context, "class_id", None) or "").strip()
    if not current_class_id:
        abort(404)
    feature_options = get_admin_feature_join_code_options('rent', canonical_context=g.canonical_context)

    class_row = verify_teacher_owns_class(current_class_id, user_id)
    if not class_row:
        abort(404)
    feature_scope = resolve_feature_class_for_class(current_class_id, 'rent')
    if not feature_scope or not feature_scope["enabled"]:
        abort(404)

    class_id = class_row.class_id

    payroll_settings = current_payroll_setting(class_id)

    # Get or create rent settings for this canonical class
    settings = get_rent_settings(class_id)

    if request.method == 'POST':
        payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "class_id": class_id,
                    "form_keys": sorted(request.form.keys()),
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]
        idempotency_key = f"feat:rent:settings-update:{class_id}:{payload_hash}"

        # Per MAP-UI-001, rent policy configuration is Class Configuration domain (FEAT-SETTINGS-001),
        # not admin action (FEAT-ADMN-001). Policy updates define the contractual terms that cause
        # assessments to exist; this is Class Configuration authority, not Obligations mutation.
        with FEATContext("FEAT-SETTINGS-001", idempotency_key=idempotency_key):
            # A submission is a NEW contract, never an edit of the old one
            # (DOM-POL-001 §VI.1). The form carries the complete rent definition,
            # so build the whole payload and hand it to the Policies command,
            # which inserts a new immutable row with a new `policy_uuid` and
            # retires the predecessor. Assessments that froze the old
            # `policy_uuid` keep resolving the terms they were assessed under.
            from app.models import _quantize_currency

            frequency_type = request.form.get('frequency_type', 'monthly')
            late_penalty_type = request.form.get('late_penalty_type', 'once')
            first_due_date_str = request.form.get('first_rent_due_date')

            payload = {
                'rent_amount': _quantize_currency(request.form.get('rent_amount', '50.0')),
                'frequency_type': frequency_type,
                'custom_frequency_value': (
                    int(request.form.get('custom_frequency_value', 1))
                    if frequency_type == 'custom' else None
                ),
                'custom_frequency_unit': (
                    request.form.get('custom_frequency_unit', 'days')
                    if frequency_type == 'custom' else None
                ),
                # CLE, not a naive parse. `strptime` yields a naive midnight that a
                # timezone=True column stores as midnight UTC, which for every class
                # west of Greenwich is the PREVIOUS local day -- so a teacher who
                # entered October 20 got a cycle boundary on the 19th, and the
                # teacher page (formatting the stored instant) and the student page
                # (deriving from cycle_boundary_at) showed different due dates for
                # the same obligation. SPEC-TIME-001 §CLE names "obligation due
                # dates" explicitly; this was the third site of the same defect,
                # after payroll's first_pay_date and the store's activation dates.
                'first_rent_due_date': canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context,
                    primitive="evaluation_day_boundaries", evaluation_date=date.fromisoformat(first_due_date_str),
                ).boundary_start_utc if first_due_date_str else None,
                'due_day_of_month': int(request.form.get('due_day_of_month', 1)),
                'grace_period_days': int(request.form.get('grace_period_days', 3)),
                'late_penalty_amount': _quantize_currency(request.form.get('late_penalty_amount', '10.0')),
                'late_penalty_type': late_penalty_type,
                'late_penalty_frequency_days': (
                    int(request.form.get('late_penalty_frequency_days', 7))
                    if late_penalty_type == 'recurring' else None
                ),
                'bill_preview_enabled': request.form.get('bill_preview_enabled') == 'on',
                'bill_preview_days': int(request.form.get('bill_preview_days', 7)),
                'allow_incremental_payment': request.form.get('allow_incremental_payment') == 'on',
                'prevent_purchase_when_late': request.form.get('prevent_purchase_when_late') == 'on',
                'bypass_cwi_warnings': request.form.get('bypass_cwi_warnings') == 'on',
            }
            block_settings = supersede_rent_settings(class_id=class_id, updates=payload)

        # Rent no longer creates or manages store items. A teacher marks an
        # item rent-linked in the store itself, which records the grant on this
        # policy's satisfaction_benefits — see _apply_rent_link_from_form. The
        # form block that used to be parsed here maintained a parallel catalog
        # of "rent items" that were synchronised into store rows after the
        # fact, and the two drifted apart in every direction they could.
        # Rent settings are canonical; no policy-version snapshotting in v2.
        #
        # What the teacher just saved is not necessarily what the class is now
        # billed: an open rent cycle keeps the policy_uuid it froze, so a
        # mid-cycle save takes effect only when the cycle advances. Saying
        # "updated successfully" and nothing else let a teacher believe a raise
        # or a longer preview window was live when it was not.
        deferral = resolve_rent_policy_deferral(class_id, block_settings)
        if deferral is None:
            flash("Rent settings updated successfully!", "success")
        elif deferral['is_terminal']:
            flash(
                "Rent settings saved, but no further rent cycle is scheduled. "
                "Students stay on the terms already in force "
                f"({deferral['enforced']['amount']} {deferral['enforced']['cadence']}) "
                "until rent billing resumes.",
                "warning",
            )
        else:
            flash(
                "Rent settings saved. They apply from the next rent cycle, on "
                f"{deferral['display_takes_effect_on']}. Until then students stay "
                "on the terms the current cycle was billed under "
                f"({deferral['enforced']['amount']} {deferral['enforced']['cadence']}) "
                "\u2014 a cycle already underway is never altered.",
                "info",
            )
        return redirect(url_for('admin.rent_settings'))

    # Use view model to get student obligation summary (encapsulates all aggregation)
    from app.services.obligation_view_model import (
        add_display_formatting_to_class_obligation_summary,
        build_class_obligation_summary,
    )

    obligation_summary = build_class_obligation_summary(class_id, 'RENT')
    # Phase 1: Apply display formatting (eliminates template-level ORM property access)
    if obligation_summary:
        obligation_summary = add_display_formatting_to_class_obligation_summary(obligation_summary)

    # Extract basic statistics from view model
    total_students = len(obligation_summary.student_rows) if obligation_summary else 0

    # Per DOM-OBL-001 §V.6, a waiver is a one-time immutable satisfaction
    # of a specific already-assessed rent liability. The Waivers tab is
    # organized around (a) the exact set of outstanding assessments a
    # teacher can waive right now, and (b) a read-only audit log of
    # waivers already applied. No "active waiver" or "future scope"
    # concepts are surfaced.
    from app.services.obligation_view_model import get_outstanding_rent_by_seat
    outstanding_by_student = get_outstanding_rent_by_seat(class_id)

    waiver_history_raw = obligations_service.get_rent_waiver_history_for_class(
        class_id, limit=100,
    )
    from app.services.obligation_view_model import build_rent_waiver_history_rows
    waiver_history = build_rent_waiver_history_rows(class_id, waiver_history_raw)

    # Calculate payroll warning
    payroll_warning = None
    if settings and settings.rent_amount > Decimal('0') and payroll_settings:
        # Calculate rent per month based on frequency
        rent_per_month = settings.rent_amount
        thirty_days = Decimal('30')
        four_weeks = Decimal('4')
        if settings.frequency_type == 'daily':
            rent_per_month = settings.rent_amount * thirty_days
        elif settings.frequency_type == 'weekly':
            rent_per_month = settings.rent_amount * four_weeks
        elif settings.frequency_type == 'custom':
            if settings.custom_frequency_unit == 'days':
                rent_per_month = settings.rent_amount * (
                    thirty_days / Decimal(str(settings.custom_frequency_value))
                )
            elif settings.custom_frequency_unit == 'weeks':
                rent_per_month = settings.rent_amount * (
                    thirty_days / (Decimal(str(settings.custom_frequency_value)) * Decimal('7'))
                )
            elif settings.custom_frequency_unit == 'months':
                rent_per_month = settings.rent_amount / Decimal(str(settings.custom_frequency_value))

        # Using simple mode settings if available
        pay_per_minute = Decimal(str(payroll_settings.pay_rate))
        estimated_monthly_payroll = pay_per_minute * 60 * 6 * 20  # 6 hours/day * 20 days

        if rent_per_month > estimated_monthly_payroll * Decimal('0.8'):  # If rent is more than 80% of payroll
            payroll_warning = f"Rent (${rent_per_month:.2f}/month) exceeds recommended 80% of estimated monthly payroll (${estimated_monthly_payroll:.2f}). Students may struggle to afford rent."

    # The products this rent policy hands out when a student pays. Read from
    # the policy's own benefit list — the product carries no rent flag, so this
    # is the frozen answer for this policy version rather than a live one.
    rent_items = []
    if settings:
        for benefit in settings.get_satisfaction_benefit_grants():
            lineage = benefit.get('product_lineage_uuid')
            product = (
                get_current_version(settings.class_id, lineage) if lineage else None
            )
            rent_items.append(SimpleNamespace(
                product_lineage_uuid=lineage,
                name=product.name if product else 'Hall pass',
                description=product.description if product else None,
                entitlement_type=benefit['entitlement_type'],
                quantity=benefit['quantity'],
            ))

    # Current rent period for the settings summary, read from the bill cycles
    # Obligations has scheduled. The period is half-open [boundary, next
    # boundary): its final covered day, which is also the payment deadline to
    # avoid a lapse, is the day before the next boundary.
    current_period_start = None
    current_period_end = None
    next_due_date = None
    if settings:
        current_cycle, upcoming_cycle = _rent_cycles(class_id)
        if current_cycle is not None:
            current_period_start = canonical_temporal_resolver(CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context, primitive="localize_timestamp", timestamp=current_cycle.cycle_boundary_at).evaluation_date
            if current_cycle.next_assessment_at is not None:
                current_period_end = obligations_service.last_class_day_before(
                    class_id, current_cycle.next_assessment_at
                )
        next_boundary = (
            upcoming_cycle.cycle_boundary_at
            if upcoming_cycle is not None
            else (current_cycle.next_assessment_at if current_cycle is not None else None)
        )
        if next_boundary is not None:
            next_due_date = obligations_service.last_class_day_before(class_id, next_boundary)

    # Determine period label based on frequency type
    period_label = "Month"  # Default
    if settings:
        if settings.frequency_type == 'daily':
            period_label = "Day"
        elif settings.frequency_type == 'weekly':
            period_label = "Week"
        elif settings.frequency_type == 'monthly':
            period_label = "Month"
        elif settings.frequency_type == 'custom':
            # For custom, use the unit specified
            unit = settings.custom_frequency_unit
            if unit == 'days':
                if settings.custom_frequency_value == 1:
                    period_label = "Day"
                else:
                    period_label = f"{settings.custom_frequency_value} Days"
            elif unit == 'weeks':
                if settings.custom_frequency_value == 1:
                    period_label = "Week"
                else:
                    period_label = f"{settings.custom_frequency_value} Weeks"
            elif unit == 'months':
                if settings.custom_frequency_value == 1:
                    period_label = "Month"
                else:
                    period_label = f"{settings.custom_frequency_value} Months"

    # Pre-format display values (Phase 1 Jinja2 remediation - no formatting in templates)
    display_rent_amount = ""
    display_late_penalty_amount = ""
    display_first_rent_due_date = ""
    display_first_rent_due_date_iso = ""
    display_current_period_start = ""
    display_current_period_end = ""
    display_next_due_date = ""

    if settings:
        display_rent_amount = f"${settings.rent_amount:.2f}"
        display_late_penalty_amount = f"${settings.late_penalty_amount:.2f}"
        if settings.first_rent_due_date:
            # Read back through CLE for the same reason it is written through CLE.
            # Formatting the stored instant directly renders it in UTC, which shows
            # the previous local day for any class EAST of Greenwich -- the mirror
            # image of the storage defect, and one that would have re-appeared the
            # moment a non-US class used the app. The ISO form feeds the date input
            # the teacher re-saves from, so a UTC reading there would walk the date
            # backwards one day per edit.
            first_due = build_rent_first_due_display(g.canonical_context, settings.first_rent_due_date)
            display_first_rent_due_date = first_due["display"]
            display_first_rent_due_date_iso = first_due["iso"]

    # The banner that tells the teacher which policy the class is actually on.
    # Resolved on every render, not only after a save, because the divergence
    # persists for the whole remaining cycle and is not tied to the request
    # that created it.
    rent_policy_deferral = resolve_rent_policy_deferral(class_id, settings)

    canonical_rent_band = None
    # Gated on payroll only. This previously required `settings` as well — an
    # existing rent policy — so the pricing recommendation was withheld from
    # exactly the teacher who had not priced rent yet, and appeared only once
    # they no longer needed it. A recommendation exists to inform a decision that
    # has not been made; nothing about the band depends on the decision's outcome.
    # CWI comes from payroll, and the band is a percentage of CWI.
    if payroll_settings:
        # With no policy yet, describe the cadence the form will show on first
        # render: the frequency select marks an option `selected` only from
        # `settings`, so with none the browser selects the first, "Per Day".
        # Anything else would print a band for a cadence the page is not showing.
        band_frequency = settings.frequency_type if settings else DEFAULT_RENT_FREQUENCY
        band_frequency_value = settings.custom_frequency_value if settings else None
        band_frequency_unit = (
            getattr(settings, 'custom_frequency_unit', None) if settings else None
        )
        try:
            rent_checker = EconomyBalanceChecker(
                g.canonical_context.user_id,
                class_id=class_id,
            )
            rent_cwi = rent_checker.calculate_cwi(
                payroll_settings,
                expected_weekly_hours=_resolve_expected_weekly_hours(payroll_settings),
            ).cwi
            rent_band = rent_checker.rent_band(
                rent_cwi,
                band_frequency,
                band_frequency_value,
                band_frequency_unit,
            )
            canonical_rent_band = {
                'cwi': float(rent_cwi),
                'min': float(rent_band['min']),
                'max': float(rent_band['max']),
                'period_label': frequency_label(
                    band_frequency,
                    custom_frequency_value=band_frequency_value,
                    custom_frequency_unit=band_frequency_unit,
                ),
            }
        except (TypeError, ValueError, AttributeError):
            canonical_rent_band = None

    period_dates = build_rent_period_dates_display(current_period_start, current_period_end, next_due_date)
    display_current_period_start = period_dates["start"]
    display_current_period_end = period_dates["end"]
    display_next_due_date = period_dates["next_due"]

    return render_template('admin_rent_settings.html',
                          settings=settings,
                          obligation_summary=obligation_summary,
                          outstanding_by_student=outstanding_by_student,
                          waiver_history=waiver_history,
                          payroll_warning=payroll_warning,
                          payroll_settings=payroll_settings,
                          expected_weekly_hours=_resolve_expected_weekly_hours(payroll_settings) if payroll_settings else None,
                          rent_items=rent_items,
                          period_label=period_label,
                          display_rent_amount=display_rent_amount,
                          display_late_penalty_amount=display_late_penalty_amount,
                          display_first_rent_due_date=display_first_rent_due_date,
                          display_first_rent_due_date_iso=display_first_rent_due_date_iso,
                          display_current_period_start=display_current_period_start,
                          display_current_period_end=display_current_period_end,
                          display_next_due_date=display_next_due_date,
                          canonical_rent_band=canonical_rent_band,
                          rent_policy_deferral=rent_policy_deferral,
                          current_period_start=current_period_start,
                          current_period_end=current_period_end,
                          next_due_date=next_due_date)


@admin_bp.route('/rent-waiver/add', methods=['POST'])
@admin_required
def add_rent_waiver():
    """Waive one or more specific outstanding rent assessments (FEAT-OBL-003).

    The FEAT envelope belongs to ``execute_satisfy_obligation_waiver``, which
    carries its own ``@requires_feat_context("FEAT-OBL-003")``. This route must
    therefore open none: a route-level decorator here would make every waiver
    call nest inside it and raise ``FEATContextError``. The route's own work is
    resolution and validation — reads only.

    Per DOM-OBL-001 §V.6: a waiver is a one-time immutable satisfaction of
    a specific already-assessed rent liability. It does not create ongoing
    state and does not affect later assessments. This route accepts the
    exact `correlation_id`(s) the teacher selected in the UI — no "current
    period," no "future periods," no scope inference.

    Form contract:
      - correlation_ids : repeated form field, one per checked assessment
      - notes           : optional free-text teacher note. Persisted on
                          each resulting WAIVED event via the notes
                          column added by DOM-OBL-001 §VII.1 (immutable
                          after insert; informational only; visible to
                          the teacher and the affected student).
    """
    from app.feats.satisfy_obligation_feat import execute_satisfy_obligation_waiver

    context = g.canonical_context
    class_id = context.class_id
    if not class_id:
        abort(404)

    correlation_ids = [
        cid.strip() for cid in request.form.getlist('correlation_ids') if cid and cid.strip()
    ]
    notes = (request.form.get('notes') or '').strip() or None

    if not correlation_ids:
        flash("No assessments selected for waiver.", "warning")
        return redirect(url_for('admin.rent_settings') + '#waivers')

    waived_count = 0
    skipped_already_waived = 0
    failed_count = 0

    for correlation_id in correlation_ids:
        # Resolve the ASSESSMENT event first — verifies (a) it exists,
        # (b) it belongs to this class (defense against cross-class
        # correlation IDs in the payload), (c) it's a rent assessment.
        assessment = (
            db.session.query(ObligationAssessment)
            .filter(
                ObligationAssessment.correlation_id == correlation_id,
                ObligationAssessment.class_id == class_id,
                ObligationAssessment.obligation_type == 'RENT',
                ObligationAssessment.event_type == 'ASSESSMENT',
            )
            .first()
        )
        if not assessment:
            failed_count += 1
            continue

        # Idempotency: already waived is a no-op success (not a failure).
        existing_waiver = (
            db.session.query(ObligationAssessment)
            .filter(
                ObligationAssessment.correlation_id == correlation_id,
                ObligationAssessment.event_type == 'WAIVED',
            )
            .first()
        )
        if existing_waiver:
            skipped_already_waived += 1
            continue

        try:
            execute_satisfy_obligation_waiver(
                correlation_id=correlation_id,
                class_id=class_id,
                seat_id=assessment.seat_id,
                idempotency_key=f"feat:obl:waiver:{class_id}:{correlation_id}",
                notes=notes,
            )
            waived_count += 1
        except ValueError as e:
            current_app.logger.warning(
                "Failed to waive rent assessment %s: %s", loggable_token(correlation_id), e
            )
            failed_count += 1


    if waived_count > 0:
        flash(f"Waived {waived_count} rent assessment{'s' if waived_count != 1 else ''}.", "success")
    if skipped_already_waived > 0:
        flash(
            f"Skipped {skipped_already_waived} assessment{'s' if skipped_already_waived != 1 else ''} already waived.",
            "info",
        )
    if failed_count > 0:
        flash(
            f"Failed to waive {failed_count} assessment{'s' if failed_count != 1 else ''}.",
            "warning",
        )
    if waived_count == 0 and skipped_already_waived == 0 and failed_count == 0:
        flash("No changes made.", "info")

    return redirect(url_for('admin.rent_settings') + '#waivers')


# -------------------- INSURANCE MANAGEMENT --------------------


def _get_teacher_user_tier_namespace_seed(user_id):
    """Return a stable seed for tenant-scoped tier IDs using a display alias if available."""
    class_row = (
        db.session.query(ClassEconomy.class_id)
        .filter_by(teacher_user_id=user_id)
        .order_by(ClassEconomy.class_id)
        .first()
    )
    if not class_row:
        return f"teacher-{user_id}"
    return get_display_join_code(class_row[0]) or f"teacher-{user_id}"


def _generate_tenant_scoped_tier_id(seed, sequence):
    """Create a globally unique tier ID by hashing the teacher user's join code with a sequence."""
    digest = hashlib.blake2b(f"{seed}:{sequence}".encode(), digest_size=8).digest()
    candidate = int.from_bytes(digest, byteorder='big') % 2_000_000_000
    return candidate or sequence


def _next_tenant_scoped_tier_id(seed, existing_ids):
    """Return the next available tier ID that won't collide across teachers."""
    sequence = len(existing_ids) + 1
    candidate = _generate_tenant_scoped_tier_id(seed, sequence)

    while candidate in existing_ids:
        sequence += 1
        candidate = _generate_tenant_scoped_tier_id(seed, sequence)

    return candidate


# ---------------------------------------------------------------------------
# Insurance policy management (Step 3): typed InsurancePolicy definitions.
#
# These routes drive the STOR-owned, POL-managed ``insurance_policies``
# definition-of-record through the FEAT-CLASS-003 orchestration boundary.
# Identifiers are the canonical ``policy_uuid``; a "change" is a new immutable
# row (DOM-POL-001).
#
# Layer separation:
# - The route resolves canonical teacher/class context and marshals form input.
# - FEAT-CLASS-003 (configure_insurance_definition / set_availability) decides
#   lawfulness (hard bounds + per-type structure), sourcing recommendation
#   metadata from the Economic Engine, then delegates the immutable write to
#   FEAT-POL-001. Recommendation-range overrides are allowed; hard violations
#   raise InsuranceContractViolation before any POL write.
# ---------------------------------------------------------------------------

# Canonical insurance taxonomy + lawful coverage periods, surfaced to templates.
_INSURANCE_TYPE_CHOICES = (
    ("TRANSACTION", "Transaction"),
    ("PRODUCTIVITY", "Productivity"),
    ("NON_MONETARY", "Non-monetary"),
)
_CHARGE_FREQUENCY_CHOICES = (("WEEKLY", "Weekly"), ("MONTHLY", "Monthly"))
_NONPAYMENT_MODE_CHOICES = (
    ("ACCUMULATE", "Keep billing; coverage pauses until every premium is paid"),
    ("CANCEL_AFTER_X_DAYS", "Cancel coverage after a number of days unpaid"),
)


def _insurance_definition_view(row):
    """Presentation view of one typed InsurancePolicy row (keyed by policy_uuid)."""
    return SimpleNamespace(
        policy_uuid=row.policy_uuid,
        insurance_type=row.insurance_type,
        title=row.title or "(untitled policy)",
        description=row.description or "",
        marketing_badge=row.marketing_badge,
        premium=row.premium,
        charge_frequency=row.charge_frequency,
        reimbursement_percentage=row.reimbursement_percentage,
        payout_multiple=row.payout_multiple,
        claims_per_week_equivalent=row.claims_per_week_equivalent,
        claim_window_days=row.claim_window_days,
        claimable_dates_per_week_equivalent=row.claimable_dates_per_week_equivalent,
        waiting_period_days=row.waiting_period_days,
        bill_preview_days=row.bill_preview_days,
        nonpayment_mode=row.nonpayment_mode,
        cancel_after_days=row.cancel_after_days,
        tier_level=row.tier_level,
        tier_name=row.tier_name,
        tier_group=row.tier_group,
        tier_group_id=row.tier_group_id,
        availability_state=row.availability_state,
    )


def _insurance_submission_from_form(form):
    """Marshal raw form fields into the typed FEAT-CLASS-003 submission dict.

    Only the canonical-contract fields are carried; stale legacy inputs
    (max_claim_amount, max_payout_per_period, claim_time_limit_days, bundle_*,
    entitlement_item_id, autopay) are intentionally NOT read. Blank strings are
    passed through so FEAT-CLASS-003's per-type structural gate can reject a
    missing required field or a forbidden present field.
    """
    def _v(name):
        raw = form.get(name)
        return raw.strip() if isinstance(raw, str) else raw

    # Tier grouping: the form posts a group SELECT plus a "new group" text input.
    # A "__new__" selection carries the name in ``tier_group_new``. When the policy
    # is not tiered (the toggle is off), the group + rank fields are submitted blank
    # so FEAT-CLASS-003 treats it as an ungrouped ("single") offering.
    tier_group_id = _v("tier_group_id")
    tier_group = _v("tier_group_new") if tier_group_id == "__new__" else None
    if tier_group_id == "__new__":
        tier_group_id = None

    return {
        "insurance_type": _v("insurance_type"),
        "premium": _v("premium"),
        "charge_frequency": _v("charge_frequency"),
        "reimbursement_percentage": _v("reimbursement_percentage"),
        "payout_multiple": _v("payout_multiple"),
        "claims_per_week_equivalent": _v("claims_per_week_equivalent"),
        "claim_window_days": _v("claim_window_days"),
        "claimable_dates_per_week_equivalent": _v("claimable_dates_per_week_equivalent"),
        "waiting_period_days": _v("waiting_period_days"),
        "bill_preview_days": _v("bill_preview_days"),
        "nonpayment_mode": _v("nonpayment_mode"),
        # cancel_after_days is only lawful with CANCEL_AFTER_X_DAYS; a value left
        # in the hidden field after switching modes is not submitted.
        "cancel_after_days": (
            _v("cancel_after_days")
            if (_v("nonpayment_mode") or "").upper() == "CANCEL_AFTER_X_DAYS"
            else None
        ),
        "tier_level": _v("tier_level"),
        "tier_name": _v("tier_name"),
        "tier_group": tier_group,
        "tier_group_id": tier_group_id,
        "title": _v("title"),
        "description": _v("description"),
        "marketing_badge": _v("marketing_badge"),
    }


def _insurance_submission_from_row(row):
    """Marshal an existing definition row back into a FEAT-CLASS-003 submission.

    Used by reactivation, which re-offers a hidden policy's exact terms as a new
    definition rather than flipping the immutable row back to IN_USE.
    """
    return {
        "insurance_type": row.insurance_type,
        "premium": row.premium,
        "charge_frequency": row.charge_frequency,
        "reimbursement_percentage": row.reimbursement_percentage,
        "payout_multiple": row.payout_multiple,
        "claims_per_week_equivalent": row.claims_per_week_equivalent,
        "claim_window_days": row.claim_window_days,
        "claimable_dates_per_week_equivalent": row.claimable_dates_per_week_equivalent,
        "waiting_period_days": row.waiting_period_days,
        "bill_preview_days": row.bill_preview_days,
        "nonpayment_mode": row.nonpayment_mode,
        "cancel_after_days": row.cancel_after_days,
        "tier_level": row.tier_level,
        "tier_name": row.tier_name,
        "tier_group": row.tier_group,
        "tier_group_id": row.tier_group_id,
        "title": row.title,
        "description": row.description,
        "marketing_badge": row.marketing_badge,
    }


def _existing_tier_groups(class_id):
    """Existing tier groups in the class with the ranks already taken (IN_USE).

    Feeds the policy form's group dropdown and lets it disable ranks that a group
    already fills, surfacing the three-tier cap (FEAT-CLASS-003 §VIII) in the UI.
    Returns ``[{'name': str, 'taken': [int, ...]}]`` sorted by name.
    """
    rows = insurance_defs.list_insurance_definitions(
        class_id=class_id, availability_states=[insurance_defs.IN_USE],
    )
    groups = {}
    for row in rows:
        if not row.tier_group_id:
            continue
        group = groups.setdefault(row.tier_group_id, {
            "id": row.tier_group_id, "name": row.tier_group, "taken": [],
        })
        if row.tier_level in (1, 2, 3):
            group["taken"].append(row.tier_level)
    return sorted(groups.values(), key=lambda group: (group["name"], group["id"]))



@admin_bp.route('/insurance', methods=['GET'])
@admin_required
def insurance_management():
    """Insurance management dashboard — lists typed policy definitions (GET only).

    Pure read (INV-ARC-007): opens no FEAT/mutation boundary. Creation and
    editing happen on the dedicated create/edit form, which delegates to
    FEAT-CLASS-003.
    """
    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before managing insurance.", "warning")
        return redirect(url_for('admin.dashboard'))
    selected_class_id = class_context['class_id']
    selected_scope = resolve_feature_class_for_class(selected_class_id, 'insurance')
    if not selected_scope or not selected_scope.get('enabled'):
        abort(404)

    # Explicit availability filter: show selectable (IN_USE) and hidden policies;
    # RETIRED rows are intentionally omitted from the working list.
    rows = insurance_defs.list_insurance_definitions(
        class_id=selected_class_id,
        availability_states=[insurance_defs.IN_USE, insurance_defs.HIDDEN],
    )
    policies = [_insurance_definition_view(r) for r in rows]
    claims = build_filed_claim_rows(
        g.canonical_context, list_insurance_claims(class_id=selected_class_id)
    )

    return render_template(
        'admin_insurance.html',
        current_page='insurance',
        policies=policies,
        claims=claims,
        selected_scope=selected_scope,
    )


@admin_bp.route('/insurance/new', methods=['GET', 'POST'])
@admin_required
def new_insurance_policy():
    """Create a new immutable insurance definition on the spot (full form).

    Teachers configure the complete contract in one pass — there is no
    title-only shell draft. A lawful submission produces a fresh IN_USE
    ``policy_uuid`` row via FEAT-CLASS-003 → FEAT-POL-001.
    """
    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before managing insurance.", "warning")
        return redirect(url_for('admin.dashboard'))
    class_id = class_context['class_id']
    selected_scope = resolve_feature_class_for_class(class_id, 'insurance')
    if not selected_scope or not selected_scope.get('enabled'):
        abort(404)

    if request.method == "POST":
        submission = _insurance_submission_from_form(request.form)
        try:
            row = configure_insurance_definition(
                class_id=class_id,
                submission=submission,
                canonical_context=g.canonical_context,
                availability_state=insurance_defs.IN_USE,
                correlation_id=f"feat:class003:insurance-new:{uuid.uuid4().hex}",
                idempotency_key=f"feat:class003:insurance-new:{uuid.uuid4().hex}",
            )
        except InsuranceContractViolation as exc:
            flash(f"That insurance contract is not lawful: {exc}", "danger")
            return render_template(
                "admin_edit_insurance_policy.html",
                mode="new",
                policy=None,
                submission=submission,
                current_page="insurance",
                insurance_type_choices=_INSURANCE_TYPE_CHOICES,
                charge_frequency_choices=_CHARGE_FREQUENCY_CHOICES,
                nonpayment_mode_choices=_NONPAYMENT_MODE_CHOICES,
                tier_groups=_existing_tier_groups(class_id),
                premium_helper=build_insurance_premium_helper(class_id),
                marketing_badges=MARKETING_BADGES,
            )
        flash(f"Insurance policy '{row.title or row.policy_uuid}' created.", "success")
        return redirect(url_for("admin.insurance_management"))

    return render_template(
        "admin_edit_insurance_policy.html",
        mode="new",
        policy=None,
        submission=None,
        current_page="insurance",
        insurance_type_choices=_INSURANCE_TYPE_CHOICES,
        charge_frequency_choices=_CHARGE_FREQUENCY_CHOICES,
        nonpayment_mode_choices=_NONPAYMENT_MODE_CHOICES,
        tier_groups=_existing_tier_groups(class_id),
        premium_helper=build_insurance_premium_helper(class_id),
        marketing_badges=MARKETING_BADGES,
    )


@admin_bp.route('/insurance/edit/<policy_uuid>', methods=['GET', 'POST'])
@admin_required
def edit_insurance_policy(policy_uuid):
    """Edit an insurance definition — an edit is a new immutable version.

    GET prefills the form from the existing (class-scoped) row. POST validates
    the resubmitted contract through FEAT-CLASS-003, which retires the edited row
    and stores a *new* ``policy_uuid`` row in one context; the prior definition's
    terms are never mutated, so seats already covered under them keep them until
    their coverage ends.
    """
    class_id = g.canonical_context.class_id
    row = insurance_defs.get_insurance_definition(policy_uuid, class_id=class_id)
    if row is None:
        abort(404)
    if row.availability_state == insurance_defs.RETIRED:
        flash(insurance_defs.RETIRED_REFUSAL, "danger")
        return redirect(url_for("admin.insurance_management"))

    if request.method == "POST":
        submission = _insurance_submission_from_form(request.form)
        try:
            new_row = configure_insurance_definition(
                class_id=class_id,
                submission=submission,
                canonical_context=g.canonical_context,
                availability_state=row.availability_state,
                supersedes_policy_uuid=row.policy_uuid,
                correlation_id=f"feat:class003:insurance-edit:{uuid.uuid4().hex}",
                idempotency_key=f"feat:class003:insurance-edit:{uuid.uuid4().hex}",
            )
        except InsuranceContractViolation as exc:
            flash(f"That insurance contract is not lawful: {exc}", "danger")
            return render_template(
                "admin_edit_insurance_policy.html",
                mode="edit",
                policy=_insurance_definition_view(row),
                submission=submission,
                current_page="insurance",
                insurance_type_choices=_INSURANCE_TYPE_CHOICES,
                charge_frequency_choices=_CHARGE_FREQUENCY_CHOICES,
                nonpayment_mode_choices=_NONPAYMENT_MODE_CHOICES,
                tier_groups=_existing_tier_groups(class_id),
                premium_helper=build_insurance_premium_helper(class_id),
                marketing_badges=MARKETING_BADGES,
            )
        flash(f"Insurance policy '{new_row.title or new_row.policy_uuid}' updated (new version).", "success")
        return redirect(url_for("admin.insurance_management"))

    return render_template(
        "admin_edit_insurance_policy.html",
        mode="edit",
        policy=_insurance_definition_view(row),
        submission=None,
        current_page="insurance",
        insurance_type_choices=_INSURANCE_TYPE_CHOICES,
        charge_frequency_choices=_CHARGE_FREQUENCY_CHOICES,
        nonpayment_mode_choices=_NONPAYMENT_MODE_CHOICES,
        tier_groups=_existing_tier_groups(class_id),
        premium_helper=build_insurance_premium_helper(class_id),
        marketing_badges=MARKETING_BADGES,
    )


@admin_bp.route('/insurance/deactivate/<policy_uuid>', methods=['POST'])
@admin_required
def deactivate_insurance_policy(policy_uuid):
    """Hide a policy from new selection (availability HIDDEN); economics untouched."""
    class_id = g.canonical_context.class_id
    try:
        set_insurance_definition_availability(
            class_id=class_id,
            policy_uuid=policy_uuid,
            availability_state=insurance_defs.HIDDEN,
            canonical_context=g.canonical_context,
            correlation_id=f"feat:class003:insurance-hide:{uuid.uuid4().hex}",
            idempotency_key=f"feat:class003:insurance-hide:{uuid.uuid4().hex}",
        )
    except insurance_defs.InsuranceDefinitionNotFound:
        abort(404)
    except InsuranceContractViolation as exc:
        flash(f"{exc}", "danger")
        return redirect(url_for('admin.insurance_management'))
    flash("Insurance policy hidden from new enrollment.", "success")
    return redirect(url_for('admin.insurance_management'))


@admin_bp.route('/insurance/reactivate/<policy_uuid>', methods=['POST'])
@admin_required
def reactivate_insurance_policy(policy_uuid):
    """Put a hidden policy back on sale by re-offering its exact terms.

    A definition row is immutable, so "reactivate" is not a flip back to IN_USE:
    it copies the hidden row's configuration into a new IN_USE ``policy_uuid``
    and supersedes the hidden one. Seats covered under the hidden version keep
    their terms — the terms are identical anyway.
    """
    class_id = g.canonical_context.class_id
    row = insurance_defs.get_insurance_definition(policy_uuid, class_id=class_id)
    if row is not None and row.availability_state == insurance_defs.RETIRED:
        flash(insurance_defs.RETIRED_REFUSAL, "danger")
        return redirect(url_for('admin.insurance_management'))
    if row is None or row.availability_state != insurance_defs.HIDDEN:
        abort(404)

    try:
        configure_insurance_definition(
            class_id=class_id,
            submission=_insurance_submission_from_row(row),
            canonical_context=g.canonical_context,
            availability_state=insurance_defs.IN_USE,
            supersedes_policy_uuid=row.policy_uuid,
            correlation_id=f"feat:class003:insurance-reactivate:{uuid.uuid4().hex}",
            idempotency_key=f"feat:class003:insurance-reactivate:{uuid.uuid4().hex}",
        )
    except InsuranceContractViolation as exc:
        flash(f"That policy cannot go back on sale: {exc}", "danger")
        return redirect(url_for('admin.insurance_management'))
    flash("Insurance policy is available for new enrollment again.", "success")
    return redirect(url_for('admin.insurance_management'))


@admin_bp.route('/insurance/delete/<policy_uuid>', methods=['POST'])
@admin_required
def delete_insurance_policy(policy_uuid):
    """Retire a policy (availability RETIRED); the immutable row is preserved.

    DOM-POL-001 §VI.4 permits removing a RETIRED row only after live
    dependencies drain; that draining path is not yet wired for this family, so
    "delete" retires (permanently unavailable) rather than hard-deleting.
    """
    class_id = g.canonical_context.class_id
    try:
        set_insurance_definition_availability(
            class_id=class_id,
            policy_uuid=policy_uuid,
            availability_state=insurance_defs.RETIRED,
            canonical_context=g.canonical_context,
            correlation_id=f"feat:class003:insurance-retire:{uuid.uuid4().hex}",
            idempotency_key=f"feat:class003:insurance-retire:{uuid.uuid4().hex}",
        )
    except insurance_defs.InsuranceDefinitionNotFound:
        abort(404)
    except InsuranceContractViolation as exc:
        flash(f"{exc}", "danger")
        return redirect(url_for('admin.insurance_management'))
    flash("Insurance policy retired.", "success")
    return redirect(url_for('admin.insurance_management'))


_MISSED_PREMIUM_REFUSALS = {
    "NOT_AUTHORIZED": "You can only decide premiums for the class you are working in. Nothing was changed.",
    "OFFERING_NOT_FOUND": "That insurance plan is not in this class. Nothing was changed.",
    "RECONCILIATION_PENDING": (
        "Renewal processing has not finished recording every missed period, so this list is not "
        "complete. Nothing was changed. Try again after renewal has been processed."
    ),
    "STALE_DECISION": (
        "The missed periods changed since this page was loaded. Nothing was changed. "
        "Review the list and decide again."
    ),
}


def _missed_premium_notice(ctx, class_options) -> dict:
    """What the dashboard shows about unbilled insurance periods. Read-only."""
    from app.feats.insurance_coverage_renewal_feat import (
        RETRY, SKIP, list_blocked_renewals, list_missed_premiums,
    )
    from app.services.store.builders import build_missed_offering_views

    blocks = list_missed_premiums(ctx.class_id)
    versions = {}
    if blocks:
        versions = {
            row.policy_uuid: row
            for row in insurance_defs.list_insurance_definitions(class_id=ctx.class_id)
        }
    return {
        "missed_offerings": build_missed_offering_views(ctx, blocks, versions=versions),
        "blocked_renewals": list_blocked_renewals(ctx.class_id),
        "classes_with_missed_premiums": [
            option.get("display_name") or "Another class"
            for option in class_options
            if option["class_id"] != ctx.class_id and list_missed_premiums(option["class_id"])
        ],
        "retry_choice": RETRY,
        "skip_choice": SKIP,
    }


@admin_bp.route('/insurance/missed-premiums', methods=['POST'])
@admin_required
def decide_missed_insurance_premiums():
    """Retry or Skip one offering's missed periods (FEAT-STOR-007 §V.C)."""
    from app.feats.insurance_coverage_renewal_feat import RETRY, SKIP, decide_missed_premiums

    choice = request.form.get("choice")
    if choice not in (RETRY, SKIP):
        abort(400)
    result = decide_missed_premiums(
        class_id=g.canonical_context.class_id,
        offering_id=request.form.get("offering_id") or "",
        choice=choice,
        shown_cycle_ids=request.form.getlist("cycle_id", type=int),
        canonical_context=g.canonical_context,
        correlation_id=f"corr_insmissed_{uuid.uuid4().hex}",
    )
    if not result.success:
        flash(_MISSED_PREMIUM_REFUSALS[result.error_code], "danger")
    elif not result.decided_cycle_ids:
        flash("This decision was already recorded. Nothing more was changed.", "info")
    elif choice == SKIP:
        flash("Skipped. Nothing is owed for those periods.", "success")
    else:
        flash("Billed. Each premium was charged if the student could cover it; the rest stay owed.", "success")
    return redirect(url_for("admin.dashboard"))


@admin_bp.route('/insurance/claim/<claim_id>', methods=['GET', 'POST'])
@admin_required
def process_claim(claim_id):
    """Review one insurance claim and record the teacher's decision.

    The page shows what is actually being claimed (the lost purchase, or each
    lost day with its hours and the student's explanation), the terms the
    student bought, and a decision form. Payouts are computed by the claim FEAT;
    the teacher may approve fewer hours than claimed per day, with a note.
    """
    from app.feats.insurance_claim_feat import (
        build_productivity_review_context,
        productivity_hourly_rate,
    )
    from app.services.insurance_policy_service import normalize_insurance_type

    # INV-ARC-004 §V.1: class scope is part of the read, not a check after it.
    claim = insurance_claim_service.get_claim(str(claim_id), class_id=g.canonical_context.class_id)
    if claim is None:
        abort(404)
    form = AdminClaimProcessForm()
    claim_basis = claim.claim_basis or {}
    try:
        contract = describe_claim_contract(claim, canonical_context=g.canonical_context)
    except InsuranceClaimPolicyError:
        # Fail visibly: an unresolvable policy lineage means there are no terms to
        # review, and inventing them is how a teacher approves a payout blind.
        abort(404)
    policy = contract.policy
    claim_type = normalize_insurance_type(policy.insurance_type)
    status = getattr(claim.status, "value", claim.status)
    reimbursement = Decimal(str(policy.reimbursement_percentage or 0)) / Decimal("100")

    productivity = None
    hourly_rate = None
    # A decided claim shows what was recorded, never today's rate or cap.
    awaiting_decision = status == "SUBMITTED"
    if claim_type == "PRODUCTIVITY":
        productivity = build_productivity_review_context(claim, canonical_context=g.canonical_context)
        if awaiting_decision:
            try:
                hourly_rate = productivity_hourly_rate(claim.class_id)
            except Exception:  # payroll not configured: show hours without money
                hourly_rate = None

    source_transaction = None
    source_id = claim_basis.get("transaction_id")
    if claim_type == "TRANSACTION" and source_id:
        source_transaction = Transaction.query.filter_by(
            id=int(source_id), class_id=claim.class_id, seat_id=claim.target_seat_id
        ).first()

    estimated_payout = None
    if productivity is not None and hourly_rate is not None:
        estimated_payout = sum(
            (row.student_claimed_hours * hourly_rate * reimbursement for row in productivity.dates),
            Decimal("0"),
        ).quantize(Decimal("0.01"))
    elif awaiting_decision and source_transaction is not None:
        estimated_payout = (abs(source_transaction.amount) * reimbursement).quantize(Decimal("0.01"))
    if estimated_payout is not None and contract.remaining_period_cap is not None:
        estimated_payout = min(estimated_payout, contract.remaining_period_cap)

    claims = insurance_claim_service.list_claims_for_entitlement(
        class_id=claim.class_id,
        entitlement_id=claim.entitlement_id,
        target_seat_id=claim.target_seat_id,
    )
    student_profile = IdentityProfile.query.filter_by(
        seat_id=claim.target_seat_id, class_id=claim.class_id
    ).first()
    student_name = (
        student_profile.full_name if student_profile
        else getattr(claim.target_seat, "public_id", "")
    )
    # A claim filed with a transaction filing window can be late; only a
    # TRANSACTION claim has one (None otherwise).
    filing_window_exceeded = contract.filed_within_window is False

    if form.validate_on_submit():
        decision = (form.status.data or "").strip().lower()
        date_adjustments = None
        if productivity is not None and decision == "approved" and not productivity.dates:
            flash("This claim has no date evidence to approve. Reject it with a reason instead.", "danger")
            return redirect(url_for("admin.process_claim", claim_id=claim.claim_id))
        if productivity is not None and decision == "approved":
            # Lost time is decided per day. A day set to fewer hours than claimed
            # needs a reason; every day at 0 hours is a rejection, and those
            # per-day reasons are what the student is told.
            date_adjustments = {}
            for row in productivity.dates:
                key = row.claim_date.isoformat()
                raw_hours = (request.form.get(f"approve_hours-{key}") or "").strip()
                # A missing value is refused, never read as "approve as claimed".
                try:
                    hours = Decimal(raw_hours)
                except (ArithmeticError, InvalidOperation):
                    flash(f"Enter the hours to approve for {claim_day_label(row.claim_date)}.", "danger")
                    return redirect(url_for("admin.process_claim", claim_id=claim.claim_id))
                date_adjustments[key] = {
                    "hours": hours,
                    "note": (request.form.get(f"approve_note-{key}") or "").strip(),
                }
            if all(adj["hours"] == 0 for adj in date_adjustments.values()):
                missing = [k for k, adj in date_adjustments.items() if not adj["note"]]
                if missing:
                    flash("Give a reason for each day you set to 0 hours.", "danger")
                    return redirect(url_for("admin.process_claim", claim_id=claim.claim_id))
                decision = "rejected"
                form.rejection_reason.data = "\n".join(
                    f"- {claim_day_label(date.fromisoformat(k))}: {adj['note']}"
                    for k, adj in sorted(date_adjustments.items())
                )
        if decision == "approved":
            result = resolve_insurance_claim(
                canonical_context=g.canonical_context,
                claim_id=claim.claim_id,
                approved=True,
                override_reason=form.teacher_notes.data or None,
                filing_window_override_reason=form.filing_window_override_reason.data,
                date_adjustments=date_adjustments or None,
                idempotency_key=f"admin-insurance-approve:{claim.claim_id}",
            )
            if result.success:
                flash("Claim approved.", "success")
                return redirect(url_for("admin.insurance_management"))
            flash(result.error_message or "This claim could not be approved.", "danger")
        elif decision == "rejected":
            reason = (form.rejection_reason.data or "").strip()
            if not reason:
                flash("Give the student a reason when you reject a claim.", "danger")
            else:
                result = resolve_insurance_claim(
                    canonical_context=g.canonical_context,
                    claim_id=claim.claim_id,
                    approved=False,
                    override_reason=reason,
                    idempotency_key=f"admin-insurance-reject:{claim.claim_id}",
                )
                if result.success:
                    flash("Claim rejected.", "info")
                    return redirect(url_for("admin.insurance_management"))
                flash(result.error_message or "This claim could not be rejected.", "danger")

    claim_view = SimpleNamespace(
        id=claim.claim_id,
        student_name=student_name,
        status=status,
        student_first_name=(student_name.split(" ")[0] if student_name else "The student"),
        description=claim_basis.get("description") or "",
        additional_information=(productivity.additional_information if productivity else None),
        filing_window_override_reason=claim.filing_window_override_reason,
        decision_note=claim.decision_note,
    )
    from app.services.insurance_coverage_service import class_local_date

    period_first_day = period_resets_on = None
    if contract.period_start_utc is not None and contract.period_end_utc is not None:
        period_first_day = class_local_date(claim.class_id, contract.period_start_utc)
        period_resets_on = class_local_date(claim.class_id, contract.period_end_utc)
    claim_dates = build_claim_review_dates(
        g.canonical_context,
        claim=claim,
        contract=contract,
        source_transaction=source_transaction,
        productivity=productivity,
        period_first_day=period_first_day,
        period_last_day=(
            obligations_service.last_class_day_before(claim.class_id, contract.period_end_utc)
            if period_resets_on else None
        ),
        period_resets_on=period_resets_on,
    )
    from app.services.insurance_coverage_service import continuation_chain, get_insurance_grant
    from app.services.store.builders import build_filing_interruption_facts, build_waived_periods

    interruption_facts = []
    if filing_window_exceeded and source_transaction is not None:
        grant = get_insurance_grant(claim.class_id, claim.entitlement_id)
        interruption_facts = build_filing_interruption_facts(
            g.canonical_context,
            grant=grant,
            chain=continuation_chain(claim.class_id, grant),
            event_at=source_transaction.timestamp,
            filed_at=claim.submitted_at,
            window_days=contract.claim_window_days,
        )
    return render_template(
        'admin_process_claim.html',
        interruption_facts=interruption_facts,
        waived_periods=build_waived_periods(g.canonical_context, claim.entitlement_id),
        current_page='insurance',
        claim=claim_view,
        claim_dates=claim_dates,
        claim_type=claim_type,
        policy=policy,
        contract=contract,
        productivity=productivity,
        hourly_rate=hourly_rate,
        reimbursement_percentage=policy.reimbursement_percentage,
        source_transaction=source_transaction,
        estimated_payout=estimated_payout,
        recorded_payout=claim.result_amount if status == "APPROVED" else None,
        waiting_period_days=policy.waiting_period_days or 0,
        filing_window_exceeded=filing_window_exceeded,
        claims_stats=SimpleNamespace(
            submitted=sum(1 for c in claims if getattr(c.status, "value", c.status) == "SUBMITTED"),
            approved=sum(1 for c in claims if getattr(c.status, "value", c.status) == "APPROVED"),
            rejected=sum(1 for c in claims if getattr(c.status, "value", c.status) == "REJECTED"),
        ),
        form=form,
    )


# -------------------- TRANSACTIONS --------------------

@admin_bp.route('/transactions')
@admin_required
def transactions():
    """Redirect to banking page - transactions now under banking."""
    safe_args = {
        key: value for key, value in request.args.items()
        if key in _BANKING_REDIRECT_QUERY_KEYS
    }
    return redirect(url_for('admin.banking', **safe_args))


@admin_bp.route('/void-transaction/<int:transaction_id>', methods=['POST'])
@admin_required
def void_transaction(transaction_id):
    """Void a transaction."""
    requested_with = (request.headers.get("X-Requested-With") or "").strip().lower()
    is_json = request.is_json or requested_with == "xmlhttprequest"

    def _safe_referrer_redirect():
        return redirect(url_for('admin.dashboard'))

    def _void_error(message, status_code=400):
        if is_json:
            return jsonify(status="error", message=message), status_code
        flash(message, "error")
        return _safe_referrer_redirect()

    tx = db.session.get(Transaction, transaction_id)
    if tx is None:
        abort(404)

    try:
        ctx = g.canonical_context
        if tx.class_id != ctx.class_id:
            raise access_policy_service.AccessPolicyDenied(reason_code="foreign_class_scope", message="You do not have permission to void this transaction.")

        execute_void_transaction(
            tx,
            correlation_id=f"{tx.correlation_id}:void:{transaction_id}",
            idempotency_key=f"feat:ledger:void:{ctx.class_id}:{transaction_id}",
            actor_seat_id=ctx.seat_id,
        )
        current_app.logger.info(f"Transaction {transaction_id} voided")
    except (AccessScopeDenied, access_policy_service.AccessPolicyDenied) as e:
        db.session.rollback()
        current_app.logger.info("Transaction void denied for %s: %s", transaction_id, e)
        return _void_error("You do not have permission to void this transaction.", status_code=403)
    except TransactionNotReversible as e:
        db.session.rollback()
        current_app.logger.info("Transaction reversal refused for %s: %s", transaction_id, e)
        return _void_error(str(e))
    except ObligationTransactionNotVoidable:
        db.session.rollback()
        return _void_error(
            "This charge settles an obligation and cannot be reversed. Use a manual credit instead.",
        )
    except ValueError as e:
        db.session.rollback()
        current_app.logger.info("Transaction void validation failed for %s: %s", transaction_id, e)
        return _void_error("Transaction could not be voided.")
    except SQLAlchemyError as e:
        db.session.rollback()
        current_app.logger.error(f"Failed to void transaction {transaction_id}: {e}")
        if is_json:
            return jsonify(status="error", message="Failed to void transaction"), 500
        flash("Error voiding transaction.", "error")
        return _safe_referrer_redirect()
    if is_json:
        return jsonify(status="success", message="Transaction voided.")
    flash("Transaction voided.", "success")
    return _safe_referrer_redirect()


# -------------------- HALL PASS MANAGEMENT --------------------

@admin_bp.route('/hall-pass')
@admin_required
def hall_pass():
    """Manage hall pass requests and active passes."""
    ctx = g.canonical_context
    user_id = ctx.user_id
    feature_options = get_admin_feature_join_code_options('hall_pass', canonical_context=g.canonical_context)
    selected_scope = require_admin_feature_scope(
        'hall_pass',
        canonical_context=g.canonical_context,
        requested_block=None,
    )
    selected_join_code = selected_scope['join_code']
    selected_class_id = selected_scope.get('class_id')
    day_bounds = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="evaluation_day_boundaries",
    )
    approved_logs = (
        HallPassLog.query
        .filter(HallPassLog.class_id == selected_class_id)
        .filter(HallPassLog.timestamp >= day_bounds.boundary_start_utc)
        .filter(HallPassLog.timestamp < day_bounds.boundary_end_utc)
        .order_by(HallPassLog.timestamp.asc(), HallPassLog.id.asc())
        .all()
    )
    def _hall_pass_display_row(log):
        seat = getattr(log, "requested_by_seat", None)
        profile = seat.identity_profile if seat and seat.identity_profile else None
        section = seat.class_economy.section if seat and seat.class_economy else None
        return SimpleNamespace(
            id=log.id,
            student_name=profile.full_name if profile else "Unknown",
            reason=log.destination,
            request_time=log.timestamp,
            decision_time=log.timestamp,
            left_time=log.timestamp,
            period=section or "",
        )

    pending_requests = []
    for pending_request in list_open_hall_pass_requests(ctx):
        seat = db.session.get(Seat, pending_request.requested_by_seat_id)
        if not seat or seat.class_id != selected_class_id:
            continue
        profile = seat.identity_profile if seat.identity_profile else None
        section = seat.class_economy.section if seat.class_economy else None
        pending_requests.append(SimpleNamespace(
            id=pending_request.request_id,
            student_name=profile.full_name if profile else "Unknown",
            reason=pending_request.destination,
            request_time=pending_request.requested_at_utc,
            period=section or "",
        ))

    # A pass moves through exactly three states after approval -- approved,
    # left, returned -- per resolve_hall_pass_lifecycle_status, the same
    # resolver the public verification page uses. This page previously asked a
    # cruder question (is the seat's single LATEST attendance event
    # inactive/hall_pass?) with no representation of "returned" at all, so a
    # pass that had completed a full round trip answered that question "no" --
    # identically to a pass that had never been used -- and fell back into
    # Issued forever, offering a "Left Class" button that would send an
    # already-returned student back out if clicked. The v1 behaviour this page
    # is meant to match treats Issued and Out as a temporary holding area, not
    # a permanent record: once returned, a pass leaves both tabs and is only
    # visible in History.
    issued_passes = []
    out_of_class = []
    for log in approved_logs:
        row = _hall_pass_display_row(log)
        lifecycle = resolve_hall_pass_lifecycle_status(
            class_id=selected_class_id,
            seat_id=log.requested_by_seat_id,
            hall_pass_id=log.hall_pass_id,
            day_boundary_start_utc=day_bounds.boundary_start_utc,
            day_boundary_end_utc=day_bounds.boundary_end_utc,
        )
        if lifecycle.status == HALL_PASS_STATUS_RETURNED:
            continue
        if lifecycle.status == HALL_PASS_STATUS_LEFT:
            row.left_time = lifecycle.left_row.timestamp
            out_of_class.append(row)
        else:
            issued_passes.append(row)

    # Get available sections from ClassEconomy
    class_row = get_class_economy(selected_class_id)
    periods = [class_row.section] if class_row and class_row.section else []
    hall_pass_settings = get_hall_pass_settings(selected_class_id)
    out_limit = hall_pass_settings.max_queue_limit if hall_pass_settings else 1

    # Lazily generate the hall pass verification token if needed
    canonical_teacher_user = db.session.get(User, g.canonical_context.user_id) if hasattr(g, 'canonical_context') else None

    verify_url = None
    verify_qr_data_uri = None
    if canonical_teacher_user and canonical_teacher_user.hall_pass_verify_token:
        verify_url = url_for(
            'main.verify_hall_pass',
            teacher_public_token=canonical_teacher_user.hall_pass_verify_token,
            _external=True,
        )
        qr_buffer = io.BytesIO()
        qrcode.make(verify_url).save(qr_buffer, format='PNG')
        verify_qr_data_uri = (
            'data:image/png;base64,' + base64.b64encode(qr_buffer.getvalue()).decode('ascii')
        )

    # INV-ARC-022 §V.8: every time reaches the template as text.
    from app.services.payroll.builders import add_hall_pass_time_displays
    add_hall_pass_time_displays(g.canonical_context, pending_requests + issued_passes + out_of_class)

    return render_template(
        'admin_hall_pass.html',
        pending_requests=pending_requests,
        issued_passes=issued_passes,
        out_of_class=out_of_class,
        out_limit=out_limit,
        available_periods=periods,
        current_page="hall_pass",
        verify_url=verify_url,
        verify_qr_data_uri=verify_qr_data_uri,
        feature_options=feature_options,
        selected_feature_scope=selected_scope,
        current_join_code=selected_join_code,
    )


# -------------------- ECONOMY HEALTH --------------------

@admin_bp.route('/economy-policy', methods=['POST'])
@admin_required
def update_economy_policy():
    from app.feats.class_configuration.feat_class_005_economic_engine_evolution import (
        execute_evolve_economic_engine,
    )

    ctx = g.canonical_context
    user_id = ctx.user_id
    class_id = ctx.class_id
    if not class_id:
        abort(404)

    policy_mode = normalize_policy_mode(request.form.get('policy_mode'))

    # Enumerate features actually enabled on this class (per ClassFeature rows).
    # FEAT-CLASS-005 fails closed if any listed feature isn't currently enabled,
    # so we filter through the authoritative check rather than trusting UI options.
    from app.services.class_configuration_query_service import is_feature_enabled
    all_features = ClassFeature.feature_names()
    feature_list = [f for f in all_features if is_feature_enabled(class_id, f)]
    if not feature_list:
        flash("No features are enabled for this class yet.", "error")
        return redirect(url_for('admin.economic_engine'))

    result = execute_evolve_economic_engine(
        canonical_context=ctx,
        class_id=class_id,
        updates={'economy_policy_mode': policy_mode},
        feature_list=feature_list,
        idempotency_key=f"feat:class-005:policy-mode:{class_id}:{policy_mode}",
    )
    if not result.success:
        current_app.logger.error(
            "FEAT-CLASS-005 policy-mode evolve failed: %s - %s",
            result.error_code, result.error_message,
        )
        flash(f"Error updating economy policy: {result.error_message}", "error")
        return redirect(url_for('admin.economic_engine'))

    # Update display metadata on FeatureSettings. execute_evolve_economic_engine()
    # above opened its OWN FEAT-CLASS-005 context, committed, and CLOSED it — so
    # there is no ambient FEAT context here. These trailing mutations (lazy
    # FeatureSettings create, economy_policy_updated_at write) must run inside
    # their own inline FEAT or they are blocked at flush by the integrity hook.
    # A mode change never revokes a scheduled rebalance: scheduling it was an
    # explicit teacher action, and any cancellation must itself be explicit
    # (owner ruling 2026-09-30; DOM-CLASS-003 §IX, FEAT-ECON-001 §X).
    with FEATContext(
        "FEAT-CLASS-005",
        idempotency_key=f"feat:class-005:policy-meta:{class_id}:{policy_mode}",
    ):
        settings_row = get_feature_settings_row_for_class(class_id, create=True)
        if settings_row:
            settings_row.economy_policy_updated_at = canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="current_time",
            ).canonical_now_utc

    current_app.logger.info(
        "Economy policy mode changed mode=%s", policy_mode,
    )
    flash(f"Economy policy updated to {POLICY_MODES[policy_mode]['label']}.", "success")
    return redirect(url_for('admin.economic_engine', review_rebalance=1))


@admin_bp.route('/economy-policy/rebalance', methods=['POST'])
@admin_required
def apply_economy_rebalance():
    user_id = g.canonical_context.user_id
    current_class_id = g.canonical_context.class_id
    feature_options = get_admin_feature_join_code_options('payroll', canonical_context=g.canonical_context)
    selected_scope = next((option for option in feature_options if option.get('class_id') == current_class_id), None)
    if not selected_scope:
        abort(404)
    # No activation choice (owner ruling 2026-09-30): rent terms take effect from
    # the first unbilled rent period, store prices and the overdraft fee at once
    # (FEAT-ECON-001 §VI-§VIII). A submitted activation_mode is ignored.
    selected_keys = set(request.form.getlist('selected_changes'))
    # No FeatureSettings row is read here. Fetching one with create=True flushed a
    # new row outside a FEAT context, so this route raised for any class that did
    # not already have one — and both branches below only ever needed the class_id
    # that `selected_scope` has already been authority-checked for.
    payroll_settings, rent_settings, insurance_policies = _load_economy_rebalance_context(
        g.canonical_context,
        selected_scope['class_id'],
    )

    if not payroll_settings:
        flash("Payroll settings are required before a rebalance can be applied.", "warning")
        return redirect(url_for('admin.economic_engine', review_rebalance=1))

    checker = EconomyBalanceChecker(g.canonical_context.user_id, class_id=getattr(payroll_settings, "class_id", None))
    effective_class_id = selected_scope.get("class_id")
    effective_class = get_class_economy(effective_class_id) if effective_class_id else None
    scoped_store_items = (
        # Sellable versions only: a retired version is a prior draft or a
        # withdrawn product and priced nothing that a student can buy today.
        store_service.list_products(effective_class.class_id, states=(store_service.IN_USE,))
        if effective_class else []
    )
    analysis = checker.analyze_economy(
        payroll_settings=payroll_settings,
        rent_settings=rent_settings,
        insurance_policies=insurance_policies,
        fines=[],
        store_items=scoped_store_items,
        expected_weekly_hours=_resolve_expected_weekly_hours(payroll_settings),
    )
    if analysis.cwi is None:
        flash("Configure expected weekly hours on the Economic Engine page before running a rebalance.", "warning")
        return redirect(url_for('admin.economic_engine'))
    preview_items = _build_rebalance_preview(
        g.canonical_context,
        selected_scope.get("class_id"),
        checker,
        analysis.cwi.cwi,
        rent_settings,
        insurance_policies,
        store_items=scoped_store_items,
    )

    change_plan = [
        item['change']
        for item in preview_items
        if item.get('key') in selected_keys and item.get('change')
    ]

    for change in change_plan:
        # Advisory rows (insurance) carry no change, so read it with .get.
        key = next(
            item['key'] for item in preview_items
            if item.get('change') is change or item.get('change') == change
        )
        safe_key = key.replace(':', '-')
        mode = request.form.get(f"rebalance_mode_{safe_key}", "midpoint")
        if mode == "custom":
            raw = (request.form.get(f"rebalance_amount_{safe_key}") or '').strip()
            if not raw:
                flash(f"Enter a custom amount for {change.get('type')}.", "warning")
                return redirect(url_for('admin.economic_engine', review_rebalance=1))
            try:
                amount = Decimal(raw)
            except (InvalidOperation, ValueError):
                flash("Enter valid custom amounts.", "warning")
                return redirect(url_for('admin.economic_engine', review_rebalance=1))
            row = next(item for item in preview_items if item['key'] == key)
            if amount < Decimal(row['recommended_min']) or amount > Decimal(row['recommended_max']):
                flash("Custom amounts must remain within the recommended range.", "warning")
                return redirect(url_for('admin.economic_engine', review_rebalance=1))
            change['new_value'] = str(amount.quantize(Decimal('0.01')))

    if not change_plan:
        flash("No rebalance changes were selected.", "warning")
        return redirect(url_for('admin.economic_engine', review_rebalance=1))

    # FEAT-CLASS-005 is HIGH blast radius and requires an idempotency_key, so it cannot
    # be supplied via the bare @requires_feat_context route decorator (which passes no key
    # and would fail fatally on entry). Open the FEAT inline with a deterministic key that
    # wraps only the mutation section.
    choice_fingerprint = []
    for change in change_plan:
        # Advisory rows (insurance) carry no change, so read it with .get.
        key = next(
            item['key'] for item in preview_items
            if item.get('change') is change or item.get('change') == change
        )
        safe_key = key.replace(':', '-')
        mode = request.form.get(f"rebalance_mode_{safe_key}", "midpoint")
        choice_fingerprint.append(f"{key}:{mode}:{change.get('new_value')}")
    rebalance_fingerprint = hashlib.sha256(
        '|'.join(sorted(choice_fingerprint)).encode("utf-8")
    ).hexdigest()[:16]
    rebalance_idempotency_key = (
        f"feat:class-005:rebalance:{selected_scope['class_id']}:{rebalance_fingerprint}"
    )
    with FEATContext("FEAT-CLASS-005", idempotency_key=rebalance_idempotency_key):
        applied_labels, scheduled_rows = execute_rebalance(
            g.canonical_context.seat_id,
            selected_scope['class_id'],
            change_plan,
            rent_settings=rent_settings,
            canonical_context=g.canonical_context,
        )
    current_app.logger.info(
        "Economy rebalance applied=%s scheduled_rent_rows=%s",
        applied_labels,
        len(scheduled_rows),
    )
    messages = []
    if applied_labels:
        messages.append(f"Applied {len(applied_labels)} setting(s) now.")
    if scheduled_rows:
        rent_count = sum(
            1 for change in change_plan if change.get('type') in RENT_CHANGE_TYPES
        )
        messages.append(
            f"Saved {rent_count} rent setting(s); they take effect from the next rent bill "
            "not yet sent, and bills already sent keep their amounts."
        )
    flash(" ".join(messages) or "No rebalance changes were applied.", "success")

    return redirect(url_for('admin.economic_engine'))


@admin_bp.route('/economic-engine')
@admin_required
def economic_engine():
    """Show a holistic view of the current economy configuration and CWI health."""
    user_id = g.canonical_context.user_id
    current_class_id = g.canonical_context.class_id
    feature_options = get_admin_feature_join_code_options('payroll', canonical_context=g.canonical_context)
    selected_scope = next((option for option in feature_options if option.get('class_id') == current_class_id), None)
    if not selected_scope:
        abort(404)

    payroll_settings, rent_settings, insurance_policies = _load_economy_rebalance_context(
        g.canonical_context,
        selected_scope['class_id'],
    )
    has_payroll_settings = payroll_settings is not None

    selected_class_id = selected_scope['class_id']
    fines = []
    store_items = (
        store_service.list_products(selected_class_id, states=(store_service.IN_USE,))
        if selected_class_id else []
    )

    economic_engine = _resolve_economic_engine_for_class_id(selected_class_id) if selected_class_id else None

    def summarize_banking(settings):
        if not settings:
            return {
                'level': 'warning',
                'title': 'Banking not configured',
                'message': 'Savings interest is off. Enable interest to reward saving and balance rent.',
                'apy': None,
            }

        # Keep as Decimal for precise comparison
        from app.models import _quantize_currency
        apy = _quantize_currency((settings.interest_rate or Decimal('0')) * Decimal('100'))
        payout = settings.interest_payout_frequency or 'monthly'

        if apy <= Decimal('0'):
            level = 'warning'
            message = 'Interest is disabled. Set a small APY so students can grow savings over time.'
        elif apy >= 25:
            level = 'warning'
            message = 'High APY may cause runaway balances. Consider lowering the rate to keep savings meaningful.'
        else:
            level = 'success'
            message = f'Savings APY is set to {apy:.2f}% with {payout} payouts.'

        return {
            'level': level,
            'title': 'Banking & Interest',
            'message': message,
            'apy': apy,
            'payout': payout,
        }

    analysis = None
    warnings_by_level = {'critical': [], 'warning': [], 'info': []}
    warnings_by_feature = {}
    actionable_warnings = []
    health_warning_summary = []
    recommendations = {}
    cwi_calc = None
    snapshot = None
    analysis_schedule = None
    expected_hours = _resolve_expected_weekly_hours(payroll_settings) if payroll_settings else None
    pay_rate_per_minute = payroll_settings.pay_rate if payroll_settings else None

    if payroll_settings and expected_hours is not None:
        checker = EconomyBalanceChecker(user_id, class_id=getattr(payroll_settings, "class_id", None))
        payload, snapshot = _get_frozen_economy_analysis_payload(
            user_id,
            checker,
            payroll_settings,
            rent_settings=rent_settings,
            insurance_policies=insurance_policies,
            fines=fines,
            store_items=store_items,
        )
        analysis = _deserialize_economy_analysis_payload(payload)
        if analysis and analysis.cwi is not None:
            cwi_calc = analysis.cwi
            analysis_schedule = analysis.analysis_schedule
            pay_rate_per_minute = cwi_calc.pay_rate_per_minute
            recommendations = analysis.recommendations

            actionable_warnings, warnings_by_level, warnings_by_feature, health_warning_summary = _filter_economy_health_warnings(
                analysis,
                rent_settings,
                insurance_policies,
                fines,
                store_items,
            )

    policy_summary = _build_policy_summary(
        selected_scope,
        analysis,
        rent_settings,
        insurance_policies,
        fines,
        warnings=actionable_warnings,
    )
    pending_rebalance_effective_at = _extract_pending_rebalance_effective_at(selected_class_id)
    rebalance_preview = []
    show_rebalance_review = request.args.get('review_rebalance') == '1'
    if payroll_settings and show_rebalance_review and cwi_calc:
        checker = EconomyBalanceChecker(
            user_id,
            policy_mode=policy_summary['mode'],
            class_id=getattr(payroll_settings, "class_id", None),
        )
        rebalance_preview = _build_rebalance_preview(
            g.canonical_context,
            g.canonical_context.class_id,
            checker,
            cwi_calc.cwi,
            rent_settings,
            insurance_policies,
            store_items=store_items,
        )

    feature_links = {
        'rent': url_for('admin.rent_settings'),
        'insurance': url_for('admin.insurance_management'),
        'fine': url_for('admin.payroll'),
        'store': url_for('admin.store_management'),
        'budget survival test': url_for('admin.payroll'),
    }

    # Insurance recommendation is owned exclusively by the Economic Engine
    # (SPEC-ECON-003 §4.5). Surface a representative weekly-premium range for the
    # active economic mode; the product-aware edit flow supplies per-policy detail.
    insurance_recommendation = None
    if cwi_calc is not None and cwi_calc.cwi is not None:
        from app.services.economic_engine import resolve_insurance, TRANSACTION
        from app.models import _quantize_currency
        _ins = resolve_insurance(
            product=TRANSACTION,
            cwi=cwi_calc.cwi,
            mode=policy_summary['mode'],
            # This is a representative weekly figure for the dashboard summary card,
            # not tied to any one policy's own billing cadence (see comment above) —
            # "weekly" is a deliberate, explicit choice here, not the engine's default.
            coverage_period="weekly",
        )
        _rate_lo, _rate_hi = _ins.recommended_ranges['premium_rate']
        insurance_recommendation = {
            'weekly_min': float(_quantize_currency(_ins.cwi * Decimal(str(_rate_lo)))),
            'weekly_max': float(_quantize_currency(_ins.cwi * Decimal(str(_rate_hi)))),
        }

    return render_template(
        'admin_economic_engine.html',
        current_page='economic_engine',
        payroll_settings=payroll_settings,
        has_payroll_settings=has_payroll_settings,
        cwi_calc=cwi_calc,
        expected_hours=expected_hours,
        pay_rate_per_minute=pay_rate_per_minute,
        rent_settings=rent_settings,
        insurance_count=len(insurance_policies),
        store_item_count=len(store_items),
        fine_count=len(fines),
        banking_settings=economic_engine,
        banking_summary=summarize_banking(economic_engine),
        analysis=analysis,
        warnings_by_level=warnings_by_level,
        warnings_by_feature=warnings_by_feature,
        actionable_warning_count=len(actionable_warnings),
        health_warning_summary=health_warning_summary,
        recommendations=recommendations,
        insurance_recommendation=insurance_recommendation,
        snapshot=snapshot,
        analysis_schedule=analysis_schedule,
        policy_modes=POLICY_MODES,
        policy_summary=policy_summary,
        policy_dates=build_economic_policy_dates_view(
            g.canonical_context,
            policy_updated_at=policy_summary['updated_at'],
            pending_rebalance_effective_at=pending_rebalance_effective_at,
        ),
        rebalance_preview=rebalance_preview,
        show_rebalance_review=show_rebalance_review,
        feature_links=feature_links,
        payroll_link=url_for('admin.payroll'),
        banking_link=url_for('admin.banking'),
        rent_link=url_for('admin.rent_settings'),
        insurance_link=url_for('admin.insurance_management'),
        store_link=url_for('admin.store_management'),
    )


def _build_payroll_event_display_rows(*, ctx, payroll_events, class_label=None):
    """Build template-safe rows from PROD payroll events plus Ledger amounts."""
    if not payroll_events:
        return []

    target_seat_ids = {event.target_seat_id for event in payroll_events}
    class_row = get_class_economy(ctx.class_id)
    resolved_class_label = class_label or (
        class_row.display_name
        if class_row and class_row.display_name
        else (class_row.join_code if class_row else ctx.class_id)
    )
    # Claimed student seats only (DOM-IDEN-002 §VIII). Events recorded before a
    # seat was unclaimed survive on that seat; rendering them here listed payroll
    # history for a seat that is no longer an economic participant.
    seat_lookup = {
        seat.id: seat
        for seat in Seat.query.filter(
            Seat.class_id == ctx.class_id,
            Seat.id.in_(target_seat_ids),
            Seat.role == "student",
            Seat.claimed_at.isnot(None),
        ).all()
    } if target_seat_ids else {}
    ledger_rows = (
        Transaction.query.filter(
            Transaction.class_id == ctx.class_id,
            Transaction.correlation_id.in_({event.correlation_id for event in payroll_events}),
            Transaction.target_seat_id.in_(target_seat_ids),
        )
        .order_by(Transaction.timestamp.desc(), Transaction.id.desc())
        .all()
        if payroll_events and target_seat_ids
        else []
    )
    ledger_by_event_key = defaultdict(list)
    for tx in ledger_rows:
        ledger_by_event_key[(tx.correlation_id, tx.target_seat_id)].append(tx)

    def _ledger_amount_for_event(event):
        summary=event.summary_json if isinstance(event.summary_json,dict) else {}
        if event.payroll_event_type == 'correction' or (event.payroll_event_type == 'reversal' and ('ledger_result_locator' in summary or 'command_receipt' in summary)):
            from app.feats.attendance_interval_invalidation_feat import ledger_creation_proofs
            from app.services.ledger_recovery_service import get_recovery_outcome_records,get_recovery_outcome,RecoveryIntegrityError
            from app.utils.audit_verifier import verify_record_creation_lineage
            if not summary.get('ledger_result_locator') or not verify_record_creation_lineage('payroll_event',event,ctx.class_id):
                return None
            locators=(summary['ledger_result_locator'],)
            try:
                records=get_recovery_outcome_records(class_id=ctx.class_id,target_seat_id=event.target_seat_id,effect_locators=locators)
                outcome=get_recovery_outcome(class_id=ctx.class_id,target_seat_id=event.target_seat_id,
                    effect_locators=locators,creation_evidence=ledger_creation_proofs(records,ctx.class_id))
            except RecoveryIntegrityError:
                return None
            return -Decimal(outcome['recovered_cents'])/100
        linked = ledger_by_event_key.get((event.correlation_id, event.target_seat_id), [])
        if event.payroll_event_type == "reversal":
            reversal_tx = next((tx for tx in linked if Decimal(tx.amount or 0) < 0), None)
            return Decimal(reversal_tx.amount) if reversal_tx else Decimal("0.00")
        credit_tx = next((tx for tx in linked if Decimal(tx.amount or 0) > 0), None)
        return Decimal(credit_tx.amount) if credit_tx else Decimal("0.00")

    # A lineage is reversed at most once. Resolved as a set for the whole page
    # rather than per row, so rendering history stays one query.
    reversed_correlation_ids = {
        row[0] for row in db.session.query(PayrollEvent.correlation_id).filter(
            PayrollEvent.class_id == ctx.class_id,
            PayrollEvent.payroll_event_type == "reversal",
        ).all()
    }

    payroll_records = []
    for event in payroll_events:
        seat = seat_lookup.get(event.target_seat_id)
        if seat is None:
            # Not a claimed participant, so the event is not displayed. Rendering
            # it as "Unknown" would show a row the teacher cannot act on.
            continue
        summary = event.summary_json if isinstance(event.summary_json,dict) else {}
        ledger_amount = _ledger_amount_for_event(event)
        payroll_records.append({
            'id': event.id,
            'payroll_event_id': event.id,
            'transaction_id': None,
            'timestamp': event.recorded_at,
            'type': event.payroll_event_type,
            'block': getattr(class_row, "section", None) or "",
            'class_label': resolved_class_label,
            'class_id': ctx.class_id,
            'actor_public_id': seat.public_id if seat else None,
            'student_name': (seat.identity_profile.full_name if seat and seat.identity_profile else 'Unknown'),
            'student': None,
            'amount': ledger_amount,
            'display_amount': f"${ledger_amount:.2f}" if ledger_amount is not None else 'Contribution unavailable',
            'account_type': "checking",
            'notes': summary.get("description") or event.payroll_event_type,
            'is_reversal': event.payroll_event_type == "reversal",
            # Automatic payroll is corrected through its attendance interval.
            'can_reverse': event.payroll_event_type == "manual_credit" and bool(
                _reversible_transactions(
                    tx for tx in ledger_by_event_key.get((event.correlation_id, event.target_seat_id), [])
                    if tx.idempotency_key == event.idempotency_key
                )
            ),
        })
    return payroll_records


def _correction_denial(exc):
    code = getattr(exc, 'code', None)
    if code is None and isinstance(exc, ValueError) and exc.args and exc.args[0] in {'PREVIEW_CHANGED', 'PROVENANCE_UNAVAILABLE', 'REPLAY_MISMATCH'}:
        code = exc.args[0]
    if code is None:
        code = 'INTEGRITY_FAILURE'
    pending = code == 'PAYROLL_PENDING'
    if pending:
        code = 'PROVENANCE_UNAVAILABLE'
    messages = {'UNAUTHORIZED_SCOPE':'This student is unavailable in this class.',
        'INCOMPLETE_INTERVAL':'Choose a completed work interval.', 'INVALID_REASON':'Choose a listed reason.',
        'ALREADY_INVALIDATED':'This interval has already been invalidated.',
        'ALREADY_RECOVERED':'This payment has already been reversed.',
        'AUTOMATIC_PAYROLL':'Automatic payroll cannot be reversed. Invalidate the work interval on the student\'s attendance instead.',
        'NOT_REVERSIBLE':'Only a manual payment a teacher entered can be reversed.',
        'PREVIEW_CHANGED':'The attendance or financial facts changed. Review a fresh preview.',
        'REPLAY_MISMATCH':'This command key belongs to a different request.',
        'PROVENANCE_UNAVAILABLE':'Original payment evidence cannot be verified. No changes were made.',
        'INTEGRITY_FAILURE':'The correction could not be verified. No changes were made.',
        'INVALID_REQUEST':'The correction request is incomplete or contains unsupported fields.'}
    code = next((known for known in messages if known == code), 'INTEGRITY_FAILURE')
    status = 500 if code == 'INTEGRITY_FAILURE' else 403 if code == 'UNAUTHORIZED_SCOPE' else 400 if code in {'INVALID_REASON','INCOMPLETE_INTERVAL','INVALID_REQUEST'} else 409
    return jsonify(status='denied', code=code, message='Payroll is pending.' if pending else messages.get(code,messages['INTEGRITY_FAILURE'])), status


def _correction_source_id(value):
    if isinstance(value,bool) or not (isinstance(value,int) or (isinstance(value,str) and value.isascii() and value.isdigit())):
        from app.services.attendance_invalidation_service import AttendanceCorrectionDenied
        raise AttendanceCorrectionDenied('INVALID_REQUEST')
    result=int(value)
    if not 0 < result <= 2147483647:
        from app.services.attendance_invalidation_service import AttendanceCorrectionDenied
        raise AttendanceCorrectionDenied('INVALID_REQUEST')
    return result


def _attendance_correction_target(actor_public_id, ctx):
    nav = _read_student_detail_nav_token(request.args.get('nav',''))
    if (not ctx.class_id or not nav or str(nav.get('user_id')) != str(ctx.user_id)
        or nav.get('actor_public_id') != actor_public_id or nav.get('class_id') != ctx.class_id):
        abort(404)
    target = Seat.query.join(ClassEconomy, ClassEconomy.class_id == Seat.class_id).filter(
        Seat.public_id == actor_public_id, Seat.class_id == ctx.class_id, Seat.role == 'student',
        ClassEconomy.teacher_user_id == ctx.user_id).first()
    if not target or not target.user_id:
        abort(404)
    return target


@admin_bp.route('/students/<string:actor_public_id>/attendance/invalidation', methods=['GET','POST'])
@admin_required
def attendance_interval_invalidation(actor_public_id):
    from app.feats.attendance_interval_invalidation_feat import preview_attendance_interval_invalidation, invalidate_attendance_interval
    from app.services.attendance_invalidation_service import AttendanceCorrectionDenied
    from app.services.ledger_recovery_service import RecoveryIntegrityError
    target = _attendance_correction_target(actor_public_id, g.canonical_context)
    data = request.args if request.method == 'GET' else request.get_json(silent=True) or request.form
    try:
        allowed = {'nav','opening_event_id','closing_event_id','reason_code'} if request.method == 'GET' else {'opening_event_id','closing_event_id','reason_code','idempotency_key','expected_preview_identity','csrf_token'}
        if set(data) - allowed or (request.method == 'POST' and not all(isinstance(data.get(field),str) and data.get(field).strip() for field in ('idempotency_key','expected_preview_identity'))):
            raise AttendanceCorrectionDenied('INVALID_REQUEST')
        if request.method == 'POST' and len(data['idempotency_key']) > 128:
            raise AttendanceCorrectionDenied('INVALID_REQUEST')
        opening, closing = _correction_source_id(data.get('opening_event_id')), _correction_source_id(data.get('closing_event_id'))
        args = dict(ctx=g.canonical_context, target_seat_id=target.id, opening_event_id=opening,
            closing_event_id=closing, reason_code=data.get('reason_code'))
        if request.method == 'GET':
            return jsonify(status='preview', **preview_attendance_interval_invalidation(**args).public())
        return jsonify(invalidate_attendance_interval(**args, idempotency_key=data.get('idempotency_key'),
            expected_preview_identity=data.get('expected_preview_identity')))
    except (AttendanceCorrectionDenied, RecoveryIntegrityError) as exc:
        return _correction_denial(exc)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Attendance correction failed')
        return _correction_denial(AttendanceCorrectionDenied('INTEGRITY_FAILURE'))


@admin_bp.route('/payroll/event/<int:payroll_event_id>/recovery-preview')
@admin_required
def payroll_recovery_preview(payroll_event_id):
    from app.feats.attendance_interval_invalidation_feat import preview_payroll_recovery
    from app.services.attendance_invalidation_service import AttendanceCorrectionDenied
    from app.services.ledger_recovery_service import RecoveryIntegrityError
    if PayrollEvent.query.filter_by(id=payroll_event_id,class_id=g.canonical_context.class_id).first() is None:
        abort(404)
    try:
        return jsonify(status='preview', **preview_payroll_recovery(ctx=g.canonical_context,payroll_event_id=payroll_event_id).public())
    except (AttendanceCorrectionDenied, RecoveryIntegrityError) as exc:
        return _correction_denial(exc)
    except Exception:
        current_app.logger.exception('Payroll correction preview failed')
        return _correction_denial(AttendanceCorrectionDenied('INTEGRITY_FAILURE'))


@admin_bp.route('/payroll/event/<int:payroll_event_id>/reverse', methods=['POST'])
@admin_required
def reverse_payroll_event(payroll_event_id):
    """Confirm the reversal of a teacher-entered manual credit through the owning FEAT."""
    from app.feats.attendance_interval_invalidation_feat import recover_payroll_payment
    from app.services.attendance_invalidation_service import AttendanceCorrectionDenied
    from app.services.ledger_recovery_service import RecoveryIntegrityError
    if PayrollEvent.query.filter_by(id=payroll_event_id,class_id=g.canonical_context.class_id).first() is None:
        abort(404)
    data = request.get_json(silent=True) or request.form
    try:
        if set(data) - {'idempotency_key','expected_preview_identity','csrf_token'} or not all(isinstance(data.get(field),str) and data.get(field).strip() for field in ('idempotency_key','expected_preview_identity')):
            raise AttendanceCorrectionDenied('INVALID_REQUEST')
        if len(data['idempotency_key']) > 128:
            raise AttendanceCorrectionDenied('INVALID_REQUEST')
        return jsonify(recover_payroll_payment(ctx=g.canonical_context,payroll_event_id=payroll_event_id,
            idempotency_key=data.get('idempotency_key'),expected_preview_identity=data.get('expected_preview_identity')))
    except (AttendanceCorrectionDenied, RecoveryIntegrityError) as exc:
        return _correction_denial(exc)
    except Exception:
        db.session.rollback()
        current_app.logger.exception('Payroll recovery failed')
        return _correction_denial(AttendanceCorrectionDenied('INTEGRITY_FAILURE'))


@admin_bp.route('/payroll-history')
@admin_required
def payroll_history():
    """View payroll history with filtering."""
    current_app.logger.info("Entered admin_payroll_history route")
    ctx = g.canonical_context

    start_date_str = request.args.get("start_date")
    end_date_str = request.args.get("end_date")

    query = PayrollEvent.query.filter(PayrollEvent.class_id == ctx.class_id)

    if start_date_str:
        start_date = date.fromisoformat(start_date_str)
        start_bounds = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="evaluation_day_boundaries",
            evaluation_date=start_date,
        )
        query = query.filter(PayrollEvent.recorded_at >= start_bounds.boundary_start_utc)

    if end_date_str:
        end_date = date.fromisoformat(end_date_str)
        end_bounds = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=ctx,
            primitive="evaluation_day_boundaries",
            evaluation_date=end_date,
        )
        query = query.filter(PayrollEvent.recorded_at < end_bounds.boundary_end_utc)

    payroll_events = query.order_by(desc(PayrollEvent.recorded_at), desc(PayrollEvent.id)).all()
    current_app.logger.info(f"Payroll events found: {len(payroll_events)}")
    from app.services.payroll.builders import add_payroll_event_time_displays
    payroll_records = add_payroll_event_time_displays(
        ctx, _build_payroll_event_display_rows(ctx=ctx, payroll_events=payroll_events),
    )

    current_app.logger.info(f"Payroll records prepared: {len(payroll_records)}")

    return render_template(
        'admin_payroll_history.html',
        payroll_history=payroll_records,
        current_page="payroll_history",
        selected_class_id=ctx.class_id,
    )


@admin_bp.route('/run_payroll', methods=['POST'])
@admin_required
def run_payroll(*args, **kwargs):
    """Run attendance-based payroll through the PROD payroll event FEAT."""
    return _run_payroll(g.canonical_context)

def _run_payroll(context):
    """
    Run payroll by recording one boundary-bearing payroll event per student seat.

    FEAT-PROD-003 derives the payable amount from authoritative productivity
    facts and coordinates the matching Ledger credit.
    """
    is_json = request.is_json or request.headers.get("X-Requested-With") == "XMLHttpRequest"
    try:
        # Get the current canonical teacher for proper transaction scoping
        user_id = context.user_id

        if not user_id:
            error_msg = "No canonical user in session"
            current_app.logger.error(f"Payroll error: {error_msg}")
            if is_json:
                return jsonify(status="error", message=error_msg), 401
            flash(error_msg, "admin_error")
            return redirect(url_for('admin.dashboard'))

        # The page names the class it was rendered for; a stale tab must not pay another.
        if _admin_write_has_join_code_conflict(context):
            message = "Class scope mismatch. Switch class from the navigation to continue."
            if is_json:
                return jsonify(status="error", message=message), 403
            flash(message, "admin_error")
            return redirect(url_for('admin.payroll'))

        selected_scope = _require_payroll_feature_scope_from_request(context)
        class_id = selected_scope['class_id']

        # Manual payroll is one of two initiation mechanisms for the canonical
        # economic-cycle completion (DOM-PROD-001 §XV); the other is automatic
        # payroll. Both converge on FEAT-PROD-004 — the route no longer loops over
        # seats or owns any payroll/interpretation/activation logic itself.
        evaluation = canonical_temporal_resolver(
            CLASS_LEVEL_EVALUATION,
            canonical_execution_context=context,
            primitive="current_time",
        )
        boundary_utc = evaluation.canonical_now_utc
        cycle_started_at, cycle_completed_at = get_completed_cycle_window(
            class_id, boundary_utc=boundary_utc
        )

        # Idempotent per client-supplied token: one rendered page carries one
        # token, so a double-submit of the same intended run resolves as a replay;
        # a fresh render (a new intended run) supplies a new token.
        token = (request.form.get("idempotency_token") or "").strip() or secrets.token_hex(12)
        idempotency_key = f"manual-payroll:{class_id}:{token}"

        with FEATContext("FEAT-PROD-004", idempotency_key=idempotency_key):
            # The teacher started this run, so it is TEACHER: it settles work but
            # does not move the next payroll date (DOM-PROD-001 §XV.5).
            result = complete_payroll_cycle(
                ctx=context,
                idempotency_key=idempotency_key,
                cycle_started_at=cycle_started_at,
                cycle_completed_at=cycle_completed_at,
                run_mechanism="TEACHER",
            )

        settled = len(result.settled_seat_ids or [])
        if result.created:
            success_message = (
                f"Payroll cycle complete. Settled {settled} seat(s); "
                f"cycle {result.payroll_cycle_id}."
            )
        else:
            success_message = (
                f"Payroll cycle already completed (cycle {result.payroll_cycle_id})."
            )
        current_app.logger.info(success_message)

        if is_json:
            return jsonify(
                status="success", message=success_message,
                payroll_cycle_id=result.payroll_cycle_id, created=result.created,
            ), 200

        flash(success_message, "admin_success")
        return redirect(url_for('admin.payroll'))
    except NoPayableAttendanceError:
        db.session.rollback()
        message = (
            "Nothing to pay yet. Payroll pays finished work sessions only; "
            "students still working are paid by the first run after they clock out."
        )
        if is_json:
            return jsonify(status="error", message=message), 409
        flash(message, "warning")
        return redirect(url_for('admin.payroll'))
    except PayrollNotConfiguredError:
        db.session.rollback()
        message = (
            "Payroll isn't set up yet. Save your payroll settings first, "
            "then run payroll."
        )
        if is_json:
            return jsonify(status="error", message=message), 409
        flash(message, "warning")
        return redirect(url_for('admin.payroll'))
    except (SQLAlchemyError, Exception) as e:
        db.session.rollback()
        is_db_error = isinstance(e, SQLAlchemyError)
        error_type = "database" if is_db_error else "unexpected"
        current_app.logger.error(f"Payroll {error_type} error: {e}")

        if is_json:
            message = "Database error during payroll. Check logs." if is_db_error else "Unexpected error during payroll."
            return jsonify(status="error", message=message), 500

        flash_message = "Database error during payroll. Check logs." if is_db_error else "Unexpected error during payroll."
        flash(flash_message, "admin_error")
        return redirect(url_for('admin.dashboard'))


def _format_unpaid_time(seconds: int) -> str:
    minutes = max(0, int(seconds)) // 60
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes} min"


def _build_payroll_correction_view(proposal, class_label: str, context) -> dict:
    """Pre-formatted view of a class's correction proposal for the review page."""
    rows = []
    for row in proposal.rows:
        if row.status == CORRECTED:
            status = build_correction_paid_label(context, row.corrected_at)
        elif row.status == NEEDS_REVIEW:
            status = "Needs review: records do not match what was paid; use Manual Payment if pay is owed"
        else:
            status = "Proposed"
        rows.append({
            "seat_id": row.seat_id,
            "student_name": row.student_name,
            "display_unpaid_time": _format_unpaid_time(row.unpaid_seconds),
            "display_amount": f"${row.amount:.2f}",
            "display_status": status,
            "approvable": row.status == PROPOSED,
        })
    return {
        "class_label": class_label,
        "rows": rows,
        "has_approvable": any(row["approvable"] for row in rows),
        "display_proposed_total": f"${proposal.proposed_total:.2f}",
        "display_expires_on": proposal.incident.expires_on_label,
    }


def _post_payroll_corrections(ctx, seat_ids: set[int]) -> list[int]:
    """Post the teacher-approved PROD-PAY-001 corrections through FEAT-PROD-003.

    The service plans (recomputed amounts, deterministic keys); this posts each as
    a manual credit whose actor is the approving teacher's seat and whose mechanism
    is SYSTEM. Each commits on its own, so a retry after a partial failure pays
    only who is still owed. Returns the seats paid.

    Two approvals running at once plan the same students. The second one to post a
    student finds that student already corrected: record_payroll_event replays the
    existing event (its idempotency-key check), or, failing that, the database's
    replay guard refuses the insert. Either way the student is skipped, not counted
    as paid, and the rest of this approval continues. Any other error propagates.
    """
    paid = []
    for posting in plan_class_corrections(ctx=ctx, seat_ids=seat_ids):
        try:
            result = record_payroll_event(
                ctx=ctx,
                target_seat_id=posting.seat_id,
                payroll_event_type="manual_credit",
                correlation_id=posting.correlation_id,
                idempotency_key=posting.idempotency_key,
                policy_uuid=posting.policy_uuid,
                mechanism="SYSTEM",
                summary_json=posting.summary_json,
                amount=posting.amount,
            )
        except IntegrityError as exc:
            constraint = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint != "uq_payroll_event_replay_guard":
                raise
            db.session.rollback()
            continue
        if result.replayed:
            continue
        paid.append(posting.seat_id)
    return paid


@admin_bp.route('/payroll/correction', methods=['GET', 'POST'])
@admin_required
def payroll_correction():
    """Teacher review of the one-time PROD-PAY-001 payroll correction.

    GET is a pure read of the proposal. POST posts only what the teacher approves,
    at amounts recomputed on the server; submitted amounts are never read.
    """
    if not incident_is_open(PROD_PAY_001):
        abort(404)
    selected_scope = _require_payroll_feature_scope_from_request(g.canonical_context)
    class_id = selected_scope['class_id']
    if not verify_teacher_owns_class(class_id, g.canonical_context.user_id):
        abort(403)

    if request.method == 'POST':
        try:
            seat_ids = {
                int(value) for value in request.form.getlist('seat_ids') if str(value).isdigit()
            }
            if not seat_ids:
                flash('Select at least one student to approve.', 'warning')
                return redirect(url_for('admin.payroll_correction'))
            paid = _post_payroll_corrections(g.canonical_context, seat_ids)
            if paid:
                flash(f'Payroll correction posted for {len(paid)} student(s).', 'success')
            else:
                flash('No correction was posted. The selected students may already be paid.', 'warning')
        except HTTPException:
            raise
        except Exception as e:
            db.session.rollback()
            current_app.logger.error("Payroll correction failed: %s", e)
            flash('Error posting the payroll correction. Please reload and check who was paid before trying again.', 'error')
        return redirect(url_for('admin.payroll_correction'))

    class_row = get_class_economy(class_id)
    class_label = (
        (class_row.display_name or class_row.section or class_row.class_id) if class_row else class_id
    )
    view = _build_payroll_correction_view(
        build_class_correction_proposal(class_id), class_label, g.canonical_context)
    return render_template(
        'admin_payroll_correction.html',
        view=view,
        current_page="payroll",
    )


@admin_bp.route('/payroll')
@admin_required
def payroll():
    """
    Enhanced payroll page with tabs for settings, students, rewards, fines, and manual payments.
    """
    ctx = g.canonical_context
    now_eval = canonical_temporal_resolver(
        CLASS_LEVEL_EVALUATION,
        canonical_execution_context=ctx,
        primitive="current_time",
    )
    now_utc = now_eval.canonical_now_utc
    current_time = now_eval.canonical_now
    user_id = ctx.user_id
    current_class_id = ctx.class_id
    feature_options = get_admin_feature_join_code_options('payroll', canonical_context=g.canonical_context)
    selected_scope = next((option for option in feature_options if option.get('class_id') == current_class_id), None)
    if not selected_scope:
        abort(404)
    selected_join_code = selected_scope['join_code']
    selected_block = selected_scope['block']
    selected_class_id = selected_scope['class_id']
    class_row = get_class_economy(selected_class_id)
    class_label = (
        (class_row.display_name if class_row and class_row.display_name else None)
        or (f"Period {selected_block}" if selected_block else selected_join_code)
    )

    # Get class-scoped students and seats directly from canonical seat bindings.
    seats = (
        Seat.query
        .filter(
            Seat.class_id == selected_class_id,
            Seat.role == 'student',
            Seat.claimed_at.isnot(None),
        )
        .all()
    )
    students = seats
    # The setting in force now, and any saved to take effect at a later payroll
    # date (DOM-CLASS-003 §VII, §X: pending payroll changes are disclosed).
    current_setting = current_payroll_setting(selected_class_id, as_of=now_utc)
    pending_settings = pending_payroll_settings(selected_class_id, as_of=now_utc)
    show_setup_banner = current_setting is None
    # The manual run settles only when a payroll setting exists; settlement
    # refuses otherwise, so the page offers the run under the same condition.
    can_run_payroll = class_has_payroll_settings(selected_class_id)
    unpaid_work_notice = build_unpaid_work_notice_view(selected_class_id)
    # The form starts from the setting the next save would follow: the latest
    # pending one if any, else the one in force.
    form_setting = pending_settings[-1] if pending_settings else current_setting

    # Derived, never stored (DOM-PROD-001 §XV.5) — the date the automatic job
    # fires on. A manual run does not move it. UTC; the template formats.
    next_pay_date_utc = derive_class_next_payroll_date(selected_class_id, as_of=now_utc)
    # When a change saved now would take effect.
    next_change_effective_utc = (
        next_payroll_boundary_after(selected_class_id, now_utc) if current_setting else None
    )

    # Recent payroll activity (class-scoped via canonical class_id)
    my_class_ids = [selected_class_id] if selected_class_id else []
    payroll_preview = _build_payroll_preview_state(students, g.canonical_context)
    payroll_summary = payroll_preview["total_summary"]
    payroll_updated_at = payroll_preview["latest_updated_at"]
    payroll_summary_by_class_id = payroll_preview["summary_by_class_id"]

    recent_payroll_events = (
        PayrollEvent.query
        .filter(PayrollEvent.class_id == selected_class_id)
        .order_by(PayrollEvent.recorded_at.desc(), PayrollEvent.id.desc())
        .limit(20)
        .all()
    )
    recent_payrolls = _build_payroll_event_display_rows(
        ctx=ctx,
        payroll_events=recent_payroll_events,
        class_label=class_label,
    )

    total_payroll_estimate = sum(payroll_summary.values())

    class_labels_by_block = {selected_block: class_label} if selected_block else {}

    next_payroll_estimate = sum(
        payroll_summary_by_class_id.get(selected_class_id, {}).get(s.id, Decimal("0.00"))
        for s in students
    ) if selected_class_id else Decimal("0.00")
    next_payroll_date = next_pay_date_utc
    display_next_payroll_estimate = f"${Decimal(str(next_payroll_estimate)):.2f}"

    # Student statistics
    student_stats = []

    # Pre-fetch payroll earnings and last payroll dates from PROD payroll events.
    class_seat_pairs = [(seat.class_id, seat.id) for seat in seats]
    raw_balances = get_batch_balances_by_class_seat(class_seat_pairs)
    seat_map = {(seat.id, seat.class_id): seat for seat in seats}

    scoped_balances_by_student = {}
    for student in students:
        seat = seat_map.get((student.id, selected_class_id))
        balances = raw_balances.get((str(selected_class_id), seat.id)) if seat else None
        if not balances:
            balances = {'checking_cents': 0, 'savings_cents': 0}

        checking_total = Decimal(balances['checking_cents']) / 100
        savings_total = Decimal(balances['savings_cents']) / 100
        scoped_balances_by_student[student.id] = {
            'checking': checking_total,
            'savings': savings_total,
        }

    seat_ids = [s.id for s in seats]
    payroll_events_for_stats = (
        PayrollEvent.query
        .filter(PayrollEvent.class_id == selected_class_id)
        .filter(PayrollEvent.target_seat_id.in_(seat_ids))
        .all()
        if seat_ids else []
    )
    payroll_stat_rows = _build_payroll_event_display_rows(
        ctx=ctx,
        payroll_events=payroll_events_for_stats,
        class_label=class_label,
    )
    payroll_event_by_id = {event.id: event for event in payroll_events_for_stats}
    last_payroll_map = {}
    earnings_map = defaultdict(lambda: Decimal("0.00"))
    for row in payroll_stat_rows:
        event = payroll_event_by_id.get(row["payroll_event_id"])
        seat = seat_map.get((event.target_seat_id, selected_class_id)) if event else None
        if seat is None:
            continue
        if row["type"] == "payroll":
            previous = last_payroll_map.get(seat.id)
            if previous is None or canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=row["timestamp"], reference=previous,
            ).is_later:
                last_payroll_map[seat.id] = row["timestamp"]
        earnings_map[seat.id] += Decimal(row["amount"] or 0)

    seat_id_by_user_class = {}
    for seat_row in seats:
        if seat_row.class_id not in my_class_ids:
            continue
        seat_id_by_user_class.setdefault(
            (seat_row.user_id, seat_row.class_id),
            seat_row.id,
        )

    for student in students:
        # Everything not yet paid, including a session still in progress.
        unpaid_seconds = 0
        class_id = student.class_id
        seat_id = seat_id_by_user_class.get((student.user_id, class_id))
        if seat_id:
            unpaid_seconds = calculate_unpaid_attendance_seconds(
                seat_id, class_id, ctx=g.canonical_context
            )

        unpaid_minutes = unpaid_seconds / 60.0
        estimated_payout = payroll_summary.get(student.id, 0)

        student_stats.append({
            'id': student.id,
            'student_id': student.id,
            'public_id': student.public_id,
            'full_name': (student.identity_profile.full_name if student.identity_profile else "Unnamed student"),
            'student_name': (student.identity_profile.full_name if student.identity_profile else "Unnamed student"),
            'class_id': student.class_id,
            'class_label': class_label,
            'unpaid_minutes': int(unpaid_minutes),
            'estimated_payout': estimated_payout,
            'last_payroll_date': last_payroll_map.get(student.id),
            'total_earned': earnings_map.get(student.id, Decimal('0.00'))
        })

    # Initialize forms
    settings_form = PayrollSettingsForm()
    # `block` field on the form is display-only metadata; no per-class choices in v2.
    settings_form.block.choices = []

    manual_payment_form = ManualPaymentForm()
    fine_form = TeacherFineForm()
    from app.services.economic_engine import resolve_overdraft_fine
    fine_band = resolve_overdraft_fine(class_id=selected_class_id)
    # Quick stats
    avg_payout = total_payroll_estimate / len(students) if students else 0
    display_total_payroll_estimate = f"${Decimal(str(total_payroll_estimate)):.2f}"
    display_avg_payout = f"${Decimal(str(avg_payout)):.2f}"

    # Phase 1: Build payroll view models (eliminates template-level numeric formatting)
    from app.services.payroll.builders import (
        build_student_payroll_status_view,
        build_payroll_configuration_view,
        build_payroll_settings_display,
        build_payroll_settings_form,
    )

    # Pre-format pay rate display strings for the Settings tab (eliminates
    # template-level "%.2f"|format() calls on raw pay_rate values)
    current_setting_display = build_payroll_settings_display(current_setting)
    payroll_form = build_payroll_settings_form(form_setting)
    pending_setting_views = [
        {
            'display_rate_with_unit': build_payroll_settings_display(pending)['display_rate_with_unit'],
            'pay_schedule_type': pending.pay_schedule_type,
            'effective_date': pending.effective_date,
        }
        for pending in pending_settings
    ]

    # Convert student_stats to StudentPayrollStatusView objects
    student_payroll_views = []
    for stat in student_stats:
        # Get balances from scoped_balances_by_student dict
        balances = scoped_balances_by_student.get(stat['id'], {})
        checking_bal = Decimal(str(balances.get('checking', 0)))
        savings_bal = Decimal(str(balances.get('savings', 0)))

        view = build_student_payroll_status_view(
            seat_id=stat['id'],
            class_id=stat['class_id'],
            student_name=stat['student_name'],
            earnings_this_period=stat.get('estimated_payout', Decimal('0.00')),
            taxes_this_period=Decimal('0.00'),  # Taxes not yet calculated in payroll system
            total_earnings_all_time=stat.get('total_earned', Decimal('0.00')),
            total_taxes_all_time=Decimal('0.00'),  # Taxes not yet calculated
            # Student identification fields for Manual Payment tab display
            public_id=stat['public_id'],
            full_name=stat['full_name'],
            class_label=stat['class_label'],
            # Account balances (pre-formatted to eliminate template filters)
            checking_balance=checking_bal,
            savings_balance=savings_bal,
        )
        student_payroll_views.append(view)

    # Build payroll configuration view (eliminates payroll settings display logic)
    payroll_config = build_payroll_configuration_view(
        class_id=selected_class_id,
        settings=current_setting,
        student_statuses=student_payroll_views,
        next_payroll_date=next_pay_date_utc,
    )

    # Payroll history for History tab: PROD payroll business events only.
    payroll_history_events = (
        PayrollEvent.query
        .filter(PayrollEvent.class_id == selected_class_id)
        .order_by(PayrollEvent.recorded_at.desc(), PayrollEvent.id.desc())
        .limit(100)
        .all()
    )
    payroll_history = _build_payroll_event_display_rows(
        ctx=ctx,
        payroll_events=payroll_history_events,
        class_label=class_label,
    )

    # INV-ARC-022 §V.8: every time reaches the template as text.
    from app.services.payroll.builders import add_payroll_event_time_displays, build_payroll_schedule_time_displays
    add_payroll_event_time_displays(ctx, recent_payrolls)
    add_payroll_event_time_displays(ctx, payroll_history)
    payroll_time_displays = build_payroll_schedule_time_displays(
        ctx, next_payroll_date=next_payroll_date, payroll_updated_at=payroll_updated_at,
        next_change_effective=next_change_effective_utc, pending_settings=pending_setting_views,
        first_pay_date=current_setting.first_pay_date if current_setting else None,
        form_first_pay_date=form_setting.first_pay_date if form_setting else None,
    )

    return render_template(
        'admin_payroll.html',
        **payroll_time_displays,
        # Overview tab
        recent_payrolls=recent_payrolls,
        class_label=class_label,
        active_class_id=selected_class_id,
        next_payroll_date=next_payroll_date,  # Pass UTC timestamp
        next_payroll_estimate=next_payroll_estimate,
        display_next_payroll_estimate=display_next_payroll_estimate,
        display_total_payroll_estimate=display_total_payroll_estimate,
        payroll_updated_at=payroll_updated_at,
        total_students=len(students),
        avg_payout=avg_payout,
        display_avg_payout=display_avg_payout,
        # Settings tab
        settings_form=settings_form,
        current_setting=current_setting,
        current_setting_display=current_setting_display,
        pending_settings=pending_setting_views,
        next_change_effective=next_change_effective_utc,  # Pass UTC timestamp
        payroll_form=payroll_form,
        show_setup_banner=show_setup_banner,
        can_run_payroll=can_run_payroll,
        # DOM-PROD-001 §XV.6: composed by the view model from the owning domains.
        unpaid_work_notice=unpaid_work_notice,
        # Students tab (using pre-formatted view models per Phase 1)
        student_stats=student_payroll_views,
        scoped_balances_by_student=scoped_balances_by_student,
        payroll_config=payroll_config,
        # Manual Payment tab
        manual_payment_form=manual_payment_form,
        fine_form=fine_form,
        fine_band=fine_band,
        all_students=student_payroll_views,
        # History tab
        payroll_history=payroll_history,
        payroll_correction_pending=class_has_pending_correction(selected_class_id),
        current_page="payroll",
        feature_options=feature_options,
        selected_feature_scope=selected_scope,
    )


@admin_bp.route('/payroll/settings', methods=['POST'])
@admin_required
def payroll_settings():
    """Save payroll settings for the canonical class context (Simple or Advanced mode)."""
    try:
        ctx = g.canonical_context
        class_id = ctx.class_id
        if not class_id:
            abort(404)

        # Determine which mode we're in
        settings_mode = request.form.get('settings_mode', 'simple')

        # Shared fields
        from app.models import _quantize_currency

        # NOTE: `expected_weekly_hours` is a CWI parameter on EconomicEngine, not a payroll
        # setting. It's edited via the /economy/update-expected-hours route which calls
        # FEAT-CLASS-005. Do not accept it from the payroll settings form.

        # Parse form data based on mode
        if settings_mode == 'simple':
            # Simple mode fields
            pay_rate_per_hour = _quantize_currency(request.form.get('simple_pay_rate', '15.0'))
            pay_rate_per_minute = pay_rate_per_hour / Decimal('60')  # Convert to per-minute for storage

            frequency = request.form.get('simple_frequency', 'biweekly')

            first_pay_date_str = request.form.get('simple_first_pay_date')
            first_pay_date = canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context,
                primitive="evaluation_day_boundaries", evaluation_date=date.fromisoformat(first_pay_date_str),
            ).boundary_start_utc if first_pay_date_str else None

            # Daily time limit is entered as whole hours + whole minutes (minute is the
            # realistic minimum unit) and recombined into the decimal-hours the Float
            # column and payroll consumers expect (int(hours * 3600) seconds).
            dl_hours_raw = (request.form.get('simple_daily_limit_hours') or '').strip()
            dl_minutes_raw = (request.form.get('simple_daily_limit_minutes') or '').strip()
            if not dl_hours_raw and not dl_minutes_raw:
                daily_limit_hours = None
            else:
                try:
                    dl_hours_val = int(dl_hours_raw) if dl_hours_raw else 0
                except ValueError:
                    dl_hours_val = 0
                try:
                    dl_minutes_val = int(dl_minutes_raw) if dl_minutes_raw else 0
                except ValueError:
                    dl_minutes_val = 0
                dl_hours_val = max(dl_hours_val, 0)
                dl_minutes_val = min(max(dl_minutes_val, 0), 59)
                total_hours = dl_hours_val + dl_minutes_val / 60.0
                daily_limit_hours = total_hours if total_hours > 0 else None

            # Only the legal payroll_settings columns are stored (DOM-POL-001A
            # §V.F). The simple form's daily limit is entered as hours + minutes
            # and stored as minutes.
            settings_data = {
                'pay_rate': pay_rate_per_minute,
                'first_pay_date': first_pay_date,
                'pay_schedule_type': frequency,
                'overtime_threshold': None,
                'overtime_threshold_unit': None,
                'max_time_per_day': round(daily_limit_hours * 60, 4) if daily_limit_hours else None,
                'max_time_per_day_unit': 'minutes' if daily_limit_hours else None,
            }

        else:  # Advanced mode
            pay_amount = _quantize_currency(request.form.get('adv_pay_amount', '0.25'))
            time_unit = request.form.get('adv_time_unit', 'minutes')

            # Convert to per-minute for storage. Shares one table with the
            # display side (app/services/payroll/builders.py) so the two
            # directions cannot disagree — they previously did, and the display
            # error round-tripped into the stored rate on every re-save.
            from app.services.payroll.builders import rate_unit_to_per_minute
            pay_rate_per_minute = rate_unit_to_per_minute(pay_amount, time_unit)

            # Overtime threshold: recorded, not yet applied to pay (owner ruling
            # pending). Only the threshold and its unit are legal columns.
            overtime_enabled = 'adv_overtime_enabled' in request.form
            overtime_threshold_raw = request.form.get('adv_overtime_threshold')
            overtime_threshold = _quantize_currency(overtime_threshold_raw) if overtime_threshold_raw else None
            overtime_unit = request.form.get('adv_overtime_unit')

            # Max time per day
            max_time_value_raw = request.form.get('adv_max_time_value')
            max_time_value = _quantize_currency(max_time_value_raw) if max_time_value_raw else None
            max_time_unit = request.form.get('adv_max_time_unit')

            # Pay schedule: weekly, biweekly or monthly (validated below).
            pay_schedule = request.form.get('adv_pay_schedule', 'biweekly')

            first_pay_date_str = request.form.get('adv_first_pay_date')
            first_pay_date = canonical_temporal_resolver(
                CLASS_LEVEL_EVALUATION, canonical_execution_context=g.canonical_context,
                primitive="evaluation_day_boundaries", evaluation_date=date.fromisoformat(first_pay_date_str),
            ).boundary_start_utc if first_pay_date_str else None

            # Only the legal payroll_settings columns are stored (DOM-POL-001A
            # §V.F): the entry unit is folded into pay_rate (per minute).
            settings_data = {
                'pay_rate': pay_rate_per_minute,
                'overtime_threshold': float(overtime_threshold) if overtime_enabled and overtime_threshold is not None else None,
                'overtime_threshold_unit': overtime_unit if overtime_enabled and overtime_threshold is not None else None,
                'max_time_per_day': float(max_time_value) if max_time_value else None,
                'max_time_per_day_unit': max_time_unit if max_time_value else None,
                'pay_schedule_type': pay_schedule,
                'first_pay_date': first_pay_date,
            }

        # Every setting anchors the payroll schedule (DOM-PROD-001 §XV.5), and
        # the schedule is weekly, biweekly or monthly (operator ruling
        # 2026-09-30). Refuse anything else before any write.
        if settings_data['first_pay_date'] is None:
            flash('Choose the first payday. Payroll settings need a first pay date.', 'error')
            return redirect(url_for('admin.payroll'))
        if settings_data['pay_schedule_type'] not in PAY_SCHEDULE_TYPES:
            flash('Choose a pay schedule: weekly, every two weeks, or monthly.', 'error')
            return redirect(url_for('admin.payroll'))

        payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "settings_mode": settings_mode,
                    "class_id": class_id,
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]
        idempotency_key = f"feat:class:payroll-settings:update:{class_id}:{payload_hash}"

        db.session.rollback()
        with FEATContext("FEAT-ADMN-001", idempotency_key=idempotency_key):
            saved = save_payroll_setting(class_id=class_id, settings_data=settings_data)
            effective_date = saved.effective_date
            immediate = not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="later_than",
                candidate=saved.effective_date, reference=saved.created_at,
            ).is_later

        # A change never reprices the open cycle (DOM-CLASS-003 §VII): say when
        # it takes effect, in the class's own calendar.
        if immediate:
            flash('Payroll settings saved. They are in effect now.', 'success')
        else:
            flash(
                'Payroll settings saved. They take effect on the next payroll date, '
                f'{build_payroll_effective_date_text(g.canonical_context, effective_date)}. '
                'Work before then is paid at the current settings.',
                'success',
            )

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error saving payroll settings: {e}")
        flash(f'Error saving payroll settings', 'error')

    return redirect(url_for('admin.payroll'))


@admin_bp.route('/economy/update-expected-hours', methods=['POST'])
@admin_required
def update_expected_weekly_hours():
    """Update EconomicEngine.expected_weekly_hours (CWI parameter) via FEAT-CLASS-005.

    Creates a new immutable EconomicEngine version with the updated value applied
    on top of the current engine's snapshot. Per DOM-CLASS-002, this field lives on
    the Economic Engine, not on payroll settings.
    """
    try:
        from app.models import _quantize_currency
        from app.services.class_configuration_query_service import is_feature_enabled
        from app.feats.class_configuration.feat_class_005_economic_engine_evolution import (
            execute_evolve_economic_engine,
        )

        ctx = g.canonical_context
        class_id = ctx.class_id
        if not class_id:
            abort(404)

        expected_weekly_hours = _quantize_currency(request.form.get('expected_weekly_hours', '5.0'))

        # Validate expected_weekly_hours is within a reasonable range (0.25 to 80)
        if not (0.25 <= expected_weekly_hours <= 80):
            flash('Expected weekly hours must be between 0.25 and 80.', 'error')
            return redirect(url_for('admin.economic_engine'))

        # expected_weekly_hours is a CWI parameter on the Economic Engine and is
        # explicitly meant to be settable BEFORE payroll is configured (the UI says
        # so). Hardcoding feature_list=['payroll'] made FEAT-CLASS-005 fail closed
        # (FEATURE_NOT_ENABLED) whenever payroll wasn't enabled, so the value never
        # persisted. Mirror the economy-policy path: relink the features actually
        # enabled on this class, filtered through the authoritative check.
        all_features = ClassFeature.feature_names()
        feature_list = [f for f in all_features if is_feature_enabled(class_id, f)]
        if not feature_list:
            flash("No features are enabled for this class yet.", "error")
            return redirect(url_for('admin.economic_engine'))

        idempotency_key = (
            f"feat:class-005:expected-hours:{class_id}:{expected_weekly_hours}"
        )
        result = execute_evolve_economic_engine(
            canonical_context=ctx,
            class_id=class_id,
            updates={'expected_weekly_hours': float(expected_weekly_hours)},
            feature_list=feature_list,
            idempotency_key=idempotency_key,
        )

        if not result.success:
            current_app.logger.error(
                f"FEAT-CLASS-005 evolve failed for expected_weekly_hours: "
                f"{result.error_code} - {result.error_message}"
            )
            flash(f'Error updating expected weekly hours: {result.error_message}', 'error')
            return redirect(url_for('admin.economic_engine'))

        flash(f'Expected weekly hours set to {expected_weekly_hours} hours/week.', 'success')

    except ValueError:
        flash('Invalid expected weekly hours value', 'error')
    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating expected weekly hours: {e}")
        flash(f'Error updating expected weekly hours', 'error')

    return redirect(url_for('admin.economic_engine'))


# -------------------- PAYROLL REWARDS & FINES --------------------

@admin_bp.route('/payroll/manual-payment', methods=['POST'])
@admin_required
def payroll_manual_payment():
    """Record manual PROD credits for selected students."""
    form = ManualPaymentForm()

    if form.validate_on_submit():
        try:
            student_ids = request.form.getlist('student_ids')
            payment_type = request.form.get('payment_type', 'deposit')

            description = form.description.data
            amount = Decimal(str(form.amount.data))

            if not student_ids:
                flash('Please select at least one student to apply the payment.', 'warning')
                return redirect(url_for('admin.payroll'))

            if payment_type != 'deposit':
                flash('Manual payments only add money. Use Fine Students to take money from a student.', 'error')
                return redirect(url_for('admin.payroll'))

            if amount <= Decimal("0"):
                flash('Manual credits must use a positive amount.', 'error')
                return redirect(url_for('admin.payroll'))

            selected_scope = _require_payroll_feature_scope_from_request(g.canonical_context)
            selected_class_id = selected_scope['class_id']

            applied_count = 0
            # The nonce used to be fresh on every call (secrets.token_hex(12)),
            # so a retry after a mid-batch failure (a lock timeout, a dropped
            # connection) carried no memory of which students were already
            # paid: the FEAT commits each seat's credit in its own transaction
            # (DOM-LED-001 command-scoped idempotency is per seat, never per
            # submission), and 14 successes before seat 15 timed out meant a
            # resubmit paid those 14 a second time (audit F5). Deriving the
            # nonce from the submission's own content — same teacher, same
            # class, same selection, same description and amount — makes a
            # same-minute retry of that batch replay the same per-seat
            # idempotency_key as the first attempt, instead of minting a new
            # one that bypasses every existing replay guard. The content is
            # bucketed to a 5-minute server-time window (comfortably covering
            # "click Apply again" after a failure) rather than hashed with no
            # time bound at all, so a teacher who runs the identical weekly
            # bonus — same roster, same description, same amount — next week
            # is not silently skipped as a stale "replay" of this one.
            #
            # A hard 5-minute edge has its own failure mode a Codex review on
            # this PR caught: a batch that starts just before the boundary,
            # credits some seats, fails, and is retried just after it would
            # compute a *different* nonce for the retry and find no record of
            # the earlier successes — double-paying exactly the seats this
            # fix exists to protect. So "already applied" is checked against
            # both the current bucket's nonce and the immediately preceding
            # one; only the current bucket's nonce is used for new writes.
            # That covers a retry that crosses at most one boundary (up to
            # ~10 minutes worst case) without reaching back far enough to
            # mistake a genuinely new, later submission for a replay.
            def _manual_credit_nonce(bucket: int, teacher_user_id: int) -> str:
                return hashlib.sha256(
                    "|".join([
                        selected_class_id, teacher_user_id, description,
                        format(amount, 'f'), form.account_type.data, payment_type,
                        str(bucket), ",".join(sorted(student_ids)),
                    ]).encode()
                ).hexdigest()[:24]

            current_bucket = int(canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="current_time",
            ).canonical_now_utc.timestamp() // 300)
            request_nonce = _manual_credit_nonce(current_bucket, g.canonical_context.user_id)
            previous_nonce = _manual_credit_nonce(current_bucket - 1, g.canonical_context.user_id)
            for actor_public_id in student_ids:
                student = _resolve_student_detail_seat(str(actor_public_id), g.canonical_context)
                if student is None or student.class_id != selected_class_id:
                    continue
                # The picker lists claimed seats only; a submitted unclaimed seat
                # takes part in no economic activity, so it receives nothing.
                if student.claimed_at is None or student.user_id is None:
                    continue

                idempotency_key = f"manual_credit:{selected_class_id}:{student.id}:{request_nonce}"
                previous_idempotency_key = (
                    f"manual_credit:{selected_class_id}:{student.id}:{previous_nonce}"
                )

                # The previous bucket is a plain historical fact, not a race:
                # it names a key this process would never write again (only
                # the *current* bucket is ever used for new rows), so an
                # ordinary read is enough to recognize a retry that crossed
                # one boundary and skip re-crediting it.
                already_applied_previous_bucket = PayrollEvent.query.filter(
                    PayrollEvent.class_id == selected_class_id,
                    PayrollEvent.target_seat_id == student.id,
                    PayrollEvent.payroll_event_type == "manual_credit",
                    PayrollEvent.idempotency_key == previous_idempotency_key,
                ).first() is not None
                if already_applied_previous_bucket:
                    applied_count += 1
                    continue

                # The current bucket's key is a live race, not just history:
                # two literally simultaneous submissions (a double-click, two
                # open tabs) could both read "not yet applied" before either
                # commits (CodeRabbit review on PR #1536), and
                # uq_payroll_event_replay_guard can't catch it on its own —
                # that constraint's tuple includes correlation_id, and
                # generate_correlation_id() mints a fresh random one on every
                # call throughout this codebase (cross-domain tracing, never
                # replay safety). A check here, before record_payroll_event,
                # would run in a transaction FEATContext.__enter__ can discard
                # on its way to opening the FEAT's own — on a pooled engine
                # that can hand the FEAT a different physical connection, so a
                # lock acquired out here is not guaranteed to still be held
                # inside it. record_payroll_event (FEAT-PROD-003) now takes
                # the advisory lock and does this same-key existence check as
                # the first statements inside its own owned transaction
                # instead, and returns the existing event when it finds one —
                # see _record_payroll_event_impl in app/feats/prod.py.
                record_payroll_event(
                    ctx=g.canonical_context,
                    target_seat_id=student.id,
                    payroll_event_type="manual_credit",
                    correlation_id=generate_correlation_id(),
                    idempotency_key=idempotency_key,
                    # Manual credits need no payroll setting (DOM-PROD-001 §VIII).
                    mechanism="TEACHER",
                    summary_json={
                        "description": f"Manual Credit: {description}",
                        "source": "admin_payroll_manual_credit",
                    },
                    amount=amount,
                )
                applied_count += 1

            if applied_count == 0:
                # The teacher deliberately selected students and none was paid,
                # which is never a success. The usual cause is a stale tab: class
                # context is one server-side value per teacher, so a second tab
                # switching class leaves this page displaying a roster from a
                # class the session is no longer in, and the loop above correctly
                # skips every seat outside the selected class. The count was
                # honest; the styling and the silence about the cause were not.
                flash(
                    'No students were paid. The selected students are not in your '
                    'current class — your active class may have changed in another '
                    'tab. Reload this page and try again.',
                    'warning',
                )
            else:
                message = f'Manual credit of ${amount:.2f} applied to {applied_count} student(s)!'
                flash(message, 'success')

        except HTTPException:
            raise
        except Exception as e:
            from app.feats.base import InvariantViolation
            if isinstance(e, InvariantViolation):
                raise

            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error processing manual payment: {type(e).__name__}")
            flash('Error processing manual payment. Please try again.', 'error')
    else:
        flash('Invalid form data. Please check your inputs.', 'error')

    return redirect(url_for('admin.payroll'))


def _fine_selection(form, context):
    """Class-scoped seats for the submitted students, or None when any is not in this class.

    A selected student who can't be resolved refuses the whole fine; it is never
    dropped silently from the selection.
    """
    class_id = _require_payroll_feature_scope_from_request(context)['class_id']
    public_ids = list(dict.fromkeys(request.form.getlist('student_ids')))
    seats = [_resolve_student_detail_seat(str(pid), context) for pid in public_ids]
    if not public_ids or any(seat is None or seat.class_id != class_id for seat in seats):
        return class_id, None
    return class_id, seats


def _fine_review(form, class_id, seats, context, *, notice=None):
    """Render the confirmation: requested fine, CWI band and each student's resolved outcome."""
    from app.services.class_configuration_query_service import get_banking_directive
    from app.services.economic_engine import resolve_overdraft_fine
    from app.services.ledger_penalty_service import penalty_preview_digest, resolve_penalty_plans

    resolved = resolve_penalty_plans(
        class_id=class_id, seat_ids=[s.id for s in seats], amount=form.amount.data,
        reason=form.reason.data, actor_seat_id=context.seat_id,
        banking_directive=get_banking_directive(class_id),
    )
    def money(value):
        return f"-${abs(value):.2f}" if value < 0 else f"${value:.2f}"

    seats_by_id = {s.id: s for s in seats}
    band = resolve_overdraft_fine(class_id=class_id)
    amount = resolved[0].intended_plan.debit_amount
    has_band = band.flat_fee_lower is not None
    rows = []
    for r in resolved:
        seat = seats_by_id[r.intended_plan.seat_id]
        profile = seat.identity_profile
        rows.append({
            'public_id': seat.public_id,
            'name': profile.full_name if profile else 'Student',
            'checking_before': money(r.checking_before),
            'savings_before': money(r.savings_before),
            'protection_transfer': money(r.recovery_transfer_amount) if r.recovery_transfer_amount else None,
            'checking_after': money(r.checking_after),
            'savings_after': money(r.savings_after),
            'goes_negative': r.checking_after < 0,
        })
    return render_template(
        'admin_fine_confirm.html',
        form=form,
        amount=money(amount),
        reason=form.reason.data.strip(),
        band_low=money(band.flat_fee_lower) if has_band else None,
        band_high=money(band.flat_fee_upper) if has_band else None,
        out_of_band=has_band and not (band.flat_fee_lower <= amount <= band.flat_fee_upper),
        notice=notice,
        rows=rows,
        preview_digest=penalty_preview_digest(resolved),
        # Minted per review: a double-submitted confirmation replays this token,
        # while a second, deliberate fine with the same amount and reason gets its own.
        submission_token=uuid.uuid4().hex,
        current_page="payroll",
    )


@admin_bp.route('/payroll/fine/review', methods=['POST'])
@admin_required
def payroll_fine_review():
    """Show what a fine will do before anything posts. Writes nothing."""
    form = TeacherFineForm()
    if not form.validate_on_submit():
        flash('Enter a reason and an amount of at least $0.01 for the fine.', 'error')
        return redirect(url_for('admin.payroll'))
    class_id, seats = _fine_selection(form, g.canonical_context)
    if seats is None:
        flash('Select students from your current class to fine. Reload the page if your '
              'active class changed in another tab.', 'warning')
        return redirect(url_for('admin.payroll'))
    return _fine_review(form, class_id, seats, g.canonical_context)


@admin_bp.route('/payroll/fine', methods=['POST'])
@admin_required
def payroll_fine():
    """Apply a reviewed fine to every selected student, or to none (FEAT-LED-006)."""
    from app.feats.base import generate_correlation_id
    from app.feats.penalty_feat import (
        PenaltyPreviewChanged, PenaltyRefused, execute_teacher_penalty,
    )

    form = TeacherFineForm()
    token = (request.form.get('submission_token') or '').strip()
    if not form.validate_on_submit() or not token:
        flash('The fine could not be applied. Review it again.', 'error')
        return redirect(url_for('admin.payroll'))
    class_id, seats = _fine_selection(form, g.canonical_context)
    if seats is None:
        flash('No fine was applied. The selected students are not in your current class.', 'warning')
        return redirect(url_for('admin.payroll'))
    try:
        result = execute_teacher_penalty(
            class_id=class_id,
            seat_ids=[s.id for s in seats],
            amount=form.amount.data,
            reason=form.reason.data,
            actor_seat_id=g.canonical_context.seat_id,
            expected_preview_digest=request.form.get('preview_digest', ''),
            correlation_id=generate_correlation_id(),
            idempotency_key=token,
        )
    except PenaltyPreviewChanged:
        return _fine_review(
            form, class_id, seats, g.canonical_context,
            notice='A balance changed since you reviewed this fine, so nothing was applied. '
                   'Check the updated outcome below and confirm again.',
        )
    except PenaltyRefused as exc:
        flash(str(exc), 'error')
        return redirect(url_for('admin.payroll'))
    if result.replayed:
        flash('This fine was already applied; it was not applied again.', 'info')
    else:
        flash(f'Fine of ${form.amount.data:.2f} applied to {len(result.transactions)} student(s).', 'success')
    return redirect(url_for('admin.payroll'))


# -------------------- ATTENDANCE --------------------

@admin_bp.route('/attendance-log')
@admin_required
def attendance_log():
    """View complete attendance log for the active class.

    Records are loaded client-side from ``/api/attendance/history``, which is
    scoped to exactly one canonical ``class_id`` (the active class). This view
    only renders the shell; it derives nothing from teacher-wide block/section
    metadata (block/section is display-only and never a scoping key).
    """
    active_class_id = (getattr(g.canonical_context, "class_id", None) or "").strip() or None
    if not active_class_id:
        flash("Select a class to view its attendance log.", "warning")
        return redirect(url_for('admin.index'))

    return render_template(
        'admin_attendance_log.html',
        current_page="attendance",
    )


# -------------------- STUDENT DATA IMPORT/EXPORT --------------------

@admin_bp.route('/upload-students', methods=['POST'])
@admin_required
def upload_students():
    """
    Add students from the staging grid (JSON).

    Accepts: { "students": [{"first_name": ..., "last_name": ..., "notes": ...}, ...] }
    Creates Seat entries (unclaimed accounts) in the current class.
    """
    data = request.get_json(silent=True)
    if not isinstance(data, dict) or not isinstance(data.get("students"), list):
        return jsonify(status="error", message="Invalid request."), 400

    rows = data["students"]
    if not rows:
        return jsonify(status="error", message="No students provided."), 400

    user_id = g.canonical_context.user_id
    class_id = (getattr(g.canonical_context, "class_id", None) or "").strip()
    if not class_id:
        return jsonify(status="error", message="Select a class first."), 400

    class_row = verify_teacher_owns_class(class_id, user_id)
    if not class_row:
        return jsonify(status="error", message="Class not found or you do not own it."), 400

    join_code = get_display_join_code(class_id)

    from app.feats.identity_feat import import_student_seats, roster_action_message

    request_key = uuid.uuid4().hex
    try:
        created = import_student_seats(
            canonical_context=g.canonical_context,
            rows=rows,
            correlation_id=f"roster-import:{request_key}",
            idempotency_key=f"roster-import:{class_id}:{request_key}",
            principal=getattr(g, "principal_context", None),
        )
    except ValueError as exc:
        message = roster_action_message(exc, "Student import could not be completed.")
        return jsonify(status="error", message=message, created=0), 400
    return jsonify(status="success", created=created, join_code=join_code, errors=[])


@admin_bp.route('/export-students')
@admin_required
def export_students():
    """Export all student data to CSV."""
    user_id = g.canonical_context.user_id
    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before exporting students.", "warning")
        return redirect(url_for('admin.dashboard'))

    selected_class_id = class_context["class_id"]

    # Create CSV in memory
    output = io.StringIO()
    writer = csv.writer(output)

    # Write header
    writer.writerow([
        # "Block" is retired v1 vocabulary for what v2 calls `section`. No
        # teacher-facing template renders the word any more, so a teacher who
        # filled in "Section" downloaded a column labelled "Block". The value
        # is legitimate -- section is display metadata and an export is a
        # display surface -- and only the label was wrong.
        'First Name', 'Last Name', 'Section', 'Checking Balance',
        'Savings Balance', 'Total Earnings', 'Insurance Plan',
        'Has Completed Setup'
    ])

    # Write student data
    # This export reports balances, earnings and insurance — an economic
    # surface, unlike the re-import roster export, so it lists claimed
    # participants only (DOM-IDEN-002 §VIII).
    seats = Seat.query.filter(
        Seat.class_id == selected_class_id,
        Seat.role == 'student',
        Seat.claimed_at.isnot(None),
    ).all()
    seats.sort(key=lambda seat: (
        (seat.identity_profile.first_name if seat.identity_profile else "").lower(),
        (seat.identity_profile.last_name if seat.identity_profile else "").lower(),
        seat.id,
    ))
    class_seat_pairs = [(seat.class_id, seat.id) for seat in seats]
    raw_balances = get_batch_balances_by_class_seat(class_seat_pairs)
    seat_map = {(seat.user_id, seat.class_id): seat for seat in seats}

    scoped_balances_by_student = {}
    for seat in seats:
        checking_total = Decimal('0.00')
        savings_total = Decimal('0.00')
        earnings_total = Decimal('0.00')
        balances = raw_balances.get((str(selected_class_id), seat.id))
        if not balances:
            balances = {'checking_cents': 0, 'savings_cents': 0, 'earnings': Decimal('0.00')}
        checking_total += Decimal(balances['checking_cents']) / 100
        savings_total += Decimal(balances['savings_cents']) / 100
        earnings_total += Decimal(balances.get('earnings', Decimal('0.00')))
        scoped_balances_by_student[seat.id] = {
            'checking': checking_total,
            'savings': savings_total,
            'earnings': earnings_total,
        }

    # Derive active insurance coverage from entitlement history, scoped to this
    # class. A consumed claim does not end coverage; only EXPIRED/REVOKED does.
    insurance_grants = (
        EntitlementEvent.query
        .filter(
            EntitlementEvent.class_id == selected_class_id,
            EntitlementEvent.target_seat_id.in_([seat.id for seat in seats]),
            EntitlementEvent.entitlement_type == 'INSURANCE',
            EntitlementEvent.event_type == 'GRANTED',
        )
        .order_by(EntitlementEvent.timestamp.asc(), EntitlementEvent.event_id.asc())
        .all()
    )
    terminal_entitlement_ids = {
        row[0]
        for row in (
            db.session.query(EntitlementEvent.entitlement_id)
            .filter(
                EntitlementEvent.class_id == selected_class_id,
                EntitlementEvent.entitlement_id.in_([grant.entitlement_id for grant in insurance_grants]),
                EntitlementEvent.event_type.in_(['EXPIRED', 'REVOKED']),
            )
            .all()
        )
    }
    active_insurance_policy_by_seat = {}
    for grant in insurance_grants:
        if grant.entitlement_id in terminal_entitlement_ids:
            continue
        policy_uuid = (grant.payload or {}).get('policy_uuid')
        if policy_uuid and grant.target_seat_id not in active_insurance_policy_by_seat:
            active_insurance_policy_by_seat[grant.target_seat_id] = policy_uuid
    policy_uuids = set(active_insurance_policy_by_seat.values())
    policies_by_uuid = {
        policy.policy_uuid: policy
        for policy in InsurancePolicy.query.filter(
            InsurancePolicy.class_id == selected_class_id,
            InsurancePolicy.policy_uuid.in_(policy_uuids),
        ).all()
    } if policy_uuids else {}

    for seat in seats:
        # Every seat here already belongs to the single active class, so its
        # section is just a display label pulled off that class row.
        export_block = seat.class_economy.section if seat and seat.class_economy else None

        policy = policies_by_uuid.get(active_insurance_policy_by_seat.get(seat.id))
        insurance_name = policy.title if policy and policy.title else 'None'

        scoped_balances = scoped_balances_by_student.get(seat.id, {})
        checking_balance = scoped_balances.get('checking', Decimal('0.00'))
        savings_balance = scoped_balances.get('savings', Decimal('0.00'))
        total_earnings = scoped_balances.get('earnings', Decimal('0.00'))

        writer.writerow([
            _sanitize_csv_field(seat.identity_profile.first_name if seat.identity_profile else ''),
            _sanitize_csv_field(seat.identity_profile.last_name if seat.identity_profile else ''),
            _sanitize_csv_field(export_block),
            f"{checking_balance:.2f}",
            f"{savings_balance:.2f}",
            f"{total_earnings:.2f}",
            _sanitize_csv_field(insurance_name),
            'Yes' if (seat.user and seat.user.pin_hash is not None) else 'No'
        ])

    # Prepare response
    output.seek(0)
    exported_at = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="current_time",
    ).canonical_now_utc
    from app.utils.temporal_display import format_file_stamp
    filename = f"students_export_{format_file_stamp(exported_at)}.csv"

    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={'Content-Disposition': f'attachment; filename={filename}'}
    )


# -------------------- ADMIN TAP OUT --------------------

def _latest_attendance_events_for_class(class_id: str, seat_ids: list[int] | None = None) -> dict[int, AttendanceSession]:
    query = AttendanceSession.query.filter(AttendanceSession.class_id == class_id)
    if seat_ids is not None:
        if not seat_ids:
            return {}
        query = query.filter(AttendanceSession.target_seat_id.in_(seat_ids))

    events = query.order_by(
        AttendanceSession.target_seat_id.asc(),
        AttendanceSession.timestamp.desc(),
        AttendanceSession.id.desc(),
    ).all()
    latest_by_seat_id = {}
    for event in events:
        latest_by_seat_id.setdefault(event.target_seat_id, event)
    return latest_by_seat_id


@admin_bp.route('/tap-out-students', methods=['POST'])
@admin_required
def tap_out_students():
    """
    Admin endpoint to tap out one or more seats.
    Accepts seat_ids or tap_out_all (taps out all active seats in the teacher's classes).
    """
    data = request.get_json()

    seat_ids = data.get('seat_ids', [])
    reason = data.get('reason', 'Teacher tap-out')
    tap_out_all = data.get('tap_out_all', False)

    if not tap_out_all and not seat_ids:
        return jsonify({"status": "error", "message": "Either seat_ids or tap_out_all must be provided."}), 400

    tapped_out = []
    already_inactive = []
    errors = []
    ctx = g.canonical_context
    class_id = ctx.class_id

    try:
        if tap_out_all:
            student_seats = Seat.query.filter_by(
                class_id=class_id,
                role="student",
            ).filter(Seat.claimed_at.isnot(None)).all()
            latest_by_seat_id = _latest_attendance_events_for_class(class_id)
            seat_ids = [
                seat.id for seat in student_seats
                if is_live_session(ctx, latest_by_seat_id.get(seat.id))
            ]
        else:
            seat_ids = [int(seat_id) for seat_id in seat_ids]
            latest_by_seat_id = _latest_attendance_events_for_class(class_id, seat_ids)

        for seat_id in seat_ids:
            seat = Seat.query.filter_by(
                id=seat_id, class_id=class_id, role="student",
            ).filter(Seat.claimed_at.isnot(None)).first()
            if seat is None:
                errors.append(f"Seat {seat_id} not found in the current class")
                continue

            latest_event = latest_by_seat_id.get(seat_id)
            if not is_live_session(ctx, latest_event):
                profile = IdentityProfile.query.filter_by(seat_id=seat_id).first()
                name = f"{profile.first_name} {profile.last_name}" if profile else "Unnamed student"
                already_inactive.append(name)
                continue

            record_attendance_session(
                ctx=ctx,
                target_seat_id=seat_id,
                actor_seat_id=ctx.seat_id,
                mechanism="teacher",
                status="inactive",
                reason=reason,
                reason_code=AttendanceReasonCode.DONE_FOR_DAY,
                idempotency_key=f"admin_tap_out:{class_id}:{seat_id}:{secrets.token_hex(12)}",
            )

            profile = IdentityProfile.query.filter_by(seat_id=seat_id).first()
            name = f"{profile.first_name} {profile.last_name}" if profile else "Unnamed student"
            tapped_out.append(name)

            current_app.logger.info("Admin tapped out seat %s", seat_log_ref(seat_id))

        message_parts = []
        if tapped_out:
            message_parts.append(f"Successfully tapped out {len(tapped_out)} student(s)")
        if already_inactive:
            message_parts.append(f"{len(already_inactive)} student(s) were already inactive")
        if errors:
            message_parts.append(f"{len(errors)} error(s) occurred")

        return jsonify({
            "status": "success",
            "message": ". ".join(message_parts),
            "tapped_out": tapped_out,
            "already_inactive": already_inactive
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Admin tap-out failed: {e}")
        return jsonify({
            "status": "error",
            "message": "Failed to tap out students due to an internal error."
        }), 500


@admin_bp.route('/tap-in-students', methods=['POST'])
@admin_required
def tap_in_students():
    """
    Admin endpoint to tap in one or more seats.
    Accepts seat_ids list.
    """
    data = request.get_json()

    seat_ids = data.get('seat_ids', [])

    if not seat_ids:
        return jsonify({"status": "error", "message": "seat_ids must be provided."}), 400

    tapped_in = []
    already_active = []
    errors = []
    ctx = g.canonical_context
    class_id = ctx.class_id

    try:
        seat_ids = [int(seat_id) for seat_id in seat_ids]
        latest_by_seat_id = _latest_attendance_events_for_class(class_id, seat_ids)

        for seat_id in seat_ids:
            seat = Seat.query.filter_by(
                id=seat_id, class_id=class_id, role="student",
            ).filter(Seat.claimed_at.isnot(None)).first()
            if not seat:
                # Unclaimed seats are not attendance subjects, so they are not
                # found here either — attendance is paid time (DOM-PROD-001).
                errors.append(f"Seat {seat_id} not found in the current class")
                continue

            latest_event = latest_by_seat_id.get(seat_id)
            if is_live_session(ctx, latest_event):
                profile = IdentityProfile.query.filter_by(seat_id=seat_id).first()
                name = f"{profile.first_name} {profile.last_name}" if profile else "Unnamed student"
                already_active.append(name)
                continue

            profile = IdentityProfile.query.filter_by(seat_id=seat_id).first()
            name = f"{profile.first_name} {profile.last_name}" if profile else "Unnamed student"

            # A seat-level domain refusal (done-for-day locked, or currently out
            # on a hall pass) must not abort the whole batch. Each seat's
            # record_attendance_session call commits its own FEAT transaction
            # independently, so seats processed earlier in this loop are
            # already durably tapped in by the time a later seat's refusal is
            # raised -- letting that propagate to the outer handler previously
            # reported the ENTIRE request as a bare 500 "contact support," with
            # no indication that some students had, in fact, just been tapped
            # in. Caught here instead, per seat, with the actual reason.
            try:
                record_attendance_session(
                    ctx=ctx,
                    target_seat_id=seat_id,
                    actor_seat_id=ctx.seat_id,
                    mechanism="teacher",
                    status="active",
                    reason="Teacher tap-in",
                    idempotency_key=f"admin_tap_in:{class_id}:{seat_id}:{secrets.token_hex(12)}",
                )
            except ValueError as exc:
                errors.append(f"{name}: {exc}")
                continue

            tapped_in.append(name)

            current_app.logger.info("Admin tapped in seat %s", seat_log_ref(seat_id))

        message_parts = []
        if tapped_in:
            message_parts.append(f"Successfully tapped in {len(tapped_in)} student(s)")
        if already_active:
            message_parts.append(f"{len(already_active)} student(s) were already active")
        if errors:
            message_parts.append(f"{len(errors)} error(s) occurred")

        return jsonify({
            "status": "success",
            "message": ". ".join(message_parts),
            "tapped_in": tapped_in,
            "already_active": already_active
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Admin tap-in failed: {e}")
        return jsonify({
            "status": "error",
            "message": "Failed to tap in students. Please try again or contact support."
        }), 500


@admin_bp.route('/students/bulk-adjust-hall-pass-entitlements', methods=['POST'])
@admin_required
def bulk_adjust_hall_pass_entitlements():
    """Bulk grant or remove hall-pass entitlements for selected students."""
    data = request.get_json(silent=True)
    if not isinstance(data, dict):
        return jsonify(status="error", message="A JSON object is required."), 400
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not request_id.strip() or len(request_id) > 128:
        return jsonify(status="error", message="An adjustment request identifier is required."), 400

    # Get parameters
    student_ids = data.get('student_ids', [])
    update_type = data.get('update_type')
    value = data.get('value', 0)

    if not isinstance(student_ids, list) or not student_ids:
        return jsonify({"status": "error", "message": "student_ids must be provided."}), 400

    if update_type not in ['add', 'remove']:
        return jsonify({"status": "error", "message": "update_type must be 'add' or 'remove'."}), 400

    if type(value) is not int or value <= 0:
        return jsonify(status="error", message="Value must be a positive integer."), 400
    if any(type(seat_id) is not int or seat_id <= 0 for seat_id in student_ids):
        return jsonify(status="error", message="Student identifiers must be positive integers."), 400
    student_ids = list(dict.fromkeys(student_ids))

    updated = []
    errors = []

    try:
        # Process each student ID
        for seat_id in student_ids:
            # Entitlements are economic state, so an unclaimed seat is not a
            # subject of one and resolves as not found (DOM-IDEN-002 §VIII).
            student = (
                Seat.query
                .filter(
                    Seat.id == seat_id,
                    Seat.class_id == g.canonical_context.class_id,
                    Seat.role == "student",
                    Seat.claimed_at.isnot(None),
                )
                .first()
            )

            if not student:
                errors.append("Student not found")
                continue

            if not verify_teacher_owns_class(student.class_id, g.canonical_context.user_id):
                errors.append("Student not found")
                continue

            try:
                execute_hall_pass_adjustment(
                    canonical_context=g.canonical_context,
                    target_seat_id=student.id, quantity=value, operation=update_type,
                    idempotency_key=f"hall-pass-adjust:{student.class_id}:{student.id}:{request_id}",
                )
            except ValueError as exc:
                errors.append(f"{student.public_id}: {_hall_pass_adjustment_error_message(exc)}")
                continue

            updated.append(student.identity_profile.full_name if student.identity_profile else "Unnamed student")
            new_value = get_hall_pass_balance(student.id, student.class_id)
            # Seat public id only: names are PII and stay out of logs (INV-ARC-005 §V).
            current_app.logger.info(
                "Admin adjusted hall pass entitlements seat=%s: %s %s, new value: %s",
                student.public_id, update_type, value, new_value,
            )

        # Build response message
        action_text = {
            'add': f'granted {value}',
            'remove': f'removed {value}'
        }

        if updated:
            message = f"Adjusted hall-pass entitlements for {len(updated)} student(s) ({action_text[update_type]})"
            if errors:
                message += f". {len(errors)} student(s) could not be adjusted."
        else:
            message = "No hall-pass entitlements were adjusted."

        return jsonify({
            "status": "success" if updated else "error",
            "message": message,
            "errors": errors,
            "updated": updated
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error("Bulk hall pass update failed (%s)", type(e).__name__)
        return jsonify({
            "status": "error",
            "message": "Failed to update hall passes. Please try again or contact support."
        }), 500


# -------------------- BANKING ROUTES --------------------

@admin_bp.route('/banking')
@admin_required
def banking():
    """Banking surface for the active class: balances, transaction log, savings interest.

    Savings interest is NOT a standalone settings model — it lives on the canonical
    ``EconomicEngine`` (``interest_rate`` fraction, ``interest_payout_frequency``).
    This page reads that engine state plus a class-scoped transaction ledger. The
    GET path is feature-guarded by the ``admin_bp.before_request`` capability
    boundary (endpoint ``admin.banking`` → feature ``banking``); a ``block``/section
    query arg is display-only and is NEVER used to resolve or switch class scope
    (INV-ARC-004 V.2).
    """
    selected_scope = require_admin_feature_scope(
        'banking',
        canonical_context=g.canonical_context,
    )
    selected_class_id = selected_scope['class_id']

    engine = _resolve_economic_engine_for_class_id(selected_class_id)
    interest_rate = engine.interest_rate if engine else None
    # interest_rate is stored as a fraction (0..1.0); surface it to teachers as APY %.
    interest_apy = (
        _quantize_currency((interest_rate or Decimal('0')) * Decimal('100'))
        if interest_rate is not None else Decimal('0.00')
    )
    interest_payout_frequency = (engine.interest_payout_frequency if engine else None) or 'monthly'
    interest_calculation_type = (engine.interest_calculation_type if engine else None) or 'simple'
    compound_frequency = (engine.compound_frequency if engine else None) or 'never'

    # ---- Overdraft protection state — lives on the same canonical engine ----
    # No overdraft/NSF fee is charged (owner ruling 2026-10-07; SPEC-ECON-003
    # §4.5.1.1); only the savings-protection transfer is configurable here.
    overdraft_protection_enabled = bool(engine.overdraft_protection_enabled) if engine else False

    # ---- Economic Engine recommendations (canonical source of pricing logic) ----
    # Advisory only; never persisted. The recommended savings-interest ceiling depends
    # on the compound frequency the teacher intends to use, so resolve it for the
    # currently-configured frequency.
    from app.services.economic_engine import resolve_savings

    savings_reco = resolve_savings(
        class_id=selected_class_id,
        compound_frequency=compound_frequency,
    )

    # ---- Transaction log (class-scoped, filtered, paginated) ----
    account_q = request.args.get('account', '')
    type_q = request.args.get('type', '')
    student_q = request.args.get('student', '').strip()
    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    try:
        page = max(1, int(request.args.get('page', 1)))
    except (TypeError, ValueError):
        page = 1
    per_page = 50

    # Claimed seats only, matching the statistics above and every other economic
    # surface. An unclaimed seat keeps its rows, but listing them here showed the
    # teacher activity for a seat no student holds — under a profile name a
    # claimed classmate may share, which is unreadable rather than informative.
    query = (
        db.session.query(Transaction, Seat)
        .join(Seat, Transaction.seat_id == Seat.id)
        .filter(
            Transaction.class_id == selected_class_id,
            Seat.claimed_at.isnot(None),
        )
    )

    # The student filter is a seat public_id picked from the roster dropdown, never a
    # typed name: a GET query string reaches access logs, history and Referer
    # (INV-ARC-005 §V; DOM-OPS-001 §7 names an actor in a URL by seats.public_id).
    if student_q:
        query = query.filter(Seat.public_id == student_q)

    if account_q:
        query = query.filter(Transaction.account_type == account_q)
    if type_q:
        query = query.filter(Transaction.type == type_q)
    # The picked dates are class days (INV-ARC-015 §X.2): filter on the class
    # day's own [00:00, 24:00) boundaries, not on UTC midnights, which are a
    # different day's worth of transactions in every class but a UTC one.
    if start_date:
        try:
            query = query.filter(
                Transaction.timestamp >= canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=_cle_context(selected_class_id),
                    primitive="evaluation_day_boundaries",
                    evaluation_date=date.fromisoformat(start_date),
                ).boundary_start_utc
            )
        except ValueError:
            flash("Invalid start date format. Please use YYYY-MM-DD.", "danger")
    if end_date:
        try:
            query = query.filter(
                Transaction.timestamp < canonical_temporal_resolver(
                    CLASS_LEVEL_EVALUATION,
                    canonical_execution_context=_cle_context(selected_class_id),
                    primitive="evaluation_day_boundaries",
                    evaluation_date=date.fromisoformat(end_date),
                ).boundary_end_utc
            )
        except ValueError:
            flash("Invalid end date format. Please use YYYY-MM-DD.", "danger")

    total_transactions = query.count()
    total_pages = math.ceil(total_transactions / per_page) if total_transactions else 1
    rows = (
        query.order_by(Transaction.timestamp.desc())
        .limit(per_page)
        .offset((page - 1) * per_page)
        .all()
    )
    from app.services.ledger_balance_query_service import project_posting_states

    posting_states = project_posting_states(tx for tx, _seat in rows)
    reversible = _reversible_transactions(tx for tx, _seat in rows)
    transactions = []
    for (tx, seat), posting_state in zip(rows, posting_states):
        _ip = seat.identity_profile if seat else None
        transactions.append({
            'id': tx.id,
            'timestamp': tx.timestamp,
            'actor_public_id': seat.public_id if seat else None,
            'student_name': (_ip.full_name if _ip else str(seat.id if seat else "")),
            'amount': tx.amount,
            'account_type': tx.account_type,
            'description': tx.description,
            'type': tx.type,
            'posting_state': posting_state.value,
            'reversal': reversible.get(tx.id),
        })

    transaction_types = sorted(
        t[0] for t in db.session.query(Transaction.type)
        .filter(Transaction.class_id == selected_class_id)
        .filter(Transaction.type.isnot(None))
        .distinct()
        .all()
        if t[0]
    )

    # ---- Banking stats via ledger authority (selected class only) ----
    students = [
        seat for seat in Seat.query.filter(
            Seat.class_id == selected_class_id,
            Seat.role == 'student',
        ).all()
        if seat.claimed_at is not None
    ]
    total_checking = Decimal('0.00')
    total_savings = Decimal('0.00')
    students_with_savings = 0
    for student in students:
        checking_balance, savings_balance = get_available_balances(student.id, selected_class_id)
        total_checking += checking_balance
        total_savings += savings_balance
        if savings_balance > 0:
            students_with_savings += 1
    total_deposits = total_checking + total_savings
    average_savings_balance = (total_savings / len(students)) if students else Decimal('0.00')

    from app.services.ledger.builders import build_transaction_time_displays

    return render_template(
        'admin_banking.html',
        transactions=transactions,
        # INV-ARC-022 §V.8: every time reaches the template as text.
        transaction_time_displays=build_transaction_time_displays(g.canonical_context, [tx for tx, _seat in rows]),
        total_checking=total_checking,
        total_savings=total_savings,
        total_deposits=total_deposits,
        students_with_savings=students_with_savings,
        total_students=len(students),
        student_filter_options=sorted(
            (
                (seat.public_id, seat.identity_profile.full_name if seat.identity_profile else seat.public_id)
                for seat in students
            ),
            key=lambda option: option[1].lower(),
        ),
        average_savings_balance=average_savings_balance,
        transaction_types=transaction_types,
        page=page,
        total_pages=total_pages,
        total_transactions=total_transactions,
        interest_apy=interest_apy,
        interest_payout_frequency=interest_payout_frequency,
        interest_calculation_type=interest_calculation_type,
        compound_frequency=compound_frequency,
        overdraft_protection_enabled=overdraft_protection_enabled,
        savings_reco=savings_reco,
        current_page="banking",
        selected_feature_scope=selected_scope,
    )


@admin_bp.route('/banking/settings', methods=['POST'])
@admin_required
def banking_settings_update():
    """Persist savings interest by evolving the canonical Economic Engine.

    Interest lives on ``EconomicEngine`` (there is no standalone banking settings
    model). Saving interest creates a NEW immutable engine version via FEAT-CLASS-005,
    preserving the append-only version timeline. The teacher enters an APY percentage;
    we store it as a 0..1 fraction on ``interest_rate``.
    """
    from app.services.class_configuration_query_service import is_feature_enabled
    from app.feats.class_configuration.feat_class_005_economic_engine_evolution import (
        execute_evolve_economic_engine,
    )

    ctx = g.canonical_context
    # Non-GET writes fail closed when scope cannot be lawfully resolved (require_* 404s).
    selected_scope = require_admin_feature_scope('banking', canonical_context=ctx)
    class_id = selected_scope['class_id']

    try:
        # ---- Savings interest ----
        apy_raw = request.form.get('interest_apy', '0') or '0'
        interest_apy = _quantize_currency(apy_raw)
        if not (Decimal('0') <= interest_apy <= Decimal('100')):
            flash('Interest APY must be between 0% and 100%.', 'error')
            return redirect(url_for('admin.banking'))
        # Convert APY % → 0..1 fraction stored on the engine (ck_economic_engine_rate).
        interest_rate = (interest_apy / Decimal('100')).quantize(Decimal('0.000001'))

        payout_frequency = (request.form.get('interest_payout_frequency', 'monthly') or 'monthly').lower()
        if payout_frequency not in ('weekly', 'monthly'):
            flash('Payout frequency must be weekly or monthly.', 'error')
            return redirect(url_for('admin.banking'))

        calc_type = (request.form.get('interest_calculation_type', 'simple') or 'simple').lower()
        if calc_type not in ('simple', 'compound'):
            flash('Interest calculation type must be simple or compound.', 'error')
            return redirect(url_for('admin.banking'))

        # Compound frequency is coupled to the calculation type (SPEC-ECON-003 §5.6):
        # simple interest never compounds; compound interest requires a real cadence.
        if calc_type == 'simple':
            compound_frequency = 'never'
        else:
            compound_frequency = (request.form.get('compound_frequency', 'monthly') or 'monthly').lower()
            if compound_frequency not in ('daily', 'weekly', 'monthly'):
                flash('Compound frequency must be daily, weekly, or monthly.', 'error')
                return redirect(url_for('admin.banking'))

        # ---- Overdraft protection ----
        # No overdraft/NSF fee is charged (owner ruling 2026-10-07; SPEC-ECON-003
        # §4.5.1.1), so there is nothing else to collect here.
        overdraft_protection_enabled = request.form.get('overdraft_protection_enabled') == 'on'
    except (ValueError, InvalidOperation):
        flash('Invalid banking settings value.', 'error')
        return redirect(url_for('admin.banking'))

    all_features = ClassFeature.feature_names()
    feature_list = [f for f in all_features if is_feature_enabled(class_id, f)]
    if not feature_list:
        flash("No features are enabled for this class yet.", "error")
        return redirect(url_for('admin.banking'))

    updates = {
        'interest_rate': float(interest_rate),
        'interest_payout_frequency': payout_frequency,
        'interest_calculation_type': calc_type,
        'compound_frequency': compound_frequency,
        'overdraft_protection_enabled': bool(overdraft_protection_enabled),
    }

    idempotency_key = (
        f"feat:class-005:banking:{class_id}:{interest_rate}:{payout_frequency}:"
        f"{calc_type}:{compound_frequency}:{overdraft_protection_enabled}"
    )
    result = execute_evolve_economic_engine(
        canonical_context=ctx,
        class_id=class_id,
        updates=updates,
        feature_list=feature_list,
        idempotency_key=idempotency_key,
    )

    if not result.success:
        current_app.logger.error(
            "FEAT-CLASS-005 evolve failed for banking settings: %s - %s",
            result.error_code, result.error_message,
        )
        flash(f'Error updating banking settings: {result.error_message}', 'error')
        return redirect(url_for('admin.banking'))

    flash(
        f'Banking settings saved: {interest_apy:.2f}% APY ({calc_type}, {payout_frequency} payouts), '
        + ('overdraft protection ON' if overdraft_protection_enabled else 'overdraft protection OFF')
        + '.',
        'success',
    )
    return redirect(url_for('admin.banking'))


@admin_bp.route('/account-delete', methods=['GET', 'POST'])
@admin_required
def account_delete():
    """
    Teacher-managed account deletion.

    Deletion executes immediately after timed confirmation gate checks.
    """
    # Deletion authority: canonical context only. No form-supplied identity
    # value, display name, or public id participates in target resolution.
    user_id = g.canonical_context.user_id
    admin = db.session.get(User, user_id)
    if not admin:
        flash('Unable to load your account.', 'error')
        return redirect(url_for('admin.login'))

    # Presentation only (INV-CORE-000 §III.4): lawful Identity display read.
    confirmation_phrase = _account_delete_confirmation_phrase(g.canonical_context)

    if request.method == 'POST':
        _charge_destruction_attempt()
        request_type = request.form.get('request_type')  # account only

        # Validate
        if request_type != 'account':
            flash('Invalid request type. Only account deletion is supported.', 'error')
            return redirect(url_for('admin.account_delete'))

        expected_phrase = confirmation_phrase
        gate_phrase = str(request.form.get('gate_phrase', '')).strip().upper()
        if gate_phrase != expected_phrase:
            flash('Account deletion blocked: confirmation phrase did not match.', 'error')
            return redirect(url_for('admin.account_delete'))

        gate_countdown_seconds = _gate_seconds(request.form.get('gate_countdown_seconds', 0), int)
        if gate_countdown_seconds < 30:
            flash('Account deletion blocked: 30-second safety countdown is required.', 'error')
            return redirect(url_for('admin.account_delete'))

        gate_hold_seconds = _gate_seconds(request.form.get('gate_hold_seconds', 0), float)
        if gate_hold_seconds < 10:
            flash('Account deletion blocked: 10-second hold is required.', 'error')
            return redirect(url_for('admin.account_delete'))

        try:
            # Terminal destruction of the teacher principal, under FEAT-IDEN-007.
            _hard_delete_teacher_account_scope(
                canonical_context=g.canonical_context,
                entry="account", data=request.form,
                correlation_id=generate_correlation_id(),
                idempotency_key=uuid.uuid4().hex,
            )

            session.clear()
            flash(_ACCOUNT_DELETED, 'success')
            return redirect(url_for('admin.login'))
        except DestructionDenied:
            flash(_ACCOUNT_DENIED, 'error')
            return redirect(url_for('admin.account_delete'))
        except (InvariantViolation, _DestructionAborted):
            flash(_ACCOUNT_FAILED, 'error')
            return redirect(url_for('admin.account_delete'))
        except Exception:
            db.session.rollback()
            flash(_ACCOUNT_UNKNOWN, 'error')
            return redirect(url_for('admin.account_delete'))

    return render_template(
        'admin_account_delete.html',
        current_page="account_delete",
        destruction_scope=destruction_scope(admin, entry='account'),
        confirmation_phrase=confirmation_phrase,
    )


@admin_bp.route('/class-delete', methods=['GET'])
@admin_required
def class_delete():
    """Class-scoped destruction surface for the active class.

    Deleting a class is an operation on one tenant, so it belongs with the
    other active-class tools rather than beside account deletion, which acts
    on the global user principal. The destruction itself is still performed by
    ``admin.delete_join_code``, which resolves its target from the canonical
    context alone — nothing rendered here selects what gets destroyed.
    """
    user_id = g.canonical_context.user_id
    active_class_id = (getattr(g.canonical_context, "class_id", None) or "").strip() or None
    active_class_row = (
        verify_teacher_owns_class(active_class_id, user_id) if active_class_id else None
    )
    if not active_class_row:
        flash('Select a class before deleting one.', 'error')
        return redirect(url_for('admin.dashboard'))

    # Presentation only (INV-CORE-000 §III.4): lawful Class display reads.
    terminal = _class_deletion_destroys_principal(user_id, active_class_id)
    return render_template(
        'admin_class_delete.html',
        current_page="class_delete",
        class_confirmation_phrase=_class_delete_confirmation_phrase(active_class_row),
        class_display_label=_class_display_label(active_class_row),
        class_join_code=get_display_join_code(active_class_id),
        deletes_account=terminal,
        destruction_scope=destruction_scope(
            db.session.get(User, user_id), entry='class', class_id=active_class_id,
        ) if terminal else '',
    )


@admin_bp.get('/help-support/tickets/<issue_ref>')
@admin_required
def requester_ticket(issue_ref):
    from app.feats.support_lifecycle import requester_issues
    from app.services.support.builders import requester_view

    issue = requester_issues(g.canonical_context, "teacher").filter(
        Issue.id == _resolve_issue_id_from_ref(issue_ref),
    ).first_or_404()
    ticket = requester_view(issue, "teacher")
    return render_template(
        "admin_requester_ticket.html", current_page="help", ticket=ticket,
    )


@admin_bp.get('/help-support/tickets/<issue_ref>/review')
@admin_required
def requester_ticket_review(issue_ref):
    from app.feats.support_lifecycle import requester_issues, transition_id_column
    from app.services.support.builders import build_proposal_history, requester_view

    issue, transition_id = requester_issues(g.canonical_context, "teacher").filter(
        Issue.id == _resolve_issue_id_from_ref(issue_ref),
    ).add_columns(transition_id_column()).first_or_404()
    ticket = requester_view(issue, "teacher")
    return render_template(
        "admin_requester_ticket.html", current_page="help", ticket=ticket, adjudication=True,
        transition_id=transition_id,
        proposal_history=build_proposal_history(issue),
    )


@admin_bp.post('/help-support/tickets/<issue_ref>/decision')
@admin_required
@requires_feat_context("FEAT-SUP-001", key_per_call=True)
def decide_requester_ticket(issue_ref):
    from app.feats.support_lifecycle import require_current_transition, requester_issues, return_to_developer
    from app.utils.issue_helpers import update_issue_status

    issue = requester_issues(g.canonical_context, "teacher").filter(
        Issue.id == _resolve_issue_id_from_ref(issue_ref),
    ).populate_existing().with_for_update(of=Issue).first_or_404()
    require_current_transition(issue, request.form.get("transition_id"))
    if issue.status != Issue.STATUS_DEV_RESOLVED:
        abort(409)
    decision = request.form.get("decision")
    if decision == "return":
        return_to_developer(issue, issue.actor_public_id, request.form.get("justification", "").strip())
    elif decision == "close":
        issue.closed_at = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        ).canonical_now_utc
        issue.closed_by_type = "teacher"
        update_issue_status(issue, Issue.STATUS_CLOSED, "teacher", issue.actor_public_id)
    else:
        abort(400)
    return redirect(url_for("admin.requester_ticket", issue_ref=issue_ref))


@admin_bp.route('/help-support', methods=['GET', 'POST'])
@admin_required
def help_support():
    """Teacher support center with direct ticket submission to sysadmin."""

    canonical_context = g.canonical_context
    user_id = canonical_context.user_id
    selected_class_id = canonical_context.class_id

    # Every ticket belongs to the active teacher seat and therefore its class.
    active_class_row = (
        verify_teacher_owns_class(selected_class_id, user_id) if selected_class_id else None
    )
    selected_option = (
        {
            'class_id': active_class_row.class_id,
            'join_code': get_display_join_code(active_class_row.class_id),
            'label': active_class_row.display_name or get_display_join_code(active_class_row.class_id),
        }
        if active_class_row
        else None
    )
    selected_join_code = (selected_option["join_code"] if selected_option else get_display_join_code(selected_class_id) or "").strip()
    selected_class_label = selected_option["label"] if selected_option else None

    class_scope_options = (
        [
            {
                'class_id': active_class_row.class_id,
                'join_code': get_display_join_code(active_class_row.class_id),
                'label': active_class_row.display_name or get_display_join_code(active_class_row.class_id),
                'class_public_id': active_class_row.class_public_id or '',
            }
        ]
        if active_class_row
        else []
    )

    teacher_seat = db.session.get(Seat, canonical_context.seat_id) if canonical_context.seat_id else None
    actor_public_id = teacher_seat.public_id if teacher_seat else None

    def _support_report_views(issues):
        return build_teacher_support_report_views(canonical_context, issues)

    # Form topic -> the system IssueCategory it files under. The rows are seeded
    # by migration e1c7a4b9d2f3 (app/utils/issue_categories.py).
    category_to_report_type = {
        'general': 'General question',
        'bug': 'Bug report',
        'feature': 'Feature request',
    }

    if not selected_class_id and request.method == 'GET':
        flash(
            "You don't have any classes yet. Please add a class from your dashboard before submitting a support ticket.",
            "info",
        )

    if request.method == 'POST':
        if selected_class_id and (not active_class_row or not teacher_seat or teacher_seat.class_id != selected_class_id):
            abort(403)
        if not selected_class_id:
            flash(
                "You cannot submit a support ticket until you have at least one class. "
                "Please add a class from your dashboard first.",
                "error",
            )
            return redirect(url_for('admin.help_support'))
        issue_category = request.form.get('issue_category', 'general').strip().lower()
        title = request.form.get('title', '').strip()
        description = request.form.get('description', '').strip()
        expected_behavior = request.form.get('expected_behavior', '').strip()
        page_url = request.form.get('page_url', '').strip()
        if not selected_class_id:
            flash("Please select one of your classes before submitting a support ticket.", "error")
            return redirect(url_for('admin.help_support'))

        # Submission topic never changes scope. Form data cannot select or remove it.
        ticket_class_public_id = active_class_row.class_public_id

        if issue_category not in category_to_report_type:
            flash("Please select a valid support ticket category.", "error")
            my_reports = _support_report_views(
                Issue.query.filter(
                    Issue.actor_public_id == actor_public_id,
                    Issue.class_public_id == active_class_row.class_public_id,
                    Issue.issue_type == 'general',
                ).order_by(Issue.submitted_at.desc()).limit(20).all()
            )

            return render_template(
                'admin_support_tickets.html',
                current_page='help',
                page_title='Help & Support',
                selected_class_id=selected_class_id,
                class_scope_options=class_scope_options,
                actor_public_id=actor_public_id,
                my_reports=my_reports,
                help_content=HELP_ARTICLES['teacher'],
                form_issue_category=issue_category,
                form_title=title,
                form_description=description,
                form_expected_behavior=expected_behavior,
                form_page_url=page_url,
            )

        if not title or not description or not issue_category:
            flash("Please provide a category, title, and description for your support ticket.", "error")
            my_reports = _support_report_views(
                Issue.query.filter(
                    Issue.actor_public_id == actor_public_id,
                    Issue.class_public_id == active_class_row.class_public_id,
                    Issue.issue_type == 'general',
                ).order_by(Issue.submitted_at.desc()).limit(20).all()
            )

            return render_template(
                'admin_support_tickets.html',
                current_page='help',
                page_title='Help & Support',
                selected_class_id=selected_class_id,
                class_scope_options=class_scope_options,
                actor_public_id=actor_public_id,
                my_reports=my_reports,
                help_content=HELP_ARTICLES['teacher'],
                form_issue_category=issue_category,
                form_title=title,
                form_description=description,
                form_expected_behavior=expected_behavior,
                form_page_url=page_url,
            )
        anonymous_code = actor_public_id
        # Submitted text is intentional; do not prepend private class metadata.
        scoped_description = description

        # Derive the key from the submitted payload, as every other mutation in
        # this module does. A random key would make each POST a distinct command,
        # so a double submit or a browser retry would open two identical tickets.
        payload_hash = hashlib.sha256(
            json.dumps(
                {
                    "scope": ticket_class_public_id,
                    "category": issue_category,
                    "title": title,
                    "description": description,
                    "expected_behavior": expected_behavior,
                    "page_url": page_url,
                    "share_class_name": request.form.get("share_class_name") == "on",
                },
                sort_keys=True,
                default=str,
            ).encode("utf-8")
        ).hexdigest()[:16]

        category = IssueCategory.query.filter_by(
            name=category_to_report_type[issue_category],
            is_active=True,
        ).first()
        if category is None:
            # Filing under some other category would misroute the ticket, and
            # there may be no category at all. Refuse; keep the teacher's text.
            current_app.logger.error(
                "Support ticket category missing: %s", category_to_report_type[issue_category]
            )
            flash(
                "Support tickets can't be submitted right now. Your ticket was not sent; "
                "please try again later.",
                "error",
            )
            my_reports = _support_report_views(
                Issue.query.filter(
                    Issue.actor_public_id == actor_public_id,
                    Issue.class_public_id == active_class_row.class_public_id,
                    Issue.issue_type == 'general',
                ).order_by(Issue.submitted_at.desc()).limit(20).all()
            )
            return render_template(
                'admin_support_tickets.html',
                current_page='help',
                page_title='Help & Support',
                selected_class_id=selected_class_id,
                class_scope_options=class_scope_options,
                actor_public_id=actor_public_id,
                my_reports=my_reports,
                help_content=HELP_ARTICLES['teacher'],
                form_issue_category=issue_category,
                form_title=title,
                form_description=description,
                form_expected_behavior=expected_behavior,
                form_page_url=page_url,
            )

        try:
            with FEATContext(
                "FEAT-SUP-001",
                idempotency_key=f"admin_help_support:{user_id}:{payload_hash}",
            ):
                create_support_ticket(
                    actor_public_id=anonymous_code,
                    class_public_id=ticket_class_public_id,
                    category_id=category.id,
                    title=title,
                    scoped_description=scoped_description,
                    share_class_name=(request.form.get("share_class_name") == "on"),
                    expected_behavior=expected_behavior,
                    page_url=page_url,
                )

            flash("Your support ticket has been submitted directly to system administration.", "success")
            return redirect(url_for('admin.help_support'))
        except SQLAlchemyError:
            db.session.rollback()
            current_app.logger.error("Error submitting report")
            flash("An error occurred while submitting your ticket. Please try again.", "error")
            return redirect(url_for('admin.help_support'))

    from app.feats.support_lifecycle import requester_issues

    history_page = requester_issues(canonical_context, "teacher").order_by(
        Issue.submitted_at.desc(), Issue.id.desc(),
    ).paginate(page=request.args.get("page", 1, type=int), per_page=20)
    my_reports = _support_report_views(history_page.items)

    return render_template('admin_support_tickets.html',
                         current_page='help',
                         page_title='Help & Support',
                         selected_class_id=selected_class_id,
                         class_scope_options=class_scope_options,
                         actor_public_id=actor_public_id,
                         my_reports=my_reports,
                         history_page=history_page,
                         help_content=HELP_ARTICLES['teacher'])


# -------------------- FEATURE SETTINGS --------------------

@admin_bp.route('/feature-settings', methods=['GET', 'POST'])
@admin_required
def feature_settings():
    """
    Manage feature toggles for all periods/blocks.

    GET: Display feature settings page with toggles for each period
    POST: Update feature settings
    """
    class_id = g.canonical_context.class_id
    if not class_id:
        flash("Please select a class first.", "warning")
        return redirect(url_for("admin.select_class_context"))

    view = build_feature_settings_page_view(class_id)
    if not view:
        abort(404)

    return render_template(
        'admin_feature_settings.html',
        current_page='feature_settings',
        view=view,
    )


@admin_bp.route('/feature-settings/update', methods=['POST'])
@admin_required
def update_class_feature_setting():
    """Toggle a single feature for the current class via FEAT-CLASS-004."""
    from app.feats.class_configuration import execute_enable_feature, execute_disable_feature
    from app.services.class_configuration_query_service import get_current_economic_engine

    class_id = g.canonical_context.class_id
    if not class_id:
        return jsonify({'status': 'error', 'message': 'No class selected.'}), 400

    try:
        data = request.get_json()
        feature = data.get('feature', '').strip()
        enabled = bool(data.get('enabled', False))

        valid_features = {'payroll', 'insurance', 'banking', 'rent', 'hall_pass', 'store'}
        if feature not in valid_features:
            return jsonify({'status': 'error', 'message': f'Unknown feature: {feature}'}), 400

        # Defense-in-depth: essential features (payroll, banking) are core to the
        # app and cannot be disabled. The UI freezes their toggles ON; reject any
        # disable request that bypasses the UI.
        from app.services.class_configuration_view_models import ESSENTIAL_FEATURES
        if not enabled and feature in ESSENTIAL_FEATURES:
            return jsonify({
                'status': 'error',
                'message': f'{feature} is a core feature and cannot be disabled.',
            }), 400

        ctx = g.canonical_context

        if enabled:
            # The version in force now; a version dated for later is not what a
            # feature enabled today runs on (DOM-CLASS-003 §VII).
            engine = get_current_economic_engine(class_id)
            if not engine:
                return jsonify({'status': 'error', 'message': 'No economic engine found for class.'}), 400
            # Capture the version id as a plain value up front so it survives the
            # session expiry when the inner FEAT opens its transaction boundary.
            economic_version_id = engine.economic_version_id

            idempotency_key = f"feat:class-004:enable:{class_id}:{feature}"
            # execute_enable_feature owns its own @requires_feat_context boundary;
            # FEATContext.__enter__ discards the incidental before_request read
            # autobegin so its commit persists (no manual rollback needed here).
            result = execute_enable_feature(
                canonical_context=ctx,
                class_id=class_id,
                feature=feature,
                economic_version_id=economic_version_id,
                idempotency_key=idempotency_key,
            )
        else:
            idempotency_key = f"feat:class-004:disable:{class_id}:{feature}"
            result = execute_disable_feature(
                canonical_context=ctx,
                class_id=class_id,
                feature=feature,
                idempotency_key=idempotency_key,
            )

        if not result.success:
            current_app.logger.error(f"FEAT-CLASS-004 {('enable' if enabled else 'disable')} failed: {result.error_code} — {result.error_message}")
            return jsonify({
                'status': 'error',
                'message': result.error_message or 'Feature toggle failed.',
            }), 400

        current_app.logger.info(f"FEAT-CLASS-004 {('enable' if enabled else 'disable')} succeeded and committed for {feature}")

        return jsonify({
            'status': 'success',
            'message': f'{feature} {"enabled" if enabled else "disabled"}.',
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error updating feature setting: {e}", exc_info=True)
        return jsonify({'status': 'error', 'message': 'An internal error occurred.'}), 500


# NOTE: The legacy `/feature-settings/period/<period>` and `/feature-settings/copy`
# endpoints were removed. Feature toggles are class-local and flow through
# `/feature-settings/update` (update_class_feature_setting), which operates on the
# single active canonical class via FEAT-CLASS-004. block/section could never
# identify a class, and copying settings across a teacher's classes is exactly the
# teacher-wide behavior that is prohibited outside the hall-pass verifier capability.


# -------------------- ANNOUNCEMENTS --------------------

@admin_bp.route('/announcements')
@admin_required
def announcements():
    """
    """
    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before managing announcements.", "warning")
        return redirect(url_for('admin.dashboard'))

    selected_class_id = class_context["class_id"]

    # Get announcements for this teacher scoped to the active class context only.
    from app.models import Announcement
    # The class is teacher-owned (verified above); announcements are class-scoped.
    announcements_list = Announcement.query.filter_by(
        class_id=selected_class_id,
    ).order_by(Announcement.created_at.desc()).all()
    for announcement in announcements_list:
        # The last class day it shows (it is stored as that day's exclusive end).
        announcement.expires_on = _local_date_of_end_of_day(
            announcement.expires_at, class_id=selected_class_id
        )

    from app.services.support.builders import build_announcement_rows
    return render_template(
        'admin_announcements.html',
        announcements=build_announcement_rows(g.canonical_context, announcements_list),
        active_class_label=class_context['display_name'],
    )


@admin_bp.route('/announcements/create', methods=['GET', 'POST'])
@admin_required
def announcement_create():
    """Create a new announcement for the currently selected class context."""
    from app.forms import AnnouncementForm
    from app.models import Announcement

    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before creating announcements.", "warning")
        return redirect(url_for('admin.dashboard'))

    selected_class_id = class_context["class_id"]

    form = AnnouncementForm()
    form.class_id.data = selected_class_id
    if request.method == 'GET':
        form.class_id.data = selected_class_id

    if form.validate_on_submit():
        try:
            with FEATContext(
                "FEAT-SUP-002",
                idempotency_key=f"announcement:create:{selected_class_id}:{generate_correlation_id()}",
            ):
                create_class_announcement(
                    created_by_seat_id=resolve_teacher_seat_for_class(selected_class_id).id,
                    class_id=selected_class_id,
                    title=form.title.data,
                    message=form.message.data,
                    priority=form.priority.data,
                    is_active=form.is_active.data,
                    # The picked date is the last class day it shows; it
                    # expires at that day's end, not at midnight UTC.
                    expires_at=canonical_temporal_resolver(
                        CLASS_LEVEL_EVALUATION, canonical_execution_context=_cle_context(selected_class_id),
                        primitive="evaluation_day_boundaries", evaluation_date=form.expires_at.data,
                    ).boundary_end_utc if form.expires_at.data else None,
                )
            flash(f'Announcement "{form.title.data}" created successfully!', 'success')

            return redirect(url_for('admin.announcements'))

        except Exception as e:
            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error creating announcement: {type(e).__name__}")
            flash('An error occurred while creating the announcement.', 'danger')

    return render_template(
        'admin_announcement_form.html',
        form=form,
        action='Create',
        active_class_label=class_context['display_name'],
    )


@admin_bp.route('/announcements/edit/<int:announcement_id>', methods=['GET', 'POST'])
@admin_required
def announcement_edit(announcement_id):
    """Edit an existing announcement."""
    from app.forms import AnnouncementForm
    from app.models import Announcement

    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before editing announcements.", "warning")
        return redirect(url_for('admin.dashboard'))

    # Get announcement and verify ownership in active class context.
    announcement = Announcement.query.filter_by(
        id=announcement_id,
        class_id=class_context["class_id"],
    ).first()

    if not announcement:
        flash('Announcement not found or access denied.', 'danger')
        return redirect(url_for('admin.announcements'))

    # Get the class info for this announcement
    form = AnnouncementForm(obj=announcement)
    form.class_id.data = class_context["class_id"]
    if request.method == 'GET':
        # Show back the class day the teacher chose, not the UTC date of the
        # stored end-of-day instant.
        form.expires_at.data = _local_date_of_end_of_day(
            announcement.expires_at, class_id=class_context["class_id"]
        )

    if form.validate_on_submit():
        try:
            with FEATContext(
                "FEAT-SUP-002",
                idempotency_key=f"announcement:edit:{announcement.id}:{generate_correlation_id()}",
            ):
                update_class_announcement(
                    announcement,
                    acting_seat_id=resolve_teacher_seat_for_class(class_context["class_id"]).id,
                    title=form.title.data,
                    message=form.message.data,
                    priority=form.priority.data,
                    is_active=form.is_active.data,
                    expires_at=canonical_temporal_resolver(
                        CLASS_LEVEL_EVALUATION, canonical_execution_context=_cle_context(class_context["class_id"]),
                        primitive="evaluation_day_boundaries", evaluation_date=form.expires_at.data,
                    ).boundary_end_utc if form.expires_at.data else None,
                )

            flash(f'Announcement "{announcement.title}" updated successfully!', 'success')
            return redirect(url_for('admin.announcements'))

        except Exception as e:
            db.session.rollback()
            # Class only: a DB error's DETAIL echoes the row's free text (INV-ARC-005 §V).
            current_app.logger.error(f"Error updating announcement: {type(e).__name__}")
            flash('An error occurred while updating the announcement.', 'danger')

    # Build view model for class context display in edit mode. Label the active
    # class by its display name, not the join code (an ingress alias).
    class_label = class_context.get("display_name") or "Unknown"
    teacher_block_view = {
        'class_label': class_label,
    }

    # Build announcement view model for preview section.
    announcement_view = {
        'title': announcement.title,
        'message': announcement.message,
        'priority_level': announcement.get_priority_level(),
        'priority_icon': announcement.get_priority_icon(),
    }

    return render_template(
        'admin_announcement_form.html',
        form=form,
        announcement=announcement_view,
        teacher_block=teacher_block_view,
        action='Edit'
    )


@admin_bp.route('/announcements/delete/<int:announcement_id>', methods=['POST'])
@admin_required
def announcement_delete(announcement_id):
    """Delete an announcement."""
    from app.models import Announcement

    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        flash("Select a class from the sidebar before deleting announcements.", "warning")
        return redirect(url_for('admin.dashboard'))

    # Get announcement and verify ownership in active class context.
    announcement = Announcement.query.filter_by(
        id=announcement_id,
        class_id=class_context["class_id"],
    ).first()

    if not announcement:
        flash('Announcement not found or access denied.', 'danger')
        return redirect(url_for('admin.announcements'))

    try:
        title = announcement.title
        with FEATContext(
            "FEAT-SUP-002",
            idempotency_key=f"announcement:delete:{announcement.id}:{generate_correlation_id()}",
        ):
            delete_class_announcement(
                announcement,
                acting_seat_id=resolve_teacher_seat_for_class(class_context["class_id"]).id,
            )

        flash(f'Announcement "{title}" deleted successfully!', 'success')

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error deleting announcement: {e}")
        flash('An error occurred while deleting the announcement.', 'danger')

    return redirect(url_for('admin.announcements'))


@admin_bp.route('/announcements/toggle/<int:announcement_id>', methods=['POST'])
@admin_required
def announcement_toggle(announcement_id):
    """Toggle announcement active status."""
    from app.models import Announcement

    class_context = _resolve_admin_class_context(g.canonical_context)
    if not class_context:
        return jsonify({'status': 'error', 'message': 'Select a class from the sidebar first.'}), 400

    # Get announcement and verify ownership in active class context.
    announcement = Announcement.query.filter_by(
        id=announcement_id,
        class_id=class_context["class_id"],
    ).first()

    if not announcement:
        return jsonify({'status': 'error', 'message': 'Announcement not found'}), 404

    try:
        with FEATContext(
            "FEAT-SUP-002",
            idempotency_key=f"announcement:toggle:{announcement.id}:{generate_correlation_id()}",
        ):
            update_class_announcement(
                announcement,
                acting_seat_id=resolve_teacher_seat_for_class(class_context["class_id"]).id,
                title=announcement.title,
                message=announcement.message,
                priority=announcement.priority,
                is_active=not announcement.is_active,
                expires_at=announcement.expires_at,
            )

        return jsonify({
            'status': 'success',
            'is_active': announcement.is_active,
            'message': f'Announcement {"activated" if announcement.is_active else "deactivated"}'
        })

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error toggling announcement: {e}")
        return jsonify({'status': 'error', 'message': 'An error occurred while toggling the announcement. Please try again.'}), 500


# -------------------- TEACHER ONBOARDING --------------------

@admin_bp.route('/onboarding/status', methods=['GET'])
@admin_required
def onboarding_status():
    """Get onboarding task completion status for the Getting Started widget.

    All status is derived live from existing feature configuration — no
    separate onboarding table.
    """
    user_id = g.canonical_context.user_id
    try:
        # V2 single-context invariant: onboarding completion reflects the ACTIVE
        # canonical class only. "Have you configured payroll/store/rent yet?" is a
        # per-class question — a teacher who owns several classes onboards each one
        # independently. Passkey enrollment is the sole account-level item.
        active_class_id = (getattr(g.canonical_context, "class_id", None) or "").strip() or None

        if not active_class_id:
            roster_done = payroll_done = store_done = banking_done = rent_done = hall_pass_done = insurance_done = False
        else:
            # The first required task is "Create a class". onboarding_status only
            # resolves an active_class_id when the teacher actually owns/occupies
            # a class, so reaching this branch IS the "class created" signal.
            # (This task was historically "Upload Roster" and checked for claimed
            # student seats; the label now reflects class creation, so the check
            # must too — otherwise a freshly created class with no claimed
            # students reads as incomplete even though the class exists.)
            roster_done = True
            payroll_done = class_has_payroll_settings(active_class_id)
            store_done = StoreProduct.query.filter(
                StoreProduct.class_id == active_class_id
            ).count() > 0
            banking_done = get_current_economic_engine(active_class_id) is not None
            rent_done = RentSettings.query.with_entities(RentSettings.id).filter(
                RentSettings.class_id == active_class_id
            ).first() is not None
            hall_pass_done = HallPassSettings.query.filter(
                HallPassSettings.class_id == active_class_id
            ).first() is not None
            insurance_done = InsurancePolicy.query.filter(
                InsurancePolicy.class_id == active_class_id
            ).first() is not None

        completion = {
            'roster': roster_done,
            'payroll': payroll_done,
            'store': store_done,
            'banking': banking_done,
            'rent': rent_done,
            'insurance': insurance_done,
            'hall_pass': hall_pass_done,
            'personalization': has_personalized_class(user_id),
            'passkey': admin_has_passkeys(user_id),
        }

        return jsonify({
            'status': 'success',
            'dismissed': all(completion.values()),
            'completion': completion,
            # Class context is ONE server-side value per teacher (INV-ARC-010
            # makes the nav switcher its sole legal mutator), so a second tab
            # switching class silently changes this tab's context while this tab
            # goes on displaying the old class. No data crosses the boundary --
            # writes are scoped and skip out-of-scope seats -- but the teacher is
            # told "applied to 0 student(s)" with no cause named, and reasonably
            # concludes the feature is broken. Every admin page already polls this
            # endpoint, so returning the active class lets a stale page notice.
            'active_class_id': active_class_id,
        })

    except Exception as e:
        current_app.logger.error(f"Error checking onboarding status: {e}")
        return jsonify({'status': 'error', 'message': 'Failed to retrieve onboarding status'}), 500


@admin_bp.route('/onboarding', methods=['GET'])
@admin_required
def onboarding():
    """Redirect to the standalone create-class form."""
    return redirect(url_for('admin.create_new_class'))


@admin_bp.route('/create-class', methods=['GET', 'POST'])
@admin_required
def create_new_class():
    """Create a new class for an authenticated teacher."""
    if request.method == 'GET':
        return render_template(
            'admin_create_class.html',
            timezone_choices=pytz.common_timezones,
        )

    ctx = g.canonical_context
    user_id = ctx.user_id

    class_display_name = request.form.get('class_display_name', '').strip()
    section = request.form.get('section', '').strip() or None
    # "Your display name" is one label over two boxes (first + last).
    teacher_first_name = request.form.get('first_name', '').strip()
    teacher_last_name = request.form.get('last_name', '').strip()

    if not class_display_name or not teacher_first_name or not teacher_last_name:
        flash("Class name and your display name are required.", "error")
        return render_template(
            'admin_create_class.html',
            timezone_choices=pytz.common_timezones,
        )

    from app.utils.join_code import generate_join_code
    from app.services.classroom_setup import create_class, canonicalize_class_timezone

    # Timezone is a required creation step (born-confirmed invariant). Validate
    # and canonicalize before creating anything; fail closed on a bad value.
    try:
        class_timezone = canonicalize_class_timezone(request.form.get('class_timezone'))
    except ValueError:
        flash("Please choose a valid time zone for your class.", "error")
        return render_template(
            'admin_create_class.html',
            timezone_choices=pytz.common_timezones,
        )

    join_code = generate_join_code()
    payload_hash = hashlib.sha256(
        f"{user_id}:{class_display_name}:{section}:{join_code}".encode("utf-8")
    ).hexdigest()[:16]
    idempotency_key = f"feat:class:create-class:{user_id}:{payload_hash}"

    db.session.rollback()
    try:
        with FEATContext("FEAT-CLASS-001", idempotency_key=idempotency_key):
            economy = create_class(
                user_id,
                join_code=join_code,
                display_name=class_display_name,
                section=section,
                class_timezone=class_timezone,
                teacher_first_name=teacher_first_name,
                teacher_last_name=teacher_last_name,
                principal=getattr(g, "principal_context", None),
            )
    except PermissionError:
        flash("Your authorization changed. Sign in again.", "error")
        return redirect(url_for("admin.login"))

    # The teacher is already signed in (admin_required); re-establishing the
    # session here would restart the fixed sign-in window (DOM-IDEN-003).
    # create_class moved last_active_class_id/seat_id to the new class, so the
    # canonical context now resolves to it. The layout's teacher name, however,
    # comes from the session display-name cache (set at login/settings), which
    # still holds the previous class's identity. Refresh it to the identity just
    # created for this class so the dashboard shows the correct display name
    # immediately — mirrors the settings-save path.
    set_admin_display_name_cache(
        user_id=user_id,
        display_name=f"{teacher_first_name} {teacher_last_name}".strip(),
    )
    flash(f"Class \"{class_display_name}\" created. You are now in the new class.", "success")
    return redirect(url_for('admin.dashboard'))


@admin_bp.route('/onboarding/skip-task', methods=['POST'])
@admin_required
def onboarding_skip_task():
    """No-op — onboarding tasks are derived from feature configuration."""
    return jsonify({'status': 'success'})





# ==================== ECONOMY BALANCE CHECKER API ====================

def _resolve_admin_payroll_settings_for_class_id(canonical_context, class_id: str | None):
    """
    Resolve the active payroll settings row for exactly one canonical class.

    V2 single-context invariant: a payroll resolution is always bound to one
    class_id. There is no teacher-wide fallback — with no class in scope there is
    no class whose payroll to resolve, so we return None.

    ``class_id`` arrives from a request body and is therefore an assertion, not
    authority; ``canonical_context`` is the authority. This function took both and
    read only the assertion, returning None whenever the client omitted it — which
    the economy validator always does, correctly, since the session already knows
    the class. The endpoint then reported payroll as unconfigured for a class that
    had payroll configured, and the rent page rendered "Recommendation unavailable
    — insufficient data" above a printout of every operand it needed.

    Falling back to the context is the narrower behaviour, not the looser one: a
    supplied ``class_id`` is still honoured, and the fallback resolves a class the
    session has already proven authority over rather than one the client named.
    """
    scoped_class_id = (class_id or "").strip() or (
        getattr(canonical_context, "class_id", None) or ""
    ).strip()
    if not scoped_class_id:
        return None
    return current_payroll_setting(scoped_class_id)


@admin_bp.route('/api/economy/analyze', methods=['POST'])
@admin_required
def api_economy_analyze():
    """
    Perform comprehensive economy balance analysis.

    Returns complete economy analysis including CWI, warnings, recommendations.
    """
    try:
        user_id = g.canonical_context.user_id
        data = request.get_json() or {}
        # Per DOM-CORE-001 canonical context resolution: scope MUST come
        # from the server-resolved canonical_context, not client input.
        # Only honor an explicit class_id from the payload if it matches
        # the canonical context (defensive; the client should not send
        # class_id at all).
        canonical_class_id = getattr(g.canonical_context, 'class_id', None)
        payload_class_id = (data.get('class_id') or '').strip() or None
        if payload_class_id and canonical_class_id and payload_class_id != canonical_class_id:
            return jsonify({
                'status': 'error',
                'message': 'Class scope mismatch. Switch class from the navigation to continue.',
            }), 403
        class_id = canonical_class_id or payload_class_id
        if not class_id:
            return jsonify({'status': 'error', 'message': 'No active class scope for economy analysis.'}), 400

        try:
            payroll_settings = _resolve_admin_payroll_settings_for_class_id(g.canonical_context, class_id)
        except NotFound:
            from app.feats.base import get_correlation_id
            operational_event_service.record(
                event_type="INVALID_CLASS_SCOPE",
                severity="warning",
                domain="economy",
                route=loggable_route(),
                class_id=None,
                correlation_id=get_correlation_id(),
                details={
                    "reason": "missing_or_unresolvable_class_scope",
                    "endpoint": "economy_analyze",
                    "provided_class_id_present": bool((data or {}).get("class_id")),
                    "provided_join_code": (data or {}).get("join_code"),
                    "resolution_path": "denied",
                },
            )
            return jsonify({
                'status': 'error',
                'message': 'Please configure payroll settings first to calculate CWI.'
            }), 400

        if not payroll_settings:
            return jsonify({
                'status': 'error',
                'message': 'Please configure payroll settings first to calculate CWI.'
            }), 400
        checker = EconomyBalanceChecker(user_id, class_id=getattr(payroll_settings, "class_id", None))

        # V2 single-context invariant: economy analysis runs against exactly one
        # class (class_id is guaranteed non-empty by the guard above). Every
        # feature read below is bound to that single class_id.
        rent_settings = get_rent_settings(class_id)

        insurance_policies_query = []
        fines_query = []

        insurance_policies = insurance_policies_query
        fines = fines_query
        store_items = store_service.list_products(class_id, states=(store_service.IN_USE,))

        # Perform analysis
        # Use expected_weekly_hours from payroll_settings unless explicitly overridden in request
        from app.models import _quantize_currency
        expected_weekly_hours_override = data.get('expected_weekly_hours')

        if expected_weekly_hours_override is not None:
            expected_weekly_hours = _quantize_currency(expected_weekly_hours_override)
        else:
            expected_weekly_hours = None  # Will read from payroll_settings

        payload, _snapshot = _get_frozen_economy_analysis_payload(
            g.canonical_context,
            checker,
            payroll_settings,
            rent_settings=rent_settings,
            insurance_policies=insurance_policies,
            fines=fines,
            store_items=store_items,
            expected_weekly_hours=expected_weekly_hours,
            persist_snapshot=True,
        )
        return jsonify(payload)

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error analyzing economy: {e}")
        return jsonify({'status': 'error', 'message': 'An internal error occurred while analyzing the economy.'}), 500


@admin_bp.route('/api/economy/validate/<feature>', methods=['POST'])
@admin_required
def api_economy_validate(feature):
    """
    Validate a specific feature value against CWI.

    Features: 'rent', 'insurance', 'fine', 'store_item'

    Expected JSON payload:
    {
        "value": 100.0,
        "frequency": "weekly" (for insurance),
        "block": "A" (optional)
    }
    """
    try:
        from app.models import _quantize_currency
        user_id = g.canonical_context.user_id
        data = request.get_json()

        value = _quantize_currency(data.get('value', '0'))
        # INV-ARC-004 §V.1: owning a class is not enough; only the active one answers.
        # One refusal for every other value, so this is no class-existence oracle.
        if _admin_write_has_join_code_conflict(g.canonical_context):
            return jsonify({
                'status': 'error',
                'message': 'Class scope mismatch. Switch class from the navigation to continue.',
            }), 403
        feature = feature.lower()
        # NOTE (SPEC-ECON-003 migration): insurance validation is retired from this
        # generic endpoint. Insurance recommendations/consequences are owned by the
        # Economic Engine (resolve_insurance) and surfaced through the product-aware
        # insurance edit flow, not this legacy free-form AJAX validator.
        valid_features = ['rent', 'fine', 'store_item']
        if feature not in valid_features:
            return jsonify({
                'status': 'error',
                'message': f"Invalid feature type. Must be one of: {', '.join(valid_features)}"
            }), 400

        try:
            payroll_settings = _resolve_admin_payroll_settings_for_class_id(
                g.canonical_context,
                g.canonical_context.class_id,
            )
        except NotFound:
            from app.feats.base import get_correlation_id
            operational_event_service.record(
                event_type="INVALID_CLASS_SCOPE",
                severity="warning",
                domain="economy",
                route=loggable_route(),
                class_id=None,
                correlation_id=get_correlation_id(),
                details={
                    "reason": "missing_or_unresolvable_class_scope",
                    "endpoint": "economy_validate",
                    "provided_class_id_present": bool((data or {}).get("class_id")),
                    "provided_join_code": (data or {}).get("join_code"),
                    "resolution_path": "denied",
                    "feature": feature,
                },
            )
            return jsonify({
                'status': 'warning',
                'message': 'Configure payroll first to get recommendations.',
                'is_valid': True,
                'warnings': []
            })

        if not payroll_settings:
            return jsonify({
                'status': 'warning',
                'message': 'Configure payroll first to get recommendations.',
                'is_valid': True,
                'warnings': []
            })

        # Calculate CWI
        checker = EconomyBalanceChecker(user_id, class_id=getattr(payroll_settings, "class_id", None))
        # Use expected_weekly_hours from payroll_settings, not from request
        cwi_calc = checker.calculate_cwi(payroll_settings)
        if cwi_calc is None:
            # `calculate_cwi` returns None when expected weekly hours are
            # configured on neither the parameter nor the EconomicEngine, and its
            # docstring says callers must handle it. This one did not, so `.cwi`
            # raised and the generic handler below turned a configuration gap into
            # a 500 with no guidance. Unreachable until the payroll resolution
            # above was corrected, because this endpoint previously returned the
            # "configure payroll" warning before ever getting here.
            return jsonify({
                'status': 'warning',
                'message': (
                    'Set expected weekly hours on the Economic Engine to get '
                    'pricing recommendations.'
                ),
                'is_valid': True,
                'warnings': [],
            })
        cwi = cwi_calc.cwi
        expected_weekly_hours = cwi_calc.expected_weekly_minutes / 60.0

        warnings = []
        recommendations = {}
        ratio = None

        validation_kwargs = {
            'frequency': data.get('frequency', 'weekly'),
            'frequency_type': data.get('frequency_type', data.get('frequency', 'monthly')),
            'custom_frequency_value': data.get('custom_frequency_value'),
            'custom_frequency_unit': data.get('custom_frequency_unit'),
            # Store: the role the teacher selected on the form, which selects
            # the reference band the price is reported against.
            'economic_role': data.get('economic_role'),
            # Insurance-specific parameters for coverage and period cap validation
            'max_claim_amount': data.get('max_claim_amount'),
            'max_payout_per_period': data.get('max_payout_per_period'),
            'claim_type': data.get('claim_type'),
        }

        warnings, recommendations, ratio = checker.validate_feature_value(
            feature,
            value,
            cwi,
            **validation_kwargs,
        )

        # Determine status based on warnings
        if warnings:
            # Check if there are critical warnings
            critical_warnings = [w for w in warnings if w.get('level') == 'critical']
            status = 'error' if critical_warnings else 'warning'
        else:
            status = 'success'

        return jsonify({
            'status': status,
            'is_valid': len([w for w in warnings if w.get('level') == 'critical']) == 0,
            'warnings': warnings,
            'recommendations': recommendations,
            # The cadence wording the band is quoted in, so the page prints the
            # server's phrasing of the server's band rather than its own.
            'period_label': frequency_label(
                validation_kwargs['frequency_type'],
                custom_frequency_value=validation_kwargs['custom_frequency_value'],
                custom_frequency_unit=validation_kwargs['custom_frequency_unit'],
            ) if feature == 'rent' else None,
            'cwi': cwi,
            'ratio': ratio if feature != 'insurance' else None,
            'cwi_breakdown': {
                'pay_rate_per_hour': float(cwi_calc.pay_rate_per_minute) * 60,
                'pay_rate_per_minute': float(cwi_calc.pay_rate_per_minute),
                'expected_weekly_hours': float(expected_weekly_hours),
                'expected_weekly_minutes': float(cwi_calc.expected_weekly_minutes),
            }
        })

    except Exception as e:
        current_app.logger.error(f"Error validating {feature}: {e}")
        return jsonify({'status': 'error', 'message': 'Failed to validate feature due to an internal error.'}), 500


# ==================== PASSKEY AUTHENTICATION ====================

@admin_bp.route('/passkey/register/start', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def passkey_register_start():
    """FEAT-IDEN-102: authorize with a fresh TOTP code, issue registration options."""
    user = get_current_user(getattr(g, "principal_context", None))
    if not user or getattr(user.user_role, "value", user.user_role) != "teacher":
        abort(404)
    return passkey_management.register_start(
        user_id=user.id,
        alias=session.get("admin_auth_username") or "Teacher",
        display_name=session.get("admin_auth_username") or "Teacher",
    )


@admin_bp.route('/passkey/register/finish', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def passkey_register_finish():
    """FEAT-IDEN-102: verify the registration and complete the enrollment."""
    return passkey_management.register_finish(
        user_id=g.canonical_context.user_id, login_endpoint="admin.login",
    )


@admin_bp.route('/passkey/auth/start', methods=['POST'])
@limiter.limit("20 per minute")
def passkey_auth_start():
    return passkey_management.start_sign_in(role="teacher")


@admin_bp.route('/passkey/auth/finish', methods=['POST'])
@limiter.limit("20 per minute")
def passkey_auth_finish():
    def establish_session(user, username):
        from app.services.teacher_lifecycle import record_teacher_sign_in

        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        user = record_teacher_sign_in(user.id)
        session.clear()
        establish_teacher_session(user)
        session["login_time"] = now.isoformat()
        session["last_activity"] = now.isoformat()
        session["admin_auth_username"] = username
        set_admin_display_name_cache(user_id=user.id, display_name=user.get_display_username())
        session.permanent = True
        return jsonify({"success": True, "redirect": url_for("admin.dashboard")}), 200

    return passkey_management.finish_sign_in(role="teacher", establish_session=establish_session)


@admin_bp.route('/passkey/<int:passkey_id>/delete', methods=['DELETE'])
@admin_required
@limiter.limit("10 per minute")
def passkey_delete(passkey_id):
    """FEAT-IDEN-107: revoke one passkey after fresh TOTP."""
    return passkey_management.revoke(
        user_id=g.canonical_context.user_id, passkey_id=passkey_id, login_endpoint="admin.login",
    )


@admin_bp.route('/passkey/cancel', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def passkey_cancel():
    """FEAT-IDEN-102: cancel an unfinished passkey enrollment."""
    return passkey_management.cancel(user_id=g.canonical_context.user_id)


def _totp_replacement_alias(user):
    """The name the principal's passkeys were registered under, also used as the authenticator account label."""
    return session.get("admin_auth_username") or f"user_{user.id}"


def _teacher_for_totp_replacement(user_id):
    user = db.session.get(User, user_id)
    if not user or getattr(user.user_role, "value", user.user_role) != "teacher":
        abort(404)
    return user


@admin_bp.route('/totp/replace/challenge', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def totp_replace_challenge():
    """FEAT-IDEN-106: issue the challenge a fresh passkey assertion must answer."""
    user = _teacher_for_totp_replacement(g.canonical_context.user_id)
    return totp_replacement.challenge(user_id=user.id)


@admin_bp.route('/totp/replace/start', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def totp_replace_start():
    """FEAT-IDEN-106: verify the passkey assertion and stage the replacement authenticator."""
    user = _teacher_for_totp_replacement(g.canonical_context.user_id)
    return totp_replacement.start(user_id=user.id, account_name=_totp_replacement_alias(user))


@admin_bp.route('/totp/replace/confirm', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def totp_replace_confirm():
    """FEAT-IDEN-106: activate the replacement authenticator with its first code."""
    return totp_replacement.confirm(user_id=g.canonical_context.user_id, login_endpoint="admin.login")


@admin_bp.route('/totp/replace/cancel', methods=['POST'])
@admin_required
@limiter.limit("10 per minute")
def totp_replace_cancel():
    """FEAT-IDEN-106: cancel an unfinished replacement."""
    return totp_replacement.cancel(user_id=g.canonical_context.user_id)


@admin_bp.route('/passkey/settings')
@admin_required
def passkey_settings():
    """Passkey management page."""
    user_id = g.canonical_context.user_id
    admin = db.get_or_404(User, user_id)
    from app.services.identity.builders import build_passkey_credential_views
    credentials = build_passkey_credential_views(g.canonical_context, list_admin_credentials(user_id))
    operation_state, operation_binding = credential_lifecycle.open_passkey_operation_presentation(user_id)

    # One read: the in-progress flag and the Cancel binding come from the same operation.
    totp_replacement_binding = credential_lifecycle.open_totp_replacement_binding(user_id)
    return render_template('admin_passkey_settings.html',
                         admin=admin,
                         active_tab=security_active_tab(),
                         compliance=getattr(credential_noncompliance(user_id), 'value', None),
                         credentials=credentials,
                         operation_state=operation_state,
                         operation_binding=operation_binding,
                         totp_replacement_binding=totp_replacement_binding,
                         totp_replacement_in_progress=totp_replacement_binding is not None,
                         passkey_urls=_passkey_urls(),
                         totp_urls=_totp_urls())


def _totp_urls():
    return {
        "challenge": url_for("admin.totp_replace_challenge"),
        "start": url_for("admin.totp_replace_start"),
        "confirm": url_for("admin.totp_replace_confirm"),
        "cancel": url_for("admin.totp_replace_cancel"),
    }


def _passkey_urls():
    return {
        "start": url_for("admin.passkey_register_start"),
        "finish": url_for("admin.passkey_register_finish"),
        "cancel": url_for("admin.passkey_cancel"),
        "delete": url_for("admin.passkey_delete", passkey_id=0),
    }


    # ==================== ISSUE RESOLUTION SYSTEM ====================


def _resolve_issue_identity(actor_public_id, class_public_id, context):
    """Resolve student display name and class label from public IDs.

    Returns (student_display_name, class_label).  Falls back to truncated
    public IDs when canonical records are missing.
    """
    from app.models import Seat

    student_display_name = actor_public_id[:8] if actor_public_id else 'Unknown'
    class_label = None

    # Scope the seat lookup to the teacher's active class. Unscoped, this
    # resolved a display *name* for any seat carrying the public_id, in any
    # class — a cross-tenant PII read reachable from a teacher's own issue
    # queue. With no canonical class scope the name simply stays as the
    # truncated public_id, which is the safe degradation this function already
    # documents.
    canonical_class_id = getattr(context, "class_id", None)
    if actor_public_id and canonical_class_id:
        seat = Seat.query.filter(
            Seat.public_id == actor_public_id,
            Seat.class_id == canonical_class_id,
        ).first()
        if seat and seat.identity_profile:
            student_display_name = seat.identity_profile.full_name

    if class_public_id:
        from app.services.class_configuration_query_service import get_class_by_public_id as _get_cpid
        ce = _get_cpid(class_public_id)
        if ce:
            class_label = ce.display_name or ce.join_code

    return student_display_name, class_label


def _resolve_issue_id_from_ref(issue_ref: str) -> int | None:
    if issue_ref.isdigit():
        return int(issue_ref)
    return resolve_opaque_ref('issue', issue_ref)

@admin_bp.route('/issues')
@admin_required
def issues_queue():
    """Show student issues in the active teacher-owned class."""
    from app.services.support.teacher_queue import FINAL_REVIEW, PENDING_REVIEW, teacher_student_issues

    canonical_context = g.canonical_context
    class_id = getattr(canonical_context, "class_id", None)
    issues_query = teacher_student_issues(canonical_context)

    pending_rows = issues_query.filter(Issue.status.in_(PENDING_REVIEW)).order_by(
        Issue.submitted_at.desc(),
    ).all()
    resolved_rows = issues_query.filter(Issue.status.in_(FINAL_REVIEW)).order_by(
        Issue.updated_at.desc(),
    ).limit(50).all()

    escalated_rows = issues_query.filter(
        Issue.status.in_([
            Issue.STATUS_ESCALATED_TO_DEV,
            'elevated',
            'developer_review',
        ])
    ).order_by(Issue.escalated_at.desc()).all()

    all_issues = pending_rows + resolved_rows + escalated_rows
    
    actor_ids = {i.actor_public_id for i in all_issues if i.actor_public_id}
    class_ids = {i.class_public_id for i in all_issues if i.class_public_id}
    
    from app.models import Seat

    actor_dict = {}
    # Bulk name resolution, scoped to the active class. `class_id` here has
    # already passed `_admin_owns_class` above, so it is the strongest scope
    # available on this path. Unscoped, this loaded every seat sharing a
    # public_id across all tenants and published their display names into the
    # queue view.
    if actor_ids and class_id:
        seats = Seat.query.filter(
            Seat.public_id.in_(actor_ids),
            Seat.class_id == class_id,
        ).all()
        for seat in seats:
            if seat.identity_profile:
                actor_dict[seat.public_id] = seat.identity_profile.full_name

    class_dict = {}
    if class_ids:
        from app.services.class_configuration_query_service import get_classes_by_public_ids
        classes = get_classes_by_public_ids(list(class_ids))
        for ce in classes:
            class_dict[ce.class_public_id] = ce.display_name or ce.join_code

    def _to_queue_view(issue):
        name = actor_dict.get(issue.actor_public_id, issue.actor_public_id[:8] if issue.actor_public_id else 'Unknown')
        label = class_dict.get(issue.class_public_id)
        return build_teacher_issue_view(canonical_context, issue, name, label)

    pending_issues = [_to_queue_view(i) for i in pending_rows]
    resolved_issues = [_to_queue_view(i) for i in resolved_rows]
    escalated_issues = [_to_queue_view(i) for i in escalated_rows]

    return render_template('admin_issues_queue.html',
                         current_page='issues',
                         page_title='Student Issues',
                         pending_issues=pending_issues,
                         resolved_issues=resolved_issues,
                         escalated_issues=escalated_issues,
                         issue_ref_for=lambda issue_id: make_opaque_ref('issue', issue_id))


@admin_bp.route('/issues/<issue_ref>')
@admin_required
def view_issue(issue_ref):
    """View detailed information about a specific issue."""
    from app.feats.support_lifecycle import transition_id_column
    from app.services.support.builders import build_proposal_history
    from app.models import Issue

    user_id = g.canonical_context.user_id
    canonical_context = getattr(g, "canonical_context", None)
    class_id = getattr(canonical_context, "class_id", None)

    issue_id = _resolve_issue_id_from_ref(issue_ref)
    if issue_id is None:
        abort(404)

    # Class scope is required, never optional: without it this matched any ticket.
    class_row = verify_teacher_owns_class(class_id, user_id) if class_id else None
    if not class_row:
        abort(404)
    issue, transition_id = Issue.query.filter_by(
        id=issue_id, class_public_id=class_row.class_public_id,
    ).filter(student_authored_clause()).add_columns(transition_id_column()).first_or_404()

    name, label = _resolve_issue_identity(issue.actor_public_id, issue.class_public_id, canonical_context)
    issue_view = build_teacher_issue_view(canonical_context, issue, name, label)
    issue_view['resolution_actions'] = [
        build_resolution_action_view(canonical_context, a) for a in issue.resolution_actions
    ]
    issue_view['status_history'] = [
        build_status_history_view(canonical_context, h) for h in issue.status_history
    ]
    # Template checks resolution_actions count via len()
    issue_view['_resolution_actions_count'] = len(issue_view['resolution_actions'])

    # Offer a reversal only where resolve_issue would accept it: the
    # related transaction must be the submitter's, in this class, and an
    # eligible pre-use Store purchase.
    purchase_resolution = None
    if issue.related_transaction_id and class_id:
        from app.models import Transaction
        from app.services.ledger_correction_service import resolve_purchase_resolution_eligibility

        related = db.session.get(Transaction, issue.related_transaction_id)
        submitter_seat = Seat.query.filter_by(
            public_id=issue.actor_public_id, class_id=class_id
        ).first()
        if related and related.class_id == class_id and submitter_seat and related.seat_id == submitter_seat.id:
            purchase_resolution = resolve_purchase_resolution_eligibility(related)

    return render_template('admin_view_issue.html',
                         current_page='issues',
                         page_title=f'Issue #{issue.id}',
                         issue=issue_view,
                         transition_id=transition_id,
                         current_proposal=issue.developer_requester_resolution,
                         proposal_history=build_proposal_history(issue),
                         purchase_resolution=purchase_resolution,
                         issue_ref=make_opaque_ref('issue', issue.id))


@admin_bp.route('/issues/<issue_ref>/resolve', methods=['POST'])
@admin_required
@requires_feat_context("FEAT-SUP-001", key_per_call=True)
def resolve_issue(issue_ref):
    """
    Resolve an issue at the teacher/admin level.
    Can apply various resolution actions depending on issue type.
    """
    from app.models import Issue, Transaction
    from app.utils.issue_helpers import update_issue_status, record_resolution_action, resolve_public_id_for_user

    user_id = g.canonical_context.user_id
    canonical_context = getattr(g, "canonical_context", None)
    class_id = getattr(canonical_context, "class_id", None)

    # Resolve teacher's public identity for external-facing support records
    teacher_public_id = resolve_public_id_for_user(user_id, class_id) if class_id else None
    # The acting seat, for the reversal authorization guard (FEAT-LED-002
    # §III.1.2). The route's own checks below answer narrower questions — that
    # the issue is in this class, that the transaction belongs to the submitting
    # seat — and cannot stand in for the ledger boundary's own guard.
    acting_seat = _get_teacher_seat_for_class(class_id) if class_id else None

    issue_id = _resolve_issue_id_from_ref(issue_ref)
    if issue_id is None:
        abort(404)

    # Class scope is required, never optional: without it this matched any ticket.
    class_row = verify_teacher_owns_class(class_id, user_id) if class_id else None
    if not class_row:
        abort(403)
    issue = Issue.query.filter_by(
        id=issue_id, class_public_id=class_row.class_public_id,
    ).filter(student_authored_clause()).populate_existing().with_for_update().first_or_404()

    from app.feats.support_lifecycle import require_current_transition

    require_current_transition(issue, request.form.get("transition_id"))

    action_type = request.form.get('action_type')
    resolution_notes = request.form.get('teacher_notes', '').strip()
    allowed_statuses = {
        Issue.STATUS_OPEN,
        Issue.STATUS_TEACHER_REVIEW,
        Issue.STATUS_DEV_RESOLVED,
        'submitted',
        'teacher_review',
        'developer_resolved',
    }

    if issue.status not in allowed_statuses:
        flash("This ticket cannot be resolved in its current state.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    try:
        # Apply resolution based on action type.
        #
        # Two independent conditions must hold before a teacher may mutate a
        # ledger row from a support ticket, and neither substitutes for the
        # other:
        #
        #   1. Tenancy — the row belongs to the class this teacher is acting
        #      in. `issue_query` above already confined the issue to that
        #      class; scoping the transaction to `class_id` closes the loop.
        #   2. Binding — the row belongs to the seat that submitted *this*
        #      issue. Without it, a ticket from one student is a lever for
        #      reversing another student's transaction in the same class, and
        #      the resolution-action log would attribute the reversal to the
        #      wrong actor (DOM-SUP-001 §"Resolution actions are a declaration
        #      log": the declaration must describe what actually happened).
        #
        # The seat lookup carries a `class_id` predicate because
        # `Seat.public_id` is only unique per class (DOM-IDEN-001 §VI); an
        # unscoped lookup can land on a seat in a different class and turn
        # check 2 into a coin flip.
        submitter_seat = (
            Seat.query.filter_by(public_id=issue.actor_public_id, class_id=class_id).first()
            if class_id
            else None
        )

        if action_type == 'reverse_transaction' and issue.related_transaction_id:
            transaction = db.session.get(Transaction, issue.related_transaction_id)
            if (
                not transaction
                or not class_id
                or transaction.class_id != class_id
                or not submitter_seat
                or transaction.seat_id != submitter_seat.id
            ):
                flash("The related transaction could not be resolved for this issue.", "error")
                return redirect(url_for('admin.view_issue', issue_ref=issue_ref))

            # Only an eligible Store purchase may be reversed from an issue
            # (SPEC-OPS-001 §3.7, DOM-SUP-001 §IX). The same predicate decides
            # whether the issue page offers it.
            from app.services.ledger_correction_service import (
                lock_and_resolve_reversal_eligibility,
                reverse_transaction,
            )
            eligibility = lock_and_resolve_reversal_eligibility(
                transaction, actor_seat_id=acting_seat.id if acting_seat else None,
            )
            if eligibility.eligible and not eligibility.grants:
                flash("Only a Store purchase can be reversed from an issue.", "error")
                return redirect(url_for('admin.view_issue', issue_ref=issue_ref))
            if not eligibility.eligible:
                flash(eligibility.reason, "error")
                return redirect(url_for('admin.view_issue', issue_ref=issue_ref))
            item_events = eligibility.grants

            from app.utils.transaction_idempotency import build_transaction_idempotency_key
            reversal_tx = reverse_transaction(
                transaction,
                description=f"Issue #{issue.id} reversal for transaction #{transaction.id}",
                compensation_type='issue_reversal',
                idempotency_key=build_transaction_idempotency_key(
                    "issue", action_type, issue.id, transaction.id
                ),
                actor_seat_id=acting_seat.id if acting_seat else None,
            )

            # Same revocation and $0 item-removal row as the banking page's
            # Reverse: the money is never returned while the item is kept.
            from app.feats.transaction_void_feat import revoke_reversed_purchase
            revoke_reversed_purchase(
                transaction,
                list(item_events),
                reason='issue_reversal',
                actor_seat_id=acting_seat.id,
            )

            issue.teacher_resolution = 'Transaction Reversed'
            record_resolution_action(
                issue,
                action_type,
                'teacher',
                teacher_public_id,
                action_description=f"Reversed transaction #{transaction.id} with reversal #{reversal_tx.id}",
                related_transaction_id=reversal_tx.id,
                amount_changed=float(reversal_tx.amount),
                before_value=str(transaction.amount),
                after_value=str(reversal_tx.amount),
            )

        elif action_type == 'manual_adjustment':
            # Owner/admin handles manually (no automatic action)
            issue.teacher_resolution = 'Manual Adjustment'
            record_resolution_action(
                issue, 'manual_adjustment', 'teacher', teacher_public_id,
                action_description=resolution_notes
            )

        elif action_type == 'deny_issue':
            denial_reason = request.form.get('denial_reason', '').strip()
            if not denial_reason:
                flash("Enter a reason for denying the issue.", "error")
                return redirect(url_for('admin.view_issue', issue_ref=issue_ref))
            issue.teacher_resolution = 'Denied'
            record_resolution_action(
                issue, 'deny_issue', 'teacher', teacher_public_id,
                action_description=denial_reason
            )
        else:
            flash("Please select a valid resolution action.", "error")
            return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

        # Move to teacher/admin final review; closure is a separate explicit action.
        if issue.status in {Issue.STATUS_OPEN, "submitted"}:
            update_issue_status(issue, Issue.STATUS_TEACHER_REVIEW, "teacher", teacher_public_id)
        update_issue_status(issue, Issue.STATUS_TEACHER_FINAL_REVIEW, 'teacher', teacher_public_id, notes=resolution_notes)
        issue.teacher_resolved_at = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        ).canonical_now_utc
        issue.teacher_notes = resolution_notes

        flash("Issue moved to final review. Close it after confirming classroom state.", "success")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error resolving issue {issue_id}")
        flash("An error occurred while resolving the issue. Please try again.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))


@admin_bp.route('/issues/<issue_ref>/escalate', methods=['POST'])
@admin_required
@requires_feat_context("FEAT-SUP-001", key_per_call=True)
def escalate_issue(issue_ref):
    """
    Escalate an issue to sysadmin (developer).
    Owner/admin marks the issue for developer investigation.
    """
    from app.models import Issue
    from app.utils.issue_helpers import update_issue_status, resolve_public_id_for_user

    user_id = g.canonical_context.user_id
    canonical_context = getattr(g, "canonical_context", None)
    class_id = getattr(canonical_context, "class_id", None)
    teacher_public_id = resolve_public_id_for_user(user_id, class_id) if class_id else None

    issue_id = _resolve_issue_id_from_ref(issue_ref)
    if issue_id is None:
        abort(404)

    class_row = verify_teacher_owns_class(class_id, user_id) if class_id else None
    if not class_row or not teacher_public_id:
        abort(403)
    issue = Issue.query.filter_by(
        id=issue_id, class_public_id=class_row.class_public_id,
    ).filter(student_authored_clause()).populate_existing().with_for_update().first_or_404()

    from app.feats.support_lifecycle import require_current_transition

    require_current_transition(issue, request.form.get("transition_id"))

    escalation_reason = request.form.get('escalation_reason', '').strip()
    diagnostic_note = request.form.get('diagnostic_note', '').strip()
    share_class_name = request.form.get('share_class_name') == 'on'
    allowed_statuses = {
        Issue.STATUS_OPEN,
        Issue.STATUS_TEACHER_REVIEW,
        'submitted',
        'teacher_review',
    }

    if issue.status not in allowed_statuses:
        flash("Only tickets under teacher/admin review can be escalated.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    if not escalation_reason:
        flash("Please provide an escalation reason.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    try:
        # Update issue with escalation details
        issue.escalation_reason = escalation_reason
        issue.teacher_diagnostic_note = diagnostic_note
        from app.services.support_disclosure import permissions_from_form
        issue.support_permissions = permissions_from_form(request.form)
        issue.share_class_name_with_sysadmin = share_class_name
        issue.escalated_at = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        ).canonical_now_utc
        # Record who escalated. `reviewer_public_id` had no writer anywhere in the
        # codebase, so the sysadmin surface had no lawful source for the reviewing
        # teacher at all — which is why the crashing view reached for a
        # nonexistent `issue.teacher` relationship. The canonical sysadmin-facing
        # reference is the seat public_id (DOM-SUP-001 §VII, INV-ARC-019 §IX).
        issue.reviewer_public_id = teacher_public_id

        if issue.status in {Issue.STATUS_OPEN, "submitted"}:
            update_issue_status(issue, Issue.STATUS_TEACHER_REVIEW, "teacher", teacher_public_id)

        # Update status
        update_issue_status(
            issue,
            Issue.STATUS_ESCALATED_TO_DEV,
            'teacher',
            teacher_public_id,
            notes=f"Escalated: {escalation_reason}",
        )

        from app.services.support_notifications import schedule_support_notification
        if issue.correlation_pack is not None and issue.correlation_pack.actor_type == 'student':
            schedule_support_notification(issue.id, event_type="student_escalation")

        flash("Issue escalated to developer successfully.", "success")
        return redirect(url_for('admin.issues_queue'))

    except Exception as e:
        db.session.rollback()
        current_app.logger.error(f"Error escalating issue {issue_id}")
        flash("An error occurred while escalating the issue. Please try again.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))


@admin_bp.route('/issues/<issue_ref>/close', methods=['POST'])
@admin_required
@requires_feat_context("FEAT-SUP-001", key_per_call=True)
def close_issue(issue_ref):
    """Owner/admin-only closure after final review."""
    from app.models import Issue
    from app.utils.issue_helpers import update_issue_status, resolve_public_id_for_user

    user_id = g.canonical_context.user_id
    canonical_context = getattr(g, "canonical_context", None)
    class_id = getattr(canonical_context, "class_id", None)
    teacher_public_id = resolve_public_id_for_user(user_id, class_id) if class_id else None
    issue_id = _resolve_issue_id_from_ref(issue_ref)
    if issue_id is None:
        abort(404)
    # Class scope is required, never optional: without it this matched any ticket.
    class_row = verify_teacher_owns_class(class_id, user_id) if class_id else None
    if not class_row:
        abort(403)
    issue = Issue.query.filter_by(
        id=issue_id, class_public_id=class_row.class_public_id,
    ).filter(student_authored_clause()).populate_existing().with_for_update().first_or_404()

    from app.feats.support_lifecycle import require_current_transition

    require_current_transition(issue, request.form.get("transition_id"))

    allowed_statuses = {
        Issue.STATUS_TEACHER_FINAL_REVIEW,
        'teacher_resolved',
    }
    if issue.status not in allowed_statuses:
        flash("This ticket is not ready to be closed.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    resolution_summary = request.form.get('resolution_summary', '').strip()
    if not resolution_summary:
        flash("Please include a closure summary.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=make_opaque_ref('issue', issue.id)))

    publication = request.form.get("publication", "none")
    explanation = request.form.get("student_resolution", "").strip()
    if publication != "teacher" and explanation:
        flash("Choose Share teacher explanation or clear the explanation before closing.", "error")
        return redirect(url_for('admin.view_issue', issue_ref=issue_ref))

    student_resolution = None
    if publication == "developer":
        student_resolution = issue.developer_requester_resolution
        if not student_resolution:
            abort(400, "There is no current developer resolution to share.")
    elif publication == "teacher":
        student_resolution = explanation
        if not student_resolution:
            abort(400, "Enter a student-facing explanation.")
    elif publication != "none":
        abort(400)

    try:
        issue.student_facing_resolution = student_resolution
        if issue.teacher_notes:
            issue.teacher_notes = f"{issue.teacher_notes}\n\nClosure Summary: {resolution_summary}"
        else:
            issue.teacher_notes = resolution_summary
        issue.closed_at = canonical_temporal_resolver(
            SYSTEM_LEVEL_EVALUATION, primitive="current_time",
        ).canonical_now_utc
        issue.closed_by_type = 'teacher'
        update_issue_status(issue, Issue.STATUS_CLOSED, 'teacher', teacher_public_id, notes=resolution_summary)
        flash("Issue closed.", "success")
    except Exception:
        db.session.rollback()
        current_app.logger.error(f"Error closing issue {issue_id}")
        flash("An error occurred while closing the issue. Please try again.", "error")

    return redirect(url_for('admin.issues_queue'))


@admin_bp.post('/issues/<issue_ref>/return')
@admin_required
@requires_feat_context("FEAT-SUP-001", key_per_call=True)
def return_student_issue(issue_ref):
    from app.feats.support_lifecycle import require_current_transition, return_to_developer

    ctx = g.canonical_context
    class_row = verify_teacher_owns_class(ctx.class_id, ctx.user_id) if ctx.class_id else None
    if not class_row:
        abort(404)
    seat = Seat.query.filter_by(id=ctx.seat_id, class_id=ctx.class_id, user_id=ctx.user_id, role="teacher").first_or_404()
    issue = Issue.query.filter_by(
        id=_resolve_issue_id_from_ref(issue_ref), class_public_id=class_row.class_public_id,
    ).filter(student_authored_clause(), Issue.escalated_at.isnot(None)).populate_existing().with_for_update().first_or_404()
    require_current_transition(issue, request.form.get("transition_id"))
    return_to_developer(issue, seat.public_id, request.form.get("justification", "").strip())
    return redirect(url_for("admin.view_issue", issue_ref=issue_ref))
