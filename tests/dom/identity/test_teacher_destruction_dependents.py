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
        "request_type": "account", **valid_destruction_gate("DELETE MY ACCOUNT"), **proof,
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
    response = client.post("/admin/students/bulk-delete", json={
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
