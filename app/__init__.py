"""
Application factory for Classroom Token Hub.

This module provides create_app() which initializes Flask, extensions,
logging, Jinja filters, and registers blueprints.
"""

import os
import logging
import urllib.parse
import uuid
import sqlalchemy as sa
from logging.handlers import RotatingFileHandler

from flask import Flask, request, render_template, session, g, url_for, has_request_context
from werkzeug.exceptions import HTTPException
from dotenv import load_dotenv
from pathlib import Path

# Load environment variables from project root
# Explicitly specify path to ensure .env is found regardless of working directory
project_root = Path(__file__).parent.parent
dotenv_path = project_root / '.env'
# Load defaults from .env, but never override variables explicitly provided by
# the caller (for example `DATABASE_URL=... flask db ...` in migration gates).
#
# This preserves deterministic CLI behavior across dev/test environments while
# still allowing local defaults when env vars are absent.
load_dotenv(dotenv_path=dotenv_path, override=False)

# Validate required environment variables.
#
# AUDIT_HMAC_KEY is here because INV-ARC-016 §VII requires it to be: "required at
# application startup. The application shall refuse to start if this variable is
# absent." Enforcing it anywhere later is not equivalent — audit_service catches
# its own RuntimeError at import so the module can load under pytest, which meant
# a deployment missing the key booted clean and then failed on the first audited
# write, mid-transaction, in front of a user. Startup is the only place the
# invariant's "refuse to start" can actually be honored.
required_env_vars = [
    "SECRET_KEY",
    "DATABASE_URL",
    "FLASK_ENV",
    "ENCRYPTION_KEY",
    "PEPPER_KEY",
    "AUDIT_HMAC_KEY",
]
# The Cloudflare Turnstile pair is the only bot check on student login, seat
# claim, student recovery and teacher recovery. verify_turnstile_token() skips
# verification when the secret is unset (local development), so a production
# deploy that dropped the key would start normally with every one of those
# ingresses unguarded. Production therefore requires the pair at startup.
# Outside production the bypass stays, so local setups need no registered key.
if os.getenv("FLASK_ENV") == "production":
    required_env_vars = required_env_vars + ["TURNSTILE_SECRET_KEY", "TURNSTILE_SITE_KEY"]
missing_vars = [var for var in required_env_vars if not os.getenv(var)]
if missing_vars:
    raise RuntimeError(
        "Missing required environment variables: " + ", ".join(missing_vars)
    )


# -------------------- UTILITIES --------------------
from app.utils.encryption import PIIEncryptedType
from app.utils.helpers import is_safe_url, render_markdown, docs_url_for, loggable_route, sanitize_for_log
from app.utils.constants import THEME_PROMPTS


def url_encode_filter(s):
    """URL-encode a string for use in URLs."""
    return urllib.parse.quote_plus(s)


def nl2br_filter(s):
    """Convert newlines to <br> tags for HTML display.

    S4 (stored script injection via announcements): this filter previously
    wrapped the raw string in ``Markup(...)`` with no escaping, so an
    announcement message such as ``<img src=x onerror=...>`` was marked safe
    and rendered as live HTML in every student's dashboard. Escape first,
    then introduce the (trusted, filter-authored) ``<br>`` markup -- the
    standard nl2br pattern.
    # TODO: [DEPENDABOT PR #463] MarkupSafe 3.x introduces breaking changes:
    # - soft_str and soft_unicode removed (deprecated since 2.0)
    # - Markup.striptags() behavior may differ
    # - Review Jinja2 behavior before upgrading from 2.1.5 to 3.0.3
    """
    from markupsafe import Markup, escape
    if s is None:
        return ''
    escaped = str(escape(str(s)))
    return Markup(escaped.replace('\n', '<br>\n'))


# -------------------- APPLICATION FACTORY --------------------

# Every field is public: the class appears only as its class_public_id (DOM-OPS-001 §7).
DEFAULT_LOG_FORMAT = (
    "[%(asctime)s] %(levelname)s in %(module)s [%(request_id)s] "
    "[actor=%(actor_type)s:%(actor_public_id)s class_public_id=%(class_public_id)s] "
    "[endpoint=%(endpoint)s method=%(method)s] "
    "[error_class=%(error_class)s correlation_version=%(correlation_version)s]: %(message)s"
)
JSON_LOG_FORMAT = (
    '{"timestamp":"%(asctime)s","level":"%(levelname)s","module":"%(module)s",'
    '"request_id":"%(request_id)s","actor":"%(actor_type)s:%(actor_public_id)s",'
    '"class_public_id":"%(class_public_id)s","endpoint":"%(endpoint)s","method":"%(method)s",'
    '"error_class":"%(error_class)s","correlation_version":"%(correlation_version)s",'
    '"message":"%(message)s"}'
)


class RequestIdFilter(logging.Filter):
    def filter(self, record):
        context = getattr(g, "correlation_context", None) if has_request_context() else None
        if not hasattr(record, "request_id"):
            if has_request_context():
                record.request_id = getattr(g, "request_id", "-")
            else:
                record.request_id = "-"
        if not hasattr(record, "actor_type"):
            record.actor_type = context.get("actor_type", "-") if context else "-"
        if not hasattr(record, "actor_public_id"):
            record.actor_public_id = context.get("actor_public_id", "-") if context else "-"
        if not hasattr(record, "class_public_id"):
            # Never the internal class_id: it does not leave the database (DOM-OPS-001 §7).
            record.class_public_id = context.get("class_public_id", "-") if context else "-"
        if not hasattr(record, "endpoint"):
            record.endpoint = loggable_route()
        record.endpoint = sanitize_for_log(record.endpoint)
        if not hasattr(record, "method"):
            record.method = request.method if has_request_context() else "-"
        if not hasattr(record, "error_class"):
            record.error_class = "-"
        if not hasattr(record, "error_message"):
            record.error_message = "-"
        if not hasattr(record, "correlation_version"):
            record.correlation_version = 1
        return True


