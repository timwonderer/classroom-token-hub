"""
Authentication and authorization utilities for Classroom Token Hub.

Contains session management helpers, authentication decorators, and timeout logic.
"""

import urllib.parse
import secrets
import uuid
from datetime import datetime
from app.utils.canonical_temporal_resolver import canonical_temporal_resolver, SYSTEM_LEVEL_EVALUATION
from functools import wraps

import sqlalchemy as sa
from flask import session, flash, redirect, url_for, request, current_app, jsonify, abort, g
from app.extensions import db
from app.hash_utils import hash_username_lookup
from app.utils.auth_username import normalize_auth_username


# -------------------- SESSION CONFIGURATION --------------------

SESSION_TIMEOUT_MINUTES = 10
# DOM-IDEN-003 §Session Establishment: fixed window from sign-in, never extended by activity.
TEACHER_SESSION_MINUTES = 60
SYSTEM_ADMIN_SESSION_TIMEOUT_MINUTES = 60


def _table_exists(table_name: str) -> bool:
    """Return whether the current database exposes the given table."""
    conn = db.session.connection()
    inspector = sa.inspect(conn)
    return table_name in inspector.get_table_names()


def _column_exists(table_name: str, column_name: str) -> bool:
    """Return whether the current database exposes the given column on a table."""
    if not _table_exists(table_name):
        return False
    conn = db.session.connection()
    inspector = sa.inspect(conn)
    return any(column.get("name") == column_name for column in inspector.get_columns(table_name))


def _get_safe_next_path() -> str:
    """
    Return a safe relative path that can be used as a `next` parameter.

    Ensures the value is a same-site path without scheme or host to avoid
    open redirect vulnerabilities if used in a subsequent redirect.
    """
    # Start from the Flask path, which is already URL-decoded and does not
    # include the scheme or host for normal requests.
    raw_path = request.path or "/"

    # Normalize any backslashes to forward slashes to avoid browser quirks.
    raw_path = raw_path.replace("\\", "/")

    # Parse the path in case an attacker has tried to smuggle in a scheme
    # or netloc via malformed input.
    parsed = urllib.parse.urlparse(raw_path)

    # Only allow pure paths without scheme or netloc.
    if parsed.scheme or parsed.netloc:
        return "/"

    path = parsed.path or "/"

    # Disallow protocol-relative style (`//evil.com`) paths.
    if path.startswith("//"):
        return "/"

    # Ensure the path is absolute within this application.
    if not path.startswith("/"):
        path = "/" + path

    return path


def _is_grafana_proxy_subrequest() -> bool:
    path = request.path or ""
    return path.startswith("/sysadmin/grafana/") or path == "/sysadmin/grafana/auth-check"


def _expire_system_admin_session():
    session.pop("user_id", None)
    session.pop("current_session_nonce", None)
    session.pop("last_activity", None)
    session.pop("sysadmin_auth_username", None)
    session.pop("passkey_sysadmin_auth_username", None)
    session.pop("force_sysadmin_username_migration", None)


def _session_idle_expired(last_activity, now, timeout_minutes) -> bool:
    """True once more than ``timeout_minutes`` have elapsed since ``last_activity`` (SLE)."""
    deadline = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
        timestamp=last_activity, elapsed_seconds=timeout_minutes * 60,
    ).shifted_timestamp_utc
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=now, reference=deadline,
    ).is_later


def _system_admin_timeout_expired(last_activity) -> bool:
    return _session_idle_expired(last_activity, canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc, SYSTEM_ADMIN_SESSION_TIMEOUT_MINUTES)


# -------------------- AUTHENTICATION DECORATORS --------------------

