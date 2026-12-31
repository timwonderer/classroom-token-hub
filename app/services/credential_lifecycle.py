"""Identity-owned credentials, pending ceremonies and their atomic transitions."""

from __future__ import annotations

import base64
import binascii
import hmac
import secrets
import unicodedata
import uuid
from dataclasses import dataclass, field
from enum import Enum
from hashlib import sha256

import pyotp
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import insert

from app.extensions import db
from app.feats.base import get_active_feat_name
from app.models import CredentialOperation, CredentialOperationPurpose, PasskeyCredential, User, UserRole
from app.services import passkey_service
from app.utils.canonical_temporal_resolver import SYSTEM_LEVEL_EVALUATION, canonical_temporal_resolver
from app.utils.encryption import decrypt_totp, encrypt_totp


#: A stored TOTP seed below this many bits is noncompliant under SPEC-SEC-001.
#: CTH's live credential compliance gate, not PyOTP's minimum-seed policy,
#: restricts a noncompliant authenticated principal.
TOTP_MIN_SEED_BITS = 112
#: Every newly generated seed carries this many bits (32 base32 characters).
TOTP_GENERATED_SEED_BITS = 160
_BITS_PER_BASE32_CHAR = 5
TOTP_GENERATED_SEED_CHARS = TOTP_GENERATED_SEED_BITS // _BITS_PER_BASE32_CHAR

TOTP_ISSUER_NAME = "Classroom Economy Admin"


def mint_totp_secret() -> str:
    """The single TOTP seed generator: 160 bits, 32 base32 characters.

    No other code path generates a seed (SPEC-SEC-001 §V.1 item 7).
    The desired length is explicit rather than relying on a library default.
    """
    return pyotp.random_base32(TOTP_GENERATED_SEED_CHARS)


def decoded_secret_bits(user: User) -> int:
    """Bit length of ``user``'s stored TOTP seed; ``0`` when there is nothing usable.

    The length is the entropy the base32 text carries: five bits per character, so
    16 characters are 80 bits, 20 are 100 and 32 are 160. A missing, undecryptable
    or non-base32 seed returns ``0`` (fail closed: it is below the floor). Pure.
    """
    encrypted = getattr(user, "totp_secret_encrypted", None)
    if not encrypted:
        return 0
    try:
        secret = decrypt_totp(encrypted)
    except (TypeError, ValueError):
        return 0
    if not secret:
        return 0
    text = "".join(secret.split()).rstrip("=").upper()
    if not text:
        return 0
    try:
        base64.b32decode(text + "=" * (-len(text) % 8))
    except (binascii.Error, ValueError):
        return 0
    return len(text) * _BITS_PER_BASE32_CHAR


# ---------------------------------------------------------------------------
# Credential compliance gate (DOM-IDEN-003 §VII.A)
# ---------------------------------------------------------------------------

class CredentialCompliance(str, Enum):
    COMPLIANT = "compliant"
    PASSKEY_MISSING = "passkey_missing"
    TOTP_NONCOMPLIANT = "totp_noncompliant"


def has_activated_passkey(user: User) -> bool:
    """Whether ``user`` holds at least one activated passkey.

    ``passkey_credentials`` holds only lawful, activated bindings (SPEC-IDEN-002 §V
    "registry contains only lawful activated bindings"); pending material lives on
    the operation row. A row is therefore activation. Pure.
    """
    return db.session.query(
        db.session.query(PasskeyCredential.id).filter_by(user_id=user.id).exists()
    ).scalar()


def credential_compliance(user: User) -> CredentialCompliance:
    """The principal's compliance, from live state, in precedence order.

    A missing passkey is reported before a short seed, so the gate always directs
    to enrollment first (a passkey is the proof TOTP replacement requires).
    Meaningful for teacher and sysadmin principals only. Pure.
    """
    if not has_activated_passkey(user):
        return CredentialCompliance.PASSKEY_MISSING
    if decoded_secret_bits(user) < TOTP_MIN_SEED_BITS:
        return CredentialCompliance.TOTP_NONCOMPLIANT
    return CredentialCompliance.COMPLIANT


