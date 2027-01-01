"""DOM-IDEN-006 §VIII step 1: the session carries the sign-in nonce, and the server names the user.

The authenticated cookie holds no ``users.id`` and no ``class_id`` (FEAT-IDEN-009 §A).
"""

from __future__ import annotations

import json
from contextlib import contextmanager

import pytest
from sqlalchemy import event

from app import db
from app.feats.base import FEATContext
from app.models import User
from app.services.context_resolver import BoundaryContext, resolve_canonical_context
from app.utils.user_ids import session_user_id
from tests.dom.interpretation.helpers import create_sysadmin
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_student, login_teacher
from tests.helpers.classroom_initializer import initialize, initialize_as_student, initialize_as_teacher
from tests.helpers.operation_routes import login_sysadmin
from tests.helpers.passkey import HELD_SEED, give_totp_seed

RETIRED_KEYS = ("user_id", "class_id", "teacher_display_name_cache")
DASHBOARDS = {"student": "/student/dashboard", "teacher": "/admin/", "sysadmin": "/sysadmin/dashboard"}


def _cookie(client, app) -> dict:
    """The session as the browser holds it: the signed cookie, decoded."""
    value = client.get_cookie(app.config["SESSION_COOKIE_NAME"]).value
    return app.session_interface.get_signing_serializer(app).loads(value)


def _sign_in(role, client, app):
    """Signs in through the production route; returns the users.id and the ids the cookie must not hold."""
    if role == "student":
        classroom, student = initialize_as_student("chemistry_p1", client, app)
        return student.user.id, [student.user.id, classroom.class_id, classroom.teacher_user.id]
    if role == "teacher":
        classroom = initialize_as_teacher("chemistry_p1", client, app)
        return classroom.teacher_user.id, [classroom.teacher_user.id, classroom.class_id]
    sysadmin = create_sysadmin("nonce_operator")
    give_totp_seed(sysadmin.id)
    db.session.commit()
    login_sysadmin(client, username="nonce_operator", totp_secret=HELD_SEED)
    return sysadmin.id, [sysadmin.id]


def _context_for(app, data, path):
    """The context the real request boundary establishes for this cookie content."""
    from flask import session
    with app.test_request_context(path):
        session.update(data)
        app.preprocess_request()
        return resolve_canonical_context(require_class=False)


def _signed_out(client, role):
    response = client.get(DASHBOARDS[role])
    return response.status_code == 302 and "login" in response.headers["Location"]


@contextmanager
def _statements():
    seen = []

    def record(_conn, _cursor, statement, parameters, _context, _many):
        seen.append((statement, parameters))

    event.listen(db.engine, "before_cursor_execute", record)
    try:
        yield seen
    finally:
        event.remove(db.engine, "before_cursor_execute", record)


@pytest.mark.parametrize("role", DASHBOARDS)
def test_DOM_IDEN_006__signed_in_cookie_holds_no_internal_identity(client, app, role):
    _, forbidden = _sign_in(role, client, app)
    assert client.get(DASHBOARDS[role]).status_code == 200
    data = _cookie(client, app)
    assert data["current_session_nonce"]
    assert not set(RETIRED_KEYS) & set(data)
    serialized = json.dumps(data, default=str)
    for value in forbidden:
        assert value not in serialized


@pytest.mark.parametrize("role", DASHBOARDS)
def test_DOM_IDEN_006__cookie_from_before_the_change_stays_signed_in(client, app, role):
    user_id, _ = _sign_in(role, client, app)
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        sess["class_id"] = "stale-class"
        sess["teacher_display_name_cache"] = {user_id: "Teacher"}

    assert client.get(DASHBOARDS[role]).status_code == 200
    assert not set(RETIRED_KEYS) & set(_cookie(client, app))


def test_DOM_IDEN_006__principal_and_class_come_from_the_server_not_the_cookie(client, app):
    other = initialize("ap_csp_p3", app)
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    data = _cookie(client, app) | {"user_id": other.students[0].user.id, "class_id": other.class_id}

    context = _context_for(app, data, "/student/dashboard")

    assert (context.user_id, context.class_id, context.seat_id) == (
        student.user.id, classroom.class_id, student.seat.id)


def test_DOM_IDEN_006__sysadmin_holds_no_class_context(client, app):
    user_id, _ = _sign_in("sysadmin", client, app)

    context = _context_for(app, _cookie(client, app), "/sysadmin/dashboard")

    assert isinstance(context, BoundaryContext)
    assert (context.user_id, context.actor_role) == (user_id, "sysadmin")


@pytest.mark.parametrize("nonce", [None, "not-this-sign-in", "", 12345])
def test_DOM_IDEN_006__a_users_id_without_the_nonce_signs_nobody_in(client, app, nonce):
    user_id, _ = _sign_in("teacher", client, app)
    with client.session_transaction() as sess:
        sess["user_id"] = user_id
        if nonce is None:
            sess.pop("current_session_nonce")
        else:
            sess["current_session_nonce"] = nonce

    assert _signed_out(client, "teacher")


def test_DOM_IDEN_006__a_nonce_held_by_two_users_is_nobody(client, app):
    classroom, student = initialize_as_student("chemistry_p1", client, app)
    nonce = _cookie(client, app)["current_session_nonce"]
    with FEATContext("FEAT-IDEN-001", idempotency_key="test:shared-nonce"):
        db.session.get(User, classroom.teacher_user.id).current_session_nonce = nonce
        db.session.flush()
    db.session.commit()

    with app.test_request_context("/"):
        assert session_user_id({"current_session_nonce": nonce}) is None
    assert _signed_out(client, "student")


@pytest.mark.parametrize("role, revocation", [
    (role, how) for role in ("student", "teacher")
    for how in ("sign_out", "new_sign_in", "expiry")
])
def test_DOM_IDEN_006__a_revoked_or_expired_cookie_is_signed_out(client, app, role, revocation):
    if role == "student":
        _, who = initialize_as_student("chemistry_p1", client, app)
        login, logout = login_student, "/student/logout"
    else:
        who = initialize_as_teacher("chemistry_p1", client, app)
        login, logout = login_teacher, "/admin/logout"
    old = _cookie(client, app)
    replay = app.test_client()
    with replay.session_transaction() as sess:
        sess.update(old)
    assert replay.get(DASHBOARDS[role]).status_code == 200

    if revocation == "sign_out":
        assert client.post(logout).status_code == 302
    elif revocation == "new_sign_in":
        login(app.test_client(), who)
    later = temporal.shifted(temporal.now(), hours=2 if revocation == "expiry" else 0)

    with temporal.pinned_clock(later):
        assert _signed_out(replay, role)


@pytest.mark.parametrize("role", DASHBOARDS)
def test_DOM_IDEN_006__one_principal_lookup_per_request_and_it_feeds_rls(client, app, role):
    user_id, forbidden = _sign_in(role, client, app)
    # A student's tenant is the teacher who owns the class in context.
    tenant = forbidden[2] if role == "student" else user_id
    db.session.commit()

    with _statements() as seen:
        assert client.get(DASHBOARDS[role]).status_code == 200

    lookups = [s for s, _ in seen if "users.current_session_nonce = " in s]
    assert len(lookups) == 1
    assert [p["user_id"] for s, p in seen if "app.current_user_id" in s][:1] == [tenant]