def login_required(f):
    """
    Decorator to require student authentication for a route.

    Enforces a strict 10-minute timeout from login time for students.
    Redirects to student.login if not authenticated or session expired.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        from app.services.context_resolver import (
            resolve_canonical_context,
            ContextNotEstablished,
            ContextMismatch,
            ContextForbidden,
            ContextInvariantViolation,
        )

        try:
            ctx = resolve_canonical_context()
        except (ContextNotEstablished, ContextMismatch, ContextForbidden):
            if request.path.startswith('/api/'):
                return jsonify({"status": "error", "error": "User not logged in or session expired"}), 401
            return redirect(url_for('student.login', next=request.path))
        except ContextInvariantViolation:
            if request.path.startswith('/api/'):
                return jsonify({"status": "error", "error": "Please select a class to continue."}), 403
            return redirect(url_for('student.select_class_context'))

        if not ctx or getattr(ctx, "actor_role", None) != "student":
            if request.path.startswith('/api/'):
                return jsonify({"status": "error", "error": "User not logged in or session expired"}), 401
            return redirect(url_for('student.login', next=request.path))

        g.canonical_context = ctx

        # Enforce DB-stored session expiry (User.current_session_expires_at)
        from app.models import User
        user = db.session.get(User, ctx.user_id) if ctx.user_id else None
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        if user and user.current_session_expires_at:
            if not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
                candidate=now, reference=user.current_session_expires_at,
            ).is_earlier:
                session.clear()
                if request.path.startswith('/api/'):
                    return jsonify({"status": "error", "error": "Session expired"}), 401
                flash("Your session has expired. Please log in again.", "info")
                return redirect(url_for('student.login'))

        session['last_activity'] = now.isoformat()
        return f(*args, **kwargs)
    # Marks the view as student-gated for the route inventory guard.
    decorated_function.student_gated = True
    return decorated_function


_CLASSLESS_ADMIN_ENDPOINTS = frozenset({
    'admin.create_new_class',
    'admin.onboarding',
    'admin.onboarding_status',
    'admin.upload_students',
    'admin.onboarding_skip_task',
    'admin.login',
    'admin.logout',
    'admin.account_delete',
    'admin.select_class_context',
    'admin.passkey_register_start',
    'admin.passkey_register_finish',
    'admin.passkey_delete',
    'admin.passkey_cancel',
    'admin.passkey_settings',
    'admin.passkey_auth_start',
    'admin.passkey_auth_finish',
    'admin.totp_replace_challenge',
    'admin.totp_replace_start',
    'admin.totp_replace_confirm',
    'admin.totp_replace_cancel',
})


def _is_background_request() -> bool:
    """True for fetch/XHR calls, which must not queue flash messages.

    A flash from a background call lands on whatever page the browser shows
    next. The getting-started widget polls onboarding status on every teacher
    page, so signing out while that request is in flight used to plant a
    session error on the login page.
    """
    fetch_mode = (request.headers.get("Sec-Fetch-Mode") or "").lower()
    if fetch_mode and fetch_mode != "navigate":
        return True
    if request.is_json or (request.headers.get("X-Requested-With") or "").lower() == "xmlhttprequest":
        return True
    return False


#: Endpoints a credential-noncompliant teacher may still reach (DOM-IDEN-003 §VII.A: credential
#: maintenance and teacher account destruction; sign-out is not decorated, so it never reaches the
#: gate). Every request ``static/js/passkey.js`` makes on the Security page, and the one endpoint
#: the account-destruction page posts to, is here and nothing else is.
_ADMIN_CREDENTIAL_MAINTENANCE_ENDPOINTS = frozenset({
    'admin.passkey_settings',
    'admin.passkey_register_start',
    'admin.passkey_register_finish',
    'admin.passkey_delete',
    'admin.passkey_cancel',
    'admin.totp_replace_challenge',
    'admin.totp_replace_start',
    'admin.totp_replace_confirm',
    'admin.totp_replace_cancel',
    'admin.account_delete',
})

#: The sysadmin counterpart: credential maintenance only (a sysadmin has no account-destruction route).
_SYSADMIN_CREDENTIAL_MAINTENANCE_ENDPOINTS = frozenset({
    'sysadmin.passkey_settings',
    'sysadmin.passkey_register_start',
    'sysadmin.passkey_register_finish',
    'sysadmin.passkey_delete',
    'sysadmin.passkey_cancel',
    'sysadmin.totp_replace_challenge',
    'sysadmin.totp_replace_start',
    'sysadmin.totp_replace_confirm',
    'sysadmin.totp_replace_cancel',
})

_CREDENTIAL_GATE_TABS = {
    'passkey_missing': 'passkeys',
    'totp_noncompliant': 'authenticator',
}


SECURITY_TABS = ('passkeys', 'authenticator')


def security_active_tab() -> str:
    """The Security page tab named by ``?tab=``, restricted to the known tabs (default: passkeys)."""
    tab = request.args.get('tab', '')
    return tab if tab in SECURITY_TABS else SECURITY_TABS[0]


def credential_noncompliance(user_id):
    """The principal's credential noncompliance, read live from the user row, or ``None``.

    Evaluated on every protected request; nothing is stored or cached between requests
    (DOM-IDEN-003 §VII.A). Read-only.
    """
    from app.models import User
    from app.services.credential_lifecycle import CredentialCompliance, credential_compliance

    # populate_existing: the decision is made from the row as the database holds it now, never
    # from a copy this session loaded earlier.
    user = db.session.get(User, user_id, populate_existing=True)
    if user is None:
        return None
    compliance = credential_compliance(user)
    return None if compliance is CredentialCompliance.COMPLIANT else compliance


def _credential_gate_response(user_id, *, maintenance_endpoints, settings_endpoint, background):
    """Refuse a noncompliant principal anything but credential maintenance (DOM-IDEN-003 §VII.A).

    Returns ``None`` to let the request through. A background request gets JSON 403; a navigation is
    sent to the Security tab that fixes the first noncompliance. Writes nothing, so a GET stays pure.
    """
    if request.endpoint in maintenance_endpoints:
        return None
    noncompliance = credential_noncompliance(user_id)
    if noncompliance is None:
        return None
    if background:
        return jsonify(
            status="error",
            error="credential_noncompliant",
            message="Set up your required sign-in credentials before continuing.",
        ), 403
    return redirect(url_for(settings_endpoint, tab=_CREDENTIAL_GATE_TABS[noncompliance.value]))


def teacher_credential_gate_response(user_id):
    """The gate for a teacher principal; ``None`` when the request may proceed."""
    return _credential_gate_response(
        user_id,
        maintenance_endpoints=_ADMIN_CREDENTIAL_MAINTENANCE_ENDPOINTS,
        settings_endpoint='admin.passkey_settings',
        background=_is_background_request(),
    )


def _teacher_session_ended(message):
    if _is_background_request():
        return jsonify(status="error", error="authentication_required", message=message), 401
    flash(message)
    return redirect(url_for('admin.login'))


def _sysadmin_session_ended(message):
    """The sysadmin counterpart of ``_teacher_session_ended``.

    A Grafana sub-request and a fetch/XHR call get JSON 401 (a flash from a background
    call would land on the next page); a navigation gets the flash and the login redirect.
    """
    if _is_grafana_proxy_subrequest() or _is_background_request():
        return jsonify(status="error", error="authentication_required", message=message), 401
    flash(message)
    return redirect(url_for('sysadmin.login', next=request.path))


# -------------------- INTENDED-CLASS ASSERTION (DOM-IDEN-006 §X.A) --------------------

INTENDED_CLASS_FIELD = "intended_class_id"
INTENDED_CLASS_HEADER = "X-Intended-Class-Id"
#: The closed set of operations outside the requirement. There is no other exemption.
OUTSIDE_CLASS_SCOPE_CATEGORIES = frozenset({"account", "session", "class_selection", "class_creation"})


def outside_class_scope(category):
    """Declare a teacher view outside the intended-class requirement, naming why."""
    if category not in OUTSIDE_CLASS_SCOPE_CATEGORIES:
        raise ValueError(f"Unknown class-scope category: {category!r}")

    def declare(view):
        view.outside_class_scope = category
        return view

    return declare


def _is_class_id(value):
    try:
        return str(uuid.UUID(value)) == value.lower()
    except ValueError:
        return False


def _class_id_for_public_id(class_public_id):
    """The page carries the public id; scope is compared as ``class_id``. Unknown is ``None``."""
    from app import rls
    from app.services.class_configuration_query_service import get_class_by_public_id

    # Looked up with no class active, where a teacher sees only the classes they own
    # (app/rls.py): another class of theirs resolves, and another teacher's class is
    # unknown, as a class that does not exist is. The active class is restored after.
    with rls.class_context(db.session, None):
        class_row = get_class_by_public_id(class_public_id)
        return class_row.class_id if class_row else None


def _class_assertion_refusal(ctx):
    """Refuse a non-safe teacher request that does not name the class in context.

    Compares only: the asserted value never reaches context, the session or a row.
    Returns ``None`` when the request may proceed.
    """
    if request.method in ("GET", "HEAD", "OPTIONS"):
        return None
    if getattr(current_app.view_functions[request.endpoint], "outside_class_scope", None):
        return None
    # Every value of every carrier; none is preferred over another.
    asserted = [value.strip() for value in request.form.getlist(INTENDED_CLASS_FIELD)]
    for header in request.headers.getlist(INTENDED_CLASS_HEADER):
        asserted += [value.strip() for value in header.split(",")]
    active = getattr(ctx, "class_id", None)  # BoundaryContext has none
    if not asserted:
        reason, status = "missing", 400
    elif len(set(asserted)) != 1 or not _is_class_id(asserted[0]):
        reason, status = "invalid", 400
    elif (resolved := _class_id_for_public_id(asserted[0])) is None or resolved != active:
        # An id that names no class agrees with nothing, a missing active class included.
        reason, status = "mismatch", 409
    else:
        return None

    from app.services.tlcp import class_log_ref
    from app.utils.helpers import loggable_route

    current_app.logger.warning(
        "Intended-class assertion refused: reason=%s endpoint=%s method=%s route=%s active=%s asserted=%s",
        reason, request.endpoint, request.method, loggable_route(), class_log_ref(active),
        class_log_ref(_class_id_for_public_id(asserted[0])) if status == 409 else "-",
    )
    message = (
        "This page is for a different class than the one now active. Switch class from the "
        "navigation, then reload. Nothing was changed."
        if reason == "mismatch"
        else "Reload the page and try again. Nothing was changed."
    )
    if _is_background_request():
        return jsonify(status="error", code=f"CLASS_ASSERTION_{reason.upper()}", message=message), status
    flash(message, "error")
    return redirect(url_for("admin.dashboard"), code=303)


def admin_required(f):
    """
    Decorator to require admin authentication for a route.

    The fixed session window is enforced by the session hook in create_app().
    Redirects to admin.login if not authenticated or session expired.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        from app.services.context_resolver import (
            resolve_canonical_context,
            ContextNotEstablished,
            ContextMismatch,
            ContextForbidden,
            ContextInvariantViolation,
            BoundaryContext
        )

        # The fixed window itself is enforced for every request by the
        # session hook in create_app(); it only marks why the session ended.
        if g.get("teacher_session_expired"):
            return _teacher_session_ended("Your session expired. Please log in again.")
        try:
            ctx = resolve_canonical_context(require_class=False)
        except (ContextNotEstablished, ContextMismatch, ContextForbidden, ContextInvariantViolation):
            return _teacher_session_ended("Your session has ended. Please log in again.")

        if ctx.actor_role != 'teacher':
            return _teacher_session_ended("Your session has ended. Please log in again.")

        # The credential gate runs before the classless-teacher onboarding redirect, so a
        # teacher with no class is still sent to Security rather than to onboarding.
        gated = teacher_credential_gate_response(ctx.user_id)
        if gated is not None:
            return gated

        g.canonical_context = ctx
        # Ahead of the classless redirect: a background request must be refused, not redirected.
        refused = _class_assertion_refusal(ctx)
        if refused is not None:
            return refused

        if isinstance(ctx, BoundaryContext):
            if request.endpoint not in _CLASSLESS_ADMIN_ENDPOINTS:
                if _is_background_request():
                    return jsonify(
                        status="error",
                        code="CLASS_SELECTION_REQUIRED",
                        message="Select a class to continue.",
                    ), 403
                return redirect(url_for('admin.onboarding'))

        return f(*args, **kwargs)
    # Lets the admin blueprint's before_request apply the credential gate to
    # exactly the views this decorator protects, ahead of its own short circuits.
    decorated_function.teacher_gated = True
    return decorated_function