def evaluate_staged_totp_code(secret: str, code: str) -> bool:
    """Whether ``code`` is the current code for a seed that is staged, not yet activated on a principal. Pure.

    Judged at the resolver's instant (SPEC-TIME-001), with no adjacent-step tolerance.
    An activated seed is judged by evaluate_totp_code instead.
    """
    if not isinstance(code, str) or not secret:
        return False
    try:
        return bool(pyotp.TOTP(secret).verify(code.strip(), for_time=_now()))
    except (TypeError, ValueError):
        return False


# ---------------------------------------------------------------------------
# Typed proofs
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class TotpCode:
    """A fresh code from the principal's current authenticator."""
    code: str = field(repr=False)


def evaluate_totp_code(user: User, code: str) -> bool:
    """Whether ``code`` is valid for the principal's current activated seed. Pure."""
    if not isinstance(code, str) or not user.totp_secret_encrypted:
        return False
    try:
        secret = decrypt_totp(user.totp_secret_encrypted)
        return bool(secret) and pyotp.TOTP(secret).verify(code.strip(), for_time=_now(), valid_window=1)
    except (TypeError, ValueError):
        return False


def recovery_setup_is_live(user_id: str) -> bool:
    """Whether the principal holds a live SATAR setup grant (an unexpired pending recovery). Pure."""
    requests = db.metadata.tables["recovery_requests"]
    rows = db.session.execute(
        sa.select(requests.c.expires_at).where(
            requests.c.user_id == user_id,
            requests.c.status == "pending",
            requests.c.completed_at.is_(None),
            requests.c.setup_nonce_hash.isnot(None),
        )
    ).all()
    return any(_is_later(row.expires_at, _now()) for row in rows)


def _emit_outcome(*, action: str, actor_type: str, stage_before: str, stage_after: str, outcome: str) -> None:
    """DOM-OPS-002 §2.5 outcome envelope: fixed values only, nothing that names a principal."""
    from app.services.audit_service import emit_audit_event

    fields = {
        "action": action,
        "execution_mode": "interactive",
        "stage_before": stage_before,
        "stage_after": stage_after,
        "outcome": outcome,
    }
    emit_audit_event(
        _AUDIT_CATEGORY, str(uuid.uuid4()), "TRANSITION", fields, actor_type=actor_type,
    )


AUTHENTICATOR_NAME_FALLBACK = "Unnamed passkey"
AUTHENTICATOR_NAME_MAX = 100


def normalize_authenticator_name(name) -> str:
    """A display label safe to store: control characters dropped, trimmed, at most 100 characters.

    NUL and every other Unicode control, format or separator-line character is removed
    (a label is display text and never authority); a blank result is the fallback. Pure.
    """
    if not isinstance(name, str):
        return AUTHENTICATOR_NAME_FALLBACK
    kept = "".join(ch for ch in name if unicodedata.category(ch) not in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp"))
    return kept.strip()[:AUTHENTICATOR_NAME_MAX].strip() or AUTHENTICATOR_NAME_FALLBACK



PURPOSE = CredentialOperationPurpose
FEAT_FOR_PURPOSE = {
    PURPOSE.SIGN_IN: "FEAT-IDEN-009",
    PURPOSE.PASSKEY_ENROLL: "FEAT-IDEN-102",
    PURPOSE.TOTP_REPLACE: "FEAT-IDEN-106",
    PURPOSE.PASSKEY_REVOKE: "FEAT-IDEN-107",
}
OPERATION_LIFETIME_SECONDS = 600
_AUDIT_CATEGORY = "credential_lifecycle_outcome"


class CredentialOperationRefused(Exception):
    """A refusal with a fixed non-identifying category."""

    public_message = "This credential change could not be completed."

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category


def _require_feat(feat):
    if get_active_feat_name() != feat:
        raise PermissionError(f"Credential operation requires {feat}")


def _now():
    return canonical_temporal_resolver(SYSTEM_LEVEL_EVALUATION, primitive="current_time").canonical_now_utc


def _is_later(candidate, reference):
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="later_than", candidate=candidate, reference=reference,
    ).is_later


