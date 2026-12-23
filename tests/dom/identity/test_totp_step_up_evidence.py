"""The step-up proof is bound to the replacement operation and consumed once."""

import pytest

from app.feats.credential_operations_feat import (
    begin_totp_replacement, issue_totp_replacement_challenge,
)
from app.feats.passkey_lifecycle_feat import start_sign_in
from app.models import CredentialOperation
from app.services.credential_lifecycle import CredentialOperationRefused
from app.services.passkey_service import PasskeyError
from tests.dom.identity.test_teacher_destruction_races import _race
from tests.helpers.classroom_initializer import initialize_as_teacher
from tests.helpers.passkey import record_passkey


def test_two_concurrent_finishes_can_only_stage_once(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    with client.session_transaction() as session:
        nonce = session["current_session_nonce"]
    authenticator = record_passkey(uid)
    options, binding = issue_totp_replacement_challenge(user_id=uid, session_nonce=nonce)
    credential = authenticator.assertion(options)
    def complete():
        try:
            begin_totp_replacement(user_id=uid, session_nonce=nonce, binding=binding,
                                   credential=credential, account_name="Teacher")
        except (CredentialOperationRefused, PasskeyError):
            return False
        return True

    # Pause after the first transaction locks its operation. Its principal
    # lock must still be held, so the competing command waits in PostgreSQL.
    command = ("credential_operations", complete)
    results = _race(app, command, command, reverse=False)
    assert sorted(results) == [False, True]
    row = CredentialOperation.query.filter_by(id=binding).one()
    assert row.pending_totp_encrypted and row.challenge_hash is None


def test_a_signin_assertion_cannot_authorize_replacement(client, app):
    uid = initialize_as_teacher("chemistry_p1", client, app).teacher_user_id
    with client.session_transaction() as session:
        nonce = session["current_session_nonce"]
    authenticator = record_passkey(uid)
    sign_in, _ = start_sign_in(expected_role="teacher", expected_user_id=uid, session_nonce="browser")
    _, binding = issue_totp_replacement_challenge(user_id=uid, session_nonce=nonce)
    with pytest.raises(PasskeyError):
        begin_totp_replacement(user_id=uid, session_nonce=nonce, binding=binding,
                               credential=authenticator.assertion(sign_in), account_name="Teacher")
    assert CredentialOperation.query.filter_by(id=binding).one().pending_totp_encrypted is None
