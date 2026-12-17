"""FEAT-IDEN-009 revalidates local authorization after waiting for lifecycle locks."""
from sqlalchemy import update

from app import db
from app.feats.base import FEATContext
from app.models import PasskeyCredential, Seat, User
from app.services import identity_service
from tests.dom.identity.helpers import admin_passkey_auth_finish
from tests.helpers import temporal
from tests.helpers.classroom_initializer import initialize, initialize_as_student
from tests.helpers.passkey import fake_passwordless, record_passkey  # noqa: F401


def test_logout_refreshes_a_stale_identity_map_before_revoking(client, app):
    _, student = initialize_as_student("chemistry_p1", client, app)
    with FEATContext("FEAT-IDEN-009", idempotency_key="session:stale-logout"):
        user = db.session.get(User, student.user.id)
        old_nonce = user.current_session_nonce
        assert old_nonce
        # Simulate a replacement already visible in SQL but absent from the identity map.
        db.session.execute(update(User).where(User.id == user.id)
                           .values(current_session_nonce="new-session")
                           .execution_options(synchronize_session=False))
        assert user.current_session_nonce == old_nonce
        assert not identity_service.revoke_signed_in_session(user.id, old_nonce)
        assert user.current_session_nonce == "new-session"


def test_student_selection_refuses_claim_lost_since_preview(client, app):
    _, student = initialize_as_student("chemistry_p1", client, app)
    with FEATContext("FEAT-TEST-SETUP", idempotency_key="session:stale-selection"):
        seat = db.session.get(Seat, student.seat.id)
        assert seat.claimed_at is not None
        db.session.execute(update(Seat).where(Seat.class_id == seat.class_id, Seat.id == seat.id)
                           .values(claimed_at=None, user_id=None)
                           .execution_options(synchronize_session=False))
        assert seat.claimed_at is not None
        assert identity_service.lock_session_target(
            student.user.id, role="student", class_id=seat.class_id, seat_id=seat.id,
        ) is None
        db.session.refresh(seat)
        seat.claimed_at, seat.user_id = temporal.now(), student.user.id


def test_teacher_token_expiring_at_principal_lock_is_refused(client, app, fake_passwordless, monkeypatch):
    teacher_id = initialize("chemistry_p1", app).teacher_user_id
    record_passkey(teacher_id, "expiry-at-lock", fake_passwordless)
    lock = identity_service.lock_principal
    issued = temporal.now()
    with temporal.movable_clock(issued) as clock:
        def expire_while_waiting(user_id, role):
            principal = lock(user_id, role)
            clock.now = temporal.shifted(issued, seconds=60)
            return principal

        monkeypatch.setattr(identity_service, "lock_principal", expire_while_waiting)
        token = fake_passwordless.sign_in_token("expiry-at-lock")
        response = admin_passkey_auth_finish(client, token=token)
    assert response.status_code == 401
    assert ("signin_verify", None) in fake_passwordless.calls
    assert PasskeyCredential.query.filter_by(credential_id="expiry-at-lock").one().last_used is None
    with client.session_transaction() as session:
        assert "user_id" not in session