def _shift(instant, seconds):
    return canonical_temporal_resolver(
        SYSTEM_LEVEL_EVALUATION, primitive="shift_timestamp", timestamp=instant, elapsed_seconds=seconds,
    ).shifted_timestamp_utc


def _binding_digest(purpose, nonce):
    if not isinstance(nonce, str) or not nonce or len(nonce) > 128:
        raise CredentialOperationRefused("session_not_current")
    return sha256(f"cth-credential-operation:{purpose.value}:v2\0{nonce}".encode()).hexdigest()


def _principal(user_id):
    if user_id is None:
        return None
    return User.query.filter_by(id=user_id).populate_existing().with_for_update().one_or_none()


def _management_principal(user_id, nonce):
    principal = _principal(user_id)
    if principal is None or principal.user_role not in (UserRole.TEACHER, UserRole.SYSADMIN):
        raise CredentialOperationRefused("ineligible_principal")
    _binding_digest(PURPOSE.PASSKEY_ENROLL, nonce)
    if not hmac.compare_digest((principal.current_session_nonce or "").encode(), nonce.encode()):
        raise CredentialOperationRefused("session_not_current")
    expires = principal.current_session_expires_at
    if principal.user_role is UserRole.TEACHER and (expires is None or not _is_later(expires, _now())):
        raise CredentialOperationRefused("session_not_current")
    if recovery_setup_is_live(principal.id):
        raise CredentialOperationRefused("recovery_active")
    if not principal.totp_secret_encrypted:
        raise CredentialOperationRefused("totp_not_activated")
    return principal


def _alive(operation, now):
    return _is_later(operation.deadline_at, now) and (
        operation.challenge_expires_at is None or _is_later(operation.challenge_expires_at, now)
    )


def get_open_operation(user_id):
    if not user_id:
        return None
    operation = CredentialOperation.query.filter(
        CredentialOperation.user_id == user_id,
        CredentialOperation.purpose != PURPOSE.SIGN_IN.value,
    ).one_or_none()
    if operation is None or not _alive(operation, _now()):
        return None
    principal = db.session.get(User, user_id)
    if principal is None or not _matches_management_authority(operation, principal, principal.current_session_nonce):
        return None
    return operation


def _matches_management_authority(operation, principal, nonce):
    return (
        bool(nonce)
        and operation.authorized_generation == principal.credential_generation
        and operation.expected_role == principal.user_role.value
        and hmac.compare_digest(
            operation.session_binding_hash,
            _binding_digest(CredentialOperationPurpose(operation.purpose), nonce),
        )
    )


def _lock_management_operation(user_id):
    return CredentialOperation.query.filter(
        CredentialOperation.user_id == user_id,
        CredentialOperation.purpose != PURPOSE.SIGN_IN.value,
    ).populate_existing().with_for_update().one_or_none()


def _reserve_management_slot(principal, nonce):
    operation = _lock_management_operation(principal.id)
    if operation is None:
        return
    if _alive(operation, _now()) and _matches_management_authority(operation, principal, nonce):
        raise CredentialOperationRefused("operation_already_open")
    db.session.delete(operation)
    db.session.flush()