def _get_request_id():
    # Generated here, never taken from the caller's X-Request-Id or
    # X-Correlation-Id: a request's identity is created at the entry point
    # (DOM-OPS-001 INV-OPS-004), so nothing a caller sends is adopted, echoed,
    # logged or persisted as it.
    return uuid.uuid4().hex


def register_error_handlers(app):
    @app.errorhandler(Exception)
    def handle_unhandled_exception(e):
        if isinstance(e, HTTPException):
            return e

        from app.extensions import db
        from app.services.tlcp import CORRELATION_VERSION, save_error_event

        context = getattr(g, "correlation_context", None) or {}
        endpoint = loggable_route()
        sanitized_message = " ".join(str(e).split())[:500]
        app.logger.exception(
            "Unhandled exception",
            extra={
                "route": endpoint,
                "method": request.method,
                "request_id": getattr(g, "request_id", None),
                "actor_type": context.get("actor_type"),
                "actor_public_id": context.get("actor_public_id"),
                "class_public_id": context.get("class_public_id"),
                "endpoint": endpoint,
                "error_class": e.__class__.__name__,
                "error_message": sanitized_message,
                "correlation_version": CORRELATION_VERSION,
            },
        )

        try:
            # Roll back any partial view state so it is not accidentally committed,
            # then persist the TLCP error event in a fresh, independent transaction.
            db.session.rollback()
            with db.engine.begin() as conn:
                from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
                if context.get("actor_type") and context.get("actor_public_id"):
                    from app.services.tlcp import _sanitize_error_message
                    inspector = sa.inspect(conn)
                    if inspector.has_table("error_events"):
                        conn.execute(
                            sa.text(
                                """
                                INSERT INTO error_events
                                    (request_id, actor_type, actor_public_id, class_id,
                                     endpoint, method, error_class, error_message,
                                     correlation_version, created_at)
                                VALUES
                                    (:request_id, :actor_type, :actor_public_id, :class_id,
                                     :endpoint, :method, :error_class, :error_message,
                                     :correlation_version, :created_at)
                                """
                            ),
                            {
                                "request_id": getattr(g, "request_id", None),
                                "actor_type": context.get("actor_type"),
                                "actor_public_id": context.get("actor_public_id"),
                                "class_id": context.get("class_id"),
                                "endpoint": endpoint,
                                "method": request.method,
                                "error_class": e.__class__.__name__,
                                "error_message": _sanitize_error_message(sanitized_message),
                                "correlation_version": CORRELATION_VERSION,
                                "created_at": canonical_temporal_resolver(
                                    SYSTEM_LEVEL_EVALUATION, primitive="current_time"
                                ).canonical_now_utc,
                            },
                        )
        except Exception:
            app.logger.warning("Failed to persist TLCP error event", exc_info=True)

        # Content-aware error response
        if request.accept_mimetypes.best == "application/json":
            return {"error": "Internal Server Error"}, 500

        # Just in case rendering the template fails
        try:
            return render_template("error_500.html"), 500
        except Exception:
            return "Internal Server Error", 500


