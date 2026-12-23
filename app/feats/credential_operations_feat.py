"""FEAT boundaries for local TOTP replacement and expired ceremony deletion."""

from app.feats.base import requires_feat_context
from app.models import CredentialOperationPurpose
from app.services import credential_lifecycle as lifecycle


@requires_feat_context("FEAT-IDEN-106", key_per_call=True)
def issue_totp_replacement_challenge(*, user_id, session_nonce):
    return lifecycle.issue_replacement_challenge(user_id=user_id, session_nonce=session_nonce)


@requires_feat_context("FEAT-IDEN-106", key_per_call=True)
def begin_totp_replacement(*, user_id, session_nonce, credential, binding, account_name):
    return lifecycle.begin_totp_replacement(
        user_id=user_id, session_nonce=session_nonce, binding=binding, credential=credential,
        account_name=account_name,
    )


@requires_feat_context("FEAT-IDEN-106", key_per_call=True)
def confirm_totp_replacement(*, user_id, session_nonce, code, binding):
    return lifecycle.confirm_totp_replacement(
        user_id=user_id, session_nonce=session_nonce, code=code, binding=binding,
    )


@requires_feat_context("FEAT-IDEN-106", key_per_call=True)
def abandon_totp_replacement(*, user_id, session_nonce, binding=None):
    return lifecycle.cancel_operation(
        user_id=user_id, session_nonce=session_nonce, binding=binding,
        purpose=CredentialOperationPurpose.TOTP_REPLACE,
    )


@requires_feat_context("FEAT-IDEN-108", key_per_call=True)
def expire_credential_operations(*, correlation_id=None, idempotency_key=None) -> dict:
    return lifecycle.expire_stale_operations()