def system_admin_required(f):
    """
    Decorator to require system admin authentication for a route.

    Consumes the request's context (require_class=False)
    and verifies actor_role == 'sysadmin'. Stores BoundaryContext in
    g.canonical_context. Enforces session timeout based on last activity.
    """
    @wraps(f)
    def decorated_function(*args, **kwargs):
        from app.services.context_resolver import (
            resolve_canonical_context, BoundaryContext,
            ContextNotEstablished, ContextMismatch, ContextForbidden,
        )
        try:
            ctx = resolve_canonical_context(require_class=False)
        except (ContextNotEstablished, ContextMismatch, ContextForbidden):
            return _sysadmin_session_ended("System administrator access required.")

        if not isinstance(ctx, BoundaryContext) or ctx.actor_role != 'sysadmin':
            return _sysadmin_session_ended("System administrator access required.")

        last_activity = session.get('last_activity')
        now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
        if last_activity:
            # Every writer stores an offset-bearing UTC ISO string, so this parses aware.
            last_activity = datetime.fromisoformat(last_activity)
            if _session_idle_expired(last_activity, now, SYSTEM_ADMIN_SESSION_TIMEOUT_MINUTES):
                _expire_system_admin_session()
                return _sysadmin_session_ended("Session expired. Please log in again.")

        g.canonical_context = ctx
        session['last_activity'] = now.isoformat()

        gated = _credential_gate_response(
            ctx.user_id,
            maintenance_endpoints=_SYSADMIN_CREDENTIAL_MAINTENANCE_ENDPOINTS,
            settings_endpoint='sysadmin.passkey_settings',
            background=_is_grafana_proxy_subrequest() or _is_background_request(),
        )
        if gated is not None:
            return gated
        # The sysadmin console reads across classes by design (support, oversight).
        # Its authorization above is unchanged; system scope only lets that already
        # authorized request see the rows (app/rls.py, RLS plan section 3.6).
        from app import rls
        with rls.system_scope(db.session, rls.SystemOperation.SYSADMIN):
            return f(*args, **kwargs)
    # Marks the endpoint as part of the authenticated sysadmin console, so
    # request correlation (app/services/tlcp.py) can name the surface a request
    # asked for from the admission rule itself rather than from a hand-kept list.
    # Diagnostic only: admission is the check above, which keys off the
    # authenticated principal, never off the URL.
    decorated_function.admits_only_system_admin = True
    return decorated_function


