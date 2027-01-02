"""DOM-IDEN-006 §IX: one canonical context per request, and stale-tab class assertions.

The race tests force a class switch from "a second tab" to commit right after the
request's first context resolution.
"""

from __future__ import annotations

import re
import threading

import pytest
from sqlalchemy import event, text

from app import app as flask_app
from app.extensions import db
from app.feats.base import FEATContext
from app.models import ClassEconomy, PayrollEvent, Transaction, User
from app.routes.admin import _class_delete_confirmation_phrase
from app.services import context_resolver
from tests.dom.identity.helpers import valid_destruction_gate
from tests.dom.operation.test_sysadmin_grafana_auth import _create_sysadmin_via_cli
from tests.helpers import temporal
from tests.helpers.canonical_classroom import login_teacher, provision_classroom
from tests.helpers.classroom_initializer import initialize_as_student, initialize_as_teacher
from tests.helpers.operation_routes import login_sysadmin
from tests.helpers.class_request import class_request, public_class_id
from tests.helpers.destruction import manual_proof

XHR = {"X-Requested-With": "XMLHttpRequest"}
MISMATCH = "CLASS_ASSERTION_MISMATCH"


# Alice's two classes with every feature on, each enabled and configured on the real pages.
_PAYROLL_CLASSES = pytest.mark.preset_classroom("chemistry_p1", "ap_csp_p3")


def _two_classes(client, app):
    a = initialize_as_teacher("chemistry_p1", client, app)
    b = provision_classroom("ap_csp_p3")
    # Finished, unpaid work in both classes: a payroll run landing in either one pays.
    for classroom in (a, b):
        seat_id = classroom.students[0].seat.id
        for hours, url, extra in ((-2, "/admin/tap-in-students", {}), (-1, "/admin/tap-out-students", {"reason": "done"})):
            with temporal.pinned_clock(temporal.shifted(temporal.now(), hours=hours)):
                login_teacher(client, classroom)
                response = class_request(client, classroom.class_id).post(url, json={"seat_ids": [seat_id], **extra})
                assert response.status_code == 200, response.data
    login_teacher(client, a)
    db.session.commit()
    return a.class_id, b.class_id, a


def _switch_from_second_tab(client, class_public_id):
    """Takes the public id: resolving it here would query inside the request under test."""
    cookie = client.get_cookie("session").value
    out = {}

    def run():
        other = flask_app.test_client()
        other.set_cookie("session", cookie)
        out["status"] = other.post("/admin/current-class", json={"class_public_id": class_public_id}).status_code

    thread = threading.Thread(target=run)
    thread.start()
    thread.join(20)
    assert out == {"status": 200}


def _switch_after_first_resolution(monkeypatch, client, class_id):
    """Switch class from the second tab right after the request boundary resolved.

    Hooked on the request trace's observation, which the boundary hook calls
    immediately after resolving and before any decorator or handler runs. It is
    not part of context resolution, so the hook holds whether or not the code
    under test resolves once.
    """
    from app.services import tlcp

    class_public_id = public_class_id(class_id)
    original = tlcp.observe_request
    fired = []

    def observe(*args, **kwargs):
        result = original(*args, **kwargs)
        if not fired:
            fired.append(True)
            _switch_from_second_tab(client, class_public_id)
        return result

    db.session.commit()
    monkeypatch.setattr(tlcp, "observe_request", observe)


def _trace_class(response):
    db.session.rollback()
    return db.session.execute(
        text("select class_id from actor_request_trace where request_id = :r"),
        {"r": response.headers["X-Request-Id"]},
    ).scalar_one()


def _payroll_rows(class_id):
    db.session.rollback()
    return (
        PayrollEvent.query.filter_by(class_id=class_id).count(),
        Transaction.query.filter_by(class_id=class_id).count(),
    )


def _engine_versions(class_id):
    db.session.rollback()
    return db.session.execute(
        text("select count(*) from economic_engine where class_id = :c"), {"c": class_id}
    ).scalar()


def _page_class(client, path="/admin/payroll"):
    """The class a freshly rendered page will assert."""
    page = client.get(path)
    assert page.status_code == 200
    return re.search(r'name="rendered-class-id" content="([^"]*)"', page.get_data(as_text=True)).group(1)


@_PAYROLL_CLASSES
def test_DOM_IDEN_006__race_settings_write_stays_on_one_class(client, app, monkeypatch, tlcp_trace_enabled):
    a_id, b_id, _ = _two_classes(client, app)
    before = _engine_versions(a_id), _engine_versions(b_id)

    _switch_after_first_resolution(monkeypatch, client, b_id)
    response = class_request(client, a_id).post("/admin/banking/settings", data={
        "class_id": a_id, "interest_apy": "7", "interest_payout_frequency": "weekly",
        "interest_calculation_type": "simple",
    })

    assert response.status_code == 302
    assert (_engine_versions(a_id), _engine_versions(b_id)) == (before[0] + 1, before[1])
    assert _trace_class(response) == a_id


