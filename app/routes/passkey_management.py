"""The HTTP half of passkey enrollment and revocation, shared by both roles.

``/admin/passkey/*`` and ``/sysadmin/passkey/*`` are thin wrappers over these
functions, so the two principals run one implementation (DOM-IDEN-003 §VII.A "single
Identity-owned implementation"). Nothing here touches the database: every mutation is
a FEAT in ``app.feats.passkey_lifecycle_feat`` (FEAT-IDEN-102/107). The wrappers own
authentication, CSRF (the global ``CSRFProtect``) and rate limits.

Every refusal answers with a coarse ``code`` and a fixed message; none names a
credential, a label or a principal.
"""
from __future__ import annotations

import secrets

from flask import current_app, flash, jsonify, request, session, url_for
from werkzeug.exceptions import HTTPException

from app.auth import find_canonical_user_by_auth_username
from app.feats import passkey_lifecycle_feat as feat
from app.services import credential_lifecycle as lifecycle
from app.services import passkey_service
from app.utils.auth_username import normalize_auth_username

SUCCESS_MESSAGES = {
    "activated": "Passkey added. Sign in again to continue.",
    "revoked": "Passkey removed. Sign in again to continue.",
}

_REFUSALS = {
    "proof_rejected": (403, "That authenticator code was not accepted."),
    "proof_kind_mismatch": (403, "That authenticator code was not accepted."),
    "operation_already_open": (409, "Another credential change is already in progress. Cancel it or wait for it to expire."),
    "only_passkey": (409, "This is your only passkey. Add another passkey before deleting this one."),
    "credential_not_found": (404, "Passkey not found."),
    "operation_not_found": (404, "There is no passkey change in progress."),
    "session_not_current": (401, "Your sign-in is no longer current. Sign in again."),
    "recovery_active": (409, "Account recovery is in progress. Finish or cancel it first."),
    "operation_expired": (409, "That passkey change timed out. Start again."),
    "stale_generation": (409, "Your credentials changed. Start again."),
    "operation_not_open": (409, "That passkey change is not in a state that can continue. Start again."),
    "binding_mismatch": (409, "That passkey registration belongs to an earlier attempt. Start again."),
    "registration_interrupted": (409, "That registration was interrupted. Cancel it and start again."),
    "registration_rejected": (400, "That passkey could not be registered. Start again."),
}


def _body() -> dict:
    request.max_content_length = 64 * 1024
    data = request.get_json(silent=True)
    return data if isinstance(data, dict) else {}


def _refusal(exc: lifecycle.CredentialOperationRefused):
    status, message = _REFUSALS.get(exc.category, (400, exc.public_message))
    return jsonify({"error": message, "code": exc.category}), status


def _guarded(action):
    """Run ``action`` and translate every refusal into the shared JSON answers."""
    try:
        return action()
    except lifecycle.CredentialOperationRefused as exc:
        current_app.logger.warning("Passkey change refused: %s", exc.category)
        return _refusal(exc)
    except passkey_service.PasskeyOriginNotConfigured:
        return jsonify({"error": "Passkeys are not configured.", "code": "not_configured"}), 503
    except passkey_service.PasskeyError:
        return jsonify({"error": "That passkey could not be registered. Start again.", "code": "registration_rejected"}), 400
    except HTTPException:
        raise
    except Exception:
        current_app.logger.error("Unexpected failure in a passkey change")
        return jsonify({"error": "That passkey change could not be completed.", "code": "failed"}), 500


def start_sign_in(*, role):
    raw = _body().get("username")
    if not isinstance(raw, str) or not 0 < len(raw) <= 255:
        return jsonify({"error": "Authentication failed"}), 400
    username = normalize_auth_username(raw)
    nonce = secrets.token_urlsafe(32)
    try:
        principal = find_canonical_user_by_auth_username(username, expected_role=role)
        options, binding = feat.start_sign_in(
            expected_role=role, expected_user_id=principal.id if principal else None, session_nonce=nonce,
        )
    except (passkey_service.PasskeyError, lifecycle.CredentialOperationRefused):
        return jsonify({"error": "Authentication failed"}), 401
    except Exception:
        current_app.logger.error("Could not start passkey authentication")
        return jsonify({"error": "Authentication failed"}), 500
    session["passkey_attempt"] = {"role": role, "nonce": nonce, "username": username, "binding": binding}
    return jsonify({"publicKey": options, "binding": binding})


def finish_sign_in(*, role, establish_session):
    data = _body()
    attempt = session.get("passkey_attempt")
    if (
        not isinstance(attempt, dict)
        or attempt.get("role") != role
        or attempt.get("binding") != data.get("binding")
    ):
        return jsonify({"error": "Authentication failed"}), 401
    session.pop("passkey_attempt")
    previous_session = dict(session)
    try:
        return feat.finish_sign_in(
            expected_role=role, session_nonce=attempt["nonce"], binding=data.get("binding"),
            credential=data.get("credential"),
            establish_session=lambda user: establish_session(user, attempt["username"]),
        )
    except (passkey_service.PasskeyError, lifecycle.CredentialOperationRefused):
        pass
    except Exception:
        current_app.logger.error("Could not finish passkey authentication")
    session.clear()
    session.update(previous_session)
    return jsonify({"error": "Authentication failed"}), 401


def _signed_out_success(outcome, login_endpoint: str):
    """Successful local activation or revocation ends the current sign-in."""
    session.clear()
    flash(SUCCESS_MESSAGES[outcome], "success")
    return jsonify({
        "success": True,
        "message": SUCCESS_MESSAGES[outcome],
        "redirect": url_for(login_endpoint),
    }), 200


def register_start(*, user_id: str, alias: str, display_name: str):
    """Begin an enrollment."""
    def action():
        data = _body()
        code = data.get("totp_code")
        proof = lifecycle.TotpCode(code if isinstance(code, str) else "")
        options, binding = feat.start_registration(
            user_id=user_id, session_nonce=session.get("current_session_nonce"), proof=proof,
            alias=alias, display_name=display_name,
        )
        return jsonify({"publicKey": options, "binding": binding}), 200
    return _guarded(action)


def register_finish(*, user_id: str, login_endpoint: str):
    """Finish the registration the browser completed; success ends the sign-in."""
    def action():
        data = _body()
        name = data.get("authenticatorName")
        result = feat.finish_registration(
            user_id=user_id, session_nonce=session.get("current_session_nonce"),
            credential=data.get("credential"),
            binding=data.get("binding"),
            authenticator_name=name if isinstance(name, str) else "",
        )
        return _signed_out_success(result, login_endpoint)
    return _guarded(action)


def revoke(*, user_id: str, passkey_id: int, login_endpoint: str):
    """Revoke one passkey after fresh TOTP; success ends the sign-in."""
    def action():
        code = _body().get("totp_code")
        result = feat.revoke_passkey(
            user_id=user_id, session_nonce=session.get("current_session_nonce"),
            totp_code=code if isinstance(code, str) else "", passkey_id=passkey_id,
        )
        return _signed_out_success(result, login_endpoint)
    return _guarded(action)


def cancel(*, user_id: str):
    """Cancel the principal's passkey change while it can still be cancelled."""
    def action():
        # An omitted key or JSON null is the unbound cancel. Any other value, however malformed,
        # is passed through so the FEAT refuses it as ``binding_mismatch``.
        binding = _body().get("binding")
        feat.cancel_registration(
            user_id=user_id, session_nonce=session.get("current_session_nonce"), binding=binding,
        )
        return jsonify({"success": True}), 200
    return _guarded(action)