# -------------------- HELPER FUNCTIONS --------------------

def is_student_account_active(student):
    """Return True when a student account exists and has not been deleted."""
    return student is not None


def find_canonical_user_by_auth_username(username: str, *, expected_role: str):
    """Return the canonical credential principal for a normalized login name."""
    from app.models import User

    normalized = normalize_auth_username(username)
    if not normalized:
        return None

    user = User.query.filter_by(username_lookup_hash=hash_username_lookup(normalized)).first()
    if not user or getattr(user.user_role, "value", user.user_role) != expected_role:
        return None
    return user


def get_current_seat(context):
    """The Seat named by the canonical context the caller received, or None."""
    from app.models import Seat

    seat_id = getattr(context, "seat_id", None)  # a context without a class has none
    if seat_id is None:
        return None
    # INV-ARC-004 §V.1: class scope is part of the read.
    return Seat.query.filter_by(id=seat_id, class_id=context.class_id).one_or_none()


def get_current_class_id(context):
    """The class named by the canonical context the caller received, or None."""
    return getattr(context, "class_id", None)


def set_canonical_user_session(*, username_lookup_hash: str, expected_role: str):
    """Resolve a User by lookup hash and set session if the role matches."""
    from app.models import User
    user = User.query.filter_by(username_lookup_hash=username_lookup_hash).first()
    if not user:
        return None
    role_value = user.user_role.value if hasattr(user.user_role, "value") else str(user.user_role)
    if role_value != expected_role:
        return None
    session["user_id"] = user.id
    return user