@_PAYROLL_CLASSES
def test_DOM_IDEN_006__race_run_payroll_pays_the_traced_class(client, app, monkeypatch, tlcp_trace_enabled):
    a_id, b_id, _ = _two_classes(client, app)
    before_a, before_b = _payroll_rows(a_id), _payroll_rows(b_id)

    _switch_after_first_resolution(monkeypatch, client, b_id)
    response = class_request(client, a_id).post("/admin/run_payroll", json={}, headers=XHR)

    assert response.status_code == 200, response.data
    assert _payroll_rows(b_id) == before_b
    assert _payroll_rows(a_id)[0] > before_a[0]
    assert _trace_class(response) == a_id


@_PAYROLL_CLASSES
def test_DOM_IDEN_006__stale_tab_run_payroll_is_refused(client, app):
    a_id, b_id, _ = _two_classes(client, app)
    rendered = _page_class(client)  # page rendered for A
    assert rendered == public_class_id(a_id)
    _switch_from_second_tab(client, public_class_id(b_id))
    before = _payroll_rows(a_id), _payroll_rows(b_id)

    response = class_request(client, rendered).post("/admin/run_payroll", json={}, headers=XHR)

    assert response.status_code == 409, response.data
    assert response.get_json()["code"] == MISMATCH
    assert (_payroll_rows(a_id), _payroll_rows(b_id)) == before


@_PAYROLL_CLASSES
def test_DOM_IDEN_006__stale_tab_manual_payment_is_refused(client, app):
    a_id, b_id, a = _two_classes(client, app)
    page = client.get("/admin/payroll").get_data(as_text=True)
    assert f'name="intended_class_id" value="{public_class_id(a_id)}"' in page
    _switch_from_second_tab(client, public_class_id(b_id))
    before = _payroll_rows(a_id), _payroll_rows(b_id)

    response = client.post("/admin/payroll/manual-payment", headers=XHR, data={
        "intended_class_id": public_class_id(a_id), "description": "Bonus", "amount": "5", "account_type": "checking",
        "payment_type": "deposit", "student_ids": [a.students[0].seat.public_id],
    })

    assert response.status_code == 409
    assert response.get_json()["code"] == MISMATCH
    assert (_payroll_rows(a_id), _payroll_rows(b_id)) == before


@_PAYROLL_CLASSES
def test_DOM_IDEN_006__control_run_payroll_on_active_class(client, app):
    a_id, b_id, _ = _two_classes(client, app)
    before_a, before_b = _payroll_rows(a_id), _payroll_rows(b_id)

    response = class_request(client, _page_class(client)).post("/admin/run_payroll", json={}, headers=XHR)

    assert response.status_code == 200, response.data
    assert _payroll_rows(a_id)[0] > before_a[0]
    assert _payroll_rows(b_id) == before_b


def test_DOM_IDEN_006__control_class_selection_succeeds(client, app):
    a = initialize_as_teacher("chemistry_p1", client, app)

    assert client.post("/admin/current-class", json={"class_public_id": public_class_id(a.class_id)}).status_code == 200


def test_DOM_IDEN_006__control_classless_teacher_is_sent_to_onboarding(client, app):
    provision_classroom("ap_csp_p3")  # the class that survives, so the account does too
    a = initialize_as_teacher("chemistry_p1", client, app)
    deleted = class_request(client, a.class_id).post("/admin/join-code/delete", json={**manual_proof(client, "class"), **valid_destruction_gate(
        _class_delete_confirmation_phrase(db.session.get(ClassEconomy, a.class_id)))})
    assert deleted.status_code == 200, deleted.data
    db.session.expire_all()
    user = db.session.get(User, a.teacher_user_id)
    assert (user.last_active_class_id, user.last_active_seat_id) == (None, None)

    assert client.get("/admin/onboarding/status").status_code == 200
    gated = client.get("/admin/payroll")
    assert gated.status_code == 302 and "/admin/onboarding" in gated.headers["Location"]


def test_DOM_IDEN_006__control_sign_out_ends_the_session(client, app):
    initialize_as_teacher("chemistry_p1", client, app)

    assert client.post("/admin/logout").status_code == 302
    assert client.get("/admin/onboarding/status", headers=XHR).status_code == 401
    assert client.get("/admin/login").status_code == 200


def test_DOM_IDEN_006__control_student_reaches_own_dashboard_only(client, app):
    initialize_as_student("chemistry_p1", client, app)
    db.session.commit()

    assert client.get("/student/dashboard").status_code == 200
    assert client.get("/sysadmin/dashboard").status_code == 302


