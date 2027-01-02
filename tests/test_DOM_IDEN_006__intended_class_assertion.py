"""DOM-IDEN-006 §X.A: non-safe teacher requests state the class their page was rendered for.

Requests here are sent with the plain test client unless a test names a class on purpose;
signing in never states one.
"""

from __future__ import annotations

import io
import logging
import re
import uuid

import pytest

from app.auth import INTENDED_CLASS_FIELD as FIELD
from app.auth import INTENDED_CLASS_HEADER as HEADER
from app.auth import outside_class_scope
from app.extensions import db
from app.feats.base import FEATContext
from app.models import Announcement, ClassEconomy, PayrollEvent, Seat, Transaction, User
from tests.dom.operation.test_sysadmin_grafana_auth import _create_sysadmin_via_cli
from tests.test_DOM_IDEN_006__one_context_per_request import _switch_after_first_resolution
from tests.helpers.canonical_classroom import login_student, login_teacher, provision_classroom
from tests.helpers.class_domain import enable_class_feature
from tests.helpers.class_request import class_request, public_class_id as pub
from tests.helpers.classroom_initializer import initialize_as_student, initialize_as_teacher
from tests.helpers.operation_routes import seed_sysadmin_session

XHR = {"X-Requested-With": "XMLHttpRequest"}
BANKING = "/admin/banking/settings"
BANKING_FORM = {"interest_apy": "7", "interest_payout_frequency": "weekly", "interest_calculation_type": "simple"}
TAP_IN = "/admin/tap-in-students"


def _two_classes(client, app):
    """One teacher, two classes; the session is on the first."""
    a = initialize_as_teacher("chemistry_p1", client, app)
    b = provision_classroom("ap_csp_p3")
    for classroom in (a, b):
        for feature in ("payroll", "banking"):
            enable_class_feature(class_id=classroom.class_id, feature=feature)
    db.session.commit()
    login_teacher(client, a)
    db.session.commit()
    return a, b


def _state(*class_ids):
    """Everything the refused requests below would change."""
    db.session.rollback()
    return [
        (
            db.session.execute(
                db.text("select count(*) from economic_engine where class_id = :c"), {"c": class_id}
            ).scalar(),
            db.session.execute(
                db.text("select count(*) from attendance_sessions where class_id = :c"), {"c": class_id}
            ).scalar(),
            PayrollEvent.query.filter_by(class_id=class_id).count(),
            Transaction.query.filter_by(class_id=class_id).count(),
            Announcement.query.filter_by(class_id=class_id).count(),
            Seat.query.filter_by(class_id=class_id).count(),
        )
        for class_id in class_ids
    ]


def _flashes(client):
    with client.session_transaction() as sess:
        return [message for _, message in sess.get("_flashes", [])]


def _assert_form_refused(client, response, word="Reload"):
    assert response.status_code == 303, response.data
    assert response.headers["Location"].endswith("/admin/")
    assert word.lower() in _flashes(client)[-1].lower()


def _assert_json_refused(response, status, reason):
    assert response.status_code == status, response.data
    body = response.get_json()
    assert (body["status"], body["code"]) == ("error", f"CLASS_ASSERTION_{reason}")
    assert "Nothing was changed." in body["message"]
    assert "Location" not in response.headers


def test_DOM_IDEN_006__refusal_and_stale_page_banner_give_the_same_advice(client, app):
    a, b = _two_classes(client, app)
    class_request(client, b.class_id).post(BANKING, data=BANKING_FORM)
    advice = "Switch back to the class the page was opened for, then reload."
    assert advice in _flashes(client)[-1]
    page = client.get("/admin/students").data.decode()
    banner = page.split('id="stale-class-context"', 1)[1][:1000]
    assert advice in " ".join(banner.split())


def test_DOM_IDEN_006__missing_assertion_refuses_form_post(client, app):
    a, b = _two_classes(client, app)
    before = _state(a.class_id, b.class_id)
    _assert_form_refused(client, client.post(BANKING, data=BANKING_FORM))
    assert _state(a.class_id, b.class_id) == before


def test_DOM_IDEN_006__missing_assertion_refuses_json_request(client, app):
    a, b = _two_classes(client, app)
    before = _state(a.class_id, b.class_id)
    _assert_json_refused(client.post(TAP_IN, json={"seat_ids": [a.students[0].seat.id]}), 400, "MISSING")
    assert _state(a.class_id, b.class_id) == before