def establish_teacher_session(user):
    """Establish canonical teacher session keys and the fixed 60-minute window (DOM-IDEN-003).

    Caller must hold FEAT-IDEN-009 (identity_service.establish_teacher_session_fields
    owns the row write); this only sets the non-DB Flask session keys and reads
    back what that command wrote onto ``user``.
    """
    from app.session_lifetime import SESSION_EXPIRES_AT_KEY
    from app.services.identity_service import establish_teacher_session_fields

    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    expires_at = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
        timestamp=now, elapsed_seconds=TEACHER_SESSION_MINUTES * 60,
    ).shifted_timestamp_utc
    nonce = establish_teacher_session_fields(user, started_at=now, expires_at=expires_at)
    from app import rls
    rls.set_signed_in_user(db.session, user.id, is_teacher=True)

    session["user_id"] = user.id
    session["role"] = "admin"
    g.session_established_as = "teacher"  # read by request correlation after the view
    session["current_session_nonce"] = nonce
    # The cookie dies with the server-side window.
    session[SESSION_EXPIRES_AT_KEY] = expires_at.isoformat()
    session.permanent = True


def end_signed_in_session():
    """Sign the browser out and void its sign-in on the ``users`` row.

    Clearing only the cookie would leave ``current_session_nonce`` valid, so a
    copy of the cookie would keep working (DOM-IDEN-002/003 §Session
    Establishment). The row is cleared only for the sign-in this cookie holds:
    a stale cookie must not end a newer sign-in elsewhere.
    """
    from app.feats.base import FEATContext
    from app.services.identity_service import revoke_signed_in_session
    from app.utils.user_ids import session_user_id

    user_id = session_user_id(session)
    nonce = session.get("current_session_nonce")
    if user_id is not None and nonce:
        with FEATContext("FEAT-IDEN-009", idempotency_key=f"identity:sign-out:{user_id}:{nonce}"):
            revoke_signed_in_session(user_id, nonce)
    session.clear()
    g.session_established_as = "anonymous"