def _new_ceremony(principal, purpose, role, nonce):
    now = _now()
    deadline = _shift(now, OPERATION_LIFETIME_SECONDS)
    if principal is not None and purpose is not PURPOSE.SIGN_IN:
        if principal.current_session_expires_at is not None:
            deadline = min(deadline, principal.current_session_expires_at)
    challenge = secrets.token_bytes(32)
    expiry = min(deadline, _shift(now, passkey_service.CEREMONY_SECONDS))
    operation = CredentialOperation(
        id=str(uuid.uuid4()), user_id=principal.id if principal is not None else None,
        expected_role=role, purpose=purpose.value,
        authorized_generation=principal.credential_generation if principal is not None else None,
        session_binding_hash=_binding_digest(purpose, nonce),
        deadline_at=deadline if purpose is PURPOSE.TOTP_REPLACE else expiry,
        challenge_hash=passkey_service.challenge_digest(challenge),
        challenge_expires_at=expiry,
    )
    db.session.add(operation)
    return operation, challenge


def _operation(binding, *, lock):
    try:
        operation_id = str(uuid.UUID(binding))
    except (TypeError, ValueError, AttributeError):
        raise CredentialOperationRefused("binding_mismatch") from None
    query = CredentialOperation.query.filter_by(id=operation_id)
    return query.populate_existing().with_for_update().one_or_none() if lock else query.one_or_none()


def _admit(operation, purpose, principal, nonce):
    if operation is None or operation.purpose != purpose.value or operation.user_id != principal.id:
        raise CredentialOperationRefused("operation_not_found")
    if not _alive(operation, _now()):
        raise CredentialOperationRefused("operation_expired")
    if (operation.authorized_generation != principal.credential_generation
            or operation.expected_role != principal.user_role.value):
        raise CredentialOperationRefused("stale_generation")
    if not hmac.compare_digest(operation.session_binding_hash, _binding_digest(purpose, nonce)):
        raise CredentialOperationRefused("session_not_current")


def _active_keys(user_id):
    return PasskeyCredential.query.filter_by(user_id=user_id)


def start_registration(*, user_id, session_nonce, proof, alias, display_name):
    _require_feat("FEAT-IDEN-102")
    principal = _management_principal(user_id, session_nonce)
    if not isinstance(proof, TotpCode) or not evaluate_totp_code(principal, proof.code):
        raise CredentialOperationRefused("proof_rejected")
    _reserve_management_slot(principal, session_nonce)
    operation, challenge = _new_ceremony(principal, PURPOSE.PASSKEY_ENROLL, principal.user_role.value, session_nonce)
    options = passkey_service.registration_options(
        user_id=principal.id, username=alias, display_name=display_name, challenge=challenge,
        excluded_ids=[row.credential_id for row in _active_keys(principal.id).all()],
    )
    return options, operation.id


def _invalidate_credential_authority(principal):
    principal.credential_generation += 1
    principal.current_session_nonce = None
    principal.current_session_started_at = None
    principal.current_session_expires_at = None
    return _erase_operations(principal.id)


def _complete(principal, *, action, stage_before, outcome):
    _invalidate_credential_authority(principal)
    _emit_outcome(action=action, actor_type=principal.user_role.value, stage_before=stage_before,
                  stage_after="completed", outcome=outcome)


def finish_registration(*, user_id, session_nonce, credential, binding, authenticator_name):
    _require_feat("FEAT-IDEN-102")
    principal = _management_principal(user_id, session_nonce)
    operation = _operation(binding, lock=True)
    _admit(operation, PURPOSE.PASSKEY_ENROLL, principal, session_nonce)
    verified = passkey_service.verify_registration(credential, challenge_hash=operation.challenge_hash)
    _admit(operation, PURPOSE.PASSKEY_ENROLL, principal, session_nonce)
    credential_id = passkey_service.encode_id(verified.credential_id)
    statement = insert(PasskeyCredential).values(
        user_id=principal.id, credential_id=credential_id, public_key_cose=verified.credential_public_key,
        sign_count=verified.sign_count, authenticator_name=normalize_authenticator_name(authenticator_name),
    ).on_conflict_do_nothing(index_elements=[PasskeyCredential.credential_id])
    if db.session.execute(statement).rowcount != 1:
        raise CredentialOperationRefused("registration_rejected")
    _complete(principal, action="ACT-IDEN-102", stage_before="registration_pending", outcome="activated")