def test_DOM_IDEN_006__contradicting_assertion_refuses_form_and_json(client, app):
    a, b = _two_classes(client, app)
    before = _state(a.class_id, b.class_id)
    stale = class_request(client, b.class_id)
    _assert_form_refused(client, stale.post(BANKING, data=BANKING_FORM), "different class")
    _assert_form_refused(client, client.post(BANKING, data={**BANKING_FORM, FIELD: pub(b.class_id)}), "different class")
    _assert_json_refused(stale.post(TAP_IN, json={"seat_ids": [a.students[0].seat.id]}), 409, "MISMATCH")
    assert _state(a.class_id, b.class_id) == before


@pytest.mark.parametrize("mode", ["cors", "same-origin", "no-cors"])
def test_DOM_IDEN_006__background_form_submission_gets_an_explicit_failure(client, app, mode):
    """A fetch() posting form data, with no JSON body or XHR header, follows a redirect as success."""
    a, b = _two_classes(client, app)
    before = _state(a.class_id, b.class_id)
    background = {"Sec-Fetch-Mode": mode}
    stale = client.post(BANKING, data={**BANKING_FORM, FIELD: pub(b.class_id)}, headers=background)
    _assert_json_refused(stale, 409, "MISMATCH")
    _assert_json_refused(client.post(BANKING, data=BANKING_FORM, headers=background), 400, "MISSING")
    assert _state(a.class_id, b.class_id) == before


@pytest.mark.parametrize("carrier", ["header", "field"])
def test_DOM_IDEN_006__agreeing_assertion_proceeds(client, app, carrier):
    a, b = _two_classes(client, app)
    before_a, before_b = _state(a.class_id), _state(b.class_id)
    if carrier == "header":
        response = class_request(client, a.class_id).post(BANKING, data=BANKING_FORM)
    else:
        response = client.post(BANKING, data={**BANKING_FORM, FIELD: pub(a.class_id)})
    assert response.status_code == 302, response.data
    assert _state(a.class_id)[0][0] == before_a[0][0] + 1
    assert _state(b.class_id) == before_b


@pytest.mark.parametrize(
    "headers, fields",
    [
        ("A", ["B"]),
        ("B", ["A"]),
        (None, ["A", "B"]),
        (None, ["B", "A"]),
        ("A,B", []),
        ("", []),
        ("   ", ["A"]),
        ("A", [""]),
        (None, ["   "]),
        ("not-a-class", []),
        (None, ["not-a-class"]),
    ],
)
def test_DOM_IDEN_006__malformed_or_ambiguous_assertion_is_refused(client, app, headers, fields):
    """No value is preferred over another, whichever carrier or position holds the right one."""
    a, b = _two_classes(client, app)
    swap = {"A": pub(a.class_id), "B": pub(b.class_id), "A,B": f"{pub(a.class_id)},{pub(b.class_id)}"}
    before = _state(a.class_id, b.class_id)
    response = client.post(
        BANKING,
        data={**BANKING_FORM, FIELD: [swap.get(value, value) for value in fields]},
        headers={**XHR, **({} if headers is None else {HEADER: swap.get(headers, headers)})},
    )
    _assert_json_refused(response, 400, "INVALID")
    assert _state(a.class_id, b.class_id) == before


def test_DOM_IDEN_006__agreeing_carriers_and_surrounding_space_proceed(client, app):
    a, _ = _two_classes(client, app)
    response = class_request(client, a.class_id).post(
        BANKING, data={**BANKING_FORM, FIELD: [f" {pub(a.class_id)} ", pub(a.class_id)]}
    )
    assert response.status_code == 302 and not response.headers["Location"].endswith("/admin/")


def test_DOM_IDEN_006__teacher_with_no_active_class_is_refused(client, app):
    a = initialize_as_teacher("chemistry_p1", client, app)
    teacher_id, class_id = a.teacher_user_id, a.class_id
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="intended-class:classless"):
        user = db.session.get(User, teacher_id)
        user.last_active_class_id = None
        user.last_active_seat_id = None
        db.session.flush()
    db.session.commit()
    before = _state(class_id)

    # One route admits a classless teacher, one redirects them, one sits behind a feature hook.
    for path in ("/admin/upload-students", "/admin/tap-in-students"):
        _assert_json_refused(class_request(client, class_id).post(path, json={}), 409, "MISMATCH")
        _assert_json_refused(client.post(path, json={}), 400, "MISSING")
    # A well-formed id that names no class (a tab left open on a deleted class) is not agreement
    # with "no active class". The last route is one a teacher without a class may otherwise use.
    for path in ("/admin/upload-students", "/admin/tap-in-students", "/admin/onboarding/skip-task"):
        unknown = class_request(client, str(uuid.uuid4())).post(path, json={})
        _assert_json_refused(unknown, 409, "MISMATCH")
    feature_route = client.post("/admin/payroll/manual-payment", data={"amount": "5"}, headers=XHR)
    assert feature_route.status_code == 400 and feature_route.get_json()["status"] == "error"
    assert _state(class_id) == before


