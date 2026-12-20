"""FEAT-IDEN-009 revalidates local authorization after waiting for lifecycle locks."""
from concurrent.futures import ThreadPoolExecutor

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
        def sign_in():
            other = app.test_client()
            response = other.post("/student/login", data=credentials)
            assert response.status_code == 302
            with other.session_transaction() as signed_in:
                return signed_in["current_session_nonce"]

        credentials = dict(username=student.username, passphrase=student.passphrase)
        with ThreadPoolExecutor(1) as pool:
            new_nonce = pool.submit(sign_in).result(timeout=15)
        assert new_nonce and new_nonce != old_nonce
        assert user.current_session_nonce == old_nonce
        assert not identity_service.revoke_signed_in_session(user.id, old_nonce)
        assert user.current_session_nonce == new_nonce


def test_student_selection_refuses_claim_lost_since_preview(client, app):
    from tests.dom.identity.test_teacher_destruction_races import _unclaim
    room, student = initialize_as_student("chemistry_p1", client, app)
    _, detach = _unclaim(room, student)

    def unclaim():
        with app.app_context():
            return detach()

    with FEATContext("FEAT-IDEN-009", idempotency_key="session:stale-selection"):
        seat = db.session.get(Seat, student.seat.id)
        assert seat.claimed_at is not None
        with ThreadPoolExecutor(1) as pool:
            assert pool.submit(unclaim).result(timeout=15)
        assert seat.claimed_at is not None
        assert identity_service.lock_session_target(
            student.user_id, role="student", class_id=seat.class_id, seat_id=seat.id,
        ) is None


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
