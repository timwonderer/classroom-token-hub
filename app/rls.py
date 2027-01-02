"""Database-enforced class isolation: the transaction-local settings RLS reads.

PostgreSQL row-level security policies (migration ``a7c3e1f9b2d4``) compare each
row's class with ``current_setting('app.class_id', true)``. This module keeps the
values for the current unit of work on the SQLAlchemy session and applies them
with ``set_config(..., true)`` at the start of every transaction, so they reach
FEAT transactions, the trace writer's own session and scheduled jobs, and end
with the transaction that carried them. Nothing persists on a pooled connection.

Settings:
  app.class_id               the active class (the tenant)
  app.user_id                a signed-in user, set only after the session check
  app.class_directory_user   whose classes may be listed while no class is active
  app.rls_scope              'system' only inside ``system_scope``

The values live in ``session.info``. Flask-SQLAlchemy gives each application
context its own session, and every request and job runs in its own application
context, so values do not cross requests or jobs. ``reset`` clears them at the
request boundary as well.

RLS supplements the application's own class checks; it never replaces them.
"""
from __future__ import annotations

import logging
from contextlib import contextmanager
from enum import Enum

from sqlalchemy import event, text
from sqlalchemy.orm import Session, scoped_session

CLASS_ID = "app.class_id"
USER_ID = "app.user_id"
DIRECTORY_USER = "app.class_directory_user"
SCOPE = "app.rls_scope"
SETTINGS = (CLASS_ID, USER_ID, DIRECTORY_USER, SCOPE)

_INFO_KEY = "cth_rls"

logger = logging.getLogger(__name__)


class SystemOperation(str, Enum):
    """The only operations that may enter system scope (SPEC: RLS plan §3.6).

    The value names the operation for logs; it never comes from request data.
    """

    SCHEDULED_JOB = "scheduled_job"
    SYSADMIN = "sysadmin"
    TEACHER_RECOVERY = "teacher_recovery"
    AUDIT_VERIFICATION = "audit_verification"
    ACCOUNT_DELETION = "account_deletion"


class RLSContextError(RuntimeError):
    """A context block was left in a different transaction state than it began in."""


def _values(session) -> dict:
    return session.info.setdefault(_INFO_KEY, {})


def _real_session(session):
    # db.session is a scoped_session proxy; the event and info live on the Session.
    return session() if isinstance(session, scoped_session) else session


def _apply(connection, values: dict) -> None:
    if connection.dialect.name != "postgresql":
        return
    connection.execute(
        text(
            "SELECT set_config('app.class_id', :class_id, true),"
            " set_config('app.user_id', :user_id, true),"
            " set_config('app.class_directory_user', :directory_user, true),"
            " set_config('app.rls_scope', :scope, true)"
        ),
        {
            "class_id": values.get(CLASS_ID) or "",
            "user_id": values.get(USER_ID) or "",
            "directory_user": values.get(DIRECTORY_USER) or "",
            "scope": values.get(SCOPE) or "",
        },
    )


@event.listens_for(Session, "after_begin")
def _apply_on_begin(session, transaction, connection):
    """Every transaction starts with the unit of work's current settings."""
    _apply(connection, session.info.get(_INFO_KEY) or {})


def _set(session, name: str, value) -> None:
    session = _real_session(session)
    values = _values(session)
    values[name] = str(value) if value is not None else None
    if session.in_transaction():
        # Take effect inside the open transaction at once, not only at the next one.
        _apply(session.connection(), values)


def current(session, name: str):
    return (_real_session(session).info.get(_INFO_KEY) or {}).get(name)


def reset(session) -> None:
    """Forget every setting (request start and end). The open transaction keeps its own
    values until it ends; callers reset at a boundary where none is open."""
    session = _real_session(session)
    _values(session).clear()
    if session.in_transaction():
        _apply(session.connection(), {})


_REQUEST_KEY = "cth_rls_request"


def begin_request(session) -> None:
    """A request starts: no class, user or scope until the request establishes them."""
    _real_session(session).info[_REQUEST_KEY] = True
    reset(session)


def end_request(session) -> None:
    """A request ends: forget its settings. Its session is removed with its application
    context in production; tests that keep one session across requests rely on this."""
    session = _real_session(session)
    session.info.pop(_REQUEST_KEY, None)
    reset(session)


def in_request(session) -> bool:
    return bool(_real_session(session).info.get(_REQUEST_KEY))