def revoke_passkey(*, user_id, session_nonce, totp_code, passkey_id):
    _require_feat("FEAT-IDEN-107")
    principal = _management_principal(user_id, session_nonce)
    if not evaluate_totp_code(principal, totp_code):
        raise CredentialOperationRefused("proof_rejected")
    _reserve_management_slot(principal, session_nonce)
    target = _active_keys(principal.id).filter_by(id=passkey_id).with_for_update().one_or_none()
    if target is None:
        raise CredentialOperationRefused("credential_not_found")
    if _active_keys(principal.id).filter(PasskeyCredential.id != target.id).first() is None:
        raise CredentialOperationRefused("only_passkey")
    # The session or the submitted code can expire while locking the operation or key.
    principal = _management_principal(user_id, session_nonce)
    if not evaluate_totp_code(principal, totp_code):
        raise CredentialOperationRefused("proof_rejected")
    db.session.delete(target)
    _complete(principal, action="ACT-IDEN-107", stage_before="authorized", outcome="revoked")


def _accept_assertion(operation, purpose, principal, nonce, response):
    _admit(operation, purpose, principal, nonce)
    if not operation.challenge_hash:
        raise CredentialOperationRefused("challenge_invalid")
    binding = _active_keys(principal.id).filter_by(
        credential_id=passkey_service.credential_id(response),
    ).populate_existing().with_for_update().one_or_none()
    if binding is None:
        raise passkey_service.PasskeyError("unknown credential")
    count = passkey_service.verify_assertion(response, challenge_hash=operation.challenge_hash,
                                             principal_id=principal.id, credential=binding)
    _admit(operation, purpose, principal, nonce)
    binding.sign_count = count
    binding.last_used = _now()


def start_sign_in(*, expected_role, expected_user_id, session_nonce):
    _require_feat("FEAT-IDEN-009")
    if expected_role not in (UserRole.TEACHER.value, UserRole.SYSADMIN.value):
        raise CredentialOperationRefused("ineligible_principal")
    principal = User.query.filter_by(
        id=expected_user_id or str(uuid.UUID(int=0)), user_role=expected_role,
    ).one_or_none()
    operation, challenge = _new_ceremony(principal, PURPOSE.SIGN_IN, expected_role, session_nonce)
    return passkey_service.authentication_options(challenge=challenge), operation.id


def finish_sign_in(*, expected_role, session_nonce, binding, credential):
    _require_feat("FEAT-IDEN-009")
    try:
        preliminary = _operation(binding, lock=False)
        if preliminary is None or preliminary.expected_role != expected_role or preliminary.purpose != PURPOSE.SIGN_IN.value:
            raise CredentialOperationRefused("operation_not_found")
        principal = _principal(preliminary.user_id)
        if principal is None or principal.user_role.value != expected_role:
            raise CredentialOperationRefused("ineligible_principal")
        _accept_assertion(_operation(binding, lock=True), PURPOSE.SIGN_IN, principal, session_nonce, credential)
        _erase_operations(principal.id, purpose=PURPOSE.SIGN_IN)
        return principal
    except CredentialOperationRefused:
        raise passkey_service.PasskeyError("assertion rejected") from None


def issue_replacement_challenge(*, user_id, session_nonce):
    _require_feat("FEAT-IDEN-106")
    principal = _management_principal(user_id, session_nonce)
    if not has_activated_passkey(principal):
        raise CredentialOperationRefused("step_up_rejected")
    existing = _lock_management_operation(principal.id)
    now = _now()
    if existing is None:
        operation, challenge = _new_ceremony(principal, PURPOSE.TOTP_REPLACE, principal.user_role.value, session_nonce)
    elif (existing.purpose == PURPOSE.TOTP_REPLACE.value and existing.pending_totp_encrypted is None
          and _matches_management_authority(existing, principal, session_nonce)
          and _is_later(existing.deadline_at, now)):
        operation = existing
        challenge = secrets.token_bytes(32)
        operation.challenge_hash = passkey_service.challenge_digest(challenge)
        operation.challenge_expires_at = min(existing.deadline_at, _shift(now, passkey_service.CEREMONY_SECONDS))
    else:
        if _alive(existing, now) and _matches_management_authority(existing, principal, session_nonce):
            raise CredentialOperationRefused("operation_already_open")
        db.session.delete(existing)
        db.session.flush()
        operation, challenge = _new_ceremony(principal, PURPOSE.TOTP_REPLACE, principal.user_role.value, session_nonce)
    return passkey_service.authentication_options(challenge=challenge), operation.id