def create_app():
    """
    Application factory function.

    Creates and configures the Flask application, initializes extensions,
    sets up logging, registers Jinja filters, and registers blueprints.

    Returns:
        Flask: Configured Flask application instance
    """
    # Get the parent directory of the app package (project root)
    # This is needed because templates/ and static/ are at project root, not in app/
    import os as _os
    basedir = _os.path.abspath(_os.path.join(_os.path.dirname(__file__), '..'))

    app = Flask(__name__,
                template_folder=_os.path.join(basedir, 'templates'),
                static_folder=_os.path.join(basedir, 'static'))

    # -------------------- CONFIGURATION --------------------
    flask_env = os.environ["FLASK_ENV"]
    dev_rate_limit_enabled = os.getenv("DEV_ENABLE_RATELIMIT", "").lower() in {"1", "true", "yes", "on"}

    # SECRET_KEY rotation support.
    #
    # SECRET_KEY signs session cookies. Replacing it outright invalidates every
    # live session, logging everyone out mid-class.
    #
    # SECRET_KEY_FALLBACKS lets the new key sign while retired keys still
    # verify, so existing sessions survive the cutover. Procedure:
    #   1. Set SECRET_KEY=<new>, SECRET_KEY_FALLBACKS=<old>, deploy.
    #   2. Wait longer than the maximum live authenticated session so every
    #      session cookie in circulation has been reissued under the new key.
    #      That maximum is 60 minutes: the sysadmin idle limit, the longest of
    #      the three role lifetimes in app/auth.py, which RoleScopedSessionInterface
    #      applies to the cookie itself. Do NOT read PERMANENT_SESSION_LIFETIME
    #      here -- it is unset, so it is Flask's 31-day default, and it does not
    #      bound authenticated cookies.
    #   3. Remove SECRET_KEY_FALLBACKS, deploy again.
    #
    # Comma-separated, oldest last. Only ever holds *retired* keys — never the
    # current one, and never a key you would not accept a session from.
    #
    # SCOPE LIMIT: this covers sessions ONLY. Flask-WTF signs CSRF tokens with a
    # single key (`URLSafeTimedSerializer(secret_key, ...)`) and has no fallback
    # mechanism, so a bare SECRET_KEY rotation still breaks every form that was
    # rendered before the cutover. That is why CSRF is given its own key below.
    secret_key_fallbacks = [
        key.strip()
        for key in os.getenv("SECRET_KEY_FALLBACKS", "").split(",")
        if key.strip()
    ]

    # Decouple CSRF signing from session signing so the two can rotate
    # independently. Unset, Flask-WTF falls back to SECRET_KEY (previous
    # behavior), which means a SECRET_KEY rotation also invalidates open forms.
    #
    # Set conditionally below: Flask-WTF reads WTF_CSRF_SECRET_KEY via
    # `config.get(name, secret_key)`, so a present-but-None entry shadows the
    # SECRET_KEY default and raises "CSRF is not configured."
    csrf_secret_key = os.getenv("CSRF_SECRET_KEY", "").strip() or None

    # The deployment's public origin, the only expectation passkey ceremonies are checked
    # against (passkey_service.check_ceremony_binding). passwordless.dev records whatever
    # origin and RP ID the browser supplied, so the app must supply its own. A missing or
    # invalid value never stops the application: it leaves both settings empty, so every
    # passkey ceremony is refused (fail closed) while everything else keeps working.
    from app.services.passkey_service import PasskeyOriginConfigError, parse_expected_origin
    passkey_expected_origin = ""
    passkey_expected_rp_id = ""
    raw_passkey_origin = os.getenv("PASSKEY_EXPECTED_ORIGIN", "").strip()
    if raw_passkey_origin:
        try:
            passkey_expected_origin, passkey_expected_rp_id = parse_expected_origin(raw_passkey_origin)
        except PasskeyOriginConfigError:
            pass
    passkey_origin_unusable = bool(
        (os.getenv("PASSWORDLESS_API_KEY") or raw_passkey_origin) and not passkey_expected_origin
    )

    app.config.from_mapping(
        DEBUG=False,
        ENV=flask_env,
        PASSKEY_EXPECTED_ORIGIN=passkey_expected_origin,
        PASSKEY_EXPECTED_RP_ID=passkey_expected_rp_id,
        SECRET_KEY=os.environ["SECRET_KEY"],
        SECRET_KEY_FALLBACKS=secret_key_fallbacks,
        SQLALCHEMY_DATABASE_URI=os.environ["DATABASE_URL"],
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        # Statement errors otherwise quote every bound value (free text, usernames,
        # internal ids) into exception text that reaches logs (INV-ARC-005 §V).
        SQLALCHEMY_ENGINE_OPTIONS={"hide_parameters": True},
        CONFIGURATION_EXPORT_KEY=os.getenv("CONFIGURATION_EXPORT_KEY", "").strip(),
        SESSION_COOKIE_SECURE=flask_env == "production",  # Only require HTTPS in production
        SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Lax",
        SESSION_COOKIE_PATH="/",
        TEMPLATES_AUTO_RELOAD=True,
        TURNSTILE_SITE_KEY=os.getenv("TURNSTILE_SITE_KEY"),
        TURNSTILE_SECRET_KEY=os.getenv("TURNSTILE_SECRET_KEY"),
        SUPPORT_IFTTT_EVENT=os.getenv("SUPPORT_IFTTT_EVENT", "").strip(),
        SUPPORT_IFTTT_KEY=os.getenv("SUPPORT_IFTTT_KEY", "").strip(),
        # Login page notice file (app/utils/login_notice.py); unset means
        # instance/login_notice.json.
        LOGIN_NOTICE_PATH=os.getenv("LOGIN_NOTICE_PATH", "").strip() or None,
        EXTERNAL_DOCS_BASE_URL=os.getenv("EXTERNAL_DOCS_BASE_URL", "").strip() or None,
        # The marketing site is published from `github-pages/` to GitHub Pages
        # and is not served by this application, so `/`, `/privacy`, `/terms`,
        # and `/district` all redirect off this origin. The default is the
        # CNAME in `github-pages/CNAME`, which is where Pages actually answers.
        #
        # This has a default rather than being required because the previous
        # arrangement — read with `.get()`, set nowhere — meant the production
        # branch had never once executed, and `/` silently fell through to a
        # copy of the site served by the app itself. Override it in development
        # if you do not want `/` leaving localhost.
        MARKETING_SITE_URL=(
            os.getenv("MARKETING_SITE_URL", "").strip()
            or "https://classroomtokenhub.com"
        ),
        # Dev ergonomics: disable limiter in local development unless explicitly re-enabled.
        RATELIMIT_ENABLED=(flask_env != "development") or dev_rate_limit_enabled,
    )

    if csrf_secret_key:
        app.config["WTF_CSRF_SECRET_KEY"] = csrf_secret_key

    # Bound the session cookie to the authoritative per-role session lifetimes
    # already enforced server-side in app/auth.py. PERMANENT_SESSION_LIFETIME is
    # left at Flask's default on purpose; see app/session_lifetime.py for why it
    # is not a PII-retention control.
    from app.session_lifetime import RoleScopedSessionInterface

    app.session_interface = RoleScopedSessionInterface()

    # Enable Jinja2 template hot reloading without server restart
    app.jinja_env.auto_reload = True
    app.jinja_env.globals.setdefault("docs_url_for", docs_url_for)

    # -------------------- EXTENSIONS --------------------
    from app.extensions import db, migrate, csrf, limiter
    from app.feats.base import init_feat_enforcement

    db.init_app(app)
    init_feat_enforcement(app)
    migrate.init_app(app, db)
    @app.before_request
    def configuration_upload_limits():
        # Apply before CSRF parses the form so a valid 1 MiB file remains uploadable.
        if request.blueprint == "configuration":
            request.max_content_length = 4 * 1024 * 1024
            request.max_form_memory_size = 3 * 1024 * 1024

    csrf.init_app(app)
    limiter.init_app(app)

    # -------------------- LOGGING --------------------
    log_level_name = os.getenv("LOG_LEVEL", "INFO").upper()
    log_level = getattr(logging, log_level_name, logging.INFO)
    log_format = os.getenv("LOG_FORMAT", DEFAULT_LOG_FORMAT)
    if log_format.strip().lower() == "json":
        log_format = JSON_LOG_FORMAT

    # The handlers live on the root logger, not on app.logger. A root logger
    # with no handlers is configured implicitly by the first module-level
    # logging.debug()/info() call anywhere in the process — the passwordless
    # SDK makes one on every API request — and from then on every app record
    # was written twice: once here and once as "INFO:app:...". With a handler
    # on root, that implicit basicConfig() is a no-op. Root's level is left at
    # WARNING so third-party DEBUG/INFO (passwordless logs request headers at
    # DEBUG) stays dropped; app.logger's own level admits its INFO records.
    root_logger = logging.getLogger()
    for handler in [h for h in root_logger.handlers if getattr(h, "_cth_handler", False)]:
        root_logger.removeHandler(handler)
        handler.close()

    stream_handler = logging.StreamHandler()
    stream_handler.setLevel(log_level)
    stream_handler.setFormatter(logging.Formatter(log_format))
    stream_handler.addFilter(RequestIdFilter())
    stream_handler._cth_handler = True

    app.logger.setLevel(log_level)
    app.logger.handlers.clear()
    root_logger.addHandler(stream_handler)

    if os.getenv("FLASK_ENV", app.config.get("ENV")) == "production":
        log_file = os.getenv("LOG_FILE", "app.log")
        file_handler = RotatingFileHandler(log_file, maxBytes=1_000_000, backupCount=5)
        file_handler.setLevel(log_level)
        file_handler.setFormatter(logging.Formatter(log_format))
        file_handler.addFilter(RequestIdFilter())
        file_handler._cth_handler = True
        root_logger.addHandler(file_handler)

    if passkey_origin_unusable:
        app.logger.warning(
            "PASSKEY_EXPECTED_ORIGIN is missing or invalid: passkey sign-in and enrollment are refused until it is set."
        )

    # -------------------- DATABASE SAFETY GUARDS --------------------
    # Prevent accidental connection to the wrong database environment
    db_url = app.config.get("SQLALCHEMY_DATABASE_URI", "")
    normalized_db_url = db_url.lower()
    env = app.config.get("ENV")

    # Guard 1: CRITICAL - Prevent running TESTS against Production/Dev DB
    # If we are in testing mode, we MUST be using a test database (or in-memory sqlite)
    if env == "testing":
        is_test_db = "test" in normalized_db_url or ":memory:" in normalized_db_url
        if not is_test_db:
            error_msg = f"🚨 CRITICAL SAFETY GUARD: Attempting to run TESTS against PRODUCTION/DEV database! ({db_url}) 🚨"
            app.logger.error(error_msg)
            raise RuntimeError(error_msg)

    # Guard 2: WARNING - Warn if running DEVELOPMENT against Test DB
    if env == "development" and "test" in normalized_db_url:
        app.logger.warning(f"🚨 CONFIGURATION WARNING: Using TEST database ({db_url}) in DEVELOPMENT mode! 🚨")

    # -------------------- REQUEST CONTEXT --------------------
    @app.before_request
    def ensure_request_id():
        g.request_id = _get_request_id()

    # Audit S10: "display_metadata" was once a session-cached DisplayMetadata
    # dict holding a decrypted name (see app/utils/display_metadata.py). That
    # setter is gone, but a browser that still carries a pre-fix signed cookie
    # would otherwise keep that plaintext name at rest indefinitely -- nothing
    # else in the request cycle touches this key. Scrub it unconditionally.
    @app.before_request
    def purge_legacy_display_metadata():
        session.pop("display_metadata", None)

    # Registered before capture_correlation_context: Flask runs before_request
    # hooks in registration order, and correlation must read the principal this
    # request is admitted as, not one a superseded cookie still names. Otherwise
    # a revoked sysadmin cookie carrying class_id logs a false
    # TLCP-INVARIANT-VIOLATION, a revoked student or teacher cookie logs a
    # surface/principal mismatch, and the request is traced to the revoked actor.
    @app.before_request
    def validate_canonical_session_nonce():
        if request.path.startswith("/static/"):
            return None
        if request.endpoint in {"main.health_check"}:
            return None

        from app.models import User, UserRole
        from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
        from app.utils.user_ids import session_user_id
        if not session.get("user_id"):
            return None
        # A session naming no valid principal, such as one from before users.id
        # became a UUID, is ended rather than queried.
        user_id = session_user_id(session)
        session_nonce = session.get("current_session_nonce")
        if user_id is None:
            session.clear()
            return None
        user = db.session.get(User, user_id)
        if not user:
            session.clear()
            return None
        if not session_nonce or user.current_session_nonce != session_nonce:
            session.clear()
            return None
        # A teacher sign-in is a fixed window (DOM-IDEN-003); past it the cookie
        # is ended here, before any route, so no path accepts it. A sign-in
        # without a window predates it and is ended the same way.
        if user.user_role == UserRole.TEACHER:
            expires_at = user.current_session_expires_at
            if expires_at is None or not canonical_temporal_resolver(
                SYSTEM_LEVEL_EVALUATION, primitive="earlier_than",
                candidate=canonical_temporal_resolver(
                    SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc,
                reference=expires_at,
            ).is_earlier:
                session.clear()
                g.teacher_session_expired = True
        return None

    @app.before_request
    def capture_correlation_context():
        if request.path == "/metrics":
            g.canonical_context = None
            g.correlation_context = None
            return None
        from app.services.context_resolver import resolve_canonical_context, ContextResolutionError
        from app.services.tlcp import resolve_actor_context

        from app.services.tlcp import observe_request

        try:
            g.canonical_context = resolve_canonical_context()
        except ContextResolutionError:
            g.canonical_context = None
        # Both dimensions, once: the surface the URL asked for and the
        # principal the session authenticated (INV-ARC-019 §V, §XIII).
        g.tlcp_observation = observe_request(g.canonical_context)
        g.correlation_context = resolve_actor_context(
            g.canonical_context, observation=g.tlcp_observation,
        )

    @app.after_request
    def record_tlcp_surface_principal_mismatch(response):
        # Read after the view, so a sign-in's outcome is observed, not guessed.
        # Diagnostic only: a failure here must never change the response.
        try:
            from app.services.tlcp import record_surface_principal_mismatch

            record_surface_principal_mismatch(
                getattr(g, "tlcp_observation", None), response.status_code,
            )
        except Exception:
            app.logger.warning("Failed to record TLCP surface/principal observation", exc_info=True)
        return response

    @app.after_request
    def attach_request_id_header(response):
        from app.services.tlcp import TRACE_LOCK_TIMEOUT, persist_request_trace
        from sqlalchemy.orm import Session

        request_id = getattr(g, "request_id", None)
        if request_id:
            response.headers.setdefault("X-Request-Id", request_id)
        # Prometheus is an infrastructure caller, not a CTH user request. It
        # has no canonical actor/class context and must not enter TLCP traces.
        # Static assets are not relevant traces (DOM-SUP-001): ~20 per page
        # crowded real routes out of the ticket correlation pack.
        if request.path == "/metrics" or request.endpoint == "static":
            return response
        if not app.config.get("TLCP_REQUEST_TRACE_ENABLED", not app.config.get("TESTING")):
            # Off under TESTING unless a test opts in (the tlcp_trace_enabled
            # fixture): most tests share one session with their requests and
            # never commit it, which this independent writer cannot see.
            return response
        context = getattr(g, "correlation_context", None)
        if context:
            try:
                with Session(db.engine) as tlcp_session:
                    with tlcp_session.begin():
                        # Whatever this writer meets, a lock wait ends in an
                        # error that is logged below; the response still goes.
                        tlcp_session.execute(
                            sa.text(f"SET LOCAL lock_timeout = '{TRACE_LOCK_TIMEOUT}'")
                        )
                        persist_request_trace(
                            context=context,
                            request_id=request_id,
                            status_code=response.status_code,
                            _session=tlcp_session,
                        )
            except Exception:
                app.logger.warning("Failed to persist TLCP request trace", exc_info=True)
        return response

    # -------------------- ERROR HANDLERS --------------------
    register_error_handlers(app)

    # -------------------- JINJA2 FILTERS AND GLOBALS --------------------
    app.jinja_env.filters['url_encode'] = url_encode_filter
    app.jinja_env.filters['urlencode'] = url_encode_filter
    app.jinja_env.filters['markdown'] = render_markdown
    app.jinja_env.filters['nl2br'] = nl2br_filter

    # Add built-in functions to Jinja2 globals
    app.jinja_env.globals['min'] = min
    app.jinja_env.globals['max'] = max

    
    from app.utils.join_code import get_display_join_code
    app.jinja_env.globals['get_display_join_code'] = get_display_join_code

    @app.before_request
    def set_rls_tenant_context():
        """
        Set PostgreSQL Row-Level Security tenant context for the current request.

        This sets the app.current_user_id session variable that RLS policies use
        to filter database queries.
        """
        # Skip for static files, health checks, and public routes
        if request.path.startswith("/static/"):
            return None
        if request.endpoint in {"main.health_check"}:
            return None

        # Set tenant context for both admin and student requests.
        from app.utils.user_ids import session_user_id
        user_id = session_user_id(session)
        try:
            from app.auth import get_current_seat, get_current_class_id
            from app.models import ClassEconomy

            # Canonical path for student-scoped requests: class_id -> owning user.
            current_seat = get_current_seat()
            current_class_id = get_current_class_id()
            if current_seat and current_class_id:
                class_row = ClassEconomy.query.filter_by(class_id=current_class_id).first()
                if class_row and class_row.teacher_user_id:
                    user_id = class_row.teacher_user_id
        except Exception:
            # Keep request resilient.
            return None

        if user_id:
            try:
                from sqlalchemy import text
                from app.extensions import db

                # SET LOCAL only affects the current transaction
                # This is automatically reset after each request
                if db.engine.dialect.name != 'sqlite':
                    db.session.execute(
                        text("SET LOCAL app.current_user_id = :user_id"),
                        {"user_id": user_id}
                    )
                    app.logger.debug("RLS context set")
            except Exception as e:
                # Log but don't fail the request - RLS will just filter to empty results
                app.logger.error(f"Failed to set RLS tenant context: {str(e)}")

        return None

    @app.before_request
    def log_cloudflare_status():
        """
        Log warnings when requests don't come through Cloudflare proxy.

        This helps monitor whether the DigitalOcean firewall is properly
        configured to only accept traffic from Cloudflare IPs.
        """
        # Skip for static files and health checks
        if request.path.startswith("/static/"):
            return None
        if request.endpoint in {"main.health_check", "main.health_status"}:
            return None
        # A loopback request carrying no proxy header never passed through
        # nginx: it is a host-local caller such as the Prometheus /metrics
        # scrape or an operator's curl over Tailscale. It cannot have
        # bypassed Cloudflare, so there is nothing to warn about.
        from app.utils.ip_handler import is_host_local_request
        if is_host_local_request():
            return None

        # Only check in production
        if app.config.get('ENV') == 'production':
            try:
                from app.utils.ip_handler import validate_cloudflare_request, get_real_ip

                if not validate_cloudflare_request():
                    real_ip = get_real_ip()
                    app.logger.warning(
                        "Request not from Cloudflare IP: %s (real_ip: %s, route: %s, method: %s)",
                        sanitize_for_log(request.remote_addr),
                        sanitize_for_log(real_ip),
                        sanitize_for_log(loggable_route()),
                        sanitize_for_log(request.method),
                    )
            except Exception as e:
                # Don't break requests if Cloudflare monitoring fails
                app.logger.error(f"Error in Cloudflare monitoring: {e}")

        return None

    def build_static_url(filename: str):
        """Return static asset URLs with a cache-busting query parameter."""
        if not filename:
            return url_for('static', filename=filename)

        file_path = os.path.join(app.static_folder, filename)
        try:
            version = int(os.stat(file_path).st_mtime)
            return url_for('static', filename=filename, v=version)
        except (OSError, TypeError) as exc:
            app.logger.debug(f"Could not add cache buster for {filename}: {exc}")
            return url_for('static', filename=filename)

    # Make the helper available even in contexts where context processors
    # might not run (e.g., background tasks rendering templates).
    app.jinja_env.globals['static_url'] = build_static_url

    # Called only by the login templates, so the notice file is read only
    # when a login page renders.
    from app.utils.login_notice import get_login_notice, get_operational_notice
    app.jinja_env.globals['get_login_notice'] = get_login_notice
    app.jinja_env.globals['get_operational_notice'] = get_operational_notice

    @app.context_processor
    def inject_static_url():
        """Ensure static_url helper is always available in templates."""
        return {'static_url': build_static_url}

    # -------------------- CONTEXT PROCESSORS --------------------
    @app.context_processor
    def inject_global_settings():
        """Inject global settings into all templates."""
        # Note: Rent settings are now per-teacher, so there's no global rent enabled flag
        # Templates should check rent settings for the specific teacher context
        return {
            'global_rent_enabled': False,  # Deprecated: rent is now per-teacher
            'turnstile_site_key': app.config.get('TURNSTILE_SITE_KEY'),
        }

    # inject_view_as_student_status — REMOVED (prohibited feature)

    @app.context_processor
    def inject_display_timezone():
        """Temporal Context layer: resolve display_timezone once per request (SPEC-TIME-001 / MAP-UI-002 §VII)."""
        try:
            from app.services.context_resolver import resolve_canonical_context
            from app.models import ClassEconomy
            ctx = resolve_canonical_context()
            if ctx and getattr(ctx, 'class_id', None):
                economy = db.session.get(ClassEconomy, ctx.class_id)
                if economy and economy.class_timezone:
                    return {'display_timezone': economy.class_timezone}
            return {'display_timezone': 'UTC'}
        except Exception:
            return {'display_timezone': 'UTC'}

    @app.context_processor
    def inject_feature_settings():
        """Inject feature settings into all templates."""
        try:
            # Imports are here to avoid circular dependencies
            from app.models import FeatureSettings
            from app.routes.student import get_feature_settings_for_student
            from app.services.context_resolver import ContextResolutionError
            try:
                return {'feature_settings': get_feature_settings_for_student()}
            except ContextResolutionError:
                # No class context is the normal state of a signed-out page,
                # a sysadmin page, or a teacher who has not picked a class;
                # the defaults are the right answer there, not a fallback.
                # The resolver logs the one anomalous cell itself.
                from app.models import ClassFeature
                return {'feature_settings': ClassFeature.defaults_dict()}
        except Exception as e:
            # This can happen during `flask db` commands before the table exists.
            # Fallback to defaults to avoid breaking CLI commands.
            app.logger.warning(f"Could not load feature settings, falling back to defaults: {e}")
            from app.models import ClassFeature
            return {'feature_settings': ClassFeature.defaults_dict()}

    @app.context_processor
    def inject_admin_feature_settings():
        """Inject class-scoped admin feature settings into all templates."""
        try:
            from app.auth import get_current_class_id, get_current_user
            from app.models import ClassFeature
            from app.routes.admin import get_admin_feature_settings_for_class_id

            current_user = get_current_user()
            current_class_id = get_current_class_id()
            if not current_user or not current_class_id:
                return {'admin_feature_settings': ClassFeature.defaults_dict()}

            from app.models import ClassEconomy
            class_row = ClassEconomy.query.filter_by(class_id=current_class_id).first()
            if not class_row or not class_row.teacher_user_id:
                return {'admin_feature_settings': ClassFeature.defaults_dict()}
            return {
                'admin_feature_settings': get_admin_feature_settings_for_class_id(
                    g.canonical_context,
                    class_id=current_class_id,
                )
            }
        except Exception as e:
            app.logger.warning(f"Could not load admin feature settings, falling back to defaults: {e}")
            from app.models import ClassFeature
            return {'admin_feature_settings': ClassFeature.defaults_dict()}

    @app.context_processor
    def inject_student_layout_view():
        """Build StudentLayoutContextView for layout_student.html (Phase 6 identity wiring)."""
        try:
            from app.auth import get_current_seat, get_current_user
            from app.services.context_resolver import resolve_canonical_context
            from app.services.identity.builders import build_student_layout_context_view
            from app.utils.display_metadata import get_or_resolve_display_metadata


            current_seat_ctx = get_current_seat()
            current_user = get_current_user()
            if not current_seat_ctx or not current_user:
                return {
                    'student_layout_view': build_student_layout_context_view(
                        None,
                    ),
                    'available_classes': [],
                }

            context = resolve_canonical_context()
            if not context or not getattr(context, "class_id", None):
                return {
                    'student_layout_view': build_student_layout_context_view(
                        None,
                    ),
                    'available_classes': [],
                }

            display_metadata = get_or_resolve_display_metadata(context)
            if display_metadata is None:
                return {
                    'student_layout_view': build_student_layout_context_view(
                        None,
                    ),
                    'available_classes': [],
                }
            view = build_student_layout_context_view(
                display_metadata,
            )
            # Switcher must list EVERY class the student has claimed, not just
            # the active one. Sourcing it from the single current
            # display_metadata made the dropdown render exactly one option
            # (the class you're already on), so a multi-class student could
            # never switch -- confirmed live (2026-09-23): a student who had
            # genuinely claimed two classes saw only the current one in the
            # "Switch Class" list, with the other missing entirely. Same
            # defect already fixed on the teacher sidebar below; this is the
            # student-side twin, left unfixed until now.
            from app.routes.student import _get_identity_bound_seat_options
            from app.services.context_resolver import CanonicalContext

            available_classes = []
            for option in _get_identity_bound_seat_options(current_user.id):
                if option["class_id"] == context.class_id:
                    available_classes.append(display_metadata.to_available_class_option(is_current=True))
                    continue
                other_metadata = get_or_resolve_display_metadata(CanonicalContext(
                    user_id=current_user.id,
                    class_id=option["class_id"],
                    seat_id=option["seat_id"],
                    actor_role="student",
                ))
                if other_metadata is not None:
                    available_classes.append(other_metadata.to_available_class_option(is_current=False))

            return {
                'student_layout_view': view,
                'available_classes': available_classes,
                'current_seat': current_seat_ctx,
                'display_metadata': display_metadata,
            }
        except Exception as e:
            app.logger.warning(f"Could not load student layout view: {e}")
            from app.services.identity.builders import build_student_layout_context_view
            return {
                'student_layout_view': build_student_layout_context_view(None),
                'available_classes': [],
            }

    @app.context_processor
    def inject_admin_layout_view():
        """Build AdminLayoutContextView for layout_admin.html (Phase 6 identity wiring)."""
        try:
            from app.auth import get_current_user
            from app.services.context_resolver import resolve_canonical_context
            from app.services.identity.builders import build_admin_layout_context_view
            from app.utils.display_metadata import get_or_resolve_display_metadata
            from app.utils.display_name_session import get_admin_display_name_cache

            current_user = get_current_user()
            if not current_user or getattr(current_user.user_role, "value", current_user.user_role) != "teacher":
                return {
                    'admin_layout_view': build_admin_layout_context_view(None, None),
                    'admin_available_classes': [],
                }

            cached_name = get_admin_display_name_cache(user_id=current_user.id)

            context = resolve_canonical_context()
            if not context or not getattr(context, "class_id", None):
                view = build_admin_layout_context_view(
                    cached_name, None,
                )
                return {
                    'admin_layout_view': view,
                    'admin_available_classes': [],
                }

            display_metadata = get_or_resolve_display_metadata(context)
            class_context = display_metadata.to_class_context() if display_metadata else None

            # The teacher's display name is per-class: a distinct Seat +
            # IdentityProfile exists for each class. Resolve it strictly through
            # the canonical chain — class context -> seat_id -> IdentityProfile —
            # never from the user-scoped session cache (keyed only by user_id, it
            # bleeds the previous class's name across a switch). context.seat_id
            # is the teacher's seat in the CURRENT class, so its profile is
            # correct by construction.
            from app.models import IdentityProfile
            teacher_profile = (
                IdentityProfile.query.filter_by(seat_id=context.seat_id).first()
                if getattr(context, "seat_id", None)
                else None
            )
            resolved_teacher_name = teacher_profile.full_name if teacher_profile else ""

            view = build_admin_layout_context_view(
                resolved_teacher_name, class_context,
            )
            # Switcher must list EVERY class the teacher owns, not just the
            # active one. Sourcing it from the single current class_context made
            # the dropdown render exactly one option (the class you're already
            # on), so switching was impossible. Display-only metadata; read-only.
            from app.services.class_configuration_query_service import (
                get_all_classes_by_teacher,
            )
            available_classes = [
                {
                    'class_id': class_row.class_id,
                    'class_identifier': (
                        f"{class_row.display_name or class_row.join_code}"
                        f" — {class_row.section.strip()}"
                        if class_row.section and class_row.section.strip()
                        else (class_row.display_name or class_row.join_code)
                    ),
                    'is_current': class_row.class_id == context.class_id,
                }
                for class_row in get_all_classes_by_teacher(context.user_id)
            ]
            return {
                'admin_layout_view': view,
                'admin_available_classes': available_classes,
                'display_metadata': display_metadata,
            }
        except Exception as e:
            app.logger.warning(f"Could not load admin layout view: {e}")
            from app.services.identity.builders import build_admin_layout_context_view
            return {
                'admin_layout_view': build_admin_layout_context_view(None, None),
                'admin_available_classes': [],
            }

    @app.context_processor
    def inject_current_sysadmin():
        """Inject current system admin display name into all templates."""
        try:
            from app.auth import get_current_user
            from app.models import UserRole

            user = get_current_user()
            if user and getattr(user.user_role, "value", user.user_role) == UserRole.SYSADMIN.value:
                return {'current_sysadmin_display_name': user.get_display_username()}
            return {'current_sysadmin_display_name': None}
        except Exception as e:
            app.logger.warning(f"Could not load current system admin: {e}")
            return {'current_sysadmin_display_name': None}

    @app.context_processor
    def inject_docs_helpers():
        """Expose docs URL helpers to templates."""
        return {"docs_url_for": docs_url_for}

    # -------------------- REGISTER BLUEPRINTS --------------------
    from app.routes.main import main_bp
    from app.routes.api import api_bp
    from app.routes.system_admin import sysadmin_bp
    from app.routes.student import student_bp
    from app.routes.admin import admin_bp
    from app.routes.docs import docs_bp
    from app.routes.analytics import analytics_bp
    from app.routes.recovery import recovery_bp

    app.register_blueprint(main_bp)
    app.register_blueprint(api_bp)
    app.register_blueprint(sysadmin_bp)
    app.register_blueprint(student_bp)
    app.register_blueprint(admin_bp)
    from app.routes.configuration import configuration_bp
    app.register_blueprint(configuration_bp)
    app.register_blueprint(docs_bp)
    app.register_blueprint(analytics_bp)
    app.register_blueprint(recovery_bp)

    # Claim, credential setup and recovery setup require that nobody is signed in
    # (DOM-IDEN-005 §VII). Registered after validate_canonical_session_nonce, so a
    # revoked session has already been cleared when this decides.
    from app.routes.identity_establishment import refuse_authenticated_identity_establishment
    app.before_request(refuse_authenticated_identity_establishment)

    # Private Prometheus scrape surface.  It deliberately carries no CTH
    # session, tenant, or identity context and is useful only to a local or
    # explicitly private Prometheus network path.
    from time import perf_counter
    from app.observability import metrics_payload, record_request

    @app.get("/metrics")
    @limiter.exempt
    def prometheus_metrics():
        # Exempt from the per-client default limits: only a local scraper can
        # reach it, and a one-minute scrape alone exceeds "500 per day".
        from app.utils.ip_handler import is_host_local_request
        if not is_host_local_request():
            return "Not Found", 404
        return metrics_payload(), 200, {"Content-Type": "text/plain; version=0.0.4; charset=utf-8"}

    @app.before_request
    def start_observability_timer():
        g._observability_started_at = perf_counter()

    @app.after_request
    def record_observability_metrics(response):
        started = getattr(g, "_observability_started_at", None)
        if started is not None:
            record_request(
                endpoint=request.endpoint,
                method=request.method,
                status_code=response.status_code,
                elapsed_seconds=perf_counter() - started,
            )
        return response

    # -------------------- SECURITY HEADERS --------------------
    @app.after_request
    def set_security_headers(response):
        """
        Add security headers to all HTTP responses.

        These headers protect against common web vulnerabilities:
        - HSTS: Force HTTPS connections
        - X-Frame-Options: Prevent clickjacking
        - X-Content-Type-Options: Prevent MIME sniffing attacks
        - CSP: Mitigate XSS attacks
        - Referrer-Policy: Control referrer information leakage

        See: https://owasp.org/www-project-secure-headers/
        """
        # Skip for static files (already have caching headers)
        if request.path.startswith('/static/'):
            return response

        # Dynamic app responses carry per-user / per-class state (e.g. the
        # timezone-confirmation modal queue is baked into the rendered HTML).
        # With no directive, browsers heuristically cache these and replay a
        # stale page — which made server-side fixes appear "un-fixed" until a
        # manual cache clear. Force no-store so dynamic HTML is never cached.
        # (/static/ returns early above and keeps its long-lived caching.)
        response.headers['Cache-Control'] = 'no-store, no-cache, must-revalidate, max-age=0'
        response.headers['Pragma'] = 'no-cache'
        response.headers['Expires'] = '0'

        # Public embeddable pages
        # Only the office verification page is embeddable.
        is_embeddable = request.path.startswith('/verify/hallpass/')

        # HTTPS Enforcement (HSTS)
        # Forces browsers to use HTTPS for 1 year, including subdomains
        response.headers['Strict-Transport-Security'] = 'max-age=31536000; includeSubDomains'

        # Clickjacking Protection
        # Allow framing for public embeddable pages, restrict for everything else
        if not is_embeddable:
            response.headers['X-Frame-Options'] = 'SAMEORIGIN'

        # MIME Sniffing Protection
        # Prevents browsers from interpreting files as a different MIME type
        response.headers['X-Content-Type-Options'] = 'nosniff'

        # Referrer Policy
        # Only send full URL to same origin, origin only to other HTTPS sites
        # Sensitive flows may set a stricter route-specific policy.
        response.headers.setdefault('Referrer-Policy', 'strict-origin-when-cross-origin')

        # Content Security Policy (CSP)
        # Restricts resource loading to prevent XSS attacks
        # Adjusted for Google Fonts, Material Icons, Cloudflare Turnstile, jsdelivr CDN, Font Awesome, and Passwordless.dev
        passwordless_script_src = "https://cdn.passwordless.dev"
        passwordless_connect_src = "https://cdn.passwordless.dev https://v4.passwordless.dev"
        csp_directives = [
            "default-src 'self'",
            (
                "script-src 'self' 'unsafe-inline' 'unsafe-eval' "
                "https://challenges.cloudflare.com https://cdn.jsdelivr.net "
                "https://static.cloudflareinsights.com "
                f"{passwordless_script_src}"
            ),
            "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
            "font-src 'self' https://cdn.jsdelivr.net https://cdnjs.cloudflare.com",
            "img-src 'self' data: https:",
            (
                "connect-src 'self' https://challenges.cloudflare.com "
                "https://cdn.jsdelivr.net https://cdnjs.cloudflare.com "
                "https://static.cloudflareinsights.com "
                f"{passwordless_connect_src}"
            ),
            "frame-src https://challenges.cloudflare.com",
            "worker-src 'self' blob:",
            "base-uri 'self'",
            "form-action 'self'",
        ]

        # Allow embedding for public hall pass display pages
        if is_embeddable:
            csp_directives.append("frame-ancestors *")
        else:
            csp_directives.append("frame-ancestors 'self'")

        response.headers['Content-Security-Policy'] = "; ".join(csp_directives)

        # Permissions Policy (formerly Feature-Policy)
        # Disable browser features not needed by the application
        permissions = [
            "geolocation=()",
            "microphone=()",
            "camera=()",
            "payment=()",
            "usb=()",
            "magnetometer=()",
        ]
        response.headers['Permissions-Policy'] = ", ".join(permissions)

        return response

    # -------------------- CLI COMMANDS --------------------
    from app import cli_commands
    cli_commands.init_app(app)

    # -------------------- SCHEDULED TASKS --------------------
    # Deliberately NOT started here. Every process that imports ``app`` runs
    # create_app() -- each flask command, script, and the release's
    # ``flask db upgrade`` -- and each would otherwise start a second copy of
    # every scheduled job. The gunicorn post_worker_init hook
    # (gunicorn.conf.py) starts it, behind a PostgreSQL advisory lock
    # (app/scheduler_ownership.py).

    return app


# Create a default application instance for import convenience.
app = create_app()

# Re-export commonly used objects for convenience.
from app.extensions import db  # noqa: E402
from app.models import AttendanceSession, Transaction  # noqa: E402

__all__ = [
    "app",
    "create_app",
    "db",
    "AttendanceSession",
    "Transaction",
]