def set_class_context(session, class_id) -> None:
    """Make ``class_id`` the active class. ``None`` returns to discovery (no class)."""
    _set(session, CLASS_ID, class_id)


def set_signed_in_user(session, user_id, *, is_teacher: bool = False) -> None:
    """Record a user whose session or credential has just been checked.

    Only a teacher may list their own classes while no class is active. Any other
    user replaces a directory user an earlier check set in this request."""
    _set(session, USER_ID, user_id)
    _set(session, DIRECTORY_USER, user_id if is_teacher else None)


def set_directory_user(session, user_id) -> None:
    """Allow listing ``user_id``'s classes (metadata only) while no class is active.

    Used by the hall pass verification page after its capability token resolves to a
    teacher. It is not a signed-in session and grants no seat or student access.
    """
    _set(session, DIRECTORY_USER, user_id)


def _savepoint(session):
    return session.get_nested_transaction()


@contextmanager
def _scoped(session, name: str, value):
    session = _real_session(session)
    values = _values(session)
    previous = values.get(name)
    entered_under = _savepoint(session)
    try:
        _set(session, name, value)
        yield
    except BaseException:
        # The block (or setting the value on entry) failed. Restore the previous value in memory and, if the
        # transaction can still run statements, in the database too. A transaction
        # that can't is aborted, and its rollback clears the setting anyway.
        values[name] = previous
        try:
            _set(session, name, previous)
        except Exception:  # the transaction is aborted; its rollback clears the setting
            logger.debug("RLS setting not restored on an aborted transaction", exc_info=True)
        raise
    # Changes made inside the block belong to its context: write them now, before the
    # previous context returns, or a later flush would run them under the wrong class.
    if session.new or session.dirty or session.deleted:
        try:
            session.flush()
        except BaseException:
            values[name] = previous
            raise
    # A setting changed inside a savepoint that is later rolled back returns to its
    # earlier value, so leaving under another savepoint than the one this block began
    # in could bring the inner value back. Refuse it.
    if _savepoint(session) is not entered_under:
        values[name] = previous
        raise RLSContextError(f"{name} block left under a different savepoint than it began in")
    _set(session, name, previous)


@contextmanager
def class_context(session, class_id):
    """Work in ``class_id`` (or in discovery with ``None``), then restore the previous class
    on the open transaction as well as in memory.

    Inside a class block, system scope is suspended: per-class work in a scheduled
    job or other system operation reads and writes exactly as a request in that
    class would, and the scope returns when the block ends.
    """
    with _scoped(session, SCOPE, None), _scoped(session, CLASS_ID, class_id):
        yield


@contextmanager
def system_scope(session, operation: SystemOperation):
    """Cross-class reads for an authorized operational path (RLS plan §3.6).

    Writes to class data still need an active class; this scope never widens writes.
    Entry points are frozen by tests/guards/rls_system_scope_call_sites.py.
    """
    if not isinstance(operation, SystemOperation):
        raise TypeError("system_scope requires a SystemOperation")
    if current(session, SCOPE):
        # Already inside an authorized system operation: nothing to widen.
        yield
        return
    with _scoped(session, SCOPE, "system"):
        yield


def class_id_for_public_id(session, class_public_id: str):
    """Class id for a class public id, through the second SECURITY DEFINER lookup.

    For the account setup flow, whose session keeps only public references
    (DOM-IDEN-006): the claim resolved the class through its join code, and setup
    finds it again here with no class active. It returns an id and grants no rows;
    the caller still makes that class active before reading its data."""
    session = _real_session(session)
    if session.get_bind().dialect.name != "postgresql":
        from app.models import ClassEconomy

        row = session.query(ClassEconomy.class_id).filter_by(class_public_id=class_public_id).first()
        return row[0] if row else None
    return session.execute(
        text("SELECT public.cth_class_id_for_public_id(:ref)"), {"ref": class_public_id}
    ).scalar()


def class_id_for_join_code(session, join_code: str):
    """Class id for a join code, through the one SECURITY DEFINER lookup (RLS plan §3.4)."""
    session = _real_session(session)
    if session.get_bind().dialect.name != "postgresql":
        from app.models import ClassEconomy

        row = session.query(ClassEconomy.class_id).filter_by(join_code=join_code).first()
        return row[0] if row else None
    return session.execute(
        text("SELECT public.cth_class_id_for_join_code(:code)"), {"code": join_code}
    ).scalar()