def begin_totp_replacement(*, user_id, session_nonce, binding, credential, account_name):
    _require_feat("FEAT-IDEN-106")
    principal = _management_principal(user_id, session_nonce)
    operation = _operation(binding, lock=True)
    _accept_assertion(operation, PURPOSE.TOTP_REPLACE, principal, session_nonce, credential)
    secret = mint_totp_secret()
    operation.pending_totp_encrypted = encrypt_totp(secret)
    operation.challenge_hash = None
    operation.challenge_expires_at = None
    return secret, pyotp.TOTP(secret).provisioning_uri(name=account_name, issuer_name=TOTP_ISSUER_NAME), operation.id


def confirm_totp_replacement(*, user_id, session_nonce, code, binding):
    _require_feat("FEAT-IDEN-106")
    principal = _management_principal(user_id, session_nonce)
    # Confirmation must name the step-up it continues.
    operation = _operation(binding, lock=True)
    _admit(operation, PURPOSE.TOTP_REPLACE, principal, session_nonce)
    if not operation.pending_totp_encrypted or operation.challenge_hash:
        raise CredentialOperationRefused("no_candidate_held")
    try:
        pending = decrypt_totp(operation.pending_totp_encrypted)
        accepted = (
            isinstance(code, str) and bool(pending)
            and pyotp.TOTP(pending).verify(code.strip(), for_time=_now(), valid_window=1)
        )
    except (TypeError, ValueError):
        accepted = False
    if not accepted:
        return False
    _admit(operation, PURPOSE.TOTP_REPLACE, principal, session_nonce)
    principal.totp_secret_encrypted = operation.pending_totp_encrypted
    _complete(principal, action="ACT-IDEN-106", stage_before="authorized", outcome="activated")
    return True


def cancel_operation(*, user_id, session_nonce, binding, purpose):
    _require_feat(FEAT_FOR_PURPOSE[purpose])
    principal = _management_principal(user_id, session_nonce)
    if binding is None:
        current = get_open_operation(user_id)
        if current is None:
            return False
        binding = current.id
    operation = _operation(binding, lock=True)
    _admit(operation, purpose, principal, session_nonce)
    db.session.delete(operation)
    return True


def _erase_operations(user_id, *, purpose=None):
    statement = sa.delete(CredentialOperation).where(CredentialOperation.user_id == user_id)
    if purpose is not None:
        statement = statement.where(CredentialOperation.purpose == purpose.value)
    return db.session.execute(statement).rowcount


def supersede_for_recovery(user):
    _require_feat("FEAT-IDEN-105")
    return _invalidate_credential_authority(user)


def expire_stale_operations():
    _require_feat("FEAT-IDEN-108")
    now = _now()
    erased = db.session.execute(sa.delete(CredentialOperation).where(sa.or_(
        CredentialOperation.deadline_at <= now, CredentialOperation.challenge_expires_at <= now,
    ))).rowcount
    return {"erased": erased}


def open_passkey_operation_presentation(user_id):
    operation = get_open_operation(user_id)
    if operation is not None and operation.purpose == PURPOSE.PASSKEY_ENROLL.value:
        return "registering", operation.id
    return None, None


def open_totp_replacement_binding(user_id):
    operation = get_open_operation(user_id)
    if operation is not None and operation.purpose == PURPOSE.TOTP_REPLACE.value and operation.pending_totp_encrypted:
        return operation.id
    return None
