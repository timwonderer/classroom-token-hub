"""Scenario 15. Exercise the actual shared Seat lock and export authority."""
from types import SimpleNamespace

from app.extensions import db
from app.feats.base import FEATContext
from app.feats.configuration_portability import confirm_import
from app.models import (
    ClassEconomy, ConfigurationImportReceipt, Issue, IssueCategory, TicketCorrelationPack,
)
from app.services.configuration_artifact import ConfigurationError
from app.services.issue_service import create_support_ticket
from tests.dom.identity.test_teacher_destruction_races import (
    _keys, _race, _removed, _retention, both_orders,
)
from tests.helpers.classroom_initializer import initialize
from tests.test_configuration_portability import prepare, setup_transfer
from tests.helpers.class_request import class_request
from tests.helpers.destruction import account_gate_phrase


@both_orders
def test_support_share_lock_and_ticket_pack(app, reverse):
    room = initialize("chemistry_p1", app)
    actor = room.teacher_seat.public_id
    public = db.session.get(ClassEconomy, room.class_id).class_public_id
    with FEATContext("FEAT-TEST-SETUP", **_keys()):
        category = IssueCategory(name="Destruction scenario", category_type="general")
        db.session.add(category)
        db.session.flush()
        category_id = category.id

    def submit():
        with app.test_request_context("/admin/help-support", method="POST"):
            try:
                with FEATContext("FEAT-SUP-001", **_keys()):
                    ticket = create_support_ticket(
                        actor_public_id=actor, class_public_id=public, category_id=category_id,
                        title="Test", scoped_description="Test submission", expected_behavior=None,
                        page_url=None,
                    )
                    assert ticket.correlation_pack is not None
            except ValueError as error:
                if "Teacher tickets require a seat" not in str(error):
                    raise
                return False
            return True

    submitted, deleted = _race(app, ("seats", submit), ("seats", _retention(room)[1]), reverse)
    assert deleted and submitted is not reverse
    _removed(room)
    assert not Issue.query.filter_by(class_public_id=public).count()
    assert not TicketCorrelationPack.query.filter_by(class_public_id=public).count()


@both_orders
def test_configuration_confirmation_and_teardown(app, reverse):
    ctx, nonce = setup_transfer(app)
    raw, token = prepare(ctx, nonce)
    room = SimpleNamespace(class_id=ctx.class_id, teacher_user_id=ctx.user_id)

    def confirm():
        try:
            confirm_import(ctx, nonce, raw, token)
        except ConfigurationError as error:
            if "authorization has changed" not in str(error):
                raise
            return False
        return True

    imported, deleted = _race(app, ("users", confirm), _retention(room), reverse)
    assert deleted and imported is not reverse
    _removed(room)
    assert not ConfigurationImportReceipt.query.filter_by(class_id=ctx.class_id).count()


def test_session_expiring_during_the_final_lock_wait(app, client):
    from app.models import User
    from tests.dom.identity.test_teacher_destruction_races import _manual, _outcomes
    from tests.helpers import temporal
    from tests.helpers.classroom_initializer import initialize_as_teacher

    # The competing transaction holds the last student User. After the
    # teacher has reached it the authenticated session expires under lock.
    with temporal.movable_clock(temporal.now()) as clock:
        room = initialize_as_teacher("chemistry_p1", client, app)
        with FEATContext("FEAT-TEST-SETUP", **_keys()):
            expires = temporal.shifted(clock.now, seconds=1)
            room.teacher_user.current_session_expires_at = expires
        student = max(s.user_id for s in room.students)
        submit = _manual(client, room, "account")

        def hold():
            with FEATContext("FEAT-TEST-SETUP", **_keys()):
                User.query.filter_by(id=student).with_for_update().one()
                clock.now = expires
            return True

        assert _race(app, ("users", hold), submit, False) == (True, False)
        assert db.session.get(User, room.teacher_user_id) and not _outcomes()


def test_csrf_denies_complete_manual_submission_without_token(app, client, monkeypatch):
    from tests.dom.identity.helpers import valid_destruction_gate
    from tests.helpers.classroom_initializer import initialize_as_teacher
    from tests.helpers.destruction import manual_proof

    room = initialize_as_teacher("chemistry_p1", client, app)
    proof = manual_proof(client)
    monkeypatch.setitem(app.config, "WTF_CSRF_ENABLED", True)
    result = client.post("/admin/account-delete", data={
        "request_type": "account", **valid_destruction_gate(account_gate_phrase(client)), **proof,
    })
    assert result.status_code == 400
    assert db.session.get(ClassEconomy, room.class_id)


def test_replaced_seat_with_unchanged_count_invalidates_account_confirmation(app, client):
    from app.feats.identity_feat import execute_provision_student_seat
    from app.models import Seat, User
    from tests.dom.identity.helpers import valid_destruction_gate
    from tests.dom.identity.test_teacher_destruction_races import _ctx, _manual, _setup_command
    from tests.helpers.classroom_initializer import initialize_as_teacher

    room = initialize_as_teacher("chemistry_p1", client, app)
    _, submit = _manual(client, room, "account")
    ctx = _ctx(room)
    old = room.students[0].seat_id
    response = class_request(client, ctx.class_id).post("/admin/students/bulk-delete", json={
        "student_ids": [old], **valid_destruction_gate("DELETE STUDENTS"),
    })
    assert response.status_code == 200
    assert _setup_command(app, lambda: execute_provision_student_seat(
        canonical_context=ctx, class_id=ctx.class_id, first_name="Another", last_name="Seat",
        dedupe_code="", has_received_rent_exemption=False, **_keys(),
    ).success)
    assert not submit()
    db.session.remove()
    assert db.session.get(User, ctx.user_id)
    seats = Seat.query.filter_by(class_id=ctx.class_id, role="student")
    assert seats.count() == len(room.students) and not seats.filter_by(id=old).count()