def establish_sysadmin_session(user):
    """Establish canonical system-admin session keys.

    Caller must hold FEAT-IDEN-009 (identity_service.establish_sysadmin_session_fields
    owns the row write).
    """
    from app.services.identity_service import establish_sysadmin_session_fields

    nonce = establish_sysadmin_session_fields(user)
    session["user_id"] = user.id
    session["role"] = "sysadmin"
    g.session_established_as = "sysadmin"  # read by request correlation after the view
    session["current_session_nonce"] = nonce
    session.permanent = True


def establish_student_session(user, *, class_id: str | None = None, seat_id: int | None = None):
    """Establish canonical student session keys and the fixed session window.

    ``class_id``/``seat_id`` are omitted when login has no valid persisted
    class selection yet; the session is then established class-less, pending
    ``student.select_class_context``.

    Caller must hold FEAT-IDEN-009 (identity_service.establish_student_session_fields
    owns the row write, including the canonical active-class pointers).
    """
    from app.session_lifetime import SESSION_EXPIRES_AT_KEY
    from app.services.identity_service import establish_student_session_fields

    now = canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc
    expires_at = canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp",
        timestamp=now, elapsed_seconds=SESSION_TIMEOUT_MINUTES * 60,
    ).shifted_timestamp_utc
    nonce = establish_student_session_fields(
        user, started_at=now, expires_at=expires_at, class_id=class_id, seat_id=seat_id,
    )
    from app import rls
    rls.set_signed_in_user(db.session, user.id)
    if class_id is not None:
        rls.set_class_context(db.session, class_id)

    session["user_id"] = user.id
    session["role"] = "student"
    g.session_established_as = "student"  # read by request correlation after the view
    session["current_session_nonce"] = nonce
    session["login_time"] = now.isoformat()
    session["last_activity"] = now.isoformat()
    session[SESSION_EXPIRES_AT_KEY] = expires_at.isoformat()
    if class_id is not None:
        session["class_id"] = class_id
    session.permanent = True


def get_current_user(principal):
    """The User named by the principal context the caller received, or None."""
    from app.models import User

    user_id = getattr(principal, "user_id", None)
    return db.session.get(User, user_id) if user_id is not None else None


def switch_student_session_context(student, *, principal, class_id: str, seat_id: int, previous_class_id=None):
    """
    CANONICAL SESSION CONTEXT SWITCH.
    Logs the transition and ensures all session keys are synchronized.
    """
    from flask import abort, session, current_app
    from app.services.tlcp import class_log_ref

    old_class = previous_class_id

    from app.models import Seat

    from app.services.identity_service import lock_session_target, select_student_class_fields, session_is_current

    linked_user = lock_session_target(
        getattr(principal, "user_id", None), class_id=class_id, seat_id=seat_id, role="student",
    )
    if not session_is_current(linked_user, getattr(principal, "session_nonce", None)):
        abort(403)
    seat = db.session.get(Seat, seat_id)
    select_student_class_fields(linked_user, class_id=class_id, seat_id=seat_id)
    db.session.flush()

    current_app.logger.info(
        "SESSION-CONTEXT-SWITCH: seat %s moved from class %s to %s.",
        seat.public_id if seat else "-", class_log_ref(old_class), class_log_ref(class_id),
    )
    return seat

    # is_viewing_as_student / can_access_student_routes — REMOVED (prohibited feature, cross-account leak risk)
