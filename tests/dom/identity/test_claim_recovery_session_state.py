"""What the claim and recovery cookies hold (DOM-OPS-001 §7, SPEC-SEC-001 V.2.4, DOM-IDEN-002 §IX).

The signed cookie is readable by whoever holds the browser, so a claim carries
public references only and a recovery carries only its server-checked nonce.
"""
from __future__ import annotations

from app import db
from app.models import Seat, User
from app.feats.base import FEATContext
from tests.dom.identity.helpers import (
    student_create_username,
    student_lookup_recovery_code,
    student_setup_pin_passphrase,
)
from tests.helpers import temporal
from tests.helpers.canonical_classroom import add_roster_seats
from tests.helpers.classroom_initializer import initialize

PASSPHRASE = "Surprised!Banana!2!You!"
NAME = {"first_name": "Fresh", "last_name": "Claim"}


def _cookie(client):
    with client.session_transaction() as sess:
        return dict(sess)


def _unclaimed(app):
    classroom = initialize("chemistry_p1", app)
    seat = add_roster_seats(classroom, [NAME])[0]
    return classroom, seat.id, seat.public_id


def _start_claim(client, classroom):
    response = client.post('/student/claim-account', data=dict(NAME, join_code=classroom.join_code))
    assert response.status_code == 302 and '/create-username' in response.location


def _finish(client):
    return student_setup_pin_passphrase(
        client, pin="4826", confirm_pin="4826", passphrase=PASSPHRASE,
        confirm_passphrase=PASSPHRASE, follow_redirects=False)


def _authorize_recovery(client, user_id):
    with FEATContext("FEAT-IDEN-003", idempotency_key=f"cookie-state:code:{user_id}"):
        user = db.session.get(User, user_id)
        user.reset_code = "COOKIE01"
        user.reset_code_generated_at = temporal.now()
        user.reset_code_expires_at = temporal.shifted(temporal.now(), minutes=10)
        db.session.flush()
    response = student_lookup_recovery_code(client, "COOKIE01", follow_redirects=False)
    assert '/student/create-username' in response.location


def test_DOM_OPS_001__claim_cookie_holds_public_references_and_the_claim_completes(client, app):
    classroom, seat_id, seat_public_id = _unclaimed(app)
    _start_claim(client, classroom)
    assert student_create_username(client, 'otter', follow_redirects=False).status_code == 302

    cookie = _cookie(client)
    assert {key for key in cookie if key.startswith('onboarding_')} == {
        'onboarding_seat_public_id', 'onboarding_class_public_id', 'onboarding_claim_generation'}
    assert cookie['onboarding_seat_public_id'] == seat_public_id
    assert cookie['onboarding_class_public_id'] != classroom.class_id
    assert 'user_id' not in cookie and 'class_id' not in cookie
    assert classroom.class_id not in str(cookie)
    assert seat_id not in cookie.values()

    assert 'setup-complete' in _finish(client).location
    db.session.expire_all()
    assert db.session.get(Seat, seat_id).user_id is not None


def test_SPEC_SEC_001__seat_public_id_resolves_only_within_its_class(client, app):
    classroom, _, _ = _unclaimed(app)
    other = initialize("ap_csp_p3", app)
    other_seat = add_roster_seats(other, [NAME])[0].public_id
    _start_claim(client, classroom)
    with client.session_transaction() as sess:
        sess['onboarding_seat_public_id'] = other_seat
    response = client.get('/student/create-username')
    assert response.status_code == 302 and '/claim-account' in response.location


def test_pre_change_claim_cookie_restarts_the_claim(client, app):
    _, seat_id, _ = _unclaimed(app)
    for path in ('/student/create-username', '/student/setup-pin-passphrase'):
        with client.session_transaction() as sess:
            sess['onboarding_seat_ref'] = seat_id
            sess['onboarding_claim_generation'] = 0
        response = client.get(path)
        assert response.status_code == 302 and '/claim-account' in response.location
        assert 'onboarding_seat_ref' not in _cookie(client)


def test_DOM_IDEN_002__recovery_cookie_holds_the_nonce_only_and_completes(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.students[0].user.id
    _authorize_recovery(client, user_id)
    assert student_create_username(client, 'planet', follow_redirects=False).status_code == 302

    cookie = _cookie(client)
    assert cookie['recovery_setup_authorization']
    assert not [key for key in cookie if key.startswith('onboarding_')]
    assert 'user_id' not in cookie and 'class_id' not in cookie
    assert classroom.class_id not in str(cookie)

    assert 'setup-complete' in _finish(client).location


def test_recovery_started_before_the_change_still_completes(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id = classroom.students[0].user.id
    _authorize_recovery(client, user_id)
    with client.session_transaction() as sess:
        sess['onboarding_user_ref'] = user_id
    assert student_create_username(client, 'planet', follow_redirects=False).status_code == 302
    assert 'onboarding_user_ref' not in _cookie(client)
    assert 'setup-complete' in _finish(client).location


def test_expired_or_ambiguous_recovery_authorization_is_refused(client, app):
    classroom = initialize("chemistry_p1", app)
    user_id, second_id = (student.user.id for student in classroom.students[:2])
    _authorize_recovery(client, user_id)
    with temporal.pinned_clock(temporal.shifted(temporal.now(), minutes=11)):
        assert '/recovery/lookup' in client.get('/student/create-username').location

    _authorize_recovery(client, user_id)
    with FEATContext("FEAT-IDEN-003", idempotency_key="cookie-state:duplicate"):
        first, second = db.session.get(User, user_id), db.session.get(User, second_id)
        second.recovery_setup_nonce_hash = first.recovery_setup_nonce_hash
        second.recovery_setup_expires_at = first.recovery_setup_expires_at
        db.session.flush()
    assert '/recovery/lookup' in client.get('/student/create-username').location