def test_DOM_IDEN_006__stale_tab_form_is_refused(client, app):
    """The page's own rendered value, submitted after the session moved to another class."""
    a, b = _two_classes(client, app)
    page = client.get("/admin/banking").get_data(as_text=True)
    rendered = re.search(rf'name="{FIELD}" value="([^"]+)"', page).group(1)
    assert rendered == pub(a.class_id) != a.class_id
    assert client.post("/admin/current-class", json={"class_id": b.class_id}).status_code == 200
    before = _state(a.class_id, b.class_id)

    response = client.post(BANKING, data={**BANKING_FORM, FIELD: rendered})

    _assert_form_refused(client, response, "different class")
    assert _state(a.class_id, b.class_id) == before


def test_DOM_IDEN_006__stale_tab_script_request_is_refused(client, app):
    a, b = _two_classes(client, app)
    page = client.get("/admin/students").get_data(as_text=True)
    rendered = re.search(r'<meta name="rendered-class-id" content="([^"]+)"', page).group(1)
    assert rendered == pub(a.class_id) != a.class_id
    assert client.post("/admin/current-class", json={"class_id": b.class_id}).status_code == 200
    before = _state(a.class_id, b.class_id)

    response = client.post(TAP_IN, json={"seat_ids": [b.students[0].seat.id]}, headers={HEADER: rendered})

    _assert_json_refused(response, 409, "MISMATCH")
    assert _state(a.class_id, b.class_id) == before


def test_DOM_IDEN_006__rendered_value_is_the_context_of_the_rendering_request(client, app):
    a, b = _two_classes(client, app)
    for classroom in (a, b):
        assert client.post("/admin/current-class", json={"class_id": classroom.class_id}).status_code == 200
        page = client.get("/admin/banking").get_data(as_text=True)
        assert set(re.findall(rf'name="{FIELD}" value="([^"]+)"', page)) == {pub(classroom.class_id)}


def test_DOM_IDEN_006__rendering_never_rereads_the_active_class(client, app, monkeypatch, tlcp_trace_enabled):
    """A second tab switching mid-render does not change what the page asserts."""
    a, b = _two_classes(client, app)
    _switch_after_first_resolution(monkeypatch, client, b.class_id)

    page = client.get("/admin/banking").get_data(as_text=True)

    db.session.rollback()
    assert db.session.get(User, a.teacher_user_id).last_active_class_id == b.class_id  # control
    assert set(re.findall(rf'name="{FIELD}" value="([^"]+)"', page)) == {pub(a.class_id)}


def test_DOM_IDEN_006__assertion_never_changes_the_class_acted_on(client, app):
    a, b = _two_classes(client, app)
    teacher_id = a.teacher_user_id
    seat_id = a.teacher_seat.id
    before_b = _state(b.class_id)
    _assert_json_refused(
        class_request(client, b.class_id).post(TAP_IN, json={"seat_ids": [b.students[0].seat.id]}),
        409, "MISMATCH",
    )
    db.session.rollback()
    user = db.session.get(User, teacher_id)
    assert (user.last_active_class_id, user.last_active_seat_id) == (a.class_id, seat_id)
    assert _state(b.class_id) == before_b
    # A seat of the asserted class is still not a target while the context is the other one.
    accepted = class_request(client, a.class_id).post(TAP_IN, json={"seat_ids": [b.students[0].seat.id]})
    assert accepted.status_code != 200 or not accepted.get_json().get("tapped_in")
    assert _state(b.class_id) == before_b


@pytest.mark.parametrize(
    "method, path",
    [
        ("post", "/admin/item/deactivate/00000000-0000-0000-0000-000000000000"),
        ("post", "/api/hall-pass/settings"),
        ("post", "/admin/announcements/toggle/1"),
        ("post", "/admin/students/bulk-delete"),
        ("post", "/admin/students/deletion-preview"),  # a preview
        ("post", "/admin/payroll/fine/review"),  # a review
        ("post", "/admin/api/economy/analyze"),  # class-scoped POST reads
        ("post", "/admin/api/economy/validate/rent"),
        ("post", "/admin/onboarding/skip-task"),
    ],
)
def test_DOM_IDEN_006__every_non_safe_route_is_covered(client, app, method, path):
    a, b = _two_classes(client, app)
    before = _state(a.class_id, b.class_id)
    response = getattr(client, method)(path, json={}, headers=XHR)
    _assert_json_refused(response, 400, "MISSING")
    assert _state(a.class_id, b.class_id) == before