def test_DOM_IDEN_006__control_sysadmin_reaches_own_dashboard_only(client, app):
    _, secret = _create_sysadmin_via_cli("one_context")
    console = flask_app.test_client()
    assert login_sysadmin(console, username="one_context", totp_secret=secret).status_code == 200
    db.session.commit()

    assert console.get("/sysadmin/dashboard").status_code == 200
    assert console.get("/admin/payroll").status_code == 302


def test_DOM_IDEN_006__request_without_established_context_fails_closed(client, app):
    """A consumer never resolves for itself: no boundary outcome, no context."""
    from flask import session

    classroom = initialize_as_teacher("chemistry_p1", client, app)
    with client.session_transaction() as sess:
        snapshot = dict(sess)
    with app.test_request_context("/"):
        session.update(snapshot)  # a valid sign-in, but the boundary did not run
        with pytest.raises(context_resolver.ContextNotEstablished):
            context_resolver.resolve_canonical_context()
        context_resolver.establish_request_context()
        assert context_resolver.resolve_canonical_context().class_id == classroom.class_id
    assert not hasattr(context_resolver, "request_context")


@pytest.mark.preset_classroom("chemistry_p1")
def test_DOM_IDEN_006__each_request_resolves_exactly_once(client, app, monkeypatch):
    """§IX: one resolution per request, whatever the principal and however many consumers."""
    a = initialize_as_teacher("chemistry_p1", client, app)
    calls = []
    original = context_resolver._resolve

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(context_resolver, "_resolve", counted)

    def resolutions(make_request):
        calls.clear()
        make_request()
        return len(calls)

    assert resolutions(lambda: client.get("/admin/payroll")) == 1
    assert resolutions(lambda: client.get("/admin/students")) == 1
    assert resolutions(lambda: class_request(client, a.class_id).post("/admin/run_payroll", json={}, headers=XHR)) == 1
    assert resolutions(lambda: flask_app.test_client().get("/admin/login")) == 1

    student_client = flask_app.test_client()
    from tests.helpers.canonical_classroom import login_student
    login_student(student_client, a.students[0])
    db.session.commit()
    assert resolutions(lambda: student_client.get("/student/dashboard")) == 1


def test_DOM_IDEN_006__current_seat_is_the_seat_the_context_names(client, app):
    from app.auth import get_current_seat
    from app.services.context_resolver import CanonicalContext

    from flask import session

    a = initialize_as_teacher("chemistry_p1", client, app)
    with client.session_transaction() as sess:
        snapshot = dict(sess)
    with app.test_request_context("/"):
        session.update(snapshot)
        context_resolver.establish_request_context()
        own = context_resolver.resolve_canonical_context()
    assert isinstance(own, CanonicalContext)

    assert get_current_seat(own).id == a.teacher_seat.id


def test_DOM_IDEN_006__seat_pointer_into_another_class_is_refused(client, app):
    """Deliberately invalid input (SPEC-TEST-001 §XI.C), owner-authorized 2026-12-30.

    Obligation: DOM-IDEN-006 §VIII step 12, "If the referenced seat is outside the
    candidate `class_id`, fail closed."
    Why no workflow gives the evidence: the application always sets or clears
    `last_active_class_id` and `last_active_seat_id` together, so no page produces a
    seat pointer outside the active class. The one pointer write below is the only
    manufactured state.
    """
    a = initialize_as_teacher("chemistry_p1", client, app)
    b = provision_classroom("ap_csp_p3")  # the same teacher's other class
    login_teacher(client, a)  # provisioning made the new class active; return to the first
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="one-context:foreign-seat"):
        db.session.get(User, a.teacher_user.id).last_active_seat_id = b.teacher_seat.id
        db.session.flush()
    db.session.commit()
    class_id, foreign_seat_id = a.class_id, b.teacher_seat.id
    db.session.remove()  # a seat the test still held would be served without a read
    lookups = []  # (statement, bound values, rows returned) of each read of that seat by id

    def record(conn, cursor, statement, parameters, context, executemany):
        if "FROM seats" in statement and "seats.id = " in statement and foreign_seat_id in parameters.values():
            lookups.append((statement, list(parameters.values()), cursor.rowcount))

    event.listen(db.engine, "after_cursor_execute", record)
    try:
        response = client.get("/admin/students")
    finally:
        event.remove(db.engine, "after_cursor_execute", record)

    assert response.status_code in (302, 401)
    assert "/admin/students" not in response.headers.get("Location", "")
    # §VIII step 5: the seat is looked up inside the active class, so the other class's seat never loads.
    assert lookups
    for statement, values, rows in lookups:
        assert "seats.class_id = " in statement and class_id in values, statement
        assert rows == 0
