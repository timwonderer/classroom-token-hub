"""Local WebAuthn ceremony options and pure verification (SPEC-IDEN-002)."""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import re
from hashlib import sha256
from uuid import UUID

import cbor2
from flask import current_app
from webauthn import (
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import decode_credential_public_key, decoded_public_key_to_cryptography
from webauthn.helpers.structs import (
    AttestationConveyancePreference,
    AuthenticatorSelectionCriteria,
    COSEAlgorithmIdentifier,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)


class PasskeyError(Exception):
    public_message = "That passkey was not accepted."


class PasskeyOriginConfigError(ValueError):
    """``PASSKEY_EXPECTED_ORIGIN`` is not a bare ``https://host[:port]`` origin."""


def parse_expected_origin(raw: str) -> tuple[str, str]:
    """``(origin, rp_id)`` from the configured deployment origin; raises ``PasskeyOriginConfigError``.

    The origin is ``scheme://host[:port]`` with no userinfo, path, query or fragment, returned
    canonicalized as a browser serializes it (lowercase, default port dropped). The RP ID is
    the canonical hostname, without the port.
    """
    from urllib.parse import urlsplit
    value = (raw or "").strip()
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port  # raises ValueError on a malformed port
    except ValueError as exc:
        raise PasskeyOriginConfigError("PASSKEY_EXPECTED_ORIGIN is not a valid origin") from exc
    if (
        parts.scheme != "https" or not host or "@" in parts.netloc
        or parts.path or parts.query or parts.fragment or value.endswith(("?", "#"))
        or any(c.isspace() for c in value)
    ):
        raise PasskeyOriginConfigError(
            "PASSKEY_EXPECTED_ORIGIN must be https://host[:port] with no path, query, fragment or userinfo"
        )
    # WHATWG origin serialization, which is what a browser reports: lowercase scheme and host,
    # an explicit default port dropped, a non-default port kept, no trailing slash.
    host = host.lower()
    authority = f"[{host}]" if ":" in host else host
    if port is not None and port != 443:
        authority = f"{authority}:{port}"
    return f"{parts.scheme}://{authority}", host


class PasskeyOriginNotConfigured(PasskeyError):
    public_message = "Passkeys are unavailable until this installation's origin is configured. Contact your administrator."


def require_ceremony_configuration() -> None:
    """Refuse (fail closed) while the deployment origin is not configured. No identifiers are logged."""
    config = current_app.config
    if not (config.get("PASSKEY_EXPECTED_ORIGIN") and config.get("PASSKEY_EXPECTED_RP_ID")):
        current_app.logger.error("passkey ceremony refused: PASSKEY_EXPECTED_ORIGIN is not configured")
        raise PasskeyOriginNotConfigured("PASSKEY_EXPECTED_ORIGIN is not configured")



def passkey_service_configured() -> bool:
    return bool(current_app.config.get("PASSKEY_EXPECTED_ORIGIN")
                and current_app.config.get("PASSKEY_EXPECTED_RP_ID"))


CEREMONY_SECONDS = 120
ALGORITHMS = (COSEAlgorithmIdentifier.ECDSA_SHA_256, COSEAlgorithmIdentifier.RSASSA_PKCS1_v1_5_SHA_256)


def _base64url(value, limit):
    if not isinstance(value, str) or not value or len(value) > (limit * 4 + 2) // 3:
        raise PasskeyError("invalid encoding")
    if re.fullmatch(r"[A-Za-z0-9_-]+", value) is None:
        raise PasskeyError("invalid encoding")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except ValueError:
        raise PasskeyError("invalid encoding") from None
    if encode_id(decoded) != value:
        raise PasskeyError("invalid encoding")
    return decoded


def encode_id(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def challenge_digest(challenge: bytes) -> str:
    return sha256(b"cth-webauthn-ceremony:v1\0" + challenge).hexdigest()


def registration_options(*, user_id, username, display_name, challenge, excluded_ids):
    require_ceremony_configuration()
    options = generate_registration_options(
        rp_id=current_app.config["PASSKEY_EXPECTED_RP_ID"],
        rp_name="Classroom Token Hub",
        user_id=UUID(str(user_id)).bytes,
        user_name=username,
        user_display_name=display_name,
        challenge=challenge,
        timeout=CEREMONY_SECONDS * 1000,
        supported_pub_key_algs=list(ALGORITHMS),
        attestation=AttestationConveyancePreference.NONE,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.REQUIRED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=[
            PublicKeyCredentialDescriptor(id=_base64url(value, 1023)) for value in excluded_ids
        ],
    )
    return json.loads(options_to_json(options))


def authentication_options(*, challenge):
    require_ceremony_configuration()
    return json.loads(options_to_json(generate_authentication_options(
        rp_id=current_app.config["PASSKEY_EXPECTED_RP_ID"],
        challenge=challenge,
        timeout=CEREMONY_SECONDS * 1000,
        user_verification=UserVerificationRequirement.REQUIRED,
    )))


def credential_id(response):
    if not isinstance(response, dict) or not isinstance(response.get("response"), dict):
        raise PasskeyError("invalid credential")
    raw = _base64url(response.get("rawId"), 1023)
    if response.get("id") != encode_id(raw) or response.get("type") != "public-key":
        raise PasskeyError("invalid credential")
    return response["id"]


def _unique_object(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError("duplicate client data member")
    return result


def _challenge(response, expected_hash):
    try:
        client_data = json.loads(
            _base64url(response["response"]["clientDataJSON"], 4096),
            object_pairs_hook=_unique_object,
        )
        if not isinstance(client_data, dict):
            raise ValueError("invalid client data")
        if ("crossOrigin" in client_data and client_data["crossOrigin"] is not False
                or "topOrigin" in client_data):
            raise PasskeyError("cross-origin ceremony")
        challenge = _base64url(client_data.get("challenge"), 32)
    except (KeyError, ValueError, TypeError):
        raise PasskeyError("invalid client data") from None
    if (len(challenge) != 32 or not expected_hash
            or not hmac.compare_digest(challenge_digest(challenge), expected_hash)):
        raise PasskeyError("invalid challenge")
    return challenge


def _public_key(key):
    """Require one allowed, valid public COSE key with no unneeded components."""
    if len(key) > 2048:
        raise ValueError("invalid key size")
    cose = cbor2.loads(key, allow_duplicate_keys=False, max_depth=8)
    decoded = decode_credential_public_key(key)
    parameters = {
        ALGORITHMS[0]: {1, 3, -1, -2, -3},
        ALGORITHMS[1]: {1, 3, -1, -2},
    }
    if decoded.alg not in parameters or set(cose) != parameters[decoded.alg]:
        raise ValueError("unsupported credential key")
    if decoded.alg == ALGORITHMS[0] and (cose[1] != 2 or cose[-1] != 1):
        raise ValueError("unsupported ES256 key type or curve")
    if decoded.alg == ALGORITHMS[1] and cose[1] != 3:
        raise ValueError("unsupported RS256 key type")
    public_key = decoded_public_key_to_cryptography(decoded)
    if decoded.alg == ALGORITHMS[1] and public_key.key_size < 2048:
        raise ValueError("unsupported credential key")


def _expected(response, expected_hash):
    require_ceremony_configuration()
    return {
        "expected_challenge": _challenge(response, expected_hash),
        "expected_rp_id": current_app.config["PASSKEY_EXPECTED_RP_ID"],
        "expected_origin": current_app.config["PASSKEY_EXPECTED_ORIGIN"],
        "require_user_verification": True,
    }


def verify_registration(response, *, challenge_hash):
    supplied_id = credential_id(response)
    try:
        expected = _expected(response, challenge_hash)
        attestation = cbor2.loads(
            _base64url(response["response"].get("attestationObject"), 8192),
            allow_duplicate_keys=False, max_depth=8,
        )
        if (not isinstance(attestation, dict) or attestation.get("fmt") != "none"
                or attestation.get("attStmt") != {}):
            raise ValueError("unsupported attestation")
        verified = verify_registration_response(
            credential=response, **expected, require_user_presence=True,
            supported_pub_key_algs=list(ALGORITHMS),
        )
        _public_key(verified.credential_public_key)
        if encode_id(verified.credential_id) != supplied_id:
            raise ValueError("credential mismatch")
        return verified
    except PasskeyOriginNotConfigured:
        raise
    except Exception:
        # Library errors can contain ceremony inputs; never propagate their text.
        raise PasskeyError("registration rejected") from None


def verify_assertion(response, *, challenge_hash, principal_id, credential):
    supplied_id = credential_id(response)
    if supplied_id != credential.credential_id:
        raise PasskeyError("credential mismatch")
    try:
        expected = _expected(response, challenge_hash)
        payload = response["response"]
        handle = _base64url(payload.get("userHandle"), 16)
        if handle != UUID(str(principal_id)).bytes:
            raise ValueError("principal mismatch")
        _base64url(payload.get("authenticatorData"), 2048)
        _base64url(payload.get("signature"), 2048)
        _public_key(credential.public_key_cose)
        verified = verify_authentication_response(
            credential=response, **expected,
            credential_public_key=credential.public_key_cose,
            credential_current_sign_count=credential.sign_count,
        )
        if encode_id(verified.credential_id) != supplied_id:
            raise ValueError("credential mismatch")
        return verified.new_sign_count
    except PasskeyOriginNotConfigured:
        raise
    except Exception:
        raise PasskeyError("assertion rejected") from None
