"""FEAT boundaries for local passkey enrollment, revocation and session proof."""

from app.feats.base import requires_feat_context
from app.models import CredentialOperationPurpose
from app.services import credential_lifecycle as lifecycle


@requires_feat_context("FEAT-IDEN-102", key_per_call=True)
def start_registration(*, user_id, session_nonce, proof, alias, display_name):
    return lifecycle.start_registration(
        user_id=user_id, session_nonce=session_nonce, proof=proof, alias=alias, display_name=display_name,
    )


@requires_feat_context("FEAT-IDEN-102", key_per_call=True)
def finish_registration(*, user_id, session_nonce, credential, binding, authenticator_name):
    lifecycle.finish_registration(
        user_id=user_id, session_nonce=session_nonce, credential=credential, binding=binding,
        authenticator_name=authenticator_name,
    )
    return "activated"


@requires_feat_context("FEAT-IDEN-107", key_per_call=True)
def revoke_passkey(*, user_id, session_nonce, totp_code, passkey_id):
    lifecycle.revoke_passkey(
        user_id=user_id, session_nonce=session_nonce, totp_code=totp_code, passkey_id=passkey_id,
    )
    return "revoked"


@requires_feat_context("FEAT-IDEN-102", key_per_call=True)
def cancel_registration(*, user_id, session_nonce, binding=None):
    return lifecycle.cancel_operation(
        user_id=user_id, session_nonce=session_nonce, binding=binding,
        purpose=CredentialOperationPurpose.PASSKEY_ENROLL,
    )


@requires_feat_context("FEAT-IDEN-009", key_per_call=True)
def start_sign_in(*, expected_role, expected_user_id, session_nonce):
    return lifecycle.start_sign_in(
        expected_role=expected_role, expected_user_id=expected_user_id, session_nonce=session_nonce,
    )


@requires_feat_context("FEAT-IDEN-009", key_per_call=True)
def finish_sign_in(*, expected_role, session_nonce, binding, credential, establish_session):
    user = lifecycle.finish_sign_in(
        expected_role=expected_role, session_nonce=session_nonce, binding=binding, credential=credential,
    )
    return establish_session(user)
