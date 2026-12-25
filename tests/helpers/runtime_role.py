"""Run the application under a restricted runtime database role, as production does.

Production and self-hosting run the app as a role that owns nothing, has no
BYPASSRLS and holds only reviewed grants (docs/self-hosting/recovery.md, the
fresh-install permission setup). The test database is built by the test owner
role; every application connection then switches to RUNTIME_ROLE, so privileges
and row-level security apply to the code under test exactly as in production.

Only the harness's own schema work (migrations, template cloning) and tests that
explicitly ask for ``owner_connection`` run as the owner.
"""
from __future__ import annotations

from contextlib import contextmanager

import sqlalchemy as sa
from sqlalchemy import event

RUNTIME_ROLE = "cth_test_runtime"
RUNTIME_PASSWORD = "cth-test-runtime"

# The reviewed runtime grants. Keep in step with infra/self-hosting/host.py and the
# production one-time grant block in SOP-DEP-002.
REVIEWED_GRANTS = (
    "GRANT USAGE ON SCHEMA public TO {role}",
    "GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}",
    "REVOKE INSERT, UPDATE, DELETE ON public.alembic_version FROM {role}",
    "REVOKE UPDATE, DELETE ON public.audit_events FROM {role}",
    "GRANT SELECT, USAGE ON ALL SEQUENCES IN SCHEMA public TO {role}",
    "GRANT EXECUTE ON FUNCTION public.cth_class_id_for_join_code(text) TO {role}",
)

_STATE = {"enabled": False, "default_class": None, "observer": True}


def ensure_runtime_role(conn) -> None:
    """Create the runtime role once per cluster (cluster-wide, so clones share it)."""
    exists = conn.execute(sa.text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": RUNTIME_ROLE}).first()
    if not exists:
        conn.execute(sa.text(
            f"CREATE ROLE {RUNTIME_ROLE} LOGIN PASSWORD '{RUNTIME_PASSWORD}' "
            "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS"
        ))


def apply_reviewed_grants(conn) -> None:
    """Grant the runtime role the reviewed privileges on the freshly migrated schema."""
    conn.execute(sa.text("REVOKE CREATE ON SCHEMA public FROM PUBLIC"))
    for statement in REVIEWED_GRANTS:
        conn.execute(sa.text(statement.format(role=RUNTIME_ROLE)))


def install(engine) -> None:
    """Switch every new application connection to the runtime role while enabled."""

    @event.listens_for(engine, "connect")
    def _as_runtime_role(dbapi_connection, connection_record):
        if not _STATE["enabled"]:
            return
        previous = dbapi_connection.autocommit
        dbapi_connection.autocommit = True
        try:
            with dbapi_connection.cursor() as cursor:
                cursor.execute(f"SET ROLE {RUNTIME_ROLE}")
        finally:
            dbapi_connection.autocommit = previous


def enable() -> None:
    _STATE["enabled"] = True


@contextmanager
def as_owner():
    """Harness-only: new connections stay the owner (schema builds and DDL fixtures)."""
    previous = _STATE["enabled"]
    _STATE["enabled"] = False
    try:
        yield
    finally:
        _STATE["enabled"] = previous


_OWNER_ENGINE = {}


def owner_engine():
    """Harness-only: an engine that stays the schema owner, for tests that act as a
    privileged database actor on purpose (DDL, trigger bypass, impossible rows)."""
    import os

    from sqlalchemy.pool import NullPool

    url = os.environ["TEST_DATABASE_URL"]
    if url not in _OWNER_ENGINE:
        _OWNER_ENGINE[url] = sa.create_engine(url, poolclass=NullPool)
    return _OWNER_ENGINE[url]


def runtime_login_url(test_db_url: str) -> str:
    """A URL that logs in as the runtime role itself (no SET ROLE), for the acceptance tests."""
    url = sa.engine.make_url(test_db_url).set(username=RUNTIME_ROLE, password=RUNTIME_PASSWORD)
    return url.render_as_string(hide_password=False)


# --------------------------------------------------------------------------- #
# Test-body default class                                                     #
# --------------------------------------------------------------------------- #
# Code a test runs outside any request or job (arrange, direct domain calls,
# assertions) is the test observing and arranging, not a request. Until that code
# sets a context itself, its transactions read every class (as the operator's
# system scope does) and write in the class of the classroom the test provisioned
# most recently (or logged in to): system scope never widens writes, so a write
# to another class still needs app.rls.class_context. Requests never use this
# default (rls.begin_request marks them), and jobs enter system scope themselves,
# exactly as in production. Before any classroom is provisioned, test-body code
# reads every class and writes none. tests/test_rls_*.py turn this off
# (disable_observer) to test enforcement itself.


def set_default_class(class_id) -> None:
    _STATE["default_class"] = class_id


def clear_default_class() -> None:
    _STATE["default_class"] = None


def disable_observer() -> None:
    """For tests of enforcement itself: test-body code gets no default at all."""
    _STATE["observer"] = False


def reset_observer() -> None:
    _STATE["observer"] = True


def _wants_default(session) -> bool:
    from app import rls

    if not _STATE.get("observer", True) or rls.in_request(session):
        return False
    values = session.info.get(rls._INFO_KEY) or {}
    return not (values.get(rls.CLASS_ID) or values.get(rls.SCOPE))


def _apply_default(connection) -> None:
    # Only the application's own sessions; a test that logs in as the runtime role
    # itself (runtime_login_url) gets exactly the settings it makes.
    if connection.dialect.name == "postgresql" and connection.engine.url.username != RUNTIME_ROLE:
        connection.execute(sa.text("SELECT set_config('app.class_id', :c, true),"
                                   " set_config('app.rls_scope', 'system', true)"),
                           {"c": _STATE["default_class"] or ""})


def install_default_class(session_class) -> None:
    from app import rls

    @event.listens_for(session_class, "after_begin")
    def _default_class(session, transaction, connection):
        if _wants_default(session):
            _apply_default(connection)

    # A context cleared inside an open transaction (a request ending, a class block
    # leaving) falls back to the default at once, as a new transaction would.
    def _with_default(original):
        def wrapper(session, *args, **kwargs):
            result = original(session, *args, **kwargs)
            real = rls._real_session(session)
            if real.in_transaction() and _wants_default(real):
                _apply_default(real.connection())
            return result
        return wrapper

    rls._set = _with_default(rls._set)
    rls.reset = _with_default(rls.reset)


def install_core_default(engine) -> None:
    """Test code that opens its own Core connection on the application's engine (a
    lock holder or probe standing in for another request) gets the test-body
    default too. The application's sessions set their own context on top of it at
    every transaction start (app/rls.py), so this reaches only those connections."""

    @event.listens_for(engine, "begin")
    def _core_default(connection):
        if not _STATE.get("observer", True) or connection.engine.url.username == RUNTIME_ROLE:
            return
        with connection.connection.cursor() as cursor:
            cursor.execute("SELECT set_config('app.class_id', %s, true),"
                           " set_config('app.rls_scope', 'system', true)",
                           (_STATE["default_class"] or "",))


def acts_in_class(helper):
    """A canonical setup helper that names a class acts inside that class, as the
    teacher's or student's request there would (app/rls.py)."""
    import functools
    import inspect

    signature = inspect.signature(helper)

    @functools.wraps(helper)
    def wrapper(*args, **kwargs):
        from app import rls
        from app.extensions import db

        class_id = signature.bind_partial(*args, **kwargs).arguments.get("class_id")
        if not class_id:
            return helper(*args, **kwargs)
        with rls.class_context(db.session, class_id):
            return helper(*args, **kwargs)

    return wrapper