def test_setup_erasure_failure_rolls_back_all_classes_and_session(app, client, monkeypatch):
    from app.models import User
    from app.services import student_setup
    from tests.dom.identity.test_teacher_destruction_races import _manual, _outcomes
    from tests.helpers.classroom_initializer import initialize_as_teacher

    sibling = initialize("ap_csp_p3", app)
    room = initialize_as_teacher("chemistry_p1", client, app)
    nonce = room.teacher_user.current_session_nonce
    _, submit = _manual(client, room, "account")
    calls = []

    def fail(owner):
        calls.append(True)
        raise RuntimeError("setup store unavailable")

    monkeypatch.setattr(student_setup, "forget_owner", fail)
    assert not submit() and calls
    db.session.remove()
    assert db.session.get(User, room.teacher_user_id).current_session_nonce == nonce
    assert db.session.get(ClassEconomy, room.class_id)
    assert db.session.get(ClassEconomy, sibling.class_id)
    assert not _outcomes()


def test_selected_seat_removal_then_teacher_destruction_preserves_sibling(app, client):
    from app.models import Seat, User
    from tests.dom.identity.helpers import valid_destruction_gate
    from tests.dom.identity.test_teacher_destruction_races import _shared_student
    from tests.helpers.canonical_classroom import login_student, login_teacher

    room, other, _ = _shared_student(app)
    student = room.students[0]
    login_student(app.test_client(), student)
    login_teacher(client, room)
    assert db.session.get(User, student.user_id).last_active_seat_id == student.seat_id
    response = class_request(client, room.class_id).post("/admin/students/bulk-delete", json={
        "student_ids": [student.seat_id], **valid_destruction_gate("DELETE STUDENTS"),
    })
    assert response.status_code == 200 and not response.get_json()["class_deleted"]
    db.session.remove()
    user = db.session.get(User, student.user_id)
    assert user.last_active_class_id is None and user.last_active_seat_id is None
    assert _retention(room)[1]()
    _removed(room)
    assert db.session.get(Seat, other.students[0].seat_id).user_id == student.user_id
    assert db.session.get(User, student.user_id)


def test_authenticated_teacher_budget_excludes_get_and_spans_terminal_routes(app, client):
    from tests.dom.identity.test_manual_destruction_proof import _submission
    from tests.helpers.classroom_initializer import initialize_as_teacher

    room = initialize_as_teacher("chemistry_p1", client, app)
    colleague = app.test_client()
    other = initialize_as_teacher("biology_block_a", colleague, app)
    for entry in ("account", "roster", "class"):
        path, body = _submission(client, room, entry)
        body["totp_code"] = "invalid"
        if entry == "account":
            response = class_request(client, room.class_id).post(path, data=body, follow_redirects=True)
            assert response.status_code == 200
        else:
            assert class_request(client, room.class_id).post(path, json=body).status_code == 400
    path, body = _submission(client, room, "account")
    assert class_request(client, room.class_id).post(path, data=body).status_code == 429
    assert db.session.get(ClassEconomy, room.class_id)
    path, body = _submission(colleague, other, "account")
    assert colleague.post(path, data=body).status_code == 302
    _removed(other)


def test_provisioning_expiry_at_teacher_lock_denies_class_creation(app, client, monkeypatch):
    from app.services import identity_service
    from tests.helpers import temporal
    from tests.helpers.classroom_initializer import initialize_as_teacher

    with temporal.movable_clock(temporal.now()) as clock:
        room = initialize_as_teacher("chemistry_p1", client, app)
        expiry = temporal.shifted(clock.now, seconds=1)
        with FEATContext("FEAT-TEST-SETUP", **_keys()):
            room.teacher_user.provisioning_expires_at = expiry
        lock = identity_service.lock_principal

        def expire_after_lock(uid, role):
            principal = lock(uid, role)
            clock.now = expiry
            return principal

        monkeypatch.setattr(identity_service, "lock_principal", expire_after_lock)
        response = client.post("/admin/create-class", data=dict(
            class_display_name="Biology", first_name="Alice", last_name="Teacher",
            section="B", class_timezone="America/Los_Angeles"))
        assert clock.now == expiry
        assert response.status_code == 302 and response.location.endswith("/admin/login")
        assert ClassEconomy.query.filter_by(teacher_user_id=room.teacher_user_id).count() == 1


def test_switch_after_locked_membership_refusal_returns_json(app, client, monkeypatch):
    from app.services import identity_service
    from tests.dom.identity.test_teacher_destruction_races import _shared_student
    from tests.helpers.canonical_classroom import login_student

    room, other, _ = _shared_student(app)
    login_student(client, room.students[0])
    calls = []

    def refuse(*args, **kwargs):
        calls.append(True)

    monkeypatch.setattr(identity_service, "lock_session_target", refuse)
    response = client.post(f"/student/switch-class/{other.economy.class_public_id}")
    assert calls and response.status_code == 403
    assert response.get_json()["status"] == "error"