@pytest.mark.parametrize("action", ["export", "upload", "preview"])
def test_DOM_IDEN_006__configuration_transfer_is_refused_without_it(client, app, action):
    a, _ = _two_classes(client, app)
    data = {"action": action}
    if action == "upload":
        data["configuration"] = (io.BytesIO(b"{}"), "class.cthconfig")
    response = client.post("/admin/configuration/", data=data, content_type="multipart/form-data")
    _assert_form_refused(client, response)
    assert "Content-Disposition" not in response.headers


def test_DOM_IDEN_006__multipart_upload_and_export_accept_the_field(client, app):
    a, _ = _two_classes(client, app)
    for action in ("upload", "export"):
        response = client.post(
            "/admin/configuration/", data={"action": action, FIELD: pub(a.class_id)}, content_type="multipart/form-data"
        )
        assert response.status_code == 200, response.data  # the handler answered, not the check


def test_DOM_IDEN_006__safe_methods_are_untouched(client, app):
    a, b = _two_classes(client, app)
    for headers in ({}, {HEADER: pub(b.class_id)}, {HEADER: "junk"}):
        assert client.get("/admin/banking", headers=headers).status_code == 200
        assert client.head("/admin/banking", headers=headers).status_code == 200


def test_DOM_IDEN_006__account_operations_need_no_assertion(client, app):
    _two_classes(client, app)
    for path in ("/admin/passkey/cancel", "/admin/totp/replace/cancel", "/admin/setup-recovery",
                 "/api/hall-pass/verify-token/rotate", "/admin/account-delete"):
        response = client.post(path, json={})
        assert "CLASS_ASSERTION" not in response.get_data(as_text=True), path
        assert response.status_code not in (303, 404, 405), path  # the handler answered
    # With no enrollment open, cancelling is the handler's own plain success.
    cancelled = client.post("/admin/passkey/cancel", json={})
    assert (cancelled.status_code, cancelled.get_json()) == (200, {"success": True})


def test_DOM_IDEN_006__session_and_class_selection_need_no_assertion(client, app):
    _, b = _two_classes(client, app)
    assert client.post("/admin/current-class", json={"class_id": b.class_id}).status_code == 200
    assert client.post("/admin/logout").status_code == 302
    assert client.get("/admin/onboarding/status", headers=XHR).status_code == 401


def test_DOM_IDEN_006__class_creation_needs_no_assertion(client, app):
    a, _ = _two_classes(client, app)
    before = ClassEconomy.query.filter_by(teacher_user_id=a.teacher_user_id).count()
    response = client.post("/admin/create-class", data={
        "class_display_name": "Third period", "first_name": "Ada", "last_name": "Teacher", "class_timezone": "America/Chicago",
    })
    assert response.status_code in (200, 302), response.data
    db.session.rollback()
    assert ClassEconomy.query.filter_by(teacher_user_id=a.teacher_user_id).count() == before + 1


def test_DOM_IDEN_006__student_and_sysadmin_requests_are_unaffected(client, app):
    _, student = initialize_as_student("chemistry_p1", client, app)
    login_student(client, student)
    db.session.commit()
    response = client.post("/student/logout")
    assert response.status_code == 302 and not response.headers["Location"].endswith("/admin/")

    sysadmin, _ = _create_sysadmin_via_cli("intended_class")
    console = app.test_client()
    seed_sysadmin_session(console, user_id=sysadmin.id, username="intended_class")
    db.session.commit()
    assert "CLASS_ASSERTION" not in console.post("/sysadmin/passkey/cancel", json={}).get_data(as_text=True)


def test_DOM_IDEN_006__refusal_log_names_no_internal_identity(client, app, caplog):
    a, b = _two_classes(client, app)
    public = {c.class_id: db.session.get(ClassEconomy, c.class_id).class_public_id for c in (a, b)}
    with caplog.at_level(logging.WARNING):
        class_request(client, b.class_id).post(TAP_IN, json={"seat_ids": [1]})
        client.post(TAP_IN, json={}, headers={HEADER: "Ada Lovelace"})
    lines = [r.getMessage() for r in caplog.records if "assertion refused" in r.getMessage()]
    assert len(lines) == 2
    assert public[a.class_id] in lines[0] and public[b.class_id] in lines[0]
    for line in lines:
        assert a.class_id not in line and b.class_id not in line and "Ada" not in line


def test_DOM_IDEN_006__unknown_category_is_refused_at_declaration():
    for category in ("no_mutation", "read_only", "", None):
        with pytest.raises(ValueError):
            outside_class_scope(category)
